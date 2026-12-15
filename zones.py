"""กฎตามโซนที่วาดเองบนภาพ (ตั้งค่าด้วย calibrate_zones.py เก็บใน zones.json)

one_way     ช่องทาง/ถนนเดินรถทางเดียว + ลูกศรทิศที่อนุญาต  -> จับ "รถย้อนศร"
            (ต้องอยู่ในโซนวัดความเร็วสีเหลือง เพราะใช้ความเร็วเป็นเมตร/วินาที)
sidewalk    ทางเท้า                                           -> จับ "ขี่/ขับบนทางเท้า" (ต้องเคลื่อนที่ ไม่ใช่จอดนิ่ง)
no_parking  ที่ห้ามจอด เช่น ขอบทางแดงขาว หน้าประตู ป้ายรถเมล์  -> จับ "จอดนานเกินกำหนด"

ทุกคลาสไม่ผูกกับ YOLO รับแค่ตำแหน่ง/เวลา จึงเทสต์ด้วยข้อมูลจำลองได้ (ดู test_zones.py)
ทุกกฎรายงานรถแต่ละคันครั้งเดียว และผลทั้งหมดต้องให้เจ้าหน้าที่ตรวจก่อนเสมอ
"""
import json
import math

import cv2
import numpy as np

ZONE_TYPES = ("one_way", "sidewalk", "no_parking")


class Zone:
    def __init__(self, name, type, points, arrow=None, max_stop_sec=None):
        if type not in ZONE_TYPES:
            raise ValueError(f"unknown zone type: {type}")
        pts = np.asarray(points, dtype=np.float32).reshape(-1, 2)
        if len(pts) < 3:
            raise ValueError(f"zone {name!r} needs at least 3 points")
        if type == "one_way" and (arrow is None or len(arrow) != 2):
            raise ValueError(f"one_way zone {name!r} needs an arrow [[x_tail, y_tail], [x_head, y_head]]")
        self.name = str(name)
        self.type = type
        self.points = pts
        self.poly = pts.reshape(-1, 1, 2)
        self.arrow = [tuple(map(float, p)) for p in arrow] if arrow is not None else None
        self.max_stop_sec = float(max_stop_sec) if max_stop_sec else None

    def contains(self, x, y):
        return cv2.pointPolygonTest(self.poly, (float(x), float(y)), False) >= 0

    def to_dict(self):
        d = {"name": self.name, "type": self.type, "points": self.points.round(1).tolist()}
        if self.arrow:
            d["arrow"] = [list(p) for p in self.arrow]
        if self.max_stop_sec:
            d["max_stop_sec"] = self.max_stop_sec
        return d

    @classmethod
    def from_dict(cls, d):
        return cls(d.get("name", d["type"]), d["type"], d["points"], d.get("arrow"), d.get("max_stop_sec"))


def load_zones(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return [Zone.from_dict(z) for z in data.get("zones", [])]


def save_zones(path, zones):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"zones": [z.to_dict() for z in zones]}, f, ensure_ascii=False, indent=2)


def _find(zones, x, y):
    for z in zones:
        if z.contains(x, y):
            return z
    return None


def _center(b):
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def _iou(a, b):
    ix1, iy1, ix2, iy2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


