"""เทสต์ตรรกะวัดความเร็วด้วยข้อมูลจำลอง (ไม่ต้องใช้ YOLO/วิดีโอ)  รัน: python test_speed_core.py"""
import numpy as np

from speed_core import Calibration, SpeedEstimator, ViolationJudge

# ถนนกว้าง 7 ม. ยาว 20 ม. มองจากกล้องเป็นสี่เหลี่ยมคางหมู
cal = Calibration([(300, 200), (500, 200), (700, 600), (100, 600)], width_m=7, length_m=20)


def simulate(true_kmh, fps=30, noise_px=0.0, seed=0):
    rng = np.random.default_rng(seed)
    v = true_kmh / 3.6
    est = SpeedEstimator(cal)
    speeds, t, y = [], 0.0, 0.5
    while y < 19.5:
        px, py = cal.to_image(3.5, y)
        px += rng.normal(0, noise_px)
        py += rng.normal(0, noise_px)
        s = est.update(1, px, py, t)
        if s is not None:
            speeds.append(s)
        t += 1 / fps
        y += v / fps
    return speeds


def test_world_roundtrip():
    wx, wy = cal.to_world(*cal.to_image(2.0, 5.0))
    assert abs(wx - 2.0) < 1e-3 and abs(wy - 5.0) < 1e-3


def test_clean_speed():
    for kmh in (20, 40, 60):
        s = simulate(kmh)
        assert s, f"no reading at {kmh}"
        assert abs(np.median(s) - kmh) / kmh < 0.01, (kmh, np.median(s))


def test_noisy_speed():
    for kmh in (30, 50):
        s = simulate(kmh, noise_px=2.0)
        err = abs(np.median(s) - kmh) / kmh
        print(f"  noise 2px, true {kmh} -> median {np.median(s):.1f} km/h (error {err:.1%})")
        assert err < 0.10


def test_outside_roi_not_measured():
    est = SpeedEstimator(cal)
    assert est.update(1, 5, 5, 0.0) is None


def test_judge():
    j = ViolationJudge(limit_kmh=30, tolerance_kmh=3, min_hits=3)
    assert j.check(1, 32) is None          # ไม่เกิน limit+tolerance
    assert j.check(1, 40) is None
    assert j.check(1, 41) is None
    assert abs(j.check(1, 42) - 41) < 1e-9  # ครบ 3 ครั้งติด -> รายงาน (ค่าเฉลี่ย 3 ครั้งล่าสุด)
    assert j.check(1, 50) is None          # รายงานแล้ว ไม่ซ้ำ
    j.check(2, 40); j.check(2, 20)         # ตกกลับมาต่ำกว่า -> นับใหม่
    assert j.check(2, 40) is None


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
