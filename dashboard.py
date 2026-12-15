"""หน้าเว็บสำหรับเจ้าหน้าที่  รัน:  streamlit run dashboard.py

ความเป็นส่วนตัว: ภาพที่แสดงเป็นภาพเบลอเสมอ ภาพจริงเปิดได้เฉพาะรายที่ "ยืนยัน" แล้ว
และต้องกรอกชื่อเจ้าหน้าที่ (ถ้าตั้ง DASHBOARD_PIN ใน .env ต้องใส่รหัสด้วย) ทุกครั้งที่เปิดดูถูกบันทึกไว้
"""
import os
import time
from contextlib import closing

import pandas as pd
import streamlit as st
import yaml
from dotenv import load_dotenv

import report
import storage
from notifier import TelegramNotifier

load_dotenv()
st.set_page_config(page_title="ความปลอดภัยถนนหน้ามหาวิทยาลัย", layout="wide")

with open("config.yaml", encoding="utf-8") as f:
    cfg = yaml.safe_load(f)
DB = cfg["db_path"]
PIN = os.getenv("DASHBOARD_PIN", "").strip()
notifier = TelegramNotifier.from_env()

STATUS_TH = {"new": "รอตรวจสอบ", "confirmed": "ยืนยันแล้ว", "dismissed": "ไม่ใช่"}
KIND_TH = {"speed": "รถเกินความเร็ว", "no_yield": "ไม่ชะลอให้คนข้าม", "no_helmet": "ไม่สวมหมวกกันน็อก",
           "wrong_way": "รถย้อนศร", "sidewalk": "ขี่บนทางเท้า", "no_parking": "จอดในที่ห้ามจอด",
           "black_smoke": "รถปล่อยควันดำ"}
EVENT_TH = {"start": "เริ่มตรวจจับ", "stop": "หยุดตรวจจับ", "camera_down": "กล้องหลุด", "camera_up": "กล้องกลับมา"}


def usable(path):
    return isinstance(path, str) and os.path.exists(path)


with closing(storage.connect(DB)) as conn:
    df = pd.read_sql_query("SELECT * FROM violations ORDER BY id DESC", conn)
    pas = pd.read_sql_query("SELECT * FROM passages ORDER BY id DESC", conn)
    logs = pd.read_sql_query("SELECT * FROM access_log ORDER BY id DESC", conn)
    events = pd.read_sql_query("SELECT * FROM events ORDER BY id DESC LIMIT 500", conn)
df["ts"] = pd.to_datetime(df["ts"])
df["kind"] = df["kind"].fillna("speed")
pas["ts"] = pd.to_datetime(pas["ts"])

st.title("ความปลอดภัยถนนหน้ามหาวิทยาลัย")
st.caption("ภาพที่แสดงเบลอใบหน้า/ป้ายทะเบียนโดยอัตโนมัติ (เบลอตามตำแหน่งโดยประมาณ) สถิติรวมไม่มีภาพบุคคล")

if df.empty and pas.empty:
    st.info("ยังไม่มีข้อมูล เริ่มตรวจจับจากหน้าต่างโปรแกรมแล้วข้อมูลจะขึ้นที่นี่อัตโนมัติ")
    st.stop()

# ---------- แถบด้านข้าง ----------
st.sidebar.header("เจ้าหน้าที่")
staff = st.sidebar.text_input("ชื่อเจ้าหน้าที่", key="staff", help="ใช้บันทึกว่าใครเปิดดูภาพจริง").strip()
pin_in = st.sidebar.text_input("รหัสดูภาพจริง", type="password", key="pin") if PIN else ""
can_reveal = bool(staff) and (not PIN or pin_in == PIN)

st.sidebar.header("ตัวกรอง")
kinds = st.sidebar.multiselect("ประเภท", list(KIND_TH), default=list(KIND_TH), format_func=KIND_TH.get)
statuses = st.sidebar.multiselect("สถานะ", list(STATUS_TH), default=["new", "confirmed"], format_func=STATUS_TH.get)
max_speed = int(df["speed_kmh"].max()) + 1 if not df.empty else 1
min_speed = st.sidebar.slider("ความเร็วขั้นต่ำ (km/h) เฉพาะรายการเร็วเกิน", 0, max_speed, 0)
if not df.empty:
    d_min, d_max = df["ts"].dt.date.min(), df["ts"].dt.date.max()
    date_range = st.sidebar.date_input("ช่วงวันที่", (d_min, d_max), min_value=d_min, max_value=d_max)