# ======================= รถย้อนศร =======================
class WrongWayMonitor:
    """รถในโซน one_way ที่วิ่ง "สวนลูกศร" เร็วกว่า min_kmh ต่อเนื่อง min_hits ครั้ง
    และเคลื่อนที่สวนทางได้ระยะรวมอย่างน้อย min_dist_m เมตร (กันกรอบสั่นตอนรถจอดนิ่ง)"""

    def __init__(self, zones, cal, min_kmh=8.0, min_hits=5, min_dist_m=4.0):
        self.zones = [z for z in zones if z.type == "one_way"]
        self.cal = cal
        self.min_kmh = float(min_kmh)
        self.min_hits = int(min_hits)
        self.min_dist = float(min_dist_m)
        self._dir = {}
        for z in self.zones:
            (tx, ty), (hx, hy) = z.arrow
            ax, ay = cal.to_world(tx, ty)
            bx, by = cal.to_world(hx, hy)
            n = math.hypot(bx - ax, by - ay)
            if n < 1e-6:
                raise ValueError(f"arrow of zone {z.name!r} is too short")
            self._dir[z.name] = ((bx - ax) / n, (by - ay) / n)
        self._st = {}
        self._reported = set()

    def update(self, tid, foot_px, world_xy, speed_kmh, velocity_mps):
        """เรียกทุกเฟรม คืน (ชื่อโซน, ความเร็วสวนทาง km/h) ครั้งเดียวต่อคัน หรือ None"""
        if tid in self._reported:
            return None
        zone = _find(self.zones, *foot_px)
        st = self._st.get(tid)
        if zone is None:
            self._st.pop(tid, None)
            return None
        if st is None or st["zone"] != zone.name:
            st = self._st[tid] = {"zone": zone.name, "hits": 0, "start": None, "speeds": []}
        if speed_kmh is None or velocity_mps is None:
            return None  # วัดไม่ได้เฟรมนี้ ไม่นับและไม่ล้าง
        ux, uy = self._dir[zone.name]
        along_kmh = (velocity_mps[0] * ux + velocity_mps[1] * uy) * 3.6
        if -along_kmh >= self.min_kmh:
            st["hits"] += 1
            st["speeds"].append(-along_kmh)
            if st["start"] is None:
                st["start"] = world_xy
            moved = (st["start"][0] - world_xy[0]) * ux + (st["start"][1] - world_xy[1]) * uy
            if st["hits"] >= self.min_hits and moved >= self.min_dist:
                self._reported.add(tid)
                self._st.pop(tid, None)
                sp = st["speeds"][-self.min_hits:]
                return zone.name, sum(sp) / len(sp)
        elif along_kmh >= self.min_kmh:
            st.update(hits=0, start=None, speeds=[])  # วิ่งตามทิศปกติ
        return None

    def forget(self, tid):
        self._st.pop(tid, None)
        self._reported.discard(tid)


# ======================= ขี่บนทางเท้า =======================
class SidewalkMonitor:
    """ล้อรถ (จุดกลางขอบล่างกรอบ) อยู่บนทางเท้าต่อเนื่อง min_sec วินาที และเคลื่อนที่ไปได้
    อย่างน้อย min_move_ratio เท่าของความสูงกรอบ (แยกจากรถที่จอดนิ่งบนทางเท้า)
    gap_sec = ยอมให้หลุดออกจากโซนสั้นๆ ได้ (กรอบกระตุก)"""

    def __init__(self, zones, min_sec=1.0, min_move_ratio=0.6, gap_sec=0.5):
        self.zones = [z for z in zones if z.type == "sidewalk"]
        self.min_sec = float(min_sec)
        self.min_move = float(min_move_ratio)
        self.gap = float(gap_sec)
        self._st = {}
        self._reported = set()

    def update(self, tid, t, foot_px, box_h):
        """คืน (ชื่อโซน, วินาทีที่อยู่บนทางเท้า) ครั้งเดียวต่อคัน หรือ None"""
        if tid in self._reported:
            return None
        zone = _find(self.zones, *foot_px)
        st = self._st.get(tid)
        if zone is None:
            if st is not None and t - st["last_in"] > self.gap:
                self._st.pop(tid, None)
            return None
        if st is None or st["zone"] != zone.name:
            st = self._st[tid] = {"zone": zone.name, "enter_t": t, "enter": foot_px, "last_in": t, "max_move": 0.0}
        st["last_in"] = t
        move = math.hypot(foot_px[0] - st["enter"][0], foot_px[1] - st["enter"][1])
        st["max_move"] = max(st["max_move"], move)
        if t - st["enter_t"] >= self.min_sec and st["max_move"] >= self.min_move * max(box_h, 1.0):
            self._reported.add(tid)
            self._st.pop(tid, None)
            return zone.name, t - st["enter_t"]
        return None

    def forget(self, tid):
        self._st.pop(tid, None)
        self._reported.discard(tid)


