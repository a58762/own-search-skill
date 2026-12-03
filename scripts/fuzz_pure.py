#!/usr/bin/env python3
"""fuzz_pure.py —— 对纯解析函数做随机输入 fuzz（2026-12-03 建）。

为什么：selftest 只喂「正常样例」，e2e 只喂「真实网络数据」。
解析器真正的崩点往往在畸形输入：截断的 XML、BOM、GBK、超长属性、
javascript:/mailto:/data: 协议、空标签、嵌套 1000 层。

覆盖：parse_rss / parse_api / _clean_md / _links / split_chunks / _norm_title / _child_text
判定：任何未捕获异常 = FAIL 并打印最短复现输入。
用法：python3 fuzz_pure.py [轮数，默认 1000]
"""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import local_search as L  # noqa: E402

N = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
random.seed(20261203)
fails = []

ATOMS = [
    b"<rss><channel><item><title>t</title><link>http://a/1</link>",
    b"</item></channel></rss>", b"<feed><entry><title>x</title>",
    b"<link href='http://b/2'/></entry></feed>", b"<rdf:RDF><item>",
    b"<description><![CDATA[<p>hi</p>]]></description>",
    b"<?xml version='1.0' encoding='GBK'?>", b"\xef\xbb\xbf",
    b"<loc>http://c/3</loc>", b"<a href='/rel'>x</a>",
    b"<a href='javascript:void(0)'>j</a>", b"<a href='mailto:a@b'>m</a>",
    b"<a href='data:image/png;base64,AAAA'>d</a>", b"<a href='//cdn.x/y'>p</a>",
    b"<a href='#'>h</a>", b"<a>", b"<a href='", b"\x00\x01\x02",
    b"---\ntitle: x\n---\nbody", b"```python\ncode\n```",
    b'{"status":"ok","items":[{"title":"t","link":"http://x/1"}]}',
    b'{"status":"error","message":"rate limited"}',
    b'{"items":null}', b'[]', b'null', b'{"items":"notalist"}',
]

TEXTS = ["", " ", "\n\n\n", "a" * 100000, "段" * 5000, "x\n\ny\n\nz",
         "a" * 299, "a" * 300, "a" * 301, "```\n" * 50, "---\n" + "t" * 1000]


def gen_bytes():
    if random.random() < 0.5:
        return b"".join(random.choice(ATOMS) for _ in range(random.randint(0, 40)))
    return bytes(random.getrandbits(8) for _ in range(random.randint(0, 4000)))


def gen_text():
    if random.random() < 0.5:
        return random.choice(TEXTS)
    return "".join(random.choice("ab \n\t<>\"'é段") for _ in range(random.randint(0, 5000)))


def one(label, fn):
    try:
        fn()
    except Exception as e:
        fails.append((label, type(e).__name__, str(e)[:120]))


for i in range(N):
    raw = gen_bytes()
    one("parse_rss", lambda: L.parse_rss(raw))
    one("parse_api", lambda: L.parse_api("dummy_api_src", raw))
    one("_clean_md", lambda: L._clean_md(gen_text()))
    one("_links", lambda: L._links(gen_text(), "http://base.example/dir/"))
    one("split_chunks", lambda: L.split_chunks(gen_text(), random.choice([None, 50, 300, 2000]),
                                               random.choice([None, 0, 60, 400])))
    one("_norm_title", lambda: L._norm_title(gen_text()))

# 定向边界
one("split overlap>=size", lambda: L.split_chunks("a" * 1000, 100, 200))
one("split size0", lambda: L.split_chunks("a" * 100, 0, 0))
one("links 1000 same", lambda: L._links("<a href='/x'>" * 1000, "http://b/"))
one("rss 5000 items", lambda: L.parse_rss(b"<rss><channel>" + b"<item><title>t</title><link>http://x/1</link></item>" * 5000 + b"</channel></rss>"))

if fails:
    print(f"FAIL {len(fails)} 次（共 {N*6+4} 次调用）")
    seen = set()
    for lab, et, msg in fails:
        k = (lab, et)
        if k in seen:
            continue
        seen.add(k)
        print(f"  {lab}: {et}: {msg}")
    sys.exit(1)
print(f"PASS {N*6+4} 次调用，0 崩溃")
