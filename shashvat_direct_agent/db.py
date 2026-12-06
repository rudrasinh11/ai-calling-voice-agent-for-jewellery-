"""SQLite + Google Sheets Live Rate, Inventory, Callback, and Call Log Store (IST verified)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any

import requests

import website_sync

IST = timezone(timedelta(hours=5, minutes=30), "IST")
DIRECT_DB_PATH = Path(__file__).resolve().parent / "shashvat_receptionist.db"

DEFAULT_DIAMOND_INVENTORY: list[dict[str, Any]] = [
    {
        "sku": "SHV-SOL-050-EF-VVS1",
        "category": "solitaire",
        "shape": "round",
        "carat": 0.50,
        "color": "E",
        "clarity": "VVS1",
        "cut": "Excellent",
        "certification": "GIA",
        "price_inr": 145000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Certified natural solitaire.",
    },
    {
        "sku": "SHV-SOL-100-F-VVS1",
        "category": "solitaire",
        "shape": "round",
        "carat": 1.00,
        "color": "F",
        "clarity": "VVS1",
        "cut": "Excellent",
        "certification": "GIA",
        "price_inr": 485000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Certified natural solitaire.",
    },
    {
        "sku": "SHV-SOL-100-E-IF",
        "category": "solitaire",
        "shape": "round",
        "carat": 1.00,
        "color": "E",
        "clarity": "IF",
        "cut": "Ideal",
        "certification": "GIA",
        "price_inr": 640000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Certified natural solitaire.",
    },
    {
        "sku": "SHV-SOL-100-G-VS1",
        "category": "solitaire",
        "shape": "oval",
        "carat": 1.00,
        "color": "G",
        "clarity": "VS1",
        "cut": "Excellent",
        "certification": "IGI",
        "price_inr": 345000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Certified natural oval solitaire.",
    },
    {
        "sku": "SHV-SOL-150-F-VVS2",
        "category": "solitaire",
        "shape": "round",
        "carat": 1.50,
        "color": "F",
        "clarity": "VVS2",
        "cut": "Excellent",
        "certification": "GIA",
        "price_inr": 890000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Certified natural solitaire.",
    },
    {
        "sku": "SHV-RING-075-F-VS1",
        "category": "ring",
        "shape": "round",
        "carat": 0.75,
        "color": "F",
        "clarity": "VS1",
        "cut": "Excellent",
        "certification": "IGI",
        "price_inr": 235000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Includes 18K gold solitaire mount.",
    },
    {
        "sku": "SHV-NCK-300-EF-VVS",
        "category": "necklace",
        "shape": "round",
        "carat": 3.00,
        "color": "E",
        "clarity": "VVS1",
        "cut": "Excellent",
        "certification": "IGI",
        "price_inr": 385000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Diamond necklace set in 18K gold.",
    },
    {
        "sku": "SHV-LSE-200-GH-VS",
        "category": "loose_diamond",
        "shape": "pear",
        "carat": 2.00,
        "color": "G",
        "clarity": "VS2",
        "cut": "Very Good",
        "certification": "GIA",
        "price_inr": 720000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Loose natural diamond stone.",
    },
]


def now_ist_tuple() -> tuple[str, str, str]:
    now = datetime.now(IST)
    return now.strftime("%Y-%m-%d"), now.strftime("%I:%M %p IST"), now.isoformat(timespec="seconds")


def format_inr_spoken(amount: float | int) -> str:
    n = int(round(float(amount)))
    if n <= 0:
        return "0 rupees"
    parts: list[str] = []
    for unit_val, unit_name in ((10_000_000, "crore"), (100_000, "lakh"), (1_000, "thousand"), (100, "hundred")):
        cnt = n // unit_val
        n %= unit_val
        if cnt:
            parts.append(f"{cnt} {unit_name}")
    if n:
        parts.append(str(n))
    return f"{' '.join(parts)} rupees"


def get_conn() -> sqlite3.Connection:
    DIRECT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DIRECT_DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    return conn


def init_db() -> None:
    today_str, time_str, iso_str = now_ist_tuple()
    conn = get_conn()
    website_sync.ensure_website_tables(conn)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS store_info (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS daily_rates (
            metal TEXT PRIMARY KEY,
            purity TEXT NOT NULL,
            rate_per_gram REAL NOT NULL,
            making_charges_note TEXT DEFAULT 'Depends on design; confirmed by store team',
            gst_percent REAL DEFAULT 3.0,
            updated_date TEXT NOT NULL,
            updated_time TEXT NOT NULL,
            updated_iso TEXT NOT NULL,
            is_verified INTEGER DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS diamond_inventory (
            sku TEXT PRIMARY KEY,
            category TEXT NOT NULL,
            shape TEXT NOT NULL,
            carat REAL NOT NULL,
            color TEXT NOT NULL,
            clarity TEXT NOT NULL,
            cut TEXT NOT NULL,
            certification TEXT NOT NULL,
            price_inr INTEGER NOT NULL,
            in_stock INTEGER DEFAULT 1,
            notes TEXT NOT NULL,
            updated_date TEXT NOT NULL,
            updated_time TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS callback_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT DEFAULT '',
            customer_name TEXT NOT NULL,
            contact_number TEXT NOT NULL,
            short_address TEXT DEFAULT '',
            requirement TEXT NOT NULL,
            preferred_time TEXT DEFAULT 'Anytime during store hours',
            notes TEXT DEFAULT '',
            language TEXT DEFAULT 'en',
            status TEXT DEFAULT 'pending',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS call_sessions (
            session_id TEXT PRIMARY KEY,
            caller_name TEXT DEFAULT '',
            caller_phone TEXT DEFAULT '',
            short_address TEXT DEFAULT '',
            requirement TEXT DEFAULT '',
            preferred_time TEXT DEFAULT '',
            language TEXT DEFAULT 'en',
            action_status TEXT DEFAULT 'CONTINUE',
            started_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            ended_at TEXT DEFAULT '',
            recording_filename TEXT DEFAULT '',
            pdf_filename TEXT DEFAULT '',
            sheet_sync_status TEXT DEFAULT 'not_configured',
            sheet_recording_url TEXT DEFAULT '',
            sheet_pdf_url TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS call_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            caller_phone TEXT DEFAULT 'webphone',
            language TEXT DEFAULT 'en',
            caller_text TEXT NOT NULL,
            assistant_reply TEXT NOT NULL,
            tool_used TEXT DEFAULT '',
            action TEXT DEFAULT 'CONTINUE',
            stt_ms INTEGER DEFAULT 0,
            llm_ms INTEGER DEFAULT 0,
            tts_ms INTEGER DEFAULT 0,
            caller_audio TEXT DEFAULT '',
            agent_audio TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        """
    )
    for ddl in (
        "ALTER TABLE callback_requests ADD COLUMN session_id TEXT DEFAULT ''",
        "ALTER TABLE callback_requests ADD COLUMN short_address TEXT DEFAULT ''",
        "ALTER TABLE call_logs ADD COLUMN caller_audio TEXT DEFAULT ''",
        "ALTER TABLE call_logs ADD COLUMN agent_audio TEXT DEFAULT ''",
    ):
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError:
            pass

    # Ensure official shashvatjewels.com verified details
    defaults_store = {
        "store_name": "Shashvat Jewels PVT LTD. (Classic Grown Diamonds)",
        "website": "https://shashvatjewels.com/",
        "address": "L 14 to 18, M 8 to 12, Gem and Jewellery Park, Gujarat Hira Bourse, Icchapore, Bhatpore, Surat, Gujarat (Offices in New York, Antwerp, Hong Kong, Surat)",
        "timings": "Monday to Saturday, 10:00 AM to 8:00 PM IST (Sunday Closed)",
        "sales_contacts": "Munjal (+91 6357941909, munjal@shashvatjewels.com) and Jigar (+91 6357941926, jigar@shashvatjewels.com)",
        "email": "munjal@shashvatjewels.com",
    }
    for k, v in defaults_store.items():
        if k in {"store_name", "website", "address", "sales_contacts", "email"}:
            conn.execute("INSERT OR REPLACE INTO store_info (key, value) VALUES (?, ?)", (k, str(v)))
        else:
            conn.execute("INSERT OR IGNORE INTO store_info (key, value) VALUES (?, ?)", (k, str(v)))

    # Seed today's initial rates if empty
    rate_count = conn.execute("SELECT COUNT(*) FROM daily_rates").fetchone()[0]
    if rate_count == 0:
        seed_rates = {
            "gold_24k": ("24K Gold (999)", 7850.0),
            "gold_22k": ("22K Gold (916)", 7200.0),
            "gold_18k": ("18K Gold (750)", 5890.0),
            "gold_14k": ("14K Gold (585)", 4580.0),
            "silver_999": ("999 Fine Silver", 95.0),
        }
        for metal, (purity, rpg) in seed_rates.items():
            conn.execute(
                """
                INSERT INTO daily_rates (metal, purity, rate_per_gram, updated_date, updated_time, updated_iso, is_verified)
                VALUES (?, ?, ?, ?, ?, ?, 1)
                """,
                (metal, purity, rpg, today_str, time_str, iso_str),
            )

    if conn.execute("SELECT COUNT(*) FROM diamond_inventory").fetchone()[0] == 0:
        for d in DEFAULT_DIAMOND_INVENTORY:
            conn.execute(
                """
                INSERT OR IGNORE INTO diamond_inventory
                (sku, category, shape, carat, color, clarity, cut, certification, price_inr, in_stock, notes, updated_date, updated_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    d["sku"], d["category"], d["shape"], float(d["carat"]),
                    d["color"], d["clarity"], d["cut"], d["certification"],
                    int(d["price_inr"]), 1 if d.get("in_stock", True) else 0,
                    d["notes"], today_str, time_str,
                ),
            )

    conn.commit()
    conn.close()


def get_store_info() -> dict[str, str]:
    conn = get_conn()
    out = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM store_info").fetchall()}
    conn.close()
    return out


_SHEETS_CACHE_EXPIRES = 0.0
_SHEETS_CACHE_RATES: list[dict[str, Any]] | None = None


def invalidate_sheets_cache() -> None:
    global _SHEETS_CACHE_EXPIRES, _SHEETS_CACHE_RATES
    _SHEETS_CACHE_EXPIRES = 0.0
    _SHEETS_CACHE_RATES = None


def _normalize_sheet_rate_row(r: dict[str, Any], today_str: str, time_str: str) -> dict[str, Any]:
    metal = str(r.get("metal") or "").strip()
    purity = str(r.get("purity") or metal).strip()
    rpg = float(r.get("rate_per_gram") or r.get("rate_per_gram_inr") or 0.0)
    last_upd = str(r.get("last_updated") or time_str).strip()
    return {
        "metal": metal,
        "purity": purity,
        "rate_per_gram": rpg,
        "rate_per_10g": round(rpg * 10, 2),
        "rate_per_kg": round(rpg * 1000, 2) if "silver" in metal.lower() else None,
        "making_charges_note": f"Making {r.get('making_charges_percent', 'varies')}% + {r.get('gst_percent', 3)}% GST",
        "gst_percent": float(r.get("gst_percent") or 3.0),
        "updated_date": today_str,
        "updated_time": last_upd,
        "is_verified": 1,
        "is_current_today": True,
    }


def _sync_google_sheet_rates_if_configured(force: bool = False) -> list[dict[str, Any]] | None:
    global _SHEETS_CACHE_EXPIRES, _SHEETS_CACHE_RATES
    url = os.environ.get("GOOGLE_APPS_SCRIPT_URL", "").strip()
    key = os.environ.get("GOOGLE_SHEETS_API_KEY", "").strip()
    if not url or not key:
        return None
    now = time.monotonic()
    if not force and _SHEETS_CACHE_RATES is not None and now < _SHEETS_CACHE_EXPIRES:
        return _SHEETS_CACHE_RATES
    try:
        r = requests.get(url, params={"key": key, "tab": "Today_Rates"}, timeout=5)
        data = r.json()
        if data.get("status") == "ok" and data.get("today_rates"):
            today_str, time_str, iso_str = now_ist_tuple()
            normed = [
                _normalize_sheet_rate_row(row, today_str, time_str)
                for row in data["today_rates"]
                if row.get("metal") and (row.get("rate_per_gram") or row.get("rate_per_gram_inr"))
            ]
            if normed:
                _SHEETS_CACHE_RATES = normed
                _SHEETS_CACHE_EXPIRES = now + 30.0
                # Mirror fetched Google Sheet prices cleanly into local SQLite backup
                conn = get_conn()
                for item in normed:
                    conn.execute(
                        """
                        UPDATE daily_rates
                        SET rate_per_gram = ?, updated_date = ?, updated_time = ?, updated_iso = ?, is_verified = 1
                        WHERE metal = ?
                        """,
                        (item["rate_per_gram"], today_str, item["updated_time"], iso_str, item["metal"]),
                    )
                conn.commit()
                conn.close()
                return normed
    except Exception:
        return _SHEETS_CACHE_RATES
    return None


def _push_rate_update_to_sheet(metal: str, purity: str, rate_per_gram: float) -> None:
    url = os.environ.get("GOOGLE_APPS_SCRIPT_URL", "").strip()
    key = os.environ.get("GOOGLE_SHEETS_API_KEY", "").strip()
    if not url or not key:
        return
    _, time_str, _ = now_ist_tuple()
    try:
        requests.post(
            url,
            json={
                "api_key": key,
                "action": "update_rates",
                "metal": metal,
                "purity": purity,
                "rate_per_gram_inr": float(rate_per_gram),
                "last_updated": f"Today {time_str}",
            },
            timeout=6,
        )
    except Exception:
        pass


def rollover_daily_rates_if_new_day() -> int:
    """At 12:00 AM IST, roll forward verified rates continuously unless modified via /admin or marked unavailable."""
    today_str, _, iso_str = now_ist_tuple()
    conn = get_conn()
    needs_rollover = conn.execute(
        "SELECT 1 FROM daily_rates WHERE is_verified = 1 AND updated_date < ? LIMIT 1",
        (today_str,),
    ).fetchone()
    if not needs_rollover:
        conn.close()
        return 0
    cur = conn.execute(
        """
        UPDATE daily_rates
        SET updated_date = ?, updated_time = ?, updated_iso = ?
        WHERE is_verified = 1 AND updated_date < ?
        """,
        (today_str, "12:00 AM IST (Continued)", iso_str, today_str),
    )
    changed = int(cur.rowcount or 0)
    conn.commit()
    conn.close()
    return changed


def get_all_rates(require_today: bool = True) -> dict[str, Any]:
    today_str, _, _ = now_ist_tuple()
    sheet_rates = _sync_google_sheet_rates_if_configured()
    if sheet_rates:
        return {
            "source": "google_sheets_live",
            "timezone": "Asia/Kolkata",
            "today_ist": today_str,
            "rate_is_current": True,
            "rates": sheet_rates,
        }

    rollover_daily_rates_if_new_day()
    conn = get_conn()
    rows = [dict(r) for r in conn.execute("SELECT * FROM daily_rates ORDER BY rate_per_gram DESC").fetchall()]
    conn.close()

    enriched = []
    any_current = False
    for r in rows:
        is_today = (r["updated_date"] == today_str) and bool(r["is_verified"])
        if is_today:
            any_current = True
        rpg = float(r["rate_per_gram"])
        item = {
            **r,
            "rate_per_10g": round(rpg * 10, 2),
            "rate_per_kg": round(rpg * 1000, 2) if "silver" in r["metal"] else None,
            "is_current_today": is_today,
        }
        enriched.append(item)

    return {
        "source": "shashvat_live_admin_db",
        "timezone": "Asia/Kolkata",
        "today_ist": today_str,
        "rate_is_current": any_current if require_today else bool(enriched),
        "rates": enriched,
    }


def update_rate(metal: str, rate_per_gram: float, verified: bool = True) -> dict[str, Any]:
    today_str, time_str, iso_str = now_ist_tuple()
    conn = get_conn()
    conn.execute(
        """
        UPDATE daily_rates
        SET rate_per_gram = ?, updated_date = ?, updated_time = ?, updated_iso = ?, is_verified = ?
        WHERE metal = ?
        """,
        (float(rate_per_gram), today_str, time_str, iso_str, 1 if verified else 0, metal),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM daily_rates WHERE metal = ?", (metal,)).fetchone()
    conn.close()
    invalidate_sheets_cache()
    if row:
        _push_rate_update_to_sheet(metal, row["purity"], float(rate_per_gram))
    return dict(row) if row else {}


def set_all_rates_verified(verified: bool) -> None:
    today_str, time_str, iso_str = now_ist_tuple()
    conn = get_conn()
    if verified:
        conn.execute(
            "UPDATE daily_rates SET updated_date = ?, updated_time = ?, updated_iso = ?, is_verified = 1",
            (today_str, time_str, iso_str),
        )
    else:
        conn.execute("UPDATE daily_rates SET is_verified = 0")
    conn.commit()
    conn.close()


def verify_and_calculate_rate(purity_or_metal: str = "", weight_grams: float | None = None) -> dict[str, Any]:
    bundle = get_all_rates(require_today=True)
    if not bundle["rate_is_current"]:
        return {
            "status": "rate_unavailable",
            "rate_is_current": False,
            "message": "Gold and silver rates are not verified for today in IST yet. Do NOT guess. Offer human team handover or callback.",
        }

    rates = bundle["rates"]
    pq = re.sub(r"[^a-z0-9]", "", (purity_or_metal or "").lower())
    matched = None
    if pq:
        for r in rates:
            key = re.sub(r"[^a-z0-9]", "", f"{r.get('metal','')}{r.get('purity','')}".lower())
            if ("24" in pq and "24" in key) or ("22" in pq and "22" in key) or ("18" in pq and "18" in key) or ("14" in pq and "14" in key) or ("silver" in pq and "silver" in key):
                matched = r
                break

    calc = None
    if matched and weight_grams and weight_grams > 0:
        rpg = float(matched["rate_per_gram"])
        est = round(rpg * float(weight_grams), 2)
        calc = {
            "purity": matched["purity"],
            "weight_grams": float(weight_grams),
            "verified_rate_per_gram_inr": rpg,
            "estimated_metal_value_inr": est,
            "estimated_metal_value_spoken": format_inr_spoken(est),
            "important_note": "Estimated pure metal value only. Final jewellery selling price may include making charges, wastage charges, stone charges, and 3% GST (confirm exact charges with store team).",
        }

    return {
        "status": "verified",
        "timezone": "Asia/Kolkata",
        "today_ist": bundle["today_ist"],
        "matched_rate": matched,
        "all_verified_rates": [r for r in rates if r.get("is_current_today", True)],
        "calculation": calc,
    }


def lookup_diamond_or_product(
    category: str = "",
    carat: float | None = None,
    color: str = "",
    clarity: str = "",
    shape: str = "",
    certification: str = "",
    query: str = "",
) -> dict[str, Any]:
    conn = get_conn()
    diamonds = [dict(r) for r in conn.execute("SELECT * FROM diamond_inventory").fetchall()]
    conn.close()

    # Use SQLite diamond table matching cleanly
    cat_n = re.sub(r"[^a-z0-9]", "", category.lower())
    col_n = re.sub(r"[^a-z0-9]", "", color.lower())
    cla_n = re.sub(r"[^a-z0-9]", "", clarity.lower())
    shp_n = re.sub(r"[^a-z0-9]", "", shape.lower())
    crt_n = re.sub(r"[^a-z0-9]", "", certification.lower())
    q_tokens = [t for t in query.lower().split() if len(t) > 1]

    matches = []
    for d in diamonds:
        if cat_n and cat_n not in {"diamond", "all", "jewellery", "jewelry"}:
            if cat_n not in re.sub(r"[^a-z0-9]", "", d["category"].lower()):
                continue
        if shp_n and shp_n != d["shape"].lower():
            continue
        if col_n and col_n != d["color"].lower():
            continue
        if cla_n and cla_n != d["clarity"].lower():
            continue
        if crt_n and crt_n != d["certification"].lower():
            continue
        if carat is not None and abs(float(d["carat"]) - float(carat)) > 0.35:
            continue
        if q_tokens:
            hay = " ".join(str(v) for v in d.values()).lower()
            if not any(tok in hay for tok in q_tokens):
                continue
        matches.append(d)

    if not matches:
        return {
            "status": "not_found",
            "message": "Particular design or exact diamond specification is not confirmed in live inventory. Offer to arrange confirmation or callback from our store team.",
        }

    return {
        "status": "found",
        "diamond_matches": [
            {
                **m,
                "price_spoken": format_inr_spoken(m["price_inr"]),
            }
            for m in matches[:4]
        ],
        "note": "Exact availability & final making/GST charges confirmed by our store team.",
    }


def upsert_call_session(
    session_id: str,
    *,
    caller_name: str | None = None,
    caller_phone: str | None = None,
    short_address: str | None = None,
    requirement: str | None = None,
    preferred_time: str | None = None,
    language: str | None = None,
    action_status: str | None = None,
    ended_at: str | None = None,
    recording_filename: str | None = None,
    pdf_filename: str | None = None,
    sheet_sync_status: str | None = None,
    sheet_recording_url: str | None = None,
    sheet_pdf_url: str | None = None,
) -> dict[str, Any]:
    _, _, iso_str = now_ist_tuple()
    conn = get_conn()
    existing = conn.execute("SELECT * FROM call_sessions WHERE session_id = ?", (session_id,)).fetchone()
    if existing is None:
        conn.execute(
            """
            INSERT INTO call_sessions (
                session_id, caller_name, caller_phone, short_address, requirement, preferred_time,
                language, action_status, started_at, updated_at, ended_at,
                recording_filename, pdf_filename, sheet_sync_status, sheet_recording_url, sheet_pdf_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                (caller_name or "").strip(),
                (caller_phone or "").strip(),
                (short_address or "").strip(),
                (requirement or "").strip(),
                (preferred_time or "").strip(),
                language or "en",
                action_status or "CONTINUE",
                iso_str,
                iso_str,
                ended_at or "",
                recording_filename or "",
                pdf_filename or "",
                sheet_sync_status or "pending",
                sheet_recording_url or "",
                sheet_pdf_url or "",
            ),
        )
    else:
        cur_d = dict(existing)
        clean_phone = (caller_phone or "").strip()
        if clean_phone in {"webphone", "webphone-mic"} and cur_d["caller_phone"]:
            clean_phone = cur_d["caller_phone"]
        conn.execute(
            """
            UPDATE call_sessions
            SET caller_name = ?, caller_phone = ?, short_address = ?, requirement = ?, preferred_time = ?,
                language = ?, action_status = ?, updated_at = ?, ended_at = ?,
                recording_filename = ?, pdf_filename = ?,
                sheet_sync_status = ?, sheet_recording_url = ?, sheet_pdf_url = ?
            WHERE session_id = ?
            """,
            (
                caller_name.strip() if caller_name is not None else cur_d["caller_name"],
                clean_phone if caller_phone is not None else cur_d["caller_phone"],
                short_address.strip() if short_address is not None else cur_d["short_address"],
                requirement.strip() if requirement is not None else cur_d["requirement"],
                preferred_time.strip() if preferred_time is not None else cur_d["preferred_time"],
                language if language is not None else cur_d["language"],
                action_status if action_status is not None else cur_d["action_status"],
                iso_str,
                ended_at if ended_at is not None else cur_d["ended_at"],
                recording_filename if recording_filename is not None else cur_d["recording_filename"],
                pdf_filename if pdf_filename is not None else cur_d["pdf_filename"],
                sheet_sync_status if sheet_sync_status is not None else cur_d["sheet_sync_status"],
                sheet_recording_url if sheet_recording_url is not None else cur_d["sheet_recording_url"],
                sheet_pdf_url if sheet_pdf_url is not None else cur_d["sheet_pdf_url"],
                session_id,
            ),
        )
    conn.commit()
    row = conn.execute("SELECT * FROM call_sessions WHERE session_id = ?", (session_id,)).fetchone()
    conn.close()
    return dict(row) if row else {}


