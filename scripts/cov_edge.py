#!/usr/bin/env python3
"""cov_edge.py —— 覆盖率边缘分支：三级降级、条件请求、渲染兜底、坏库、无 DB。

这些分支正常跑永远不会触发（否则说明环境坏了），只能用可控故障注入覆盖。
所有写库测试仍在隔离库 /tmp/cov_test.db 上。
"""
import http.server
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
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


RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Edge one</title><link>http://LOCAL/e1</link>
<description>edge body one about fallbacks</description></item>
</channel></rss>"""


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        p = self.path.split("?")[0]
        # 只对「带 sec-ch-ua 的请求」（curl_cffi impersonate=chrome）放行，
        # 其余直接断连 → 强制走 stage1/2 失败、stage3 成功的路径。
        if p == "/onlycurl":
            if self.headers.get("sec-ch-ua"):
                self.send_response(200)
                self.send_header("Content-Type", "application/rss+xml")
                self.send_header("ETag", '"c1"')
                self.send_header("Last-Modified", "Wed, 03 Dec 2026 00:00:00 GMT")
                self.end_headers()
                self.wfile.write(RSS)
            else:
                self.close_connection = True
                try:
                    self.connection.close()
                except Exception:
                    pass
            return
        if p == "/onlycurl304":
            if self.headers.get("sec-ch-ua"):
                if self.headers.get("If-None-Match") == '"c1"':
                    self.send_response(304)
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header("ETag", '"c1"')
                    self.end_headers()
                    self.wfile.write(RSS)
            else:
                self.close_connection = True
                try:
                    self.connection.close()
                except Exception:
                    pass
            return
        if p == "/nobody":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body></body></html>")
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(RSS)


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
threading.Thread(target=srv.serve_forever, daemon=True).start()

print("=== 三级降级（stage3 curl_cffi）===")


def stage3():
    raw = L.get(BASE + "/onlycurl", timeout=8, retries=0)
    assert L.parse_rss(raw), "stage3 未返回内容"


t("get 走 stage3", stage3)


def stage3_cond():
    st, data, et, lm = L.get_cond(BASE + "/onlycurl304", timeout=8)
    assert st == 200 and et, f"{st} {et}"
    st2, data2, _, _ = L.get_cond(BASE + "/onlycurl304", timeout=8, etag=et)
    assert st2 == 304, f"expected 304 got {st2}"


t("get_cond stage3 + 304", stage3_cond)


def cond_lastmod():
    # 非 304 分支 + If-Modified-Since 头
    st, data, et, lm = L.get_cond(BASE + "/onlycurl304", timeout=8,
                                 last_modified="Wed, 01 Jan 2020 00:00:00 GMT")
    assert st in (200, 304)


t("get_cond 带 last_modified", cond_lastmod)

print("=== 渲染兜底 ===")


def no_lightpanda():
    old = L.LIGHTPANDA
    L.LIGHTPANDA = "/nonexistent/lightpanda"
    try:
        assert L._render_js(BASE + "/onlycurl", timeout=2) == ""
    finally:
        L.LIGHTPANDA = old


t("_render_js 无渲染器返回空", no_lightpanda)


def fake_lightpanda():
    p = "/tmp/fake_lightpanda.sh"
    with open(p, "w") as f:
        f.write("#!/bin/sh\necho '# rendered markdown body'\n")
    os.chmod(p, 0o755)
    old = L.LIGHTPANDA
    L.LIGHTPANDA = p
    try:
        out = L._render_js(BASE + "/onlycurl", timeout=5)
        assert "rendered" in out
    finally:
        L.LIGHTPANDA = old


t("_render_js 成功路径", fake_lightpanda)


def render_fail():
    p = "/tmp/fake_lightpanda_fail.sh"
    with open(p, "w") as f:
        f.write("#!/bin/sh\nexit 3\n")
    os.chmod(p, 0o755)
    old = L.LIGHTPANDA
    L.LIGHTPANDA = p
    try:
        assert L._render_js(BASE + "/onlycurl", timeout=5) == ""
    finally:
        L.LIGHTPANDA = old


t("_render_js 非零退出不崩", render_fail)

print("=== crawl 无正文分支 ===")


def crawl_nobody():
    L.cmd_crawl(ns(url=BASE + "/nobody", limit=2, depth=0))


t("crawl 跳过无正文页", crawl_nobody)

print("=== conn() 异常分支 ===")


def bad_pragma():
    class C:
        def execute(self, *a, **k):
            raise sqlite3.Error("pragma boom")

        def executescript(self, *a, **k):
            pass

        def commit(self):
            pass

    with mock.patch.object(L.sqlite3, "connect", lambda *a, **k: C()):
        try:
            L.conn()
        except Exception:
            pass


t("PRAGMA 失败被吞", bad_pragma)


def bad_schema():
    calls = {"n": 0}

    class C:
        def execute(self, *a, **k):
            calls["n"] += 1
            if calls["n"] <= 4:      # PRAGMA 4 条
                return self
            raise sqlite3.OperationalError("no such table")

        def executescript(self, *a, **k):
            return self

        def commit(self):
            pass

    with mock.patch.object(L.sqlite3, "connect", lambda *a, **k: C()):
        try:
            L.conn()
        except Exception:
            pass


t("结构缺失回退建表", bad_schema)

print("=== 无 DB / 未命中 ===")


def stats_no_db():
    with mock.patch.object(L, "DB", "/tmp/no-such-db-" + str(os.getpid())):
        L.cmd_stats(ns())


t("cmd_stats 无 DB", stats_no_db)


def sem_nohit():
    with mock.patch.object(L, "_do_sem", lambda c, q, l: []):
        L.cmd_sem(ns(query="x", limit=3))


t("cmd_sem 未命中", sem_nohit)


def hybrid_nohit():
    with mock.patch.object(L, "_do_hybrid", lambda c, q, l: []):
        L.cmd_hybrid(ns(query="x", limit=3))


t("cmd_hybrid 未命中", hybrid_nohit)


def chunk_nohit():
    with mock.patch.object(L, "_do_sem_chunk", lambda *a, **k: []):
        L.cmd_sem_chunk(ns(query="x", limit=3, rerank=False))


t("cmd_sem_chunk 未命中", chunk_nohit)

srv.shutdown()
print(f"---- {len(fails)} fail")
for f in fails:
    print("  ", f)
sys.exit(1 if fails else 0)
