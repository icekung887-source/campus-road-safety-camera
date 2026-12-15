"""คลิปหลักฐานสั้นๆ: ก่อนเกิดเหตุ pre_sec วินาที + หลังเกิดเหตุ post_sec วินาที

เก็บภาพย้อนหลังไว้ในหน่วยความจำ (บีบอัดเป็น JPEG ลด fps เหลือ clip_fps) พอมีรายการผิด
จะเอาภาพย้อนหลัง + ภาพที่ตามมาไปเขียนเป็น 2 ไฟล์ในเธรดแยก (ไม่ให้การตรวจจับสะดุด)
  คลิปเบลอ   เบลอใบหน้า/ป้ายทะเบียนทุกคนทุกคันในทุกเฟรม -> ใช้ทั่วไป (แดชบอร์ด / Telegram)
  คลิปจริง   เก็บใน private/ เปิดดูได้เฉพาะรายที่เจ้าหน้าที่ยืนยันแล้ว และลบตาม retention_days เหมือนภาพจริง

ไฟล์เป็น .webm (VP8) เพราะเปิดในเบราว์เซอร์/แดชบอร์ดได้เลย ถ้าเครื่องเขียนไม่ได้จะใช้ .mp4 (mp4v) แทน
"""
import os
import queue
import threading
from collections import deque

import cv2
import numpy as np

import privacy

FONT = cv2.FONT_HERSHEY_SIMPLEX
FORMATS = (("VP80", ".webm"), ("mp4v", ".mp4"))


def open_video_writer(base_path, fps, size):
    """ลองเขียน .webm ก่อน ถ้าไม่ได้ใช้ .mp4 คืน (writer, path จริง)"""
    for fourcc, ext in FORMATS:
        path = base_path + ext
        w = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*fourcc), float(fps), size)
        if w.isOpened():
            return w, path
        w.release()
    raise OSError(f"เขียนวิดีโอไม่ได้: {base_path}")


class _Job:
    __slots__ = ("frames", "until", "highlight", "blur_base", "raw_base", "on_done")

    def __init__(self, frames, until, highlight, blur_base, raw_base, on_done):
        self.frames, self.until, self.highlight = frames, until, highlight
        self.blur_base, self.raw_base, self.on_done = blur_base, raw_base, on_done


class ClipRecorder:
    """
    push(raw, t, wall, scene)            เรียกทุกเฟรม
    start(raw, t, wall, scene, det_id, blur_base, raw_base, on_done)
                                         เรียกเมื่อมีรายการผิด (หลัง push ของเฟรมเดียวกัน)
                                         on_done(blur_path, raw_path) ถูกเรียกเมื่อเขียนเสร็จ
    flush()                              ส่งคลิปที่ค้างไปเขียนเลย (ภาพขาดช่วง / จบวิดีโอ)
    close()                              flush แล้วรอเขียนให้เสร็จ

    render_fn(img, scene, highlight) = ฟังก์ชันวาดกรอบ/โซน (ส่งเข้ามาเพื่อไม่ผูกกับ speed_detector)
    """

    def __init__(self, render_fn, pre_sec=3.0, post_sec=3.0, fps=10.0, max_width=960, jpeg_quality=80,
                 background=True, log=print):
        self.render_fn = render_fn
        self.pre = float(pre_sec)
        self.post = float(post_sec)
        self.fps = float(fps)
        self.max_width = int(max_width)
        self.quality = int(jpeg_quality)
        self._log = log
        self._buf = deque()
        self._last_t = None
        self._active = []
        self.written = 0
        self._q = None
        self._thread = None
        if background:
            self._q = queue.Queue()
            self._thread = threading.Thread(target=self._worker, daemon=True)
            self._thread.start()

    # ---------- รับภาพ ----------
    def _entry(self, raw, t, wall, scene):
        ok, jpg = cv2.imencode(".jpg", raw, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
        return (t, wall, jpg.tobytes() if ok else None, scene)

    def push(self, raw, t, wall, scene):
        if self._last_t is None or t - self._last_t >= 1.0 / self.fps - 1e-6:
            self._last_t = t
            e = self._entry(raw, t, wall, scene)
            self._buf.append(e)
            for job in self._active:
                job.frames.append(e)
        while self._buf and t - self._buf[0][0] > self.pre:
            self._buf.popleft()
        done = [j for j in self._active if t >= j.until]
        for j in done:
            self._active.remove(j)
            self._submit(j)

    def start(self, raw, t, wall, scene, det_id, blur_base, raw_base, on_done=None):
        frames = list(self._buf)
        if not frames or frames[-1][0] != t:
            frames.append(self._entry(raw, t, wall, scene))  # เฟรมที่เกิดเหตุต้องอยู่ในคลิปเสมอ
        self._active.append(_Job(frames, t + self.post, det_id, blur_base, raw_base, on_done))

    def flush(self):
        jobs, self._active = self._active, []
        for j in jobs:
            self._submit(j)

    def close(self, timeout=60):
        self.flush()
        if self._q is not None:
            self._q.put(None)
            self._thread.join(timeout)

    # ---------- เขียนไฟล์ ----------
    def _submit(self, job):
        if self._q is not None:
            self._q.put(job)
        else:
            self._write(job)

    def _worker(self):
        while True:
            job = self._q.get()
            if job is None:
                return
            try:
                self._write(job)
            except Exception as e:  # noqa: BLE001  คลิปพลาดไม่ควรทำให้ระบบตรวจจับหยุด
                self._log(f"[clip] เขียนคลิปไม่สำเร็จ: {e}")

    def _frames(self, job, blurred):
        for t, wall, jpg, scene in job.frames:
            if jpg is None:
                continue
            img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
            if blurred:
                img = privacy.blur_detections(img, scene["dets"] + scene["persons"])
            img = self.render_fn(img, scene, job.highlight)
            cv2.putText(img, wall.strftime("%Y-%m-%d %H:%M:%S"), (10, img.shape[0] - 12), FONT, 0.8, (255, 255, 255), 2)
            if img.shape[1] > self.max_width:
                s = self.max_width / img.shape[1]
                img = cv2.resize(img, (self.max_width, int(round(img.shape[0] * s)) // 2 * 2))
            yield img

    def _write_one(self, job, base, blurred):
        os.makedirs(os.path.dirname(base) or ".", exist_ok=True)
        writer, path = None, None
        try:
            for img in self._frames(job, blurred):
                if writer is None:
                    writer, path = open_video_writer(base, self.fps, (img.shape[1], img.shape[0]))
                writer.write(img)
        finally:
            if writer is not None:
                writer.release()
        return path

    def _write(self, job):
        blur_path = self._write_one(job, job.blur_base, blurred=True)
        raw_path = self._write_one(job, job.raw_base, blurred=False)
        self.written += 1
        if job.on_done and blur_path:
            job.on_done(blur_path, raw_path)
