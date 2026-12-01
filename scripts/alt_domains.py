#!/usr/bin/env python3
"""alt_domains.py —— 找"备用域名 / 原始域名 / 第三方存档"，这是无代理下唯一还有戏的路。

为什么有效：GFW 封锁常按域名+SNI 做，同一内容在不同域名下可达性完全不同。
  - Blogspot 定制域名（thehackernews.com）→ 原始 blogspot 子域通常可达
  - Medium 上有大量媒体的镜像发布号
  - archive.org 在中国大陆长期可直连（非商业、教育用途）
"""
import urllib.request
from xml.etree import ElementTree as ET

TIMEOUT = 10
HDR = {"User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
       "Accept": "application/rss+xml,application/xml,text/xml,*/*"}

CANDS = [
    # (标签, URL)
    ("THN blogspot", "https://thehackernews.blogspot.com/feeds/posts/default?alt=rss"),
    ("THN rss.xml", "https://thehackernews.com/feeds/posts/default?alt=rss"),
    ("THN feedburner", "https://feeds.feedburner.com/TheHackersNews"),
    ("BC feedburner", "https://feeds.feedburner.com/bleepingcomputer"),
    ("heise rdf", "https://www.heise.de/rss/heise.rdf"),
    ("heise newsticker", "https://www.heise.de/newsticker/heise-atom.xml"),
    ("heise security", "https://www.heise.de/security/rss/news-atom.xml"),
    ("heise ix", "https://www.heise.de/ix/rss/ix-atom.xml"),
    ("heise c't", "https://www.heise.de/ct/rss/ct-atom.xml"),
    ("tweakers frontpage", "https://tweakers.net/feeds/nieuws.xml"),
    ("tweakers rss", "https://tweakers.net/rss/"),
    ("Tweakers feeds", "https://feeds.tweakers.net/"),
    ("NO digi rss.xml", "https://www.digi.no/rss.xml"),
    ("NO digi feed", "https://www.digi.no/feed"),
    ("Register rss", "https://www.theregister.com/headlines.rss"),
    ("Register rss2", "https://www.theregister.co.uk/headlines.atom"),
    ("Slashdot rss2", "https://rss.slashdot.org/Slashdot/slashdot"),
    ("Slashdot IT", "https://rss.slashdot.org/Slashdot/slashdotIt"),
    ("VN express", "https://vnexpress.net/rss/tin-moi-nhat.rss"),
    ("IT punto rss.xml", "https://www.punto-informatico.it/rss/"),
    ("NZ/NL tweakers alt", "https://tweakers.net/nieuws/rss/"),
    ("archive.org probe", "https://web.archive.org/web/2024/https://www.heise.de/"),
    ("rsshub heise", "https://rsshub.app/heise/rss"),
    ("rsshub thn", "https://rsshub.app/thehackernews/"),
]


def count(raw):
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return -1
    ns = "{http://www.w3.org/2005/Atom}"
    return len(list(root.iter(f"{ns}entry"))) or len(list(root.iter("item")))


def main():
    print(f"{'候选':<22}{'状态':<12}{'条目':>5}  首字节", flush=True)
    print("-" * 92, flush=True)
    good = []
    for label, url in CANDS:
        try:
            req = urllib.request.Request(url, headers=HDR)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                raw = r.read(200000)
                code = r.status
            n = count(raw)
            print(f"{label:<22}HTTP{code:<8}{n:>5}  {raw[:45]!r}", flush=True)
            if isinstance(n, int) and n > 0:
                good.append((label, url, n))
        except Exception as e:
            print(f"{label:<22}{type(e).__name__:<12}{'-':>5}  {str(e)[:55]}", flush=True)
    print(f"\n可用候选：{len(good)}")
    for g in good:
        print("  ✅", g[0], "→", g[2], "条", g[1])


if __name__ == "__main__":
    main()
