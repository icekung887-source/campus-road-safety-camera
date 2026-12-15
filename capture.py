"""อ่านภาพจากไฟล์วิดีโอ / เว็บแคม / กล้อง IP พร้อม "เวลาของเฟรม" ที่ถูกต้อง

ไฟล์วิดีโอ  เวลา = ตำแหน่งเฟรมในวิดีโอ (วินาที) และเวลาจริง = เวลาเริ่มวิดีโอ + ตำแหน่งนั้น
กล้องสด     อ่านในเธรดแยก จดเวลาตอนที่ได้เฟรมมา (ไม่ใช่ตอนประมวลผลเสร็จ) และเก็บเฉพาะเฟรมล่าสุด
           ถ้ากล้องหลุด จะเชื่อมต่อใหม่เองเรื่อยๆ (รอ 1, 2, 4 ... สูงสุด retry_max_sec วินาที)

OutageTracker ใช้ตัดสินว่า "กล้องหยุดส่งภาพนานเกินไป" เพื่อแจ้งเตือน (ไม่ผูกกับ OpenCV จึงเทสต์ได้)
"""
import datetime
import os
import threading
import time

import cv2


def is_live(source):
    """True ถ้าเป็นกล้องสด (เลขเว็บแคม หรือ URL) ไม่ใช่ไฟล์"""
    if isinstance(source, int):
        return True
    s = str(source)
    return s.isdigit() or s.lower().startswith(("http://", "https://", "rtsp://", "rtmp://", "udp://", "tcp://"))


def open_capture(source, timeout_ms=5000):
    """เปิดกล้อง ตั้ง timeout ให้ RTSP/HTTP เพื่อไม่ให้ค้างตลอดไปเมื่อสัญญาณหาย (ถ้า OpenCV รุ่นนั้นรองรับ)"""
    if isinstance(source, str) and not source.isdigit():
        params = []
        for name in ("CAP_PROP_OPEN_TIMEOUT_MSEC", "CAP_PROP_READ_TIMEOUT_MSEC"):
            if hasattr(cv2, name):
                params += [getattr(cv2, name), int(timeout_ms)]
        if params:
            try:
                return cv2.VideoCapture(source, cv2.CAP_FFMPEG, params)
            except (cv2.error, TypeError):
                pass
        return cv2.VideoCapture(source)
    return cv2.VideoCapture(int(source))


def parse_start_time(text):
    """'2026-12-10 07:30' หรือ '2026-12-10 07:30:15' -> datetime"""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.datetime.strptime(str(text).strip(), fmt)
        except ValueError:
            pass
    raise ValueError(f"รูปแบบเวลาไม่ถูกต้อง: {text!r} (ใช้ YYYY-MM-DD HH:MM)")


class VideoFileSource:
    """อ่านไฟล์วิดีโอทีละเฟรม: for img, t, wall in VideoFileSource(...)"""

    def __init__(self, path, stride=1, start_wall=None, opener=cv2.VideoCapture):
        self.path = path
        self.stride = max(1, int(stride))
        self._opener = opener
        cap = opener(path)
        if not cap.isOpened():
            raise SystemExit(f"เปิดไฟล์วิดีโอไม่ได้: {path}")
        self.fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        if not (1.0 <= self.fps <= 240.0):
            self.fps = 30.0
        n = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        self.duration = n / self.fps if n > 0 else 0.0
        cap.release()
        if start_wall is not None:
            self.start_wall, self.start_note = start_wall, "จากที่ระบุ"
        else:
            # ไฟล์จากมือถือ/กล้อง: เวลาแก้ไขไฟล์ ~ เวลาที่อัดเสร็จ -> เวลาเริ่ม = เวลานั้น - ความยาววิดีโอ
            try:
                end = datetime.datetime.fromtimestamp(os.path.getmtime(path))
                self.start_wall = end - datetime.timedelta(seconds=self.duration)
                self.start_note = "ประมาณจากเวลาแก้ไขไฟล์ (ใช้ --video-start เพื่อระบุเอง)"
            except OSError:
                self.start_wall, self.start_note = datetime.datetime.now(), "ใช้เวลาปัจจุบัน"

    def __iter__(self):
        cap = self._opener(self.path)
        idx = 0
        try:
            while True:
                if idx % self.stride:
                    if not cap.grab():
                        break
                    idx += 1
                    continue
                ok, img = cap.read()
                if not ok:
                    break
                t = idx / self.fps
                yield img, t, self.start_wall + datetime.timedelta(seconds=t)
                idx += 1
        finally:
            cap.release()


