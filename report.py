"""รายงานสรุปความปลอดภัยถนน (เช่น รายสัปดาห์) สำหรับเสนอผู้บริหาร / ฝ่ายอาคารสถานที่

ได้ไฟล์ HTML หน้าเดียว เปิดในเบราว์เซอร์แล้วสั่งพิมพ์เป็น PDF ได้ มีแต่ตัวเลขสถิติ ไม่มีภาพบุคคล
เทียบกับช่วงก่อนหน้าที่ยาวเท่ากันให้อัตโนมัติ (เช่น ก่อน/หลังติดลูกระนาด) และมี "ข้อเสนอแนะ" จากกฎง่ายๆ

รัน:  python report.py                        7 วันล่าสุด (รวมวันนี้)
      python report.py --days 30 --end 2026-12-31
      python report.py --telegram --open       ส่งเข้า Telegram และเปิดในเบราว์เซอร์
"""
import argparse
import datetime
import html
import os
import statistics
import webbrowser
from collections import Counter
from contextlib import closing

import yaml

import storage

KIND_TH = {"speed": "รถเกินความเร็ว", "no_yield": "ไม่ชะลอให้คนข้าม", "no_helmet": "ไม่สวมหมวกกันน็อก",
           "wrong_way": "รถย้อนศร", "sidewalk": "ขี่บนทางเท้า", "no_parking": "จอดในที่ห้ามจอด",
           "black_smoke": "รถปล่อยควันดำ"}
VEHICLE_TH = {"car": "รถยนต์", "motorcycle": "มอเตอร์ไซค์", "bus": "รถบัส", "truck": "รถบรรทุก"}
FMT = "%Y-%m-%d %H:%M:%S"
MIN_SAMPLE = 30  # รถที่วัดได้น้อยกว่านี้ ตัวเลขความเร็ว/เปอร์เซ็นต์ยังเชื่อถือไม่ได้ จึงไม่ใช้ทำข้อเสนอแนะ


