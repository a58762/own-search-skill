#!/usr/bin/env bash
# embed_chunks_bg.sh —— 后台给块生成向量（放持久层，别放 /tmp，重置会丢）
set -u
S=$(cd "$(dirname "$0")/.." && pwd)
export PYTHONPATH="${PYTHONPATH:-}:/opt/toolchain/pylibs"
export PUA_EMB_BATCH="${PUA_EMB_BATCH:-4}"
LOG="${PUA_EMB_LOG:-/sandbox/workspace/output/chunk_embed.log}"
mkdir -p "$(dirname "$LOG")"

bash "$S/scripts/deps.sh" >/dev/null 2>&1 || true

cd "$S" || { echo "cd $S 失败" >&2; exit 1; }
setsid nohup python3 -u scripts/local_search.py chunk-embed >> "$LOG" 2>&1 &
echo "started -> $LOG"
