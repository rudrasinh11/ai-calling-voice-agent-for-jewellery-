"""FastAPI live pricing, Google Sheets bridge, Exotel transfer & local voice proxy."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import time
from typing import Any

import edge_tts
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
import httpx
from pydantic import BaseModel, Field

from price_service import LivePricingStore

DB_PATH = os.environ.get("SHASHVAT_DB_PATH", "/data/jewellery_store.db")
WEB_KNOWLEDGE_PATH = os.environ.get(
    "WEBSITE_KNOWLEDGE_PATH", "/app/website_knowledge.json"
)
PORT = int(os.environ.get("PORT", "8090"))
SPEACHES_BASE_URL = os.environ.get("SPEACHES_BASE_URL", "http://speaches:8000").rstrip("/")
CACHE_TTL_SECS = int(os.environ.get("SHEETS_CACHE_TTL_SECONDS", "60"))

try:
    with open(WEB_KNOWLEDGE_PATH, "r", encoding="utf-8") as f:
        WEBSITE_DATA = json.load(f)
except FileNotFoundError:
    WEBSITE_DATA = {"company": {}, "policies": {}, "categories": {}, "website_featured_products": []}

pricing_store = LivePricingStore(db_path=DB_PATH, cache_ttl_seconds=CACHE_TTL_SECS)

app = FastAPI(
    title="Shashvat Jewels Live Price & Voice Bridge API",
    version="2.0.0",
    description="Low-latency diamond/gold pricing (60s Google Sheets cache), Exotel manager bridge, and multilingual local STT/TTS proxy.",
)


class DiamondPriceRequest(BaseModel):
    category: str | None = Field(default=None, description="solitaire, ring, necklace, loose_diamond, gold_rate, silver_rate")
    carat: float | str | None = Field(default=None, description="Diamond weight in carats, e.g. 1.0")
    color: str | None = Field(default=None, description="Diamond color D-J")
    clarity: str | None = Field(default=None, description="IF, VVS1, VVS2, VS1, VS2, SI1")
    shape: str | None = Field(default=None, description="round, princess, oval, pear, emerald, cushion")
    certification: str | None = Field(default=None, description="GIA or IGI")
    purity: str | None = Field(default=None, description="24K, 22K, 18K, silver for metal rates")
    weight_grams: float | str | None = Field(default=None, description="Gold/silver weight in grams")
    quantity: int | str | None = Field(default=1, description="Quantity requested (>=5 triggers B2B/wholesale transfer)")


class TransferRequest(BaseModel):
    caller_phone: str | None = Field(default="")
    caller_name: str | None = Field(default="")
    reason: str = Field(default="specialist_assistance")
    language: str | None = Field(default="unknown")
    inquired_specs: str | None = Field(default="")
    call_sid: str | None = Field(default="")


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def fetch_rates() -> list[dict[str, Any]]:
    snapshot = pricing_store.get_snapshot()
    rates = snapshot.get("today_rates", [])
    # Normalize key name `rate_per_gram` for legacy `/rates` callers
    normalized = []
    for r in rates:
        normalized.append(
            {
                "metal": r.get("metal", ""),
                "purity": r.get("purity", ""),
                "rate_per_gram": r.get("rate_per_gram_inr") or r.get("rate_per_gram") or 0,
                "last_updated": r.get("last_updated") or snapshot.get("last_updated", "Today"),
            }
        )
    return normalized


def fetch_store_info() -> dict[str, Any]:
    if not os.path.exists(DB_PATH):
        return {}
    conn = get_conn()
    rows = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM store_info").fetchall()}
    conn.close()
    return rows


def search_catalog(query: str) -> dict[str, Any]:
    q = (query or "").strip().lower()
    snapshot = pricing_store.get_snapshot()
    db_products = snapshot.get("sqlite_products", [])
    if q:
        tokens = [t for t in q.split() if len(t) > 1] or [q]
        db_products = [
            r
            for r in db_products
            if any(tok in f"{r.get('name','')} {r.get('category','')} {r.get('metal','')} {r.get('purity','')} {r.get('description','')}".lower() for tok in tokens)
        ][:8]
    else:
        db_products = db_products[:10]

    diamond_matches = []
    for item in snapshot.get("diamond_inventory", []):
        hay = " ".join(str(v) for v in item.values()).lower()
        if not q or any(tok in hay for tok in q.split() if len(tok) > 1):
            diamond_matches.append(item)

    web_matches = []
    for item in WEBSITE_DATA.get("website_featured_products", []):
        hay = f"{item.get('sku','')} {item.get('name','')} {item.get('category','')} {item.get('metal','')} {item.get('carat_weight','')}".lower()
        if not q or any(tok in hay for tok in q.split() if len(tok) > 1):
            web_matches.append(item)

    matching_categories = {}
    for cat, styles in WEBSITE_DATA.get("categories", {}).items():
        if not q or q in cat.lower() or any(q in s.lower() or any(tok in s.lower() for tok in q.split()) for s in styles):
            matching_categories[cat] = styles

    return {
        "query": query,
        "diamond_inventory_matches": diamond_matches[:8],
        "database_products": db_products,
        "website_featured_products": web_matches[:8],
        "matching_website_categories": matching_categories,
        "diamond_and_metal_options": WEBSITE_DATA.get("diamond_and_metal_specs"),
    }


def calculate_metal_price(purity_query: str, grams: float | None) -> dict[str, Any]:
    rates = fetch_rates()
    if grams is None or grams <= 0:
        return {"rates": rates}

    pq = (purity_query or "22k").lower()
    matched = None
    for r in rates:
        key = f"{r['metal']} {r['purity']}".lower()
        if ("24" in pq and "24" in key) or ("22" in pq and "22" in key) or ("18" in pq and "18" in key) or ("silver" in pq and "silver" in key):
            matched = r
            break
    if not matched:
        matched = next((r for r in rates if "22" in str(r.get("metal", ""))), rates[0] if rates else None)

    calc = None
    if matched:
        rate_val = float(matched["rate_per_gram"])
        total = round(rate_val * grams, 2)
        calc = {
            "metal": matched["metal"],
            "purity": matched["purity"],
            "rate_per_gram_inr": rate_val,
            "weight_grams": grams,
            "estimated_metal_value_inr": total,
            "note": "Excluding 3% GST and making charges (typically 8% to 12% on finished jewelry).",
        }
    return {"rates": rates, "calculation": calc}


def _log_sqlite_call(caller_phone: str, language: str, inquiry_type: str, caller_query: str, reply: str, action: str) -> None:
    if not os.path.exists(DB_PATH):
        return
    try:
        conn = get_conn()
        conn.execute(
            """
            INSERT INTO inbound_call_logs
            (caller_phone, language_detected, inquiry_type, caller_query, receptionist_reply, call_action)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            (caller_phone, language, inquiry_type, caller_query, reply, action),
        )
        conn.commit()
        conn.close()
    except Exception as exc:
        print(f"[server] SQLite log_call error: {exc}")


