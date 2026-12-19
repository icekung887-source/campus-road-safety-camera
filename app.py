"""แอปหน้าตาใหม่ (ธีมมืด) แทน launcher.py
เปิดด้วย start_app.bat หรือ python app.py
หน้าตาอยู่ใน ui/index.html ส่วนนี้คือคำสั่งที่หน้าเว็บเรียกใช้ (js_api)
"""
import base64
import collections
import datetime
import json
import os
import sqlite3
import subprocess
import sys
import threading
import webbrowser

FROZEN = getattr(sys, "frozen", False)
HERE = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
os.chdir(HERE)
# ไฟล์ของโปรแกรม (ui/, *.py) อยู่ใน _MEIPASS ตอนเป็น exe ส่วนข้อมูลอยู่ข้าง exe
BUNDLE = getattr(sys, "_MEIPASS", HERE)
SETTINGS_FILE = os.path.join(HERE, "launcher_settings.json")
ENV_FILE = os.path.join(HERE, ".env")
DASH_URL = "http://localhost:8501"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ZONE_TYPES = ("one_way", "sidewalk", "no_parking")


def script_cmd(script, args):
    """คำสั่งรันสคริปต์ของโปรเจกต์ ตอนเป็น exe ให้ exe ตัวเองรันแทน python"""
    if FROZEN:
        return [sys.executable, "--run", script] + args
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        exe = exe[: -len("pythonw.exe")] + "python.exe"
    return [exe, "-u", os.path.join(BUNDLE, script)] + args


