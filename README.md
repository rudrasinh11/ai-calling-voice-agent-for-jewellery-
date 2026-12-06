# Shashvat Jewels Open-Source AI Calling Receptionist

Multilingual AI Voice & Chat Receptionist for **Shashvat Jewels** (`https://shashvatjewels.com/`) supporting **English, Hindi, Hinglish, Gujarati, and Gujlish**, built on open-source local AI models with **Gemini API reserved strictly as a rare fallback**:

- **STT (Speech-to-Text):** Local [`faster-whisper`](https://github.com/SYSTRAN/faster-whisper) (`tiny` model by default, `beam_size=1`, pre-cached on startup for EN / HI / GU on CPU `int8` or CUDA `float16`).
- **Brain (LLM):** Local [Ollama](https://ollama.com/) small model (`qwen2.5:1.5b` by default) + deterministic `<1ms` SQLite/website dataset lookup, with **Gemini API** (`gemini-2.5-flash`) used **only** as a rare fallback if Ollama is unavailable or fails tool-calling.
- **TTS (Text-to-Speech):** Local [`piper-tts`](https://github.com/rhasspy/piper-voices) ONNX neural voices (`en_US-amy-medium` / `hi_IN-priyamvada-medium`) with PyAV MP3 encoding and free `edge-tts` neural fallback for Gujarati (`gu-IN-DhwaniNeural`).
- **Data & Telephony:** Live `shashvatjewels.com` catalog & policy sync into SQLite (WAL mode), daily IST gold/silver rate verification, MP3 call recording + PDF transcript archiving, and Exotel Voicebot WebSocket (`/api/exotel/inbound` & `/ws/exotel`).

---

## One-Command Quick Start

```bash
chmod +x run.sh
./run.sh
```

Options:
- `./run.sh --install` — Force reinstall Python dependencies in `.venv`
- `./run.sh --no-ollama` — Skip automatic Ollama startup/pull check

Endpoints once running (default port `8095`):
- **Live Voice & Chat UI:** `http://localhost:8095/`
- **Admin (Daily Rates, Website Sync, Recordings & PDFs):** `http://localhost:8095/admin`
- **Health Check:** `http://localhost:8095/health`
- **Exotel Voicebot Webhook:** `http://localhost:8095/api/exotel/inbound` & `/ws/exotel`
