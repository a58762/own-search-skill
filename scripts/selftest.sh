#!/usr/bin/env bash
# own-search 自检：验证技能脱离 pua-pro 后仍能独立工作
# 用法：bash scripts/selftest.sh
set -u
cd "$(dirname "$0")/.." || exit 4
SELF=$(pwd)

# 2026-12-03：/usr/local/bin 属易失层，沙箱重置后 parallel 会消失（实测一天丢两次）。
# selftest 可能在 heal 之外被单独调用，这里自己从持久层补一下，避免误报失败。
if ! command -v parallel >/dev/null 2>&1 && [ -x /sandbox/workspace/bin/parallel ]; then
  ln -sf /sandbox/workspace/bin/parallel /usr/local/bin/parallel 2>/dev/null
fi
PASS=0
FAIL=0

ok()   { echo "  ok   $1"; PASS=$((PASS+1)); }
bad()  { echo "  FAIL $1"; FAIL=$((FAIL+1)); }

t() {  # t <描述> <命令>
  if eval "$2" >/dev/null 2>&1; then ok "$1"; else bad "$1"; fi
}

echo "=== 1. 文件完整性 ==="
for f in SKILL.md README.md CHANGELOG.md LICENSE references/local-index.md \
         scripts/local_search.py scripts/setup_models.sh scripts/refresh.sh \
         scripts/bench_one.py scripts/qwen3_emb.py scripts/source_check.py; do
  [ -f "$SELF/$f" ] && ok "存在 $f" || bad "缺失 $f"
done

