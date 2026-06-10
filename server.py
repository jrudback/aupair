#!/usr/bin/env python3
"""Au Pair Hours Scheduler - Simple HTTP server with SQLite backend."""

import sqlite3
import json
import os
import secrets
import urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime, date, timedelta

DB_PATH = os.path.join(os.path.dirname(__file__), "aupair.db")
CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config.json")

# Swedish public holidays 2024-2027
SWEDISH_HOLIDAYS = {
    # 2024
    "2024-01-01", "2024-01-06", "2024-03-29", "2024-04-01", "2024-05-01",
    "2024-05-09", "2024-05-19", "2024-06-06", "2024-06-21", "2024-11-01",
    "2024-12-25", "2024-12-26",
    # 2025
    "2025-01-01", "2025-01-06", "2025-04-18", "2025-04-21", "2025-05-01",
    "2025-05-29", "2025-06-08", "2025-06-06", "2025-06-20", "2025-11-01",
    "2025-12-25", "2025-12-26",
    # 2026
    "2026-01-01", "2026-01-06", "2026-04-03", "2026-04-06", "2026-05-01",
    "2026-05-14", "2026-05-24", "2026-06-06", "2026-06-19", "2026-10-31",
    "2026-12-25", "2026-12-26",
    # 2027
    "2027-01-01", "2027-01-06", "2027-03-26", "2027-03-29", "2027-05-01",
    "2027-05-06", "2027-05-16", "2027-06-06", "2027-06-25", "2027-11-06",
    "2027-12-25", "2027-12-26",
}

INCLUDED_HOURS_PER_WEEK = 25
MONTHLY_BASE_PAY = 6000
WEEKDAY_RATE = 60
WEEKEND_RATE = 80
NIGHT_MULTIPLIER = 0.5  # 50% of normal rate for 22:00-06:00


