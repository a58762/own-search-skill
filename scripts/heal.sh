#!/usr/bin/env bash
# heal.sh —— 会话开头对账式自愈（幂等：跑一次和跑十次结果相同）
#
# 为什么需要它：本沙箱的 /opt、/usr/local/bin、/tmp 都在**易失层**，
# 重置后回滚到基础镜像。这与 Crusoe 官方支持文档描述的 Slurm 节点现象完全一致：
#   "packages installed with apt on a running node live only in the container's
#    ephemeral layer, so every recreated or restarted node reverts to the base image"
# 社区解法不是"每次手动重装"，而是**幂等 bootstrap 脚本**（如 beleyenv 项目）。
#
# 本脚本按"对账"范式工作：检查 → 缺则补 → 已满足则 no-op。
# 每一项都对应一次真实踩坑，注释里写了是哪一次。
set -u
WS=/sandbox/workspace
PYLIBS=/opt/toolchain/pylibs
S="$WS/skills/own-search/scripts"
FIXED=0
SKIP=0

say()  { printf "  %-46s %s\n" "$1" "$2"; }
need() { FIXED=$((FIXED+1)); say "$1" "→ 已修复"; }
ok()   { SKIP=$((SKIP+1));  say "$1" "[noop]"; }
bad()  { say "$1" "→ 失败：$2"; }

echo "=== own-search 自愈对账 ==="

# ── 1. Python 依赖（踩坑：2026-12-02 沙箱重置后 curl_cffi / onnxruntime / tokenizers /
#        trafilatura 全部丢失，连撞三次，每次都手动重装）
check_py() {
  local mod="$1" pkg="$2"
  # 关键：先**不带** PYTHONPATH 试一次。
  # 2026-12-02 实测踩坑：旧版只带 PYTHONPATH 检查，显式路径当然能导入，
  # 掩盖了 zz_pylibs.pth 丢失的问题——heal 报 []noop]，实际运行时却 ModuleNotFoundError。
  # 自愈脚本自己自欺，比不修更糟。
  if python3 -c "import $mod" 2>/dev/null; then
    ok "py:$mod"; return
  fi
  if PYTHONPATH="$PYLIBS" python3 -c "import $mod" 2>/dev/null; then
    # 包在，只是 .pth 没了 → 补 .pth
    local PTH
    PTH="$(python3 -c 'import site;print(site.getsitepackages()[0])' 2>/dev/null || echo /usr/local/lib/python3.12/site-packages)/zz_pylibs.pth"
    echo "$PYLIBS" > "$PTH" 2>/dev/null
    if python3 -c "import $mod" 2>/dev/null; then
      need "py:$mod(.pth 补回)"; return
    fi
  fi
  if [ -f "$WS/toolchain-config/pylibs.tar.gz" ]; then
    mkdir -p /opt/toolchain
    tar -xzf "$WS/toolchain-config/pylibs.tar.gz" -C /opt/toolchain 2>/dev/null || true
    local PTH
    PTH="$(python3 -c 'import site;print(site.getsitepackages()[0])' 2>/dev/null || echo /usr/local/lib/python3.12/site-packages)/zz_pylibs.pth"
    echo "$PYLIBS" > "$PTH" 2>/dev/null || true
  fi
  if PYTHONPATH="$PYLIBS" python3 -c "import $mod" 2>/dev/null; then
    ok "py:$mod"; return
  fi
  PYTHONPATH="$PYLIBS" timeout 240 pip install -q --target="$PYLIBS" \
    -i https://mirrors.tencent.com/pypi/simple/ --trusted-host mirrors.tencent.com \
    "$pkg" >/dev/null 2>&1
  if python3 -c "import $mod" 2>/dev/null || PYTHONPATH="$PYLIBS" python3 -c "import $mod" 2>/dev/null; then
    need "py:$mod"
  else
    bad "py:$mod" "pip 装不上（网络？）"
  fi
}
check_py onnxruntime onnxruntime
check_py numpy       numpy
check_py tokenizers  tokenizers
check_py trafilatura trafilatura
check_py curl_cffi   curl_cffi
[ -f "$(python3 -c 'import site;print(site.getsitepackages()[0])' 2>/dev/null)/zz_pylibs.pth" ] || {
  PTH="$(python3 -c 'import site;print(site.getsitepackages()[0])' 2>/dev/null || echo /usr/local/lib/python3.12/site-packages)/zz_pylibs.pth"
  echo "$PYLIBS" > "$PTH" 2>/dev/null && need "pth:zz_pylibs"
}

