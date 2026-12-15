"""หัวใจของระบบ: แปลงตำแหน่งพิกเซล -> เมตร แล้วคำนวณความเร็ว
ไฟล์นี้ไม่ต้องใช้ YOLO จึงเทสต์แยกได้ง่าย (ดู test_speed_core.py)
"""
import json
from collections import defaultdict, deque

import cv2
import numpy as np


class Calibration:
    """สี่เหลี่ยมบนถนน 4 มุม (พิกเซล) ที่รู้ขนาดจริง (เมตร)

    ลำดับมุม: 1 ไกลซ้าย, 2 ไกลขวา, 3 ใกล้ขวา, 4 ใกล้ซ้าย
    width_m  = ระยะ 1->2 (ขวางถนน)
    length_m = ระยะ 2->3 (ตามแนวถนน)
    """

    def __init__(self, image_points, width_m, length_m):
        self.image_points = np.asarray(image_points, dtype=np.float32).reshape(4, 2)
        self.width_m = float(width_m)
        self.length_m = float(length_m)
        world = np.array(
            [[0, 0], [self.width_m, 0], [self.width_m, self.length_m], [0, self.length_m]],
            dtype=np.float32,
        )
        self.H = cv2.getPerspectiveTransform(self.image_points, world)
        self._H_inv = np.linalg.inv(self.H)
        self._roi = self.image_points.reshape(-1, 1, 2)

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return cls(d["image_points"], d["width_m"], d["length_m"])

    def save(self, path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "image_points": self.image_points.tolist(),
                    "width_m": self.width_m,
                    "length_m": self.length_m,
                },
                f,
                indent=2,
            )

    def to_world(self, x, y):
        pt = np.array([[[x, y]]], dtype=np.float32)
        wx, wy = cv2.perspectiveTransform(pt, self.H)[0][0]
        return float(wx), float(wy)

    def to_image(self, wx, wy):
        pt = np.array([[[wx, wy]]], dtype=np.float32)
        x, y = cv2.perspectiveTransform(pt, self._H_inv.astype(np.float32))[0][0]
        return float(x), float(y)

    def contains(self, x, y):
        return cv2.pointPolygonTest(self._roi, (float(x), float(y)), False) >= 0

    @property
    def polygon_int(self):
        return self.image_points.astype(np.int32).reshape(-1, 1, 2)


class SpeedEstimator:
    """เก็บตำแหน่ง (เมตร) ของรถแต่ละคันย้อนหลัง window_sec วินาที
    แล้วหาความเร็วจากเส้นตรงที่พอดีที่สุด (least squares) เพื่อลดสัญญาณรบกวนของกรอบ
    วัดเฉพาะตอนรถอยู่ในสี่เหลี่ยมที่ calibrate เท่านั้น
    """

    def __init__(self, calibration, window_sec=0.8, min_points=5, max_age_sec=2.0, max_kmh=250.0):
        self.cal = calibration
        self.window = window_sec
        self.min_points = min_points
        self.max_age = max_age_sec
        self.max_kmh = max_kmh
        self._pts = {}
        self._last_seen = {}
        self._vel = {}

    def update(self, track_id, x_px, y_px, t):
        """ใส่ตำแหน่งพิกเซล (จุดกลางขอบล่างของกรอบ) ณ เวลา t (วินาที)
        คืนความเร็ว km/h หรือ None ถ้ายังวัดไม่ได้"""
        self._last_seen[track_id] = t
        if not self.cal.contains(x_px, y_px):
            return None
        wx, wy = self.cal.to_world(x_px, y_px)
        dq = self._pts.setdefault(track_id, deque())
        dq.append((t, wx, wy))
        while dq and t - dq[0][0] > self.window:
            dq.popleft()
        if len(dq) < self.min_points:
            return None
        ts = np.array([p[0] for p in dq])
        if ts[-1] - ts[0] < self.window * 0.5:
            return None
        xs = np.array([p[1] for p in dq])
        ys = np.array([p[2] for p in dq])
        vx = np.polyfit(ts, xs, 1)[0]
        vy = np.polyfit(ts, ys, 1)[0]
        kmh = float(np.hypot(vx, vy) * 3.6)
        if kmh > self.max_kmh:
            return None
        self._vel[track_id] = (float(vx), float(vy))
        return kmh

    def velocity(self, track_id):
        """ความเร็วล่าสุดเป็นเวกเตอร์ (vx, vy) หน่วย m/s ในพิกัดถนน หรือ None
        vy > 0 = วิ่งเข้าหากล้อง (จากขอบไกลไปขอบใกล้ของสี่เหลี่ยมที่ calibrate)"""
        return self._vel.get(track_id)

    def cleanup(self, now):
        """ลบรถที่หายไปนานแล้ว คืนรายการ id ที่ถูกลบ"""
        gone = [tid for tid, ts in self._last_seen.items() if now - ts > self.max_age]
        for tid in gone:
            self._pts.pop(tid, None)
            self._last_seen.pop(tid, None)
            self._vel.pop(tid, None)
        return gone

    def reset(self):
        """ล้างทุกคัน (ใช้ตอนกล้องหลุดแล้วกลับมา เพราะตำแหน่งเก่าใช้ต่อไม่ได้) คืนรายการ id ที่ถูกลบ"""
        gone = list(self._last_seen)
        self._pts.clear()
        self._last_seen.clear()
        self._vel.clear()
        return gone


class ViolationJudge:
    """ตัดสินว่าเป็นรถเกินกำหนดจริงไหม: ต้องเกิน (limit + tolerance) ต่อเนื่อง min_hits ครั้ง
    และรายงานแต่ละคัน (track) แค่ครั้งเดียว"""

    def __init__(self, limit_kmh, tolerance_kmh=0.0, min_hits=5):
        self.limit = float(limit_kmh)
        self.threshold = float(limit_kmh) + float(tolerance_kmh)
        self.min_hits = int(min_hits)
        self._hits = defaultdict(list)
        self._reported = set()

    def check(self, track_id, speed):
        """คืนความเร็วเฉลี่ยที่จะรายงาน ถ้าเข้าเงื่อนไข ไม่งั้นคืน None"""
        if speed is None or track_id in self._reported:
            return None
        if speed > self.threshold:
            self._hits[track_id].append(speed)
            if len(self._hits[track_id]) >= self.min_hits:
                hits = self._hits.pop(track_id)
                self._reported.add(track_id)
                return sum(hits[-self.min_hits:]) / self.min_hits
        else:
            self._hits.pop(track_id, None)
        return None

    def forget(self, track_id):
        self._hits.pop(track_id, None)
        self._reported.discard(track_id)