else:
    date_range = None
show_n = st.sidebar.number_input("จำนวนภาพที่แสดง", 6, 200, 30, step=6)
auto = st.sidebar.checkbox("รีเฟรชทุก 10 วินาที")

view = df[df["kind"].isin(kinds) & df["status"].isin(statuses)]
view = view[(view["kind"] != "speed") | (view["speed_kmh"] >= min_speed)]
if isinstance(date_range, tuple) and len(date_range) == 2:
    view = view[(view["ts"].dt.date >= date_range[0]) & (view["ts"].dt.date <= date_range[1])]

# ---------- สรุปบนสุด ----------
today = pd.Timestamp.now().date()
speeds = df.loc[df["kind"] == "speed", "speed_kmh"]
c1, c2, c3, c4 = st.columns(4)
c1.metric("รายการทั้งหมด", len(df))
c2.metric("วันนี้", int((df["ts"].dt.date == today).sum()))
c3.metric("รอตรวจสอบ", int((df["status"] == "new").sum()))
c4.metric("เร็วสุด (km/h)", f"{speeds.max():.0f}" if len(speeds) else "-")

tab_gallery, tab_table, tab_stats, tab_report, tab_log, tab_cam = st.tabs(
    ["ภาพ (เบลอ)", "ตารางและส่งออก", "สถิติรวม", "รายงาน", "บันทึกการดูภาพจริง", "สถานะกล้อง"])

# ---------- ภาพ ----------
with tab_gallery:
    st.caption("ตรวจจากภาพเบลอ + ข้อมูลความเร็วแล้วกด 'ยืนยัน' หรือ 'ไม่ใช่' ภาพจริงเปิดได้เฉพาะรายที่ยืนยันแล้ว")
    if view.empty:
        st.write("ไม่มีรายการตามตัวกรองนี้ ลองขยายช่วงวันที่ ประเภท หรือสถานะ")
    rows = list(view.head(int(show_n)).itertuples())
    for start in range(0, len(rows), 3):
        cols = st.columns(3)
        for col, row in zip(cols, rows[start:start + 3]):
            with col:
                clip_key = f"clip{row.id}"
                if st.session_state.get(clip_key) and usable(row.clip_path):
                    st.video(row.clip_path)
                elif usable(row.image_path):
                    st.image(row.image_path, width="stretch")
                else:
                    st.write("ไม่มีภาพเบลอ (รายการเก่า ต้องยืนยันก่อนถึงจะดูภาพจริงได้)")
                speed_txt = f" · {row.speed_kmh:.0f} km/h (จำกัด {row.limit_kmh:.0f})" if row.speed_kmh else ""
                st.markdown(
                    f"**{KIND_TH.get(row.kind, row.kind)}**{speed_txt}  \n"
                    f"{row.ts:%d/%m/%Y %H:%M:%S} · {STATUS_TH.get(row.status, row.status)}"
                    f"{' · ส่งแล้ว' if row.sent else ''}"
                )
                if isinstance(row.note, str) and row.note:
                    st.caption(row.note)
                if usable(row.clip_path):
                    showing = bool(st.session_state.get(clip_key))
                    if st.button("ดูภาพนิ่ง" if showing else "▶ ดูคลิป (เบลอ)", key=f"cb{row.id}"):
                        st.session_state[clip_key] = not showing
                        st.rerun()
                b1, b2 = st.columns(2)  # 2 คอลัมน์ ให้ข้อความปุ่มไม่ถูกตัดบนจอแคบ
                if b1.button("ยืนยัน", key=f"ok{row.id}"):
                    storage.set_status(DB, row.id, "confirmed")
                    st.rerun()
                if b2.button("ไม่ใช่", key=f"no{row.id}"):
                    storage.set_status(DB, row.id, "dismissed")
                    st.rerun()
                if notifier and not row.sent and usable(row.image_path) and st.button("ส่ง Telegram", key=f"tg{row.id}"):
                    cap = f"{KIND_TH.get(row.kind, row.kind)} {row.ts:%d/%m/%Y %H:%M:%S} (ภาพเบลอแล้ว)"
                    if notifier.send_sync(row.image_path, cap):
                        storage.mark_sent(DB, row.id)
                        st.rerun()
                    else:
                        st.error("ส่ง Telegram ไม่สำเร็จ ตรวจ token / chat id และอินเทอร์เน็ต")

                if row.status == "confirmed":
                    key = f"raw{row.id}"
                    if not usable(row.raw_path) and not usable(row.raw_clip_path):
                        st.caption("ภาพจริงถูกลบตามนโยบายเก็บข้อมูลแล้ว")
                    elif st.session_state.get(key):
                        if usable(row.raw_path):
                            st.image(row.raw_path, caption="ภาพจริง (ไม่เบลอ) ห้ามเผยแพร่", width="stretch")
                        if usable(row.raw_clip_path):
                            st.video(row.raw_clip_path)
                            st.caption("คลิปจริง (ไม่เบลอ) ห้ามเผยแพร่")
                        if st.button("ซ่อนภาพจริง", key=f"hide{row.id}"):
                            st.session_state[key] = False
                            st.rerun()
                    elif st.button("ดูภาพจริง", key=f"show{row.id}"):
                        if not can_reveal:
                            st.warning("กรอกชื่อเจ้าหน้าที่ (และรหัส ถ้ามี) ที่แถบด้านซ้ายก่อน")
                        else:
                            storage.log_access(DB, staff, int(row.id), "view_raw")
                            st.session_state[key] = True
                            st.rerun()

