#!/usr/bin/env bash
# env_doctor.sh —— 沙箱环境体检（只读，不改动任何东西）
#
# 为什么需要它：本会话反复踩的坑不在技能代码里，而在环境层：
#   沙箱重置清 /opt、fuse 盘 IO 慢、df 显示假容量、进程被误杀、
#   daemon 闲置退出、代理掉线…每次都要重新排查一遍。
# 这个脚本把「怎么判断」固化成检查项，一眼看出哪里不对。
#
# 用法：
#   bash env_doctor.sh          # 体检
#   bash env_doctor.sh -v       # 带修复建议
set -u
WS=/sandbox/workspace
PYLIBS=/opt/toolchain/pylibs
VERBOSE=0
[ "${1:-}" = "-v" ] && VERBOSE=1
BAD=0
WARN=0

ok()   { printf "  \033[32mOK  \033[0m %-34s %s\n" "$1" "${2:-}"; }
warn() { printf "  \033[33mWARN\033[0m %-34s %s\n" "$1" "${2:-}"; WARN=$((WARN+1)); }
bad()  { printf "  \033[31mBAD \033[0m %-34s %s\n" "$1" "${2:-}"; BAD=$((BAD+1)); [ "$VERBOSE" = 1 ] && [ -n "${3:-}" ] && echo "        → $3"; }

echo "=== 沙箱环境体检 ==="

# ── 1. 文件系统类型（决定锁原语与 IO 预期）──
fstype=$(stat -f -c %T "$WS" 2>/dev/null || echo unknown)
case "$fstype" in
  fuse*) warn "workspace 文件系统" "$fstype（IO 慢，DDL/小写入会很贵）" ;;
  *)     ok   "workspace 文件系统" "$fstype" ;;
esac

# ── 2. 磁盘：df 在 fuse 上会骗人，实测写入才是真的 ──
dfshow=$(df -h "$WS" 2>/dev/null | tail -1 | awk '{print $4}')
if touch "$WS/.doctor_probe" 2>/dev/null; then
  dd if=/dev/zero of="$WS/.doctor_probe" bs=1M count=16 2>/dev/null
  wrote=$(stat -c%s "$WS/.doctor_probe" 2>/dev/null || echo 0)
  rm -f "$WS/.doctor_probe"
  if [ "$wrote" -ge 16777216 ]; then
    ok "实际可写入 16MB" "df 显示剩 $dfshow（df 在 fuse 上常是假数）"
  else
    bad "实际可写入 16MB" "只写入 $((wrote/1024))KB，df 显示 $dfshow"
  fi
else
  bad "workspace 可写" "无法创建文件"
fi

# ── 3. 内存（4GB 机器，模型 197MB + 向量矩阵，够但要盯）──
memavail=$(awk '/MemAvailable/{print int($2/1024)}' /proc/meminfo)
if [ "$memavail" -gt 1200 ]; then ok "可用内存" "${memavail}MB"
elif [ "$memavail" -gt 500 ]; then warn "可用内存" "${memavail}MB（偏紧）"
else bad "可用内存" "${memavail}MB" "先停 daemon 再跑大任务"; fi

# ── 4. Python 依赖（最容易因重置丢失）──
missing=""
for m in onnxruntime numpy tokenizers trafilatura curl_cffi; do
  python3 -c "import $m" 2>/dev/null || missing="$missing $m"
done
if [ -z "$missing" ]; then ok "Python 依赖" "5/5 可导入"
else bad "Python 依赖" "缺:$missing" "bash $WS/skills/own-search/scripts/heal.sh"; fi

# ── 5. 关键产物 ──
[ -f "$WS/models/embeddinggemma300/onnx/model_q4.onnx" ] && ok "语义模型" "gemma300" || bad "语义模型" "缺失" "bash setup_models.sh"
if [ -f "$WS/.own-search/index.db" ]; then
  dbm=$(( $(stat -c%s "$WS/.own-search/index.db") / 1048576 ))
  wal=0; [ -f "$WS/.own-search/index.db-wal" ] && wal=$(( $(stat -c%s "$WS/.own-search/index.db-wal") / 1024 ))
  ok "索引库" "${dbm}MB（WAL ${wal}KB）"
  [ "$wal" -gt 51200 ] && warn "WAL 文件偏大" "${wal}KB，建议 VACUUM/checkpoint"
else
  bad "索引库" "缺失"
fi

# ── 6. 进程 ──
# ⚠️ 绝不用 pgrep -f / pkill -f：会匹配到本脚本自身的命令行，造成自杀
daemon_up=0
if python3 -c "
import socket
s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM); s.settimeout(2); s.connect('/tmp/own-search.sock'); s.close()
" 2>/dev/null; then daemon_up=1; fi
[ "$daemon_up" = 1 ] && ok "daemon" "存活" || warn "daemon" "未运行（s.py 会自动拉起）"

# ── 7. 网络：直连 vs 代理 ──
# 用 204 探测，超时要短（避免体检本身被拖慢）
if curl -s -o /dev/null -w "%{http_code}" --max-time 6 https://www.baidu.com 2>/dev/null | grep -q 200; then
  ok "国内直连" "baidu 200"
else
  warn "国内直连" "baidu 不通"
fi
if curl -s -o /dev/null -w "%{http_code}" --max-time 8 https://api.rss2json.com 2>/dev/null | grep -qE '^[23]'; then
  ok "代理代抓通道" "rss2json 可达"
else
  warn "代理代抓通道" "rss2json 不通（被墙站将回退为不可用）"
fi

# ── 8. 外部工具 ──
for t in "aria2c:$WS/skills/own-search/scripts/aria2c" "lightpanda:$WS/bin/lightpanda"; do
  name=${t%%:*}; path=${t#*:}
  [ -x "$path" ] && ok "bin:$name" "可执行" || warn "bin:$name" "缺失（可选）"
done

# ── 9. 系统路径软链（/usr/local/bin 重置会清）──
pybin_link=0
[ -L /usr/local/bin/python3 ] || [ -f /usr/local/lib/python3.12/site-packages/zz_pylibs.pth ] && pybin_link=1
[ "$pybin_link" = 1 ] && ok "site-packages .pth" "存在" || bad "site-packages .pth" "丢失" "echo $PYLIBS > /usr/local/lib/python3.12/site-packages/zz_pylibs.pth"

# ── 10. 临时目录（/tmp 重置会清，别放重要文件）──
[ -d /tmp ] && ok "/tmp 存在" "（内容不可靠，重置即清）" || warn "/tmp" "不存在"

echo "----------------------------------------"
echo "BAD ${BAD} / WARN ${WARN}"
[ "$BAD" -eq 0 ] && exit 0 || exit 2