echo "=== 2. 语法 ==="
for f in scripts/*.py; do
  python3 -c "import ast,sys;ast.parse(open('$SELF/$f').read())" 2>/dev/null && ok "语法 $(basename $f)" || bad "语法 $(basename $f)"
done
for f in scripts/*.sh; do
  bash -n "$SELF/$f" && ok "语法 $(basename $f)" || bad "语法 $(basename $f)"
done

echo "=== 3. 独立性（不依赖 pua-pro 状态目录）==="
grep -q '\.pua' "$SELF/scripts/local_search.py" && bad "local_search.py 仍引用 .pua 路径" || ok "local_search.py 不引用 .pua"
t "数据目录可自定义" "grep -q OWN_SEARCH_DB '$SELF/scripts/local_search.py'"

echo "=== 4. 下载器（可移植性）==="
if [ -x "$SELF/scripts/aria2c-real" ]; then
  t "aria2c 便携包可用" "'$SELF/scripts/aria2c' --version"
else
  echo "  skip aria2c 未生成（新机器跑: bash scripts/get_aria2.sh）"
fi

echo "=== 5. 模型与索引（可选，缺了只提示不打失败）==="
MD="${PUA_GEMMA_DIR:-/sandbox/workspace/models/embeddinggemma300}"
if [ -f "$MD/onnx/model_q4.onnx" ]; then ok "语义模型已就绪"; else echo "  skip 语义模型未安装（bash scripts/setup_models.sh）"; fi
DBP="${OWN_SEARCH_DB:-/sandbox/workspace/.own-search/index.db}"
if [ -f "$DBP" ]; then
  N=$(python3 -c "import sqlite3;print(sqlite3.connect('$DBP').execute('select count(*) from docs').fetchone()[0])" 2>/dev/null || echo 0)
  [ "$N" -gt 0 ] && ok "索引有 $N 条文档" || bad "索引为空"
else
  echo "  skip 索引未建立（python3 scripts/local_search.py index）"
fi

echo "=== 6. 常驻服务（可选，未启动则跳过）==="
for f in scripts/search_daemon.py scripts/daemon_up.sh scripts/s.py; do
  [ -f "$SELF/$f" ] && ok "存在 $(basename $f)" || bad "缺失 $(basename $f)"
done
if python3 "$SELF/scripts/s.py" --status >/dev/null 2>&1; then
  t "s.py 能连通 daemon" "python3 '$SELF/scripts/s.py' --status"
else
  echo "  skip daemon 未启动（bash scripts/daemon_up.sh 可提速 40-65 倍）"
fi

echo "=== 7. 分块与去重（2026-12-01 新增）==="
for f in scripts/chunk_bench.py scripts/chunk_embed_fast.py; do
  [ -f "$SELF/$f" ] && ok "存在 $(basename $f)" || bad "缺失 $(basename $f)"
done
if [ -f "$DBP" ]; then
  NCH=$(python3 -c "import sqlite3;print(sqlite3.connect('$DBP').execute('select count(*) from chunks').fetchone()[0])" 2>/dev/null || echo 0)
  NCV=$(python3 -c "import sqlite3;print(sqlite3.connect('$DBP').execute('select count(*) from chunk_vectors').fetchone()[0])" 2>/dev/null || echo 0)
  if [ "$NCH" -gt 0 ]; then
    ok "已分块 $NCH 块 / 已向量化 $NCV"
  else
    echo "  skip 未分块（python3 scripts/local_search.py chunk-index）"
  fi
fi
t "dedup 子命令可用" "python3 '$SELF/scripts/local_search.py' dedup"

echo "=== 8. CLI 接口 ==="
t "stats 子命令可用" "python3 '$SELF/scripts/local_search.py' stats"
t "未知子命令返回非零" "! python3 '$SELF/scripts/local_search.py' nosuchcmd"

echo "=== 9. RSS 解析器兼容三种方言（v1.6）==="
t "parse_rss 支持 RDF(RSS 1.0) 命名空间" "python3 -c \"
import sys; sys.path.insert(0,'$SELF/scripts')
from local_search import parse_rss
x=b'<rdf:RDF xmlns:rdf=\\\"http://www.w3.org/1999/02/22-rdf-syntax-ns#\\\" xmlns=\\\"http://purl.org/rss/1.0/\\\"><item><title>T</title><link>https://x/1</link><description>D</description></item></rdf:RDF>'
assert len(parse_rss(x))==1\""
t "parse_rss 支持 Atom" "python3 -c \"
import sys; sys.path.insert(0,'$SELF/scripts')
from local_search import parse_rss
x=b'<feed xmlns=\\\"http://www.w3.org/2005/Atom\\\"><entry><title>T</title><link href=\\\"https://x/1\\\"/><summary>D</summary></entry></feed>'
assert len(parse_rss(x))==1\""
t "parse_rss 支持 RSS 2.0" "python3 -c \"
import sys; sys.path.insert(0,'$SELF/scripts')
from local_search import parse_rss
x=b'<rss><channel><item><title>T</title><link>https://x/1</link><description>D</description></item></channel></rss>'
assert len(parse_rss(x))==1\""

echo "=== 10. 三级降级取内容（v1.6）==="
t "get() 有 TLS 指纹兜底" "grep -q 'curl_cffi' '$SELF/scripts/local_search.py'"
t "get_cond() 同样有三级降级" "grep -A22 'def get_cond' '$SELF/scripts/local_search.py' | grep -q 'impersonate'"
t "完整浏览器头常量存在" "grep -q 'FULL_HEADERS' '$SELF/scripts/local_search.py'"

echo "=== 11. 围攻不可达的 9 个源（v1.6）==="
for k in techpoint dailysocial canaltech zdnet_kr bits44 arxiv_lg slashdot vnexpress tweakers; do
  t "SOURCES 含 $k" "grep -q '\"$k\"' '$SELF/scripts/local_search.py'"
done
t "诊断脚本 diagnose_dead_sources.py 存在" "test -f '$SELF/scripts/diagnose_dead_sources.py'"
t "诊断脚本 deep_diag.py 存在" "test -f '$SELF/scripts/deep_diag.py'"
t "诊断脚本 alt_domains.py 存在" "test -f '$SELF/scripts/alt_domains.py'"
t "无重复定义的 cmd_chunk_index" "python3 -c \"
s=open('$SELF/scripts/local_search.py').read()
assert s.count('def cmd_chunk_index(')==1\""

echo "=== 12. 第三方代抓通路（v1.7：攻破 TCP 层阻断）==="
t "parse_api 支持 rss2json 的 items 结构" "python3 -c \"
import sys; sys.path.insert(0,'$SELF/scripts')
from local_search import parse_api
x=b'{\\\"status\\\":\\\"ok\\\",\\\"items\\\":[{\\\"title\\\":\\\"T\\\",\\\"link\\\":\\\"https://x/1\\\",\\\"content\\\":\\\"<p>D</p>\\\",\\\"pubDate\\\":\\\"2026-12-01\\\"}]}'
r=parse_api('x',x); assert len(r)==1 and r[0]['url']=='https://x/1'\""
t "SOURCES 含 thn_r2j（The Hacker News）" "grep -q '\"thn_r2j\"' '$SELF/scripts/local_search.py'"
t "SOURCES 含 bc_r2j（BleepingComputer）" "grep -q '\"bc_r2j\"' '$SELF/scripts/local_search.py'"
t "SOURCES 含 heise_r2j（Heise）" "grep -q '\"heise_r2j\"' '$SELF/scripts/local_search.py'"
t "SOURCES 含 reddit_prog（Reddit）" "grep -q '\"reddit_prog\"' '$SELF/scripts/local_search.py'"
t "SOURCES 含 hn_r2j（HN 代理）" "grep -q '\"hn_r2j\"' '$SELF/scripts/local_search.py'"
t "SOURCES 含 hfblog_r2j（HuggingFace）" "grep -q '\"hfblog_r2j\"' '$SELF/scripts/local_search.py'"
t "rss2json 源数量 ≥ 15" "python3 -c \"
s=open('$SELF/scripts/local_search.py').read()
assert s.count('api.rss2json.com/v1/api.json')>=15\""

echo "=== 13. 根治项（v1.8：不再每次返工）==="
t "heal.sh 存在" "test -f '$SELF/scripts/heal.sh'"
t "heal.sh 语法正确" "bash -n '$SELF/scripts/heal.sh'"
t "SQLite 已启用 WAL" "python3 -c \"
import sys; sys.path.insert(0,'$SELF/scripts')
from local_search import conn
assert conn().execute('PRAGMA journal_mode').fetchone()[0].lower()=='wal'\""
t "SQLite busy_timeout ≥ 5000" "python3 -c \"
import sys; sys.path.insert(0,'$SELF/scripts')
from local_search import conn
assert conn().execute('PRAGMA busy_timeout').fetchone()[0]>=5000\""
# 2026-12-03 修断言：原用 grep -A26 固定窗口，get() 的 docstring 一加长就误报失败。
# 改成按函数体范围界定（awk 从 def get( 到 def get_cond），不再依赖行数。
t "get() 带抖动退避（random）" "awk '/^def get\\(/,/^def get_cond/' '$SELF/scripts/local_search.py' | grep -q 'random.uniform'"
t "bench_sqlite.py 存在" "test -f '$SELF/scripts/bench_sqlite.py'"
t "bench_ort_threads.py 存在" "test -f '$SELF/scripts/bench_ort_threads.py'"
t "pylibs 持久包含 curl_cffi" "test -f /sandbox/workspace/toolchain-config/pylibs.tar.gz"
# 2026-12-02：hybrid 分支曾被误插进 _chunk_model() 的 return 之后成了死代码，
# 默认模式长期返回空。断言：run() 里必须有 hybrid 分支，且 _chunk_model 后不得跟随 cmd 判断。
t "hybrid 分支在 run() 内（非死代码）" "python3 -c \"
s=open('$SELF/scripts/search_daemon.py').read()
i=s.index('def _chunk_model'); j=s.index('def run(')
assert 'if cmd == \\\"hybrid\\\"' in s[j:i], 'hybrid 分支不在 run() 内'\""
t "daemon 源码无 return 后死代码" "python3 -c \"
s=open('$SELF/scripts/search_daemon.py').read()
assert 'return _W()\n        if cmd' not in s\""

echo "=== 14. 实测出来的坑（v1.9）==="
# 坑1：import random 曾"假添加"——脚本打印 added 但实际没写进文件，
#      导致 get() 里 random.uniform 抛 NameError，canaltech/zdnet_kr 全挂。
t "local_search 真的 import 了 random" "python3 -c \"
import sys; sys.path.insert(0,'$SELF/scripts')
import local_search as L
assert hasattr(L,'random') and hasattr(L.random,'uniform')\""
# 坑2：daemon 只有 MiniLM 分支，chunk 向量换成 gemma 后 cmodel 恒为 None → chunk/rerank 全空
t "daemon 有非 MiniLM 的 chunk 编码器分支" "python3 -c \"
s=open('$SELF/scripts/search_daemon.py').read()
i=s.index('if \\\"MiniLM\\\" in vm')
assert 'else:' in s[i:i+1400]\""
# 坑3：daemon 闲置退出后用户撞冷启动，客户端必须自动拉起
t "s.py 有自动拉起 daemon 逻辑" "grep -q '_autostart' '$SELF/scripts/s.py'"
t "s.py --status 不触发拉起（只读）" "grep -q 'autostart=False' '$SELF/scripts/s.py'"
# 坑4：e2e 曾直接重跑 chunk-index，把 42587 条向量删光。测试不能改数据。
t "e2e 不实际执行 chunk-index（防破坏）" "python3 -c \"
s=open('$SELF/scripts/e2e_test.py').read()
i=s.index('def check_chunk_idempotent'); j=s.index('def check_daemon')
body=s[i:j]
assert 'subprocess' not in body, 'e2e 的 chunk 检查调用了外部命令'\""
t "e2e_test.py 存在" "test -f '$SELF/scripts/e2e_test.py'"
# 坑5（2026-12-02）：_apply_rerank 就地写回导致 idx<i 时读到自己刚覆盖的值，
#       rerank 后 R@1 从 0.767 掉到 0.000。必须先生成副本再替换。
t "rerank 不在原列表上就地写回" "python3 -c \"
s=open('$SELF/scripts/local_search.py').read()
i=s.index('def _apply_rerank'); j=s.index('def cmd_sem_chunk')
body=s[i:j]
assert 'new_head' in body, 'rerank 仍就地改写 head'\""
# heal.sh 自欺：只用 PYTHONPATH 检查会掩盖 .pth 丢失
t "heal.sh 有 .pth 补回分支" "grep -q 'pth 补回' '$SELF/scripts/heal.sh'"
t "rss2json 正文上限 ≥ 8000" "python3 -c \"
s=open('$SELF/scripts/local_search.py').read()
assert '[:8000]' in s\""
t "bench_modes.py 存在" "test -f '$SELF/scripts/bench_modes.py'"

echo "=== 15. 环境与命令安全（v1.11）==="
t "env_doctor.sh 存在" "test -f '$SELF/scripts/env_doctor.sh'"
t "env_doctor 语法正确" "bash -n '$SELF/scripts/env_doctor.sh'"
t "safe.sh 存在" "test -f '$SELF/scripts/safe.sh'"
t "safe.sh 语法正确" "bash -n '$SELF/scripts/safe.sh'"
# 关键：safe.sh kill 必须排除自身与 shell，否则会自杀（本会话踩过）
t "safe.sh kill 不会自杀" "bash '$SELF/scripts/safe.sh' kill 'zzz_no_such_proc_zzz' 2>&1 | grep -q '已排除自身'"
# 2026-12-02：长任务的真正解法是 tmux（主命令 0.015s 返回），不是 setsid nohup
t "tmux 可用" "/sandbox/workspace/bin/tmux -V >/dev/null 2>t "tmux 可用" "command -v tmux >/dev/null"1 || command -v tmux >/dev/null"
t "safe.sh 有 tx（tmux）模式" "grep -q 'tx)' '$SELF/scripts/safe.sh'"
t "safe.sh 有 txwait 模式" "grep -q 'txwait)' '$SELF/scripts/safe.sh'"
# .pth 在非持久层，一天会丢多次；wrapper 自带 PYTHONPATH 不依赖它
t "bin/py wrapper 存在且可执行" "test -x /sandbox/workspace/bin/py"
t "wrapper 不依赖 .pth 也能 import" "/sandbox/workspace/bin/py -c 'import onnxruntime'"
t "tmux 里 wrapper 可用" "bash '$SELF/scripts/_tx_test.sh'"
# 2026-12-02：结构化 argv 不经过 shell，特殊字符不丢
t "safe.py 存在" "test -f '$SELF/scripts/safe.py'"
t "safe.py kill 不自杀" "python3 '$SELF/scripts/safe.py' kill 'zzz_nomatch' 2>&1 | grep -q '已排除自身'"
# 2026-12-03：ps 无参曾直接 IndexError；系统目录闸门与 killpid 是本轮新增能力
t "safe.py ps 无参不崩" "python3 '$SELF/scripts/safe.py' ps >/dev/null 2>&1"
t "safe.py 有 killpid 模式" "grep -q 'killpid' '$SELF/scripts/safe.py'"
t "safe.py 系统目录 --force 闸门" "grep -q 'SYS_EXE_DIRS' '$SELF/scripts/safe.py'"
t "safe.py 内置 sleep infinity 保护" "grep -q 'sleep infinity' '$SELF/scripts/safe.py'"
t "safe_selftest 存在" "test -f '$SELF/scripts/safe_selftest.py'"
# 2026-12-03 对抗/静态检查固化（对应本轮修的 9 个真 bug）
t "无重复定义（check_no_dup）" "python3 '$SELF/scripts/check_no_dup.py' '$SELF/scripts/local_search.py' '$SELF/scripts/search_daemon.py' >/dev/null"
t "local_search._links 已实现" "grep -q '^def _links' '$SELF/scripts/local_search.py'"
t "get() 有总预算参数 budget" "grep -q 'def get(url, timeout=20, retries=2, budget=None)' '$SELF/scripts/local_search.py'"
t "daemon 单请求上限 MAX_REQ_BYTES" "grep -q 'MAX_REQ_BYTES' '$SELF/scripts/search_daemon.py'"
t "daemon listen backlog 128" "grep -q 'srv.listen(128)' '$SELF/scripts/search_daemon.py'"
t "daemon reload 在 handle 中分发" "awk '/def handle/,/def _sem_rows/' '$SELF/scripts/search_daemon.py' | grep -q 'cmd == \"reload\"'"
t "对抗测试脚本存在" "test -f '$SELF/scripts/adversarial_test.py'"
t "环境变量坏值不崩 import" "PUA_EMB_BATCH=abc PUA_CHUNK_SIZE=xx python3 '$SELF/scripts/local_search.py' --help >/dev/null"
# 2026-12-03 第三轮：fuzz / 数据不变量 / 分层就绪 / rerank 结论
t "fuzz 脚本存在" "test -f '$SELF/scripts/fuzz_pure.py'"
t "fuzz 200 轮零崩溃" "PYTHONPATH=/opt/toolchain/pylibs timeout 120 python3 '$SELF/scripts/fuzz_pure.py' 200 >/dev/null 2>&1"
t "数据不变量 17 项" "timeout 120 python3 '$SELF/scripts/audit_data.py' >/dev/null 2>&1"
t "daemon 分层 ready" "grep -q 'chunk_ready' '$SELF/scripts/search_daemon.py'"
t "rerank 喂块全文并截断 1024" "grep -q '\[:1024\]' '$SELF/scripts/local_search.py'"
t "bench 标注样本分辨率" "grep -q '分辨率' '$SELF/scripts/bench_modes.py'"
t "Python argv 特殊字符不丢" "bash '$SELF/scripts/_argv_test.sh' | grep -q ARGV_OK"
t "文档记录 structured-argv 结论" "grep -q 'structured-argv' '$SELF/CHANGELOG.md'"
# tmux 由 apt 装，重置会丢；可移植副本必须常驻
t "可移植 tmux 存在" "test -x /sandbox/workspace/bin/tmux"
t "可移植 tmux 远行" "/sandbox/workspace/bin/tmux -V >/dev/null 2>&1"
t "safe.sh 用 TMUX 变量" "grep -q 'TMUX_BIN' '$SELF/scripts/safe.sh'"
t "safe.py 用 TMUX 常量" "grep -q 'TMUX = ' '$SELF/scripts/safe.py'"
# 2026-12-03：穷尽 2026 新软件后的结论
t "GNU parallel 可用" "command -v parallel >/dev/null"
t "parallel 有结构化 joblog" "cd /dev/shm && rm -f zz_jl.log && printf '1\\n' | parallel --joblog zz_jl.log 'true' >/dev/null 2>&1; grep -q Exitval zz_jl.log"
t "文档记录 11 个候选清单" "grep -q 'mcp-background-job' '$SELF/CHANGELOG.md'"

echo "=== 16. jobd：复用 MCP 实现，绕过 MCP 宿主（v1.15）==="
t "jobd.py 存在" "test -f '$SELF/scripts/jobd.py'"
t "js.py 存在" "test -f '$SELF/scripts/js.py'"
t "JobManager 源码在持久层" "test -d /sandbox/workspace/.third_party/mcp_background_job/src/mcp_background_job"
t "jobd 端到端（提交→状态→输出）" "bash '$SELF/scripts/_jobd_test.sh' | grep -q JOBD_TEST_PASS"

echo "=== 17. OxMgr 进程管理器（v1.16）==="
t "oxmgr 二进制可用" "/sandbox/workspace/bin/oxmgr --version >/dev/null 2>&1"
t "ox wrapper 存在" "test -f '$SELF/scripts/ox'"
t "ox wrapper 能起任务并留日志" "bash '$SELF/scripts/ox' run zz_ox 'echo OX_SELFTEST_OK' >/dev/null 2>&1; sleep 4; grep -qa OX_SELFTEST_OK /sandbox/workspace/.own-search/oxlogs/zz_ox.log"
t "s6 是 PID 1" "ps -p 1 -o comm= 2>/dev/null | grep -q s6"
t "文档含 2010-2026 选型表" "grep -q 'OxMgr.*2026.*Rust' '$SELF/CHANGELOG.md'"
t "文档记录 clap#1538 根因" "grep -q 'clap-rs/clap#1538' '$SELF/CHANGELOG.md'"
t "wrapper 用 bash -c 整串包裹" "grep -q 'bash -c' '$SELF/scripts/ox'"
t "wrapper 用 { ;} 包裹多条命令" "grep -q '{ \$CMD; }' '$SELF/scripts/ox'"
t "wrapper run 前先 delete" "grep -q 'delete \"\$NAME\"' '$SELF/scripts/ox'"
t "ox 多行输出不丢" "bash '$SELF/scripts/ox' run zz_multi 'echo M1; echo M2; echo M3' >/dev/null 2>&1; sleep 5; [ \$(grep -c '^M' /sandbox/workspace/.own-search/oxlogs/zz_multi.log 2>/dev/null) -ge 3 ]"
t "ox hist 持久历史可用" "bash '$SELF/scripts/ox' run zz_hist 'echo H' >/dev/null 2>&1; sleep 3; bash '$SELF/scripts/ox' hist 10 | grep -q zz_hist"
t "process-compose 可用" "/sandbox/workspace/bin/process-compose version 2>&1 | grep -q 'Version:'"
t "hivemind 可用" "/sandbox/workspace/bin/hivemind --help 2>&1 | grep -q Hivemind"
t "文档含实测对比数字" "grep -q '18ms' '$SELF/CHANGELOG.md'"
t "文档已纠正 process-compose 结论" "grep -q 'detached' '$SELF/CHANGELOG.md'"
t "process-compose 支持 -D" "/sandbox/workspace/bin/process-compose up --help 2>&1 | grep -q 'detached'"

echo "-----------------------------------"
echo "通过 $PASS / 失败 $FAIL"
[ "$FAIL" -eq 0 ] && exit 0 || exit 1
