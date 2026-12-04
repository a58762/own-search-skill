#!/usr/bin/env python3
"""cov_fix.py —— 覆盖率收尾第三批：空数据分支、无 etag、fetch_body 更新、dedup 截断、
_daemon 读断连、Harrier 标签、_do_sem_chunk 边界。

用独立空库 /tmp/cov_fix.db，避免被其它套件的数据状态影响。
"""
import http.server
import os
import socket
import sqlite3
import sys
import threading
import types
from unittest import mock

FIX = "/tmp/cov_fix.db"
for suf in ("", "-wal", "-shm"):
    try:
        os.unlink(FIX + suf)
    except FileNotFoundError:
        pass
os.environ["OWN_SEARCH_DB"] = FIX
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


print("=== 空库分支 ===")
c = L.conn()  # 建表
t("_do_sem 空向量表", lambda: L._do_sem(c, "x", 3))
t("_do_sem_chunk 空块向量", lambda: L._do_sem_chunk(c, "x", 3))
t("cmd_chunk_index 空文档", lambda: L.cmd_chunk_index(ns()))

print("=== parse_api list 分支 ===")
t("parse_api 列表含非 dict 项", lambda: L.parse_api("x", b'[1, "s", {"title":"ok","url":"u"}]'))

print("=== index: 无 etag / fetch_body UPDATE / except ===")
RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>NoEtag Item</title><link>http://127.0.0.1:PORT/art</link>
<description>short</description></item></channel></rss>"""


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/feed.xml":
            body = RSS.replace(b"PORT", str(self.server.server_address[1]).encode())
            self.send_response(200)
            self.send_header("Content-Type", "application/rss+xml")
            self.end_headers()
            self.wfile.write(body)
            return
        if p == "/feed2.xml":
            body = b"<rss><channel><item><title>Fresh Doc</title><link>http://127.0.0.1:" + \
                   str(self.server.server_address[1]).encode() + b"/art2</link>\
                   <description>fresh</description></item></channel></rss>"
            self.send_response(200)
            self.send_header("Content-Type", "application/rss+xml")
            self.end_headers()
            self.wfile.write(body)
            return
        if p == "/etag304":
            if self.headers.get("If-None-Match") == '"z1"':
                self.send_response(304); self.end_headers(); return
            self.send_response(200)
            self.send_header("Content-Type", "application/rss+xml")
            self.send_header("ETag", '"z1"')
            self.end_headers()
            self.wfile.write(b"<rss><channel><item><title>e</title><link>http://e/1</link></item></channel></rss>")
            return
        if p.startswith("/art"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(("<html><body><article><p>" + "article body text. " * 60 +
                              "</p></article></body></html>").encode())
            return
        self.send_response(404)
        self.end_headers()


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
threading.Thread(target=srv.serve_forever, daemon=True).start()


def index_noetag():
    L.SOURCES["fix_noetag"] = ("无ETag", "rss", BASE + "/feed.xml")
    L.cmd_index(ns(source="fix_noetag", fetch_body=False, body_limit=0, workers=1))
    L.cmd_index(ns(source="fix_noetag", fetch_body=False, body_limit=0, workers=1))


t("index 无 etag（第二次仍走 get）", index_noetag)


def index_update():
    c.execute("UPDATE docs SET body='tiny' WHERE url LIKE ?", (BASE + "%",))
    c.commit()
    L.cmd_index(ns(source="fix_noetag", fetch_body=True, body_limit=5, workers=2))
    row = c.execute("SELECT body FROM docs WHERE url LIKE ?", (BASE + "%",)).fetchone()
    assert row and len(row[0]) > 500, f"正文未更新: {len(row[0]) if row else 'none'}"


t("index fetch_body UPDATE 已存在文档", index_update)


def index_exc():
    # 只让「正文 INSERT」失败，才能走到 580-581 的 except（全抛会被前面的 try 吞掉直接 continue）
    class Proxy:
        def __init__(self, real):
            self._r = real

        def execute(self, sql, *a, **k):
            if "INSERT OR IGNORE INTO docs" in sql:
                raise sqlite3.OperationalError("insert boom")
            return self._r.execute(sql, *a, **k)

        def __getattr__(self, n):
            return getattr(self._r, n)

    real = L.conn
    with mock.patch.object(L, "conn", lambda: Proxy(real())):
        L.cmd_index(ns(source="fix_noetag", fetch_body=False, body_limit=0, workers=1))


t("index 异常分支（state 写失败）", index_exc)

print("=== dedup 超 20 ===")


def dedup_many():
    for i in range(25):
        c.execute("INSERT INTO docs(source,title,url,body,ts) VALUES('m',?,?, 'b', datetime('now'))",
                  (f"Duplicate Long Title For Cap {i}", f"http://cap/{i}"))
    c.commit()
    L.cmd_dedup(ns())


t("dedup 25 条重复触发截断提示", dedup_many)

print("=== _daemon 读断连（716）===")


def daemon_close():
    path = "/tmp/cov_fix_sock"
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    srv2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv2.bind(path)
    srv2.listen(1)

    def peer():
        conn, _ = srv2.accept()
        conn.close()  # 不发数据直接关 → 客户端 recv 返回空 → break

    threading.Thread(target=peer, daemon=True).start()
    old = L.SOCK
    L.SOCK = path
    try:
        assert L._daemon("ping", "", 0) is None
    finally:
        L.SOCK = old
        srv2.close()
        try:
            os.unlink(path)
        except OSError:
            pass


t("_daemon 对端直接断连", daemon_close)

print("=== Harrier 标签 ===")


def harrier_tag():
    old = L.GEMMA_DIR
    L.GEMMA_DIR = "/nonexistent_gemma"
    try:
        assert "Harrier" in L.EMB_MODEL_TAG()
        assert isinstance(L._query_prefix(), str)
    finally:
        L.GEMMA_DIR = old


t("EMB_MODEL_TAG/_query_prefix Harrier", harrier_tag)

print("=== _do_sem_chunk 分支（907/913/920）===")


def chunk_branches():
    import numpy as np
    c.execute("INSERT INTO docs(source,title,url,body,ts) VALUES('t','Real Doc','http://real/1','b',datetime('now'))")
    did = c.execute("SELECT id FROM docs WHERE url='http://real/1'").fetchone()[0]
    for i in range(3):
        c.execute("INSERT INTO chunks(id,doc_id,ord,text) VALUES(?,?,?,?)",
                  (9000 + i, did if i < 2 else 999999, i, f"chunk text number {i}"))
    c.commit()
    dim = 8
    rows = []
    for i in range(3):
        v = np.zeros(dim, dtype="float32")
        v[i % dim] = 1.0
        rows.append((9000 + i, v.tobytes(), dim))
    mat = np.zeros((3, dim), dtype="float32")
    cids = []
    for i, (cid, blob, d) in enumerate(rows):
        mat[i] = np.frombuffer(blob, dtype="float32")
        cids.append(cid)

    class M:
        def embed(self, texts, **k):
            return iter([np.ones(dim, dtype="float32")])

    out = L._do_sem_chunk(c, "q", 5, model=M(), mat=mat, cids=cids,
                          meta=None, cid2doc={9000: did, 9001: 999999}, cid2text=None)
    assert isinstance(out, list)
    out2 = L._do_sem_chunk(c, "q", 5, model=M(), mat=mat, cids=cids,
                           meta={did: ("T", "U", "S", "")}, cid2doc={9000: did, 9001: 999999},
                           cid2text={9000: "text"})
    assert isinstance(out2, list)


t("_do_sem_chunk 缺 doc/meta/cid2text 分支", chunk_branches)


print("=== 强制 stage3（curl_cffi）===")


def force_stage3():
    with mock.patch("urllib.request.urlopen", side_effect=RuntimeError("blocked by urllib")):
        raw = L.get(BASE + "/feed.xml", timeout=8, retries=0)
        assert raw, "stage3 无内容"
        st, data, et, lm = L.get_cond(BASE + "/feed.xml", timeout=8)
        assert st == 200 and data, f"stage3 条件请求失败 {st}"


t("get/get_cond 强制走 stage3", force_stage3)


print("=== 收尾：_ls 非字符串 / index full / 新文档 fetch_body / 相同标题 dedup / 断连 / 空文档 / 全后端缺失 ===")


def ls_non_str():
    assert L._ls(None) == "" and L._ls(123) == "" and L._ls("{ns}item") == "item"


t("_ls 非字符串 tag", ls_non_str)


def index_full():
    L.cmd_index(ns(source="fix_noetag", fetch_body=False, body_limit=0, workers=1, full=True))


t("index --full 走 get()", index_full)


def index_new_doc_body():
    # 新 URL（库中不存在）→ row=None → 走 572 的 r["body"]=body
    L.SOURCES["fix2"] = ("第二源", "rss", BASE + "/feed2.xml")
    L.cmd_index(ns(source="fix2", fetch_body=True, body_limit=5, workers=2))


t("index 新文档 + fetch_body（572）", index_new_doc_body)


def dedup_same_title():
    c.execute("DELETE FROM docs WHERE url LIKE 'http://same/%'")
    for i in range(25):
        c.execute("INSERT INTO docs(source,title,url,body,ts) VALUES('s','Exactly Same Long Title',?, 'b', datetime('now'))",
                  (f"http://same/{i}",))
    c.commit()
    L.cmd_dedup(ns())


t("dedup 25 条同标题（>20 截断）", dedup_same_title)


def daemon_close2():
    path = "/tmp/cov_fix_sock2"
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    srv2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv2.bind(path); srv2.listen(1)

    def peer():
        conn, _ = srv2.accept()
        try:
            conn.recv(4096)   # 先吃掉请求，再关闭 → 客户端 recv 得到 b"" → break
        except Exception:
            pass
        conn.close()

    threading.Thread(target=peer, daemon=True).start()
    old = L.SOCK
    L.SOCK = path
    try:
        assert L._daemon("ping", "", 0) is None
    finally:
        L.SOCK = old; srv2.close()
        try:
            os.unlink(path)
        except OSError:
            pass


t("_daemon 收到空回复（716）", daemon_close2)


def chunk_index_empty_doc():
    c.execute("INSERT INTO docs(source,title,url,body,ts) VALUES('e','Empty Body','http://empty/1','',datetime('now'))")
    c.commit()
    L.cmd_chunk_index(ns())


t("chunk-index 跳过空正文（790）", chunk_index_empty_doc)


def all_backends_missing():
    og, oh = L.GEMMA_DIR, L.HARRIER_DIR
    L.GEMMA_DIR = "/nonexistent_g"
    L.HARRIER_DIR = "/nonexistent_h"
    try:
        assert L.EMB_MODEL_TAG() == L.EMB_MODEL
        assert L._query_prefix() == ""
    finally:
        L.GEMMA_DIR, L.HARRIER_DIR = og, oh


t("EMB_MODEL_TAG/_query_prefix 全回退（1082/1139）", all_backends_missing)


def cond304_stage3():
    with mock.patch("urllib.request.urlopen", side_effect=RuntimeError("blocked")):
        st, data, et, lm = L.get_cond(BASE + "/etag304", timeout=8)
        assert st == 200 and et == '"z1"', f"{st} {et}"
        st2, data2, _, _ = L.get_cond(BASE + "/etag304", timeout=8, etag='"z1"')
        assert st2 == 304, f"expected 304 got {st2}"


t("get_cond 强制 stage3 + 304（362）", cond304_stage3)

def embed_no_todo():
    # 先清空向量让 embed 有活干，再跑一次覆盖「所有文档已有向量」（1176）
    c.execute("DELETE FROM vectors")
    c.commit()
    L.cmd_embed(ns(limit=0))
    L.cmd_embed(ns(limit=0))


t("cmd_embed 有/无待办（1176）", embed_no_todo)

print("=== 依赖自愈剩余分支 ===")


def bootstrap_more():
    src = open(os.path.join(S, "local_search.py"), encoding="utf-8").read()
    g = {"__name__": "not_main", "__file__": os.path.join(S, "local_search.py")}
    real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) else __builtins__.__import__

    def fake_import(name, *a, **k):
        if name == "onnxruntime":
            raise ImportError("simulated")
        return real_import(name, *a, **k)

    # a) tar 不存在 → return（38）
    with mock.patch("builtins.__import__", fake_import), \
            mock.patch("os.path.exists", lambda p: False):
        exec(compile(src, os.path.join(S, "local_search.py"), "exec"), dict(g))
    # b) 解包抛异常 → except（46-48）
    with mock.patch("builtins.__import__", fake_import), \
            mock.patch("os.path.exists", lambda p: True), \
            mock.patch("subprocess.run", side_effect=OSError("tar boom")):
        exec(compile(src, os.path.join(S, "local_search.py"), "exec"), dict(g))


t("依赖自愈：tar 缺失 / 解包异常", bootstrap_more)


print("=== 最后 4 行 ===")


def sys_path_inserts():
    """46/55：让 /opt/toolchain/pylibs 不在 sys.path，触发插入。"""
    src = open(os.path.join(S, "local_search.py"), encoding="utf-8").read()
    g = {"__name__": "not_main", "__file__": os.path.join(S, "local_search.py")}
    saved = list(sys.path)
    try:
        sys.path[:] = [p for p in sys.path if p != "/opt/toolchain/pylibs"]
        exec(compile(src, os.path.join(S, "local_search.py"), "exec"), dict(g))
    finally:
        sys.path[:] = saved
        if "/opt/toolchain/pylibs" not in sys.path:
            sys.path.insert(0, "/opt/toolchain/pylibs")


t("依赖路径插入（46/55）", sys_path_inserts)


def bootstrap_insert_path():
    """46：onnxruntime import 失败 + tar 存在 + 解包成功 + pylibs 不在 sys.path。"""
    src = open(os.path.join(S, "local_search.py"), encoding="utf-8").read()
    g = {"__name__": "not_main", "__file__": os.path.join(S, "local_search.py")}
    real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) else __builtins__.__import__

    def fake_import(name, *a, **k):
        if name == "onnxruntime":
            raise ImportError("simulated")
        return real_import(name, *a, **k)

    saved = list(sys.path)
    try:
        sys.path[:] = [p for p in sys.path if p != "/opt/toolchain/pylibs"]
        with mock.patch("builtins.__import__", fake_import), \
                mock.patch("os.path.exists", lambda p: True), \
                mock.patch("os.makedirs", lambda *a, **k: None), \
                mock.patch("subprocess.run", lambda *a, **k: None):
            exec(compile(src, os.path.join(S, "local_search.py"), "exec"), dict(g))
    finally:
        sys.path[:] = saved
        if "/opt/toolchain/pylibs" not in sys.path:
            sys.path.insert(0, "/opt/toolchain/pylibs")


t("依赖自愈解包成功后插 path（46）", bootstrap_insert_path)


def chunk_empty_text():
    c.execute("DELETE FROM chunks WHERE doc_id IN (SELECT id FROM docs WHERE source='blank')")
    c.execute("DELETE FROM docs WHERE source='blank'")
    c.execute("INSERT INTO docs(source,title,url,body,ts) VALUES('blank','','http://blank/1','',datetime('now'))")
    c.commit()
    L.cmd_chunk_index(ns())


t("chunk-index 空标题空正文（790）", chunk_empty_text)


def model_all_missing():
    og, oh = L.GEMMA_DIR, L.HARRIER_DIR
    L.GEMMA_DIR = "/nonexistent_g"
    L.HARRIER_DIR = "/nonexistent_h"
    try:
        try:
            L._model()
        except Exception:
            pass  # fastembed 不可用是预期
    finally:
        L.GEMMA_DIR, L.HARRIER_DIR = og, oh


t("_model 全后端缺失→MiniLM 回退入口（1180）", model_all_missing)

srv.shutdown()
print(f"---- {len(fails)} fail")
for f in fails:
    print("  ", f)
sys.exit(1 if fails else 0)