class LiveSource:
    """อ่านกล้องสดในเธรดแยก เก็บเฉพาะเฟรมล่าสุด และเชื่อมต่อใหม่เองเมื่อกล้องหลุด

    read(timeout) คืน (img, t, wall) ของเฟรมใหม่ที่ยังไม่เคยคืน หรือ None ถ้ายังไม่มี
    t = time.monotonic() ตอนที่ได้เฟรม (ใช้คำนวณความเร็ว) wall = เวลาจริงตอนนั้น
    """

    def __init__(self, source, opener=open_capture, fail_reads=15, retry_min_sec=1.0, retry_max_sec=30.0,
                 log=print, clock=time.monotonic, sleep=time.sleep):
        self.source = int(source) if str(source).isdigit() else source
        self._opener = opener
        self.fail_reads = int(fail_reads)
        self.retry_min = float(retry_min_sec)
        self.retry_max = float(retry_max_sec)
        self._log = log
        self._clock = clock
        self._sleep = sleep
        self._cond = threading.Condition()
        self._latest = None
        self._seq = 0
        self._given = 0
        self._running = False
        self._thread = None
        self.reconnects = 0
        self.connected = False

    def start(self):
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._running = False
        with self._cond:
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def read(self, timeout=1.0):
        with self._cond:
            if self._seq == self._given:
                self._cond.wait(timeout)
            if self._seq == self._given or self._latest is None:
                return None
            self._given = self._seq
            return self._latest

    def _run(self):
        delay = self.retry_min
        first = True
        while self._running:
            cap = None
            try:
                cap = self._opener(self.source)
                if cap is None or not cap.isOpened():
                    raise OSError("เปิดไม่ได้")
                if not first:
                    self.reconnects += 1
                self._log(f"[camera] เชื่อมต่อกล้องแล้ว ({self.source})" if first else
                          f"[camera] เชื่อมต่อกล้องใหม่สำเร็จ (ครั้งที่ {self.reconnects})")
                first = False
                self.connected = True
                fails = 0
                while self._running:
                    ok, img = cap.read()
                    if not ok or img is None:
                        fails += 1
                        if fails >= self.fail_reads:
                            raise OSError("อ่านภาพไม่ได้ต่อเนื่อง")
                        self._sleep(0.05)
                        continue
                    fails = 0
                    delay = self.retry_min
                    item = (img, self._clock(), datetime.datetime.now())
                    with self._cond:
                        self._latest = item
                        self._seq += 1
                        self._cond.notify_all()
            except Exception as e:  # noqa: BLE001  กล้องพังแบบไหนก็ต้องลองใหม่ ไม่ให้โปรแกรมตาย
                self.connected = False
                if self._running:
                    self._log(f"[camera] กล้องหลุด/เปิดไม่ได้: {e} — ลองใหม่ใน {delay:.0f} วินาที")
            finally:
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:  # noqa: BLE001
                        pass
            if not self._running:
                break
            self._sleep(delay)
            delay = min(self.retry_max, delay * 2)


class OutageTracker:
    """ตัดสินว่ากล้องหยุดส่งภาพนานเกิน alert_after_sec หรือยัง (แจ้งครั้งเดียวต่อครั้งที่หลุด)

    update(now, got_frame) คืน
      ("down", seconds_without_frames)   เมื่อเพิ่งเกินเกณฑ์
      ("up", outage_seconds)             เมื่อภาพกลับมาหลังจากเคยแจ้ง down
      None                               กรณีอื่น
    """

    def __init__(self, alert_after_sec=60.0, start=None):
        self.alert_after = float(alert_after_sec)
        self._last_frame = start
        self._down_since = None

    def update(self, now, got_frame):
        if self._last_frame is None:
            self._last_frame = now
        if got_frame:
            event = None
            if self._down_since is not None:
                event = ("up", now - self._last_frame)
                self._down_since = None
            self._last_frame = now
            return event
        gap = now - self._last_frame
        if self._down_since is None and gap >= self.alert_after:
            self._down_since = now
            return ("down", gap)
        return None

    @property
    def is_down(self):
        return self._down_since is not None