def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS schedule (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            week_start TEXT NOT NULL,
            day_of_week INTEGER NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            note TEXT DEFAULT '',
            UNIQUE(week_start, day_of_week, start_time)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS hours (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            work_date TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            note TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.commit()
    conn.close()


def load_config():
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH) as f:
            return json.load(f)
    config = {
        "family_token": secrets.token_urlsafe(12),
        "aupair_token": secrets.token_urlsafe(12),
    }
    with open(CONFIG_PATH, "w") as f:
        json.dump(config, f, indent=2)
    return config


def get_week_start(d):
    """Return Monday of the week containing date d."""
    if isinstance(d, str):
        d = date.fromisoformat(d)
    return d - timedelta(days=d.weekday())


def is_weekend_or_holiday(d):
    if isinstance(d, str):
        d = date.fromisoformat(d)
    return d.weekday() >= 5 or d.isoformat() in SWEDISH_HOLIDAYS


def minutes_overlap(s1, e1, s2, e2):
    """Minutes of overlap between two time ranges (in minutes since midnight)."""
    start = max(s1, s2)
    end = min(e1, e2)
    return max(0, end - start)


def calc_pay_for_entry(work_date, start_time, end_time):
    """
    Returns dict with regular_minutes, extra_minutes, extra_pay breakdown.
    Splits time into: weekday-day, weekday-night, weekend-day, weekend-night.
    Night = 22:00-06:00 (spans midnight).
    """
    d = date.fromisoformat(work_date)
    is_wknd = is_weekend_or_holiday(d)
    is_wknd_next = is_weekend_or_holiday(d + timedelta(days=1))

    def parse_t(t):
        h, m = map(int, t.split(":"))
        return h * 60 + m

    s = parse_t(start_time)
    e = parse_t(end_time)
    if e <= s:
        e += 24 * 60  # crosses midnight

    total_minutes = e - s

    # Night windows: 0-360 (00:00-06:00) and 1320-1440 (22:00-24:00)
    # For entries crossing midnight we track the date for the second segment
    segments = []  # (start_min, end_min, date)

    # Split at midnight if needed
    if e > 1440:
        segments.append((s, 1440, d))
        segments.append((0, e - 1440, d + timedelta(days=1)))
    else:
        segments.append((s, e, d))

    day_mins = {False: 0, True: 0}    # weekday/weekend day minutes
    night_mins = {False: 0, True: 0}  # weekday/weekend night minutes

    for seg_s, seg_e, seg_date in segments:
        wknd = is_weekend_or_holiday(seg_date)
        seg_total = seg_e - seg_s
        # Night portion: 0-360 and 1320-1440
        night = minutes_overlap(seg_s, seg_e, 0, 360) + minutes_overlap(seg_s, seg_e, 1320, 1440)
        day = seg_total - night
        day_mins[wknd] += day
        night_mins[wknd] += night

    return {
        "total_minutes": total_minutes,
        "weekday_day_minutes": day_mins[False],
        "weekday_night_minutes": night_mins[False],
        "weekend_day_minutes": day_mins[True],
        "weekend_night_minutes": night_mins[True],
    }


def compute_week_summary(week_start):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()

    ws = date.fromisoformat(week_start)
    we = ws + timedelta(days=6)

    rows = c.execute(
        "SELECT * FROM hours WHERE work_date >= ? AND work_date <= ? ORDER BY work_date, start_time",
        (week_start, we.isoformat())
    ).fetchall()
    conn.close()

    total_minutes = 0
    weekday_day = 0
    weekday_night = 0
    weekend_day = 0
    weekend_night = 0

    for row in rows:
        breakdown = calc_pay_for_entry(row["work_date"], row["start_time"], row["end_time"])
        total_minutes += breakdown["total_minutes"]
        weekday_day += breakdown["weekday_day_minutes"]
        weekday_night += breakdown["weekday_night_minutes"]
        weekend_day += breakdown["weekend_day_minutes"]
        weekend_night += breakdown["weekend_night_minutes"]

    included_minutes = INCLUDED_HOURS_PER_WEEK * 60
    extra_minutes = max(0, total_minutes - included_minutes)

    # We need to distribute extra minutes across rate buckets in order:
    # cheapest first so family pays less? Actually the spec doesn't say —
    # we'll attribute extra proportionally across rate types.
    if total_minutes > 0:
        frac = extra_minutes / total_minutes
    else:
        frac = 0

    extra_weekday_day = weekday_day * frac
    extra_weekday_night = weekday_night * frac
    extra_weekend_day = weekend_day * frac
    extra_weekend_night = weekend_night * frac

    extra_pay = (
        (extra_weekday_day / 60) * WEEKDAY_RATE +
        (extra_weekday_night / 60) * WEEKDAY_RATE * NIGHT_MULTIPLIER +
        (extra_weekend_day / 60) * WEEKEND_RATE +
        (extra_weekend_night / 60) * WEEKEND_RATE * NIGHT_MULTIPLIER
    )

    return {
        "week_start": week_start,
        "total_minutes": total_minutes,
        "total_hours": round(total_minutes / 60, 2),
        "included_hours": INCLUDED_HOURS_PER_WEEK,
        "extra_minutes": round(extra_minutes),
        "extra_hours": round(extra_minutes / 60, 2),
        "weekday_day_minutes": round(weekday_day),
        "weekday_night_minutes": round(weekday_night),
        "weekend_day_minutes": round(weekend_day),
        "weekend_night_minutes": round(weekend_night),
        "extra_pay": round(extra_pay),
        "monthly_base": MONTHLY_BASE_PAY,
    }


CONFIG = load_config()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # suppress default logging

    def send_json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", len(body))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, html, status=200):
        body = html.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", len(body))
        self.end_headers()
        self.wfile.write(body)

    def parse_qs(self):
        parsed = urllib.parse.urlparse(self.path)
        return dict(urllib.parse.parse_qsl(parsed.query))

    def get_role(self):
        qs = self.parse_qs()
        token = qs.get("token", "")
        if token == CONFIG["family_token"]:
            return "family"
        if token == CONFIG["aupair_token"]:
            return "aupair"
        return None

    def read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(length)) if length else {}

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = dict(urllib.parse.parse_qsl(parsed.query))

        if path == "/" or path == "":
            role = self.get_role()
            if not role:
                self.send_html("<h1>Invalid or missing token</h1><p>Use the link provided to you.</p>", 403)
                return
            self.send_html(get_html(role))
            return

        if path == "/api/schedule":
            role = self.get_role()
            if not role:
                self.send_json({"error": "unauthorized"}, 403)
                return
            week = qs.get("week", get_week_start(date.today()).isoformat())
            conn = sqlite3.connect(DB_PATH)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM schedule WHERE week_start=? ORDER BY day_of_week, start_time",
                (week,)
            ).fetchall()
            conn.close()
            self.send_json([dict(r) for r in rows])
            return

        if path == "/api/hours":
            role = self.get_role()
            if not role:
                self.send_json({"error": "unauthorized"}, 403)
                return
            week = qs.get("week", get_week_start(date.today()).isoformat())
            ws = date.fromisoformat(week)
            we = ws + timedelta(days=6)
            conn = sqlite3.connect(DB_PATH)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM hours WHERE work_date>=? AND work_date<=? ORDER BY work_date, start_time",
                (week, we.isoformat())
            ).fetchall()
            conn.close()
            self.send_json([dict(r) for r in rows])
            return

        if path == "/api/summary":
            role = self.get_role()
            if not role:
                self.send_json({"error": "unauthorized"}, 403)
                return
            week = qs.get("week", get_week_start(date.today()).isoformat())
            self.send_json(compute_week_summary(week))
            return

        if path == "/api/holidays":
            role = self.get_role()
            if not role:
                self.send_json({"error": "unauthorized"}, 403)
                return
            self.send_json(sorted(list(SWEDISH_HOLIDAYS)))
            return

        self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/schedule":
            role = self.get_role()
            if role != "family":
                self.send_json({"error": "forbidden"}, 403)
                return
            data = self.read_body()
            conn = sqlite3.connect(DB_PATH)
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO schedule (week_start, day_of_week, start_time, end_time, note) VALUES (?,?,?,?,?)",
                    (data["week_start"], data["day_of_week"], data["start_time"], data["end_time"], data.get("note", ""))
                )
                conn.commit()
                self.send_json({"ok": True})
            except Exception as e:
                self.send_json({"error": str(e)}, 400)
            finally:
                conn.close()
            return

        if path == "/api/hours":
            role = self.get_role()
            if role != "aupair":
                self.send_json({"error": "forbidden"}, 403)
                return
            data = self.read_body()
            conn = sqlite3.connect(DB_PATH)
            try:
                conn.execute(
                    "INSERT INTO hours (work_date, start_time, end_time, note) VALUES (?,?,?,?)",
                    (data["work_date"], data["start_time"], data["end_time"], data.get("note", ""))
                )
                conn.commit()
                self.send_json({"ok": True})
            except Exception as e:
                self.send_json({"error": str(e)}, 400)
            finally:
                conn.close()
            return

        self.send_json({"error": "not found"}, 404)

    def do_PUT(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/schedule":
            role = self.get_role()
            if role != "family":
                self.send_json({"error": "forbidden"}, 403)
                return
            data = self.read_body()
            conn = sqlite3.connect(DB_PATH)
            try:
                conn.execute(
                    "UPDATE schedule SET start_time=?, end_time=?, note=? WHERE id=?",
                    (data["start_time"], data["end_time"], data.get("note", ""), data["id"])
                )
                conn.commit()
                self.send_json({"ok": True})
            except Exception as e:
                self.send_json({"error": str(e)}, 400)
            finally:
                conn.close()
            return

        self.send_json({"error": "not found"}, 404)

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = dict(urllib.parse.parse_qsl(parsed.query))

        if path == "/api/schedule":
            role = self.get_role()
            if role != "family":
                self.send_json({"error": "forbidden"}, 403)
                return
            row_id = qs.get("id")
            conn = sqlite3.connect(DB_PATH)
            conn.execute("DELETE FROM schedule WHERE id=?", (row_id,))
            conn.commit()
            conn.close()
            self.send_json({"ok": True})
            return

        if path == "/api/hours":
            role = self.get_role()
            if role != "aupair":
                self.send_json({"error": "forbidden"}, 403)
                return
            row_id = qs.get("id")
            conn = sqlite3.connect(DB_PATH)
            conn.execute("DELETE FROM hours WHERE id=?", (row_id,))
            conn.commit()
            conn.close()
            self.send_json({"ok": True})
            return

        self.send_json({"error": "not found"}, 404)


def get_html(role):
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Au Pair Hours{' — Family' if role == 'family' else ' — Au Pair'}</title>
<style>
  :root {{
    --bg: #f8f7f4;
    --surface: #ffffff;
    --primary: #4f7c52;
    --primary-light: #e8f0e8;
    --accent: #c8a96e;
    --text: #2c2c2c;
    --text-muted: #777;
    --border: #e0ddd8;
    --radius: 12px;
    --shadow: 0 2px 12px rgba(0,0,0,.08);
    --danger: #d94f4f;
    --night: #3b4a6b;
    --weekend: #7b4f8a;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; background: var(--bg); color: var(--text); min-height: 100vh; }}
  header {{ background: var(--surface); border-bottom: 1px solid var(--border); padding: 16px 24px; display: flex; align-items: center; gap: 12px; box-shadow: var(--shadow); position: sticky; top: 0; z-index: 10; }}
  header h1 {{ font-size: 1.2rem; font-weight: 700; color: var(--primary); }}
  header .badge {{ background: {'var(--primary-light)' if role == 'family' else '#fff3e0'}; color: {'var(--primary)' if role == 'family' else '#b06000'}; font-size: .75rem; font-weight: 600; padding: 3px 10px; border-radius: 20px; }}
  .container {{ max-width: 900px; margin: 0 auto; padding: 24px 16px; }}
  .week-nav {{ display: flex; align-items: center; gap: 12px; margin-bottom: 24px; }}
  .week-nav button {{ background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 8px 14px; cursor: pointer; font-size: .9rem; transition: background .15s; }}
  .week-nav button:hover {{ background: var(--primary-light); }}
  .week-nav .week-label {{ font-weight: 600; font-size: 1rem; flex: 1; text-align: center; }}
  .week-nav .today-btn {{ background: var(--primary); color: white; border-color: var(--primary); }}
  .week-nav .today-btn:hover {{ background: #3d6340; }}
  .grid {{ display: grid; grid-template-columns: repeat(7, 1fr); gap: 8px; margin-bottom: 24px; }}
  @media (max-width: 650px) {{ .grid {{ grid-template-columns: 1fr; }} }}
  .day-col {{ background: var(--surface); border-radius: var(--radius); border: 1px solid var(--border); padding: 12px; min-height: 80px; }}
  .day-col.today {{ border-color: var(--primary); box-shadow: 0 0 0 2px var(--primary-light); }}
  .day-col.weekend {{ background: #fdf8ff; }}
  .day-col.holiday {{ background: #fff8f0; }}
  .day-header {{ font-size: .7rem; font-weight: 700; text-transform: uppercase; letter-spacing: .05em; color: var(--text-muted); margin-bottom: 4px; }}
  .day-header .date-num {{ font-size: 1.1rem; color: var(--text); display: block; margin-bottom: 2px; }}
  .day-header .holiday-tag {{ font-size: .65rem; color: var(--accent); font-weight: 600; }}
  .entry {{ font-size: .78rem; background: var(--primary-light); color: var(--primary); border-radius: 6px; padding: 4px 8px; margin-top: 4px; cursor: pointer; transition: filter .12s; }}
  .entry:hover {{ filter: brightness(.95); }}
  .entry.actual {{ background: #fff3e0; color: #8b5000; }}
  .entry.night {{ background: #eef0f8; color: var(--night); }}
  .entry-top {{ display: flex; justify-content: space-between; align-items: center; gap: 4px; }}
  .entry-actions {{ display: flex; gap: 3px; flex-shrink: 0; }}
  .entry .del, .entry .edit-btn {{ cursor: pointer; opacity: .5; font-size: .8rem; padding: 1px 4px; line-height: 1; background: none; border: none; color: inherit; border-radius: 4px; transition: opacity .12s, background .12s; }}
  .entry .del:hover {{ opacity: 1; background: rgba(0,0,0,.1); }}
  .entry .edit-btn:hover {{ opacity: 1; background: rgba(0,0,0,.1); }}
  .entry-note {{ font-size: .72rem; margin-top: 4px; padding-top: 4px; border-top: 1px solid rgba(0,0,0,.08); opacity: .85; white-space: pre-wrap; word-break: break-word; display: none; }}
  .entry.expanded .entry-note {{ display: block; }}
  .note-indicator {{ font-size: .68rem; opacity: .6; margin-left: 2px; }}
  .add-btn {{ margin-top: 6px; font-size: .75rem; width: 100%; padding: 4px; border-radius: 6px; border: 1px dashed var(--border); background: none; cursor: pointer; color: var(--text-muted); transition: all .15s; }}
  .add-btn:hover {{ border-color: var(--primary); color: var(--primary); background: var(--primary-light); }}
  .summary {{ background: var(--surface); border-radius: var(--radius); border: 1px solid var(--border); padding: 20px; margin-bottom: 24px; box-shadow: var(--shadow); }}
  .summary h2 {{ font-size: 1rem; font-weight: 700; margin-bottom: 14px; color: var(--primary); }}
  .summary-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 12px; }}
  .stat {{ background: var(--bg); border-radius: 8px; padding: 12px; text-align: center; }}
  .stat .val {{ font-size: 1.5rem; font-weight: 800; color: var(--text); }}
  .stat .lbl {{ font-size: .72rem; color: var(--text-muted); margin-top: 2px; text-transform: uppercase; letter-spacing: .04em; }}
  .stat.accent .val {{ color: var(--accent); }}
  .stat.green .val {{ color: var(--primary); }}
  .breakdown {{ margin-top: 12px; font-size: .8rem; color: var(--text-muted); display: flex; flex-wrap: wrap; gap: 8px; }}
  .breakdown span {{ background: var(--bg); padding: 3px 10px; border-radius: 20px; }}
  .modal-overlay {{ position: fixed; inset: 0; background: rgba(0,0,0,.4); z-index: 100; display: flex; align-items: center; justify-content: center; padding: 16px; }}
  .modal {{ background: var(--surface); border-radius: var(--radius); padding: 24px; width: 100%; max-width: 360px; box-shadow: 0 8px 40px rgba(0,0,0,.2); }}
  .modal h2 {{ font-size: 1.1rem; margin-bottom: 16px; }}
  .modal label {{ font-size: .85rem; font-weight: 600; display: block; margin-bottom: 4px; margin-top: 12px; }}
  .modal input, .modal textarea {{ width: 100%; padding: 9px 12px; border: 1px solid var(--border); border-radius: 8px; font-size: .9rem; outline: none; transition: border .15s; }}
  .modal input:focus, .modal textarea:focus {{ border-color: var(--primary); }}
  .modal textarea {{ resize: vertical; min-height: 60px; }}
  .modal-actions {{ display: flex; gap: 8px; margin-top: 20px; }}
  .modal-actions button {{ flex: 1; padding: 10px; border-radius: 8px; border: none; cursor: pointer; font-size: .9rem; font-weight: 600; transition: background .15s; }}
  .btn-primary {{ background: var(--primary); color: white; }}
  .btn-primary:hover {{ background: #3d6340; }}
  .btn-cancel {{ background: var(--bg); color: var(--text); border: 1px solid var(--border) !important; }}
  .btn-cancel:hover {{ background: var(--border); }}
  .note {{ font-size: .7rem; opacity: .7; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 80px; }}
  .legend {{ display: flex; gap: 10px; flex-wrap: wrap; font-size: .75rem; color: var(--text-muted); margin-bottom: 16px; }}
  .legend span {{ display: flex; align-items: center; gap: 5px; }}
  .legend .dot {{ width: 10px; height: 10px; border-radius: 3px; }}
  .info-bar {{ background: var(--primary-light); border: 1px solid var(--primary); border-radius: 8px; padding: 10px 16px; font-size: .82rem; color: var(--primary); margin-bottom: 16px; }}
  #toast {{ position: fixed; bottom: 24px; left: 50%; transform: translateX(-50%); background: #2c2c2c; color: white; padding: 10px 20px; border-radius: 8px; font-size: .85rem; opacity: 0; transition: opacity .3s; pointer-events: none; z-index: 999; }}
  #toast.show {{ opacity: 1; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>Au Pair Hours</h1>
  </div>
  <span class="badge">{'Family View' if role == 'family' else 'Au Pair View'}</span>
</header>
<div class="container">
  <div class="week-nav">
    <button onclick="prevWeek()">&#8592; Prev</button>
    <div class="week-label" id="weekLabel"></div>
    <button onclick="nextWeek()">Next &#8594;</button>
    <button class="today-btn" onclick="goToday()">Today</button>
  </div>
  <div class="info-bar" id="infoBar"></div>
  <div class="summary" id="summary"><h2>Weekly Summary</h2><div class="summary-grid" id="summaryGrid"></div><div class="breakdown" id="breakdown"></div></div>
  <div class="legend">
    <span><span class="dot" style="background:var(--primary-light);border:1px solid var(--primary)"></span>Scheduled</span>
    <span><span class="dot" style="background:#fff3e0;border:1px solid #e0a000"></span>Actual hours</span>
    <span><span class="dot" style="background:#fdf8ff;border:1px solid #ccc"></span>Weekend</span>
    <span><span class="dot" style="background:#fff8f0;border:1px solid #e0c080"></span>Public holiday</span>
  </div>
  <div class="grid" id="grid"></div>
</div>

<div id="toast"></div>

<div id="modalOverlay" class="modal-overlay" style="display:none" onclick="closeModal(event)">
  <div class="modal" onclick="event.stopPropagation()">
    <h2 id="modalTitle">Add Entry</h2>
    <div id="modalDateLabel" style="font-size:.85rem;color:var(--text-muted);margin-bottom:4px;"></div>
    <label>Start time</label>
    <input type="time" id="inStart" value="08:00">
    <label>End time</label>
    <input type="time" id="inEnd" value="16:00">
    <label>Note (optional)</label>
    <textarea id="inNote" placeholder="e.g. school pickup, overnight"></textarea>
    <div class="modal-actions">
      <button class="btn-cancel" id="modalCancelBtn" onclick="closeModal()">Cancel</button>
      <button id="modalDeleteBtn" style="display:none;flex:0 0 auto;padding:10px 14px;border-radius:8px;border:none;cursor:pointer;font-size:.9rem;font-weight:600;background:#fdeaea;color:var(--danger);" onclick="deleteFromModal()">Delete</button>
      <button class="btn-primary" id="saveBtn" onclick="saveEntry()">Save</button>
    </div>
  </div>
</div>

<script>
const ROLE = {json.dumps(role)};
const TOKEN = new URLSearchParams(location.search).get('token');
const DAYS = ['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'];
const DAYS_SHORT = ['Mon','Tue','Wed','Thu','Fri','Sat','Sun'];

let currentWeekStart = getWeekStart(new Date());
let holidays = [];
let scheduleData = [];
let hoursData = [];
let pendingDay = null;   // {{ dayIndex, dayStr }} for new entries
let editingEntry = null; // {{ id, type:'schedule'|'hours' }} for edits

async function api(method, path, body) {{
  const sep = path.includes('?') ? '&' : '?';
  const url = path + sep + 'token=' + TOKEN;
  const opts = {{ method, headers: {{ 'Content-Type': 'application/json' }} }};
  if (body) opts.body = JSON.stringify(body);
  const r = await fetch(url, opts);
  return r.json();
}}

function getWeekStart(d) {{
  const dt = new Date(d);
  const day = dt.getDay();
  const diff = day === 0 ? -6 : 1 - day;
  dt.setDate(dt.getDate() + diff);
  dt.setHours(0,0,0,0);
  return dt;
}}

function fmtDate(d) {{ return d.toISOString().split('T')[0]; }}

function addDays(d, n) {{
  const dt = new Date(d);
  dt.setDate(dt.getDate() + n);
  return dt;
}}

function weekLabel(ws) {{
  const we = addDays(ws, 6);
  const opts = {{month:'short', day:'numeric'}};
  return ws.toLocaleDateString('en-SE', opts) + ' – ' + we.toLocaleDateString('en-SE', opts) + ', ' + ws.getFullYear();
}}

function prevWeek() {{ currentWeekStart = addDays(currentWeekStart, -7); render(); }}
function nextWeek() {{ currentWeekStart = addDays(currentWeekStart, 7); render(); }}
function goToday() {{ currentWeekStart = getWeekStart(new Date()); render(); }}

function isNight(start, end) {{
  const s = timeToMin(start), e = timeToMin(end) || 1440;
  return (s < 360 || e > 1320);
}}

function timeToMin(t) {{
  const [h, m] = t.split(':').map(Number);
  return h * 60 + m;
}}

function fmtMins(m) {{
  const h = Math.floor(m / 60);
  const min = m % 60;
  return h + (min ? `:${{String(min).padStart(2,'0')}}` : '') + 'h';
}}

async function render() {{
  const ws = fmtDate(currentWeekStart);
  document.getElementById('weekLabel').textContent = weekLabel(currentWeekStart);

  const [sched, hrs, summary] = await Promise.all([
    api('GET', '/api/schedule?week=' + ws),
    api('GET', '/api/hours?week=' + ws),
    api('GET', '/api/summary?week=' + ws),
  ]);
  scheduleData = sched;
  hoursData = hrs;

  renderSummary(summary);
  renderGrid(ws);

  const infoBar = document.getElementById('infoBar');
  if (ROLE === 'family') {{
    infoBar.textContent = 'Set the weekly schedule by clicking + on any day. The au pair will see your planned hours.';
  }} else {{
    infoBar.textContent = 'Log your actual hours worked each day. The family sees your entries automatically.';
  }}
}}

function renderSummary(s) {{
  const grid = document.getElementById('summaryGrid');
  const totalH = (s.total_minutes / 60).toFixed(1);
  const extraH = (s.extra_minutes / 60).toFixed(1);
  const over = s.extra_minutes > 0;
  grid.innerHTML = `
    <div class="stat green"><div class="val">${{totalH}}</div><div class="lbl">Total hours</div></div>
    <div class="stat"><div class="val">${{s.included_hours}}</div><div class="lbl">Included / week</div></div>
    <div class="stat ${{over ? 'accent' : ''}}"><div class="val">${{over ? '+' : ''}}${{extraH}}</div><div class="lbl">Extra hours</div></div>
    <div class="stat ${{over ? 'accent' : ''}}"><div class="val">${{over ? s.extra_pay + ' kr' : '—'}}</div><div class="lbl">Extra pay</div></div>
    <div class="stat"><div class="val">6 000 kr</div><div class="lbl">Monthly base</div></div>
  `;
  const bd = document.getElementById('breakdown');
  if (s.total_minutes > 0) {{
    const wdn = (s.weekday_night_minutes/60).toFixed(1);
    const wdd = (s.weekday_day_minutes/60).toFixed(1);
    const wed = (s.weekend_day_minutes/60).toFixed(1);
    const wen = (s.weekend_night_minutes/60).toFixed(1);
    bd.innerHTML = `
      <span>Weekday day: ${{wdd}}h @ 60kr</span>
      <span>Weekday night: ${{wdn}}h @ 30kr</span>
      <span>Weekend day: ${{wed}}h @ 80kr</span>
      <span>Weekend night: ${{wen}}h @ 40kr</span>
    `;
  }} else {{
    bd.innerHTML = '';
  }}
}}

function renderGrid(ws) {{
  const grid = document.getElementById('grid');
  const todayStr = fmtDate(new Date());
  grid.innerHTML = '';

  for (let i = 0; i < 7; i++) {{
    const dayDate = addDays(currentWeekStart, i);
    const dayStr = fmtDate(dayDate);
    const isToday = dayStr === todayStr;
    const isWknd = dayDate.getDay() === 0 || dayDate.getDay() === 6;
    const isHoliday = holidays.includes(dayStr);

    const col = document.createElement('div');
    col.className = 'day-col' + (isToday ? ' today' : '') + (isWknd ? ' weekend' : '') + (isHoliday ? ' holiday' : '');

    const daySchedEntries = scheduleData.filter(e => e.day_of_week === i);
    const dayActualEntries = hoursData.filter(e => e.work_date === dayStr);

    const holidayName = isHoliday ? getHolidayName(dayStr) : '';

    col.innerHTML = `
      <div class="day-header">
        <span class="date-num">${{dayDate.getDate()}}</span>
        ${{DAYS_SHORT[i]}}
        ${{isHoliday ? `<div class="holiday-tag">Holiday</div>` : ''}}
      </div>
    `;

    // Schedule entries
    for (const e of daySchedEntries) {{
      const night = isNight(e.start_time, e.end_time);
      const el = document.createElement('div');
      el.className = 'entry' + (night ? ' night' : '');
      const hasNote = e.note && e.note.trim();
      el.innerHTML = `
        <div class="entry-top">
          <span>${{e.start_time}}–${{e.end_time}}${{hasNote ? '<span class="note-indicator" title="Has note">💬</span>' : ''}}</span>
          <div class="entry-actions">
            ${{ROLE === 'family' ? `<button class="edit-btn" title="Edit" onclick="event.stopPropagation();openEditModal('schedule',${{e.id}})">✎</button>` : ''}}
            ${{ROLE === 'family' ? `<button class="del" title="Delete" onclick="event.stopPropagation();delSchedule(${{e.id}})">✕</button>` : ''}}
          </div>
        </div>
        ${{hasNote ? `<div class="entry-note">${{escHtml(e.note)}}</div>` : ''}}
      `;
      el.addEventListener('click', () => el.classList.toggle('expanded'));
      col.appendChild(el);
    }}

    // Actual hours
    for (const e of dayActualEntries) {{
      const night = isNight(e.start_time, e.end_time);
      const el = document.createElement('div');
      el.className = 'entry actual' + (night ? ' night' : '');
      const hasNote = e.note && e.note.trim();
      el.innerHTML = `
        <div class="entry-top">
          <span>✓ ${{e.start_time}}–${{e.end_time}}${{hasNote ? '<span class="note-indicator" title="Has note">💬</span>' : ''}}</span>
          <div class="entry-actions">
            ${{ROLE === 'aupair' ? `<button class="del" title="Delete" onclick="event.stopPropagation();delHours(${{e.id}})">✕</button>` : ''}}
          </div>
        </div>
        ${{hasNote ? `<div class="entry-note">${{escHtml(e.note)}}</div>` : ''}}
      `;
      el.addEventListener('click', () => el.classList.toggle('expanded'));
      col.appendChild(el);
    }}

    // Add button
    if (ROLE === 'family' || ROLE === 'aupair') {{
      const addBtn = document.createElement('button');
      addBtn.className = 'add-btn';
      addBtn.textContent = ROLE === 'family' ? '+ Add schedule' : '+ Log hours';
      addBtn.onclick = () => openModal(i, dayStr);
      col.appendChild(addBtn);
    }}

    grid.appendChild(col);
  }}
}}

function getHolidayName(dateStr) {{
  const names = {{
    '01-01': 'New Year', '01-06': 'Epiphany', '05-01': 'Labour Day',
    '06-06': 'National Day', '12-25': 'Christmas', '12-26': 'Boxing Day',
  }};
  const key = dateStr.slice(5);
  return names[key] || 'Holiday';
}}

function escHtml(s) {{
  return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}}

function openModal(dayIndex, dayStr) {{
  pendingDay = {{dayIndex, dayStr}};
  editingEntry = null;
  const d = new Date(dayStr + 'T00:00:00');
  const label = DAYS[dayIndex] + ', ' + d.toLocaleDateString('en-SE', {{month:'long', day:'numeric', year:'numeric'}});
  document.getElementById('modalTitle').textContent = ROLE === 'family' ? 'Add schedule' : 'Log hours';
  document.getElementById('modalDateLabel').textContent = label;
  document.getElementById('inStart').value = '08:00';
  document.getElementById('inEnd').value = '16:00';
  document.getElementById('inNote').value = '';
  document.getElementById('saveBtn').textContent = 'Save';
  document.getElementById('modalDeleteBtn').style.display = 'none';
  document.getElementById('modalOverlay').style.display = 'flex';
}}

function openEditModal(type, id) {{
  // Only family can edit schedule entries
  if (ROLE !== 'family' || type !== 'schedule') return;
  const entry = scheduleData.find(e => e.id === id);
  if (!entry) return;
  editingEntry = {{ id, type }};
  pendingDay = null;
  const dayDate = addDays(currentWeekStart, entry.day_of_week);
  const label = DAYS[entry.day_of_week] + ', ' + dayDate.toLocaleDateString('en-SE', {{month:'long', day:'numeric', year:'numeric'}});
  document.getElementById('modalTitle').textContent = 'Edit schedule';
  document.getElementById('modalDateLabel').textContent = label;
  document.getElementById('inStart').value = entry.start_time;
  document.getElementById('inEnd').value = entry.end_time;
  document.getElementById('inNote').value = entry.note || '';
  document.getElementById('saveBtn').textContent = 'Update';
  document.getElementById('modalDeleteBtn').style.display = 'block';
  document.getElementById('modalOverlay').style.display = 'flex';
}}

function closeModal(e) {{
  if (!e || e.target === document.getElementById('modalOverlay')) {{
    document.getElementById('modalOverlay').style.display = 'none';
    editingEntry = null;
  }}
}}

async function deleteFromModal() {{
  if (!editingEntry) return;
  if (!confirm('Delete this scheduled entry?')) return;
  await api('DELETE', '/api/schedule?id=' + editingEntry.id);
  closeModal();
  render();
  toast('Deleted');
}}

async function saveEntry() {{
  const start = document.getElementById('inStart').value;
  const end = document.getElementById('inEnd').value;
  const note = document.getElementById('inNote').value.trim();
  if (!start || !end) {{ toast('Please enter start and end time'); return; }}

  if (editingEntry && editingEntry.type === 'schedule') {{
    // Update existing schedule entry
    const res = await api('PUT', '/api/schedule', {{
      id: editingEntry.id, start_time: start, end_time: end, note
    }});
    if (res.ok) {{ closeModal(); render(); toast('Updated'); }}
    else toast('Error: ' + res.error);
  }} else if (ROLE === 'family') {{
    const res = await api('POST', '/api/schedule', {{
      week_start: fmtDate(currentWeekStart),
      day_of_week: pendingDay.dayIndex,
      start_time: start, end_time: end, note
    }});
    if (res.ok) {{ closeModal(); render(); toast('Schedule saved'); }}
    else toast('Error: ' + res.error);
  }} else {{
    const res = await api('POST', '/api/hours', {{
      work_date: pendingDay.dayStr,
      start_time: start, end_time: end, note
    }});
    if (res.ok) {{ closeModal(); render(); toast('Hours logged'); }}
    else toast('Error: ' + res.error);
  }}
}}

async function delSchedule(id) {{
  if (!confirm('Remove this scheduled entry?')) return;
  await api('DELETE', '/api/schedule?id=' + id);
  render(); toast('Removed');
}}

async function delHours(id) {{
  if (!confirm('Remove this hours entry?')) return;
  await api('DELETE', '/api/hours?id=' + id);
  render(); toast('Removed');
}}

function toast(msg) {{
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  setTimeout(() => el.classList.remove('show'), 2500);
}}

// Load holidays then render
api('GET', '/api/holidays').then(h => {{ holidays = h; render(); }});
</script>
</body>
</html>"""


if __name__ == "__main__":
    init_db()
    config = load_config()
    port = int(os.environ.get("PORT", 8080))
    host = os.environ.get("HOST", "0.0.0.0")

    print(f"\n{'='*60}")
    print("  Au Pair Hours Scheduler")
    print(f"{'='*60}")
    print(f"\n  Server running on http://localhost:{port}")
    print(f"\n  Family link (schedule):")
    print(f"  http://localhost:{port}/?token={config['family_token']}")
    print(f"\n  Au Pair link (log hours):")
    print(f"  http://localhost:{port}/?token={config['aupair_token']}")
    print(f"\n  Share these links. Tokens are saved in config.json.")
    print(f"{'='*60}\n")

    server = HTTPServer((host, port), Handler)
    server.serve_forever()
