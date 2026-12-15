"""ตัวตรวจจับ: อ่านภาพ -> ตรวจจับ+ติดตามรถ/คน -> วัดความเร็ว (+ทางม้าลาย +หมวกกันน็อก +โซน)
-> ถ้ามีรายการผิด: บันทึกภาพเบลอ (ใช้ทั่วไป) + ภาพจริง (เก็บแยก) + ลงฐานข้อมูล + ส่ง Telegram (ภาพเบลอ)
-> รถทุกคันที่ผ่านเก็บเป็นสถิติรวม (ไม่มีภาพ)

กล้องสด (เว็บแคม / มือถือ / RTSP) ถ้าหลุดจะเชื่อมต่อใหม่เอง และแจ้ง Telegram ถ้าภาพหายนานเกิน camera_alert_sec

รัน:  python speed_detector.py
      python speed_detector.py --source videos/test.mp4 --limit 30 --crosswalk --helmet --zones
      python speed_detector.py --source videos/old.mp4 --video-start "2026-12-10 07:30"
"""
import argparse
import datetime
import os
import statistics
import threading
import time

import cv2
import yaml
from dotenv import load_dotenv
from ultralytics import YOLO

import privacy
import report
import storage
from clips import ClipRecorder
from capture import LiveSource, OutageTracker, VideoFileSource, is_live, parse_start_time
from notifier import TelegramNotifier
from rules import CrosswalkMonitor, HelmetChecker
from speed_core import Calibration, SpeedEstimator, ViolationJudge
from smoke import SmokeDetector
from zones import NoParkingMonitor, SidewalkMonitor, WrongWayMonitor, load_zones

FONT = cv2.FONT_HERSHEY_SIMPLEX
PERSON, MOTORCYCLE = 0, 3
CAPTION = {
    "speed": "🚗 รถเกินความเร็ว",
    "no_yield": "🚸 รถไม่ชะลอให้คนข้ามทางม้าลาย",
    "no_helmet": "🏍️ ผู้ขับขี่ไม่สวมหมวกกันน็อก",
    "wrong_way": "⛔ รถย้อนศร",
    "sidewalk": "🚶 ขี่/ขับรถบนทางเท้า",
    "no_parking": "🅿️ จอดในที่ห้ามจอด",
    "black_smoke": "🚛 สงสัยรถปล่อยควันดำ",
}
BAD_TAGS = ("NO YIELD", "NO HELMET", "WRONG WAY", "SIDEWALK", "NO PARKING", "BLACK SMOKE")
ZONE_COLOR = {"one_way": (255, 200, 0), "sidewalk": (0, 165, 255), "no_parking": (0, 0, 200)}


def parse_source(src):
    s = str(src)
    return int(s) if s.isdigit() else s


def draw_zones(frame, zones):
    for z in zones:
        color = ZONE_COLOR[z.type]
        cv2.polylines(frame, [z.poly.astype("int32")], True, color, 2)
        if z.arrow:
            (tx, ty), (hx, hy) = z.arrow
            cv2.arrowedLine(frame, (int(tx), int(ty)), (int(hx), int(hy)), color, 3, tipLength=0.25)
        x, y = z.points[0]
        cv2.putText(frame, z.type.upper(), (int(x) + 4, int(y) + 18), FONT, 0.5, color, 2)


def render(base, scene, highlight=None):
    """วาดกรอบ/ข้อความทับภาพ base (ภาพจริงหรือภาพเบลอก็ได้)"""
    frame = base.copy()
    cal, limit, cw = scene["cal"], scene["limit"], scene["crosswalk"]
    cv2.polylines(frame, [cal.polygon_int], True, (0, 255, 255), 2)
    draw_zones(frame, scene.get("zones", []))
    if cw is not None:
        active = scene["ped_active"]
        cv2.polylines(frame, [cw.poly_px.astype("int32")], True,
                      (255, 0, 255) if active else (170, 0, 170), 3 if active else 2)
    for p in scene["persons"]:
        x1, y1, x2, y2 = (int(v) for v in p["box"])
        cv2.rectangle(frame, (x1, y1), (x2, y2), (255, 160, 0), 1)
    for d in scene["dets"]:
        x1, y1, x2, y2 = (int(v) for v in d["box"])
        sp = d["speed"]
        bad = (sp is not None and sp > limit) or d["tag"].startswith(BAD_TAGS) or highlight == d["id"]
        color = (0, 0, 255) if bad else (0, 200, 0)
        label = f'#{d["id"]} {d["name"]}'
        if sp is not None:
            label += f" {sp:.0f} km/h"
        if d["tag"]:
            label += f' {d["tag"]}'
        cv2.rectangle(frame, (x1, y1), (x2, y2), color, 3 if highlight == d["id"] else 2)
        cv2.putText(frame, label, (x1, max(y1 - 6, 14)), FONT, 0.6, color, 2)
    cv2.putText(frame, f"Limit {limit:.0f} km/h", (10, 28), FONT, 0.8, (0, 255, 255), 2)
    if cw is not None and scene["ped_active"]:
        cv2.putText(frame, "PEDESTRIAN ON CROSSWALK", (10, 58), FONT, 0.7, (255, 0, 255), 2)
    return frame


