"""ตั้งค่าการวัดระยะ: คลิก 4 มุมของสี่เหลี่ยมบนถนนที่รู้ขนาดจริง แล้วบันทึกเป็น calibration.json

วิธีใช้:  python calibrate.py                    (ใช้ source ใน config.yaml)
          python calibrate.py --source photo.jpg (ใช้ภาพนิ่งก็ได้)

คลิกตามลำดับ: 1 ไกลซ้าย -> 2 ไกลขวา -> 3 ใกล้ขวา -> 4 ใกล้ซ้าย
  กว้าง (width)  = ระยะ 1->2 ขวางถนน
  ยาว  (length)  = ระยะ 2->3 ตามแนวถนน (ยิ่งยาวยิ่งแม่น แนะนำอย่างน้อย 15-20 เมตร)
คีย์: u = ย้อนจุดล่าสุด, r = เริ่มใหม่, Enter = ยืนยัน, q = ออก
"""
import argparse
import os

import cv2
import yaml

from speed_core import Calibration


def grab_frame(source):
    if isinstance(source, str) and source.lower().endswith((".jpg", ".jpeg", ".png")):
        return cv2.imread(source)
    cap = cv2.VideoCapture(source)
    frame = None
    for _ in range(10):  # ข้ามเฟรมแรกๆ ของสตรีม
        ok, f = cap.read()
        if ok:
            frame = f
    cap.release()
    return frame


def ask_float(prompt, gui=False):
    if gui:  # เปิดจาก launcher: ถามผ่านหน้าต่างแทนการพิมพ์ใน cmd
        import tkinter as tk
        from tkinter import simpledialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            v = simpledialog.askfloat("Calibrate", prompt, minvalue=0.1, parent=root)
        finally:
            root.destroy()
        if v is None:
            raise SystemExit("cancelled")
        return v
    while True:
        try:
            v = float(input(prompt).strip())
            if v > 0:
                return v
        except ValueError:
            pass
        print("  please type a positive number, e.g. 3.5")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--source")
    ap.add_argument("--gui", action="store_true", help="ถามความกว้าง/ยาวผ่านหน้าต่าง (ใช้โดย launcher)")
    args = ap.parse_args()

    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    source = args.source if args.source is not None else cfg["source"]
    if isinstance(source, str) and source.isdigit():
        source = int(source)

    frame = grab_frame(source)
    if frame is None:
        raise SystemExit(f"Cannot read a frame from: {source}")

    points = []
    names = ["1 far-left", "2 far-right", "3 near-right", "4 near-left"]

    def on_mouse(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN and len(points) < 4:
            points.append((x, y))

    win = "calibrate"
    cv2.namedWindow(win)
    cv2.setMouseCallback(win, on_mouse)
    print(__doc__)

    while True:
        view = frame.copy()
        for i, p in enumerate(points):
            cv2.circle(view, p, 6, (0, 255, 255), -1)
            cv2.putText(view, str(i + 1), (p[0] + 8, p[1] - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
        if len(points) > 1:
            for a, b in zip(points, points[1:]):
                cv2.line(view, a, b, (0, 255, 255), 2)
        if len(points) == 4:
            cv2.line(view, points[3], points[0], (0, 255, 255), 2)
            msg = "Press Enter to confirm, u to undo, r to reset"
        else:
            msg = f"Click corner {names[len(points)]}"
        cv2.putText(view, msg, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)
        cv2.imshow(win, view)
        key = cv2.waitKey(30) & 0xFF
        if key == ord("q"):
            cv2.destroyAllWindows()
            raise SystemExit("cancelled")
        if key == ord("u") and points:
            points.pop()
        if key == ord("r"):
            points.clear()
        if key in (13, 10) and len(points) == 4:
            break
    cv2.destroyAllWindows()

    if args.gui:
        width = ask_float("ความกว้างจริงของสี่เหลี่ยม (เมตร)\nวัดจากมุม 1 ไป 2 ขวางถนน เช่น 7", gui=True)
        length = ask_float("ความยาวจริงของสี่เหลี่ยม (เมตร)\nวัดจากมุม 2 ไป 3 ตามแนวถนน เช่น 20", gui=True)
    else:
        width = ask_float("Real width in metres (corner 1 -> 2, across the road): ")
        length = ask_float("Real length in metres (corner 2 -> 3, along the road): ")
    cal = Calibration(points, width, length)
    cal.save(cfg["calibration_file"])
    print(f"Saved {cfg['calibration_file']}")


if __name__ == "__main__":
    main()
