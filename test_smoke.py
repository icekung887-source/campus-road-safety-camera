"""เทสต์ตรวจควันดำด้วยภาพจำลอง (ถนนสีเทา + รถบรรทุกเลื่อนลง)"""
import cv2
import numpy as np

from smoke import SmokeDetector

W, H, TRUCK = 480, 360, 7
rng = np.random.default_rng(0)
ROAD = np.clip(150 + rng.normal(0, 6, (H, W, 3)), 0, 255).astype(np.uint8)


def run(smoke=False, shadow=False, speed=8, darken_at=None, frames=60):
    det = SmokeDetector(classes=(TRUCK,), warm_sec=1.0, min_box_h=60)
    layer = np.zeros((H, W), np.float32)  # ความหนาของควัน 0..1
    got = []
    for k in range(frames):
        t = k * 0.1
        y = -60 + speed * max(0, k - 12)   # 1.2 วินาทีแรกยังไม่มีรถ (ให้ระบบจำถนนเปล่า)
        box = (200, y, 280, y + 100)
        img = ROAD.copy()
        if darken_at is not None and t >= darken_at:
            img = (img * 0.6).astype(np.uint8)
        if smoke and y > 0:
            cv2.ellipse(layer, (240, int(y) - 5), (45, 25), 0, 0, 360, 1.0, -1)   # ควันพ่นออกท้ายรถ
        layer *= 0.97                                                            # ค่อยๆ จางลง
        a = np.clip(layer * 0.8, 0, 1)[..., None]
        img = (img * (1 - a) + 45 * a).astype(np.uint8)
        if shadow:
            cv2.rectangle(img, (282, int(y) + 10), (340, int(y) + 100), (70, 70, 70), -1)  # เงาข้างรถ วิ่งตามรถ
        cv2.rectangle(img, (200, int(y)), (280, int(y) + 100), (40, 40, 200), -1)          # ตัวรถ
        dets = [{"id": 1, "box": box, "cls": TRUCK}] if y + 100 > 0 else []
        got += det.update(img, t, dets)
    return got


def test_truck_with_black_smoke_is_flagged():
    got = run(smoke=True)
    assert len(got) == 1 and got[0][0] == 1, got


def test_clean_truck_not_flagged():
    assert run() == []


def test_shadow_moving_with_truck_not_flagged():
    assert run(shadow=True) == []


def test_sudden_lighting_change_not_flagged():
    assert run(darken_at=3.0) == []


def test_stopped_truck_not_flagged():
    assert run(smoke=True, speed=0) == []


def test_other_vehicle_classes_ignored():
    det = SmokeDetector(classes=(TRUCK,), warm_sec=0)
    img = ROAD.copy()
    for k in range(30):
        y = 8 * k
        assert det.update(img, k * 0.1, [{"id": 2, "box": (200, y, 280, y + 100), "cls": 2}]) == []


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