# ---------- ตาราง ----------
with tab_table:
    cols_out = ["id", "ts", "kind", "vehicle", "speed_kmh", "limit_kmh", "status", "sent", "note"]
    out = view[cols_out].copy()
    out["kind"] = out["kind"].map(lambda k: KIND_TH.get(k, k))
    out["status"] = out["status"].map(lambda s: STATUS_TH.get(s, s))
    st.dataframe(out, width="stretch", hide_index=True)
    st.download_button(
        "ดาวน์โหลด CSV (เปิดใน Excel ได้ ไม่มีพาธภาพ)",
        out.to_csv(index=False).encode("utf-8-sig"),
        file_name="road_safety_report.csv",
        mime="text/csv",
    )

# ---------- สถิติรวม ----------
with tab_stats:
    if pas.empty:
        st.write("ยังไม่มีสถิติ (สถิติเก็บจากรถทุกคันที่ผ่านโซนวัด ไม่เก็บภาพ)")
    else:
        measured = pas[pas["max_kmh"].notna()]
        helm = pas[pas["helmet"].isin(["yes", "no"])]
        yld = pas[pas["yield_outcome"].isin(["yielded", "not_yielded"])]
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("รถที่วัดความเร็วได้", len(measured))
        m2.metric("เกินกำหนด", f"{measured['over_limit'].mean() * 100:.0f}%" if len(measured) else "-")
        m3.metric("สวมหมวก (ที่ตรวจได้)", f"{(helm['helmet'] == 'yes').mean() * 100:.0f}%" if len(helm) else "-")
        m4.metric("ชะลอให้คนข้าม", f"{(yld['yield_outcome'] == 'yielded').mean() * 100:.0f}%" if len(yld) else "-")

        if len(measured):
            st.subheader("จำนวนรถตามชั่วโมงของวัน")
            by_hour = (measured.groupby(measured["ts"].dt.hour)
                       .agg(ทั้งหมด=("id", "size"), เกินกำหนด=("over_limit", "sum"))
                       .reindex(range(24), fill_value=0))
            st.bar_chart(by_hour)

            st.subheader("การกระจายของความเร็วสูงสุด")
            bins = [0, 10, 20, 30, 40, 50, 60, 80, 300]
            dist = pd.cut(measured["max_kmh"], bins=bins, right=False).value_counts().sort_index()
            dist.index = dist.index.astype(str)
            st.bar_chart(dist)

            st.subheader("แยกตามประเภทรถ")
            by_type = (measured.groupby("vehicle")
                       .agg(จำนวน=("id", "size"), ความเร็วกลาง=("median_kmh", "median"),
                            เกินกำหนด_เปอร์เซ็นต์=("over_limit", lambda s: round(s.mean() * 100)))
                       .round(1))
            st.dataframe(by_type, width="stretch")

        if len(yld):
            st.subheader("ทางม้าลาย")
            st.write(f"รถที่เจอคนข้าม {len(yld)} คัน: ชะลอให้ {(yld['yield_outcome'] == 'yielded').sum()} "
                     f"คัน ไม่ชะลอ {(yld['yield_outcome'] == 'not_yielded').sum()} คัน")
        if len(helm):
            st.subheader("หมวกกันน็อก")
            st.write(f"มอเตอร์ไซค์ที่ตรวจได้ {len(helm)} คัน: ไม่สวมหมวก {(helm['helmet'] == 'no').sum()} คัน")

        ww = pas["wrong_way"].fillna(0).astype(int) if "wrong_way" in pas else pd.Series(dtype=int)
        sw = pas["on_sidewalk"].fillna(0).astype(int) if "on_sidewalk" in pas else pd.Series(dtype=int)
        parked = df[df["kind"] == "no_parking"]
        if ww.sum() or sw.sum() or len(parked):
            st.subheader("โซน: ย้อนศร / ทางเท้า / ห้ามจอด")
            z1, z2, z3 = st.columns(3)
            z1.metric("รถย้อนศร", int(ww.sum()), f"{ww.mean() * 100:.1f}% ของรถที่ผ่าน" if len(ww) else None,
                      delta_color="off")
            z2.metric("ขี่บนทางเท้า", int(sw.sum()))
            z3.metric("จอดในที่ห้ามจอด", len(parked))
            zone_hits = pas.assign(ย้อนศร=ww, ทางเท้า=sw)
            by_hour_z = zone_hits.groupby(zone_hits["ts"].dt.hour)[["ย้อนศร", "ทางเท้า"]].sum().reindex(range(24), fill_value=0)
            st.caption("ช่วงเวลาที่เกิดบ่อย (ใช้วางแผนให้เจ้าหน้าที่ไปยืนตรวจ / ติดป้าย)")
            st.bar_chart(by_hour_z)

