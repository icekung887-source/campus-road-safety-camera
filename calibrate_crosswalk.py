"""ตั้งค่าตำแหน่งทางม้าลาย: คลิกมุมรอบทางม้าลาย (อย่างน้อย 3 จุด) แล้วบันทึกเป็น crosswalk.json

ควรวาดให้อยู่ "ภายในกรอบสีเหลือง" (โซนวัดความเร็วที่ calibrate ไว้) และโซนวัดควรยาวเลยไปก่อนถึงทางม้าลายอย่างน้อย 10-15 เมตร
คีย์: u = ย้อนจุดล่าสุด, r = เริ่มใหม่, Enter = ยืนยัน, q = ออก
"""
import argparse
import json
import os

import cv2
import yaml

from calibrate import grab_frame
from speed_core import Calibration


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--source")
    args = ap.parse_args()
    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    source = args.source if args.source is not None else cfg["source"]
    if isinstance(source, str) and source.isdigit():
        source = int(source)

    cal = None
    if os.path.isfile(cfg["calibration_file"]):
        cal = Calibration.load(cfg["calibration_file"])
    else:
        print("Warning: no calibration.json yet. Calibrate the speed zone first.")

    frame = grab_frame(source)
    if frame is None:
        raise SystemExit(f"Cannot read a frame from: {source}")

    points = []

    def on_mouse(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN:
            points.append((x, y))

    win = "crosswalk"
    cv2.namedWindow(win)
    cv2.setMouseCallback(win, on_mouse)
    print(__doc__)
    while True:
        view = frame.copy()
        if cal is not None:
            cv2.polylines(view, [cal.polygon_int], True, (0, 255, 255), 2)
        for i, p in enumerate(points):
            cv2.circle(view, p, 6, (255, 0, 255), -1)
            cv2.putText(view, str(i + 1), (p[0] + 8, p[1] - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 0, 255), 2)
        for a, b in zip(points, points[1:]):
            cv2.line(view, a, b, (255, 0, 255), 2)
        if len(points) >= 3:
            cv2.line(view, points[-1], points[0], (255, 0, 255), 2)
        msg = "Click around the crosswalk. Enter = confirm (need 3+ points)"
        cv2.putText(view, msg, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
        cv2.imshow(win, view)
        key = cv2.waitKey(30) & 0xFF
        if key == ord("q"):
            cv2.destroyAllWindows()
            raise SystemExit("cancelled")
        if key == ord("u") and points:
            points.pop()
        if key == ord("r"):
            points.clear()
        if key in (13, 10) and len(points) >= 3:
            break
    cv2.destroyAllWindows()

    if cal is not None:
        outside = [p for p in points if not cal.contains(*p)]
        if outside:
            print(f"Warning: {len(outside)} point(s) are outside the yellow speed zone. "
                  "Distances/speeds there are unreliable. Re-calibrate a larger speed zone if needed.")
    path = cfg.get("crosswalk_file", "crosswalk.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"image_points": [list(p) for p in points]}, f, indent=2)
    print(f"Saved {path}")


if __name__ == "__main__":
    main()
