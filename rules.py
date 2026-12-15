"""กฎตามบริบท: ทางม้าลาย (รถชะลอให้คนข้ามไหม) และหมวกกันน็อก
ไม่ผูกกับ YOLO โดยตรงจึงเทสต์ด้วยข้อมูลจำลองได้ (ดู test_rules.py)
"""
import json
from collections import defaultdict, deque

import cv2
import numpy as np


# ======================= ทางม้าลาย =======================
class CrosswalkMonitor:
    """ตัดสินรถแต่ละคันที่เจอ "มีคนอยู่บนทางม้าลาย"

    yielded      รถชะลอ/หยุด (ความเร็ว <= yield_kmh) ก่อนถึงทางม้าลายหรือตอนถึง
    not_yielded  รถเข้าทางม้าลายด้วยความเร็วเกิน yield_kmh ทั้งที่มีคนอยู่

    ต้องให้ทางม้าลายและช่วงก่อนถึงอยู่ในโซนวัดความเร็ว (สี่เหลี่ยมที่ calibrate ไว้)
    เพราะใช้ระยะเป็นเมตรและความเร็วจากโซนนั้น
    """

    def __init__(self, cal, polygon_px, yield_kmh=15.0, approach_m=15.0, ped_grace_sec=1.5):
        pts = np.asarray(polygon_px, dtype=np.float32).reshape(-1, 2)
        if len(pts) < 3:
            raise ValueError("crosswalk polygon needs at least 3 points")
        self.cal = cal
        self.poly_px = pts.reshape(-1, 1, 2)
        world = np.array([cal.to_world(x, y) for x, y in pts], dtype=np.float32)
        self.poly_world = world.reshape(-1, 1, 2)
        self.yield_kmh = float(yield_kmh)
        self.approach_m = float(approach_m)
        self.grace = float(ped_grace_sec)
        self._last_ped_t = None
        self._hist = {}
        self._approaching = set()
        self._resolved = set()

    @classmethod
    def load(cls, path, cal, **kw):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return cls(cal, d["image_points"], **kw)

    def pedestrian_present(self, foot_points_px, t):
        """foot_points_px = จุดเท้าของคน (กลางขอบล่างกรอบ) คืน True ถ้ามีคนบนทางม้าลายเมื่อสักครู่"""
        for x, y in foot_points_px:
            if cv2.pointPolygonTest(self.poly_px, (float(x), float(y)), False) >= 0:
                self._last_ped_t = t
                break
        return self.active(t)

    def active(self, t):
        return self._last_ped_t is not None and (t - self._last_ped_t) <= self.grace

    def distance(self, wx, wy):
        """ระยะ (เมตร) จากขอบทางม้าลาย: > 0 อยู่นอก, <= 0 อยู่ใน"""
        return -cv2.pointPolygonTest(self.poly_world, (float(wx), float(wy)), True)

    def update(self, t, tid, wx, wy, speed):
        """เรียกทุกเฟรมสำหรับรถที่อยู่ในโซนวัด คืน (outcome, speed) ครั้งเดียวต่อคัน หรือ None"""
        d = self.distance(wx, wy)
        hist = self._hist.setdefault(tid, deque())
        hist.append((t, d))
        while hist and t - hist[0][0] > 1.0:
            hist.popleft()
        if len(hist) >= 2 and hist[0][1] - d >= 0.5:
            self._approaching.add(tid)  # ระยะลดลง = กำลังเข้าหาทางม้าลาย

        if tid in self._resolved or speed is None or not self.active(t):
            return None
        inside = d <= 0
        if inside:
            outcome = "yielded" if speed <= self.yield_kmh else "not_yielded"
        elif d <= self.approach_m and tid in self._approaching and speed <= self.yield_kmh:
            outcome = "yielded"
        else:
            return None
        self._resolved.add(tid)
        return outcome, speed

    def forget(self, tid):
        self._hist.pop(tid, None)
        self._approaching.discard(tid)
        self._resolved.discard(tid)


# ======================= หมวกกันน็อก =======================
def _norm(s):
    return " ".join(str(s).lower().replace("_", " ").replace("-", " ").split())


def classify_helmet_name(name, yes_names, no_names):
    """ชื่อคลาสของโมเดลหมวก -> 'no' (ไม่สวม) / 'yes' (สวม) / None (ไม่เกี่ยว)"""
    n = _norm(name)
    no_set = {_norm(x) for x in no_names}
    yes_set = {_norm(x) for x in yes_names}
    if n in no_set or n.startswith("no ") or n.startswith("without") or "no helmet" in n or "without helmet" in n:
        return "no"
    if n in yes_set or "helmet" in n:
        return "yes"
    return None


