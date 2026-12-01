#!/usr/bin/env python3
"""批量探测候选源：一次给出「HTTP 体积 + 条目数」，避免反复手工试。

判据不是"能下载"就算过——很多站返回 200 但给的是 HTML 错误页。
所以同时解析条目数，条目数为 0 视为不可用。
"""
import os
import sys
import urllib.request
from xml.etree import ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from concurrent.futures import ThreadPoolExecutor  # noqa: E402

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

CANDIDATES = [
    ("NG", "techcabal", "https://techcabal.com/feed/"),
    ("NG", "techpoint", "https://techpoint.africa/feed/"),
    ("ZA", "ventureburn", "https://ventureburn.com/feed/"),
    ("KE", "techweez", "https://techweez.com/feed/"),
    ("AE", "wamda", "https://www.wamda.com/feed"),
    ("SG", "techinasia", "https://www.techinasia.com/feed"),
    ("SG", "e27", "https://e27.co/feed/"),
    ("MY", "vulcanpost", "https://vulcanpost.com/feed/"),
    ("ID", "dailysocial", "https://dailysocial.id/rss"),
    ("TH", "techsauce", "https://techsauce.co/feed"),
    ("VN", "vietnamnet", "https://vietnamnet.vn/en/rss/news.rss"),
    ("ES", "xataka", "https://www.xataka.com/feedburner.xml"),
    ("ES", "genbeta", "https://www.genbeta.com/feedburner.xml"),
    ("MX", "xataka-mx", "https://www.xataka.com.mx/feedburner.xml"),
    ("BR", "canaltech", "https://www.canaltech.com.br/rss/"),
    ("IN", "inc42", "https://inc42.com/feed/"),
    ("IN", "yourstory", "https://yourstory.com/feed"),
    ("KR", "bloter", "http://www.bloter.net/rss/allArticle.xml"),
    ("KR", "zdnet-kr", "https://zdnet.co.kr/rss/"),
    ("JP", "publickey", "https://www.publickey1.jp/atom.xml"),
    ("JP", "codezine", "https://codezine.jp/rss/new/20/index.xml"),
    ("DE", "t3n", "https://t3n.de/rss.xml"),
    ("DE", "heise", "https://www.heise.de/rss/heise-atom.xml"),
    ("PL", "niebezpiecznik", "https://niebezpiecznik.pl/feed/"),
    ("CZ", "root", "https://www.root.cz/rss/clanky/"),
    ("NL", "tweakers", "https://feeds.tweakers.net/Nieuws/nieuws.rss"),
    ("US", "krebs", "https://krebsonsecurity.com/feed/"),
    ("US", "bleepingcomputer", "https://www.bleepingcomputer.com/feed/"),
    ("US", "thehackernews", "https://thehackernews.com/feeds/posts/default"),
    ("INT", "arxiv-lg", "https://rss.arxiv.org/rss/cs.LG"),
    ("INT", "arxiv-cl", "https://rss.arxiv.org/rss/cs.CL"),
    ("INT", "arxiv-cr", "https://rss.arxiv.org/rss/cs.CR"),
    ("US", "fossforce", "https://fossforce.com/feed/"),
    ("UK", "theregister", "https://www.theregister.com/headlines.atom"),
    ("US", "arstechnica", "https://feeds.arstechnica.com/arstechnica/index"),
    ("US", "slashdot", "https://rss.slashdot.org/Slashdot/slashdotMain"),
]


def probe(item):
    region, name, url = item
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
        try:
            root = ET.fromstring(raw)
            ns = "{http://www.w3.org/2005/Atom}"
            n = len(list(root.iter(f"{ns}entry"))) or len(list(root.iter("item")))
        except ET.ParseError:
            n = -1
        return item, len(raw), n
    except Exception:
        return item, 0, -1


def main():
    print(f"{'地区':<5} {'源':<16} {'体积':>9} {'条目':>5}  判定")
    print("-" * 56)
    good = []
    with ThreadPoolExecutor(max_workers=12) as ex:
        for (region, name, url), size, n in ex.map(probe, CANDIDATES):
            if n > 0:
                verdict = "OK"
                good.append((region, name, url, n))
            elif size > 0:
                verdict = "解析0条"
            else:
                verdict = "不可达"
            print(f"{region:<5} {name:<16} {size:>9} {n:>5}  {verdict}")
    print(f"\n可用 {len(good)}/{len(CANDIDATES)}")
    with open("/tmp/good_sources.txt", "w") as f:
        for region, name, url, n in good:
            f.write(f"{region}\t{name}\t{url}\t{n}\n")


if __name__ == "__main__":
    main()
