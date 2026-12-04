#!/usr/bin/env python3
"""cov_net.py —— 覆盖率驱动套件：网络路径 + 写库命令（全部在隔离 DB 上）。

为什么要有它：之前只测只读 CLI，覆盖率 22%。写库命令（index/crawl/dedup/chunk-*）
和网络三级降级（urllib → 完整头 → curl_cffi）从来没被执行过，出 bug 也看不见。

安全：OWN_SEARCH_DB 指向 /tmp 下的临时库，绝不碰真库。

覆盖：
  A 本地 HTTP 服务：RSS/Atom/RDF/JSON(items,hits,list)/HTML/GBK/404/304/超时/空
  B get() 三级降级与 budget、get_cond() 304
  C extract_body / _render_js / _links
  D cmd_index（含 fetch_body、单源、失败源）
  E cmd_crawl / cmd_map
  F cmd_dedup（造重复后去重）
  G cmd_chunk_index / cmd_chunk_embed / cmd_embed（小批量）
  H search/sem/hybrid/sem_chunk（隔离库）
"""
import http.server
import json
import os
import shutil
import sys
import threading
import time
import types

DB = "/tmp/cov_test.db"
for suf in ("", "-wal", "-shm"):
    try:
        os.unlink(DB + suf)
    except FileNotFoundError:
        pass
os.environ["OWN_SEARCH_DB"] = DB
os.environ.setdefault("PUA_RENDER", "0")  # 默认不启 lightpanda，避免拖慢

S = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, S)
import local_search as L  # noqa: E402

RSS = b"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>Local</title>
<item><title>Alpha post</title><link>http://LOCAL/alpha</link>
<description>Alpha body about SQLite WAL tuning and fuse disk IO.</description>
<pubDate>Mon, 01 Dec 2026 00:00:00 GMT</pubDate></item>
<item><title>Beta post</title><link>http://LOCAL/beta</link>
<description>Beta body about vector search and rerank pipelines.</description>
<pubDate>Tue, 02 Dec 2026 00:00:00 GMT</pubDate></item>
<item><title>Gamma post</title><link>http://LOCAL/gamma</link>
<description>Gamma body about daemon socket lifecycle and inode checks.</description></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>A</title>
<entry><title>Delta entry</title><link href="http://LOCAL/delta"/>
<summary>Delta summary about chunking strategy.</summary>
<updated>2026-12-03T00:00:00Z</updated></entry></feed>"""

RDF = b"""<?xml version="1.0"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
         xmlns="http://purl.org/rss/1.0/">