def percentile(values, p):
    """เปอร์เซ็นไทล์แบบเส้นตรง (V85 = ความเร็วที่รถ 85% ขับไม่เกิน ใช้กันทั่วไปในงานวิศวกรรมจราจร)"""
    v = sorted(values)
    if not v:
        return None
    k = (len(v) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def period(end_date, days):
    """end_date (date) รวมวันนั้น -> (start, end) เป็น datetime แบบ [start, end)"""
    end = datetime.datetime.combine(end_date + datetime.timedelta(days=1), datetime.time())
    return end - datetime.timedelta(days=days), end


def collect(db, start, end):
    s, e = start.strftime(FMT), end.strftime(FMT)
    with closing(storage.connect(db)) as c:
        pas = c.execute("SELECT ts, vehicle, max_kmh, over_limit, helmet, yield_outcome, wrong_way, on_sidewalk "
                        "FROM passages WHERE ts >= ? AND ts < ?", (s, e)).fetchall()
        vio = c.execute("SELECT ts, kind, status, limit_kmh FROM violations WHERE ts >= ? AND ts < ?", (s, e)).fetchall()
        ev = c.execute("SELECT ts, kind, detail FROM events WHERE ts >= ? AND ts < ? ORDER BY ts", (s, e)).fetchall()

    measured = [r for r in pas if r[2] is not None]
    speeds = [r[2] for r in measured]
    by_hour = [[0, 0] for _ in range(24)]
    for r in measured:
        h = int(r[0][11:13])
        by_hour[h][0] += 1
        by_hour[h][1] += int(r[3] or 0)
    by_vehicle = {}
    for r in measured:
        d = by_vehicle.setdefault(r[1], {"n": 0, "over": 0, "speeds": []})
        d["n"] += 1
        d["over"] += int(r[3] or 0)
        d["speeds"].append(r[2])

    kinds = {}
    vio_hours = Counter()
    for ts, kind, status, _ in vio:
        k = kinds.setdefault(kind or "speed", Counter())
        k["total"] += 1
        k[status or "new"] += 1
        if status != "dismissed":
            vio_hours[int(ts[11:13])] += 1
    limits = Counter(r[3] for r in vio if r[3])

    downs = [x for x in ev if x[1] == "camera_down"]
    down_sec, open_outage = outage_seconds(ev, start, end)

    days_with_data = {r[0][:10] for r in pas}
    all_days = [(start + datetime.timedelta(days=i)).strftime("%Y-%m-%d") for i in range((end - start).days)]

    helm = [r[4] for r in pas if r[4] in ("yes", "no")]
    yld = [r[5] for r in pas if r[5] in ("yielded", "not_yielded")]
    return {
        "start": start, "end": end,
        "vehicles": len(pas), "measured": len(measured),
        "over": sum(int(r[3] or 0) for r in measured),
        "over_pct": (sum(int(r[3] or 0) for r in measured) / len(measured) * 100) if measured else None,
        "median": statistics.median(speeds) if speeds else None,
        "v85": percentile(speeds, 85),
        "max": max(speeds) if speeds else None,
        "by_hour": by_hour, "by_vehicle": by_vehicle,
        "helmet_checked": len(helm), "helmet_no": helm.count("no"),
        "yield_checked": len(yld), "yield_no": yld.count("not_yielded"),
        "wrong_way": sum(int(r[6] or 0) for r in pas), "sidewalk": sum(int(r[7] or 0) for r in pas),
        "kinds": kinds, "vio_hours": vio_hours,
        "limit": limits.most_common(1)[0][0] if limits else None,
        "outages": len(downs), "down_sec": down_sec, "open_outage": open_outage,
        "days_no_data": [d for d in all_days if d not in days_with_data],
    }


def _secs(detail):
    try:
        return float(str(detail).rstrip("s"))
    except ValueError:
        return 0.0


def outage_seconds(events, start, end, now=None):
    """รวมเวลาที่กล้องไม่ส่งภาพในช่วง [start, end) จาก events (ts, kind, detail) ที่เรียงตามเวลา
    camera_down ถูกบันทึกหลังภาพหายไปแล้ว detail วินาที จึงนับย้อนกลับไปถึงตอนเริ่มหาย
    คืน (วินาที, ยังหลุดอยู่ตอนท้ายช่วงไหม)"""
    now = now or datetime.datetime.now()
    total, since = 0.0, None
    for ts, kind, detail in events:
        t = datetime.datetime.strptime(ts, FMT)
        if kind == "camera_down" and since is None:
            since = max(start, t - datetime.timedelta(seconds=_secs(detail)))
        elif kind == "camera_up":
            begin = since if since is not None else max(start, t - datetime.timedelta(seconds=_secs(detail)))
            total += (t - begin).total_seconds()
            since = None
        elif kind in ("start", "stop") and since is not None:
            total += (t - since).total_seconds()  # โปรแกรมถูกปิด/เปิดใหม่ = จบช่วงที่นับได้
            since = None
    if since is not None:
        total += max(0.0, (min(end, now) - since).total_seconds())
    return total, since is not None


def dur_th(sec):
    sec = int(sec)
    if sec >= 3600:
        return f"{sec // 3600} ชม. {sec % 3600 // 60} นาที"
    return f"{sec // 60} นาที" if sec >= 60 else f"{sec} วินาที"


def _kind_count(st, kind, key="total"):
    return st["kinds"].get(kind, Counter())[key]


def recommendations(st, limit):
    """ข้อเสนอแนะจากกฎง่ายๆ ให้คนพิจารณาต่อ ไม่ใช่ข้อสรุปตายตัว"""
    out = []
    if not st["vehicles"] and not st["kinds"]:
        return ["ไม่มีข้อมูลในช่วงนี้ ตรวจว่ากล้อง/โปรแกรมเปิดอยู่หรือไม่"]
    if 0 < st["measured"] < MIN_SAMPLE:
        out.append(f"วัดความเร็วได้แค่ {st['measured']} คัน (น้อยกว่า {MIN_SAMPLE}) ตัวเลขความเร็วและ % เกินกำหนดยังสรุปไม่ได้ "
                   "— เก็บข้อมูลให้นานขึ้นก่อนตัดสินใจ")
    if st["measured"] >= MIN_SAMPLE and st["v85"] is not None and limit and st["v85"] > limit + 5:
        out.append(f"รถ 85% ขับไม่เกิน {st['v85']:.0f} km/h ซึ่งสูงกว่าที่กำหนด ({limit:.0f}) ชัดเจน — "
                   "พิจารณาลูกระนาด ป้ายจำกัดความเร็ว หรือป้ายแสดงความเร็วรถ (speed feedback sign)")
    if st["vio_hours"]:
        h, n = st["vio_hours"].most_common(1)[0]
        out.append(f"ช่วง {h:02d}:00–{(h + 1) % 24:02d}:00 มีรายการผิดมากที่สุด ({n} รายการ) — เหมาะให้เจ้าหน้าที่ประจำจุดช่วงนี้")
    if st["helmet_checked"] >= 20 and st["helmet_no"] / st["helmet_checked"] > 0.2:
        out.append(f"มอเตอร์ไซค์ไม่สวมหมวก {st['helmet_no'] / st['helmet_checked'] * 100:.0f}% — "
                   "รณรงค์/ตั้งจุดตรวจหน้าประตู หรือจัดหมวกให้ยืม")
    if st["yield_checked"] >= 10 and st["yield_no"] / st["yield_checked"] > 0.5:
        out.append(f"รถไม่ชะลอให้คนข้าม {st['yield_no'] / st['yield_checked'] * 100:.0f}% — "
                   "พิจารณาไฟกะพริบเตือน ทาสีทางม้าลายใหม่ หรือขยับเส้นหยุดรถให้ห่างขึ้น")
    if st["wrong_way"] >= 5:
        out.append(f"รถย้อนศร {st['wrong_way']} คัน — พิจารณาแผงกั้น/ป้ายห้ามเข้า หรือเปิดช่องกลับรถที่ใกล้กว่าเดิม")
    if st["sidewalk"] >= 5:
        out.append(f"รถขึ้นทางเท้า {st['sidewalk']} คัน — พิจารณาเสากั้น (bollard) ที่ทางขึ้นทางเท้า")
    if _kind_count(st, "black_smoke") >= 3:
        out.append(f"สงสัยรถปล่อยควันดำ {_kind_count(st, 'black_smoke')} ครั้ง — ส่งคลิปที่ยืนยันแล้วให้กรมการขนส่ง/ตำรวจตรวจวัดควันดำ")
    if _kind_count(st, "no_parking") >= 5:
        out.append(f"จอดในที่ห้ามจอด {_kind_count(st, 'no_parking')} ครั้ง — พิจารณาป้าย/ที่จอดทดแทนใกล้ๆ")
    pending = sum(k["new"] for k in st["kinds"].values())
    if pending:
        out.append(f"ยังมี {pending} รายการรอเจ้าหน้าที่ตรวจในแดชบอร์ด (ตัวเลขด้านบนรวมรายการที่ยังไม่ยืนยันด้วย)")
    if st["down_sec"] >= 3600 or st["open_outage"]:
        out.append(f"กล้องหลุดรวม {dur_th(st['down_sec'])}{' (และยังหลุดอยู่ตอนท้ายช่วง)' if st['open_outage'] else ''} "
                   "— ตัวเลขช่วงนั้นต่ำกว่าความจริง")
    if st["days_no_data"]:
        out.append(f"ไม่มีข้อมูลรถเลย {len(st['days_no_data'])} วัน ({', '.join(st['days_no_data'][:7])}"
                   f"{' …' if len(st['days_no_data']) > 7 else ''}) — อย่าตีความว่าวันนั้นไม่มีรถผิด")
    return out or ["ไม่มีประเด็นที่ต้องดำเนินการเป็นพิเศษในช่วงนี้"]


# ---------------- HTML ----------------
def _fmt(v, nd=0, suffix=""):
    return "–" if v is None else f"{v:,.{nd}f}{suffix}"


def _rate(st, kind):
    """รายการผิดต่อรถ 1,000 คัน (เทียบช่วงเวลาที่จำนวนรถต่างกันได้ยุติธรรมกว่าจำนวนดิบ)"""
    n = _kind_count(st, kind) - _kind_count(st, kind, "dismissed")
    return n / st["vehicles"] * 1000 if st["vehicles"] else None


def _delta(cur, prev, nd=1, better_lower=True):
    if cur is None or prev is None:
        return '<span class="muted">–</span>'
    d = cur - prev
    if abs(d) < 10 ** -nd / 2:
        return '<span class="muted">เท่าเดิม</span>'
    good = (d < 0) == better_lower
    return f'<span class="{"good" if good else "bad"}">{"▲" if d > 0 else "▼"} {abs(d):,.{nd}f}</span>'


def hour_chart_svg(by_hour, w=720, h=220):
    pad_l, pad_b, pad_t = 34, 24, 10
    peak = max((c for c, _ in by_hour), default=0) or 1
    bw = (w - pad_l) / 24
    parts = [f'<svg viewBox="0 0 {w} {h}" width="100%" role="img" aria-label="จำนวนรถตามชั่วโมง">']
    for frac in (0, 0.5, 1):
        y = pad_t + (h - pad_t - pad_b) * (1 - frac)
        parts.append(f'<line x1="{pad_l}" x2="{w}" y1="{y:.1f}" y2="{y:.1f}" stroke="#ddd"/>'
                     f'<text x="{pad_l - 4}" y="{y + 4:.1f}" text-anchor="end" font-size="10" fill="#777">{peak * frac:.0f}</text>')
    for i, (n, over) in enumerate(by_hour):
        x = pad_l + i * bw + 2
        ht = (h - pad_t - pad_b) * n / peak
        ho = (h - pad_t - pad_b) * over / peak
        y0 = h - pad_b
        parts.append(f'<rect x="{x:.1f}" y="{y0 - ht:.1f}" width="{bw - 4:.1f}" height="{ht:.1f}" fill="#9fb3c8">'
                     f'<title>{i:02d}:00 รถ {n} คัน เกินกำหนด {over} คัน</title></rect>')
        if ho:
            parts.append(f'<rect x="{x:.1f}" y="{y0 - ho:.1f}" width="{bw - 4:.1f}" height="{ho:.1f}" fill="#d64545"/>')
        if i % 3 == 0:
            parts.append(f'<text x="{x + (bw - 4) / 2:.1f}" y="{h - 8}" text-anchor="middle" font-size="10" fill="#555">{i:02d}</text>')
    parts.append("</svg>")
    return "".join(parts)


def build_html(st, prev, limit, place=""):
    e = html.escape
    d0, d1 = st["start"], st["end"] - datetime.timedelta(days=1)
    p0, p1 = prev["start"], prev["end"] - datetime.timedelta(days=1)
    kpis = [
        ("รถที่วัดความเร็วได้", _fmt(st["measured"]), ""),
        ("เกินกำหนด", _fmt(st["over_pct"], 1, "%"), f"{_fmt(st['over'])} คัน"),
        ("ความเร็ว 85%", _fmt(st["v85"], 0, " km/h"), f"กำหนด {_fmt(limit)} km/h"),
        ("รายการผิดทั้งหมด", _fmt(sum(k["total"] for k in st["kinds"].values())),
         f"ยืนยันแล้ว {sum(k['confirmed'] for k in st['kinds'].values())}"),
    ]
    kpi_html = "".join(f'<div class="kpi"><div class="kl">{e(a)}</div><div class="kv">{e(b)}</div>'
                       f'<div class="ks">{e(c)}</div></div>' for a, b, c in kpis)

    cmp_rows = [
        ("จำนวนรถที่ผ่าน", _fmt(st["vehicles"]), _fmt(prev["vehicles"]), _delta(st["vehicles"], prev["vehicles"], 0, False)
         .replace('class="good"', 'class="muted"').replace('class="bad"', 'class="muted"')),
        ("% เกินกำหนด", _fmt(st["over_pct"], 1), _fmt(prev["over_pct"], 1), _delta(st["over_pct"], prev["over_pct"])),
        ("ความเร็ว 85% (km/h)", _fmt(st["v85"], 1), _fmt(prev["v85"], 1), _delta(st["v85"], prev["v85"])),
        ("ความเร็วกลาง (km/h)", _fmt(st["median"], 1), _fmt(prev["median"], 1), _delta(st["median"], prev["median"])),
    ]
    for kind, label in KIND_TH.items():
        if kind in st["kinds"] or kind in prev["kinds"]:
            cmp_rows.append((f"{label} ต่อรถ 1,000 คัน", _fmt(_rate(st, kind), 1), _fmt(_rate(prev, kind), 1),
                             _delta(_rate(st, kind), _rate(prev, kind))))
    cmp_html = "".join(f"<tr><td>{e(a)}</td><td class=n>{b}</td><td class=n>{c}</td><td class=n>{d}</td></tr>"
                       for a, b, c, d in cmp_rows)

    kind_html = "".join(
        f"<tr><td>{e(KIND_TH.get(k, k))}</td><td class=n>{c['total']}</td><td class=n>{c['confirmed']}</td>"
        f"<td class=n>{c['dismissed']}</td><td class=n>{c['new']}</td></tr>"
        for k, c in sorted(st["kinds"].items(), key=lambda kv: -kv[1]["total"])) or \
        '<tr><td colspan=5 class="muted">ไม่มีรายการ</td></tr>'

    veh_html = "".join(
        f"<tr><td>{e(VEHICLE_TH.get(v, v))}</td><td class=n>{d['n']}</td>"
        f"<td class=n>{statistics.median(d['speeds']):.1f}</td><td class=n>{percentile(d['speeds'], 85):.1f}</td>"
        f"<td class=n>{d['over'] / d['n'] * 100:.0f}%</td></tr>"
        for v, d in sorted(st["by_vehicle"].items(), key=lambda kv: -kv[1]["n"])) or \
        '<tr><td colspan=5 class="muted">ไม่มีข้อมูล</td></tr>'

    extra = []
    if st["helmet_checked"]:
        extra.append(f"สวมหมวกกันน็อก {100 - st['helmet_no'] / st['helmet_checked'] * 100:.0f}% "
                     f"(ตรวจได้ {st['helmet_checked']} คัน)")
    if st["yield_checked"]:
        extra.append(f"ชะลอให้คนข้าม {100 - st['yield_no'] / st['yield_checked'] * 100:.0f}% "
                     f"(เจอคนข้าม {st['yield_checked']} คัน)")
    if st["wrong_way"] or st["sidewalk"]:
        extra.append(f"ย้อนศร {st['wrong_way']} คัน · ขึ้นทางเท้า {st['sidewalk']} คัน")
    extra.append(f"กล้องหลุด {st['outages']} ครั้ง รวม {dur_th(st['down_sec'])}")
    recs = "".join(f"<li>{e(r)}</li>" for r in recommendations(st, limit))

    return f"""<!DOCTYPE html>
<html lang="th"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>รายงานความปลอดภัยถนน {d0:%d/%m/%Y}–{d1:%d/%m/%Y}</title>
<style>
body{{font-family:"Sarabun","Leelawadee UI","Tahoma",sans-serif;color:#1d2733;max-width:860px;margin:24px auto;padding:0 16px;line-height:1.5}}
h1{{font-size:24px;margin:0}} h2{{font-size:17px;margin:28px 0 8px;border-bottom:2px solid #e3e8ee;padding-bottom:4px}}
.sub{{color:#5b6b7b;margin:4px 0 16px}} .muted{{color:#8a97a5}} .good{{color:#1f8a4c;font-weight:600}} .bad{{color:#c43c3c;font-weight:600}}
.kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}} .kpi{{border:1px solid #e3e8ee;border-radius:8px;padding:10px 12px}}
.kl{{font-size:12px;color:#5b6b7b}} .kv{{font-size:24px;font-weight:700}} .ks{{font-size:12px;color:#8a97a5}}
table{{border-collapse:collapse;width:100%;font-size:14px}} th,td{{padding:6px 8px;border-bottom:1px solid #eef1f4;text-align:left}}
th{{background:#f6f8fa;font-weight:600}} td.n,th.n{{text-align:right;font-variant-numeric:tabular-nums}}
.legend span{{display:inline-block;width:10px;height:10px;margin:0 4px 0 12px;vertical-align:middle}}
ul.recs li{{margin:6px 0}} .note{{font-size:12px;color:#6b7785;margin-top:28px;border-top:1px solid #e3e8ee;padding-top:10px}}
@media print{{body{{margin:0}} h2{{break-after:avoid}} table,svg{{break-inside:avoid}}}}
@media (max-width:640px){{.kpis{{grid-template-columns:repeat(2,1fr)}}}}
</style></head><body>
<h1>รายงานความปลอดภัยถนน{(" · " + e(place)) if place else ""}</h1>
<div class="sub">ช่วง {d0:%d/%m/%Y} – {d1:%d/%m/%Y} ({(st['end'] - st['start']).days} วัน) · เทียบกับ {p0:%d/%m/%Y} – {p1:%d/%m/%Y} ·
สร้างเมื่อ {datetime.datetime.now():%d/%m/%Y %H:%M}</div>
<div class="kpis">{kpi_html}</div>

<h2>ข้อเสนอแนะ</h2><ul class="recs">{recs}</ul>

<h2>เทียบกับช่วงก่อนหน้า</h2>
<table><tr><th></th><th class=n>ช่วงนี้</th><th class=n>ช่วงก่อน</th><th class=n>เปลี่ยนแปลง</th></tr>{cmp_html}</table>

<h2>จำนวนรถตามชั่วโมงของวัน</h2>
<div class="legend muted"><span style="background:#9fb3c8"></span>ทั้งหมด<span style="background:#d64545"></span>เกินกำหนด</div>
{hour_chart_svg(st['by_hour'])}

<h2>รายการที่ระบบบันทึก</h2>
<table><tr><th>ประเภท</th><th class=n>ทั้งหมด</th><th class=n>ยืนยันแล้ว</th><th class=n>ไม่ใช่</th><th class=n>รอตรวจ</th></tr>{kind_html}</table>

<h2>แยกตามประเภทรถ</h2>
<table><tr><th>ประเภท</th><th class=n>จำนวน</th><th class=n>ความเร็วกลาง</th><th class=n>ความเร็ว 85%</th><th class=n>เกินกำหนด</th></tr>{veh_html}</table>

<h2>อื่นๆ</h2><ul>{"".join(f"<li>{e(x)}</li>" for x in extra)}</ul>

<div class="note">ตัวเลขมาจากระบบกล้องอัตโนมัติ ไม่ใช่เครื่องวัดความเร็วที่รับรองทางกฎหมาย มีความคลาดเคลื่อนได้ (ดูผลทดสอบความแม่นยำใน README)
"ความเร็ว 85%" คือความเร็วที่รถ 85% ขับไม่เกิน ใช้ประเมินความเหมาะสมของความเร็วจำกัด · "ต่อรถ 1,000 คัน" ไม่นับรายการที่เจ้าหน้าที่กด "ไม่ใช่"
· รายงานนี้ไม่มีภาพบุคคลหรือป้ายทะเบียน</div>
</body></html>"""


def summary_text(st, prev, limit, place=""):
    d0, d1 = st["start"], st["end"] - datetime.timedelta(days=1)
    lines = [f"📊 รายงานความปลอดภัยถนน{(' ' + place) if place else ''}", f"{d0:%d/%m} – {d1:%d/%m/%Y}", ""]
    lines.append(f"รถที่วัดได้ {_fmt(st['measured'])} คัน · เกินกำหนด {_fmt(st['over_pct'], 1, '%')}"
                 + (f" (ช่วงก่อน {_fmt(prev['over_pct'], 1, '%')})" if prev["over_pct"] is not None else ""))
    if st["v85"] is not None:
        lines.append(f"ความเร็ว 85%: {st['v85']:.0f} km/h (กำหนด {_fmt(limit)})")
    for k, c in sorted(st["kinds"].items(), key=lambda kv: -kv[1]["total"]):
        lines.append(f"• {KIND_TH.get(k, k)} {c['total']} (ยืนยัน {c['confirmed']}, รอตรวจ {c['new']})")
    lines.append("")
    lines.append("ข้อเสนอแนะ:")
    lines += [f"- {r}" for r in recommendations(st, limit)[:4]]
    return "\n".join(lines)


def make_report(cfg, end_date=None, days=7):
    """สร้างไฟล์รายงาน คืน (path, html, text)"""
    end_date = end_date or datetime.date.today()
    start, end = period(end_date, days)
    prev_start = start - (end - start)
    st = collect(cfg["db_path"], start, end)
    prev = collect(cfg["db_path"], prev_start, start)
    limit = st["limit"] or float(cfg.get("speed_limit_kmh", 0)) or None
    place = cfg.get("place_name", "") or ""
    page = build_html(st, prev, limit, place)
    out_dir = cfg.get("report_dir", "reports")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"report_{start:%Y%m%d}_{end - datetime.timedelta(days=1):%Y%m%d}.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(page)
    return path, page, summary_text(st, prev, limit, place)


def main():
    from dotenv import load_dotenv

    from notifier import TelegramNotifier

    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--end", help="วันสุดท้ายของรายงาน YYYY-MM-DD (ค่าเริ่มต้น = วันนี้)")
    ap.add_argument("--telegram", action="store_true", help="ส่งสรุป + ไฟล์รายงานเข้า Telegram")
    ap.add_argument("--open", action="store_true", help="เปิดรายงานในเบราว์เซอร์")
    args = ap.parse_args()
    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    end = datetime.date.fromisoformat(args.end) if args.end else None
    path, _, text = make_report(cfg, end, args.days)
    print(text)
    print(f"\nบันทึกรายงานที่ {path}")
    if args.telegram:
        n = TelegramNotifier.from_env()
        if n is None:
            print("[warn] ยังไม่ได้ตั้ง TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID")
        elif n.send_text(text) and n.send_file(path, "รายงานฉบับเต็ม (เปิดในเบราว์เซอร์ พิมพ์เป็น PDF ได้)"):
            print("ส่ง Telegram แล้ว")
    if args.open:
        webbrowser.open("file://" + os.path.abspath(path))


if __name__ == "__main__":
    main()
