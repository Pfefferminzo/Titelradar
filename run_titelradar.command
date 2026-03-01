#!/bin/zsh
set -euo pipefail

PROJECT_DIR="/Users/samutze/Titelradar"
PYTHON_BIN="/Library/Frameworks/Python.framework/Versions/3.14/bin/python3"
CONFIG_PATH="$PROJECT_DIR/config.toml"
MODEL_NAME="qwen2.5:7b-instruct"

cd "$PROJECT_DIR"

start_ollama_if_needed() {
  if curl -fsS http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
    return 0
  fi

  nohup ollama serve >/tmp/titelradar_ollama.log 2>&1 &

  for _ in {1..20}; do
    if curl -fsS http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.5
  done

  echo "Konnte ollama service nicht starten."
  echo "Log: /tmp/titelradar_ollama.log"
  exit 1
}

ensure_model() {
  if ! ollama list | awk 'NR>1 {print $1}' | grep -Fx "$MODEL_NAME" >/dev/null 2>&1; then
    echo "LLM-Modell fehlt, lade $MODEL_NAME ..."
    ollama pull "$MODEL_NAME"
  fi
}

start_ollama_if_needed
ensure_model

exec "$PYTHON_BIN" -m local_scan_titler.app --config "$CONFIG_PATH"