def _area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def match_riders(moto_box, person_boxes):
    """คนที่นั่งอยู่บนมอเตอร์ไซค์คันนี้: ซ้อนทับกรอบมอเตอร์ไซค์มาก และกึ่งกลางอยู่ในแนวเดียวกัน"""
    mx1, my1, mx2, my2 = moto_box
    mw = mx2 - mx1
    riders = []
    for p in person_boxes:
        ix1, iy1 = max(mx1, p[0]), max(my1, p[1])
        ix2, iy2 = min(mx2, p[2]), min(my2, p[3])
        inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
        pa = _area(p)
        cx = (p[0] + p[2]) / 2
        if pa > 0 and inter / pa >= 0.3 and mx1 - 0.2 * mw <= cx <= mx2 + 0.2 * mw:
            riders.append(p)
    return riders


def union_region(moto_box, riders, frame_shape, pad=0.1):
    xs1 = [moto_box[0]] + [r[0] for r in riders]
    ys1 = [moto_box[1]] + [r[1] for r in riders]
    xs2 = [moto_box[2]] + [r[2] for r in riders]
    ys2 = [moto_box[3]] + [r[3] for r in riders]
    x1, y1, x2, y2 = min(xs1), min(ys1), max(xs2), max(ys2)
    w, h = x2 - x1, y2 - y1
    ih, iw = frame_shape[:2]
    return (
        max(0, int(x1 - pad * w)), max(0, int(y1 - pad * h)),
        min(iw, int(x2 + pad * w)), min(ih, int(y2 + pad * h)),
    )


class HelmetChecker:
    """ตรวจหมวกของมอเตอร์ไซค์แต่ละคัน หลายครั้งแล้วโหวต ตัดสินครั้งเดียวต่อคัน
    model = โมเดล YOLO ที่เทรนให้แยก "สวมหมวก/ไม่สวมหมวก" (ส่งเข้ามา)
    """

    def __init__(self, model, conf=0.4, yes_names=("helmet", "with helmet"),
                 no_names=("no helmet", "without helmet", "head"), max_samples=6, min_samples=3,
                 no_ratio=0.6, sample_gap_sec=0.3, min_box_h=50):
        self.model = model
        self.conf = conf
        self.yes_names = yes_names
        self.no_names = no_names
        self.max_samples = max_samples
        self.min_samples = min_samples
        self.no_ratio = no_ratio
        self.gap = sample_gap_sec
        self.min_box_h = min_box_h
        self._votes = defaultdict(list)
        self._last_t = {}
        self._decided = {}

    def describe_classes(self):
        names = getattr(self.model, "names", {}) or {}
        return {i: (n, classify_helmet_name(n, self.yes_names, self.no_names)) for i, n in names.items()}

    def maybe_check(self, frame, t, tid, moto_box, person_boxes):
        """คืน 'no' / 'yes' เมื่อตัดสินได้ (ครั้งเดียวต่อคัน) ไม่งั้น None"""
        if tid in self._decided:
            return None
        if moto_box[3] - moto_box[1] < self.min_box_h:
            return None
        if t - self._last_t.get(tid, -1e9) < self.gap:
            return None
        self._last_t[tid] = t

        riders = match_riders(moto_box, person_boxes)
        x1, y1, x2, y2 = union_region(moto_box, riders, frame.shape)
        crop = frame[y1:y2, x1:x2]
        if crop.size == 0:
            return None
        res = self.model.predict(crop, conf=self.conf, verbose=False)[0]
        names = res.names
        labels = [classify_helmet_name(names[c], self.yes_names, self.no_names)
                  for c in res.boxes.cls.int().cpu().tolist()]
        if "no" in labels:
            vote = "no"
        elif "yes" in labels:
            vote = "yes"
        else:
            return None

        votes = self._votes[tid]
        votes.append(vote)
        n = len(votes)
        if n < self.min_samples:
            return None
        no_frac = votes.count("no") / n
        if no_frac >= self.no_ratio:
            decision = "no"
        elif (1 - no_frac) >= self.no_ratio:
            decision = "yes"
        elif n >= self.max_samples:
            decision = "no" if no_frac >= 0.5 else "yes"
        else:
            return None
        self._decided[tid] = decision
        return decision

    def forget(self, tid):
        self._votes.pop(tid, None)
        self._last_t.pop(tid, None)
        self._decided.pop(tid, None)