@app.get("/health")
async def health() -> dict[str, Any]:
    snap = pricing_store.get_snapshot()
    return {
        "status": "ok",
        "db_exists": os.path.exists(DB_PATH),
        "pricing_source": snap.get("source"),
        "diamond_items_cached": len(snap.get("diamond_inventory", [])),
    }


@app.api_route("/api/get-diamond-price", methods=["GET", "POST"])
async def get_diamond_price(
    request: Request,
    category: str | None = Query(default=None),
    carat: float | None = Query(default=None),
    color: str | None = Query(default=None),
    clarity: str | None = Query(default=None),
    shape: str | None = Query(default=None),
    certification: str | None = Query(default=None),
    purity: str | None = Query(default=None),
    weight_grams: float | None = Query(default=None),
) -> JSONResponse:
    t0 = time.perf_counter()
    if request.method == "POST":
        try:
            payload = await request.json()
        except Exception:
            payload = {}
    else:
        payload = {
            "category": category,
            "carat": carat,
            "color": color,
            "clarity": clarity,
            "shape": shape,
            "certification": certification,
            "purity": purity,
            "weight_grams": weight_grams,
        }

    result = pricing_store.lookup_price(payload or {})
    result["latency_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    return JSONResponse(content=result)


@app.post("/api/cache/refresh")
async def refresh_cache() -> dict[str, Any]:
    snap = pricing_store.get_snapshot(force_refresh=True)
    return {
        "status": "refreshed",
        "source": snap.get("source"),
        "rates_count": len(snap.get("today_rates", [])),
        "diamonds_count": len(snap.get("diamond_inventory", [])),
    }


@app.post("/api/transfer-to-manager")
async def transfer_to_manager(req: TransferRequest) -> dict[str, Any]:
    """Bridge human handoff for Exotel Voicebot Applet or log warm transfer."""
    manager_phone = os.environ.get("MANAGER_PHONE_NUMBER", "+916357941909").strip()
    exotel_sid = os.environ.get("EXOTEL_ACCOUNT_SID", "").strip()
    exotel_key = os.environ.get("EXOTEL_API_KEY", "").strip()
    exotel_token = os.environ.get("EXOTEL_API_TOKEN", "").strip()
    exophone = os.environ.get("EXOTEL_EXOPHONE_NUMBER", "").strip()
    exotel_base = os.environ.get("EXOTEL_API_BASE_URL", "https://api.in.exotel.com").rstrip("/")

    exotel_result: dict[str, Any] = {"mode": "logged_callback_request"}
    if exotel_sid and exotel_key and exotel_token and req.caller_phone and exophone:
        connect_url = f"{exotel_base}/v1/Accounts/{exotel_sid}/Calls/connect.json"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    connect_url,
                    auth=(exotel_key, exotel_token),
                    data={
                        "From": req.caller_phone,
                        "To": manager_phone,
                        "CallerId": exophone,
                    },
                )
            exotel_result = {"mode": "exotel_calls_connect", "http_status": resp.status_code, "body": resp.text[:300]}
        except Exception as exc:
            exotel_result = {"mode": "exotel_error_fallback_callback", "error": str(exc)}

    _log_sqlite_call(
        req.caller_phone or "unknown",
        req.language or "unknown",
        "transfer_to_manager",
        f"Reason={req.reason}; Specs={req.inquired_specs}",
        f"Transfer initiated to {manager_phone}",
        "TRANSFER",
    )

    return {
        "status": "transfer_initiated",
        "manager_phone": manager_phone,
        "reason": req.reason,
        "spoken_instruction": (
            f"Please wait while I connect you with our senior diamond specialist on {manager_phone}. "
            "If the call disconnects, our specialist will call you right back within two minutes."
        ),
        "telephony": exotel_result,
    }


