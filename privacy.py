"""เบลอใบหน้า/ป้ายทะเบียนแบบประมาณตามตำแหน่งในกรอบ (ไม่ต้องใช้โมเดลเพิ่ม)

ตั้งใจเบลอ "เผื่อ" ให้กว้างกว่าจุดจริง เพื่อให้ปลอดภัยไว้ก่อน:
  คน            เบลอ 30% บนของกรอบ (หัว/หน้า)
  มอเตอร์ไซค์   เบลอ 45% บน (ผู้ขับขี่) + แถบล่างตรงกลาง (ป้ายทะเบียน)
  รถอื่นๆ       เบลอ 45% บน (กระจกหน้า/คนขับ) + แถบล่างตรงกลาง (ป้ายทะเบียน)
ข้อจำกัด: เป็นการเดาจากสัดส่วนกรอบ ไม่ได้ตรวจจับหน้า/ป้ายจริง อาจพลาดในบางมุมกล้อง
"""
import cv2


def zones_for(name, box):
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    n = str(name).lower()
    if n == "person":
        return [(x1, y1, x2, y1 + 0.30 * h)]
    top = (x1, y1, x2, y1 + 0.45 * h)
    plate = (x1 + 0.2 * w, y2 - 0.28 * h, x2 - 0.2 * w, y2)
    if n == "motorcycle":
        plate = (x1 + 0.2 * w, y2 - 0.25 * h, x2 - 0.2 * w, y2)
    return [top, plate]


def _pixelate(img, x1, y1, x2, y2):
    ih, iw = img.shape[:2]
    x1, y1 = max(0, int(x1)), max(0, int(y1))
    x2, y2 = min(iw, int(x2)), min(ih, int(y2))
    if x2 - x1 < 4 or y2 - y1 < 4:
        return
    roi = img[y1:y2, x1:x2]
    bw, bh = max(2, (x2 - x1) // 8), max(2, (y2 - y1) // 8)
    small = cv2.resize(roi, (bw, bh), interpolation=cv2.INTER_AREA)
    img[y1:y2, x1:x2] = cv2.resize(small, (x2 - x1, y2 - y1), interpolation=cv2.INTER_NEAREST)


def blur_detections(frame, dets):
    """คืนภาพใหม่ที่เบลอทุกคน/ทุกคันใน dets (ไม่แตะภาพต้นฉบับ)"""
    out = frame.copy()
    for d in dets:
        for z in zones_for(d["name"], d["box"]):
            _pixelate(out, *z)
    return out
