#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

FORCE_INSTALL=0
SKIP_OLLAMA=0

usage() {
  cat <<'EOF'
Usage: ./run.sh [OPTIONS]

Run the Shashvat Jewels Open-Source AI Calling Receptionist with one command.

Options:
  --install     Force reinstall Python dependencies into .venv
  --no-ollama   Skip checking/starting local Ollama and pulling OLLAMA_MODEL
  -h, --help    Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --install)
      FORCE_INSTALL=1
      shift
      ;;
    --no-ollama)
      SKIP_OLLAMA=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage
      exit 1
      ;;
  esac
done

ensure_env_file() {
  if [[ ! -f "$ROOT_DIR/.env" ]]; then
    if [[ -f "$ROOT_DIR/.env.example" ]]; then
      cp "$ROOT_DIR/.env.example" "$ROOT_DIR/.env"
      echo "[setup] Created .env from .env.example"
    else
      touch "$ROOT_DIR/.env"
      echo "[setup] Created empty .env"
    fi
  fi
}

get_env_val() {
  local key="$1"
  local line val
  line="$(grep -E "^${key}=" "$ROOT_DIR/.env" | tail -n 1 || true)"
  val="${line#*=}"
  val="${val%$'\r'}"
  val="${val#\"}"
  val="${val%\"}"
  val="${val#\'}"
  val="${val%\'}"
  echo "$val"
}

find_system_python() {
  if command -v python3 >/dev/null 2>&1; then
    echo "python3"
  elif command -v python >/dev/null 2>&1; then
    echo "python"
  else
    echo ""
  fi
}

PYTHON_SYS="$(find_system_python)"

ensure_venv_and_deps() {
  local req_file="shashvat_direct_agent/requirements.txt"
  if [[ -z "$PYTHON_SYS" ]]; then
    echo "Error: Python 3 is not installed or not in PATH." >&2
    exit 1
  fi

  local venv_dir=""
  if [[ -d "$ROOT_DIR/.venv" ]]; then
    venv_dir="$ROOT_DIR/.venv"
  elif [[ -d "$ROOT_DIR/venv" ]]; then
    venv_dir="$ROOT_DIR/venv"
  else
    venv_dir="$ROOT_DIR/.venv"
    echo "[setup] Creating virtual environment in .venv..."
    if ! "$PYTHON_SYS" -m venv "$venv_dir"; then
      echo "Error: Failed to create .venv. On Ubuntu/Debian, install python3-venv:" >&2
      echo "  sudo apt-get update && sudo apt-get install -y python3-venv" >&2
      exit 1
    fi
  fi

  if [[ -x "$venv_dir/bin/python" ]]; then
    VENV_PYTHON="$venv_dir/bin/python"
  elif [[ -x "$venv_dir/Scripts/python.exe" ]]; then
    VENV_PYTHON="$venv_dir/Scripts/python.exe"
  else
    echo "Error: Could not locate python binary inside $venv_dir" >&2
    exit 1
  fi

  local stamp_file="$venv_dir/.direct_agent.stamp"
  local req_sig
  req_sig="$("$VENV_PYTHON" -c "import hashlib, pathlib, sys; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())" "$req_file")"

  if [[ "$FORCE_INSTALL" -eq 1 ]] || [[ ! -f "$stamp_file" ]] || [[ "$(cat "$stamp_file" 2>/dev/null || true)" != "$req_sig" ]]; then
    echo "[setup] Installing open-source AI dependencies from $req_file..."
    "$VENV_PYTHON" -m pip install --upgrade pip
    "$VENV_PYTHON" -m pip install -r "$req_file"
    printf '%s' "$req_sig" > "$stamp_file"
  fi
}

ensure_ollama_ready() {
  [[ "$SKIP_OLLAMA" -eq 1 ]] && return 0

  local model
  model="$(get_env_val OLLAMA_MODEL)"
  model="${model:-qwen2.5:1.5b}"

  if ! command -v ollama >/dev/null 2>&1; then
    echo "[info] Ollama CLI not found. Install it for local open-source LLM brain:"
    echo "       curl -fsSL https://ollama.com/install.sh | sh"
    echo "       (Continuing with deterministic DB + rare GEMINI_API_KEY fallback if set.)"
    return 0
  fi

  if ! curl -sf http://localhost:11434/api/tags >/dev/null 2>&1; then
    echo "[setup] Starting local Ollama service..."
    nohup ollama serve >/tmp/ollama-shashvat.log 2>&1 &
    for _ in $(seq 1 15); do
      if curl -sf http://localhost:11434/api/tags >/dev/null 2>&1; then
        break
      fi
      sleep 1
    done
  fi

  if curl -sf http://localhost:11434/api/tags >/dev/null 2>&1; then
    if ! ollama list 2>/dev/null | awk '{print $1}' | grep -qx "$model"; then
      echo "[setup] Pulling small open-source model '$model'..."
      ollama pull "$model" || echo "[warn] Could not pull '$model' automatically."
    fi
  else
    echo "[warn] Ollama did not respond on http://localhost:11434; continuing with fallback."
  fi
}

ensure_env_file
ensure_venv_and_deps
ensure_ollama_ready

echo "[setup] Checking local Whisper STT model cache..."
"$VENV_PYTHON" -c "import os, sys; sys.path.insert(0, 'shashvat_direct_agent'); import voice_engine; voice_engine._get_whisper_model()" || true

PORT="$(get_env_val DIRECT_AGENT_PORT)"
PORT="${PORT:-8095}"

echo ""
echo "Starting Shashvat Jewels Open-Source AI Calling Agent..."
echo "  Live Voice & Chat UI : http://localhost:${PORT}/"
echo "  Daily Rates & Admin  : http://localhost:${PORT}/admin"
echo "  Health Check         : http://localhost:${PORT}/health"
echo "  Exotel Webhook       : http://localhost:${PORT}/api/exotel/inbound"
echo ""

cd "$ROOT_DIR/shashvat_direct_agent"
exec "$VENV_PYTHON" app.py
