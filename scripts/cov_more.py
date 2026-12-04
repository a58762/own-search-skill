#!/usr/bin/env python3
"""cov_more.py —— 覆盖率补测：异常分支、可选后端、daemon 客户端、argparse 全分支。

cov_net.py 覆盖正常路径；这里用「故障注入 + 环境切换 + 全子命令」把剩余可达行吃掉。
不可达的（可选依赖缺失 / __main__）在源码里用 pragma: no cover 标注并写明理由。
"""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import types
from unittest import mock

os.environ["OWN_SEARCH_DB"] = "/tmp/cov_test.db"
S = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, S)
import local_search as L  # noqa: E402

fails = []


def t(name, fn):
    try:
        fn()
        print(f"  PASS {name}")
    except Exception as e:
        fails.append((name, type(e).__name__, str(e)[:160]))
        print(f"  FAIL {name}: {type(e).__name__}: {str(e)[:110]}")


def ns(**kw):
    return types.SimpleNamespace(**kw)


print("=== 可选后端：Harrier 回退 ===")


def harrier():
    old = L.GEMMA_DIR
    L.GEMMA_DIR = "/nonexistent_gemma_dir"
    try:
        m = L._model()
        v = list(m.embed(["harrier fallback test"]))[0]
        assert len(v) > 0, "空向量"
    finally:
        L.GEMMA_DIR = old


t("Harrier 回退分支", harrier)

print("=== daemon 客户端路径 ===")


def daemon_paths():
    subprocess.run(["bash", os.path.join(S, "daemon_up.sh"), "--fast"],
                   capture_output=True, timeout=180)
    end = time.time() + 90
    while time.time() < end:
        try:
            if L._daemon("ping", "", 0):
                break
        except Exception:
            pass
        time.sleep(0.5)
    r1 = L._daemon("search", "linux", 3)
    # _daemon 返回整条响应 dict（含 ok/rows），不是 list —— 原断言写错了
    assert isinstance(r1, dict) and isinstance(r1.get("rows"), list), f"_daemon 返回 {type(r1)}"
    r2 = L._pick("search", "linux", 3, lambda: [{"title": "local", "url": "u", "score": 1}])
    assert isinstance(r2, list)
    # daemon 不通时的降级分支：指向一个不存在的 socket
    old = L.SOCK
    L.SOCK = "/tmp/definitely-not-a-socket-" + str(os.getpid())
    try:
        assert L._daemon("ping", "", 0) is None
        r3 = L._pick("sem", "x", 3, lambda: [{"title": "fallback", "url": "u", "score": 1}])
        assert r3 and r3[0]["title"] == "fallback"
    finally:
        L.SOCK = old


t("daemon 客户端 + 降级", daemon_paths)

print("=== 检索分支 ===")
t("cmd_search 无命中（LIKE 回退）", lambda: L.cmd_search(ns(query="zzzz_no_such_token_zzzz", limit=3)))


class FakeCursor:
    """第一次 execute 抛 OperationalError（模拟 FTS 语法/损坏），之后返回空。"""
    def __init__(self):
        self.n = 0

    def execute(self, *a, **k):
        self.n += 1
        if self.n == 1:
            raise sqlite3.OperationalError("fts boom")
        return self

    def fetchall(self):
        return []


t("_do_search FTS 异常回退", lambda: L._do_search(FakeCursor(), "x y", 3))

print("=== dedup 分支 ===")


def dedup_all():
    c = L.conn()
    c.execute("DELETE FROM docs WHERE url LIKE 'http://dup/%'")
    c.execute("INSERT INTO docs(source,title,url,body,ts) VALUES('t','Completely Distinct Title One','http://dup/1','b',datetime('now'))")
    c.commit()
    L.cmd_dedup(ns())  # 无重复分支
    c.execute("INSERT INTO docs(source,title,url,body,ts) VALUES('t2','Completely   Distinct Title One!','http://dup/2','b',datetime('now'))")
    c.commit()
    L.cmd_dedup(ns())            # 有重复、只报告
    L.cmd_dedup(ns(delete=True))  # 真的有删


t("dedup 三分支", dedup_all)

print("=== 嵌入失败回退 ===")


class BadModel:
    def embed(self, texts, **k):
        raise RuntimeError("model boom")


def embed_fail():
    c = L.conn()
    c.execute("DELETE FROM vectors")
    c.commit()
    with mock.patch.object(L, "_model", lambda: BadModel()):
        L.cmd_embed(ns(limit=3))


t("cmd_embed 失败逐条重试", embed_fail)


def chunk_embed_fail():
    c = L.conn()
    c.execute("DELETE FROM chunk_vectors")
    c.commit()
    with mock.patch.object(L, "_model", lambda: BadModel()):
        try:
            L.cmd_chunk_embed(ns(limit=4))
        except SystemExit:
            pass


t("cmd_chunk_embed 失败分支", chunk_embed_fail)

# 复原：失败注入把 vectors/chunk_vectors 删了，后续套件需要真实向量
try:
    L.cmd_embed(ns(limit=0))
    L.cmd_chunk_embed(ns(limit=0))
except Exception:
    pass

print("=== index 分支（失败源 / 指定不存在源 / 304）===")


def index_branches():
    L.SOURCES = dict(L.SOURCES)
    L.SOURCES["bad"] = ("坏源", "rss", "http://127.0.0.1:9/nope")
    L.cmd_index(ns(source="bad", fetch_body=False, body_limit=0, workers=1))
    L.cmd_index(ns(source="no_such_source_name", fetch_body=False, body_limit=0, workers=1))


t("index 失败源/未知源", index_branches)

print("=== 边界 ===")
t("split_chunks size/overlap 极端", lambda: (
    L.split_chunks("a" * 500, 100, 200),
    L.split_chunks("b" * 50, 10, 0),
    L.split_chunks("", 100, 10)))
t("_clean_md 三种前缀", lambda: (
    L._clean_md("```\ncode\n```"),
    L._clean_md("---\ntitle: x\n---\nbody"),
    L._clean_md("plain text")))
t("parse_rss 无 link 的条目被丢弃", lambda: L.parse_rss(b"<rss><channel><item><title>x</title></item></channel></rss>"))
t("parse_api 未知结构返回空", lambda: L.parse_api("x", b'{"foo":1}'))
t("cmd_map 完全失败分支", lambda: L.cmd_map(ns(url="http://127.0.0.1:9", limit=3)))

print("=== argparse 全子命令 ===")
SUBS = [
    ["stats"], ["search", "linux", "--limit", "2"], ["sem", "linux", "--limit", "2"],
    ["hybrid", "linux", "--limit", "2"], ["sem-chunk", "linux", "--limit", "2"],
    ["map", "http://127.0.0.1:9", "--limit", "1"], ["crawl", "http://127.0.0.1:9", "--limit", "1", "--depth", "0"],
    ["dedup"], ["chunk-index"], ["embed", "--limit", "1"], ["chunk-embed", "--limit", "1"],
    ["index", "--source", "no_such", "--workers", "1"],
]
for argv in SUBS:
    with mock.patch.object(sys, "argv", ["local_search.py"] + argv):
        try:
            L.main()
        except SystemExit:
            pass
print(f"  PASS argparse {len(SUBS)} 个子命令")

print(f"---- {len(fails)} fail")
for f in fails:
    print("  ", f)
sys.exit(1 if fails else 0)
