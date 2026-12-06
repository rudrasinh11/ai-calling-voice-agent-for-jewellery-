"""Production Voice Engine: Sarvam Saarika STT + Pooled Groq/Gemini LLM + Sarvam Bulbul v3 Single-Voice TTS."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator
import json
import os
from pathlib import Path
import re
import socket
import time
from typing import Any

import aiohttp
import edge_tts
from groq import Groq
import httpx
from openai import OpenAI
import websockets

import db
from indian_numbers import humanize_indian_text
from master_prompt import build_system_prompt
import website_sync

LEGACY_ENV_PATH = Path(r"I:\jewellery_voice_receptionist\.env")
LOCAL_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def _load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and v and k not in os.environ:
            os.environ[k] = v


_load_env_file(LOCAL_ENV_PATH)
_load_env_file(LEGACY_ENV_PATH)

SARVAM_SPEAKERS = {
    "female": "suhani",
    "suhani": "suhani",
    "simran": "simran",
    "roopa": "roopa",
    "ishita": "ishita",
    "priya": "priya",
    "male": "shubh",
    "shubh": "shubh",
}

SARVAM_LANG_MAP = {
    "en": "en-IN",
    "hi": "hi-IN",
    "hinglish": "hi-IN",
    "gu": "gu-IN",
}

# Edge-TTS zero-cost fallback keeping ONE voice per gender across EN/HI/GU
EDGE_FALLBACK_PRESETS = {
    "female": {"voice": "gu-IN-DhwaniNeural", "rate": "+0%", "pitch": "-1Hz"},
    "ishita": {"voice": "gu-IN-DhwaniNeural", "rate": "+0%", "pitch": "-1Hz"},
    "suhani": {"voice": "gu-IN-DhwaniNeural", "rate": "+0%", "pitch": "+0Hz"},
    "simran": {"voice": "gu-IN-DhwaniNeural", "rate": "+0%", "pitch": "-1Hz"},
    "priya": {"voice": "gu-IN-DhwaniNeural", "rate": "+0%", "pitch": "-1Hz"},
    "male": {"voice": "gu-IN-NiranjanNeural", "rate": "+0%", "pitch": "-2Hz"},
    "shubh": {"voice": "gu-IN-NiranjanNeural", "rate": "+0%", "pitch": "-2Hz"},
}

ACTION_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_website_database",
            "description": "Search shashvatjewels.com synced 503 products (rings, earrings, pendants, bracelets, SKUs, USD prices) and pages.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculate_gold_or_silver_estimate",
            "description": "Calculate exact today IST value for a given weight in grams of 24K, 22K, 18K, 14K gold or Silver.",
            "parameters": {
                "type": "object",
                "properties": {
                    "metal_or_purity": {"type": "string", "description": "e.g., 24K, 22K, 18K, 14K, or Silver"},
                    "weight_grams": {"type": "number", "description": "Weight in grams (note 1 tola = 10 grams)"},
                },
                "required": ["metal_or_purity", "weight_grams"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_diamond_inventory",
            "description": "Look up loose certified diamond solitaires in INR inventory by carat, shape, color, clarity, or certification.",
            "parameters": {
                "type": "object",
                "properties": {
                    "carat": {"type": "number"},
                    "shape": {"type": "string"},
                    "color": {"type": "string"},
                    "clarity": {"type": "string"},
                    "certification": {"type": "string"},
                    "query": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "book_callback_request",
            "description": "Book showroom meeting or callback after caller provides customer_name (contact_number is already captured automatically from Caller ID when calling).",
            "parameters": {
                "type": "object",
                "properties": {
                    "customer_name": {"type": "string"},
                    "contact_number": {"type": "string", "description": "Optional if already captured from Caller ID"},
                    "short_address": {"type": "string", "description": "Short address, area, or city of client"},
                    "requirement": {"type": "string"},
                    "preferred_time": {"type": "string"},
                    "notes": {"type": "string"},
                },
                "required": ["customer_name", "requirement"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "transfer_to_human_team",
            "description": "Transfer caller to Munjal or Jigar for human help, wholesale, or negotiation.",
            "parameters": {
                "type": "object",
                "properties": {"reason": {"type": "string"}, "summary": {"type": "string"}},
                "required": ["reason"],
            },
        },
    },
]

_GROQ_CLIENT: Groq | None = None
_GEMINI_CLIENT: OpenAI | None = None
_HTTP_ASYNC_CLIENT: httpx.AsyncClient | None = None
_HTTP_SYNC_CLIENT: httpx.Client | None = None


def _get_groq_client() -> Groq | None:
    global _GROQ_CLIENT
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not api_key:
        return None
    if _GROQ_CLIENT is None:
        _GROQ_CLIENT = Groq(api_key=api_key, timeout=3.5, max_retries=0)
    return _GROQ_CLIENT


def _get_gemini_client() -> OpenAI | None:
    global _GEMINI_CLIENT
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    if _GEMINI_CLIENT is None:
        _GEMINI_CLIENT = OpenAI(
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            api_key=api_key,
            timeout=12.0,
        )
    return _GEMINI_CLIENT


def _get_async_http() -> httpx.AsyncClient:
    global _HTTP_ASYNC_CLIENT
    if _HTTP_ASYNC_CLIENT is None:
        _HTTP_ASYNC_CLIENT = httpx.AsyncClient(timeout=15.0, follow_redirects=True)
    return _HTTP_ASYNC_CLIENT


def _get_sync_http() -> httpx.Client:
    global _HTTP_SYNC_CLIENT
    if _HTTP_SYNC_CLIENT is None:
        _HTTP_SYNC_CLIENT = httpx.Client(timeout=12.0, follow_redirects=True)
    return _HTTP_SYNC_CLIENT


_WARM_SARVAM_WS: Any = None
_WARM_SARVAM_WS_LOCK: asyncio.Lock | None = None


async def _open_raw_sarvam_ws():
    sarvam_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if not sarvam_key:
        return None
    return await websockets.connect(
        "wss://api.sarvam.ai/text-to-speech/ws?model=bulbul:v3&send_completion_event=true",
        additional_headers={"Api-Subscription-Key": sarvam_key},
        open_timeout=5.0,
        ping_interval=20.0,
    )


async def _replenish_warm_ws() -> None:
    global _WARM_SARVAM_WS, _WARM_SARVAM_WS_LOCK
    if _WARM_SARVAM_WS_LOCK is None:
        _WARM_SARVAM_WS_LOCK = asyncio.Lock()
    async with _WARM_SARVAM_WS_LOCK:
        if _WARM_SARVAM_WS is not None:
            try:
                if getattr(_WARM_SARVAM_WS, "close_code", None) is None:
                    return
            except Exception:
                pass
        try:
            _WARM_SARVAM_WS = await _open_raw_sarvam_ws()
        except Exception as exc:
            print(f"[warmup] Sarvam WS pre-connect warning: {exc}")
            _WARM_SARVAM_WS = None


async def _acquire_sarvam_ws():
    global _WARM_SARVAM_WS
    ws = _WARM_SARVAM_WS
    _WARM_SARVAM_WS = None
    if ws is not None:
        try:
            if getattr(ws, "close_code", None) is None:
                asyncio.create_task(_replenish_warm_ws())
                return ws
        except Exception:
            pass
    ws = await _open_raw_sarvam_ws()
    asyncio.create_task(_replenish_warm_ws())
    return ws


async def warmup_async_connections() -> None:
    sarvam_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if sarvam_key:
        try:
            await asyncio.gather(
                _replenish_warm_ws(),
                _get_async_http().post(
                    "https://api.sarvam.ai/text-to-speech",
                    headers={"api-subscription-key": sarvam_key},
                    json={
                        "text": "હા",
                        "target_language_code": "gu-IN",
                        "speaker": "suhani",
                        "model": "bulbul:v3",
                        "output_audio_codec": "mp3",
                        "speech_sample_rate": "24000",
                        "temperature": 0.72,
                    },
                ),
            )
        except Exception as exc:
            print(f"[warmup] Sarvam async warm-up warning: {exc}")


def warmup_connections() -> None:
    try:
        c = _get_groq_client()
        if c:
            c.chat.completions.create(
                model="openai/gpt-oss-20b",
                reasoning_effort="low",
                messages=[{"role": "user", "content": "ok"}],
                max_tokens=5,
            )
    except Exception as exc:
        print(f"[warmup] Groq warm-up warning: {exc}")
    sarvam_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if sarvam_key:
        try:
            # Pre-open TLS socket to api.sarvam.ai on sync client used by STT
            _get_sync_http().get("https://api.sarvam.ai/", timeout=4.0)
        except Exception:
            pass


def detect_language_code(
    text: str, stt_lang_hint: str | None = None, fallback_lang: str | None = None
) -> str:
    # 1. Native Unicode script takes top priority
    if re.search(r"[\u0A80-\u0AFF]", text):
        return "gu"
    if re.search(r"[\u0900-\u097F]", text):
        return "hi"

    low = text.lower().strip()
    # 2. Explicit language switch requests by caller
    if re.search(r"\b(hindi\s+(?:me|mein|mai|batao|bolo)|in\s+hindi|speak\s+hindi)\b", low):
        return "hi"
    if re.search(r"\b(gujarati\s+(?:ma|me|mein|bolo)|in\s+gujarati|speak\s+gujarati)\b", low):
        return "gu"
    if re.search(r"\b(in\s+english|speak\s+english|english\s+please)\b", low):
        return "en"

    # 3. Romanized Gujarati / Gujlish cues
    if re.search(
        r"\b(ketlo|ketlu|ketla|ketli|aaje|kale|atyare|sonano|sonanu|sonani|chhe|che|chho|tamare|tamaru|tamne|maru|mane|kem|shu|su|joiye|jove|bhav|kyare|kyaa|rakho|apso|aapo|nathi|malse|rupiyo|batavo|kemcho|gujarati|saras|barabar|karvu)\b",
        low,
    ):
        return "gu"

    # 4. Romanized Hindi / Hinglish cues
    if re.search(
        r"\b(kya|hai|hain|ka|ki|ke|ko|mein|kitna|kitne|kitni|sone|sona|chandi|aaj|abhi|chahiye|chhahiye|batao|bataiye|batana|boliye|bolo|bhaiya|didi|mera|meri|naam|bilkul|aap|aapke|aapka|aapko|chal|raha|rahi|haan|hanji|nahi|kahan|kidhar|kaise|karna|bhav|rupaye|rupiya|dikhao|dikhaiye|samjhao|thik|accha|namaste|hindi)\b",
        low,
    ):
        return "hi"

    # 5. Trust STT language code when speaker isn't unmistakably grammatical English
    hl = (stt_lang_hint or "").lower()
    pure_en_grammar = bool(
        re.search(
            r"\b(what|where|when|why|how|which|who|is|are|was|were|do|does|did|can|could|would|should|tell|show|give|book|want|need|my|your|today|price|rate|gold|silver|diamond|ring|address|timing|return|thank|thanks)\b",
            low,
        )
    )
    if hl.startswith("gu") and not pure_en_grammar:
        return "gu"
    if hl.startswith("hi") and not pure_en_grammar:
        return "hi"

    # 6. Ultra-short neutral turns ("ok", "yes", "22K") preserve conversation language
    words = [w for w in re.split(r"\s+", low) if w]
    if len(words) <= 2 and not pure_en_grammar and fallback_lang in {"gu", "hi", "en"}:
        return fallback_lang

    if re.search(r"[a-zA-Z]{2,}", text):
        return "en"

    if hl.startswith("gu"):
        return "gu"
    if hl.startswith("hi"):
        return "hi"
    return fallback_lang if fallback_lang in {"gu", "hi", "en"} else "en"


def transcribe_audio_bytes(
    audio_bytes: bytes, filename: str = "caller.wav", language_hint: str = "auto"
) -> tuple[str, str, int, str]:
    """Use Sarvam AI saarika:v2.5 (~220-500ms) for WAV/MP3 with Groq Whisper Turbo fallback."""
    t0 = time.perf_counter()
    sarvam_key = os.environ.get("SARVAM_API_KEY", "").strip()
    ext = Path(filename).suffix.lower()

    if sarvam_key and ext in {".wav", ".mp3"}:
        lang_param = SARVAM_LANG_MAP.get(language_hint, "unknown")
        mime = "audio/wav" if ext == ".wav" else "audio/mpeg"
        try:
            r = _get_sync_http().post(
                "https://api.sarvam.ai/speech-to-text",
                headers={"api-subscription-key": sarvam_key},
                files={"file": (filename, audio_bytes, mime)},
                data={"model": "saarika:v2.5", "language_code": lang_param},
            )
            if r.status_code == 200:
                data = r.json()
                text = (data.get("transcript") or "").strip()
                lang_code = detect_language_code(text, data.get("language_code"))
                return text, lang_code, int((time.perf_counter() - t0) * 1000), "sarvam"
            print(f"[stt] Sarvam HTTP {r.status_code}: {r.text[:160]}")
        except Exception as exc:
            print(f"[stt] Sarvam fallback triggered: {exc}")

    # Fallback: Groq whisper-large-v3-turbo (supports webm/opus natively)
    client = _get_groq_client()
    if not client:
        raise RuntimeError("Neither Sarvam STT nor Groq STT succeeded.")
    resp = client.audio.transcriptions.create(
        file=(filename, audio_bytes),
        model="whisper-large-v3-turbo",
        response_format="verbose_json",
        temperature=0.0,
        prompt="Shashvat Jewels, Classic Grown Diamonds, 24K, 22K, 18K, gold rate, diamond ring, R4862-S.",
    )
    text = (getattr(resp, "text", None) or "").strip()
    lang_code = detect_language_code(text, getattr(resp, "language", None))
    return text, lang_code, int((time.perf_counter() - t0) * 1000), "groq"


def _execute_tool(
    name: str, args: dict[str, Any], language: str, caller_phone: str, session_id: str = ""
) -> tuple[str, str]:
    action = "CONTINUE"
    if name == "search_website_database":
        res = website_sync.search_website_database(str(args.get("query", "") or ""), limit=3)
        return json.dumps(res, ensure_ascii=False), action

    if name == "calculate_gold_or_silver_estimate":
        res = db.verify_and_calculate_rate(
            purity_or_metal=str(args.get("metal_or_purity", "") or ""),
            weight_grams=float(args.get("weight_grams") or 0.0),
        )
        calc = res.get("calculation")
        if calc:
            est_int = int(round(float(calc["estimated_metal_value_inr"])))
            calc["exact_inr_amount"] = est_int
            calc["spoken_gujarati"] = humanize_indian_text(f"₹{est_int}", "gu")
            calc["spoken_hindi"] = humanize_indian_text(f"₹{est_int}", "hi")
        return json.dumps(res, ensure_ascii=False), action

    if name == "lookup_diamond_inventory":
        carat_val = args.get("carat")
        res = db.lookup_diamond_or_product(
            carat=float(carat_val) if carat_val is not None else None,
            shape=str(args.get("shape", "") or ""),
            color=str(args.get("color", "") or ""),
            clarity=str(args.get("clarity", "") or ""),
            certification=str(args.get("certification", "") or ""),
            query=str(args.get("query", "") or ""),
        )
        return json.dumps(res, ensure_ascii=False), action

    if name == "book_callback_request":
        arg_phone = str(args.get("contact_number") or "").strip()
        if not arg_phone or arg_phone.lower() in {"unknown", "webphone", "webphone-mic", "webphone-text", "n/a", "none"}:
            arg_phone = caller_phone
        if (not arg_phone or arg_phone in {"unknown", "webphone", "webphone-mic", "webphone-text"}) and session_id:
            rec = db.get_call_record(session_id)
            if rec and rec.get("caller_phone"):
                arg_phone = rec["caller_phone"]
        res = db.save_callback_request(
            customer_name=str(args.get("customer_name", "Caller")),
            contact_number=arg_phone,
            requirement=str(args.get("requirement", "Showroom meeting")),
            preferred_time=str(args.get("preferred_time", "During store hours")),
            notes=str(args.get("notes", "")),
            language=language,
            session_id=session_id,
            short_address=str(args.get("short_address", "") or args.get("address", "") or ""),
        )
        return json.dumps(res, ensure_ascii=False), "MEETING_OR_CALLBACK_BOOKED"

    if name == "transfer_to_human_team":
        store = db.get_store_info()
        res = {
            "status": "transfer_ready",
            "reason": args.get("reason", "customer_request"),
            "store_contacts": store.get("sales_contacts", "Munjal (+91 6357941909) and Jigar (+91 6357941926)"),
        }
        return json.dumps(res, ensure_ascii=False), "TRANSFER_TO_TEAM"

    return json.dumps({"error": f"Unknown tool: {name}"}), action


def _extract_inline_weight_grams(text: str) -> float | None:
    ascii_txt = re.sub(r"[૦-૯०-९]", lambda m: str("૦૧૨૩૪૫૬૭૮૯०१२३४५६७८९".index(m.group(0)) % 10), text)
    m_gm = re.search(r"(\d+(?:\.\d+)?)\s*(?:grams?|gms?|g|ગ્રામ|ग्राम)\b", ascii_txt, flags=re.I)
    if m_gm:
        return float(m_gm.group(1))
    m_tola = re.search(r"(\d+(?:\.\d+)?)\s*(?:tolas?|tola|તોલા|तोला)\b", ascii_txt, flags=re.I)
    if m_tola:
        return float(m_tola.group(1)) * 10.0
    return None


def generate_reply(
    history: list[dict[str, Any]],
    user_text: str,
    language_hint: str = "auto",
    caller_phone: str = "webphone",
    session_id: str = "",
) -> dict[str, Any]:
    t0 = time.perf_counter()
    last_assistant_lang = None
    for m in reversed(history[-4:]):
        if m.get("role") in ("user", "assistant") and m.get("content"):
            last_assistant_lang = detect_language_code(str(m["content"]))
            break
    hint_param = None if language_hint in ("auto", "", None) else language_hint
    detected_lang = detect_language_code(user_text, stt_lang_hint=hint_param, fallback_lang=last_assistant_lang)
    if language_hint not in ("auto", "", None) and language_hint != detected_lang and len(user_text.split()) > 2:
        # Caller explicitly used clear script/words of a new language mid-call -> honor the switch immediately!
        pass
    elif language_hint not in ("auto", "", None) and not re.search(r"[\u0900-\u0AFF]", user_text):
        detected_lang = detect_language_code(user_text, stt_lang_hint=language_hint, fallback_lang=language_hint)
    store_info = db.get_store_info()
    inline_grams = _extract_inline_weight_grams(user_text)
    rate_bundle = db.verify_and_calculate_rate(
        purity_or_metal=user_text if inline_grams else "",
        weight_grams=inline_grams,
    )
    if rate_bundle.get("calculation"):
        est_int = int(round(float(rate_bundle["calculation"]["estimated_metal_value_inr"])))
        rate_bundle["calculation"]["spoken_gujarati"] = humanize_indian_text(f"₹{est_int}", "gu")
        rate_bundle["calculation"]["spoken_hindi"] = humanize_indian_text(f"₹{est_int}", "hi")

    # Instant 0ms fast-path for pure thank-you / bye closings (avoids any LLM round-trip)
    low_clean = re.sub(r"[.!?\s,]+", " ", user_text.lower()).strip()
    if low_clean in {"thank you", "thanks", "thanks a lot", "ok thank you", "okay thank you", "bye", "goodbye"}:
        return {
            "reply": "You're welcome! Thank you for calling Shashvat Jewels.",
            "language": "en",
            "tools_used": ["instant_fastpath"],
            "action": "CONTINUE",
            "llm_ms": 0,
        }
    if low_clean in {"આભાર", "થેન્ક્યુ", "થેન્ક યુ", "બાય"}:
        return {
            "reply": "આભાર! શાશ્વત જ્વેલ્સમાં કોલ કરવા બદલ ધન્યવાદ.",
            "language": "gu",
            "tools_used": ["instant_fastpath"],
            "action": "CONTINUE",
            "llm_ms": 0,
        }
    if low_clean in {"धन्यवाद", "शुक्रिया", "dhanyawad", "shukriya", "thoda"}:
        return {
            "reply": "धन्यवाद! शाश्वत ज्वेल्स में कॉल करने के लिए आपका बहुत-बहुत शुक्रिया।",
            "language": "hi",
            "tools_used": ["instant_fastpath"],
            "action": "CONTINUE",
            "llm_ms": 0,
        }

    search_query = user_text
    if len(user_text.split()) <= 3 and history:
        prev_users = [m["content"] for m in history[-4:] if m.get("role") == "user"]
        if prev_users:
            search_query = f"{prev_users[-1]} {user_text}"
    website_search_res = website_sync.search_website_database(search_query, limit=3)
    website_stats = website_sync.get_website_sync_stats()

    sys_prompt = build_system_prompt(
        store_info=store_info,
        rate_bundle=rate_bundle,
        website_search_res=website_search_res,
        website_stats=website_stats,
        preferred_language_hint=detected_lang,
        caller_phone=caller_phone,
    )

    messages: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt}]
    messages.extend(history[-4:])
    messages.append({"role": "user", "content": user_text})

    groq_client = _get_groq_client()
    gemini_client = _get_gemini_client()
    env_model = os.environ.get("GROQ_LLM_MODEL", "").strip()
    groq_models = [m for m in [env_model, "openai/gpt-oss-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b"] if m]

    tools_used: list[str] = ["shashvatjewels_db"]
    final_action = "CONTINUE"

    def _flatten_for_gemini(req_messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        clean_msgs: list[dict[str, Any]] = []
        for m in req_messages:
            role = m.get("role", "user")
            if role == "tool":
                clean_msgs.append({"role": "system", "content": f"Tool {m.get('name')} returned: {m.get('content')}"})
            elif role == "assistant" and m.get("tool_calls"):
                continue
            else:
                clean_msgs.append({"role": role, "content": m.get("content") or ""})
        return clean_msgs

    def _is_degenerate_reply(text: str) -> bool:
        s = (text or "").strip()
        if not s:
            return True
        # Catch token-collapse loops like '...... Oops! Sorry ... We ... We ...'
        if len(re.findall(r"\.\.+", s)) >= 3 or s.count(".") > max(10, int(len(s) * 0.2)):
            return True
        if re.search(r"(\b\w{1,8}\b)(?:[\s.,…!?;:]+\1){3,}", s, flags=re.I):
            return True
        non_space = re.sub(r"\s+", "", s)
        if non_space:
            alpha_num = sum(ch.isalnum() or "\u0900" <= ch <= "\u0AFF" for ch in non_space)
            if alpha_num / len(non_space) < 0.35:
                return True
        return False

    def _valid_completion(comp) -> bool:
        m0 = comp.choices[0].message if comp and getattr(comp, "choices", None) else None
        if not m0:
            return False
        if getattr(m0, "tool_calls", None):
            return True
        content = (m0.content or "").strip()
        return bool(content) and not _is_degenerate_reply(content)

    def _call_llm(req_messages: list[dict[str, Any]]):
        last_err: Exception | None = None
        if groq_client:
            for m in groq_models:
                try:
                    kwargs: dict[str, Any] = {
                        "model": m,
                        "messages": req_messages,
                        "tools": ACTION_TOOLS_SCHEMA,
                        "tool_choice": "auto",
                        "temperature": 0.25,
                        "max_tokens": 512,
                    }
                    if "gpt-oss" in m:
                        kwargs["reasoning_effort"] = "low"
                        kwargs["frequency_penalty"] = 0.30
                    comp = groq_client.chat.completions.create(**kwargs)
                    if _valid_completion(comp):
                        return comp
                    last_err = RuntimeError(f"{m} returned empty/degenerate completion")
                except Exception as exc:
                    last_err = exc
        if gemini_client:
            try:
                comp = gemini_client.chat.completions.create(
                    model="gemini-3.5-flash-lite",
                    messages=_flatten_for_gemini(req_messages),
                    tools=ACTION_TOOLS_SCHEMA,
                    tool_choice="auto",
                    temperature=0.25,
                    max_tokens=512,
                )
                if _valid_completion(comp):
                    return comp
            except Exception as exc:
                last_err = exc
                try:
                    comp = gemini_client.chat.completions.create(
                        model="gemini-3.5-flash-lite",
                        messages=_flatten_for_gemini(req_messages),
                        temperature=0.25,
                        max_tokens=512,
                    )
                    if _valid_completion(comp):
                        return comp
                except Exception as exc2:
                    last_err = exc2
        raise last_err if last_err else RuntimeError("No LLM API available")

    reply_text = ""
    try:
        for _ in range(3):
            completion = _call_llm(messages)
            msg = completion.choices[0].message
            tool_calls = getattr(msg, "tool_calls", None)
            if not tool_calls:
                reply_text = (msg.content or "").strip()
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": msg.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                        }
                        for tc in tool_calls
                    ],
                }
            )
            for tc in tool_calls:
                fn_name = tc.function.name
                tools_used.append(fn_name)
                try:
                    fn_args = json.loads(tc.function.arguments or "{}")
                except Exception:
                    fn_args = {}
                tool_result, act = _execute_tool(fn_name, fn_args, detected_lang, caller_phone, session_id=session_id)
                if act != "CONTINUE":
                    final_action = act
                messages.append(
                    {"role": "tool", "tool_call_id": tc.id, "name": fn_name, "content": tool_result}
                )
        else:
            reply_text = (
                "Your appointment details are updated and saved. Our team will reach out to you shortly."
                if final_action == "MEETING_OR_CALLBACK_BOOKED"
                else "Sure, let me connect you with Munjal or Jigar from our team."
            )
    except Exception as exc:
        print(f"[llm] fallback after error: {exc}")
        if final_action == "MEETING_OR_CALLBACK_BOOKED":
            reply_text = "Your callback request has been saved. Our team will reach out shortly."
        else:
            reply_text = "Sure, let me connect you with Munjal or Jigar from our team at Shashvat Jewels."

    reply_no_think = re.sub(r"<think>.*?</think>", "", reply_text, flags=re.S)
    reply_clean = re.sub(r"[*_`#]+", "", reply_no_think).strip()
    if _is_degenerate_reply(reply_clean):
        reply_clean = (
            "Your appointment details are updated and saved. Our team will reach out to you shortly."
            if final_action == "MEETING_OR_CALLBACK_BOOKED"
            else "Sure, let me connect you with Munjal or Jigar from Shashvat Jewels."
        )
    reply_lang = detect_language_code(reply_clean, detected_lang)
    # Humanize ₹, %, karats, and Indian numbers into authentic desi spoken words
    # so the visible chat bubble AND Sarvam spoken audio match 100% identically.
    reply_clean = humanize_indian_text(reply_clean, reply_lang)
    llm_ms = int((time.perf_counter() - t0) * 1000)

    return {
        "reply": reply_clean,
        "language": reply_lang,
        "tools_used": tools_used,
        "action": final_action,
        "llm_ms": llm_ms,
    }


_DEVANAGARI_SPECIAL = {
    0x0904: 0x0A85,
    0x090E: 0x0A8F,
    0x0912: 0x0A93,
    0x0929: 0x0AA8,
    0x0931: 0x0AB0,
    0x0934: 0x0AB3,
    0x093C: None,
    0x0946: 0x0AC7,
    0x094A: 0x0ACB,
    0x0964: ord("."),
    0x0965: ord("."),
}


def _devanagari_to_gujarati_phonetic(text: str) -> str:
    out: list[str] = []
    for ch in text:
        cp = ord(ch)
        if cp in _DEVANAGARI_SPECIAL:
            mapped = _DEVANAGARI_SPECIAL[cp]
            if mapped:
                out.append(chr(mapped))
        elif 0x0901 <= cp <= 0x094D or 0x0966 <= cp <= 0x096F:
            out.append(chr(cp + 0x0180))
        else:
            out.append(ch)
    return "".join(out)


def _normalize_for_speech(text: str, lang: str, for_gujarati_voice: bool = False) -> str:
    spoken = humanize_indian_text(text, lang)
    if lang == "en":
        # Read 6-digit Indian pincode cleanly in pairs/digits instead of 3 lakh 94 thousand
        spoken = re.sub(r"\b(\d{3})(\d{3})\b", r"\1 \2", spoken)
    if lang in ("hi", "hinglish") and for_gujarati_voice:
        spoken = _devanagari_to_gujarati_phonetic(spoken)
    return spoken


_SARVAM_CHUNK_CACHE: dict[tuple[str, str, str], bytes] = {}


def _split_speech_chunks(text: str) -> list[str]:
    """Split reply into natural punctuation-bounded phrases for low-TTFB parallel TTS."""
    clean = re.sub(r"\s+", " ", text or "").strip()
    if len(clean) <= 45:
        return [clean] if clean else []

    raw_sentences = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", clean) if s.strip()]
    chunks: list[str] = []
    for sent in raw_sentences:
        if len(sent) <= 52:
            chunks.append(sent)
            continue
        clauses = [c.strip() for c in re.split(r"(?<=[,;—:])\s+", sent) if c.strip()]
        buf = ""
        for cl in clauses:
            candidate = f"{buf} {cl}".strip() if buf else cl
            if buf and len(candidate) > 52:
                chunks.append(buf)
                buf = cl
            else:
                buf = candidate
        if buf:
            chunks.append(buf)
    return chunks or [clean]


async def _synthesize_sarvam_mp3(text: str, lang: str, voice_style: str) -> bytes:
    sarvam_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if not sarvam_key:
        raise RuntimeError("SARVAM_API_KEY not configured")
    lang_norm = detect_language_code(text, lang)
    target_lc = SARVAM_LANG_MAP.get(lang_norm, "en-IN")
    speaker = SARVAM_SPEAKERS.get(voice_style, "ishita")
    spoken = _normalize_for_speech(text, lang_norm, for_gujarati_voice=False)[:480]

    cache_key = (speaker, target_lc, spoken)
    if cache_key in _SARVAM_CHUNK_CACHE:
        return _SARVAM_CHUNK_CACHE[cache_key]

    r = await _get_async_http().post(
        "https://api.sarvam.ai/text-to-speech",
        headers={"api-subscription-key": sarvam_key},
        json={
            "text": spoken,
            "target_language_code": target_lc,
            "speaker": speaker,
            "model": "bulbul:v3",
            "output_audio_codec": "mp3",
            "speech_sample_rate": "24000",
            "temperature": 0.72,
            "pace": 1.04,
            "enable_preprocessing": True,
        },
    )
    r.raise_for_status()
    audios = r.json().get("audios") or []
    if not audios:
        raise RuntimeError(f"Sarvam empty audio: {r.text[:160]}")
    audio_bytes = base64.b64decode(audios[0])
    if len(_SARVAM_CHUNK_CACHE) >= 128:
        _SARVAM_CHUNK_CACHE.pop(next(iter(_SARVAM_CHUNK_CACHE)))
    _SARVAM_CHUNK_CACHE[cache_key] = audio_bytes
    return audio_bytes


async def _synthesize_sarvam_ws_stream(
    queue: asyncio.Queue[bytes | None],
    text: str,
    lang: str,
    voice_style: str,
    collected: list[bytes],
) -> None:
    lang_norm = detect_language_code(text, lang)
    target_lc = SARVAM_LANG_MAP.get(lang_norm, "en-IN")
    speaker = SARVAM_SPEAKERS.get(voice_style, "ishita")
    spoken = _normalize_for_speech(text, lang_norm, for_gujarati_voice=False)[:480]
    cache_key = (speaker, target_lc, spoken)
    if cache_key in _SARVAM_CHUNK_CACHE:
        data = _SARVAM_CHUNK_CACHE[cache_key]
        collected.append(data)
        await queue.put(data)
        return

    ws = await _acquire_sarvam_ws()
    if ws is None:
        raise RuntimeError("SARVAM_API_KEY not configured")

    full_buf = bytearray()
    try:
        await ws.send(
            json.dumps(
                {
                    "type": "config",
                    "data": {
                        "target_language_code": target_lc,
                        "speaker": speaker,
                        "pace": 1.04,
                        "temperature": 0.72,
                        "output_audio_codec": "mp3",
                        "speech_sample_rate": 24000,
                        "min_buffer_size": 30,
                        "max_chunk_length": 70,
                    },
                }
            )
        )
        await ws.send(json.dumps({"type": "text", "data": {"text": spoken}}))
        await ws.send(json.dumps({"type": "flush"}))
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=8.0))
            mtype = msg.get("type")
            if mtype == "audio":
                chunk = base64.b64decode(msg["data"]["audio"])
                if chunk:
                    collected.append(chunk)
                    full_buf.extend(chunk)
                    await queue.put(chunk)
            elif mtype == "event":
                break
            elif mtype == "error":
                raise RuntimeError(f"Sarvam WS error: {msg.get('data')}")
    finally:
        try:
            await ws.close()
        except Exception:
            pass

    if not full_buf:
        raise RuntimeError("Sarvam WS yielded 0 bytes")
    if len(_SARVAM_CHUNK_CACHE) >= 128:
        _SARVAM_CHUNK_CACHE.pop(next(iter(_SARVAM_CHUNK_CACHE)))
    _SARVAM_CHUNK_CACHE[cache_key] = bytes(full_buf)


async def synthesize_pcm8k_for_exotel(text: str, lang: str, voice_style: str = "female") -> bytes:
    """Return raw 8kHz linear16 PCM (headerless) for Exotel bidirectional media streaming."""
    sarvam_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if not sarvam_key:
        return b""
    lang_norm = detect_language_code(text, lang)
    target_lc = SARVAM_LANG_MAP.get(lang_norm, "en-IN")
    speaker = SARVAM_SPEAKERS.get(voice_style, "ishita")
    spoken = _normalize_for_speech(text, lang_norm, for_gujarati_voice=False)[:480]
    r = await _get_async_http().post(
        "https://api.sarvam.ai/text-to-speech",
        headers={"api-subscription-key": sarvam_key},
        json={
            "text": spoken,
            "target_language_code": target_lc,
            "speaker": speaker,
            "model": "bulbul:v3",
            "output_audio_codec": "linear16",
            "speech_sample_rate": "8000",
            "temperature": 0.72,
            "pace": 1.04,
            "enable_preprocessing": True,
        },
    )
    r.raise_for_status()
    audios = r.json().get("audios") or []
    return base64.b64decode(audios[0]) if audios else b""


async def synthesize_fast_tts(text: str, language: str = "en") -> bytes:
    lang_norm = detect_language_code(text, language)
    tl = "gu" if lang_norm == "gu" else "hi" if lang_norm in ("hi", "hinglish") else "en-IN"
    spoken = _normalize_for_speech(text, lang_norm)
    sentences = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", spoken) if s.strip()]
    client = _get_async_http()
    parts: list[bytes] = []
    for sent in sentences:
        r = await client.get(
            "https://translate.google.com/translate_tts",
            params={"ie": "UTF-8", "client": "tw-ob", "tl": tl, "q": sent[:195]},
            headers={"User-Agent": "Mozilla/5.0"},
        )
        r.raise_for_status()
        parts.append(r.content)
    return b"".join(parts)


async def produce_tts_to_queue(
    queue: asyncio.Queue[bytes | None],
    text: str,
    language: str,
    tts_mode: str = "sarvam",
    voice_style: str = "female",
    cache_path: Path | None = None,
    on_complete: Any = None,
) -> None:
    """Produce audio chunks eagerly using parallel Sarvam Bulbul v3 phrases, Edge-TTS, or Fast Cloud."""
    collected: list[bytes] = []
    try:
        effective_mode = tts_mode
        if effective_mode == "sarvam" and not os.environ.get("SARVAM_API_KEY", "").strip():
            effective_mode = "warm"

        if effective_mode == "sarvam":
            try:
                await _synthesize_sarvam_ws_stream(queue, text, language, voice_style, collected)
                return
            except Exception as exc:
                print(f"[tts] Sarvam WS -> REST fallback: {exc}")
                try:
                    chunks = _split_speech_chunks(text)
                    tasks = [
                        asyncio.create_task(_synthesize_sarvam_mp3(ch, language, voice_style))
                        for ch in chunks
                    ]
                    for task in tasks:
                        data = await task
                        collected.append(data)
                        await queue.put(data)
                    return
                except Exception as exc2:
                    print(f"[tts] Sarvam REST -> Edge-TTS fallback: {exc2}")
                    effective_mode = "warm"

        if effective_mode == "fast":
            data = await synthesize_fast_tts(text, language)
            collected.append(data)
            await queue.put(data)
        else:
            lang_norm = detect_language_code(text, language)
            cfg = EDGE_FALLBACK_PRESETS.get(voice_style, EDGE_FALLBACK_PRESETS["female"])
            spoken = _normalize_for_speech(text, lang_norm, for_gujarati_voice=True)
            connector = aiohttp.TCPConnector(family=socket.AF_INET)
            comm = edge_tts.Communicate(
                spoken, cfg["voice"], rate=cfg["rate"], pitch=cfg["pitch"], connector=connector
            )
            async for chunk in comm.stream():
                if chunk["type"] == "audio":
                    data = chunk["data"]
                    collected.append(data)
                    await queue.put(data)
    except Exception as exc:
        print(f"[tts] stream error: {exc}")
    finally:
        await queue.put(None)
        if collected:
            merged = b"".join(collected)
            if cache_path is not None:
                try:
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    cache_path.write_bytes(merged)
                except Exception:
                    pass
            if on_complete is not None:
                try:
                    on_complete(merged)
                except Exception:
                    pass


async def stream_from_queue(queue: asyncio.Queue[bytes | None]) -> AsyncIterator[bytes]:
    while True:
        chunk = await queue.get()
        if chunk is None:
            break
        yield chunk


async def synthesize_speech_mp3(
    text: str,
    language: str = "en",
    out_path: Path | None = None,
    voice_style: str = "female",
    tts_mode: str = "sarvam",
) -> tuple[bytes, int]:
    t0 = time.perf_counter()
    q: asyncio.Queue[bytes | None] = asyncio.Queue()
    await produce_tts_to_queue(
        q, text, language, tts_mode=tts_mode, voice_style=voice_style, cache_path=out_path
    )
    chunks: list[bytes] = []
    async for c in stream_from_queue(q):
        chunks.append(c)
    return b"".join(chunks), int((time.perf_counter() - t0) * 1000)