@app.post("/api/post-call-webhook")
async def post_call_webhook(request: Request) -> dict[str, Any]:
    """Receive Dograh post-call webhook and write to Google Sheets Call_Logs + SQLite."""
    try:
        payload = await request.json()
    except Exception:
        payload = {}

    call_id = str(payload.get("call_id") or payload.get("workflow_run_id") or "")
    caller_phone = str(payload.get("caller_phone") or "unknown")
    language = str(payload.get("language") or "unknown")
    inquired_specs = payload.get("inquired_specs") or ""
    transcript_summary = str(payload.get("transcript_text") or payload.get("summary") or payload.get("transcript_url") or "")

    _log_sqlite_call(
        caller_phone,
        language,
        "post_call_webhook",
        json.dumps(inquired_specs, ensure_ascii=False) if isinstance(inquired_specs, dict) else str(inquired_specs),
        transcript_summary[:500],
        str(payload.get("call_action") or "COMPLETED"),
    )

    apps_script_url = os.environ.get("GOOGLE_APPS_SCRIPT_URL", "").strip()
    api_key = os.environ.get("GOOGLE_SHEETS_API_KEY", "").strip()
    sheets_status: dict[str, Any] = {"synced": False, "reason": "GOOGLE_APPS_SCRIPT_URL not set"}

    if apps_script_url and api_key:
        sheet_payload = {
            "action": "log_call",
            "api_key": api_key,
            "call_id": call_id,
            "caller_phone": caller_phone,
            "language": language,
            "customer_name": payload.get("customer_name", ""),
            "inquired_specs": inquired_specs,
            "quoted_price_inr": payload.get("quoted_price_inr", ""),
            "call_action": payload.get("call_action", "completed"),
            "duration_seconds": payload.get("duration", ""),
            "transcript_url": payload.get("transcript_url", ""),
            "transcript_text": transcript_summary,
        }
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                r = await client.post(apps_script_url, json=sheet_payload)
            sheets_status = {"synced": r.is_success, "http_status": r.status_code, "response": r.text[:250]}
        except Exception as exc:
            sheets_status = {"synced": False, "error": str(exc)}

    whatsapp_url = os.environ.get("WHATSAPP_ALERT_WEBHOOK_URL", "").strip()
    whatsapp_status: dict[str, Any] = {"sent": False}
    if whatsapp_url:
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                wr = await client.post(whatsapp_url, json=payload)
            whatsapp_status = {"sent": wr.is_success, "http_status": wr.status_code}
        except Exception as exc:
            whatsapp_status = {"sent": False, "error": str(exc)}

    return {"status": "ok", "call_id": call_id, "google_sheets": sheets_status, "whatsapp": whatsapp_status}


