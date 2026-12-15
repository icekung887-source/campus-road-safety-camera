"""เทสต์กฎโซน (ย้อนศร / ทางเท้า / ห้ามจอด) ด้วยข้อมูลจำลอง (ไม่ต้องใช้ YOLO หรือวิดีโอ)
รัน: python test_zones.py
"""
import os
import tempfile

from speed_core import Calibration, SpeedEstimator
from zones import NoParkingMonitor, SidewalkMonitor, WrongWayMonitor, Zone, load_zones, save_zones

cal = Calibration([(300, 200), (500, 200), (700, 600), (100, 600)], width_m=7, length_m=20)


def world_poly(x0, y0, x1, y1):
    return [cal.to_image(x, y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]


# ถนนทั้งเส้นเป็นทางเดียว ลูกศรชี้เข้าหากล้อง (y เพิ่มขึ้น)
ONE_WAY = Zone("one_way_1", "one_way", world_poly(0, 1, 7, 19), arrow=[cal.to_image(3.5, 5), cal.to_image(3.5, 15)])


def drive(speed_kmh, direction, y0, fps=30, seconds=4, jitter=0.0, mon=None):
    """จำลองรถวิ่งตามแนวถนน คืนผลแรกของ WrongWayMonitor"""
    mon = mon or WrongWayMonitor([ONE_WAY], cal)
    est = SpeedEstimator(cal)
    y, out = y0, None
    for k in range(int(fps * seconds)):
        t = k / fps
        yy = y + (jitter if k % 2 else -jitter)
        px, py = cal.to_image(3.5, yy)
        sp = est.update(1, px, py, t)
        if cal.contains(px, py):
            vel = est.velocity(1) if sp is not None else None
            res = mon.update(1, (px, py), cal.to_world(px, py), sp, vel)
            out = out or res
        y += direction * speed_kmh / 3.6 / fps
        if not 0.5 < y < 19.5:
            break
    return out


def test_wrong_way_detected():
    out = drive(30, -1, 18)
    assert out and out[0] == "one_way_1" and 25 < out[1] < 35, out


def test_correct_direction_ignored():
    assert drive(30, +1, 2) is None


def test_slow_reverse_and_parked_jitter_ignored():
    assert drive(4, -1, 18) is None                   # ถอยช้าๆ (ต่ำกว่า 8 km/h)
    assert drive(0, -1, 10, jitter=0.15) is None      # จอดนิ่ง กรอบสั่น


def test_wrong_way_reported_once():
    mon = WrongWayMonitor([ONE_WAY], cal)
    assert drive(30, -1, 18, mon=mon) is not None
    assert drive(30, -1, 18, mon=mon) is None          # คันเดิม (id เดิม) ไม่รายงานซ้ำ
    mon.forget(1)
    assert drive(30, -1, 18, mon=mon) is not None


def test_two_way_road_with_lanes():
    left = Zone("left", "one_way", world_poly(0, 1, 3.5, 19), arrow=[cal.to_image(1.7, 15), cal.to_image(1.7, 5)])
    right = Zone("right", "one_way", world_poly(3.5, 1, 7, 19), arrow=[cal.to_image(5.2, 5), cal.to_image(5.2, 15)])

    def run(x, direction, y0):
        mon = WrongWayMonitor([left, right], cal)
        est = SpeedEstimator(cal)
        y, out = y0, None
        for k in range(120):
            px, py = cal.to_image(x, y)
            sp = est.update(1, px, py, k / 30)
            res = mon.update(1, (px, py), (x, y), sp, est.velocity(1) if sp is not None else None)
            out = out or res
            y += direction * 30 / 3.6 / 30
            if not 1.5 < y < 18.5:
                break
        return out

    assert run(5.2, +1, 2) is None                    # เลนขวา วิ่งเข้าหากล้อง = ถูก
    assert run(1.7, -1, 18) is None                   # เลนซ้าย วิ่งออกจากกล้อง = ถูก
    assert run(1.7, +1, 2)[0] == "left"               # เลนซ้ายแต่วิ่งเข้าหากล้อง = ย้อนศร


SIDEWALK = Zone("sidewalk_1", "sidewalk", [(600, 300), (900, 300), (900, 600), (600, 600)])


def test_riding_on_sidewalk():
    mon = SidewalkMonitor([SIDEWALK])
    out = None
    for k in range(60):                                # เคลื่อนที่ 4 px/เฟรม ที่ 30 fps
        out = out or mon.update(7, k / 30, (650, 320 + 4 * k), box_h=80)
    assert out and out[0] == "sidewalk_1" and out[1] >= 1.0, out


def test_parked_on_sidewalk_is_not_riding():
    mon = SidewalkMonitor([SIDEWALK])
    assert all(mon.update(7, k / 30, (700 + (k % 2), 450), box_h=80) is None for k in range(300))


def test_brief_touch_of_sidewalk_ignored():
    mon = SidewalkMonitor([SIDEWALK])
    out = None
    for k in range(90):                                # แตะขอบทางเท้า 0.3 วินาที แล้วกลับลงถนน
        x = 610 if 30 <= k < 39 else 550
        out = out or mon.update(7, k / 30, (x, 300 + 4 * k), box_h=80)
    assert out is None


NOPARK = Zone("no_parking_1", "no_parking", [(0, 400), (300, 400), (300, 600), (0, 600)])
CAR = (100, 420, 220, 520)
FOOT = (160, 520)


def test_no_parking_after_limit_once():
    mon = NoParkingMonitor([NOPARK], default_max_stop_sec=180)
    hits = [(t, mon.update(1, t, FOOT, CAR)) for t in range(0, 400, 2)]
    got = [(t, r) for t, r in hits if r]
    assert len(got) == 1 and got[0][0] == 180 and got[0][1][0] == "no_parking_1", got


def test_per_zone_limit():
    z = Zone("gate", "no_parking", NOPARK.points, max_stop_sec=60)
    mon = NoParkingMonitor([z], default_max_stop_sec=180)
    got = [t for t in range(0, 100, 2) if mon.update(1, t, FOOT, CAR)]
    assert got == [60], got


def test_moving_vehicle_restarts_timer():
    mon = NoParkingMonitor([NOPARK], default_max_stop_sec=60)
    out = None
    for t in range(0, 300, 2):
        dx = (t // 40) * 40                            # ขยับทุก 40 วินาที (เช่น รถติดค่อยๆ ไหล)
        box = (CAR[0] + dx % 160, CAR[1], CAR[2] + dx % 160, CAR[3])
        out = out or mon.update(1, t, ((box[0] + box[2]) / 2, box[3]), box)
    assert out is None


def test_no_parking_survives_id_switch():
    mon = NoParkingMonitor([NOPARK], default_max_stop_sec=180, ghost_ttl_sec=30)
    for t in range(0, 100, 2):
        assert mon.update(1, t, FOOT, CAR) is None
    mon.forget(1, 100)                                 # tracker ทำ id หาย (คนเดินบัง)
    got = [t for t in range(110, 260, 2) if mon.update(2, t, FOOT, (102, 421, 221, 521))]
    assert got == [180], got                           # นับต่อจากเวลาเดิม ไม่เริ่มใหม่


def test_no_parking_ghost_expires():
    mon = NoParkingMonitor([NOPARK], default_max_stop_sec=180, ghost_ttl_sec=30)
    for t in range(0, 100, 2):
        mon.update(1, t, FOOT, CAR)
    mon.forget(1, 100)
    got = [t for t in range(200, 300, 2) if mon.update(2, t, FOOT, CAR)]
    assert got == [], got                              # หายไปนานเกิน 30 วินาที = ถือเป็นการจอดครั้งใหม่


def test_passing_car_does_not_inherit_parked_timer():
    mon = NoParkingMonitor([NOPARK], default_max_stop_sec=60, ghost_ttl_sec=30)
    for t in range(0, 50, 2):                          # รถ A จอด 48 วิ แล้วโดนบังจนหายไป
        mon.update(1, t, FOOT, CAR)
    mon.forget(1, 50)
    out = []
    for k, t in enumerate(range(62, 66)):              # รถ B ขับผ่านจุดเดิม (กรอบทับรถ A ตอนแรก แล้วขยับต่อ)
        box = (CAR[0], CAR[1] + 15 * k, CAR[2], CAR[3] + 15 * k)
        out.append(mon.update(2, t, ((box[0] + box[2]) / 2, box[3]), box))
    assert not any(out), out                           # ไม่ถูกนับว่าจอด 60 วิ ทั้งที่เพิ่งมาถึง


def test_no_parking_restarts_after_camera_outage():
    mon = NoParkingMonitor([NOPARK], default_max_stop_sec=30, ghost_ttl_sec=30)
    for t in range(0, 20, 2):
        mon.update(1, t, FOOT, CAR)
    mon.forget(1, 20)
    mon.clear_ghosts()                                 # กล้องหลุด 15 วิ แล้วกลับมา: ไม่รู้ว่าช่วงนั้นรถยังจอดอยู่ไหม
    got = [t for t in range(35, 80, 1) if mon.update(2, t, FOOT, CAR)]
    assert got == [65], got                            # นับใหม่จากตอนที่เห็นอีกครั้ง (35 + 30)


def test_zones_file_roundtrip_and_validation():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "zones.json")
        z3 = Zone("หน้าประตู 1", "no_parking", NOPARK.points, max_stop_sec=90)
        save_zones(p, [ONE_WAY, SIDEWALK, z3])
        back = load_zones(p)
        assert [z.type for z in back] == ["one_way", "sidewalk", "no_parking"]
        assert back[0].arrow and back[2].max_stop_sec == 90 and back[2].name == "หน้าประตู 1"
        assert back[1].contains(700, 400) and not back[1].contains(100, 100)
    for bad in (lambda: Zone("x", "one_way", NOPARK.points),          # ไม่มีลูกศร
                lambda: Zone("x", "sidewalk", [(0, 0), (1, 1)]),      # จุดไม่พอ
                lambda: Zone("x", "parking", NOPARK.points)):         # ประเภทผิด
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("expected ValueError")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
