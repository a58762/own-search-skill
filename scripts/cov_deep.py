#!/usr/bin/env python3
"""cov_deep.py —— 覆盖率收尾：本地检索内核、chunk 批量、rerank 边界、无 DB。

覆盖 cov_net/cov_more/cov_edge 都没走到的可达分支：
  · _do_sem / _do_hybrid / _cosine_top 本地实现（daemon 在跑时 CLI 会走 daemon，这些行永远不走）
  · split_chunks 多段落 / 长段 / 空段
  · _do_sem_chunk 缺 meta / 缺 cid2text / 传 model
  · cmd_chunk_embed 无待办 + pending flush（>256）
  · _apply_rerank 空 rows / 空 passages / 模型异常
  · EMB_MODEL_TAG / _query_prefix 的 Harrier 分支
  · cmd_search 无 DB / FTS 异常
"""
import os
import sqlite3
import sys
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


c = L.conn()
print("=== 本地检索内核（绕过 daemon）===")
if not c.execute("SELECT count(*) FROM vectors").fetchone()[0]:
    L.cmd_embed(ns(limit=0))   # 前面套件可能清空过向量，先补齐否则 _do_sem 直接返回 []
t("_do_sem 本地", lambda: L._do_sem(c, "vector", 3))
t("_do_hybrid 本地", lambda: L._do_hybrid(c, "daemon", 3))
t("_cosine_top 空向量表", lambda: L._cosine_top([0.1] * 768, [], 3))

print("=== split_chunks ===")


def split_all():
    txt = "短段一。\n\n" + ("长" * 350) + "\n\n" + "短段二。\n\n" + ("尾" * 120)
    out = L.split_chunks(txt)
    assert any(len(x) >= 50 for x in out), out
    L.split_chunks("a" * 1000, 100, 200)


t("split_chunks 多段落/长段", split_all)

print("=== _do_sem_chunk 分支 ===")


def chunk_no_meta():
    rows = L._do_sem_chunk(c, "chunk", 3)  # 不传 meta/cid2text → 走逐条查库
    assert isinstance(rows, list)
    if rows:
        assert "snippet" in rows[0]


t("_do_sem_chunk 缺 meta/cid2text", chunk_no_meta)


def chunk_with_model():
    m = L._model()
    rows = L._do_sem_chunk(c, "chunk", 3, model=m)
    assert isinstance(rows, list)


t("_do_sem_chunk 传 model", chunk_with_model)

print("=== rerank 边界 ===")
t("_apply_rerank 空 rows", lambda: L._apply_rerank("q", []))
t("_apply_rerank topn=0（空 passages）", lambda: L._apply_rerank("q", [{"title": "a"}], topn=0))


def rerank_model_fail():
    class Bad:
        @classmethod
        def get(cls):
            raise RuntimeError("reranker boom")
    with mock.patch.object(L, "_Reranker", Bad):
        out = L._apply_rerank("q", [{"title": "a", "_full": "x"}])
        assert isinstance(out, list) and "_full" not in out[0]


t("_apply_rerank 模型异常回退", rerank_model_fail)

print("=== chunk-embed 批量（flush > 256）===")


def bulk_chunks():
    c.execute("INSERT OR IGNORE INTO docs(source,title,url,body,ts) VALUES('bulk','Bulk host','http://bulk/host','x',datetime('now'))")
    did = c.execute("SELECT id FROM docs WHERE url='http://bulk/host'").fetchone()[0]
    c.execute("DELETE FROM chunk_vectors WHERE chunk_id IN (SELECT id FROM chunks WHERE doc_id=?)", (did,))
    c.execute("DELETE FROM chunks WHERE doc_id=?", (did,))
    for i in range(300):
        c.execute("INSERT INTO chunks(doc_id,ord,text) VALUES(?,?,?)",
                  (did, i, f"bulk chunk {i} about storage engines and indexing"))
    c.commit()
    L.cmd_chunk_embed(ns(limit=0))
    n = c.execute("SELECT count(*) FROM chunk_vectors WHERE chunk_id IN (SELECT id FROM chunks WHERE doc_id=?)", (did,)).fetchone()[0]
    assert n >= 300, f"只写入 {n} 条"


t("cmd_chunk_embed 300 块（触发 flush）", bulk_chunks)


def no_todo():
    L.cmd_chunk_embed(ns(limit=0))  # 第二次无待办
    L.cmd_embed(ns(limit=0))        # 文档也都有向量


t("chunk-embed/embed 无待办", no_todo)

print("=== 后端标签分支 ===")


def harrier_tags():
    old = L.GEMMA_DIR
    L.GEMMA_DIR = "/nonexistent_gemma"
    try:
        tag = L.EMB_MODEL_TAG()
        q = L._query_prefix()
        assert "Harrier" in tag, tag
        assert isinstance(q, str)
    finally:
        L.GEMMA_DIR = old


t("EMB_MODEL_TAG/_query_prefix Harrier 分支", harrier_tags)

print("=== cmd_search 边界 ===")


def search_no_db():
    with mock.patch.object(L, "DB", "/tmp/none-" + str(os.getpid())):
        L.cmd_search(ns(query="x", limit=3))


t("cmd_search 无 DB", search_no_db)


def search_fts_error():
    class C:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("fts boom")

        def fetchall(self):
            return []

    with mock.patch.object(L, "conn", lambda: C()), \
         mock.patch.object(L, "_pick", lambda *a, **k: []):
        L.cmd_search(ns(query="x", limit=3))


t("cmd_search FTS 异常", search_fts_error)


def sem_hybrid_nohit():
    with mock.patch.object(L, "_pick", lambda *a, **k: []):
        L.cmd_sem(ns(query="x", limit=3))
        L.cmd_hybrid(ns(query="x", limit=3))


t("cmd_sem/cmd_hybrid 未命中", sem_hybrid_nohit)

print("=== crawl 插入异常 ===")


def crawl_insert_fail():
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(("<html><body><article><p>" + "crawl body. " * 40 +
                              "</p></article></body></html>").encode())

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/p"

    # sqlite3.Connection 是 C 类型，不能 patch 方法；用代理对象只拦 INSERT
    class Proxy:
        def __init__(self, real):
            self._r = real

        def execute(self, sql, *a, **k):
            if "INSERT OR IGNORE INTO docs" in sql:
                raise sqlite3.OperationalError("insert boom")
            return self._r.execute(sql, *a, **k)

        def __getattr__(self, n):
            return getattr(self._r, n)

    real_conn = L.conn
    with mock.patch.object(L, "conn", lambda: Proxy(real_conn())):
        L.cmd_crawl(ns(url=url, limit=2, depth=0))
    srv.shutdown()


t("crawl 插入异常被吞", crawl_insert_fail)

print(f"---- {len(fails)} fail")
for f in fails:
    print("  ", f)
sys.exit(1 if fails else 0)
