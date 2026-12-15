"""เทสต์การอ่านภาพ: เวลาของเฟรมในไฟล์วิดีโอ, เชื่อมต่อกล้องใหม่เมื่อหลุด, แจ้งเตือนกล้องดับ, ฐานข้อมูลส่วนใหม่
รัน: python test_capture.py   (ไม่ต้องใช้กล้องจริงหรือ YOLO)
"""
import datetime
import os
import tempfile
import time

import cv2
import numpy as np

import storage
from capture import LiveSource, OutageTracker, VideoFileSource, is_live, parse_start_time


def test_is_live():
    assert is_live(0) and is_live("1") and is_live("rtsp://x/stream") and is_live("http://192.168.1.5:8080/video")
    assert not is_live("videos/a.mp4")


def test_video_file_times():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "v.avi")
        w = cv2.VideoWriter(p, cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 48))
        for k in range(20):
            w.write(np.full((48, 64, 3), k * 10, np.uint8))
        w.release()
        start = parse_start_time("2026-12-10 07:30")
        vf = VideoFileSource(p, stride=2, start_wall=start)
        got = list(vf)
        assert len(got) == 10, len(got)
        ts = [round(t, 3) for _, t, _ in got]
        assert ts == [0.0, 0.2, 0.4, 0.6, 0.8, 1.0, 1.2, 1.4, 1.6, 1.8], ts
        assert got[5][2] == datetime.datetime(2026, 12, 10, 7, 30, 1), got[5][2]   # เวลาจริง = เริ่ม + 1.0 วิ
        assert abs(vf.duration - 2.0) < 0.01


class _FakeCap:
    """กล้องปลอม: ส่ง n ภาพ (ค่าพิกเซล = mark) แล้วอ่านไม่ได้อีกเลย (n=None = ไม่หมด)"""

    def __init__(self, mark, n=None):
        self.mark, self.n, self.k = mark, n, 0

    def isOpened(self):
        return True

    def read(self):
        if self.n is not None and self.k >= self.n:
            return False, None
        self.k += 1
        time.sleep(0.002)
        return True, np.full((4, 4, 3), self.mark, np.uint8)

    def release(self):
        pass


def test_live_source_reconnects():
    calls = []

    def opener(src):
        calls.append(src)
        if len(calls) == 1:
            raise OSError("camera not ready")      # เปิดครั้งแรกไม่ได้ (เช่น เปิดโปรแกรมก่อนกล้องพร้อม)
        if len(calls) == 2:
            return _FakeCap(1, n=5)                # ส่งภาพได้ 5 ภาพแล้วหลุด
        return _FakeCap(2)                         # เชื่อมต่อใหม่ได้

    logs = []
    cam = LiveSource("rtsp://fake", opener=opener, fail_reads=3, retry_min_sec=0.01, retry_max_sec=0.02,
                     log=logs.append).start()
    try:
        deadline = time.time() + 5
        marks = set()
        while time.time() < deadline and 2 not in marks:
            item = cam.read(timeout=0.2)
            if item is not None:
                img, t, wall = item
                marks.add(int(img[0, 0, 0]))
                assert isinstance(wall, datetime.datetime)
        assert marks >= {2}, (marks, logs)
        assert len(calls) >= 3 and cam.reconnects >= 1, (calls, cam.reconnects)
        assert any("หลุด" in m for m in logs), logs
    finally:
        cam.stop()


def test_live_source_never_returns_same_frame_twice():
    cam = LiveSource(0, opener=lambda s: _FakeCap(3, n=1), fail_reads=10**9, log=lambda m: None).start()
    try:
        assert cam.read(timeout=2) is not None
        assert cam.read(timeout=0.2) is None       # ไม่มีภาพใหม่ -> None (ไม่ประมวลผลภาพเดิมซ้ำ)
    finally:
        cam.stop()


def test_outage_tracker():
    o = OutageTracker(alert_after_sec=60, start=0)
    assert o.update(10, True) is None
    assert o.update(50, False) is None             # ยังไม่ถึง 60 วิ
    ev = o.update(71, False)
    assert ev and ev[0] == "down" and ev[1] == 61
    assert o.update(100, False) is None            # แจ้งแค่ครั้งเดียวต่อการหลุดหนึ่งครั้ง
    ev = o.update(130, True)
    assert ev and ev[0] == "up" and ev[1] == 120   # หายไปตั้งแต่เฟรมสุดท้ายที่ t=10
    assert o.update(131, True) is None
    assert o.update(150, False) is None            # สะดุดสั้นๆ ไม่แจ้ง
    assert o.update(151, True) is None


def test_storage_events_and_retention_uses_insert_time():
    with tempfile.TemporaryDirectory() as d:
        db = os.path.join(d, "t.db")
        raw = os.path.join(d, "r.jpg")
        open(raw, "w").close()
        # วิเคราะห์วิดีโอเก่า: ts เป็นปี 2020 แต่เพิ่งบันทึกวันนี้ -> ต้องยังไม่ถูกลบ
        storage.insert_violation(db, ts="2020-01-01 00:00:00", vehicle="car", speed_kmh=0, limit_kmh=30,
                                 image_path="b.jpg", raw_path=raw, kind="wrong_way")
        assert storage.purge_raw(db, 30) == 0 and os.path.exists(raw)
        storage.insert_passage(db, ts="2020-01-01 00:00:00", vehicle="motorcycle", wrong_way=1, on_sidewalk=0)
        storage.log_event(db, "camera_down", "61s")
        c = storage.connect(db)
        assert c.execute("SELECT wrong_way FROM passages").fetchone()[0] == 1
        assert c.execute("SELECT kind, detail FROM events").fetchone() == ("camera_down", "61s")
        c.close()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
