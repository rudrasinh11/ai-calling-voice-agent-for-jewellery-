# Shashvat Jewels AI Calling Receptionist (Standalone Voice Agent + Dograh + Exotel)

Multilingual AI Voice Receptionist for **Shashvat Jewels** (`https://shashvatjewels.com/`) supporting **Gujarati, Hindi, Hinglish, Gujlish, and Indian English** with one consistent human voice (**Ishita** via Sarvam AI `bulbul:v3` WebSocket streaming at ~350 ms TTFB + `saarika:v2.5` STT + Groq/Gemini LLM), backed by live `shashvatjewels.com` product & policy sync, daily IST gold/silver rates, and Exotel PSTN telephony.

---

## Quick Start — Standalone Voice Concierge (`http://localhost:8095`)

### 1. Install Dependencies & Configure `.env`
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Linux/macOS: source .venv/bin/activate
pip install -r shashvat_direct_agent/requirements.txt
cp .env.example .env
# Add your SARVAM_API_KEY, GROQ_API_KEY, and GEMINI_API_KEY in .env
```

### 2. Run Locally (No Docker Needed)
```bash
# Windows PowerShell
./start_direct_agent.ps1

# Or cross-platform
python shashvat_direct_agent/app.py
```
- **Live Voice & Chat UI:** `http://localhost:8095/`
- **Admin (Daily Rates, Website Sync & Callback Logs):** `http://localhost:8095/admin`
- **Exotel Voicebot Webhook:** `http://localhost:8095/api/exotel/inbound` & `/ws/exotel`

### Key Standalone Capabilities (`shashvat_direct_agent/`)
- **`website_sync.py`** — Indexes live `shashvatjewels.com` product catalog (500+ items with SKUs & USD pricing) and info pages (`/aboutus`, `/shipping-policy`, `/return-policy`, custom orders, ring sizing) into SQLite.
- **`indian_numbers.py`** — Converts currencies (`₹`, `Rs`, `INR`, `$`), karats (`24K`, `22K`), percentages (`3%`), and acronyms (`GST` → `જી.એસ.ટી.` / `जी.एस.टी.`, `GIA`, `IGI`) into natural spoken Gujarati/Hindi/English words so UI text and voice audio match 100%.
- **`voice_engine.py`** — Pre-warmed Sarvam WebSocket (`bulbul:v3` **Ishita**) + Sarvam `saarika:v2.5` STT + Groq LLM (`openai/gpt-oss-120b`/`20b`) with Gemini fallback (`gemini-3.5-flash-lite`), deterministic gold/silver weight calculation, diamond solitaire lookup, and callback booking.
- **`static/index.html`** — Progressive `MediaSource` streaming audio player with unified hands-free mic (16 kHz WAV) + text composer + voice/engine selectors.

---

## Dograh + Docker Production Stack Architecture

1. **Google Sheets Bridge (`google_apps_script/Code.gs`)**
   - Exposes `Today_Rates` and `Diamond_Inventory` tabs as JSON via `doGet(e)` secured with `API_KEY`.
   - Receives post-call summaries (`Call_Logs`) via `doPost(e)`.
