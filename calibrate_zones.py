"""วาดโซนบนภาพ แล้วบันทึกเป็น zones.json (เปิดไฟล์เดิมมาแก้ต่อได้)

ประเภทโซน (กดเลขเพื่อเลือกก่อนคลิก)
  1  ONE WAY     ช่องทาง/ถนนเดินรถทางเดียว: คลิกมุมรอบโซน กด Enter แล้วคลิก 2 จุดเป็น "ลูกศรทิศที่ถูกต้อง"
                 (จุดแรก = หาง, จุดที่สอง = หัวลูกศร) ต้องอยู่ในกรอบเหลือง (โซนวัดความเร็ว)
  2  SIDEWALK    ทางเท้า: คลิกมุมรอบทางเท้า กด Enter
  3  NO PARKING  ที่ห้ามจอด: คลิกมุมรอบพื้นที่ กด Enter

คีย์: u = ย้อนจุด, d = ลบโซนล่าสุด, s = บันทึกและออก, q = ออกโดยไม่บันทึก
คลิกมุมรอบ "พื้นถนน" ที่ล้อรถแตะ (ระบบใช้จุดกลางขอบล่างของกรอบรถ)
"""
import argparse
import os

import cv2
import yaml

from calibrate import grab_frame
from speed_core import Calibration
from zones import Zone, load_zones, save_zones

TYPES = {ord("1"): "one_way", ord("2"): "sidewalk", ord("3"): "no_parking"}
COLOR = {"one_way": (255, 200, 0), "sidewalk": (0, 165, 255), "no_parking": (0, 0, 220)}
FONT = cv2.FONT_HERSHEY_SIMPLEX


def next_name(zones, ztype):
    used = {z.name for z in zones}
    n = 1
    while f"{ztype}_{n}" in used:
        n += 1
    return f"{ztype}_{n}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--source")
    ap.add_argument("--max-stop-sec", type=float, default=None,
                    help="เวลาจอดสูงสุดของโซนห้ามจอดที่วาดใหม่ (ไม่ใส่ = ใช้ค่าใน config)")
    args = ap.parse_args()
    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    source = args.source if args.source is not None else cfg["source"]
    if isinstance(source, str) and source.isdigit():
        source = int(source)
    path = cfg.get("zones_file", "zones.json")

    cal = Calibration.load(cfg["calibration_file"]) if os.path.isfile(cfg["calibration_file"]) else None
    if cal is None:
        print("Warning: no calibration.json yet. ONE WAY zones need the yellow speed zone.")
    zones = load_zones(path) if os.path.isfile(path) else []
    if zones:
        print(f"Loaded {len(zones)} zone(s) from {path}")

    frame = grab_frame(source)
    if frame is None:
        raise SystemExit(f"Cannot read a frame from: {source}")

    state = {"type": "sidewalk", "points": [], "arrow": [], "stage": "poly"}

    def on_mouse(event, x, y, flags, param):
        if event != cv2.EVENT_LBUTTONDOWN:
            return
        if state["stage"] == "poly":
            state["points"].append((x, y))
        else:
            state["arrow"].append((x, y))
            if len(state["arrow"]) == 2:
                finish()

    def finish():
        ztype = state["type"]
        max_stop = None
        if ztype == "no_parking" and args.max_stop_sec:
            max_stop = args.max_stop_sec
        z = Zone(next_name(zones, ztype), ztype, state["points"],
                 arrow=state["arrow"] if ztype == "one_way" else None, max_stop_sec=max_stop)
        if ztype == "one_way" and cal is not None and not all(cal.contains(*p) for p in z.points):
            print(f"Warning: {z.name} is partly outside the yellow speed zone; wrong-way works only inside it.")
        zones.append(z)
        print(f"Added {z.name}")
        state.update(points=[], arrow=[], stage="poly")

    win = "zones"
    cv2.namedWindow(win)
    cv2.setMouseCallback(win, on_mouse)
    print(__doc__)
    while True:
        view = frame.copy()
        if cal is not None:
            cv2.polylines(view, [cal.polygon_int], True, (0, 255, 255), 1)
        for z in zones:
            c = COLOR[z.type]
            cv2.polylines(view, [z.poly.astype("int32")], True, c, 2)
            if z.arrow:
                (tx, ty), (hx, hy) = z.arrow
                cv2.arrowedLine(view, (int(tx), int(ty)), (int(hx), int(hy)), c, 3, tipLength=0.25)
            x, y = z.points[0]
            cv2.putText(view, z.name, (int(x) + 4, int(y) + 18), FONT, 0.55, c, 2)
        c = COLOR[state["type"]]
        pts = state["points"]
        for p in pts:
            cv2.circle(view, p, 5, c, -1)
        for a, b2 in zip(pts, pts[1:]):
            cv2.line(view, a, b2, c, 2)
        if len(pts) >= 3:
            cv2.line(view, pts[-1], pts[0], c, 1)
        for p in state["arrow"]:
            cv2.circle(view, p, 7, (255, 255, 255), 2)

        if state["stage"] == "arrow":
            msg = "Click 2 points: arrow TAIL then HEAD (allowed driving direction)"
        else:
            msg = f"Type: {state['type'].upper()}  [1 one-way | 2 sidewalk | 3 no-parking]  click corners, Enter = done"
        cv2.rectangle(view, (0, 0), (view.shape[1], 64), (0, 0, 0), -1)
        cv2.putText(view, msg, (10, 24), FONT, 0.6, (255, 255, 255), 2)
        cv2.putText(view, f"{len(zones)} zone(s)   u undo | d delete last zone | s save & exit | q quit",
                    (10, 52), FONT, 0.55, (200, 200, 200), 1)
        cv2.imshow(win, view)

        key = cv2.waitKey(30) & 0xFF
        if key in TYPES and state["stage"] == "poly" and not pts:
            state["type"] = TYPES[key]
        elif key == ord("u"):
            if state["arrow"]:
                state["arrow"].pop()
            elif state["stage"] == "arrow":
                state["stage"] = "poly"
            elif pts:
                pts.pop()
        elif key == ord("d") and zones and not pts:
            print(f"Deleted {zones.pop().name}")
        elif key in (13, 10) and state["stage"] == "poly" and len(pts) >= 3:
            if state["type"] == "one_way":
                state["stage"] = "arrow"
            else:
                finish()
        elif key == ord("s"):
            break
        elif key == ord("q") or cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
            cv2.destroyAllWindows()
            raise SystemExit("cancelled")
    cv2.destroyAllWindows()
    save_zones(path, zones)
    print(f"Saved {len(zones)} zone(s) to {path}")


if __name__ == "__main__":
    main()