# ---------- บันทึกการดูภาพจริง ----------
with tab_log:
    st.caption("ใครเปิดดูภาพจริงของรายการไหน เมื่อไหร่ (เก็บไว้ตรวจสอบย้อนหลัง)")
    if logs.empty:
        st.write("ยังไม่มีการเปิดดูภาพจริง")
    else:
        st.dataframe(logs.rename(columns={"ts": "เวลา", "staff": "เจ้าหน้าที่", "violation_id": "รายการ #", "action": "การกระทำ"}),
                     width="stretch", hide_index=True)

# ---------- รายงาน ----------
with tab_report:
    st.caption("รายงานหน้าเดียวสำหรับเสนอผู้บริหาร: ตัวเลขสรุป เทียบช่วงก่อนหน้า กราฟตามชั่วโมง และข้อเสนอแนะ "
               "(ไม่มีภาพบุคคล) เปิดไฟล์ในเบราว์เซอร์แล้วสั่งพิมพ์เป็น PDF ได้")
    r1, r2 = st.columns(2)
    rep_end = r1.date_input("วันสุดท้ายของรายงาน", pd.Timestamp.now().date(), key="rep_end")
    rep_days = r2.selectbox("ช่วง", [7, 14, 30], format_func=lambda d: f"{d} วัน", key="rep_days")
    if st.button("สร้างรายงาน", type="primary"):
        path, page, text = report.make_report(cfg, rep_end, int(rep_days))
        st.session_state["rep"] = (path, page, text)
    if st.session_state.get("rep"):
        path, page, text = st.session_state["rep"]
        st.text(text)
        st.download_button("ดาวน์โหลดรายงาน (HTML)", page.encode("utf-8"), file_name=os.path.basename(path),
                           mime="text/html")
        if notifier and st.button("ส่งเข้า Telegram"):
            ok = notifier.send_text(text) and notifier.send_file(path, "รายงานฉบับเต็ม")
            if ok:
                st.success("ส่งแล้ว")
            else:
                st.error("ส่งไม่สำเร็จ")

# ---------- สถานะกล้อง ----------
with tab_cam:
    st.caption("ช่วงที่กล้องหลุด = ช่วงที่ไม่มีข้อมูล ควรดูก่อนสรุปสถิติ (เช่น 'วันนี้ไม่มีรถย้อนศร' อาจแปลว่ากล้องดับ)")
    if events.empty:
        st.write("ยังไม่มีบันทึก")
    else:
        downs = events[events["kind"] == "camera_down"]
        c1, c2 = st.columns(2)
        c1.metric("กล้องหลุด (ทั้งหมด)", len(downs))
        c2.metric("ล่าสุด", EVENT_TH.get(events.iloc[0]["kind"], events.iloc[0]["kind"]))
        ev = events.assign(kind=events["kind"].map(lambda k: EVENT_TH.get(k, k)))
        st.dataframe(ev.rename(columns={"ts": "เวลา", "kind": "เหตุการณ์", "detail": "รายละเอียด"})[["เวลา", "เหตุการณ์", "รายละเอียด"]],
                     width="stretch", hide_index=True)

if auto:
    time.sleep(10)
    st.rerun()
