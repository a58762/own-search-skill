#!/usr/bin/env bash
# 供 selftest 调用：端到端验证 jobd（提交 → 状态 → tail 输出）
set -u
S="$(cd "$(dirname "$0")" && pwd)"
export PYTHONPATH=/opt/toolchain/pylibs:${PYTHONPATH:-}
J=$(python3 "$S/js.py" run "sleep 2; echo JOBD_E2E_OK" 2>/dev/null) || { echo "提交失败"; exit 1; }
[ -n "$J" ] || { echo "没拿到 job_id"; exit 1; }
sleep 4
ST=$(python3 "$S/js.py" status "$J" 2>/dev/null)
[ "$ST" = "completed" ] || { echo "状态=$ST"; exit 1; }
OUT=$(python3 "$S/js.py" tail "$J" 5 2>/dev/null)
echo "$OUT" | grep -q JOBD_E2E_OK || { echo "输出不含标记"; exit 1; }
echo "JOBD_TEST_PASS"
