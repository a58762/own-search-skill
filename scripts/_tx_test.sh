#!/usr/bin/env bash
# 供 selftest 调用：验证 tmux + wrapper 组合
set -u
S="$(cd "$(dirname "$0")" && pwd)"
rm -f /dev/shm/tx-self.log
bash "$S/safe.sh" tx zz_self "$S/../../../bin/py -c \"import onnxruntime;print('TXOK')\"" /dev/shm/tx-self.log >/dev/null 2>&1
sleep 6
grep -qa TXOK /dev/shm/tx-self.log
