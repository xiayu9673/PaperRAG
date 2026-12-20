#!/bin/zsh
set -eu
cd "$(dirname "$0")/.."
umask 077
export PAPER_RAG_CONFIG="$PWD/dist/asr-trial/config.toml"
export HF_HUB_OFFLINE=1 HF_HUB_DISABLE_PROGRESS_BARS=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PWD/src"
mkdir -p dist/asr-trial
if [[ ! -e "$PAPER_RAG_CONFIG" ]]; then
  sed 's|^model_cache_dir = .*|model_cache_dir = "../../knowledge_base/.cache"|' config.example.toml >"$PAPER_RAG_CONFIG"
fi
exec .venv/bin/python -B -W ignore::SyntaxWarning dist/asr/trial.py "$@"