# ---------------------------------------------------------------------------
# Preserved Local Shashvat DB + Offline Voice Endpoints (Dograh local stack)
# ---------------------------------------------------------------------------

@app.get("/v1/models")
async def list_models() -> dict[str, Any]:
    return {
        "object": "list",
        "data": [
            {"id": "speaches-ai/piper-en_US-amy-medium", "object": "model"},
            {"id": "Systran/faster-whisper-small", "object": "model"},
            {"id": "Systran/faster-whisper-base", "object": "model"},
        ],
    }


@app.api_route("/rates", methods=["GET", "POST"])
async def rates_endpoint(request: Request, purity: str = "", grams: float | None = None) -> dict[str, Any]:
    if request.method == "POST":
        try:
            body = await request.json()
        except Exception:
            body = {}
        purity = str(body.get("purity", "") or "")
        grams_val = body.get("grams")
        grams = float(grams_val) if grams_val not in (None, "", 0) else None
    return calculate_metal_price(purity, grams)


@app.api_route("/store-info", methods=["GET", "POST"])
async def store_info_endpoint() -> dict[str, Any]:
    return {
        "database_store_info": fetch_store_info(),
        "website_company_profile": WEBSITE_DATA.get("company", {}),
        "policies": WEBSITE_DATA.get("policies", {}),
    }


@app.api_route("/search", methods=["GET", "POST"])
async def search_endpoint(request: Request, q: str = "", query: str = "") -> dict[str, Any]:
    if request.method == "POST":
        try:
            body = await request.json()
        except Exception:
            body = {}
        q_val = str(body.get("query") or body.get("q") or "")
    else:
        q_val = query or q
    return search_catalog(q_val)


@app.post("/pre-call")
async def pre_call_endpoint() -> dict[str, Any]:
    rates = {r["metal"]: r["rate_per_gram"] for r in fetch_rates()}
    info = fetch_store_info()
    return {
        "store_name": info.get("store_name", "Shashvat Jewels Pvt Ltd"),
        "gold_24k_rate": f"Rs {rates.get('gold_24k', 7850)} per gram",
        "gold_22k_rate": f"Rs {rates.get('gold_22k', 7200)} per gram",
        "gold_18k_rate": f"Rs {rates.get('gold_18k', 5890)} per gram",
        "silver_999_rate": f"Rs {rates.get('silver_999', 95)} per gram",
        "store_timings": info.get("timings", "Monday to Saturday 10 AM to 8 PM, Sunday closed"),
        "surat_showroom": "Shashvat House, Kansara Sheri, Mahidharpura, Surat and Gujarat Hira Bourse, Icchapore, Surat",
        "sales_contacts": "Munjal (+91 6357941909) and Jigar (+91 6357941926)",
    }


