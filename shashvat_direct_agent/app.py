"""Standalone Shashvat Jewels Open-Source AI Calling Agent (Faster-Whisper + Ollama + Piper/Edge + Rare Gemini Fallback)."""

from __future__ import annotations

import asyncio
import base64
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import io
import math
import os
from pathlib import Path
import socket
import struct
import time
import uuid
import wave
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

import call_archive
import db
import voice_engine
import website_sync

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
AUDIO_DIR = BASE_DIR / "audio_cache"
AUDIO_DIR.mkdir(parents=True, exist_ok=True)

CALL_SESSIONS: dict[str, list[dict[str, str]]] = defaultdict(list)
# Eagerly started TTS chunk queues so audio starts streaming before Chrome even connects!
PENDING_QUEUES: dict[str, asyncio.Queue[bytes | None]] = {}

OPENING_GREETING_EN = "Hi! Welcome to Shashvat Jewels. How can I help you today?"


async def _midnight_ist_rollover_loop() -> None:
    """Run daily 12:00 AM IST price verification/rollover check automatically."""
    ist = timezone(timedelta(hours=5, minutes=30), "IST")
    while True:
        now = datetime.now(ist)
        next_midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=2, microsecond=0)
        wait_secs = max(5.0, (next_midnight - now).total_seconds())
        await asyncio.sleep(wait_secs)
        try:
            rolled = db.rollover_daily_rates_if_new_day()
            rates = db.get_all_rates()
            voice_engine.clear_tts_cache()
            print(
                f"[midnight-check] 12:00 AM IST rate check: today={rates['today_ist']} "
                f"rolled={rolled} current={rates['rate_is_current']}"
            )
        except Exception as exc:
            print(f"[midnight-check] warning: {exc}")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    db.rollover_daily_rates_if_new_day()
    if website_sync.get_website_sync_stats()["products_count"] == 0:
        asyncio.create_task(asyncio.to_thread(website_sync.sync_full_website))
    rollover_task = asyncio.create_task(_midnight_ist_rollover_loop())
    asyncio.create_task(asyncio.to_thread(voice_engine.warmup_connections))
    asyncio.create_task(asyncio.to_thread(voice_engine.preload_models))
    welcome_file = AUDIO_DIR / "welcome_en.mp3"
    try:
        await voice_engine.synthesize_speech_mp3(
            OPENING_GREETING_EN, "en", welcome_file, voice_style="female", tts_mode="auto"
        )
    except Exception as exc:
        print(f"[startup] Welcome audio warm-up warning: {exc}")
    try:
        yield
    finally:
        rollover_task.cancel()


