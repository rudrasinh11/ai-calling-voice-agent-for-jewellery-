"""Open-Source Voice Engine: Fast Faster-Whisper STT + Local Ollama (Rare Gemini Fallback) + Piper/Edge TTS."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import io
import json
import os
from pathlib import Path
import re
import socket
import threading
import time
from typing import Any

import aiohttp
import av
import edge_tts
import httpx
import numpy as np
from openai import OpenAI
import wave

import db
from indian_numbers import humanize_indian_text
from master_prompt import build_system_prompt
import website_sync

LOCAL_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
PIPER_MODELS_DIR = Path(__file__).resolve().parent / "models" / "piper"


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
        if k and v and not v.startswith(("your_", "change_me")) and k not in os.environ:
            os.environ[k] = v


_load_env_file(LOCAL_ENV_PATH)

PIPER_VOICES = {
    ("en", "female"): os.environ.get("PIPER_EN_FEMALE_VOICE", "en_US-amy-medium"),
    ("en", "male"): os.environ.get("PIPER_EN_MALE_VOICE", "en_US-ryan-medium"),
    ("hi", "female"): os.environ.get("PIPER_HI_FEMALE_VOICE", "hi_IN-priyamvada-medium"),
    ("hi", "male"): os.environ.get("PIPER_HI_MALE_VOICE", "hi_IN-rohan-medium"),
}

EDGE_VOICES = {
    "female": {"voice": "gu-IN-DhwaniNeural", "rate": "+0%", "pitch": "-1Hz"},
    "male": {"voice": "gu-IN-NiranjanNeural", "rate": "+0%", "pitch": "-2Hz"},
}

ACTION_TOOLS_SCHEMA: list[dict[str, Any]] = [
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
            "description": "Book showroom meeting or callback after caller provides customer_name.",
            "parameters": {
                "type": "object",
                "properties": {
                    "customer_name": {"type": "string"},
                    "contact_number": {"type": "string"},
                    "short_address": {"type": "string"},
                    "requirement": {"type": "string"},
                    "preferred_time": {"type": "string"},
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

_OLLAMA_CLIENT: OpenAI | None = None
_GEMINI_CLIENT: OpenAI | None = None
_WHISPER_MODEL: Any = None
_WHISPER_LOCK = threading.Lock()
_PIPER_VOICE_CACHE: dict[str, Any] = {}
_PIPER_LOCK = threading.Lock()
_TTS_CHUNK_CACHE: dict[tuple[str, str, str], bytes] = {}
_OLLAMA_HEALTH_CACHE: tuple[float, bool] = (0.0, False)
_OOS_COUNTER = 0


def clear_tts_cache() -> None:
    _TTS_CHUNK_CACHE.clear()


def _ollama_base_url() -> str:
    return os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1").rstrip("/")


def _ollama_model_name() -> str:
    return os.environ.get("OLLAMA_MODEL", "qwen2.5:1.5b").strip() or "qwen2.5:1.5b"


def _gemini_model_name() -> str:
    return os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"


def is_ollama_reachable(force: bool = False) -> bool:
    global _OLLAMA_HEALTH_CACHE
    now = time.monotonic()
    exp, cached = _OLLAMA_HEALTH_CACHE
    if not force and now < exp:
        return cached
    base = _ollama_base_url()
    tags_url = base[:-3] + "/api/tags" if base.endswith("/v1") else f"{base}/api/tags"
    ok = False
    try:
        ok = httpx.get(tags_url, timeout=0.6).status_code == 200
    except Exception:
        ok = False
    _OLLAMA_HEALTH_CACHE = (now + 15.0, ok)
    return ok


def _get_ollama_client() -> OpenAI:
    global _OLLAMA_CLIENT
    if _OLLAMA_CLIENT is None:
        _OLLAMA_CLIENT = OpenAI(
            base_url=_ollama_base_url(),
            api_key=os.environ.get("OLLAMA_API_KEY", "ollama"),
            timeout=7.0,
            max_retries=0,
        )
    return _OLLAMA_CLIENT


def _get_gemini_client() -> OpenAI | None:
    global _GEMINI_CLIENT
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    if _GEMINI_CLIENT is None:
        _GEMINI_CLIENT = OpenAI(
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            api_key=api_key,
            timeout=15.0,
            max_retries=0,
        )
    return _GEMINI_CLIENT


def _cuda_runtime_available() -> bool:
    try:
        import ctypes
        import ctranslate2

        if ctranslate2.get_cuda_device_count() <= 0:
            return False
        ctypes.CDLL("libcublas.so.12")
        return True
    except Exception:
        return False


def _get_whisper_model(force_cpu: bool = False):
    global _WHISPER_MODEL
    if not force_cpu and _WHISPER_MODEL is not None:
        return _WHISPER_MODEL
    with _WHISPER_LOCK:
        if not force_cpu and _WHISPER_MODEL is not None:
            return _WHISPER_MODEL
        from faster_whisper import WhisperModel

        model_size = os.environ.get("WHISPER_MODEL", "tiny").strip() or "tiny"
        req_device = "cpu" if force_cpu else os.environ.get("WHISPER_DEVICE", "auto").strip().lower()
        if req_device in ("auto", "cuda") and _cuda_runtime_available():
            try:
                print(f"[stt] Loading faster-whisper '{model_size}' on cuda (float16)...")
                m = WhisperModel(model_size, device="cuda", compute_type="float16")
                list(m.transcribe(np.zeros(4000, dtype=np.float32), language="en", beam_size=1)[0])
                _WHISPER_MODEL = m
                print(f"[stt] faster-whisper '{model_size}' ready on cuda.")
                return _WHISPER_MODEL
            except Exception as exc:
                print(f"[stt] CUDA unavailable ({exc}); switching to CPU int8.")

        print(f"[stt] Loading faster-whisper '{model_size}' on cpu (int8)...")
        _WHISPER_MODEL = WhisperModel(model_size, device="cpu", compute_type="int8")
        print(f"[stt] faster-whisper '{model_size}' ready on cpu.")
        return _WHISPER_MODEL


def preload_models() -> None:
    """Preload Whisper + English Piper voice at startup so first user turn is fast."""
    try:
        _get_whisper_model()
    except Exception as exc:
        print(f"[warmup] Whisper preload warning: {exc}")
    try:
        _ensure_piper_voice(PIPER_VOICES[("en", "female")])
    except Exception as exc:
        print(f"[warmup] Piper preload warning: {exc}")


def warmup_connections() -> None:
    if is_ollama_reachable(force=True):
        try:
            _get_ollama_client().chat.completions.create(
                model=_ollama_model_name(),
                messages=[{"role": "user", "content": "ok"}],
                max_tokens=2,
            )
            print(f"[warmup] Local Ollama ready: {_ollama_model_name()}")
        except Exception as exc:
            print(f"[warmup] Ollama warm-up warning: {exc}")
    else:
        print("[warmup] Local Ollama not reachable; using deterministic DB + rare Gemini fallback if configured.")


def detect_language_code(
    text: str, stt_lang_hint: str | None = None, fallback_lang: str | None = None
) -> str:
    if re.search(r"[\u0A80-\u0AFF]", text):
        return "gu"
    if re.search(r"[\u0900-\u097F]", text):
        return "hi"

    low = text.lower().strip()
    if re.search(r"\b(hindi\s+(?:me|mein|mai|batao|bolo)|in\s+hindi|speak\s+hindi)\b", low):
        return "hi"
    if re.search(r"\b(gujarati\s+(?:ma|me|mein|bolo)|in\s+gujarati|speak\s+gujarati)\b", low):
        return "gu"
    if re.search(r"\b(in\s+english|speak\s+english|english\s+please)\b", low):
        return "en"

    if re.search(
        r"\b(ketlo|ketlu|ketla|ketli|aaje|kale|atyare|sonano|sonanu|sonani|chhe|che|chho|tamare|tamaru|tamne|maru|mane|kem|shu|su|joiye|jove|bhav|kyare|kyaa|rakho|apso|aapo|nathi|malse|rupiyo|batavo|kemcho|gujarati|saras|barabar|karvu)\b",
        low,
    ):
        return "gu"

    if re.search(
        r"\b(kya|hai|hain|ka|ki|ke|ko|mein|kitna|kitne|kitni|sone|sona|chandi|aaj|abhi|chahiye|chhahiye|batao|bataiye|batana|boliye|bolo|bhaiya|didi|mera|meri|naam|bilkul|aap|aapke|aapka|aapko|chal|raha|rahi|haan|hanji|nahi|kahan|kidhar|kaise|karna|bhav|rupaye|rupiya|dikhao|dikhaiye|samjhao|thik|accha|namaste|hindi)\b",
        low,
    ):
        return "hi"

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


def _decode_audio_to_float32_16k(audio_bytes: bytes) -> np.ndarray:
    """Decode WAV/MP3/WebM bytes to mono 16kHz float32 numpy array without faster-whisper's metadata_errors av.open bug."""
    if audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                if wf.getsampwidth() == 2 and wf.getnchannels() == 1 and wf.getframerate() == 16000:
                    pcm = wf.readframes(wf.getnframes())
                    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        except Exception:
            pass

    chunks: list[np.ndarray] = []
    with av.open(io.BytesIO(audio_bytes), mode="r") as container:
        if not container.streams.audio:
            return np.zeros(0, dtype=np.float32)
        resampler = av.AudioResampler(format="flt", layout="mono", rate=16000)
        for frame in container.decode(audio=0):
            for rf in resampler.resample(frame):
                arr = rf.to_ndarray()
                chunks.append(arr.reshape(-1))
        for rf in resampler.resample(None):
            arr = rf.to_ndarray()
            chunks.append(arr.reshape(-1))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32, copy=False)


