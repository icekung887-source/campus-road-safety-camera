"""ฐานข้อมูล SQLite (ใช้ร่วมกันระหว่างตัวตรวจจับ แดชบอร์ด และ launcher)

ตาราง
  violations  รายการที่ต้องให้คนตรวจ (เร็วเกิน / ไม่ชะลอให้คนข้าม / ไม่สวมหมวก) มีภาพเบลอ + ภาพจริงแยกกัน
  passages    สถิติรวมของรถทุกคันที่ผ่าน (ไม่มีภาพ ไม่มีป้ายทะเบียน)
  access_log  บันทึกว่าใครเปิดดูภาพจริงของรายการไหน เมื่อไหร่
  events      สถานะกล้อง (หลุด / กลับมา / เริ่ม / หยุด) ไว้ตรวจย้อนหลังว่าช่วงไหนไม่มีข้อมูล
"""
import datetime
import os
import sqlite3
from contextlib import closing

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS violations (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        ts         TEXT NOT NULL,
        track_id   INTEGER,
        vehicle    TEXT,
        speed_kmh  REAL NOT NULL,
        limit_kmh  REAL NOT NULL,
        image_path TEXT,
        crop_path  TEXT,
        source     TEXT,
        sent       INTEGER DEFAULT 0,
        status     TEXT DEFAULT 'new',
        kind       TEXT DEFAULT 'speed',
        raw_path   TEXT,
        note       TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS passages (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        ts            TEXT NOT NULL,
        vehicle       TEXT,
        max_kmh       REAL,
        median_kmh    REAL,
        over_limit    INTEGER DEFAULT 0,
        helmet        TEXT,
        yield_outcome TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS access_log (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        ts           TEXT NOT NULL,
        staff        TEXT NOT NULL,
        violation_id INTEGER,
        action       TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS events (
        id     INTEGER PRIMARY KEY AUTOINCREMENT,
        ts     TEXT NOT NULL,
        kind   TEXT NOT NULL,
        detail TEXT
    )""",
]
# created_at = เวลาที่บันทึกจริง (ts อาจเป็นเวลาในวิดีโอเก่า) ใช้นับอายุภาพจริงเพื่อลบ
NEW_COLUMNS = {"kind": "TEXT DEFAULT 'speed'", "raw_path": "TEXT", "note": "TEXT", "created_at": "TEXT",
               "clip_path": "TEXT", "raw_clip_path": "TEXT"}
NEW_PASSAGE_COLUMNS = {"wrong_way": "INTEGER DEFAULT 0", "on_sidewalk": "INTEGER DEFAULT 0"}


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def connect(db_path):
    conn = sqlite3.connect(db_path, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    for stmt in SCHEMA:
        conn.execute(stmt)
    have = {r[1] for r in conn.execute("PRAGMA table_info(violations)")}
    for col, decl in NEW_COLUMNS.items():
        if col not in have:
            conn.execute(f"ALTER TABLE violations ADD COLUMN {col} {decl}")
    if "raw_path" not in have:
        # ฐานข้อมูลเก่า: ภาพที่เก็บไว้ยังไม่เบลอ -> ย้ายไปเป็น "ภาพจริง" (ต้องยืนยันก่อนถึงจะเปิดดูได้)
        conn.execute("UPDATE violations SET raw_path = image_path, image_path = NULL WHERE raw_path IS NULL")
    have_p = {r[1] for r in conn.execute("PRAGMA table_info(passages)")}
    for col, decl in NEW_PASSAGE_COLUMNS.items():
        if col not in have_p:
            conn.execute(f"ALTER TABLE passages ADD COLUMN {col} {decl}")
    conn.commit()
    return conn


def _insert(db_path, table, row):
    cols = ",".join(row)
    marks = ",".join("?" * len(row))
    with closing(connect(db_path)) as conn, conn:
        cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values()))
        return cur.lastrowid


def insert_violation(db_path, **row):
    row.setdefault("created_at", _now())
    return _insert(db_path, "violations", row)


def insert_passage(db_path, **row):
    return _insert(db_path, "passages", row)


def log_access(db_path, staff, violation_id, action="view_raw"):
    return _insert(db_path, "access_log", dict(ts=_now(), staff=staff, violation_id=violation_id, action=action))


def log_event(db_path, kind, detail=""):
    """kind: start / stop / camera_down / camera_up"""
    return _insert(db_path, "events", dict(ts=_now(), kind=kind, detail=detail))


def mark_sent(db_path, violation_id):
    with closing(connect(db_path)) as conn, conn:
        conn.execute("UPDATE violations SET sent=1 WHERE id=?", (violation_id,))


def set_clips(db_path, violation_id, clip_path, raw_clip_path):
    """คลิปเขียนเสร็จทีหลังรายการ (ต้องรอภาพหลังเกิดเหตุ) จึงอัปเดตแยก"""
    with closing(connect(db_path)) as conn, conn:
        conn.execute("UPDATE violations SET clip_path=?, raw_clip_path=? WHERE id=?",
                     (clip_path, raw_clip_path, violation_id))


def set_status(db_path, violation_id, status):
    """status: new / confirmed / dismissed"""
    with closing(connect(db_path)) as conn, conn:
        conn.execute("UPDATE violations SET status=? WHERE id=?", (status, violation_id))


def purge_raw(db_path, days):
    """ลบภาพจริงและคลิปจริงที่เก่ากว่า `days` วัน (ภาพ/คลิปเบลอและสถิติยังอยู่) คืนจำนวนรายการที่ลบ"""
    cutoff = (datetime.datetime.now() - datetime.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    n = 0
    with closing(connect(db_path)) as conn, conn:
        rows = conn.execute(
            "SELECT id, raw_path, raw_clip_path FROM violations "
            "WHERE (raw_path IS NOT NULL OR raw_clip_path IS NOT NULL) AND COALESCE(created_at, ts) < ?",
            (cutoff,),
        ).fetchall()
        for vid, *paths in rows:
            for path in paths:
                if path:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
            conn.execute("UPDATE violations SET raw_path=NULL, raw_clip_path=NULL WHERE id=?", (vid,))
            n += 1
    return n