def read_env():
    data = {}
    if os.path.isfile(ENV_FILE):
        with open(ENV_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    data[k.strip()] = v.strip()
    return data


def write_env(updates):
    lines = []
    if os.path.isfile(ENV_FILE):
        with open(ENV_FILE, encoding="utf-8") as f:
            lines = f.read().splitlines()
    out, seen = [], set()
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and key in updates:
            out.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in updates.items() if k not in seen]
    with open(ENV_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


class Api:
    def __init__(self):
        import yaml

        cfg_path = os.path.join(HERE, "config.yaml")
        if not os.path.isfile(cfg_path):
            cfg_path = os.path.join(BUNDLE, "config.yaml")
        with open(cfg_path, encoding="utf-8") as f:
            self.cfg = yaml.safe_load(f)
        self.settings = load_json(SETTINGS_FILE, {}) or {}
        self.proc = None
        self.dash = None
        self.lines = collections.deque(maxlen=400)
        self.line_no = 0
        self.lock = threading.Lock()
        self.window = None

    # ---------- ตัวช่วย ----------
    def _f(self, key, default):
        return os.path.join(HERE, self.cfg.get(key, default))

    def _save_settings(self, **kw):
        self.settings.update(kw)
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(self.settings, f, ensure_ascii=False, indent=2)

    def _log(self, text):
        with self.lock:
            self.lines.append(f"{datetime.datetime.now():%H:%M:%S}  {text}")
            self.line_no += 1

    def _running(self):
        return self.proc is not None and self.proc.poll() is None

    def _check_source(self, s):
        s = (s or "").strip().strip('"')
        if not s:
            return None, "เลือกไฟล์วิดีโอ หรือกด 'เว็บแคม' ก่อน"
        if s.isdigit() or s.lower().startswith(("http://", "https://", "rtsp://")):
            return s, None
        full = os.path.join(HERE, s)
        if not os.path.isfile(full):
            return None, f"หาไฟล์นี้ไม่เจอ: {s}"
        if not os.path.abspath(full).isascii():
            return None, "OpenCV เปิดไฟล์ที่พาธมีภาษาไทยไม่ได้ ย้ายวิดีโอไปไว้ในโฟลเดอร์ videos และตั้งชื่อเป็นภาษาอังกฤษ"
        return s, None

    def _spawn(self, script, args, label):
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONUNBUFFERED="1")
        p = subprocess.Popen(
            script_cmd(script, args), cwd=HERE, env=env, creationflags=NO_WINDOW,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
        )

        def reader():
            for line in p.stdout:
                line = line.rstrip()
                if line:
                    self._log(line)
            p.wait()
            ok = p.returncode in (0, None) or label == "ตรวจจับ" and p.returncode in (1, 15, -15)
            self._log(f"{label}: {'เสร็จแล้ว' if ok else 'หยุดเพราะเกิดข้อผิดพลาด (รหัส %s)' % p.returncode}")

        threading.Thread(target=reader, daemon=True).start()
        return p

    # ---------- เรียกจากหน้าเว็บ ----------
    def init(self):
        cal = load_json(self._f("calibration_file", "calibration.json"))
        cross = load_json(self._f("crosswalk_file", "crosswalk.json"))
        zones = load_json(self._f("zones_file", "zones.json"), {}) or {}
        s = self.settings
        return {
            "source": s.get("source", ""),
            "limit": s.get("limit", self.cfg.get("speed_limit_kmh", 30)),
            "toggles": {
                "crosswalk": s.get("use_crosswalk", False), "helmet": s.get("use_helmet", False),
                "zones": s.get("use_zones", False), "smoke": s.get("use_smoke", False),
            },
            "calibration": cal, "calibrated_source": s.get("calibrated_source"),
            "crosswalk": (cross or {}).get("image_points", []),
            "zones": zones.get("zones", []),
            "helmet_model": os.path.isfile(self._f("helmet_model", "models/helmet.pt")),
            "telegram": bool(read_env().get("TELEGRAM_BOT_TOKEN")),
        }

    def pick_file(self):
        import webview

        start = os.path.join(HERE, "videos")
        res = self.window.create_file_dialog(
            webview.OPEN_DIALOG, directory=start if os.path.isdir(start) else HERE,
            file_types=("Video (*.mp4;*.avi;*.mov;*.mkv;*.m4v)", "All files (*.*)"),
        )
        if not res:
            return None
        p = res[0]
        try:
            p = os.path.relpath(p, HERE)
        except ValueError:
            pass
        return p.replace("\\", "/")

    def grab(self, source):
        import cv2

        src, err = self._check_source(source)
        if err:
            return {"error": err}
        if self._running():
            return {"error": "ปิดการตรวจจับก่อน แล้วค่อยดึงภาพมาตั้งจุด"}
        cam = int(src) if src.isdigit() else src
        if isinstance(cam, str) and cam.lower().endswith((".jpg", ".jpeg", ".png")):
            frame = cv2.imread(cam)
        else:
            cap = cv2.VideoCapture(cam)
            frame = None
            for _ in range(10):  # ข้ามเฟรมแรกๆ ของสตรีม
                ok, f = cap.read()
                if ok:
                    frame = f
            cap.release()
        if frame is None:
            return {"error": f"เปิดภาพไม่ได้: {src}"}
        h, w = frame.shape[:2]
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        self._save_settings(source=src)
        return {"img": "data:image/jpeg;base64," + base64.b64encode(buf).decode(), "w": w, "h": h}

    def save_layout(self, data):
        """บันทึกจุดที่คลิกในหน้าแอป: โซนวัดความเร็ว ทางม้าลาย และโซนอื่น"""
        from speed_core import Calibration
        from zones import Zone, save_zones

        saved = []
        sp = data.get("speed") or []
        if len(sp) == 4:
            try:
                w, l = float(data.get("width_m")), float(data.get("length_m"))
                if w <= 0 or l <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                return {"error": "ใส่ความกว้างและความยาวจริงเป็นเมตร (มากกว่า 0)"}
            Calibration(sp, w, l).save(self._f("calibration_file", "calibration.json"))
            self._save_settings(calibrated_source=data.get("source") or self.settings.get("source"))
            saved.append("โซนวัดความเร็ว")
        elif sp:
            return {"error": "โซนวัดความเร็วต้องมี 4 จุดพอดี"}
        cr = data.get("crosswalk") or []
        if len(cr) >= 3:
            with open(self._f("crosswalk_file", "crosswalk.json"), "w", encoding="utf-8") as f:
                json.dump({"image_points": [list(p) for p in cr]}, f, indent=2)
            saved.append("ทางม้าลาย")
        elif cr:
            return {"error": "ทางม้าลายต้องมีอย่างน้อย 3 จุด"}
        zs, counts = [], collections.Counter()
        for z in data.get("zones") or []:
            t = z.get("type")
            counts[t] += 1
            try:
                zs.append(Zone(f"{t}_{counts[t]}", t, z["points"], z.get("arrow"), z.get("max_stop_sec")))
            except (ValueError, KeyError) as e:
                return {"error": f"โซนไม่ถูกต้อง: {e}"}
        if zs or os.path.isfile(self._f("zones_file", "zones.json")):
            save_zones(self._f("zones_file", "zones.json"), zs)
            saved.append(f"โซนอื่น {len(zs)} โซน")
        self._log("บันทึก: " + (", ".join(saved) if saved else "ไม่มีอะไรเปลี่ยน"))
        return {"ok": ", ".join(saved)}

    def start(self, opts):
        if self._running():
            return {"error": "กำลังตรวจจับอยู่แล้ว"}
        src, err = self._check_source(opts.get("source"))
        if err:
            return {"error": err}
        try:
            limit = float(opts.get("limit"))
            if limit <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return {"error": "ความเร็วจำกัดต้องเป็นตัวเลข เช่น 30"}
        if not os.path.isfile(self._f("calibration_file", "calibration.json")):
            return {"error": "ยังไม่ได้ตั้งโซนวัดความเร็ว: คลิกมุมถนน 4 จุด ใส่ขนาดจริง แล้วกดบันทึกก่อน"}
        t = opts.get("toggles", {})
        need = {"crosswalk": ("crosswalk_file", "crosswalk.json", "ยังไม่ได้วาดทางม้าลาย"),
                "zones": ("zones_file", "zones.json", "ยังไม่ได้วาดโซนย้อนศร/ทางเท้า/ห้ามจอด"),
                "helmet": ("helmet_model", "models/helmet.pt", "ไม่พบโมเดลหมวก models/helmet.pt")}
        args = ["--source", src, "--limit", str(limit)]
        for k in ("crosswalk", "helmet", "zones", "smoke"):
            on = bool(t.get(k))
            if on and k in need and not os.path.isfile(self._f(need[k][0], need[k][1])):
                return {"error": need[k][2] + " หรือปิดสวิตช์นั้นก่อน"}
            args.append(f"--{k}" if on else f"--no-{k}")
        self._save_settings(source=src, limit=limit, use_crosswalk=bool(t.get("crosswalk")),
                            use_helmet=bool(t.get("helmet")), use_zones=bool(t.get("zones")),
                            use_smoke=bool(t.get("smoke")))
        warn = None
        cal_src = self.settings.get("calibrated_source")
        if cal_src and cal_src != src:
            warn = f"โซนวัดตั้งจาก {cal_src} ถ้ามุมกล้องต่างจากตอนนี้ ความเร็วจะผิด"
            self._log("คำเตือน: " + warn)
        self._log(f"เริ่มตรวจจับ {src} ความเร็วจำกัด {limit:g} km/h")
        self.proc = self._spawn("speed_detector.py", args, "ตรวจจับ")
        return {"ok": True, "warn": warn}

    def stop(self):
        if self._running():
            self.proc.terminate()
            self._log("สั่งหยุดตรวจจับ")
        return True

    def poll(self, since):
        with self.lock:
            new = self.line_no - since
            lines = list(self.lines)[-new:] if new > 0 else []
            n = self.line_no
        return {"lines": lines, "n": n, "running": self._running(), **self._stats()}

    def _stats(self):
        db = self._f("db_path", "violations.db")
        out = {"stats": None, "recent": []}
        if not os.path.isfile(db):
            return out
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            cur = con.cursor()
            day = cur.execute("SELECT substr(max(ts),1,10) FROM passages").fetchone()[0]
            if day:
                prev = (datetime.date.fromisoformat(day) - datetime.timedelta(days=1)).isoformat()

                def q(sql, d):
                    return cur.execute(sql, (d + "%",)).fetchone()

                n, avg = q("SELECT count(*), avg(max_kmh) FROM passages WHERE ts LIKE ?", day)
                n0, avg0 = q("SELECT count(*), avg(max_kmh) FROM passages WHERE ts LIKE ?", prev)
                v = q("SELECT count(*) FROM violations WHERE ts LIKE ?", day)[0]
                v0 = q("SELECT count(*) FROM violations WHERE ts LIKE ?", prev)[0]
                out["stats"] = {"day": day, "cars": n, "cars0": n0, "viol": v, "viol0": v0,
                                "avg": avg, "avg0": avg0}
            ev = cur.execute("SELECT kind, ts FROM events WHERE kind IN ('camera_down','camera_up','start','stop') "
                             "ORDER BY id DESC LIMIT 1").fetchone()
            out["camera"] = list(ev) if ev else None
            out["pending"] = cur.execute("SELECT count(*) FROM violations WHERE status='new'").fetchone()[0]
            out["recent"] = [list(r) for r in cur.execute(
                "SELECT id, kind, vehicle, speed_kmh, ts, status, image_path FROM violations ORDER BY id DESC LIMIT 6")]
            con.close()
        except sqlite3.Error as e:
            out["db_error"] = str(e)
        return out

    def view(self, vid):
        db = self._f("db_path", "violations.db")
        con = sqlite3.connect(db)
        row = con.execute("SELECT image_path FROM violations WHERE id=?", (int(vid),)).fetchone()
        con.close()
        p = row and row[0] and os.path.join(HERE, row[0])
        if p and os.path.isfile(p) and hasattr(os, "startfile"):
            os.startfile(p)  # ภาพที่เบลอแล้วเท่านั้น
            return True
        return False

    def open_dashboard(self):
        if self.dash is None or self.dash.poll() is not None:
            logf = open(os.path.join(HERE, "dashboard.log"), "w", encoding="utf-8")
            if FROZEN:
                cmd = [sys.executable, "--dashboard"]
            else:
                cmd = script_cmd("dashboard.py", [])[:1] + ["-m", "streamlit", "run", os.path.join(BUNDLE, "dashboard.py"),
                                                           "--server.headless", "true", "--server.address", "localhost", "--server.port", "8501",
                                                           "--browser.gatherUsageStats", "false"]
            self.dash = subprocess.Popen(cmd, cwd=HERE, env=dict(os.environ, PYTHONUTF8="1"), creationflags=NO_WINDOW,
                                         stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT)
            self._log("กำลังเปิดแดชบอร์ด… (ถ้าหน้าเว็บไม่ขึ้น ดูไฟล์ dashboard.log)")
            threading.Timer(4.0, lambda: webbrowser.open(DASH_URL)).start()
        else:
            webbrowser.open(DASH_URL)
        return True

    def report(self):
        self._log("กำลังสร้างรายงาน 7 วัน…")
        self._spawn("report.py", ["--days", "7", "--open"], "รายงาน")
        return True

    def open_folder(self):
        path = self._f("output_dir", "violations")
        os.makedirs(path, exist_ok=True)
        if hasattr(os, "startfile"):
            os.startfile(path)
        return True

    def telegram_get(self):
        env = read_env()
        return {"token": env.get("TELEGRAM_BOT_TOKEN", ""), "chat": env.get("TELEGRAM_CHAT_ID", "")}

    def telegram_save(self, token, chat):
        write_env({"TELEGRAM_BOT_TOKEN": token.strip(), "TELEGRAM_CHAT_ID": chat.strip()})
        return True

    def telegram_test(self, token, chat):
        import requests

        try:
            r = requests.post(f"https://api.telegram.org/bot{token.strip()}/sendMessage",
                              data={"chat_id": chat.strip(), "text": "ทดสอบจากระบบกล้องความปลอดภัยถนน: ส่งสำเร็จ ✅"},
                              timeout=15)
            return {"ok": True} if r.ok else {"error": r.json().get("description", r.text)}
        except Exception as e:  # noqa: BLE001
            return {"error": f"ตรวจอินเทอร์เน็ตแล้วลองใหม่ ({e})"}

    def shutdown(self):
        for p in (self.proc, self.dash):
            if p is not None and p.poll() is None:
                p.terminate()