@app.post("/log-call")
async def log_call_endpoint(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        body = {}
    _log_sqlite_call(
        str(body.get("caller_phone", "browser-test")),
        str(body.get("language", "en")),
        str(body.get("inquiry_type", "general")),
        str(body.get("caller_query", "")),
        str(body.get("reply", "")),
        str(body.get("action", "CONTINUE")),
    )
    return {"status": "logged"}


@app.post("/v1/audio/transcriptions")
async def proxy_transcriptions(request: Request) -> Response:
    """Proxy Whisper STT and strip forced `language=en` + English ASCII prompt bias."""
    form = await request.form()
    files = {}
    data: dict[str, str] = {}
    for key, val in form.multi_items():
        if hasattr(val, "read"):
            raw = await val.read()
            files[key] = (val.filename or "audio.wav", raw, val.content_type or "audio/wav")
        else:
            if key == "language":
                # Strip Pipecat's forced English default so Whisper auto-detects EN/HI/GU
                continue
            data[key] = str(val)

    data.setdefault("model", "Systran/faster-whisper-small")
    # Never inject an English ASCII-only `prompt` — it forces Hindi/Gujarati into English script.

    async with httpx.AsyncClient(timeout=45.0) as client:
        resp = await client.post(f"{SPEACHES_BASE_URL}/v1/audio/transcriptions", files=files, data=data)

    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type=resp.headers.get("Content-Type", "application/json"),
    )


@app.post("/v1/audio/speech")
async def proxy_speech(request: Request) -> Response:
    """Multilingual TTS: Edge neural voices for Devanagari/Gujarati, Piper 24kHz PCM for English."""
    try:
        body = await request.json()
    except Exception:
        body = {}

    text = str(body.get("input", "") or "")
    has_gu = bool(re.search(r"[\u0A80-\u0AFF]", text))
    has_hi = bool(re.search(r"[\u0900-\u097F]", text))

    if has_gu or has_hi:
        voice_id = "gu-IN-DhwaniNeural" if has_gu else "hi-IN-SwaraNeural"
        text_clean = text.replace("₹", " રૂપિયા " if has_gu else " रुपये ")
        try:
            comm = edge_tts.Communicate(text_clean, voice_id)
            chunks = []
            async for chunk in comm.stream():
                if chunk["type"] == "audio":
                    chunks.append(chunk["data"])
            mp3_bytes = b"".join(chunks)

            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-loglevel", "error", "-f", "mp3", "-i", "pipe:0",
                "-f", "s16le", "-ac", "1", "-ar", "24000", "pipe:1",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            pcm_bytes, stderr_bytes = await proc.communicate(input=mp3_bytes)
            if proc.returncode != 0:
                raise RuntimeError(stderr_bytes.decode("utf-8", "ignore"))
            return Response(content=pcm_bytes, status_code=200, media_type="audio/pcm")
        except Exception as exc:
            print(f"[server] edge-tts error ({voice_id}), falling back to Piper: {exc}")

    text = re.sub(r"\b24\s*[kK]\b", "24 Karat", text)
    text = re.sub(r"\b22\s*[kK]\b", "22 Karat", text)
    text = re.sub(r"\b18\s*[kK]\b", "18 Karat", text)
    text = re.sub(r"\b14\s*[kK]\b", "14 Karat", text)
    text = text.replace("₹", "INR ")
    body["input"] = text
    body.setdefault("model", "speaches-ai/piper-en_US-amy-medium")
    body.setdefault("voice", "amy")
    body["sample_rate"] = 24000

    async with httpx.AsyncClient(timeout=25.0) as client:
        resp = await client.post(f"{SPEACHES_BASE_URL}/v1/audio/speech", json=body)
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type=resp.headers.get("Content-Type", "application/octet-stream"),
    )


if __name__ == "__main__":
    import uvicorn

import utils.transport
import utils.session
    uvicorn.run(app, host="0.0.0.0", port=PORT)

