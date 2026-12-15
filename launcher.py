"""หน้าต่างควบคุมโปรแกรม: กดปุ่มแทนการพิมพ์คำสั่งใน cmd
เปิดด้วยการดับเบิลคลิก start_app.bat
"""
import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
SETTINGS_FILE = os.path.join(HERE, "launcher_settings.json")
ENV_FILE = os.path.join(HERE, ".env")
DASH_URL = "http://localhost:8501"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def python_exe():
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        exe = exe[: -len("pythonw.exe")] + "python.exe"
    return exe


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
    for k, v in updates.items():
        if k not in seen:
            out.append(f"{k}={v}")
    with open(ENV_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ระบบตรวจจับรถเกินความเร็ว")
        self.geometry("880x720")
        self.minsize(640, 600)

        with open("config.yaml", encoding="utf-8") as f:
            self.cfg = yaml.safe_load(f)
        self.settings = self.load_settings()
        self.proc = None
        self.dash = None
        self.q = queue.Queue()

        self.source = tk.StringVar(value=self.settings.get("source", str(self.cfg["source"])))
        self.limit = tk.StringVar(value=str(self.settings.get("limit", self.cfg["speed_limit_kmh"])))
        self.status = tk.StringVar(value="พร้อมใช้งาน")
        self.cal_text = tk.StringVar()
        self.use_cross = tk.BooleanVar(value=self.settings.get("use_crosswalk", bool(self.cfg.get("crosswalk_enabled", False))))
        self.use_helmet = tk.BooleanVar(value=self.settings.get("use_helmet", bool(self.cfg.get("helmet_enabled", False))))
        self.use_smoke = tk.BooleanVar(value=self.settings.get("use_smoke", bool(self.cfg.get("smoke_enabled", False))))
        self.use_zones = tk.BooleanVar(value=self.settings.get("use_zones", bool(self.cfg.get("zones_enabled", False))))

        self.build_ui()
        self.refresh_cal_label()
        self.after(100, self.pump)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------- การตั้งค่าที่จำไว้ ----------
    def load_settings(self):
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def save_settings(self, **kw):
        self.settings.update(kw)
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(self.settings, f, ensure_ascii=False, indent=2)

    # ---------- หน้าตา ----------
    def build_ui(self):
        style = ttk.Style(self)
        style.configure("Big.TButton", padding=(14, 8), font=("Segoe UI", 11))
        pad = {"padx": 12, "pady": 6}

        box1 = ttk.LabelFrame(self, text="1  เลือกภาพที่จะตรวจ")
        box1.pack(fill="x", **pad)
        row = ttk.Frame(box1)
        row.pack(fill="x", padx=8, pady=(8, 2))
        ttk.Entry(row, textvariable=self.source).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="เลือกไฟล์วิดีโอ…", command=self.pick_file).pack(side="left", padx=(8, 0))
        ttk.Button(row, text="ใช้เว็บแคม", command=lambda: self.source.set("0")).pack(side="left", padx=(6, 0))
        ttk.Label(
            box1,
            text="ใส่ที่อยู่กล้องได้ เช่น http://192.168.1.50:8080/video (มือถือ) หรือ rtsp://... (กล้องวงจรปิด)",
            foreground="#555",
        ).pack(anchor="w", padx=8, pady=(0, 8))

        box2 = ttk.LabelFrame(self, text="2  ตั้งค่าโซนวัดความเร็ว (ทำครั้งเดียวต่อมุมกล้อง)")
        box2.pack(fill="x", **pad)
        row = ttk.Frame(box2)
        row.pack(fill="x", padx=8, pady=8)
        self.btn_cal = ttk.Button(row, text="ตั้งค่าโซนวัด (Calibrate)", style="Big.TButton", command=self.calibrate)
        self.btn_cal.pack(side="left")
        self.btn_cross_cal = ttk.Button(row, text="ตั้งค่าทางม้าลาย (ถ้าจะใช้)", command=self.calibrate_crosswalk)
        self.btn_cross_cal.pack(side="left", padx=(8, 0))
        self.btn_zones = ttk.Button(row, text="ตั้งค่าโซน (ย้อนศร/ทางเท้า/ห้ามจอด)", command=self.calibrate_zones)
        self.btn_zones.pack(side="left", padx=(8, 0))
        ttk.Label(row, textvariable=self.cal_text, foreground="#555").pack(side="left", padx=12)

        box3 = ttk.LabelFrame(self, text="3  ตรวจจับ")
        box3.pack(fill="x", **pad)
        row = ttk.Frame(box3)
        row.pack(fill="x", padx=8, pady=8)
        ttk.Label(row, text="ความเร็วจำกัด (km/h)").pack(side="left")
        ttk.Spinbox(row, from_=5, to=200, width=6, textvariable=self.limit).pack(side="left", padx=(6, 18))
        self.btn_start = ttk.Button(row, text="เริ่มตรวจจับ", style="Big.TButton", command=self.start)
        self.btn_start.pack(side="left")
        self.btn_stop = ttk.Button(row, text="หยุด", command=self.stop, state="disabled")
        self.btn_stop.pack(side="left", padx=8)
        row2 = ttk.Frame(box3)
        row2.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Checkbutton(row2, text="ตรวจทางม้าลาย (รถชะลอให้คนข้ามไหม)", variable=self.use_cross).pack(side="left")
        ttk.Checkbutton(row2, text="ตรวจหมวกกันน็อก (ต้องมีโมเดล ดู README)", variable=self.use_helmet).pack(side="left", padx=16)
        row3 = ttk.Frame(box3)
        row3.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Checkbutton(row3, text="ตรวจโซน: รถย้อนศร / ขี่บนทางเท้า / จอดในที่ห้ามจอด", variable=self.use_zones).pack(side="left")
        ttk.Checkbutton(row3, text="ตรวจควันดำ (กลางวัน)", variable=self.use_smoke).pack(side="left", padx=16)

        box4 = ttk.LabelFrame(self, text="4  ดูผลและส่งต่อ")
        box4.pack(fill="x", **pad)
        row = ttk.Frame(box4)
        row.pack(fill="x", padx=8, pady=8)
        ttk.Button(row, text="เปิดแดชบอร์ด (เว็บ)", command=self.open_dashboard).pack(side="left")
        ttk.Button(row, text="เปิดโฟลเดอร์ภาพที่บันทึก", command=self.open_folder).pack(side="left", padx=8)
        ttk.Button(row, text="ตั้งค่า Telegram…", command=self.telegram_dialog).pack(side="left")
        ttk.Button(row, text="รายงาน 7 วัน", command=self.weekly_report).pack(side="left", padx=8)

        box5 = ttk.LabelFrame(self, text="บันทึกการทำงาน")
        box5.pack(fill="both", expand=True, **pad)
        self.logbox = tk.Text(box5, height=8, wrap="word", state="disabled", font=("Consolas", 9))
        sb = ttk.Scrollbar(box5, command=self.logbox.yview)
        self.logbox.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.logbox.pack(fill="both", expand=True, padx=(8, 0), pady=8)

        ttk.Label(self, textvariable=self.status, relief="sunken", anchor="w", padding=(8, 3)).pack(fill="x", side="bottom")

    def log(self, text):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", text + "\n")
        if int(self.logbox.index("end-1c").split(".")[0]) > 600:
            self.logbox.delete("1.0", "100.0")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def refresh_cal_label(self):
        if not os.path.isfile(self.cfg["calibration_file"]):
            self.cal_text.set("ยังไม่ได้ตั้งค่า")
        else:
            src = self.settings.get("calibrated_source")
            self.cal_text.set(f"ตั้งค่าแล้ว (ใช้กับ: {src})" if src else "ตั้งค่าแล้ว")

    # ---------- ตัวช่วย ----------
    def busy(self):
        if self.proc is not None and self.proc.poll() is None:
            messagebox.showinfo("กำลังทำงานอยู่", "มีงานที่กำลังรันอยู่ ปิดหรือกด 'หยุด' ก่อน")
            return True
        return False

    def pick_file(self):
        p = filedialog.askopenfilename(
            title="เลือกไฟล์วิดีโอ",
            initialdir=os.path.join(HERE, "videos"),
            filetypes=[("Video", "*.mp4 *.avi *.mov *.mkv *.m4v"), ("ทุกไฟล์", "*.*")],
        )
        if p:
            try:
                p = os.path.relpath(p, HERE)
            except ValueError:
                pass
            self.source.set(p.replace("\\", "/"))

    def get_source(self):
        s = self.source.get().strip().strip('"')
        if not s:
            messagebox.showwarning("ยังไม่ได้เลือกภาพ", "เลือกไฟล์วิดีโอ หรือกด 'ใช้เว็บแคม' ก่อน")
            return None
        if not s.isdigit() and not s.lower().startswith(("http://", "https://", "rtsp://")):
            if not os.path.isfile(os.path.join(HERE, s)):
                messagebox.showwarning("ไม่พบไฟล์", f"หาไฟล์นี้ไม่เจอ:\n{s}")
                return None
            if not os.path.abspath(os.path.join(HERE, s)).isascii():
                messagebox.showwarning(
                    "ชื่อไฟล์เป็นภาษาไทย",
                    "OpenCV เปิดไฟล์ที่พาธมีภาษาไทยไม่ได้\nย้ายวิดีโอไปไว้ในโฟลเดอร์ videos และตั้งชื่อเป็นภาษาอังกฤษ",
                )
                return None
        return s

    def start_proc(self, args, label, ctx=None):
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONUNBUFFERED="1")
        p = subprocess.Popen(
            [python_exe(), "-u"] + args,
            cwd=HERE, env=env, creationflags=NO_WINDOW,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
        )

        def reader():
            for line in p.stdout:
                self.q.put(("log", line.rstrip()))
            p.wait()
            self.q.put(("done", (label, p.returncode, ctx)))

        threading.Thread(target=reader, daemon=True).start()
        return p

    def pump(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "log":
                    self.log(data)
                else:
                    self.finished(*data)
        except queue.Empty:
            pass
        self.after(100, self.pump)

    def set_running(self, running):
        self.btn_start.configure(state="disabled" if running else "normal")
        self.btn_cal.configure(state="disabled" if running else "normal")
        self.btn_cross_cal.configure(state="disabled" if running else "normal")
        self.btn_zones.configure(state="disabled" if running else "normal")
        self.btn_stop.configure(state="normal" if running else "disabled")

    def finished(self, label, rc, ctx):
        if label != "report":
            self.set_running(False)
        if label == "calibrate":
            if rc == 0:
                self.save_settings(calibrated_source=ctx)
                self.refresh_cal_label()
                self.status.set("ตั้งค่าโซนวัดแล้ว")
                messagebox.showinfo("เสร็จแล้ว", "บันทึกโซนวัดแล้ว กด 'เริ่มตรวจจับ' ได้เลย")
            else:
                self.status.set("ยกเลิกการตั้งค่าโซนวัด")
        elif label == "crosswalk":
            if rc == 0:
                self.status.set("ตั้งค่าทางม้าลายแล้ว")
                messagebox.showinfo("เสร็จแล้ว", "บันทึกตำแหน่งทางม้าลายแล้ว ติ๊ก 'ตรวจทางม้าลาย' แล้วกด 'เริ่มตรวจจับ' ได้เลย")
            else:
                self.status.set("ยกเลิกการตั้งค่าทางม้าลาย")
        elif label == "zones":
            if rc == 0:
                self.status.set("บันทึกโซนแล้ว")
                messagebox.showinfo("เสร็จแล้ว", "บันทึกโซนแล้ว ติ๊ก 'ตรวจโซน' แล้วกด 'เริ่มตรวจจับ' ได้เลย")
            else:
                self.status.set("ยกเลิกการตั้งค่าโซน")
        elif label == "report":
            self.status.set("สร้างรายงานแล้ว (เปิดในเบราว์เซอร์)" if rc == 0 else "สร้างรายงานไม่สำเร็จ (ดูบันทึกการทำงาน)")
            return
        else:
            self.status.set("หยุดตรวจจับแล้ว" if rc in (0, None) else "โปรแกรมหยุดเพราะเกิดข้อผิดพลาด (ดูบันทึกการทำงาน)")

    # ---------- ปุ่มต่างๆ ----------
    def calibrate(self):
        if self.busy():
            return
        src = self.get_source()
        if src is None:
            return
        messagebox.showinfo(
            "วิธีตั้งค่าโซนวัด",
            "จะมีหน้าต่างภาพขึ้นมา\n\n"
            "คลิก 4 มุมของสี่เหลี่ยมบนพื้นถนนตามลำดับ\n"
            "1 ไกลซ้าย → 2 ไกลขวา → 3 ใกล้ขวา → 4 ใกล้ซ้าย\n"
            "แล้วกด Enter ที่หน้าต่างภาพ\n"
            "(u = ย้อนจุด, r = เริ่มใหม่, q = ยกเลิก)\n\n"
            "จากนั้นโปรแกรมจะถามความกว้างและความยาวจริงเป็นเมตร",
        )
        self.proc = self.start_proc(["calibrate.py", "--gui", "--source", src], "calibrate", ctx=src)
        self.set_running(True)
        self.status.set("กำลังตั้งค่าโซนวัด… ดูที่หน้าต่างภาพ")

    def calibrate_crosswalk(self):
        if self.busy():
            return
        if not os.path.isfile(self.cfg["calibration_file"]):
            messagebox.showwarning("ตั้งค่าโซนวัดก่อน", "กดปุ่ม 'ตั้งค่าโซนวัด (Calibrate)' ก่อน แล้วค่อยตั้งทางม้าลาย")
            return
        src = self.get_source()
        if src is None:
            return
        messagebox.showinfo(
            "วิธีตั้งค่าทางม้าลาย",
            "จะมีหน้าต่างภาพขึ้นมา (มีกรอบเหลืองคือโซนวัดความเร็วที่ตั้งไว้)\n\n"
            "คลิกมุมรอบทางม้าลายอย่างน้อย 3 จุด แล้วกด Enter\n"
            "(u = ย้อนจุด, r = เริ่มใหม่, q = ยกเลิก)\n\n"
            "ทางม้าลายและช่วงก่อนถึงควรอยู่ในกรอบเหลือง",
        )
        self.proc = self.start_proc(["calibrate_crosswalk.py", "--source", src], "crosswalk", ctx=src)
        self.set_running(True)
        self.status.set("กำลังตั้งค่าทางม้าลาย… ดูที่หน้าต่างภาพ")

    def calibrate_zones(self):
        if self.busy():
            return
        src = self.get_source()
        if src is None:
            return
        messagebox.showinfo(
            "วิธีตั้งค่าโซน",
            "จะมีหน้าต่างภาพขึ้นมา (กรอบเหลืองคือโซนวัดความเร็ว) ถ้าเคยวาดไว้จะเปิดมาแก้ต่อ\n\n"
            "กดเลขเพื่อเลือกประเภท แล้วคลิกมุมรอบพื้นที่บนพื้นถนน กด Enter\n"
            "  1 = เดินรถทางเดียว (จับรถย้อนศร) หลังกด Enter ให้คลิก 2 จุดเป็นลูกศร\n"
            "       ทิศที่ถูกต้อง (หาง แล้วหัว) โซนนี้ต้องอยู่ในกรอบเหลือง\n"
            "  2 = ทางเท้า (จับรถที่ขี่บนทางเท้า)\n"
            "  3 = ที่ห้ามจอด (จับรถที่จอดนานเกินกำหนด ค่าเริ่มต้น 3 นาที)\n\n"
            "u = ย้อนจุด, d = ลบโซนล่าสุด, s = บันทึกและออก, q = ออกไม่บันทึก",
        )
        self.proc = self.start_proc(["calibrate_zones.py", "--source", src], "zones", ctx=src)
        self.set_running(True)
        self.status.set("กำลังตั้งค่าโซน… ดูที่หน้าต่างภาพ")

    def start(self):
        if self.busy():
            return
        src = self.get_source()
        if src is None:
            return
        try:
            limit = float(self.limit.get())
            if limit <= 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning("ความเร็วจำกัดไม่ถูกต้อง", "ใส่เป็นตัวเลข เช่น 30")
            return
        if not os.path.isfile(self.cfg["calibration_file"]):
            messagebox.showwarning("ยังไม่ได้ตั้งค่าโซนวัด", "กดปุ่มในข้อ 2 (ตั้งค่าโซนวัด) ก่อน")
            return
        cal_src = self.settings.get("calibrated_source")
        if cal_src is not None and cal_src != src:
            if not messagebox.askyesno(
                "ภาพคนละแหล่งกัน",
                f"โซนวัดที่ตั้งไว้ทำจาก: {cal_src}\nตอนนี้เลือก: {src}\n\n"
                "ถ้ามุมกล้องไม่เหมือนกัน ความเร็วจะผิด ทำต่อเลยไหม?",
            ):
                return
        extra = []
        if self.use_cross.get():
            if not os.path.isfile(self.cfg.get("crosswalk_file", "crosswalk.json")):
                messagebox.showwarning("ยังไม่ได้ตั้งค่าทางม้าลาย", "กดปุ่ม 'ตั้งค่าทางม้าลาย' ก่อน หรือเอาเครื่องหมายถูกออก")
                return
            extra.append("--crosswalk")
        else:
            extra.append("--no-crosswalk")
        if self.use_helmet.get():
            hp = self.cfg.get("helmet_model", "models/helmet.pt")
            if not os.path.isfile(os.path.join(HERE, hp)):
                messagebox.showwarning(
                    "ยังไม่มีโมเดลหมวกกันน็อก",
                    f"วางไฟล์โมเดลไว้ที่ {hp} ก่อน (วิธีหาโมเดลดูใน README หัวข้อหมวกกันน็อก) หรือเอาเครื่องหมายถูกออก",
                )
                return
            extra.append("--helmet")
        else:
            extra.append("--no-helmet")
        if self.use_zones.get():
            if not os.path.isfile(self.cfg.get("zones_file", "zones.json")):
                messagebox.showwarning("ยังไม่ได้ตั้งค่าโซน", "กดปุ่ม 'ตั้งค่าโซน' ก่อน หรือเอาเครื่องหมายถูกออก")
                return
            extra.append("--zones")
        else:
            extra.append("--no-zones")
        extra.append("--smoke" if self.use_smoke.get() else "--no-smoke")
        self.save_settings(source=src, limit=limit, use_crosswalk=self.use_cross.get(), use_helmet=self.use_helmet.get(),
                           use_zones=self.use_zones.get(), use_smoke=self.use_smoke.get())
        self.proc = self.start_proc(
            ["speed_detector.py", "--source", src, "--limit", str(limit)] + extra, "detect", ctx=src
        )
        self.set_running(True)
        self.status.set("กำลังตรวจจับ… (กด q ที่หน้าต่างภาพ หรือกดปุ่มหยุด)")

    def weekly_report(self):
        """สร้างรายงาน 7 วันล่าสุดแล้วเปิดในเบราว์เซอร์ (รันได้แม้กำลังตรวจจับอยู่)"""
        self.start_proc(["report.py", "--days", "7", "--open"], "report")
        self.status.set("กำลังสร้างรายงาน…")

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()

    def open_dashboard(self):
        if self.dash is None or self.dash.poll() is not None:
            env = dict(os.environ, PYTHONUTF8="1")
            logf = open(os.path.join(HERE, "dashboard.log"), "w", encoding="utf-8")
            self.dash = subprocess.Popen(
                [python_exe(), "-m", "streamlit", "run", "dashboard.py",
                 "--server.headless", "true", "--server.port", "8501",
                 "--browser.gatherUsageStats", "false"],
                cwd=HERE, env=env, creationflags=NO_WINDOW,
                stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
            )
            self.log("กำลังเปิดแดชบอร์ด… (ถ้าหน้าเว็บไม่ขึ้น ดูไฟล์ dashboard.log)")
            self.after(4000, lambda: webbrowser.open(DASH_URL))
        else:
            webbrowser.open(DASH_URL)

    def open_folder(self):
        path = os.path.join(HERE, self.cfg["output_dir"])
        os.makedirs(path, exist_ok=True)
        if hasattr(os, "startfile"):
            os.startfile(path)
        else:
            self.log(f"โฟลเดอร์ภาพ: {path}")

    def telegram_dialog(self):
        env = read_env()
        win = tk.Toplevel(self)
        win.title("ตั้งค่า Telegram")
        win.transient(self)
        win.grab_set()
        token = tk.StringVar(value=env.get("TELEGRAM_BOT_TOKEN", ""))
        chat = tk.StringVar(value=env.get("TELEGRAM_CHAT_ID", ""))
        frm = ttk.Frame(win, padding=14)
        frm.pack(fill="both", expand=True)
        ttk.Label(
            frm, justify="left", foreground="#555",
            text="ใช้ส่งภาพรถที่เกินกำหนดเข้ากลุ่ม Telegram อัตโนมัติ\n"
                 "วิธีสร้างบอทและหา chat id ดูในไฟล์ README.md หัวข้อ 'ตั้ง Telegram'",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))
        ttk.Label(frm, text="Bot token").grid(row=1, column=0, sticky="w")
        ttk.Entry(frm, textvariable=token, width=52).grid(row=1, column=1, pady=3)
        ttk.Label(frm, text="Chat id").grid(row=2, column=0, sticky="w")
        ttk.Entry(frm, textvariable=chat, width=52).grid(row=2, column=1, pady=3)

        def save():
            write_env({"TELEGRAM_BOT_TOKEN": token.get().strip(), "TELEGRAM_CHAT_ID": chat.get().strip()})
            messagebox.showinfo("บันทึกแล้ว", "จะใช้ค่านี้ตอนกด 'เริ่มตรวจจับ' ครั้งถัดไป", parent=win)
            win.destroy()

        def test():
            import requests

            try:
                r = requests.post(
                    f"https://api.telegram.org/bot{token.get().strip()}/sendMessage",
                    data={"chat_id": chat.get().strip(), "text": "ทดสอบจากระบบตรวจจับรถเกินความเร็ว: ส่งสำเร็จ ✅"},
                    timeout=15,
                )
                if r.ok:
                    messagebox.showinfo("ส่งสำเร็จ", "ดูข้อความทดสอบใน Telegram ได้เลย", parent=win)
                else:
                    messagebox.showerror("ส่งไม่สำเร็จ", r.json().get("description", r.text), parent=win)
            except Exception as e:  # noqa: BLE001
                messagebox.showerror("ส่งไม่สำเร็จ", f"ตรวจอินเทอร์เน็ตแล้วลองใหม่\n{e}", parent=win)

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(btns, text="ทดสอบส่ง", command=test).pack(side="left")
        ttk.Button(btns, text="บันทึก", command=save).pack(side="left", padx=(8, 0))

    def on_close(self):
        for p in (self.proc, self.dash):
            if p is not None and p.poll() is None:
                p.terminate()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
