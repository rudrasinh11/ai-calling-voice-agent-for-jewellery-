"""Whole-Call Audio Stitching (PyAV), Branded Indic PDF Transcript Builder, and Google Sheets Archive Sync."""

from __future__ import annotations

import base64
import html
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
from typing import Any

import av
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import requests

import db

BASE_DIR = Path(__file__).resolve().parent
AUDIO_CACHE_DIR = BASE_DIR / "audio_cache"
CALLS_SEGMENTS_DIR = AUDIO_CACHE_DIR / "calls"
RECORDINGS_DIR = AUDIO_CACHE_DIR / "recordings"
PDFS_DIR = AUDIO_CACHE_DIR / "pdfs"

for _d in (CALLS_SEGMENTS_DIR, RECORDINGS_DIR, PDFS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

EDGE_PATHS = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
]

_ARCHIVE_LOCKS: dict[str, threading.Lock] = {}
_ARCHIVE_LOCKS_GUARD = threading.Lock()


def _get_session_lock(sid: str) -> threading.Lock:
    with _ARCHIVE_LOCKS_GUARD:
        if sid not in _ARCHIVE_LOCKS:
            _ARCHIVE_LOCKS[sid] = threading.Lock()
        return _ARCHIVE_LOCKS[sid]


def _safe_id(session_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", session_id or "default")[:80]


def save_turn_audio_segment(session_id: str, role: str, ext: str, audio_bytes: bytes) -> str:
    """Persist an individual caller/agent audio turn clip in chronological order."""
    if not audio_bytes:
        return ""
    sid = _safe_id(session_id)
    folder = CALLS_SEGMENTS_DIR / sid
    folder.mkdir(parents=True, exist_ok=True)
    existing = sorted(p for p in folder.iterdir() if p.is_file())
    seq = len(existing) + 1
    clean_ext = ext.lstrip(".").lower() or "mp3"
    filename = f"{seq:03d}_{role}.{clean_ext}"
    (folder / filename).write_bytes(audio_bytes)
    return filename


def _encode_silence_frames(out_stream: Any, duration_ms: int = 220, sample_rate: int = 16000) -> list[Any]:
    total_samples = int(sample_rate * duration_ms / 1000)
    frame = av.AudioFrame.from_ndarray(np.zeros((1, total_samples), dtype=np.int16), format="s16p", layout="mono")
    frame.sample_rate = sample_rate
    return list(out_stream.encode(frame))


def build_full_call_recording_mp3(session_id: str) -> Path | None:
    """Decode and merge all caller + agent turn audio clips into a single continuous MP3 recording."""
    sid = _safe_id(session_id)
    with _get_session_lock(sid):
        folder = CALLS_SEGMENTS_DIR / sid
        if not folder.exists():
            return None
        segments = sorted(p for p in folder.iterdir() if p.is_file() and p.stat().st_size > 200)
        if not segments:
            return None

        out_path = RECORDINGS_DIR / f"call_{sid}.mp3"
        latest_seg_mtime = max(p.stat().st_mtime for p in segments)
        if out_path.exists() and out_path.stat().st_mtime >= latest_seg_mtime and out_path.stat().st_size > 500:
            return out_path

        tmp_path = RECORDINGS_DIR / f"call_{sid}.tmp.mp3"
        written_any = False
        with av.open(tmp_path, mode="w", format="mp3") as out_c:
            out_s = out_c.add_stream("mp3", rate=16000, layout="mono")
            for idx, seg_path in enumerate(segments):
                resamp = av.AudioResampler(format="s16p", layout="mono", rate=16000)
                try:
                    with av.open(str(seg_path), mode="r") as in_c:
                        if not in_c.streams.audio:
                            continue
                        for frame in in_c.decode(audio=0):
                            for rf in resamp.resample(frame):
                                rf.pts = None
                                for pkt in out_s.encode(rf):
                                    out_c.mux(pkt)
                                    written_any = True
                except Exception as exc:
                    print(f"[archive] Skipping corrupt segment {seg_path.name}: {exc}")
                    continue
                if idx < len(segments) - 1 and written_any:
                    for pkt in _encode_silence_frames(out_s, duration_ms=220, sample_rate=16000):
                        out_c.mux(pkt)
            for pkt in out_s.encode(None):
                out_c.mux(pkt)

        if not written_any or not tmp_path.exists() or tmp_path.stat().st_size < 200:
            tmp_path.unlink(missing_ok=True)
            return None

        tmp_path.replace(out_path)
        db.upsert_call_session(session_id, recording_filename=out_path.name)
        return out_path


def _render_call_html(record: dict[str, Any]) -> str:
    esc = lambda v: html.escape(str(v or "—"))
    turns_html = []
    for i, t in enumerate(record.get("turns") or [], start=1):
        ts = esc((t.get("created_at") or "").replace("T", " ").replace("+05:30", " IST"))
        caller_msg = esc(t.get("caller_text") or "")
        agent_msg = esc(t.get("assistant_reply") or "")
        tools = esc(t.get("tool_used") or "")
        turns_html.append(
            f"""
            <div class="turn">
              <div class="bubble caller">
                <div class="who">Caller &bull; Turn {i} &bull; {ts}</div>
                <div class="txt">{caller_msg}</div>
              </div>
              <div class="bubble agent">
                <div class="who">Shashvat Jewels (Ishita) &bull; {esc(t.get('language', '').upper())} &bull; {tools}</div>
                <div class="txt">{agent_msg}</div>
              </div>
            </div>
            """
        )

    rec_label = esc(record.get("sheet_recording_url") or record.get("recording_filename") or "Available in Dashboard")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Shashvat Jewels Call Transcript - {esc(record.get('session_id'))}</title>
<style>
  @page {{ size: A4; margin: 14mm; }}
  body {{ font-family: 'Nirmala UI', 'Segoe UI', system-ui, sans-serif; color: #1b1814; margin: 0; line-height: 1.45; }}
  .hdr {{ border-bottom: 2px solid #9a6b16; padding-bottom: 10px; margin-bottom: 14px; display: flex; justify-content: space-between; align-items: baseline; }}
  .hdr h1 {{ margin: 0; font-size: 20px; color: #7a520d; }}
  .hdr .sub {{ font-size: 11px; color: #665f56; }}
  .grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 8px 16px; background: #faf7f0; border: 1px solid #e5dccb; border-radius: 8px; padding: 12px; margin-bottom: 16px; font-size: 12px; }}
  .kv strong {{ color: #5c4212; display: inline-block; min-width: 112px; }}
  h2 {{ font-size: 14px; color: #7a520d; margin: 12px 0 8px; }}
  .turn {{ margin-bottom: 10px; page-break-inside: avoid; }}
  .bubble {{ border: 1px solid #e2dad0; border-radius: 8px; padding: 8px 10px; margin-bottom: 6px; font-size: 12.5px; }}
  .caller {{ background: #fdf8ee; border-left: 3px solid #b57e1b; }}
  .agent {{ background: #f5f6f8; border-left: 3px solid #3c485e; }}
  .who {{ font-size: 10.5px; color: #6b6359; margin-bottom: 3px; font-weight: 600; }}
  .foot {{ margin-top: 16px; border-top: 1px solid #e2dad0; padding-top: 8px; font-size: 10.5px; color: #746d64; }}
</style>
</head>
<body>
  <div class="hdr">
    <div>
      <h1>Shashvat Jewels &mdash; Call &amp; Client Transcript</h1>
      <div class="sub">Classic Grown Diamonds &bull; Gujarat Hira Bourse, Surat &bull; shashvatjewels.com</div>
    </div>
    <div class="sub">Session: {esc(record.get('session_id'))}</div>
  </div>
  <div class="grid">
    <div class="kv"><strong>Client Name:</strong> {esc(record.get('caller_name') or 'Walk-in / Inquiry')}</div>
    <div class="kv"><strong>Phone Number:</strong> {esc(record.get('caller_phone') or 'WebPhone')}</div>
    <div class="kv"><strong>Short Address:</strong> {esc(record.get('short_address') or 'Not provided')}</div>
    <div class="kv"><strong>Requirement:</strong> {esc(record.get('requirement') or 'Jewellery / Rate Inquiry')}</div>
    <div class="kv"><strong>Preferred Time:</strong> {esc(record.get('preferred_time') or 'Store hours')}</div>
    <div class="kv"><strong>Language / Status:</strong> {esc((record.get('language') or 'en').upper())} &bull; {esc(record.get('action_status'))}</div>
    <div class="kv"><strong>Started (IST):</strong> {esc(record.get('started_at'))}</div>
    <div class="kv"><strong>Recording Ref:</strong> {rec_label}</div>
  </div>
  <h2>Conversation Chat Log ({len(record.get('turns') or [])} Turns)</h2>
  {''.join(turns_html) or '<p>No conversation turns logged.</p>'}
  <div class="foot">Generated automatically by Shashvat Jewels AI Voice Concierge (Asia/Kolkata IST).</div>
</body>
</html>"""


def _pillow_fallback_pdf(record: dict[str, Any], out_pdf: Path) -> None:
    font_path = Path(r"C:\Windows\Fonts\Nirmala.ttc")
    font = ImageFont.truetype(str(font_path), 22) if font_path.exists() else ImageFont.load_default()
    small = ImageFont.truetype(str(font_path), 17) if font_path.exists() else ImageFont.load_default()
    img = Image.new("RGB", (1240, 1754), "white")
    draw = ImageDraw.Draw(img)
    y = 50
    lines = [
        f"Shashvat Jewels — Call Transcript ({record.get('session_id')})",
        f"Client: {record.get('caller_name') or '-'} | Phone: {record.get('caller_phone') or '-'}",
        f"Short Address: {record.get('short_address') or '-'} | Req: {record.get('requirement') or '-'}",
        "-" * 72,
    ]
    for idx, t in enumerate(record.get("turns") or [], start=1):
        lines.append(f"[{idx}] Caller: {t.get('caller_text', '')}")
        lines.append(f"[{idx}] Ishita: {t.get('assistant_reply', '')}")
    for line in lines:
        for seg_start in range(0, max(1, len(line)), 85):
            if y > 1680:
                break
            draw.text((50, y), line[seg_start : seg_start + 85], fill="black", font=font if seg_start == 0 else small)
            y += 34
    img.save(str(out_pdf), "PDF", resolution=150.0)


def build_call_transcript_pdf(session_id: str) -> Path | None:
    """Render full multilingual call details + chat transcript as a crisp PDF file."""
    record = db.get_call_record(session_id)
    if not record:
        return None
    sid = _safe_id(session_id)
    out_pdf = PDFS_DIR / f"transcript_{sid}.pdf"
    html_content = _render_call_html(record)

    edge_exe = next((p for p in EDGE_PATHS if p.exists()), None)
    if edge_exe:
        with tempfile.TemporaryDirectory(prefix="shashvat_pdf_") as tmp_dir:
            html_file = Path(tmp_dir) / f"{sid}.html"
            tmp_pdf = Path(tmp_dir) / f"{sid}.pdf"
            html_file.write_text(html_content, encoding="utf-8")
            try:
                subprocess.run(
                    [
                        str(edge_exe),
                        "--headless=new",
                        "--disable-gpu",
                        "--no-pdf-header-footer",
                        f"--print-to-pdf={tmp_pdf}",
                        html_file.as_uri(),
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=20,
                )
                if tmp_pdf.exists() and tmp_pdf.stat().st_size > 500:
                    out_pdf.write_bytes(tmp_pdf.read_bytes())
            except Exception as exc:
                print(f"[pdf] Headless Edge fallback to Pillow: {exc}")

    if not out_pdf.exists() or out_pdf.stat().st_size < 500:
        _pillow_fallback_pdf(record, out_pdf)

    db.upsert_call_session(session_id, pdf_filename=out_pdf.name)
    return out_pdf


def format_plain_chat_transcript(record: dict[str, Any]) -> str:
    lines = []
    for i, t in enumerate(record.get("turns") or [], start=1):
        ts = (t.get("created_at") or "").replace("T", " ").replace("+05:30", "")
        lines.append(f"[{ts}] Caller: {t.get('caller_text', '')}")
        lines.append(f"[{ts}] Ishita: {t.get('assistant_reply', '')}")
    return "\n".join(lines)


def sync_call_to_google_sheet(session_id: str) -> dict[str, Any]:
    """Finalize MP3 + PDF archive and push full client details & files to Google Sheets Apps Script."""
    _, _, iso_now = db.now_ist_tuple()
    rec_path = build_full_call_recording_mp3(session_id)
    pdf_path = build_call_transcript_pdf(session_id)
    db.upsert_call_session(session_id, ended_at=iso_now)

    record = db.get_call_record(session_id)
    if not record:
        return {"status": "not_found", "session_id": session_id}

    public_base = os.environ.get("PUBLIC_BASE_URL", "http://localhost:8095").rstrip("/")
    local_rec_url = f"{public_base}/api/calls/{session_id}/recording.mp3" if rec_path else ""
    local_pdf_url = f"{public_base}/api/calls/{session_id}/transcript.pdf" if pdf_path else ""

    gs_url = os.environ.get("GOOGLE_APPS_SCRIPT_URL", "").strip()
    gs_key = os.environ.get("GOOGLE_SHEETS_API_KEY", "").strip()
    if not gs_url or not gs_key:
        db.upsert_call_session(
            session_id,
            sheet_sync_status="ready_local_configure_sheet",
            sheet_recording_url=local_rec_url,
            sheet_pdf_url=local_pdf_url,
        )
        return {
            "status": "archived_locally",
            "session_id": session_id,
            "recording_url": local_rec_url,
            "transcript_pdf_url": local_pdf_url,
            "message": "Saved MP3 recording & PDF transcript locally. Add GOOGLE_APPS_SCRIPT_URL & GOOGLE_SHEETS_API_KEY in .env to auto-upload to Google Sheet + Drive.",
        }

    payload: dict[str, Any] = {
        "api_key": gs_key,
        "action": "save_call_record",
        "session_id": session_id,
        "timestamp_ist": record.get("started_at") or iso_now,
        "customer_name": record.get("caller_name") or "",
        "caller_phone": record.get("caller_phone") or "",
        "short_address": record.get("short_address") or "",
        "requirement": record.get("requirement") or "",
        "preferred_time": record.get("preferred_time") or "",
        "language": record.get("language") or "en",
        "call_action": record.get("action_status") or "CONTINUE",
        "recording_url": local_rec_url,
        "transcript_pdf_url": local_pdf_url,
    }

    # Attach MP3 recording and PDF transcript in base64 so Code.gs can store actual files in Google Drive
    if rec_path and rec_path.stat().st_size <= 7_000_000:
        payload["recording_filename"] = rec_path.name
        payload["recording_base64"] = base64.b64encode(rec_path.read_bytes()).decode("ascii")
    if pdf_path and pdf_path.stat().st_size <= 7_000_000:
        payload["transcript_pdf_filename"] = pdf_path.name
        payload["transcript_pdf_base64"] = base64.b64encode(pdf_path.read_bytes()).decode("ascii")

    try:
        r = requests.post(gs_url, json=payload, timeout=20)
        res_data = r.json() if r.headers.get("content-type", "").startswith("application/json") or r.text.strip().startswith("{") else {"raw": r.text[:200]}
        drive_rec = res_data.get("recording_drive_url") or local_rec_url
        drive_pdf = res_data.get("pdf_drive_url") or local_pdf_url
        ok = r.status_code == 200 and res_data.get("status") == "ok"
        db.upsert_call_session(
            session_id,
            sheet_sync_status="synced" if ok else f"error_{r.status_code}",
            sheet_recording_url=drive_rec,
            sheet_pdf_url=drive_pdf,
        )
        return {
            "status": "synced" if ok else "sheet_error",
            "session_id": session_id,
            "recording_url": drive_rec,
            "transcript_pdf_url": drive_pdf,
            "google_response": res_data,
        }
    except Exception as exc:
        db.upsert_call_session(session_id, sheet_sync_status=f"error: {str(exc)[:60]}")
        return {
            "status": "sheet_error",
            "session_id": session_id,
            "recording_url": local_rec_url,
            "transcript_pdf_url": local_pdf_url,
            "error": str(exc),
        }
