"""เทรนโมเดลหมวกกันน็อกต่อจากชุดข้อมูลที่โหลดมา (รูปแบบ YOLO พร้อมไฟล์ data.yaml)
ผลลัพธ์ถูกคัดลอกไปที่ models/helmet.pt ให้อัตโนมัติ

ตัวอย่าง:  python train_helmet.py --data C:/datasets/helmet/data.yaml --epochs 50
คลาสในชุดข้อมูลควรมีชื่อประมาณ "helmet"/"with helmet" และ "no helmet"/"without helmet" (ตั้งชื่อได้ใน config.yaml)
ถ้าเครื่องไม่มีการ์ดจอ แนะนำรันบน Google Colab (ฟรี) แล้วโหลด best.pt กลับมา
"""
import argparse
import os
import shutil

from ultralytics import YOLO


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="path ของ data.yaml")
    ap.add_argument("--epochs", type=int, default=50)
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--base", default="yolov8n.pt")
    args = ap.parse_args()

    model = YOLO(args.base)
    model.train(data=args.data, epochs=args.epochs, imgsz=args.imgsz, batch=args.batch,
                project="runs", name="helmet", exist_ok=True)
    best = os.path.join(str(model.trainer.save_dir), "weights", "best.pt")
    os.makedirs("models", exist_ok=True)
    shutil.copy(best, os.path.join("models", "helmet.pt"))
    print("คัดลอกแล้ว -> models/helmet.pt  (คลาสในโมเดล:", model.names, ")")


if __name__ == "__main__":
    main()
