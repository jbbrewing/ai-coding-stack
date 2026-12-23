#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
source "$REPO_ROOT/generated/local-model.env"

LLAMA_BIN="${LLAMA_SERVER_BIN:-llama-server}"
# shellcheck disable=SC2086
exec "$LLAMA_BIN" \
  -hf "$LOCAL_HF_REPO" \
  --alias "$LOCAL_ALIAS" \
  --host 127.0.0.1 --port 11434 \
  -c "$LOCAL_CONTEXT_SIZE" \
  -ctk "$LOCAL_KV_CACHE_TYPE" -ctv "$LOCAL_KV_CACHE_TYPE" \
  $LOCAL_EXTRA_ARGS