def save_callback_request(
    customer_name: str,
    contact_number: str,
    requirement: str,
    preferred_time: str = "Anytime during store hours",
    notes: str = "",
    language: str = "en",
    session_id: str = "",
    short_address: str = "",
) -> dict[str, Any]:
    _, _, iso_str = now_ist_tuple()
    conn = get_conn()
    existing_cb = None
    if session_id:
        existing_cb = conn.execute(
            "SELECT * FROM callback_requests WHERE session_id = ? ORDER BY id DESC LIMIT 1",
            (session_id,),
        ).fetchone()

    clean_name = customer_name.strip()
    clean_phone = contact_number.strip()
    clean_addr = short_address.strip()
    clean_req = requirement.strip()
    clean_time = preferred_time.strip()
    clean_notes = notes.strip()

    if existing_cb is not None:
        cb_id = existing_cb["id"]
        if not clean_addr:
            clean_addr = existing_cb["short_address"] or ""
        if not clean_phone:
            clean_phone = existing_cb["contact_number"] or ""
        conn.execute(
            """
            UPDATE callback_requests
            SET customer_name = ?, contact_number = ?, short_address = ?, requirement = ?,
                preferred_time = ?, notes = ?, language = ?
            WHERE id = ?
            """,
            (clean_name, clean_phone, clean_addr, clean_req, clean_time, clean_notes, language, cb_id),
        )
    else:
        cur = conn.execute(
            """
            INSERT INTO callback_requests
            (session_id, customer_name, contact_number, short_address, requirement, preferred_time, notes, language, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (session_id, clean_name, clean_phone, clean_addr, clean_req, clean_time, clean_notes, language, iso_str),
        )
        cb_id = cur.lastrowid
    conn.commit()
    conn.close()

    if session_id:
        upsert_call_session(
            session_id,
            caller_name=clean_name,
            caller_phone=clean_phone,
            short_address=clean_addr or None,
            requirement=clean_req,
            preferred_time=clean_time,
            language=language,
            action_status="APPOINTMENT_BOOKED",
        )

    return {
        "status": "updated" if existing_cb else "booked",
        "callback_id": cb_id,
        "customer_name": clean_name,
        "contact_number": clean_phone,
        "short_address": clean_addr,
        "preferred_time": clean_time,
        "message": f"Appointment confirmed and saved for {clean_name}.",
    }


def list_callbacks(limit: int = 50) -> list[dict[str, Any]]:
    conn = get_conn()
    rows = [dict(r) for r in conn.execute("SELECT * FROM callback_requests ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
    conn.close()
    return rows


def log_call_turn(
    session_id: str,
    caller_phone: str,
    language: str,
    caller_text: str,
    assistant_reply: str,
    tool_used: str = "",
    action: str = "CONTINUE",
    stt_ms: int = 0,
    llm_ms: int = 0,
    tts_ms: int = 0,
    caller_audio: str = "",
    agent_audio: str = "",
) -> None:
    _, _, iso_str = now_ist_tuple()
    conn = get_conn()
    conn.execute(
        """
        INSERT INTO call_logs
        (session_id, caller_phone, language, caller_text, assistant_reply, tool_used, action, stt_ms, llm_ms, tts_ms, caller_audio, agent_audio, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (session_id, caller_phone, language, caller_text, assistant_reply, tool_used, action, stt_ms, llm_ms, tts_ms, caller_audio, agent_audio, iso_str),
    )
    conn.commit()
    conn.close()
    upsert_call_session(
        session_id,
        caller_phone=caller_phone if caller_phone not in {"webphone", "webphone-mic"} else None,
        language=language,
        action_status=action if action != "CONTINUE" else None,
    )


def get_call_record(session_id: str) -> dict[str, Any] | None:
    conn = get_conn()
    sess = conn.execute("SELECT * FROM call_sessions WHERE session_id = ?", (session_id,)).fetchone()
    turns = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM call_logs WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
    ]
    cb = conn.execute(
        "SELECT * FROM callback_requests WHERE session_id = ? ORDER BY id DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    conn.close()
    if not sess and not turns:
        return None
    record = dict(sess) if sess else {
        "session_id": session_id,
        "caller_name": "",
        "caller_phone": "",
        "short_address": "",
        "requirement": "",
        "preferred_time": "",
        "language": turns[-1]["language"] if turns else "en",
        "action_status": turns[-1]["action"] if turns else "CONTINUE",
        "started_at": turns[0]["created_at"] if turns else "",
        "updated_at": turns[-1]["created_at"] if turns else "",
        "ended_at": "",
        "recording_filename": "",
        "pdf_filename": "",
        "sheet_sync_status": "pending",
        "sheet_recording_url": "",
        "sheet_pdf_url": "",
    }
    if cb:
        record["caller_name"] = record["caller_name"] or cb["customer_name"]
        record["caller_phone"] = record["caller_phone"] or cb["contact_number"]
        record["short_address"] = record["short_address"] or cb["short_address"]
        record["requirement"] = record["requirement"] or cb["requirement"]
        record["preferred_time"] = record["preferred_time"] or cb["preferred_time"]
    record["turns"] = turns
    record["turn_count"] = len(turns)
    return record


def list_call_sessions_with_turns(limit: int = 50) -> list[dict[str, Any]]:
    conn = get_conn()
    session_ids = [
        r[0]
        for r in conn.execute(
            """
            SELECT session_id FROM call_sessions
            UNION
            SELECT DISTINCT session_id FROM call_logs
            """
        ).fetchall()
    ]
    conn.close()
    records = []
    for sid in session_ids:
        rec = get_call_record(sid)
        if rec and rec["turns"]:
            records.append(rec)
    records.sort(key=lambda r: r.get("updated_at") or r.get("started_at") or "", reverse=True)
    return records[:limit]