def transcribe_audio_bytes(
    audio_bytes: bytes, filename: str = "caller.wav", language_hint: str = "auto"
) -> tuple[str, str, int, str]:
    """Fast local Faster-Whisper STT with greedy beam=1 decoding."""
    t0 = time.perf_counter()
    audio_arr = _decode_audio_to_float32_16k(audio_bytes)
    if audio_arr.size < 1600:
        return "", "en", int((time.perf_counter() - t0) * 1000), "faster-whisper"
    lang_map = {"en": "en", "hi": "hi", "hinglish": "hi", "gu": "gu"}
    lang_arg = lang_map.get(language_hint)
    transcribe_kwargs = {
        "language": lang_arg,
        "beam_size": 1,
        "best_of": 1,
        "vad_filter": False,
        "condition_on_previous_text": False,
        "initial_prompt": "Shashvat Jewels, Classic Grown Diamonds, 24K, 22K, 18K, gold rate, diamond ring, R4862-S.",
    }
    try:
        model = _get_whisper_model()
        segments, info = model.transcribe(audio_arr, **transcribe_kwargs)
        text = " ".join(seg.text.strip() for seg in segments if seg.text).strip()
    except RuntimeError as exc:
        if any(tok in str(exc).lower() for tok in ("cublas", "cuda", "cudnn")):
            print(f"[stt] Retrying on CPU after CUDA runtime error: {exc}")
            model = _get_whisper_model(force_cpu=True)
            segments, info = model.transcribe(audio_arr, **transcribe_kwargs)
            text = " ".join(seg.text.strip() for seg in segments if seg.text).strip()
        else:
            raise
    lang_code = detect_language_code(text, getattr(info, "language", None))
    return text, lang_code, int((time.perf_counter() - t0) * 1000), "faster-whisper"