def run_embedded():
    """ตอนเป็น exe: --run script.py ... / --dashboard ให้ exe ตัวเองทำงานแทน python"""
    import runpy

    # exe แบบไม่มีหน้าต่างดำ: ถ้าไม่มีที่ให้พิมพ์ข้อความ ให้ทิ้งไปแทนการ error
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
        else:  # ข้อความไทย/อีโมจิ ต้องเป็น utf-8 ไม่งั้น error ตอนพิมพ์
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError):
                pass
    if sys.argv[1] == "--run":
        script = os.path.join(BUNDLE, sys.argv[2])
        sys.argv = [script] + sys.argv[3:]
        sys.path.insert(0, BUNDLE)
        runpy.run_path(script, run_name="__main__")
    else:
        from streamlit.web import cli as stcli

        sys.argv = ["streamlit", "run", os.path.join(BUNDLE, "dashboard.py"), "--server.headless", "true", "--server.address", "localhost",
                    "--server.port", "8501", "--browser.gatherUsageStats", "false", "--global.developmentMode", "false"]
        sys.exit(stcli.main())


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("--run", "--dashboard"):
        return run_embedded()
    import webview

    ico = os.path.join(BUNDLE, "ui", "icon.ico")
    if sys.platform == "win32":
        # ให้ทาสก์บาร์แยกเป็นแอปของเราเอง ไม่รวมกับไอคอน Python
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CampusRoadSafety.RoadSafetyCam")
        except Exception:  # noqa: BLE001
            pass

    api = Api()
    win = webview.create_window("Road Safety Cam", os.path.join(BUNDLE, "ui", "index.html"), js_api=api,
                                width=1360, height=860, min_size=(1000, 680), background_color="#070b14")
    api.window = win
    win.events.closed += api.shutdown

    webview.start(debug="--debug" in sys.argv, icon=ico if os.path.isfile(ico) else None)


if __name__ == "__main__":
    main()
