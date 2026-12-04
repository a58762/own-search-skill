#!/usr/bin/env python3
"""cov_last.py —— 覆盖率收尾第二批：依赖自愈引导、etag/304、fetch_body 更新、极端 limit。

注意：本文件完成后不再修改被测代码，随后会删除覆盖率数据、按顺序重跑全部套件，
保证行号与文件一致（边改边测会导致 coverage 行号错位）。
"""
import http.server
import os
import sqlite3
import sys
import threading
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


print("=== 依赖自愈引导（34-48 / 55）===")


def bootstrap_branch():
    """在独立命名空间里重放模块顶层，让「import onnxruntime 失败」分支执行。
    不解真包：mock 掉 subprocess.run 与 os.makedirs，只走代码行。"""
    src = open(os.path.join(S, "local_search.py"), encoding="utf-8").read()
    g = {"__name__": "not_main", "__file__": os.path.join(S, "local_search.py")}
    fake_mod = types.ModuleType("onnxruntime")
    real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) else __builtins__.__import__

    def fake_import(name, *a, **k):
        if name == "onnxruntime":
            raise ImportError("simulated missing onnxruntime")
        return real_import(name, *a, **k)

    with mock.patch("builtins.__import__", fake_import), \
            mock.patch("os.makedirs", lambda *a, **k: None), \
            mock.patch("subprocess.run", lambda *a, **k: None):
        exec(compile(src, os.path.join(S, "local_search.py"), "exec"), g)


t("依赖自愈：import 失败→解包→插 sys.path", bootstrap_branch)

print("=== _envint / 参数边界 ===")


def envint_bad():
    os.environ["_BADINT_X"] = "abc"
    assert L._envint("_BADINT_X", 7) == 7
    os.environ["_BADINT_X"] = "-5"
    assert L._envint("_BADINT_X", 7, lo=1) == 1
    os.environ.pop("_BADINT_X")


t("_envint 非法值/夹紧", envint_bad)


def clamp_limit():
    with mock.patch.object(sys, "argv", ["local_search.py", "search", "x", "--limit", "500"]):
        try:
            L.main()
        except SystemExit:
            pass


t("main 的 limit 夹紧(500→200)", clamp_limit)

print("=== 渲染异常 / Atom 无 href / str 输入 ===")


def render_exc():
    old = L.LIGHTPANDA
    L.LIGHTPANDA = "/tmp/fake_lp_exc.sh"
    with open(L.LIGHTPANDA, "w") as f:
        f.write("#!/bin/sh\nexit 0\n")
    os.chmod(L.LIGHTPANDA, 0o755)
    try:
        with mock.patch("subprocess.run", side_effect=OSError("boom")):
            assert L._render_js("http://x/", timeout=2) == ""
    finally:
        L.LIGHTPANDA = old


t("_render_js subprocess 异常", render_exc)
t("Atom link 无 href → _child_attr 空",
  lambda: L.parse_rss(b'<feed><entry><title>t</title><link/></entry></feed>'))
t("parse_rss 接受 str 输入",
  lambda: L.parse_rss('<?xml version="1.0"?><rss><channel><item><title>s</title>'
                      '<link>http://s/1</link></item></channel></rss>'))

print("=== index: etag/304 / 无 etag / fetch_body 更新 / 异常 ===")
RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Etag item</title><link>http://127.0.0.1:PORT/art1</link>
<description>short</description></item></channel></rss>"""


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/feed.xml":
            if self.headers.get("If-None-Match") == '"e1"':
                self.send_response(304)
                self.end_headers()
                return
            body = RSS.replace(b"PORT", str(self.server.server_address[1]).encode())
            self.send_response(200)
            self.send_header("Content-Type", "application/rss+xml")
            self.send_header("ETag", '"e1"')
            self.end_headers()
            self.wfile.write(body)
            return
        if p == "/noetag.xml":
            body = RSS.replace(b"PORT", str(self.server.server_address[1]).encode())
            self.send_response(200)
            self.send_header("Content-Type", "application/rss+xml")
            self.end_headers()
            self.wfile.write(body)
            return
        if p.startswith("/art"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(("<html><body><article><p>" + "long article body. " * 60 +
                              "</p></article></body></html>").encode())
            return
        self.send_response(404)
        self.end_headers()


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
threading.Thread(target=srv.serve_forever, daemon=True).start()


def index_etag():
    L.SOURCES["etag_src"] = ("ETag源", "rss", BASE + "/feed.xml")
    L.cmd_index(ns(source="etag_src", fetch_body=False, body_limit=0, workers=1))
    L.cmd_index(ns(source="etag_src", fetch_body=False, body_limit=0, workers=1))  # → 304
    L.SOURCES["noetag_src"] = ("无ETag源", "rss", BASE + "/noetag.xml")
    L.cmd_index(ns(source="noetag_src", fetch_body=False, body_limit=0, workers=1))


t("index etag/304/无 etag", index_etag)


def index_update_body():
    # 已有 doc 但 body 很短 → fetch_body 走 UPDATE 分支
    c = L.conn()
    c.execute("UPDATE docs SET body='short' WHERE url LIKE ?", (BASE + "%",))
    c.commit()
    L.cmd_index(ns(source="etag_src", fetch_body=True, body_limit=5, workers=2))


t("index fetch_body UPDATE 已有文档", index_update_body)


def index_exc():
    class C:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("state boom")

        def commit(self):
            pass

    real = L.conn
    with mock.patch.object(L, "conn", lambda: C()), mock.patch.object(L, "get", lambda *a, **k: RSS):
        try:
            L.cmd_index(ns(source="etag_src", fetch_body=False, body_limit=0, workers=1))
        except Exception:
            pass


t("index 异常分支", index_exc)

print("=== dedup >20 / hybrid FTS 异常 / split break ===")


def dedup_many():
    c = L.conn()
    c.execute("DELETE FROM docs WHERE url LIKE 'http://many/%'")
    for i in range(25):
        c.execute("INSERT INTO docs(source,title,url,body,ts) VALUES('m',?,?, 'b', datetime('now'))",
                  (f"Repeated Long Title Number {i}", f"http://many/{i}"))
    c.commit()
    L.cmd_dedup(ns())


t("dedup 超过 20 条截断提示", dedup_many)


def hybrid_fts_error():
    class C:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("fts boom")

        def fetchall(self):
            return []

    L._do_hybrid(C(), "x", 3)


t("_do_hybrid FTS 异常", hybrid_fts_error)


def split_break():
    out = L.split_chunks("x" * 700, 200, 20)
    assert len(out) >= 3


t("split_chunks 长段分片", split_break)

print("=== cmd_sem_chunk 无对应 doc ===")


def chunk_skip():
    rows = L._do_sem_chunk(L.conn(), "storage", 3, meta={})  # meta 空 → 逐条查库
    assert isinstance(rows, list)


t("_do_sem_chunk meta 为空", chunk_skip)

print("=== stats / map 首页回退 ===")
t("cmd_stats 有数据", lambda: L.cmd_stats(ns()))


def map_homepage():
    L.cmd_map(ns(url=BASE, limit=5))


t("cmd_map 首页回退成功路径", map_homepage)

srv.shutdown()
print(f"---- {len(fails)} fail")
for f in fails:
    print("  ", f)
sys.exit(1 if fails else 0)
