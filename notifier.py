"""ส่งภาพรถที่เกินกำหนดเข้า Telegram (บอทฟรี) — ใส่บอทในกลุ่มที่มีเจ้าหน้าที่มหาลัยได้เลย"""
import os
import threading

import requests


class TelegramNotifier:
    def __init__(self, token, chat_id):
        self.token = token
        self.chat_id = chat_id

    @classmethod
    def from_env(cls):
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        return cls(token, chat_id) if token and chat_id else None

    def send_sync(self, image_path, caption):
        url = f"https://api.telegram.org/bot{self.token}/sendPhoto"
        try:
            with open(image_path, "rb") as f:
                r = requests.post(
                    url,
                    data={"chat_id": self.chat_id, "caption": caption},
                    files={"photo": f},
                    timeout=20,
                )
            return r.ok
        except (requests.RequestException, OSError) as e:
            print(f"[telegram] ส่งไม่สำเร็จ: {e}")
            return False

    def send_text(self, text):
        """ส่งข้อความล้วน (ใช้แจ้งสถานะกล้อง เช่น กล้องหลุด/กลับมาแล้ว)"""
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        try:
            return requests.post(url, data={"chat_id": self.chat_id, "text": text}, timeout=20).ok
        except requests.RequestException as e:
            print(f"[telegram] ส่งไม่สำเร็จ: {e}")
            return False

    def send_text_async(self, text):
        threading.Thread(target=self.send_text, args=(text,), daemon=True).start()

    def send_file(self, path, caption=""):
        """ส่งไฟล์ (คลิปเบลอ / รายงาน HTML) เป็นเอกสาร ใช้ได้กับทุกนามสกุล"""
        url = f"https://api.telegram.org/bot{self.token}/sendDocument"
        try:
            with open(path, "rb") as f:
                r = requests.post(url, data={"chat_id": self.chat_id, "caption": caption[:1000]},
                                  files={"document": f}, timeout=60)
            return r.ok
        except (requests.RequestException, OSError) as e:
            print(f"[telegram] ส่งไฟล์ไม่สำเร็จ: {e}")
            return False

    def send_file_async(self, path, caption=""):
        threading.Thread(target=self.send_file, args=(path, caption), daemon=True).start()

    def send_async(self, image_path, caption, on_success=None):
        """ส่งในเธรดแยก เพื่อไม่ให้การตรวจจับสะดุด"""

        def run():
            if self.send_sync(image_path, caption) and on_success:
                on_success()

        threading.Thread(target=run, daemon=True).start()