def _execute_tool(
    name: str, args: dict[str, Any], language: str, caller_phone: str, session_id: str = ""
) -> tuple[str, str]:
    action = "CONTINUE"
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


_DOMAIN_KEYWORDS_RE = re.compile(
    r"\b("
    r"shashvat|classic\s+grown|jewel(?:lery|ry)?|gold|silver|diamond|solitaire|ring|earring|pendant|necklace|bracelet|bangle|"
    r"carat|karat|24k|22k|18k|14k|999|916|750|purity|gram|tola|gia|igi|cvd|hpht|lab[\s-]?grown|natural|"
    r"rate|price|cost|quote|estimate|making|gst|discount|wholesale|bulk|custom|size|mount|setting|"
    r"showroom|store|shop|address|location|surat|icchapore|bhatpore|hira\s+bourse|timing|open|close|hours|sunday|saturday|"
    r"shipping|delivery|return|exchange|refund|warranty|policy|privacy|terms|exhibition|trade\s+show|"
    r"book|appointment|visit|callback|call\s+back|manager|munjal|jigar|contact|email|phone|"
    r"hello|hi|hey|namaste|kem\s*cho|su\s*bhav|sona|sonu|chandi|hira|dagina|viti|haar|kangan|"
    r"bhav|rupiya|rupaye|keemat|daam|dukaan|milna|aana"
    r")\b|"
    r"(સોના|સોનું|ચાંદી|હીરા|દાગીના|વીંટી|ભાવ|શાશ્વત|શોરૂમ|સુરત|સોने|सोना|चांदी|हीरा|हीरे|अंगूठी|गहने|भाव|रेट|शाश्वत|शोरूम|सूरत|नमस्ते)",
    flags=re.I,
)


def _is_relevant_to_shashvat(
    user_text: str,
    website_search_res: dict[str, Any],
    rate_bundle: dict[str, Any],
    history: list[dict[str, Any]],
) -> bool:
    if website_search_res.get("matching_products") or website_search_res.get("matching_pages"):
        return True
    if rate_bundle.get("calculation"):
        return True
    if _DOMAIN_KEYWORDS_RE.search(user_text):
        return True
    # Allow very short follow-up answers (e.g. caller name, city, "yes", "ok") during an active conversation
    words = [w for w in re.split(r"\s+", user_text.strip()) if w]
    if len(words) <= 3 and len(history) >= 2:
        last_bot = str(history[-1].get("content") or "").lower()
        if any(k in last_bot for k in ("name", "city", "phone", "address", "number", "appointment", "callback", "नाम", "નામ")):
            return True
    return False


