#!/usr/bin/env bash
set -euo pipefail

DEST="$HOME/.local/share/code-exemplars"
if [ -d "$DEST" ]; then
  chmod -R u+w "$DEST" || true
fi
mkdir -p "$DEST"

clone_sparse() {
  local name="$1" url="$2"; shift 2
  local dir="$DEST/$name"
  if [ -d "$dir" ]; then
    echo "Skipping $name (already exists)"
    return
  fi
  git clone --depth 1 --filter=blob:none --sparse "$url" "$dir"
  git -C "$dir" sparse-checkout set "$@"
  printf "%-12s %s\n" "$name" "$(git -C "$dir" rev-parse --short HEAD)" >> "$DEST/COMMITS.txt"
}

clone_sparse attrs     https://github.com/python-attrs/attrs.git        src tests typing_tests
clone_sparse chi       https://github.com/go-chi/chi.git                --no-cone '/*.go' '/middleware/*'
clone_sparse anyhow    https://github.com/dtolnay/anyhow.git            src tests
clone_sparse fmt       https://github.com/fmtlib/fmt.git                include/fmt src test
clone_sparse littlefs  https://github.com/littlefs-project/littlefs.git --no-cone '/*.c' '/*.h' '/tests/*' '/runners/*'
clone_sparse hono      https://github.com/honojs/hono.git               src
clone_sparse pinocchio https://github.com/stack-of-tasks/pinocchio.git  include/pinocchio src unittest

chmod -R a-w "$DEST"
du -sh "$DEST"/* "$DEST"
