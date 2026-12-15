"""ตรวจควันดำหลังรถ (รถบรรทุก/รถเมล์) แบบไม่ต้องใช้โมเดล

หลักการ: ควันดำ "ค้างอยู่" ตรงที่รถเพิ่งวิ่งผ่าน ส่วนเงารถจะวิ่งตามตัวรถไป
1) จำภาพถนนเปล่า (background) ไว้ อัปเดตช้าๆ เฉพาะส่วนที่ไม่มีรถ
2) ดูพื้นที่ที่รถคันนั้นเคยอยู่เมื่อ ~lag_sec วินาทีก่อน (ตอนนี้ว่างแล้ว)
3) ถ้าพื้นที่นั้น "มืดกว่าถนนเปล่าชัดเจน + เป็นสีเทา/ดำ (ไม่มีสี)" เป็นสัดส่วนสูง
   ซ้ำหลายครั้งในช่วงสั้นๆ -> สงสัยว่าปล่อยควันดำ
ผลเป็นแค่ "ข้อสงสัย" ให้เจ้าหน้าที่ดูคลิปยืนยันเสมอ (ไม่ใช่การวัดค่าควันตามกฎหมาย)
"""
from collections import deque

import cv2
import numpy as np


class SmokeDetector:
    def __init__(self, classes=(5, 7), work_width=480, dark_delta=25, dark_max=120, sat_max=60,
                 lag_sec=0.6, min_ratio=0.6, min_hits=4, window_sec=2.0, min_box_h=60,
                 bg_alpha=0.05, warm_sec=2.0, lighting_ratio=0.3):
        self.classes = set(classes)
        self.work_width = int(work_width)
        self.dark_delta = float(dark_delta)
        self.dark_max = float(dark_max)
        self.sat_max = float(sat_max)
        self.lag = float(lag_sec)
        self.min_ratio = float(min_ratio)
        self.min_hits = int(min_hits)
        self.window = float(window_sec)
        self.min_box_h = float(min_box_h)
        self.alpha = float(bg_alpha)
        self.warm = float(warm_sec)
        self.lighting_ratio = float(lighting_ratio)
        self.bg = None
        self.t0 = None
        self.scale = 1.0
        self._hist = {}      # tid -> deque[(t, box_small)]
        self._hits = {}      # tid -> deque[t]
        self._done = set()   # tid ที่รายงานแล้ว
        self.last_ratio = {}

    def clear(self):
        """เริ่มใหม่ (เช่น หลังกล้องหลุด) — ภาพถนนเปล่าเดิมอาจใช้ไม่ได้แล้ว"""
        self.bg, self.t0 = None, None
        self._hist.clear()
        self._hits.clear()
        self.last_ratio.clear()

    def forget(self, tid):
        self._hist.pop(tid, None)
        self._hits.pop(tid, None)
        self.last_ratio.pop(tid, None)

    def _sbox(self, box, w, h):
        s = self.scale
        x1, y1, x2, y2 = [int(round(v * s)) for v in box]
        return max(0, x1), max(0, y1), min(w, x2), min(h, y2)

    def update(self, frame, t, dets):
        """dets: [{"id", "box": (x1,y1,x2,y2) พิกัดภาพเต็ม, "cls"}] -> [(tid, ratio)] ที่เพิ่งสงสัยว่ามีควันดำ"""
        H, W = frame.shape[:2]
        self.scale = min(1.0, self.work_width / float(W))
        small = cv2.resize(frame, None, fx=self.scale, fy=self.scale, interpolation=cv2.INTER_AREA) \
            if self.scale < 1.0 else frame
        h, w = small.shape[:2]
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
        sat = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)[:, :, 1].astype(np.float32)

        if self.bg is None or self.bg.shape != gray.shape:
            self.bg, self.t0 = gray.copy(), t
            return []

        # พื้นที่รถ (ขยายขอบ 25% กันเงา/ขอบกรอบ)
        veh = np.zeros((h, w), bool)
        for d in dets:
            x1, y1, x2, y2 = self._sbox(d["box"], w, h)
            px, py = int((x2 - x1) * 0.25), int((y2 - y1) * 0.25)
            veh[max(0, y1 - py):min(h, y2 + py), max(0, x1 - px):min(w, x2 + px)] = True

        cand = ((self.bg - gray) >= self.dark_delta) & (gray <= self.dark_max) & (sat <= self.sat_max) & ~veh

        free = ~veh
        if free.any() and cand[free].mean() > self.lighting_ratio:
            # มืดลงทั้งภาพ = แสงเปลี่ยน (เมฆบัง/ไฟดับ) ไม่ใช่ควัน: ปรับความสว่างภาพที่จำไว้ทั้งภาพ
            # (รวมส่วนที่รถบังอยู่ด้วย) แล้วจำส่วนที่เห็นใหม่ แล้วข้ามเฟรมนี้
            ref = float(np.median(self.bg[free]))
            if ref > 0:
                self.bg *= float(np.median(gray[free])) / ref
            self.bg[free] = gray[free]
            self._hits.clear()
            return []

        # อัปเดตภาพถนนเปล่า: ส่วนที่ไม่มีรถ, ส่วนที่สงสัยว่าเป็นควันอัปเดตช้ากว่า 10 เท่า
        a = np.where(cand, self.alpha / 10, self.alpha).astype(np.float32)
        upd = free
        self.bg[upd] = (1 - a[upd]) * self.bg[upd] + a[upd] * gray[upd]

        if t - self.t0 < self.warm:
            for d in dets:
                if d.get("cls") in self.classes:
                    self._hist.setdefault(d["id"], deque(maxlen=120)).append((t, self._sbox(d["box"], w, h)))
            return []

        out = []
        for d in dets:
            if d.get("cls") not in self.classes:
                continue
            tid = d["id"]
            box = self._sbox(d["box"], w, h)
            hist = self._hist.setdefault(tid, deque(maxlen=120))
            hist.append((t, box))
            if tid in self._done or (d["box"][3] - d["box"][1]) < self.min_box_h:
                continue
            old = None
            for te, b in hist:
                if self.lag <= t - te <= self.lag * 3:
                    old = b
                    break
            if old is None:
                continue
            ox1, oy1, ox2, oy2 = old
            if ox2 <= ox1 or oy2 <= oy1:
                continue
            bh = box[3] - box[1]
            moved = np.hypot((ox1 + ox2 - box[0] - box[2]) / 2, (oy1 + oy2 - box[1] - box[3]) / 2)
            if moved < 0.5 * max(bh, 1):
                continue  # รถแทบไม่ขยับ: แยกควันกับเงา/ตัวรถไม่ได้
            region = ~veh[oy1:oy2, ox1:ox2]
            if region.sum() < 0.3 * region.size:
                continue  # ที่เดิมยังโดนรถบังอยู่มาก
            ratio = float(cand[oy1:oy2, ox1:ox2][region].mean())
            self.last_ratio[tid] = ratio
            hits = self._hits.setdefault(tid, deque())
            if ratio >= self.min_ratio:
                hits.append(t)
            while hits and t - hits[0] > self.window:
                hits.popleft()
            if len(hits) >= self.min_hits:
                self._done.add(tid)
                out.append((tid, ratio))
        return out