<item><title>Epsilon rdf</title><link>http://LOCAL/eps</link>
<description>Epsilon about RDF dialect parsing.</description></item></rdf:RDF>"""

HTML = b"""<html><head><title>Local page</title></head><body>
<article><h1>Local article</h1>
<p>This is a reasonably long article body used to exercise trafilatura extraction.</p>
<p><a href="/crawl2">second page</a> <a href="http://other.com/x">external</a>
<a href="/img.png">img</a> <a href="mailto:a@b">mail</a></p></article></body></html>"""


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/rss.xml":
            self._send(200, RSS, "application/rss+xml")
        elif p == "/atom.xml":
            self._send(200, ATOM, "application/atom+xml")
        elif p == "/rdf.xml":
            self._send(200, RDF, "application/rdf+xml")
        elif p == "/items.json":
            self._send(200, json.dumps({"status": "ok", "items": [
                {"title": "Api item", "link": "http://LOCAL/api1",
                 "description": "<p>api body about indexing</p>", "pubDate": "2026-12-01"}]}).encode(),
                "application/json")
        elif p == "/hits.json":
            self._send(200, json.dumps({"hits": [
                {"title": "Hit one", "url": "http://LOCAL/hit1", "story_text": "hit body",
                 "created_at": "2026-12-01T00:00:00Z"}]}).encode(), "application/json")
        elif p == "/list.json":
            self._send(200, json.dumps([
                {"title": "List one", "url": "http://LOCAL/l1", "body": "list body",
                 "created_at": "2026-12-02"}]).encode(), "application/json")
        elif p == "/html":
            self._send(200, HTML)
        elif p == "/crawl2":
            self._send(200, b"<html><body><article><p>" + b"crawl second page body. " * 20 +
                       b"</p></article></body></html>")
        elif p == "/gbk":
            self._send(200, '<rss><channel><item><title>\u4e2d\u6587</title>'
                            '<link>http://LOCAL/gbk</link></item></channel></rss>'.encode("gb18030"),
                       "application/rss+xml")
        elif p == "/etag":
            if self.headers.get("If-None-Match") == '"v1"':
                self.send_response(304)
                self.end_headers()
            else:
                self._send(200, RSS, "application/rss+xml", {"ETag": '"v1"'})
        elif p == "/404":
            self._send(404, b"nope")
        elif p == "/empty":
            self._send(200, b"")
        elif p == "/slow":
            time.sleep(3)
            self._send(200, b"slow")
        elif p == "/sitemap.xml":
            self._send(200, b"<urlset><url><loc>http://LOCAL/alpha</loc></url>"
                            b"<url><loc>http://LOCAL/beta</loc></url></urlset>",
                       "application/xml")
        else:
            self._send(200, HTML)


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
PORT = srv.server_address[1]
BASE = f"http://127.0.0.1:{PORT}"
threading.Thread(target=srv.serve_forever, daemon=True).start()
print(f"[srv] {BASE}")


def ns(**kw):
    return types.SimpleNamespace(**kw)


fails = []


def t(name, fn):
    try:
        fn()
        print(f"  PASS {name}")
    except Exception as e:
        fails.append((name, type(e).__name__, str(e)[:160]))
        print(f"  FAIL {name}: {type(e).__name__}: {str(e)[:120]}")


print("=== A/B 网络层 ===")
t("get rss", lambda: L.parse_rss(L.get(BASE + "/rss.xml")))
t("get atom", lambda: L.parse_rss(L.get(BASE + "/atom.xml")))
t("get rdf", lambda: L.parse_rss(L.get(BASE + "/rdf.xml")))
t("get gbk", lambda: L.parse_rss(L.get(BASE + "/gbk")))
t("parse_api items", lambda: L.parse_api("x", L.get(BASE + "/items.json")))
t("parse_api hits", lambda: L.parse_api("x", L.get(BASE + "/hits.json")))
t("parse_api list", lambda: L.parse_api("x", L.get(BASE + "/list.json")))
def _get404():
    try:
        L.get(BASE + "/404")
    except Exception:
        return True
    raise AssertionError("404 应抛错")


t("get 404 抛错", _get404)


def _slow_budget():
    try:
        L.get(BASE + "/slow", timeout=5, retries=0, budget=1)
    except Exception:
        return True
    raise AssertionError("budget 没生效")


t("get budget 生效", _slow_budget)
t("get_cond 200", lambda: L.get_cond(BASE + "/etag"))
t("get_cond 304", lambda: (lambda r: (r[0] == 304) or (_ for _ in ()).throw(
    AssertionError(f"expected 304, got {r[0]}")))(L.get_cond(BASE + "/etag", etag='"v1"')))
t("extract_body", lambda: L.extract_body(BASE + "/html", render=False))
t("extract_body render=强制", lambda: L.extract_body(BASE + "/html", render=True))
t("_render_js 无 lightpanda 也不崩", lambda: L._render_js(BASE + "/html", timeout=2))
L.SOURCES = {
    "local_rss": ("本地RSS", "rss", BASE + "/rss.xml"),
    "local_atom": ("本地Atom", "rss", BASE + "/atom.xml"),
    "local_api": ("本地API", "api", BASE + "/items.json"),
    "local_bad": ("坏源", "rss", BASE + "/404"),
}

print("=== D 索引（隔离库）===")
t("cmd_index 全源", lambda: L.cmd_index(ns(source=None, fetch_body=True, body_limit=3, workers=2)))
t("cmd_index 单源", lambda: L.cmd_index(ns(source="local_rss", fetch_body=False, body_limit=0, workers=1)))
t("cmd_index 重复跑（304/幂等）", lambda: L.cmd_index(ns(source="local_rss", fetch_body=False, body_limit=0, workers=1)))
t("cmd_stats", lambda: L.cmd_stats(ns()))

print("=== E map / crawl ===")
t("cmd_map sitemap", lambda: L.cmd_map(ns(url=BASE, limit=5)))
t("cmd_map 首页回退", lambda: L.cmd_map(ns(url=BASE + "/nosite", limit=5)))
t("cmd_crawl", lambda: L.cmd_crawl(ns(url=BASE + "/html", limit=3, depth=1)))

print("=== F dedup ===")


def _dedup():
    c = L.conn()
    c.execute("INSERT INTO docs(source,title,url,body,ts) VALUES('t','Same Title','http://dup/1','b',datetime('now'))")
    c.execute("INSERT INTO docs(source,title,url,body,ts) VALUES('t2','Same   Title!','http://dup/2','b',datetime('now'))")
    c.commit()
    L.cmd_dedup(ns())


t("cmd_dedup", _dedup)

print("=== G chunk/embed（小批量）===")
t("cmd_chunk_index", lambda: L.cmd_chunk_index(ns()))
t("cmd_embed", lambda: L.cmd_embed(ns(limit=10)))
t("cmd_chunk_embed", lambda: L.cmd_chunk_embed(ns(limit=20)))

print("=== H 检索 ===")
t("cmd_search", lambda: L.cmd_search(ns(query="sqlite wal", limit=3)))
t("cmd_sem", lambda: L.cmd_sem(ns(query="vector search", limit=3)))
t("cmd_hybrid", lambda: L.cmd_hybrid(ns(query="daemon socket", limit=3)))
t("cmd_sem_chunk", lambda: L.cmd_sem_chunk(ns(query="chunking", limit=3, rerank=False)))
t("cmd_sem_chunk rerank", lambda: L.cmd_sem_chunk(ns(query="chunking", limit=3, rerank=True)))

srv.shutdown()
print(f"---- {len(fails)} fail")
for f in fails:
    print("  ", f)
sys.exit(1 if fails else 0)