def _out_of_scope_reply(lang: str) -> str:
    global _OOS_COUNTER
    _OOS_COUNTER += 1
    idx = _OOS_COUNTER % 3
    if lang == "gu":
        variants = [
            "માફ કરશો, હું માત્ર શાશ્વત જ્વેલ્સની વેબસાઇટ, દાગીના, સોના-હીરાના ભાવ અને શોરૂમ અપોઇન્ટમેન્ટ વિશે જ મદદ કરી શકું છું.",
            "આ વિષય અમારી શાશ્વત જ્વેલ્સની સેવાઓમાં આવતો નથી. તમે રિંગ, સોનાનો ભાવ કે અમારી પોલિસી વિશે પૂછી શકો છો.",
            "હું ફક્ત shashvatjewels.com ના દાગીના, લાઇવ ભાવ અને શોરૂમ મુલાકાત અંગે જ માહિતી આપી શકું છું.",
        ]
        return variants[idx]
    if lang == "hi":
        variants = [
            "माफ कीजिए, मैं केवल शाश्वत ज्वेल्स की वेबसाइट, गहनों, आज के सोने-हीरे के रेट और शोरूम अपॉइंटमेंट में ही मदद कर सकती हूं।",
            "यह सवाल शाश्वत ज्वेल्स से संबंधित नहीं है। आप हमारे डायमंड ज्वेलरी, गोल्ड रेट या रिटर्न पॉलिसी के बारे में पूछ सकते हैं।",
            "मैं सिर्फ shashvatjewels.com के प्रोडक्ट्स, लाइव रेट और शोरूम जानकारी के लिए सहायता कर सकती हूं।",
        ]
        return variants[idx]
    variants = [
        "I can only assist with Shashvat Jewels products, live gold and diamond prices, store policies, and showroom appointments from shashvatjewels.com.",
        "That topic falls outside Shashvat Jewels. Feel free to ask about our lab-grown diamond jewellery, today's gold rates, or booking a Surat showroom visit.",
        "I am dedicated to Shashvat Jewels queries only. Would you like today's gold rate, a ring design price, or our return policy?",
    ]
    return variants[idx]


def _needs_tools(user_text: str) -> bool:
    return bool(
        re.search(
            r"\b(book|appointment|callback|schedule|visit|call\s+me|my\s+name|i\s+am|manager|munjal|jigar|transfer|human|wholesale|bulk|solitaire|loose\s+diamond|vvs|vs1|vs2|if\s+clarity|gia|igi)\b|"
            r"(બુક|અપોઇન્ટમેન્ટ|મળવું|નામ|મુંજલ|જીગર|बुक|अपॉइंटमेंट|नाम|मुंजल|जिगर)",
            user_text,
            flags=re.I,
        )
    )


