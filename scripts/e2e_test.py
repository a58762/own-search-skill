#!/usr/bin/env python3
"""e2e_test.py —— 端到端实测：不测"文件在不在"，测"真跑起来结果对不对"。

与 selftest.sh 的分工：
  selftest.sh  = 单元断言（文件存在、函数签名、字符串匹配）—— 快，但会自欺
  e2e_test.py  = 功能实测（每个源真抓一次、每种检索真查一次）—— 慢，但说实话

输出：每一项 PASS / FAIL + 实测数字，最后给失败清单。
"""
import concurrent.futures as cf
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
S = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
env = dict(os.environ, PYTHONPATH="/opt/toolchain/pylibs:" + os.environ.get("PYTHONPATH", ""))

results = []


def rec(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name:<34}{detail}", flush=True)


# ── 1. 每个源真抓一次（最快暴露源失效）────────────────────────
def check_sources():
    print("\n=== 1. 全部源逐个实抓 ===", flush=True)
    import local_search as L

    def one(name):
        kind, url = L.SOURCES[name][1], L.SOURCES[name][2]
        try:
            raw = L.get(url, timeout=20)
            rows = L.parse_api(name, raw) if kind == "api" else L.parse_rss(raw)
            if rows:
                return name, len(rows), ""
            # 空 feed 不等于坏：arXiv 的 RSS 当天无新论文时只有 channel 无 item（实测 892B）
            if b"<channel" in raw or b"<feed" in raw:
                return name, -1, "empty-feed(合法)"
            return name, 0, "解析 0 条"
        except Exception as e:
            return name, 0, f"{type(e).__name__}: {str(e)[:40]}"

    names = list(L.SOURCES)
    # 有代理镜像兜底的源：直连失败不算死。
    # 注意别名不总是一一对应：zdnet_kr 的镜像是 zdnetkr_r2j（少了下划线），
    # 所以统一去掉下划线再比，曾因死板替换导致 zdnet_kr 被误判为失败。
    def norm(x):
        return x.replace("_r2j", "").replace("_", "")
    mirrored = {norm(n) for n in names if n.endswith("_r2j")}
    good = empty = fallback = bad = 0
    fails = []
    with cf.ThreadPoolExecutor(8) as ex:
        for name, n, err in ex.map(one, names):
            if n > 0:
                good += 1
            elif n == -1:
                empty += 1
            elif norm(name) in mirrored:
                fallback += 1
            else:
                bad += 1
                fails.append((name, n, err))
    rec("源可用率", bad == 0,
        f"{good} 可用 / {empty} 空feed / {fallback} 有代理兜底 / {bad} 失败")
    for f in fails[:12]:
        print(f"       ✗ {f[0]:<18}{f[2]}", flush=True)
    return fails


# ── 2. 四种检索模式真查 ──────────────────────────────
def check_modes():
    print("\n=== 2. 四种检索模式 ===", flush=True)
    for mode in ("hybrid", "sem", "bm25", "chunk"):
        try:
            t0 = time.time()
            r = subprocess.run([PY, "s.py", "Linux", "--mode", mode],
                               capture_output=True, text=True, timeout=90, env=env, cwd=S)
            el = (time.time() - t0) * 1000
            ok = "===" in r.stdout and "未命中" not in r.stdout
            n = r.stdout.count("\n") // 2 if ok else 0
            rec(f"检索 {mode}", ok, f"{el:.0f}ms")
        except Exception as e:
            rec(f"检索 {mode}", False, str(e)[:40])


# ── 3. rerank ────────────────────────────────────
def check_rerank():
    print("\n=== 3. rerank ===", flush=True)
    try:
        r = subprocess.run([PY, "local_search.py", "sem-chunk", "ransomware", "--rerank"],
                           capture_output=True, text=True, timeout=180, env=env, cwd=S)
        ok = "===" in r.stdout
        rec("sem-chunk --rerank", ok, r.stderr.strip()[:40] if not ok else "")
    except Exception as e:
        rec("sem-chunk --rerank", False, str(e)[:40])


# ── 4. chunk-index 幂等 ───────────────────────────
def check_chunk_idempotent():
    """只做不变量检查，不实际重跑 chunk-index。

    ⚠️ 教训（2026-12-02）：原实现直接调用 `chunk-index` 来验证幂等，
    而 chunk-index 会 DELETE 旧块并重建——连带把 42587 条 chunk_vectors 全删了，
    导致后续 chunk / rerank 全体"未命中"。**测试不能有破坏性副作用。**
    改为只读检查：块数 > 0、向量数 == 块数、无孤儿向量。
    """
    print("\n=== 4. 索引不变量（只读，不改数据）===", flush=True)
    import sqlite3
    db = "/sandbox/workspace/.own-search/index.db"
    c = sqlite3.connect(db, timeout=30)
    chunks = c.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    vecs = c.execute("SELECT COUNT(*) FROM chunk_vectors").fetchone()[0]
    orphan = c.execute(
        "SELECT COUNT(*) FROM chunk_vectors WHERE chunk_id NOT IN (SELECT id FROM chunks)"
    ).fetchone()[0]
    docs = c.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
    rec("块数 > 0", chunks > 0, f"{chunks} 块")
    rec("块向量齐全", vecs == chunks, f"{vecs}/{chunks}")
    rec("无孤儿向量", orphan == 0, f"{orphan} 条")
    rec("文档数 > 0", docs > 0, f"{docs} 篇")


# ── 5. daemon 冷热对比 ────────────────────────────
def check_daemon():
    print("\n=== 5. daemon ===", flush=True)
    try:
        r = subprocess.run([PY, "s.py", "--status"], capture_output=True, text=True, timeout=20, env=env, cwd=S)
        rec("daemon 存活", "运行中" in r.stdout, r.stdout.strip()[:44])
    except Exception as e:
        rec("daemon 存活", False, str(e)[:40])


# ── 6. 正文率（rss2json 的坑：content 可能只是摘要）──────────
def check_body():
    print("\n=== 6. 正文质量 ===", flush=True)
    import sqlite3
    c = sqlite3.connect("/sandbox/workspace/.own-search/index.db")
    tot = c.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
    ok = c.execute("SELECT COUNT(*) FROM docs WHERE LENGTH(body)>800").fetchone()[0]
    thin = c.execute("SELECT COUNT(*) FROM docs WHERE LENGTH(body) BETWEEN 200 AND 800").fetchone()[0]
    proxy = c.execute("""SELECT COUNT(*) FROM docs WHERE LENGTH(body)<=800
                         AND (source LIKE '%r2j%' OR source LIKE 'reddit%')""").fetchone()[0]
    rec("正文 >800 字占比", ok * 100 // max(1, tot) >= 60, f"{ok}/{tot} = {ok*100//max(1,tot)}%")
    rec("代理源薄正文数", True, f"{proxy} 条只有摘要（需补抓）")


def main():
    print("=== own-search 端到端实测 ===\n", flush=True)
    fails_src = check_sources()
    check_modes()
    check_rerank()
    check_chunk_idempotent()
    check_daemon()
    check_body()

    print("\n" + "=" * 56)
    bad = [r for r in results if not r[1]]
    print(f"通过 {len(results)-len(bad)} / 失败 {len(bad)}")
    if bad:
        print("\n失败清单：")
        for n, _, d in bad:
            print(f"  ✗ {n}  {d}")
    if fails_src:
        print(f"\n源失败 {len(fails_src)} 个：")
        for f in fails_src:
            print(f"  ✗ {f[0]}  {f[2]}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
