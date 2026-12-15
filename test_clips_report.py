"""เทสต์คลิปหลักฐานและรายงาน ด้วยข้อมูลจำลอง (ไม่ต้องใช้ YOLO หรือวิดีโอจริง)
รัน: python test_clips_report.py
"""
import datetime
import os
import tempfile

import cv2
import numpy as np

import report
import storage
from clips import ClipRecorder

START = datetime.datetime(2026, 12, 10, 7, 30)
BOX = (100, 60, 260, 200)


def _scene():
    return {"dets": [{"id": 1, "name": "car", "box": BOX}], "persons": []}


def _frame(k):
    rng = np.random.default_rng(k)
    return rng.integers(0, 255, (240, 320, 3), dtype=np.uint8)


def _count(path):
    c = cv2.VideoCapture(path)
    n = 0
    while c.read()[0]:
        n += 1
    c.release()
    return n


def _run(start_at, stop_at, fps=30):
    with tempfile.TemporaryDirectory() as d:
        done = []
        rec = ClipRecorder(lambda img, scene, hl: img, pre_sec=3, post_sec=3, fps=10, background=False)
        for k in range(int(stop_at * fps)):
            t = k / fps
            raw = _frame(k)
            rec.push(raw, t, START + datetime.timedelta(seconds=t), _scene())
            if k == int(start_at * fps):
                rec.start(raw, t, START + datetime.timedelta(seconds=t), _scene(), 1,
                          os.path.join(d, "v", "x_blur"), os.path.join(d, "p", "x"),
                          on_done=lambda b, r: done.append((b, r)))
            assert len(rec._buf) <= 3 * 10 + 2          # เก็บย้อนหลังแค่ pre_sec
        rec.close()
        assert len(done) == 1, done
        blur, raw = done[0]
        assert os.path.dirname(raw).endswith("p") and os.path.dirname(blur).endswith("v")
        nb, nr = _count(blur), _count(raw)
        cb, cr = cv2.VideoCapture(blur), cv2.VideoCapture(raw)
        fb, fr = cb.read()[1], cr.read()[1]
        cb.release(), cr.release()
        x1, y1, x2, y2 = BOX
        top_b = fb[y1 + 5:y1 + 50, x1 + 5:x2 - 5].astype(float)
        top_r = fr[y1 + 5:y1 + 50, x1 + 5:x2 - 5].astype(float)
        return nb, nr, top_b.std(), top_r.std()


def test_clip_has_before_and_after():
    nb, nr, sb, sr = _run(start_at=5.0, stop_at=10.0)
    assert 58 <= nb <= 63 and nb == nr, (nb, nr)      # 3 วิก่อน + 3 วิหลัง ที่ 10 fps
    assert sb < sr * 0.6, (sb, sr)                    # คลิปเบลอ: ส่วนบนของรถ (คนขับ) ถูกเบลอ


def test_clip_flushed_when_video_ends_early():
    nb, nr, _, _ = _run(start_at=9.0, stop_at=10.0)   # วิดีโอจบก่อนครบ 3 วิหลังเกิดเหตุ
    assert 38 <= nb <= 42, nb


def test_clip_starting_at_first_frame():
    nb, _, _, _ = _run(start_at=0.0, stop_at=5.0)     # ไม่มีภาพก่อนหน้าเลย
    assert 29 <= nb <= 32, nb


def test_percentile():
    assert report.percentile([], 85) is None
    assert report.percentile([10], 85) == 10
    assert abs(report.percentile(list(range(1, 101)), 85) - 85.15) < 1e-9


def _ts(day, hour, minute=0):
    return f"2026-12-{day:02d} {hour:02d}:{minute:02d}:00"


def _seed(db):
    # ช่วงนี้ 8-14 ธ.ค.: 100 คัน 30% เกิน / ช่วงก่อน 1-7 ธ.ค.: 100 คัน 10% เกิน
    for i in range(100):
        storage.insert_passage(db, ts=_ts(8 + i % 3, 17, i % 60), vehicle="motorcycle" if i % 2 else "car",
                               max_kmh=45.0 if i < 30 else 25.0, median_kmh=20.0, over_limit=int(i < 30),
                               helmet="no" if i % 2 and i < 40 else ("yes" if i % 2 else None),
                               wrong_way=int(i < 6))
        storage.insert_passage(db, ts=_ts(1 + i % 7, 9, i % 60), vehicle="car",
                               max_kmh=45.0 if i < 10 else 25.0, median_kmh=20.0, over_limit=int(i < 10))
    for i in range(12):
        vid = storage.insert_violation(db, ts=_ts(9, 17, i), vehicle="car", speed_kmh=45, limit_kmh=30,
                                       kind="speed" if i < 8 else "wrong_way")
        storage.set_status(db, vid, "confirmed" if i < 5 else ("dismissed" if i == 5 else "new"))
    storage.log_event(db, "camera_down", "61s")