def save_violation(cfg, notifier, raw, scene, det, kind, speed, source, wall, note=""):
    """wall = เวลาจริงของเฟรม (กล้องสด = ตอนถ่าย, ไฟล์วิดีโอ = เวลาเริ่มวิดีโอ + ตำแหน่งเฟรม)"""
    stamp = wall.strftime("%Y%m%d_%H%M%S")
    out_dir, priv_dir = cfg["output_dir"], cfg.get("private_dir", "private")
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(priv_dir, exist_ok=True)
    name = f'{stamp}_{kind}_id{det["id"]}'
    blurred_path = os.path.join(out_dir, name + "_blur.jpg")
    raw_path = os.path.join(priv_dir, name + ".jpg")
    ts_text = wall.strftime("%Y-%m-%d %H:%M:%S")

    safe = privacy.blur_detections(raw, scene["dets"] + scene["persons"])
    for base, path in ((safe, blurred_path), (raw, raw_path)):
        img = render(base, scene, highlight=det["id"])
        cv2.putText(img, ts_text, (10, img.shape[0] - 12), FONT, 0.8, (255, 255, 255), 2)
        cv2.imwrite(path, img)

    limit = scene["limit"]
    vid = storage.insert_violation(
        cfg["db_path"], ts=ts_text, track_id=det["id"], vehicle=det["name"],
        speed_kmh=round(float(speed or 0.0), 1), limit_kmh=limit,
        image_path=blurred_path, raw_path=raw_path, source=str(source), kind=kind, note=note,
    )
    sp_txt = f" {speed:.0f} km/h" if speed else ""
    print(f'[violation:{kind}] #{vid} {det["name"]}{sp_txt} {note} -> {blurred_path}')
    caption_lines = []

    if notifier:
        lines = [CAPTION[kind]]
        if speed and kind == "speed":
            lines.append(f"ความเร็ว: {speed:.0f} km/h (จำกัด {limit:.0f})")
        if note:
            lines.append(note)
        lines.append(f"ประเภท: {det['name']}")
        lines.append(f"เวลา: {wall.strftime('%d/%m/%Y %H:%M:%S')}")
        lines.append("(ภาพเบลอใบหน้า/ป้ายทะเบียนแล้ว)")
        caption_lines = lines
        notifier.send_async(blurred_path, "\n".join(lines),
                            on_success=lambda: storage.mark_sent(cfg["db_path"], vid))
    return vid, name, "\n".join(caption_lines[:-1])


def reset_tracker(model):
    """ล้าง id ของ ByteTrack หลังภาพขาดช่วง (ไม่ให้เอารถคันเก่ามาต่อกับคันใหม่)"""
    try:
        for tr in getattr(model.predictor, "trackers", None) or []:
            tr.reset()
    except Exception:  # noqa: BLE001  internals ของ ultralytics อาจเปลี่ยนได้ ไม่ใช่เรื่องร้ายแรง
        pass


def fmt_dur(sec):
    sec = int(sec)
    return f"{sec // 3600} ชม. {sec % 3600 // 60} นาที" if sec >= 3600 else f"{sec // 60} นาที {sec % 60} วินาที"