def _deterministic_db_reply(
    user_text: str,
    rate_bundle: dict[str, Any],
    website_search_res: dict[str, Any],
    detected_lang: str,
    store_info: dict[str, str] | None = None,
) -> str | None:
    low = user_text.lower()
    if rate_bundle.get("calculation"):
        calc = rate_bundle["calculation"]
        amt = int(round(float(calc["estimated_metal_value_inr"])))
        if detected_lang == "gu":
            return f"આજે {calc['weight_grams']} ગ્રામ {calc['purity']} નો ભાવ {amt} રૂપિયા થાય છે, મેકિંગ ચાર્જ અને 3 ટકા જી.એસ.ટી. અલગ રહેશે."
        if detected_lang == "hi":
            return f"आज {calc['weight_grams']} ग्राम {calc['purity']} की कीमत {amt} रुपये है, मेकिंग चार्ज और 3 प्रतिशत जी.एस.टी. अलग रहेगा।"
        return f"Today {calc['weight_grams']}g of {calc['purity']} is ₹{amt} INR, excluding 3% GST and making charges."

    # Pure rate inquiry (no specific jewelry product requested)
    has_rate_word = any(w in low for w in ("gold", "silver", "rate", "price", "bhav", "24k", "22k", "18k", "14k", "સોના", "સોનું", "ચાંદી", "सोने", "सोना", "चांदी"))
    has_item_word = any(w in low for w in ("ring", "earring", "pendant", "necklace", "bracelet", "bangle", "solitaire", "r4", "shv", "વીંટી", "अंगूठी"))
    if has_rate_word and not has_item_word and not (website_search_res.get("matching_products")):
        rates = {r["metal"]: int(round(float(r["rate_per_gram"]))) for r in rate_bundle.get("all_verified_rates", [])}
        if rates:
            if "24" in low:
                amt = rates.get("gold_24k", 0)
                if detected_lang == "gu":
                    return f"આજે 24 કેરેટ સોનાનો ભાવ ₹{amt} પ્રતિ ગ્રામ છે, મેકિંગ ચાર્જ અને 3 ટકા જી.એસ.ટી. અલગ રહેશે."
                if detected_lang == "hi":
                    return f"आज 24 कैरेट सोने का रेट ₹{amt} प्रति ग्राम है, मेकिंग चार्ज और 3 प्रतिशत जी.एस.टी. अलग रहेगा।"
                return f"Today 24K gold is ₹{amt} per gram at Shashvat Jewels, plus making charges and 3% GST."
            if "22" in low:
                amt = rates.get("gold_22k", 0)
                if detected_lang == "gu":
                    return f"આજે 22 કેરેટ સોનાનો ભાવ ₹{amt} પ્રતિ ગ્રામ છે, મેકિંગ ચાર્જ અને 3 ટકા જી.એસ.ટી. અલગ રહેશે."
                if detected_lang == "hi":
                    return f"आज 22 कैरेट सोने का रेट ₹{amt} प्रति ग्राम है, मेकिंग चार्ज और 3 प्रतिशत जी.एस.टी. अलग रहेगा।"
                return f"Today 22K gold is ₹{amt} per gram at Shashvat Jewels, plus making charges and 3% GST."
            if "18" in low:
                amt = rates.get("gold_18k", 0)
                return f"Today 18K gold is ₹{amt} per gram at Shashvat Jewels, plus making charges and 3% GST."
            if "silver" in low or "chandi" in low or "ચાંદી" in low or "चांदी" in low:
                amt = rates.get("silver_999", 0)
                return f"Today fine silver is ₹{amt} per gram at Shashvat Jewels, plus making charges and 3% GST."
            if detected_lang == "gu":
                return f"આજે 24 કેરેટ સોનું ₹{rates.get('gold_24k', 0)}, 22 કેરેટ સોનું ₹{rates.get('gold_22k', 0)}, અને ચાંદી ₹{rates.get('silver_999', 0)} પ્રતિ ગ્રામ છે, મેકિંગ અને 3 ટકા જી.એસ.ટી. અલગ."
            if detected_lang == "hi":
                return f"आज 24 कैरेट सोना ₹{rates.get('gold_24k', 0)}, 22 कैरेट सोना ₹{rates.get('gold_22k', 0)}, और चांदी ₹{rates.get('silver_999', 0)} प्रति ग्राम है, मेकिंग और 3 प्रतिशत जी.एस.टी. अलग।"
            return (
                f"Today's Shashvat Jewels rates are 24K gold ₹{rates.get('gold_24k', 0)} per gram, "
                f"22K gold ₹{rates.get('gold_22k', 0)} per gram, and silver ₹{rates.get('silver_999', 0)} per gram, plus making charges and 3% GST."
            )

    if store_info and any(w in low for w in ("address", "location", "where", "surat", "timing", "open", "hours", "contact", "સરનામું", "સમય", "पता", "समय")):
        return f"Our Surat showroom is at {store_info.get('address')}, open {store_info.get('timings')}."

    prods = website_search_res.get("matching_products") or []
    if prods and any(re.search(r"\b[a-z]{1,4}\d{2,5}", low) or w in low for w in ("price", "cost", "how much", "rate", "કિંમત", "ભાવ", "कीमत", "रेट")):
        p = prods[0]
        if detected_lang == "gu":
            return f"{p['title']} ({p['item_code']}) {p['metal']} માં અંદાજે ₹{p['retail_price_inr']} રૂપિયા છે, મેકિંગ ચાર્જ અને 3 ટકા જી.એસ.ટી. અલગ."
        if detected_lang == "hi":
            return f"{p['title']} ({p['item_code']}) {p['metal']} में लगभग ₹{p['retail_price_inr']} रुपये है, मेकिंग चार्ज और 3 प्रतिशत जी.एस.टी. अलग रहेगा।"
        return f"{p['title']} ({p['item_code']}) in {p['metal']} is approximately ₹{p['retail_price_inr']} INR, plus making charges and 3% GST."

    if any(w in low for w in ("hello", "hi", "hey", "namaste", "kem cho", "नमस्ते")) and len(low.split()) <= 4:
        if detected_lang == "gu":
            return "નમસ્તે! શાશ્વત જ્વેલ્સમાં આપનું સ્વાગત છે. આજે સોના-હીરાના ભાવ કે દાગીના વિશે કેવી રીતે મદદ કરું?"
        if detected_lang == "hi":
            return "नमस्ते! शाश्वत ज्वेल्स में आपका स्वागत है। आज सोने-हीरे के रेट या गहनों के बारे में मैं आपकी क्या मदद करूं?"
        return "Namaste! Welcome to Shashvat Jewels. How can I help you with our jewellery or today's gold rates?"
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
    if language_hint not in ("auto", "", None) and not re.search(r"[\u0900-\u0AFF]", user_text) and len(user_text.split()) <= 2:
        detected_lang = detect_language_code(user_text, stt_lang_hint=language_hint, fallback_lang=language_hint)

    # 1. Instant 0ms thank-you / bye closings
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
    if low_clean in {"धन्यवाद", "शुक्रिया", "dhanyawad", "shukriya"}:
        return {
            "reply": "धन्यवाद! शाश्वत ज्वेल्स में कॉल करने के लिए आपका बहुत-बहुत शुक्रिया।",
            "language": "hi",
            "tools_used": ["instant_fastpath"],
            "action": "CONTINUE",
            "llm_ms": 0,
        }

    # 2. Fast (<1ms) website dataset + rate retrieval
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

    search_query = user_text
    if len(user_text.split()) <= 3 and history:
        prev_users = [m["content"] for m in history[-4:] if m.get("role") == "user"]
        if prev_users:
            search_query = f"{prev_users[-1]} {user_text}"
    website_search_res = website_sync.search_website_database(search_query, limit=3)

    # 3. Strict shashvatjewels.com dataset scope guard (<1ms polite varied deflection)
    if not _is_relevant_to_shashvat(user_text, website_search_res, rate_bundle, history):
        reply_oos = humanize_indian_text(_out_of_scope_reply(detected_lang), detected_lang)
        return {
            "reply": reply_oos,
            "language": detected_lang,
            "tools_used": ["scope_guard"],
            "action": "CONTINUE",
            "llm_ms": int((time.perf_counter() - t0) * 1000),
        }

    use_tools = _needs_tools(user_text)

    # 4. Ultra-fast (<2ms) deterministic answer for exact rates, calculations, SKUs, store info, and greetings
    if not use_tools:
        det_fast = _deterministic_db_reply(
            user_text, rate_bundle, website_search_res, detected_lang, store_info=store_info
        )
        if det_fast:
            det_clean = humanize_indian_text(det_fast, detected_lang)
            return {
                "reply": det_clean,
                "language": detected_lang,
                "tools_used": ["shashvatjewels_db", "fast_dataset_match"],
                "action": "CONTINUE",
                "llm_ms": int((time.perf_counter() - t0) * 1000),
            }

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

    ollama_up = is_ollama_reachable()
    ollama_client = _get_ollama_client()
    ollama_models = [m for m in [_ollama_model_name(), os.environ.get("OLLAMA_FALLBACK_MODEL", "").strip()] if m]
    gemini_client = _get_gemini_client()

    tools_used: list[str] = ["shashvatjewels_db"]
    final_action = "CONTINUE"

    def _flatten_messages(req_messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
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
        # 1. Local Open-Source Small LLM (Ollama)
        if ollama_up:
            for m in ollama_models:
                try:
                    kwargs: dict[str, Any] = {
                        "model": m,
                        "messages": req_messages if use_tools else _flatten_messages(req_messages),
                        "temperature": 0.2,
                        "max_tokens": 110,
                    }
                    if use_tools:
                        kwargs["tools"] = ACTION_TOOLS_SCHEMA
                        kwargs["tool_choice"] = "auto"
                    comp = ollama_client.chat.completions.create(**kwargs)
                    if _valid_completion(comp):
                        tools_used.append(f"ollama:{m}")
                        return comp
                    last_err = RuntimeError(f"Ollama {m} returned empty/degenerate completion")
                except Exception as exc:
                    last_err = exc
                    if use_tools:
                        try:
                            comp = ollama_client.chat.completions.create(
                                model=m,
                                messages=_flatten_messages(req_messages),
                                temperature=0.2,
                                max_tokens=110,
                            )
                            if _valid_completion(comp):
                                tools_used.append(f"ollama:{m}")
                                return comp
                        except Exception as exc2:
                            last_err = exc2

        # 2. Fast deterministic answer before touching Gemini if we already have an exact DB hit and Ollama is down
        if not ollama_up and not use_tools:
            det = _deterministic_db_reply(
                user_text, rate_bundle, website_search_res, detected_lang, store_info=store_info
            )
            if det:
                raise RuntimeError("use_deterministic_fastpath")

        # 3. Rare-case Gemini API Brain Fallback (only if local Ollama failed/offline)
        if gemini_client:
            g_model = _gemini_model_name()
            try:
                kwargs_g: dict[str, Any] = {
                    "model": g_model,
                    "messages": _flatten_messages(req_messages),
                    "temperature": 0.2,
                    "max_tokens": 140,
                }
                if use_tools:
                    kwargs_g["tools"] = ACTION_TOOLS_SCHEMA
                    kwargs_g["tool_choice"] = "auto"
                comp = gemini_client.chat.completions.create(**kwargs_g)
                if _valid_completion(comp):
                    tools_used.append(f"gemini_fallback:{g_model}")
                    return comp
            except Exception as exc:
                last_err = exc

        raise last_err if last_err else RuntimeError("No local Ollama or Gemini API available")

    reply_text = ""
    try:
        for _ in range(2):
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
        if str(exc) != "use_deterministic_fastpath":
            print(f"[llm] fallback after error: {exc}")
        if final_action == "MEETING_OR_CALLBACK_BOOKED":
            reply_text = "Your callback request has been saved. Our team will reach out shortly."
        else:
            reply_text = (
                _deterministic_db_reply(
                    user_text, rate_bundle, website_search_res, detected_lang, store_info=store_info
                )
                or _out_of_scope_reply(detected_lang)
            )

    reply_no_think = re.sub(r"<think>.*?</think>", "", reply_text, flags=re.S)
    reply_clean = re.sub(r"[*_`#]+", "", reply_no_think).strip()
    if _is_degenerate_reply(reply_clean):
        reply_clean = (
            _deterministic_db_reply(
                user_text, rate_bundle, website_search_res, detected_lang, store_info=store_info
            )
            or _out_of_scope_reply(detected_lang)
        )
    reply_lang = detect_language_code(reply_clean, detected_lang)
    reply_clean = humanize_indian_text(reply_clean, reply_lang)
    llm_ms = int((time.perf_counter() - t0) * 1000)

    return {
        "reply": reply_clean,
        "language": reply_lang,
        "tools_used": tools_used,
        "action": final_action,
        "llm_ms": llm_ms,
    }


def _normalize_for_speech(text: str, lang: str) -> str:
    spoken = humanize_indian_text(text, lang)
    if lang == "en":
        spoken = re.sub(r"\b(\d{3})(\d{3})\b", r"\1 \2", spoken)
    return spoken


def _ensure_piper_voice(voice_id: str):
    if voice_id in _PIPER_VOICE_CACHE:
        return _PIPER_VOICE_CACHE[voice_id]

    with _PIPER_LOCK:
        if voice_id in _PIPER_VOICE_CACHE:
            return _PIPER_VOICE_CACHE[voice_id]

        PIPER_MODELS_DIR.mkdir(parents=True, exist_ok=True)
        onnx_path = PIPER_MODELS_DIR / f"{voice_id}.onnx"
        json_path = PIPER_MODELS_DIR / f"{voice_id}.onnx.json"

        if not onnx_path.exists() or not json_path.exists():
            locale, speaker, quality = voice_id.split("-", 2)
            lang_family = locale.split("_", 1)[0]
            base_hf = f"https://huggingface.co/rhasspy/piper-voices/resolve/main/{lang_family}/{locale}/{speaker}/{quality}"
            print(f"[tts] Downloading open-source Piper voice '{voice_id}'...")
            with httpx.Client(timeout=90.0, follow_redirects=True) as client:
                if not json_path.exists():
                    rj = client.get(f"{base_hf}/{voice_id}.onnx.json")
                    rj.raise_for_status()
                    json_path.write_bytes(rj.content)
                if not onnx_path.exists():
                    ro = client.get(f"{base_hf}/{voice_id}.onnx")
                    ro.raise_for_status()
                    onnx_path.write_bytes(ro.content)

        from piper import PiperVoice

        voice = PiperVoice.load(str(onnx_path))
        _PIPER_VOICE_CACHE[voice_id] = voice
        return voice


def _wav_bytes_to_mp3(wav_bytes: bytes) -> bytes:
    in_buf = io.BytesIO(wav_bytes)
    out_buf = io.BytesIO()
    with av.open(in_buf, format="wav") as in_c, av.open(out_buf, mode="w", format="mp3") as out_c:
        in_stream = in_c.streams.audio[0]
        out_stream = out_c.add_stream("libmp3lame", rate=24000)
        resampler = av.AudioResampler(format="s16", layout="mono", rate=24000)
        for frame in in_c.decode(in_stream):
            for rf in resampler.resample(frame):
                for pkt in out_stream.encode(rf):
                    out_c.mux(pkt)
        for rf in resampler.resample(None):
            for pkt in out_stream.encode(rf):
                out_c.mux(pkt)
        for pkt in out_stream.encode(None):
            out_c.mux(pkt)
    return out_buf.getvalue()


def _audio_bytes_to_pcm8k(audio_bytes: bytes, src_format: str) -> bytes:
    in_buf = io.BytesIO(audio_bytes)
    out = bytearray()
    with av.open(in_buf, format=src_format) as in_c:
        in_stream = in_c.streams.audio[0]
        resampler = av.AudioResampler(format="s16", layout="mono", rate=8000)
        for frame in in_c.decode(in_stream):
            for rf in resampler.resample(frame):
                out.extend(bytes(rf.planes[0]))
    return bytes(out)


def _synthesize_piper_wav_sync(text: str, lang_norm: str, gender: str) -> bytes:
    key = ("hi" if lang_norm in ("hi", "hinglish") else "en", gender)
    voice_id = PIPER_VOICES.get(key, PIPER_VOICES[("en", "female")])
    voice = _ensure_piper_voice(voice_id)
    import wave

    wav_io = io.BytesIO()
    with wave.open(wav_io, "wb") as wf:
        voice.synthesize_wav(text, wf)
    return wav_io.getvalue()


async def _synthesize_edge_mp3(text: str, lang_norm: str, gender: str) -> bytes:
    cfg = EDGE_VOICES.get(gender, EDGE_VOICES["female"])
    spoken = _normalize_for_speech(text, lang_norm)
    connector = aiohttp.TCPConnector(family=socket.AF_INET)
    comm = edge_tts.Communicate(
        spoken, cfg["voice"], rate=cfg["rate"], pitch=cfg["pitch"], connector=connector
    )
    parts: list[bytes] = []
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            parts.append(chunk["data"])
    return b"".join(parts)


async def synthesize_pcm8k_for_exotel(text: str, lang: str, voice_style: str = "female") -> bytes:
    lang_norm = detect_language_code(text, lang)
    gender = "male" if voice_style in ("male", "shubh") else "female"
    spoken = _normalize_for_speech(text, lang_norm)
    if lang_norm != "gu":
        try:
            wav_bytes = await asyncio.to_thread(_synthesize_piper_wav_sync, spoken, lang_norm, gender)
            return await asyncio.to_thread(_audio_bytes_to_pcm8k, wav_bytes, "wav")
        except Exception as exc:
            print(f"[tts] Piper 8kHz fallback to Edge-TTS: {exc}")
    mp3_bytes = await _synthesize_edge_mp3(text, lang_norm, gender)
    return await asyncio.to_thread(_audio_bytes_to_pcm8k, mp3_bytes, "mp3")


async def produce_tts_to_queue(
    queue: asyncio.Queue[bytes | None],
    text: str,
    language: str,
    tts_mode: str = "auto",
    voice_style: str = "female",
    cache_path: Path | None = None,
    on_complete: Any = None,
) -> None:
    collected: list[bytes] = []
    lang_norm = detect_language_code(text, language)
    gender = "male" if voice_style in ("male", "shubh") else "female"
    spoken = _normalize_for_speech(text, lang_norm)
    cache_key = (tts_mode, f"{lang_norm}:{gender}", spoken)

    try:
        if cache_key in _TTS_CHUNK_CACHE:
            data = _TTS_CHUNK_CACHE[cache_key]
            collected.append(data)
            await queue.put(data)
            return

        use_piper = tts_mode in ("auto", "piper") and lang_norm != "gu"
        if use_piper:
            try:
                wav_bytes = await asyncio.to_thread(_synthesize_piper_wav_sync, spoken, lang_norm, gender)
                mp3_bytes = await asyncio.to_thread(_wav_bytes_to_mp3, wav_bytes)
                if mp3_bytes:
                    collected.append(mp3_bytes)
                    await queue.put(mp3_bytes)
                    if len(_TTS_CHUNK_CACHE) >= 128:
                        _TTS_CHUNK_CACHE.pop(next(iter(_TTS_CHUNK_CACHE)))
                    _TTS_CHUNK_CACHE[cache_key] = mp3_bytes
                    return
            except Exception as exc:
                print(f"[tts] Piper -> Edge-TTS fallback: {exc}")

        cfg = EDGE_VOICES.get(gender, EDGE_VOICES["female"])
        connector = aiohttp.TCPConnector(family=socket.AF_INET)
        comm = edge_tts.Communicate(
            spoken, cfg["voice"], rate=cfg["rate"], pitch=cfg["pitch"], connector=connector
        )
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                data = chunk["data"]
                collected.append(data)
                await queue.put(data)
        if collected:
            if len(_TTS_CHUNK_CACHE) >= 128:
                _TTS_CHUNK_CACHE.pop(next(iter(_TTS_CHUNK_CACHE)))
            _TTS_CHUNK_CACHE[cache_key] = b"".join(collected)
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
    tts_mode: str = "auto",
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
