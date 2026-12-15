"""เทสต์กฎทางม้าลาย / หมวกกันน็อก / เบลอ / ฐานข้อมูล ด้วยข้อมูลจำลอง (ไม่ต้องใช้ YOLO)
รัน: python test_rules.py
"""
import os
import sqlite3
import tempfile

import numpy as np

import privacy
import storage
from rules import CrosswalkMonitor, HelmetChecker, classify_helmet_name, match_riders
from speed_core import Calibration, SpeedEstimator

cal = Calibration([(300, 200), (500, 200), (700, 600), (100, 600)], width_m=7, length_m=20)
CW_WORLD = [(0.5, 10), (6.5, 10), (6.5, 12), (0.5, 12)]
CW_PX = [cal.to_image(x, y) for x, y in CW_WORLD]
PED_FOOT = cal.to_image(3.5, 11)


def run_car(y0, speed_of_y, direction=1, ped=lambda t: True, fps=30, yield_kmh=15):
    """จำลองรถวิ่งตามแนวถนน คืนผลลัพธ์แรกจาก CrosswalkMonitor"""
    mon = CrosswalkMonitor(cal, CW_PX, yield_kmh=yield_kmh)
    est = SpeedEstimator(cal)
    t, y, out = 0.0, y0, None
    while 0.0 < y < 20.0 and t < 12:
        px, py = cal.to_image(3.5, y)
        speed = est.update(1, px, py, t)
        mon.pedestrian_present([PED_FOOT] if ped(t) else [], t)
        if cal.contains(px, py):
            res = mon.update(t, 1, 3.5, y, speed)
            if res and out is None:
                out = res
        v = speed_of_y(y) / 3.6
        y += direction * v / fps
        t += 1 / fps
    return out


def test_crosswalk_not_yielded():
    out = run_car(0.5, lambda y: 40)
    assert out and out[0] == "not_yielded" and out[1] > 30, out


def test_crosswalk_yielded_when_slowing():
    # วิ่ง 30 km/h แล้วชะลอลงเหลือ 5 km/h ก่อนถึงทางม้าลาย (ขอบที่ y=10)
    def prof(y):
        if y < 3:
            return 30
        return max(5, 30 - (y - 3) * 6)  # ลดลงเรื่อยๆ ถึง 5 km/h ที่ y~7.2
    out = run_car(0.5, prof)
    assert out and out[0] == "yielded" and out[1] <= 15, out


def test_crosswalk_ignores_when_no_pedestrian():
    assert run_car(0.5, lambda y: 40, ped=lambda t: False) is None


def test_crosswalk_ignores_after_pedestrian_left():
    # คนออกจากทางม้าลายตั้งแต่ต้น (หมดช่วงผ่อนผัน 1.5 วินาที) ก่อนรถ 18 km/h จะถึงทางม้าลาย
    assert run_car(0.5, lambda y: 18, ped=lambda t: t < 0.1) is None


def test_crosswalk_ignores_car_moving_away_slowly():
    assert run_car(13.0, lambda y: 8, direction=+1) is None


def test_classify_helmet_names():
    yes, no = ["helmet", "with helmet"], ["no helmet", "without helmet", "head"]
    assert classify_helmet_name("With Helmet", yes, no) == "yes"
    assert classify_helmet_name("Helmet", yes, no) == "yes"
    assert classify_helmet_name("No Helmet", yes, no) == "no"
    assert classify_helmet_name("Without_Helmet", yes, no) == "no"
    assert classify_helmet_name("head", yes, no) == "no"
    assert classify_helmet_name("person", yes, no) is None


def test_match_riders():
    moto = (100, 200, 200, 320)
    rider = (120, 130, 180, 290)       # นั่งทับมอเตอร์ไซค์
    bystander = (400, 130, 460, 290)   # ยืนไกล
    assert match_riders(moto, [rider, bystander]) == [rider]


class _T:
    def __init__(self, a): self.a = np.array(a)
    def int(self): return self
    def cpu(self): return self
    def tolist(self): return self.a.tolist()


class _Res:
    def __init__(self, names, cls): self.names, self.boxes = names, type("B", (), {"cls": _T(cls)})()


class _StubHelmetModel:
    names = {0: "Helmet", 1: "No Helmet"}

    def __init__(self, script): self.script, self.i = script, 0

    def predict(self, crop, conf, verbose):
        cls = self.script[min(self.i, len(self.script) - 1)]
        self.i += 1
        return [_Res(self.names, cls)]


def _drive(script):
    chk = HelmetChecker(_StubHelmetModel(script), min_box_h=50)
    frame = np.zeros((400, 400, 3), np.uint8)
    out = None
    for k in range(12):
        r = chk.maybe_check(frame, k * 0.4, 5, (100, 200, 200, 320), [(120, 130, 180, 290)])
        out = out or r
    return out, chk


