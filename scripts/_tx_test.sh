#!/usr/bin/env bash
# 供 selftest 调用：验证 tmux + wrapper 组合
# 优先用技能自带的 scripts/py（解包到任何目录都能用），回退到 workspace 全局副本
set -u
S="$(cd "$(dirname "$0")" && pwd)"
PY="$S/py"
[ -x "$PY" ] || PY=/sandbox/workspace/bin/py
rm -f /dev/shm/tx-self.log
bash "$S/safe.sh" tx zz_self "$PY -c \"import onnxruntime;print('TXOK')\"" /dev/shm/tx-self.log >/dev/null 2>&1
sleep 6
grep -qa TXOK /dev/shm/tx-self.log