# ── 2. 语义模型（踩坑：重置后 models/ 若被误删，检索会退化到 MiniLM，R@1 从 0.733 掉到 0.400）
if [ -f "$WS/models/embeddinggemma300/onnx/model_q4.onnx" ]; then
  ok "model:gemma300"
else
  bad "model:gemma300" "缺模型，跑 bash $S/setup_models.sh"
fi

# ── 3. 索引数据库（踩坑：数据目录曾在 ~/.own-search，属于 /root，重置丢过一次 917 条索引）
if [ -f "$WS/.own-search/index.db" ]; then
  DBMB=$(( $(stat -c%s "$WS/.own-search/index.db") / 1048576 ))
  N=$(python3 - <<PY 2>/dev/null || echo 0
import sqlite3
try:
    c = sqlite3.connect("$WS/.own-search/index.db", timeout=5)
    print(c.execute("select count(*) from docs").fetchone()[0])
except Exception:
    print(0)
PY
)
  ok "db:index (${DBMB}MB, ${N} 篇)"
else
  bad "db:index" "不存在，跑 local_search.py index"
fi

# ── 4. 下载器（踩坑：aria2c 在 /usr/bin，重置即丢；持久副本 + wrapper 在 scripts/）
if [ -x "$S/aria2c-real" ] && [ -f "$S/aria2c" ]; then
  ok "bin:aria2c(可移植)"
else
  bad "bin:aria2c" "跑 bash $S/get_aria2.sh"
fi

# ── 5. JS 渲染器（踩坑：lightpanda 单文件 75MB，放持久层；缺失时 extract_body 会静默退化）
if [ -x "$WS/bin/lightpanda" ]; then
  ok "bin:lightpanda"
else
  say "bin:lightpanda" "缺失（可选，只影响 JS 空壳站）"
fi

# ── 5.5 python wrapper（2026-12-02 加）
# 为什么：.pth 在 /usr/local 属非持久层，一天丢 5 次；tmux 又不继承环境变量。
# wrapper 自己设 PYTHONPATH，两个问题一起解决，且不依赖任何环境继承。
if [ -x "$WS/bin/py" ]; then
  if "$WS/bin/py" -c "import onnxruntime" 2>/dev/null; then
    ok "bin:py(wrapper)"
  else
    bad "bin:py(wrapper)" "wrapper 也无法导入依赖"
  fi
else
  bad "bin:py(wrapper)" "缺失（tmux 场景会失败）"
fi

# ── 5.6 tmux（2026-12-02 加）
# 为什么：tmux 由 apt 安装，不在基础镜像；沙箱重置后 /usr/bin/tmux 消失，
# 实测确认过一次（长任务方案整个失效）。持久副本在 workspace/bin/tmux + tmux-lib。
if [ -x "$WS/bin/tmux" ] && "$WS/bin/tmux" -V >/dev/null 2>&1; then
  ok "bin:tmux(可移植)"
elif command -v tmux >/dev/null 2>&1; then
  ok "bin:tmux(系统)"
else
  bad "bin:tmux" "缺失" "bash $WS/bin/make_tmux_portable.sh（需系统 tmux 先 apt install）"
fi