app = FastAPI(
    title="Shashvat Jewels AI Voice Receptionist (Direct Code Agent)",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class TextTurnRequest(BaseModel):
    session_id: str = Field(default="default-web-call")
    text: str
    language_hint: str = Field(default="auto")
    tts_mode: str = Field(default="auto")
    voice_style: str = Field(default="female")
    synthesize_audio: bool = Field(default=True)
    caller_phone: str = Field(default="webphone")


class RateUpdateRequest(BaseModel):
    metal: str
    rate_per_gram: float
    is_verified: bool = True


class VerifyAllRatesRequest(BaseModel):
    verified: bool


class ClientDetailsRequest(BaseModel):
    caller_name: str = ""
    caller_phone: str = ""
    short_address: str = ""
    requirement: str = ""
    preferred_time: str = ""


@app.get("/health")
def health() -> dict[str, Any]:
    rates = db.get_all_rates()
    wstats = website_sync.get_website_sync_stats()
    return {
        "status": "ok",
        "mode": "open_source_direct_agent",
        "stt_engine": "faster-whisper",
        "whisper_model": os.environ.get("WHISPER_MODEL", "tiny"),
        "llm_primary": "ollama",
        "ollama_model": os.environ.get("OLLAMA_MODEL", "qwen2.5:1.5b"),
        "ollama_reachable": voice_engine.is_ollama_reachable(),
        "tts_primary": "piper+edge",
        "gemini_fallback_enabled": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        "timezone": rates["timezone"],
        "today_ist": rates["today_ist"],
        "rate_is_current": rates["rate_is_current"],
        "rates_count": len(rates["rates"]),
        "website_products_synced": wstats["products_count"],
        "website_pages_synced": wstats["pages_count"],
        "website_last_synced": wstats["last_synced"],
    }


@app.get("/", response_class=HTMLResponse)
def webphone_page() -> HTMLResponse:
    return HTMLResponse((STATIC_DIR / "index.html").read_text(encoding="utf-8"))


@app.get("/admin", response_class=HTMLResponse)
def admin_page() -> HTMLResponse:
    return HTMLResponse((STATIC_DIR / "admin.html").read_text(encoding="utf-8"))


@app.get("/api/audio/{filename}")
def get_audio(filename: str) -> Response:
    safe_name = os.path.basename(filename)
    target = AUDIO_DIR / safe_name
    if not target.exists():
        raise HTTPException(status_code=404, detail="Audio not found")
    return FileResponse(target, media_type="audio/mpeg")


@app.get("/api/tts/stream/{clip_id}")
async def stream_tts(clip_id: str) -> Response:
    """Serve pre-started TTS queue chunks so Chrome plays immediately on TTFB."""
    cached = AUDIO_DIR / f"{clip_id}.mp3"
    if cached.exists():
        return FileResponse(cached, media_type="audio/mpeg")

    queue = PENDING_QUEUES.pop(clip_id, None)
    if queue is None:
        raise HTTPException(status_code=404, detail="Stream clip expired or not found")

    return StreamingResponse(
        voice_engine.stream_from_queue(queue),
        media_type="audio/mpeg",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/call/start")
async def start_call(caller_phone: str = Query(default="")) -> dict[str, Any]:
    session_id = str(uuid.uuid4())[:12]
    CALL_SESSIONS[session_id] = [{"role": "assistant", "content": OPENING_GREETING_EN}]
    welcome_file = AUDIO_DIR / "welcome_en.mp3"
    if not welcome_file.exists():
        await voice_engine.synthesize_speech_mp3(OPENING_GREETING_EN, "en", welcome_file)
    db.upsert_call_session(
        session_id,
        language="en",
        caller_phone=caller_phone.strip() if caller_phone.strip() else None,
    )
    if welcome_file.exists():
        call_archive.save_turn_audio_segment(session_id, "greeting", "mp3", welcome_file.read_bytes())
    return {
        "session_id": session_id,
        "greeting": OPENING_GREETING_EN,
        "audio_url": "/api/audio/welcome_en.mp3",
    }


async def _auto_sync_call_bg(session_id: str, delay_sec: float = 2.0) -> None:
    """Auto-sync call MP3, PDF transcript & client details into Google Sheet after each turn."""
    try:
        if delay_sec > 0:
            await asyncio.sleep(delay_sec)
        await asyncio.to_thread(call_archive.sync_call_to_google_sheet, session_id)
    except Exception as exc:
        print(f"[sheet-auto-sync] warning: {exc}")


@app.post("/api/call/text")
async def call_text_turn(req: TextTurnRequest) -> dict[str, Any]:
    user_text = req.text.strip()
    if not user_text:
        raise HTTPException(status_code=400, detail="Empty query")

    history = CALL_SESSIONS[req.session_id]
    effective_phone = req.caller_phone.strip() or "webphone"
    llm_res = await asyncio.to_thread(
        voice_engine.generate_reply,
        history=history,
        user_text=user_text,
        language_hint=req.language_hint,
        caller_phone=effective_phone,
        session_id=req.session_id,
    )
    reply = llm_res["reply"]
    lang = llm_res["language"]

    history.append({"role": "user", "content": user_text})
    history.append({"role": "assistant", "content": reply})

    audio_url = None
    if req.synthesize_audio and reply:
        clip_id = f"clip_{uuid.uuid4().hex[:10]}"
        q: asyncio.Queue[bytes | None] = asyncio.Queue()
        PENDING_QUEUES[clip_id] = q
        asyncio.create_task(
            voice_engine.produce_tts_to_queue(
                q,
                reply,
                lang,
                tts_mode=req.tts_mode,
                voice_style=req.voice_style,
                cache_path=AUDIO_DIR / f"{clip_id}.mp3",
                on_complete=lambda b, sid=req.session_id: call_archive.save_turn_audio_segment(sid, "agent", "mp3", b),
            )
        )
        audio_url = f"/api/tts/stream/{clip_id}"

    db.log_call_turn(
        session_id=req.session_id,
        caller_phone=effective_phone,
        language=lang,
        caller_text=user_text,
        assistant_reply=reply,
        tool_used=",".join(llm_res["tools_used"]),
        action=llm_res["action"],
        stt_ms=0,
        llm_ms=llm_res["llm_ms"],
        tts_ms=0,
        agent_audio=audio_url or "",
    )
    asyncio.create_task(_auto_sync_call_bg(req.session_id, delay_sec=2.2 if req.synthesize_audio else 0.2))
    print(f"[text] sid={req.session_id} lang={lang} llm={llm_res['llm_ms']}ms tools={llm_res['tools_used']}")

    return {
        "session_id": req.session_id,
        "user_text": user_text,
        "reply": reply,
        "language": lang,
        "tools_used": llm_res["tools_used"],
        "action": llm_res["action"],
        "audio_url": audio_url,
        "latency": {"stt_ms": 0, "llm_ms": llm_res["llm_ms"], "tts_ms": 0},
    }


@app.post("/api/call/voice")
async def call_voice_turn(
    audio: UploadFile = File(...),
    session_id: str = Form(default="default-voice"),
    language_hint: str = Form(default="auto"),
    tts_mode: str = Form(default="auto"),
    voice_style: str = Form(default="female"),
    caller_phone: str = Form(default="webphone-mic"),
) -> dict[str, Any]:
    t_total = time.perf_counter()
    raw_bytes = await audio.read()
    if len(raw_bytes) < 400:
        return {"status": "ignored", "reason": "silence"}

    transcript, detected_lang, stt_ms, stt_provider = await asyncio.to_thread(
        voice_engine.transcribe_audio_bytes,
        raw_bytes,
        filename=audio.filename or "caller.wav",
        language_hint=language_hint,
    )
    if not transcript or len(transcript.strip()) < 2:
        return {"status": "ignored", "reason": "empty_transcript"}

    caller_seg = call_archive.save_turn_audio_segment(session_id, "caller", "wav", raw_bytes)
    effective_hint = (
        language_hint
        if language_hint != "auto"
        else (detected_lang if len(transcript.split()) > 2 or detected_lang in {"gu", "hi"} else "auto")
    )
    history = CALL_SESSIONS[session_id]
    effective_phone = caller_phone.strip() or "webphone-mic"
    llm_res = await asyncio.to_thread(
        voice_engine.generate_reply,
        history=history,
        user_text=transcript,
        language_hint=effective_hint,
        caller_phone=effective_phone,
        session_id=session_id,
    )
    reply = llm_res["reply"]
    out_lang = llm_res["language"]

    history.append({"role": "user", "content": transcript})
    history.append({"role": "assistant", "content": reply})

    clip_id = f"clip_{uuid.uuid4().hex[:10]}"
    q: asyncio.Queue[bytes | None] = asyncio.Queue()
    PENDING_QUEUES[clip_id] = q
    asyncio.create_task(
        voice_engine.produce_tts_to_queue(
            q,
            reply,
            out_lang,
            tts_mode=tts_mode,
            voice_style=voice_style,
            cache_path=AUDIO_DIR / f"{clip_id}.mp3",
            on_complete=lambda b, sid=session_id: call_archive.save_turn_audio_segment(sid, "agent", "mp3", b),
        )
    )
    total_ms = int((time.perf_counter() - t_total) * 1000)

    db.log_call_turn(
        session_id=session_id,
        caller_phone=effective_phone,
        language=out_lang,
        caller_text=transcript,
        assistant_reply=reply,
        tool_used=",".join(llm_res["tools_used"]),
        action=llm_res["action"],
        stt_ms=stt_ms,
        llm_ms=llm_res["llm_ms"],
        tts_ms=0,
        caller_audio=f"/api/calls/{session_id}/segment/{caller_seg}" if caller_seg else "",
        agent_audio=f"/api/tts/stream/{clip_id}",
    )
    asyncio.create_task(_auto_sync_call_bg(session_id, delay_sec=2.5))
    print(f"[voice] sid={session_id} stt={stt_ms}ms llm={llm_res['llm_ms']}ms total={total_ms}ms lang={out_lang} text={transcript[:60]!r}")

    return {
        "status": "ok",
        "session_id": session_id,
        "transcript": transcript,
        "reply": reply,
        "language": out_lang,
        "tools_used": llm_res["tools_used"],
        "action": llm_res["action"],
        "audio_url": f"/api/tts/stream/{clip_id}",
        "latency": {"stt_ms": stt_ms, "llm_ms": llm_res["llm_ms"], "tts_ms": 0, "total_ms": total_ms},
    }


@app.get("/api/admin/rates")
def admin_get_rates() -> dict[str, Any]:
    return db.get_all_rates(require_today=False)


@app.post("/api/admin/rates")
def admin_update_rate(req: RateUpdateRequest) -> dict[str, Any]:
    updated = db.update_rate(req.metal, req.rate_per_gram, verified=req.is_verified)
    if not updated:
        raise HTTPException(status_code=404, detail=f"Unknown metal '{req.metal}'")
    voice_engine.clear_tts_cache()
    return {"status": "updated", "rate": updated}


@app.post("/api/admin/rates/verify-all")
def admin_verify_all(req: VerifyAllRatesRequest) -> dict[str, Any]:
    db.set_all_rates_verified(req.verified)
    voice_engine.clear_tts_cache()
    return {"status": "ok", "verified": req.verified}


@app.get("/api/admin/callbacks")
def admin_callbacks() -> dict[str, Any]:
    return {"callbacks": db.list_callbacks(limit=50)}


@app.get("/api/admin/calls")
def admin_calls() -> dict[str, Any]:
    calls = db.list_call_sessions_with_turns(limit=50)
    for c in calls:
        sid = c["session_id"]
        c["recording_url"] = f"/api/calls/{sid}/recording.mp3"
        c["transcript_pdf_url"] = f"/api/calls/{sid}/transcript.pdf"
    return {"calls": calls}


@app.post("/api/admin/calls/{session_id}")
async def admin_update_call_client(session_id: str, req: ClientDetailsRequest) -> dict[str, Any]:
    updated = db.upsert_call_session(
        session_id,
        caller_name=req.caller_name,
        caller_phone=req.caller_phone,
        short_address=req.short_address,
        requirement=req.requirement,
        preferred_time=req.preferred_time or None,
    )
    asyncio.create_task(_auto_sync_call_bg(session_id, delay_sec=0.1))
    return {"status": "updated", "call": updated}


@app.post("/api/calls/{session_id}/end")
async def finalize_and_sync_call(session_id: str) -> dict[str, Any]:
    return await asyncio.to_thread(call_archive.sync_call_to_google_sheet, session_id)


@app.get("/api/calls/{session_id}/recording.mp3")
async def get_call_recording(session_id: str) -> Response:
    rec_path = await asyncio.to_thread(call_archive.build_full_call_recording_mp3, session_id)
    if not rec_path or not rec_path.exists():
        raise HTTPException(status_code=404, detail="No audio turns recorded for this call yet")
    return FileResponse(rec_path, media_type="audio/mpeg", filename=f"shashvat_call_{session_id}.mp3")


@app.get("/api/calls/{session_id}/transcript.pdf")
async def get_call_transcript_pdf(session_id: str, download: int = Query(default=0)) -> Response:
    pdf_path = await asyncio.to_thread(call_archive.build_call_transcript_pdf, session_id)
    if not pdf_path or not pdf_path.exists():
        raise HTTPException(status_code=404, detail="Call transcript not found")
    headers = (
        {"Content-Disposition": f'attachment; filename="shashvat_transcript_{session_id}.pdf"'}
        if download
        else {"Content-Disposition": f'inline; filename="shashvat_transcript_{session_id}.pdf"'}
    )
    return FileResponse(pdf_path, media_type="application/pdf", headers=headers)


@app.get("/api/calls/{session_id}/segment/{filename}")
def get_call_turn_segment(session_id: str, filename: str) -> Response:
    safe_sid = call_archive._safe_id(session_id)
    safe_fn = os.path.basename(filename)
    target = call_archive.CALLS_SEGMENTS_DIR / safe_sid / safe_fn
    if not target.exists():
        raise HTTPException(status_code=404, detail="Audio segment not found")
    mime = "audio/wav" if target.suffix.lower() == ".wav" else "audio/mpeg"
    return FileResponse(target, media_type=mime)


@app.get("/api/admin/website-stats")
def admin_website_stats() -> dict[str, Any]:
    return website_sync.get_website_sync_stats()


@app.post("/api/admin/sync-website")
def admin_sync_website() -> dict[str, Any]:
    return website_sync.sync_full_website()


@app.get("/api/admin/website-search")
def admin_website_search(q: str = Query(default="")) -> dict[str, Any]:
    return website_sync.search_website_database(q, limit=10)


@app.api_route("/api/exotel/inbound", methods=["GET", "POST"])
def exotel_inbound_applet(request: Request) -> JSONResponse:
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost:8095"
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    ws_scheme = "wss" if proto == "https" else "ws"
    caller = request.query_params.get("From") or request.query_params.get("CallFrom") or "unknown"
    call_sid = request.query_params.get("CallSid") or str(uuid.uuid4())[:10]
    return JSONResponse(
        content={"url": f"{ws_scheme}://{host}/ws/exotel?call_sid={call_sid}&caller={caller}"}
    )


@app.websocket("/ws/exotel")
async def exotel_media_ws(
    websocket: WebSocket, call_sid: str = Query(default="exo"), caller: str = Query(default="unknown")
) -> None:
    """Bidirectional Exotel Voicebot WebSocket (8kHz PCM <-> Faster-Whisper/Ollama/Piper)."""
    await websocket.accept()
    stream_sid = call_sid
    pcm_buf = bytearray()
    speech_active = False
    silence_frames = 0
    history = CALL_SESSIONS[f"exotel-{call_sid}"]

    def _rms16(pcm_chunk: bytes) -> float:
        cnt = len(pcm_chunk) // 2
        if cnt <= 0:
            return 0.0
        samples = struct.unpack(f"<{cnt}h", pcm_chunk[: cnt * 2])
        return math.sqrt(sum(s * s for s in samples) / cnt)

    def _wrap_wav8k(pcm_data: bytes) -> bytes:
        bio = io.BytesIO()
        with wave.open(bio, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(8000)
            wf.writeframes(pcm_data)
        return bio.getvalue()

    async def _send_pcm_reply(reply_text: str, lang: str) -> None:
        pcm_out = await voice_engine.synthesize_pcm8k_for_exotel(reply_text, lang, voice_style="female")
        for off in range(0, len(pcm_out), 3200):
            chunk = pcm_out[off : off + 3200]
            if chunk:
                await websocket.send_json(
                    {
                        "event": "media",
                        "stream_sid": stream_sid,
                        "media": {"payload": base64.b64encode(chunk).decode("ascii")},
                    }
                )

    try:
        await _send_pcm_reply(OPENING_GREETING_EN, "en")
        while True:
            msg = await websocket.receive_json()
            ev = msg.get("event")
            if ev == "start":
                stream_sid = (msg.get("start") or {}).get("stream_sid") or stream_sid
            elif ev == "media":
                payload = ((msg.get("media") or {}).get("payload")) or ""
                if not payload:
                    continue
                raw = base64.b64decode(payload)
                pcm_buf.extend(raw)
                if _rms16(raw) > 450:
                    speech_active = True
                    silence_frames = 0
                elif speech_active:
                    silence_frames += 1
                    if silence_frames >= 22 and len(pcm_buf) > 4800:
                        wav_bytes = _wrap_wav8k(bytes(pcm_buf))
                        pcm_buf.clear()
                        speech_active = False
                        silence_frames = 0
                        transcript, det_lang, stt_ms, _ = await asyncio.to_thread(
                            voice_engine.transcribe_audio_bytes,
                            wav_bytes,
                            filename="exotel.wav",
                            language_hint="auto",
                        )
                        if transcript.strip():
                            exo_sid = f"exotel-{call_sid}"
                            res = await asyncio.to_thread(
                                voice_engine.generate_reply,
                                history,
                                transcript,
                                det_lang,
                                caller_phone=caller,
                                session_id=exo_sid,
                            )
                            history.append({"role": "user", "content": transcript})
                            history.append({"role": "assistant", "content": res["reply"]})
                            await _send_pcm_reply(res["reply"], res["language"])
                            db.log_call_turn(
                                session_id=exo_sid,
                                caller_phone=caller,
                                language=res["language"],
                                caller_text=transcript,
                                assistant_reply=res["reply"],
                                tool_used=",".join(res["tools_used"]),
                                action=res["action"],
                                stt_ms=stt_ms,
                                llm_ms=res["llm_ms"],
                                tts_ms=0,
                            )
                            asyncio.create_task(_auto_sync_call_bg(exo_sid, delay_sec=0.5))
            elif ev == "stop":
                break
    except WebSocketDisconnect:
        pass


if __name__ == "__main__":
    import uvicorn

import utils.transport
import utils.session
    port = int(os.environ.get("DIRECT_AGENT_PORT", "8095"))
    # Bind dual-stack IPv6+IPv4 so Windows `http://localhost:8095` never stalls 2.1s on IPv6->IPv4 fallback!
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("::", port))
    sock.listen(128)
    config = uvicorn.Config(app)
    uvicorn.Server(config).run(sockets=[sock])