def test_collect_and_recommendations():
    with tempfile.TemporaryDirectory() as d:
        db = os.path.join(d, "r.db")
        _seed(db)
        start, end = report.period(datetime.date(2026, 12, 14), 7)
        assert (start, end) == (datetime.datetime(2026, 12, 8), datetime.datetime(2026, 12, 15))
        st = report.collect(db, start, end)
        assert st["measured"] == 100 and st["over"] == 30 and abs(st["over_pct"] - 30) < 1e-9
        assert st["v85"] == 45.0 and st["median"] == 25.0
        assert st["by_hour"][17] == [100, 30] and sum(n for n, _ in st["by_hour"]) == 100
        assert st["wrong_way"] == 6 and st["helmet_checked"] == 50 and st["helmet_no"] == 20
        assert st["kinds"]["speed"]["total"] == 8 and st["kinds"]["speed"]["confirmed"] == 5
        assert st["kinds"]["speed"]["dismissed"] == 1 and st["kinds"]["wrong_way"]["new"] == 4
        assert st["days_no_data"] == ["2026-12-11", "2026-12-12", "2026-12-13", "2026-12-14"]
        # events เก็บเวลาจริงตอนรันเทสต์ จึงไม่อยู่ในช่วงเดือนธันวาคม 2026 เสมอไป -> ไม่ตรวจ outages ที่นี่
        recs = " ".join(report.recommendations(st, 30))
        for word in ("85%", "17:00", "หมวก", "ย้อนศร", "รอเจ้าหน้าที่", "ไม่มีข้อมูลรถเลย 4 วัน"):
            assert word in recs, (word, recs)
        prev = report.collect(db, start - datetime.timedelta(days=7), start)
        assert prev["measured"] == 100 and abs(prev["over_pct"] - 10) < 1e-9
        assert abs(report._rate(st, "speed") - 70.0) < 1e-9       # (8 - 1 ที่กด "ไม่ใช่") / 100 คัน * 1000


def test_outage_seconds():
    s, e = datetime.datetime(2026, 12, 8), datetime.datetime(2026, 12, 15)
    ev = [("2026-12-09 10:01:00", "camera_down", "60s"), ("2026-12-09 10:30:00", "camera_up", "1800s"),  # 30 นาที
          ("2026-12-10 08:00:00", "camera_down", "60s"), ("2026-12-10 08:59:00", "stop", "x"),           # ปิดโปรแกรม
          ("2026-12-14 23:00:00", "camera_down", "0s")]                                                    # ยังหลุดอยู่
    sec, still = report.outage_seconds(ev, s, e, now=datetime.datetime(2026, 12, 20))
    assert still and sec == 1800 + 3600 + 3600, sec
    sec, still = report.outage_seconds(ev[:2], s, e)
    assert sec == 1800 and not still
    # หลุดตั้งแต่ก่อนเริ่มช่วงรายงาน: นับเฉพาะส่วนที่อยู่ในช่วง
    sec, _ = report.outage_seconds([("2026-12-08 00:10:00", "camera_up", "3600s")], s, e)
    assert sec == 600, sec
    assert report.dur_th(5400) == "1 ชม. 30 นาที" and report.dur_th(90) == "1 นาที"


def test_recommendations_empty_period():
    with tempfile.TemporaryDirectory() as d:
        db = os.path.join(d, "e.db")
        st = report.collect(db, datetime.datetime(2026, 1, 1), datetime.datetime(2026, 1, 8))
        assert st["v85"] is None and st["over_pct"] is None
        assert "ไม่มีข้อมูล" in report.recommendations(st, 30)[0]
        report.build_html(st, st, 30)                             # ข้อมูลว่างต้องไม่พัง


def test_make_report_file():
    with tempfile.TemporaryDirectory() as d:
        db = os.path.join(d, "r.db")
        _seed(db)
        cfg = {"db_path": db, "report_dir": os.path.join(d, "reports"), "speed_limit_kmh": 30,
               "place_name": "หน้าประตู <1>"}
        path, page, text = report.make_report(cfg, datetime.date(2026, 12, 14), 7)
        assert path.endswith("report_20261208_20261214.html") and os.path.isfile(path)
        assert "หน้าประตู &lt;1&gt;" in page and "<1>" not in page   # escape ชื่อสถานที่
        assert "เทียบกับช่วงก่อนหน้า" in page and "<svg" in page and "▲" in page
        assert "เกินกำหนด 30.0%" in text and "(ช่วงก่อน 10.0%)" in text


def test_purge_removes_raw_clip():
    with tempfile.TemporaryDirectory() as d:
        db = os.path.join(d, "c.db")
        raw, clip, raw_clip = (os.path.join(d, n) for n in ("r.jpg", "c.webm", "rc.webm"))
        for p in (raw, clip, raw_clip):
            open(p, "w").close()
        vid = storage.insert_violation(db, ts=_ts(1, 8), vehicle="car", speed_kmh=40, limit_kmh=30,
                                       raw_path=raw, created_at="2020-01-01 00:00:00")
        storage.set_clips(db, vid, clip, raw_clip)
        assert storage.purge_raw(db, 30) == 1
        assert not os.path.exists(raw) and not os.path.exists(raw_clip) and os.path.exists(clip)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