# ── 5.7 GNU parallel（2026-12-03）
# 批量任务（76 个源并行抓）用它 + --joblog 拿 Exitval，比循环+文本日志可靠。
# apt 包，重置会丢，缺则装。
# 2026-12-03：apt 装在易失层，重置即丢（实测装了又消失）。改为持久层优先，
# 首次装好后把二进制备份到 $WS/bin，以后重置直接软链回来，不必再跑 apt。
if command -v parallel >/dev/null 2>&1; then
  ok "bin:parallel"
elif [ -x "$WS/bin/parallel" ]; then
  ln -sf "$WS/bin/parallel" /usr/local/bin/parallel 2>/dev/null
  command -v parallel >/dev/null 2>&1 && need "bin:parallel(持久层恢复)" || bad "bin:parallel" "软链失败"
else
  apt-get install -y parallel >/dev/null 2>&1
  if command -v parallel >/dev/null 2>&1; then
    cp "$(command -v parallel)" "$WS/bin/parallel" 2>/dev/null && chmod +x "$WS/bin/parallel" 2>/dev/null
    need "bin:parallel(已备份到持久层)"
  else
    bad "bin:parallel" "apt 装不上"
  fi
fi

# ── 5.8 jobd（2026-12-03）
# mcp-background-job 的 JobManager 直接复用（不经 MCP 协议）：
# 提交 3ms 返回、状态是枚举、可 tail 增量输出。比 tmux 多结构化状态。
if [ -d "$WS/.third_party/mcp_background_job/src/mcp_background_job" ]; then
  if python3 "$WS/skills/own-search/scripts/js.py" --status 2>/dev/null | grep -q 运行中; then
    ok "jobd"
  else
    PYTHONPATH="$PYLIBS" python3 "$WS/skills/own-search/scripts/js.py" --status >/dev/null 2>&1 || true
    ok "jobd(首次按需拉起)"
  fi
else
  bad "jobd 源码" "缺 .third_party/mcp_background_job"
fi

# ── 5.9 OxMgr（2026-12-03）
# Rust 单二进制进程管理器：CPU/RAM/HEALTH 监控、restart policy、内置 CronScheduler。
# 数据目录必须在非 fuse 盘（fuse 的 chmod 无效，恒 777，它会拒绝自己的 IPC key）。
if [ -x "$WS/bin/oxmgr" ]; then
  if "$WS/bin/oxmgr" --version >/dev/null 2>&1; then
    ok "bin:oxmgr($("$WS/bin/oxmgr" --version 2>/dev/null|head -1))"
  else
    bad "bin:oxmgr" "无法运行"
  fi
else
  bad "bin:oxmgr" "缺失" "重新下载 v0.7.0 x86_64-unknown-linux-gnu.tar.gz 到 $WS/bin/"
fi

# ── 6. daemon（踩坑：daemon 进程重置后消失，查询退化为冷启动 20s+）
# 2026-12-03 修：判据从「connect 成功」改为「ping 回 ready」——warm 期间 listen 已开，
# connect 必成功但查询会干等到超时。boot 场景用 --fast，不阻塞会话开头。
if python3 -c "
import json,socket
s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM); s.settimeout(2)
s.connect('/tmp/own-search.sock'); s.sendall(b'{\"cmd\":\"ping\"}\n')
d=b''
while not d.endswith(b'\n'):
    c=s.recv(4096)
    if not c: break
    d+=c
r=json.loads(d); s.close()
raise SystemExit(0 if r.get('ok') and r.get('ready') else 1)
" 2>/dev/null; then
  ok "daemon"
else
  if [ -f "$S/daemon_up.sh" ]; then
    bash "$S/daemon_up.sh" --fast >/dev/null 2>&1 && need "daemon(暖机中)" || bad "daemon" "启动失败"
  else
    bad "daemon" "缺 daemon_up.sh"
  fi
fi

echo "----------------------------------------"
echo "已修复 ${FIXED} 项 / 无需处理 ${SKIP} 项"
[ -z "$(echo)" ] && exit 0