def test_helmet_voting():
    assert _drive([[1]] * 8)[0] == "no"
    assert _drive([[0]] * 8)[0] == "yes"
    assert _drive([[0], [0], [1], [0], [0], [0]])[0] == "yes"       # พลาด 1 ครั้งไม่เป็นไร
    assert _drive([[1], [1], [0], [1], [1], [1]])[0] == "no"
    out, chk = _drive([[]] * 8)                                       # ไม่เจออะไรเลย -> ไม่ตัดสิน
    assert out is None
    out, chk = _drive([[1]] * 8)
    assert chk.maybe_check(np.zeros((400, 400, 3), np.uint8), 99, 5, (100, 200, 200, 320), []) is None  # ตัดสินแล้วไม่ซ้ำ


def test_helmet_skips_tiny_motorcycle():
    chk = HelmetChecker(_StubHelmetModel([[1]]), min_box_h=50)
    assert chk.maybe_check(np.zeros((400, 400, 3), np.uint8), 0, 1, (10, 10, 30, 40), []) is None
    assert chk.model.i == 0


def test_privacy_blur():
    rng = np.random.default_rng(0)
    img = rng.integers(0, 255, (300, 300, 3), dtype=np.uint8)
    orig = img.copy()
    out = privacy.blur_detections(img, [{"name": "car", "box": (50, 50, 250, 250)}])
    assert (img == orig).all()                                  # ไม่แตะภาพต้นฉบับ
    assert (out[:40] == orig[:40]).all() and (out[:, :40] == orig[:, :40]).all()   # นอกกรอบไม่เปลี่ยน
    top = out[60:130, 60:240]
    assert not (top == orig[60:130, 60:240]).all()              # ส่วนบน (คนขับ) ถูกเบลอ
    assert top.std() < orig[60:130, 60:240].std() * 0.6         # และเรียบกว่าเดิมมาก
    plate = out[220:245, 100:200]
    assert plate.std() < orig[220:245, 100:200].std() * 0.6     # แถบป้ายทะเบียนถูกเบลอ
    person = privacy.blur_detections(img, [{"name": "person", "box": (100, 100, 160, 260)}])
    assert not (person[105:140, 105:155] == orig[105:140, 105:155]).all()


def test_storage_migration_and_purge():
    with tempfile.TemporaryDirectory() as d:
        db = os.path.join(d, "old.db")
        conn = sqlite3.connect(db)
        conn.execute("""CREATE TABLE violations (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
            track_id INTEGER, vehicle TEXT, speed_kmh REAL NOT NULL, limit_kmh REAL NOT NULL, image_path TEXT,
            crop_path TEXT, source TEXT, sent INTEGER DEFAULT 0, status TEXT DEFAULT 'new')""")
        conn.execute("INSERT INTO violations (ts, vehicle, speed_kmh, limit_kmh, image_path) "
                     "VALUES ('2026-12-01 10:00:00','car',50,30,'violations/old.jpg')")
        conn.commit(); conn.close()

        c = storage.connect(db)
        row = c.execute("SELECT kind, image_path, raw_path FROM violations").fetchone()
        c.close()
        assert row == ("speed", None, "violations/old.jpg"), row   # ภาพเก่า (ไม่เบลอ) ถูกย้ายไปเป็น "ภาพจริง"

        # ย้ายซ้ำไม่ทำให้ข้อมูลใหม่เสีย
        raw = os.path.join(d, "r.jpg"); open(raw, "w").close()
        vid = storage.insert_violation(db, ts="2020-01-01 00:00:00", vehicle="car", speed_kmh=0, limit_kmh=30,
                                       image_path="b.jpg", raw_path=raw, kind="no_helmet",
                                       created_at="2020-01-01 00:00:00")  # อายุภาพนับจากเวลาที่บันทึก
        storage.connect(db).close()
        c = storage.connect(db)
        assert c.execute("SELECT image_path FROM violations WHERE id=?", (vid,)).fetchone()[0] == "b.jpg"
        c.close()

        storage.insert_passage(db, ts="2026-12-10 08:00:00", vehicle="car", max_kmh=40, median_kmh=35, over_limit=1)
        storage.log_access(db, "เจ้าหน้าที่ A", vid)
        assert storage.purge_raw(db, 30) >= 1
        assert not os.path.exists(raw)
        c = storage.connect(db)
        assert c.execute("SELECT raw_path FROM violations WHERE id=?", (vid,)).fetchone()[0] is None
        assert c.execute("SELECT staff FROM access_log").fetchone()[0] == "เจ้าหน้าที่ A"
        assert c.execute("SELECT COUNT(*) FROM passages").fetchone()[0] == 1
        c.close()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