# ======================= จอดในที่ห้ามจอด =======================
class NoParkingMonitor:
    """รถหยุดนิ่งในโซน no_parking นานเกิน max_stop_sec (ตั้งต่อโซนได้)

    "นิ่ง" = จุดกึ่งกลางกรอบขยับไม่เกิน move_tol เท่าของความสูงกรอบจากตำแหน่งที่เริ่มนับ
    รถที่จอดนานๆ มักถูก tracker เปลี่ยนเลข id (มีคนเดินบัง แสงเปลี่ยน) จึงจำ "รถที่เพิ่งหายไป"
    ไว้ ghost_ttl_sec วินาที ถ้ามีรถ id ใหม่โผล่ตรงเดิม (กรอบทับกัน >= iou_match) จะนับเวลาต่อจากเดิม
    แต่รถ id นั้นต้อง "ถูกเห็นนิ่งเอง" อย่างน้อย min_seen_sec วินาทีก่อนรายงาน (กันรถอีกคันที่แค่ขับผ่านจุดเดิม)
    """

    def __init__(self, zones, default_max_stop_sec=180.0, move_tol=0.3, ghost_ttl_sec=30.0, iou_match=0.5,
                 min_seen_sec=5.0):
        self.zones = [z for z in zones if z.type == "no_parking"]
        self.default_max = float(default_max_stop_sec)
        self.move_tol = float(move_tol)
        self.ghost_ttl = float(ghost_ttl_sec)
        self.iou_match = float(iou_match)
        self.min_seen = float(min_seen_sec)
        self._st = {}
        self._ghosts = []

    def limit_for(self, zone):
        return zone.max_stop_sec or self.default_max

    def update(self, tid, t, foot_px, box):
        """คืน (ชื่อโซน, วินาทีที่จอด) ครั้งเดียวต่อการจอดหนึ่งครั้ง หรือ None"""
        zone = _find(self.zones, *foot_px)
        if zone is None:
            self._st.pop(tid, None)
            return None
        st = self._st.get(tid)
        if st is None or st["zone"] != zone.name:
            st = self._adopt_ghost(t, box, zone.name) or {"zone": zone.name, "since": t, "anchor": box,
                                                           "reported": False}
            st["seen"] = t  # เวลาที่รถ id นี้เริ่มถูกเห็นนิ่งเอง
            self._st[tid] = st
        h = max(box[3] - box[1], 1.0)
        (cx, cy), (ax, ay) = _center(box), _center(st["anchor"])
        if math.hypot(cx - ax, cy - ay) > self.move_tol * h:
            st.update(since=t, seen=t, anchor=box, reported=False)  # ขยับ = เริ่มนับใหม่
            return None
        dur = t - st["since"]
        limit = self.limit_for(zone)
        if not st["reported"] and dur >= limit and t - st["seen"] >= min(self.min_seen, limit):
            st["reported"] = True
            return zone.name, dur
        return None

    def _adopt_ghost(self, t, box, zone_name):
        self._ghosts = [g for g in self._ghosts if t - g["t_lost"] <= self.ghost_ttl]
        best, best_iou = None, self.iou_match
        for g in self._ghosts:
            if g["zone"] != zone_name:
                continue
            v = _iou(box, g["anchor"])
            if v >= best_iou:
                best, best_iou = g, v
        if best is None:
            return None
        self._ghosts.remove(best)
        return {k: best[k] for k in ("zone", "since", "anchor", "reported")}

    def forget(self, tid, t=None):
        st = self._st.pop(tid, None)
        if st is not None and t is not None:
            self._ghosts.append(dict(st, t_lost=t))

    def clear_ghosts(self):
        """ลืมรถที่เพิ่งหายไปทั้งหมด (ใช้หลังกล้องหลุด เพราะไม่เห็นว่าช่วงนั้นรถยังจอดอยู่ไหม)"""
        self._ghosts.clear()

    def parked_info(self, tid, t):
        """สำหรับวาดบนจอ: (วินาทีที่จอด, ลิมิต) ของรถคันนี้ ถ้ากำลังนับอยู่"""
        st = self._st.get(tid)
        if st is None:
            return None
        zone = next(z for z in self.zones if z.name == st["zone"])
        return t - st["since"], self.limit_for(zone)