def main():
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--source")
    ap.add_argument("--limit", type=float)
    ap.add_argument("--no-show", action="store_true")
    ap.add_argument("--crosswalk", action=argparse.BooleanOptionalAction, default=None)
    ap.add_argument("--helmet", action=argparse.BooleanOptionalAction, default=None)
    ap.add_argument("--zones", action=argparse.BooleanOptionalAction, default=None,
                    help="ตรวจโซน: ย้อนศร / ขี่บนทางเท้า / จอดในที่ห้ามจอด (ตั้งค่าด้วย calibrate_zones.py)")
    ap.add_argument("--smoke", action=argparse.BooleanOptionalAction, default=None,
                    help="ตรวจควันดำหลังรถบรรทุก/รถเมล์ (ใช้ได้เฉพาะกลางวัน)")
    ap.add_argument("--video-start", help='เวลาที่เริ่มอัดวิดีโอ เช่น "2026-12-10 07:30" (ใช้กับไฟล์วิดีโอ)')
    args = ap.parse_args()

    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    source = parse_source(args.source if args.source is not None else cfg["source"])
    limit = args.limit if args.limit is not None else float(cfg["speed_limit_kmh"])
    show = cfg.get("show_window", True) and not args.no_show
    cross_on = args.crosswalk if args.crosswalk is not None else cfg.get("crosswalk_enabled", False)
    helmet_on = args.helmet if args.helmet is not None else cfg.get("helmet_enabled", False)
    zones_on = args.zones if args.zones is not None else cfg.get("zones_enabled", False)
    smoke_on = args.smoke if args.smoke is not None else cfg.get("smoke_enabled", False)
    live = is_live(source)

    if not os.path.isfile(cfg["calibration_file"]):
        raise SystemExit("ยังไม่มี calibration.json — ตั้งค่าโซนวัดก่อน (python calibrate.py หรือปุ่มใน launcher)")
    cal = Calibration.load(cfg["calibration_file"])
    estimator = SpeedEstimator(cal, window_sec=cfg["window_sec"])
    judge = ViolationJudge(limit, cfg["tolerance_kmh"], cfg["min_hits"])

    crosswalk = None
    if cross_on:
        cw_file = cfg.get("crosswalk_file", "crosswalk.json")
        if os.path.isfile(cw_file):
            crosswalk = CrosswalkMonitor.load(
                cw_file, cal, yield_kmh=cfg.get("yield_speed_kmh", 15), approach_m=cfg.get("approach_m", 15))
        else:
            print(f"[warn] เปิดตรวจทางม้าลายแต่ไม่พบ {cw_file} — ข้ามฟีเจอร์นี้ (ตั้งค่าทางม้าลายก่อน)")

    helmet = None
    if helmet_on:
        hp = cfg.get("helmet_model", "models/helmet.pt")
        if os.path.isfile(hp):
            helmet = HelmetChecker(
                YOLO(hp), conf=cfg.get("helmet_conf", 0.4),
                yes_names=cfg.get("helmet_yes_names", ["helmet", "with helmet"]),
                no_names=cfg.get("helmet_no_names", ["no helmet", "without helmet", "head"]),
                min_box_h=cfg.get("helmet_min_box_px", 50))
            print("โมเดลหมวก (คลาส -> ความหมาย):", helmet.describe_classes())
        else:
            print(f"[warn] เปิดตรวจหมวกแต่ไม่พบไฟล์โมเดล {hp} — ข้ามฟีเจอร์นี้ (ดู README หัวข้อหมวกกันน็อก)")

    zones, wrongway, sidewalk, noparking = [], None, None, None
    if zones_on:
        zf = cfg.get("zones_file", "zones.json")
        if os.path.isfile(zf):
            zones = load_zones(zf)
            zc = cfg.get("zones", {}) or {}
            if any(z.type == "one_way" for z in zones):
                wrongway = WrongWayMonitor(zones, cal, min_kmh=zc.get("wrong_way_min_kmh", 8),
                                           min_hits=zc.get("wrong_way_min_hits", 5),
                                           min_dist_m=zc.get("wrong_way_min_dist_m", 4))
                outside = [z.name for z in zones if z.type == "one_way"
                           and not all(cal.contains(*p) for p in z.points)]
                if outside:
                    print(f"[warn] โซนเดินรถทางเดียวบางส่วนอยู่นอกกรอบเหลือง ส่วนนั้นจะตรวจย้อนศรไม่ได้: {outside}")
            if any(z.type == "sidewalk" for z in zones):
                sidewalk = SidewalkMonitor(zones, min_sec=zc.get("sidewalk_min_sec", 1.0),
                                           min_move_ratio=zc.get("sidewalk_min_move_ratio", 0.6))
            if any(z.type == "no_parking" for z in zones):
                noparking = NoParkingMonitor(zones, default_max_stop_sec=zc.get("no_parking_max_sec", 180),
                                             ghost_ttl_sec=zc.get("no_parking_ghost_sec", 30))
            print("โซน:", ", ".join(f"{z.name}({z.type})" for z in zones) or "ไม่มี")
        else:
            print(f"[warn] เปิดตรวจโซนแต่ไม่พบ {zf} — ข้ามฟีเจอร์นี้ (ตั้งค่าโซนก่อน)")
    sidewalk_classes = set((cfg.get("zones") or {}).get("sidewalk_classes", [2, 3, 5, 7]))

    smoke = None
    if smoke_on:
        sc = cfg.get("smoke", {}) or {}
        smoke = SmokeDetector(classes=sc.get("classes", [5, 7]), dark_delta=sc.get("dark_delta", 25),
                              dark_max=sc.get("dark_max", 120), sat_max=sc.get("sat_max", 60),
                              lag_sec=sc.get("lag_sec", 0.6), min_ratio=sc.get("min_ratio", 0.6),
                              min_hits=sc.get("min_hits", 4), window_sec=sc.get("window_sec", 2.0),
                              min_box_h=sc.get("min_box_px", 60))

    notifier = None
    if cfg.get("telegram_enabled"):
        notifier = TelegramNotifier.from_env()
        if notifier is None:
            print("[warn] telegram_enabled แต่ยังไม่ได้ตั้ง TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID — จะบันทึกอย่างเดียว")

    db = cfg["db_path"]
    storage.connect(db).close()
    removed = storage.purge_raw(db, cfg.get("retention_days", 30))
    if removed:
        print(f"ลบภาพจริงที่เก่ากว่า {cfg.get('retention_days', 30)} วันแล้ว {removed} รายการ")

    model = YOLO(cfg["model"])
    names = model.names
    classes = list(cfg["vehicle_classes"])
    # ตรวจจับคนด้วยเสมอ (ค่าเริ่มต้น) เพื่อเบลอหน้าคนเดินถนนในภาพ/คลิปหลักฐาน ไม่ใช่แค่คนบนรถ
    if (crosswalk or helmet or cfg.get("privacy_detect_persons", True)) and PERSON not in classes:
        classes.append(PERSON)
    use_persons = PERSON in classes

    # ---------- แหล่งภาพ ----------
    stride = int(cfg.get("vid_stride", 1))
    if live:
        cam = LiveSource(source, fail_reads=cfg.get("camera_fail_reads", 15),
                         retry_max_sec=cfg.get("reconnect_max_sec", 30)).start()
        out_fps = float(cfg.get("live_fps", 15))
        outage = OutageTracker(cfg.get("camera_alert_sec", 60), start=time.monotonic())

        def frames():
            while True:
                yield cam.read(timeout=1.0)
    else:
        if not os.path.isfile(str(source)):
            raise SystemExit(f"ไม่พบไฟล์วิดีโอ: {source}")
        start_wall = parse_start_time(args.video_start or cfg["video_start"]) \
            if (args.video_start or cfg.get("video_start")) else None
        vf = VideoFileSource(source, stride=stride, start_wall=start_wall)
        print(f"วิดีโอ {vf.duration / 60:.1f} นาที เริ่ม {vf.start_wall:%Y-%m-%d %H:%M:%S} ({vf.start_note})")
        out_fps = vf.fps / vf.stride
        cam, outage = None, None
        frames = vf.__iter__

    print(f"source={source} limit={limit:.0f} km/h ทางม้าลาย={'เปิด' if crosswalk else 'ปิด'} "
          f"หมวก={'เปิด' if helmet else 'ปิด'} โซน={'เปิด' if zones else 'ปิด'} ควันดำ={'เปิด' if smoke else 'ปิด'}  (กด q ในหน้าต่างเพื่อหยุด)")
    storage.log_event(db, "start", str(source))

    clips = None
    if cfg.get("evidence_clips", True):
        clips = ClipRecorder(render, pre_sec=cfg.get("clip_pre_sec", 3), post_sec=cfg.get("clip_post_sec", 3),
                             fps=cfg.get("clip_fps", 10), max_width=cfg.get("clip_max_width", 960))
    send_clip = bool(cfg.get("telegram_send_clip", False))

    def clip_done(vid, caption):
        def done(blur_path, raw_path):
            storage.set_clips(db, vid, blur_path, raw_path)
            print(f"[clip] #{vid} -> {blur_path}")
            if notifier and send_clip:
                notifier.send_file_async(blur_path, caption + "\n(คลิปเบลอใบหน้า/ป้ายทะเบียนแล้ว)")
        return done

    wr = cfg.get("weekly_report") or {}
    weekly = {"next_check": 0.0}

    def maybe_weekly():
        """ส่งรายงาน 7 วันที่ผ่านมาเข้า Telegram ตามวัน/เวลาที่ตั้ง ครั้งเดียวต่อวัน (จำไว้ในไฟล์ กันส่งซ้ำตอนเปิดโปรแกรมใหม่)"""
        if not wr.get("enabled") or notifier is None or time.monotonic() < weekly["next_check"]:
            return
        weekly["next_check"] = time.monotonic() + 60
        now = datetime.datetime.now()
        if now.weekday() != int(wr.get("weekday", 0)) or now.hour < int(wr.get("hour", 8)):
            return
        rdir = cfg.get("report_dir", "reports")
        stamp = os.path.join(rdir, ".last_weekly")
        today = now.strftime("%Y-%m-%d")
        try:
            with open(stamp, encoding="utf-8") as f:
                if f.read().strip() == today:
                    return
        except OSError:
            pass
        try:
            path, _, text = report.make_report(cfg, now.date() - datetime.timedelta(days=1), 7)
            with open(stamp, "w", encoding="utf-8") as f:
                f.write(today)
            print(f"[report] ส่งรายงานรายสัปดาห์ {path}")
            threading.Thread(target=lambda: notifier.send_text(text) and notifier.send_file(
                path, "รายงานฉบับเต็ม (เปิดในเบราว์เซอร์ พิมพ์เป็น PDF ได้)"), daemon=True).start()
        except Exception as e:  # noqa: BLE001  รายงานพลาดต้องไม่ทำให้การตรวจจับหยุด
            print(f"[report] สร้างรายงานไม่สำเร็จ: {e}")

    tracks = {}  # tid -> สถิติของรถคันนั้น
    hb_every = float(cfg.get("heartbeat_hours", 0) or 0) * 3600
    hb = {"next": time.monotonic() + hb_every, "passages": 0, "violations": 0}

    def finalize(tid, t=None):
        s = tracks.pop(tid, None)
        if s and (s["speeds"] or s["helmet"] or s["yield"] or s["wrong_way"] or s["sidewalk"]):
            sp = s["speeds"]
            storage.insert_passage(
                db, ts=s["ts"], vehicle=s["name"],
                max_kmh=round(max(sp), 1) if sp else None,
                median_kmh=round(statistics.median(sp), 1) if sp else None,
                over_limit=int(s["over"]), helmet=s["helmet"], yield_outcome=s["yield"],
                wrong_way=int(s["wrong_way"]), on_sidewalk=int(s["sidewalk"]))
            hb["passages"] += 1
        judge.forget(tid)
        for m in (crosswalk, helmet, wrongway, sidewalk, smoke):
            if m:
                m.forget(tid)
        if noparking:
            noparking.forget(tid, t)

    def reset_all(t):
        # ไม่ส่ง t ให้ finalize: ห้ามจอดจะไม่จำ "รถที่เพิ่งหายไป" ข้ามช่วงที่ไม่มีภาพ
        # (ไม่รู้ว่าช่วงนั้นรถยังจอดอยู่ไหม จึงต้องเริ่มนับเวลาใหม่)
        for tid in estimator.reset():
            finalize(tid)
        for tid in list(tracks):
            finalize(tid)
        if noparking:
            noparking.clear_ghosts()
        if smoke:
            smoke.clear()
        reset_tracker(model)
        if clips:
            clips.flush()

    def camera_event(ev):
        kind, sec = ev
        if kind == "down":
            msg = f"⚠️ กล้องไม่ส่งภาพมา {fmt_dur(sec)} แล้ว ระบบกำลังพยายามเชื่อมต่อใหม่อัตโนมัติ ({source})"
            storage.log_event(db, "camera_down", f"{sec:.0f}s")
        else:
            msg = f"✅ กล้องกลับมาทำงานแล้ว (ภาพหายไป {fmt_dur(sec)})"
            storage.log_event(db, "camera_up", f"{sec:.0f}s")
        print("[camera]", msg)
        if notifier:
            notifier.send_text_async(msg)

    writer = None
    prev_t = None
    i = 0
    try:
        for item in frames():
            # ---------- ไม่มีภาพใหม่ (กล้องสดหลุด/ช้า) ----------
            if live:
                maybe_weekly()
            if item is None:
                ev = outage.update(time.monotonic(), False)
                if ev:
                    camera_event(ev)
                if show and cv2.waitKey(1) & 0xFF == ord("q"):
                    break
                continue
            raw, t, wall = item
            if outage:
                ev = outage.update(time.monotonic(), True)
                if ev:
                    camera_event(ev)
            if prev_t is not None and t - prev_t > estimator.max_age:
                reset_all(prev_t)  # ภาพขาดช่วงนาน ตำแหน่งเก่าใช้ต่อไม่ได้
            prev_t = t

            r = model.track(raw, persist=True, tracker=cfg.get("tracker", "bytetrack.yaml"), classes=classes,
                            conf=cfg["conf"], imgsz=cfg["imgsz"], verbose=False)[0]

            dets, persons = [], []
            b = r.boxes
            if b is not None and b.id is not None:
                ids = b.id.int().cpu().tolist()
                boxes = b.xyxy.cpu().numpy()
                clss = b.cls.int().cpu().tolist()
                for tid, (x1, y1, x2, y2), c in zip(ids, boxes, clss):
                    box = (float(x1), float(y1), float(x2), float(y2))
                    if c == PERSON:
                        if use_persons:
                            persons.append({"id": tid, "box": box, "name": "person"})
                        continue
                    speed = estimator.update(tid, (x1 + x2) / 2, y2, t)
                    st = tracks.setdefault(tid, {
                        "name": names[c], "ts": wall.strftime("%Y-%m-%d %H:%M:%S"),
                        "speeds": [], "last_speed": None, "helmet": None, "yield": None,
                        "over": False, "wrong_way": False, "sidewalk": False, "tag": ""})
                    if speed is not None:
                        st["speeds"].append(speed)
                        st["last_speed"] = speed
                    dets.append({"id": tid, "box": box, "name": names[c], "cls": c, "speed": speed, "tag": st["tag"]})

            pending = []  # (kind, det, speed, note)

            ped_active = False
            if crosswalk:
                feet = [((p["box"][0] + p["box"][2]) / 2, p["box"][3]) for p in persons]
                ped_active = crosswalk.pedestrian_present(feet, t)
                for d in dets:
                    cx, cy = (d["box"][0] + d["box"][2]) / 2, d["box"][3]
                    if cal.contains(cx, cy):
                        wx, wy = cal.to_world(cx, cy)
                        res = crosswalk.update(t, d["id"], wx, wy, d["speed"])
                        if res:
                            outcome, sp = res
                            tracks[d["id"]]["yield"] = outcome
                            tracks[d["id"]]["tag"] = d["tag"] = "YIELD" if outcome == "yielded" else "NO YIELD"
                            if outcome == "not_yielded":
                                pending.append(("no_yield", d, sp, f"เข้าทางม้าลายด้วย {sp:.0f} km/h ขณะมีคนข้าม"))

            if helmet:
                pboxes = [p["box"] for p in persons]
                for d in dets:
                    if d["cls"] != MOTORCYCLE:
                        continue
                    cx, cy = (d["box"][0] + d["box"][2]) / 2, d["box"][3]
                    if not cal.contains(cx, cy):
                        continue
                    res = helmet.maybe_check(raw, t, d["id"], d["box"], pboxes)
                    if res:
                        st = tracks[d["id"]]
                        st["helmet"] = res
                        st["tag"] = d["tag"] = "HELMET" if res == "yes" else "NO HELMET"
                        if res == "no":
                            pending.append(("no_helmet", d, st["last_speed"], "ตรวจพบผู้ขับขี่ไม่สวมหมวก"))

            if zones:
                for d in dets:
                    st = tracks[d["id"]]
                    x1, y1, x2, y2 = d["box"]
                    foot = ((x1 + x2) / 2, y2)
                    if wrongway and cal.contains(*foot):
                        vel = estimator.velocity(d["id"]) if d["speed"] is not None else None
                        res = wrongway.update(d["id"], foot, cal.to_world(*foot), d["speed"], vel)
                        if res:
                            zname, sp = res
                            st["wrong_way"] = True
                            st["tag"] = d["tag"] = "WRONG WAY"
                            pending.append(("wrong_way", d, sp, f"วิ่งสวนทางในโซน '{zname}' ~{sp:.0f} km/h"))
                    if sidewalk and d["cls"] in sidewalk_classes:
                        res = sidewalk.update(d["id"], t, foot, y2 - y1)
                        if res:
                            zname, sec = res
                            st["sidewalk"] = True
                            st["tag"] = d["tag"] = "SIDEWALK"
                            pending.append(("sidewalk", d, st["last_speed"], f"เคลื่อนที่บนทางเท้า '{zname}'"))
                    if noparking:
                        res = noparking.update(d["id"], t, foot, d["box"])
                        if res:
                            zname, sec = res
                            st["tag"] = d["tag"] = "NO PARKING"
                            pending.append(("no_parking", d, None, f"จอดในโซน '{zname}' นาน {fmt_dur(sec)}"))
                        elif not d["tag"]:
                            info = noparking.parked_info(d["id"], t)
                            if info and info[0] >= 10:
                                d["tag"] = f"STOP {int(info[0])}/{int(info[1])}s"

            if smoke:
                for tid, ratio in smoke.update(raw, t, dets):
                    d = next(x for x in dets if x["id"] == tid)
                    tracks[tid]["tag"] = d["tag"] = "BLACK SMOKE"
                    pending.append(("black_smoke", d, tracks[tid]["last_speed"],
                                    f"พบควันสีเข้มค้างหลังรถ (~{ratio * 100:.0f}% ของพื้นที่ท้ายรถ) — ดูคลิปเพื่อยืนยัน"))

            for d in dets:
                avg = judge.check(d["id"], d["speed"])
                if avg is not None:
                    tracks[d["id"]]["over"] = True
                    pending.append(("speed", d, avg, ""))

            scene = {"cal": cal, "limit": limit, "crosswalk": crosswalk, "persons": persons,
                     "dets": dets, "ped_active": ped_active, "zones": zones}
            if clips:
                clips.push(raw, t, wall, scene)
            for kind, d, sp, note in pending:
                vid, name, caption = save_violation(cfg, notifier, raw, scene, d, kind, sp, source, wall, note)
                hb["violations"] += 1
                if clips:
                    clips.start(raw, t, wall, scene, d["id"],
                                os.path.join(cfg["output_dir"], name + "_blur"),
                                os.path.join(cfg.get("private_dir", "private"), name),
                                on_done=clip_done(vid, caption or CAPTION[kind]))

            if i % 30 == 0:
                for tid in estimator.cleanup(t):
                    finalize(tid, t)
            i += 1

            if hb_every and time.monotonic() >= hb["next"]:
                msg = (f"🟢 ระบบทำงานปกติ ({source})\nช่วง {hb_every / 3600:.0f} ชม. ที่ผ่านมา: "
                       f"รถผ่าน {hb['passages']} คัน, รายการผิด {hb['violations']} รายการ")
                if cam is not None and cam.reconnects:
                    msg += f"\nกล้องเชื่อมต่อใหม่ไปแล้ว {cam.reconnects} ครั้ง"
                print("[heartbeat]", msg.replace("\n", " | "))
                if notifier:
                    notifier.send_text_async(msg)
                hb.update(next=time.monotonic() + hb_every, passages=0, violations=0)

            if show or cfg.get("save_video"):
                frame = render(raw, scene)
                if cfg.get("save_video"):
                    if writer is None:
                        hh, ww = frame.shape[:2]
                        writer = cv2.VideoWriter(cfg["save_video"], cv2.VideoWriter_fourcc(*"mp4v"), out_fps, (ww, hh))
                    writer.write(frame)
                if show:
                    view = frame
                    if frame.shape[1] > 1280:
                        s = 1280 / frame.shape[1]
                        view = cv2.resize(frame, None, fx=s, fy=s)
                    cv2.imshow("speed detector", view)
                    if cv2.waitKey(1) & 0xFF == ord("q"):
                        break
    except KeyboardInterrupt:
        pass
    finally:
        if cam is not None:
            cam.stop()
        if clips:
            print("กำลังบันทึกคลิปที่ค้างอยู่…")
            clips.close()
        for tid in list(tracks):
            finalize(tid, prev_t)
        if writer:
            writer.release()
        cv2.destroyAllWindows()
        storage.log_event(db, "stop", str(source))
        print("หยุดแล้ว")


if __name__ == "__main__":
    main()