2. **Live Price Lookup & Telephony Bridge (`shashvat_api/server.py`, `shashvat_api/price_service.py`)**
   - FastAPI microservice running on port `8090`:
     - `POST /api/get-diamond-price` — Fuzzy matches diamond category/carat/color/clarity/shape/cert or metal purity with a **60-second in-memory TTL cache** (<5 ms warm response), Indian spoken price formatting (`4 lakh 85 thousand rupees`), GST/making charge reminders, clarifying follow-ups, and `not_found` -> `transfer_to_specialist` guardrail.
     - `POST /api/transfer-to-manager` — Exotel v1 `Calls/connect.json` warm bridge fallback (since Dograh v1.53.0's `ExotelProvider.supports_transfers()` is `False` natively) + specialist callback logging.
     - `POST /api/post-call-webhook` — Syncs Dograh post-call transcripts & extracted specs into Google Sheets `Call_Logs` and optional WhatsApp alert webhook.
     - Preserves all local endpoints (`/pre-call`, `/rates`, `/search`, `/store-info`, `/v1/audio/speech`, `/v1/audio/transcriptions`).
3. **Dograh Workflow & Voice Stack (`dograh_config/`)**
   - `shashvat_diamond_workflow.json` — `globalNode`, `startCall`, `agentNode`, `endCall` (with structured extraction), and `webhook` node (`Call_Logs`), wired with `lookup_diamond_price`, `transfer_to_manager`, `transfer_call`, and `get_shashvat_store_info`.
   - `model_profiles.json` — Verified Dograh v3 profiles for **Sarvam AI** (`saarika:v2.5` + `sarvam-105b-conversations` + `bulbul:v3`), **Gemini Live** (`gemini-3.1-flash-live-preview`), and **Local Offline AI** (Ollama + Speaches + Edge/Piper).
   - `exotel_config.json` — Exotel India (`https://api.in.exotel.com`) Voicebot/Stream Applet dynamic URL config + SIP/ARI transfer notes.
4. **Mumbai VPS Deployment (`docker-compose.yml`, `.env.example`)**
   - Runs `postgres`, `redis`, `minio`, `shashvat-db`, `dograh-api`, and `dograh-ui` with `TZ=Asia/Kolkata`.

---

## Step-by-Step Setup & Deployment

### Step 1: Google Sheets Setup
1. Open your Google Sheet and click **Extensions -> Apps Script**.
2. Paste the contents of [`google_apps_script/Code.gs`](google_apps_script/Code.gs).
3. Run `setupDefaultTabsAndKey()` once in the Apps Script toolbar to auto-create `Today_Rates`, `Diamond_Inventory`, and `Call_Logs` tabs and print your generated `API_KEY` in the Execution Log.
4. Click **Deploy -> New deployment -> Web app** (`Execute as: Me`, `Who has access: Anyone`) and copy the Web App URL.

### Step 2: Configure Environment on Ubuntu VPS (`ap-south-1` Mumbai)
```bash
cp .env.example .env
# Fill in:
# - PUBLIC_BASE_URL=https://voice.yourdomain.com
# - OSS_JWT_SECRET, POSTGRES_PASSWORD, MINIO_ROOT_PASSWORD
# - GOOGLE_APPS_SCRIPT_URL & GOOGLE_SHEETS_API_KEY
# - EXOTEL_ACCOUNT_SID, EXOTEL_API_KEY, EXOTEL_API_TOKEN, EXOTEL_EXOPHONE_NUMBER
# - SARVAM_API_KEY (and/or GOOGLE_API_KEY)
```

### Step 3: Start Production Stack
```bash
docker compose -f docker-compose.yml up -d --build
docker compose -f docker-compose.yml ps
```

### Step 4: Provision the Shashvat Workflow in Dograh
```bash
docker cp dograh_config/shashvat_diamond_workflow.json dograh-api:/tmp/shashvat_diamond_workflow.json
docker cp dograh_config/provision_production_agent.py dograh-api:/tmp/provision_production_agent.py
docker exec dograh-api python /tmp/provision_production_agent.py
```

### Step 5: Configure Models & Exotel Telephony in Dograh UI (`http://localhost:3010`)
1. Go to **Settings -> Model Configurations** and create either:
   - **Sarvam AI** (`saarika:v2.5` STT with language `unknown` + `sarvam-105b-conversations` + `bulbul:v3`), OR
   - **Google Realtime / Gemini Live** (`gemini-3.1-flash-live-preview`, voice `Aoede`).
2. Go to **Settings -> Telephony** and enter your Exotel India credentials (`https://api.in.exotel.com`, Account SID, API Key, API Token, ExoPhone).
3. In your Exotel dashboard **Voicebot / Stream Applet**, set Dynamic URL (`GET`) to:
   `https://YOUR_DOMAIN/api/v1/telephony/inbound/run` (with HTTP Basic Auth `EXOTEL_API_KEY:EXOTEL_API_TOKEN`).
   *(Note: Since Dograh's built-in Exotel provider does not support native mid-call transfer, the agent uses `transfer_to_manager` webhook via Exotel `Calls/connect.json`, or native `transfer_call` if routed through an Asterisk ARI / SIP trunk.)*

---

## Local Testing (Existing Offline Windows GPU Stack Preserved)
Local development scripts [`docker-compose.yaml`](docker-compose.yaml), [`docker-compose.local-ai.yaml`](docker-compose.local-ai.yaml), [`start_local_ai.ps1`](start_local_ai.ps1), and [`stop_local_ai.ps1`](stop_local_ai.ps1) remain intact.

Test the live FastAPI pricing endpoint anytime:
```bash
curl -X POST http://localhost:8090/api/get-diamond-price \
  -H "Content-Type: application/json" \
  -d '{"category":"solitaire","carat":1.0,"color":"F","clarity":"VVS1","shape":"round","certification":"GIA"}'
```
