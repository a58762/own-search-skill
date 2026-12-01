#!/usr/bin/env python3
"""diagnose_dead_sources.py v2 —— 并发探测，五种无代理方案。

社区共识（英/俄/日）：403 先怀疑请求指纹而非 IP；"别把代理当万能药"。
同理，聚合站也不是唯一解——真正的顺序应该是：
  1) 换请求指纹（完整浏览器头 / TLS 指纹）
  2) 找官方替代端点（feed 路径迁移在 RSS 圈极常见）
  3) 走第三方聚合（Bing News RSS 国内可直连，Google News 需代理）—— 但要如实标注这是二手
"""
import concurrent.futures as cf
from urllib.parse import urlparse
from xml.etree import ElementTree as ET

TIMEOUT = 8

BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,de;q=0.8,ja;q=0.7,ru;q=0.6",
    "Sec-Ch-Ua": '"Chromium";v="131", "Not_A Brand";v="24"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"macOS"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}

CASES = [
    ("DE", "heise", "https://www.heise.de/rss/heise-atom.xml", "heise.de", "de"),
    ("PL", "niebezpiecznik", "https://niebezpiecznik.pl/feed/", "niebezpiecznik.pl", "pl"),
    ("CZ", "root.cz", "https://www.root.cz/rss/clanky/", "root.cz", "cs"),
    ("NL", "tweakers", "https://feeds.tweakers.net/Nieuws/nieuws.rss", "tweakers.net", "nl"),
    ("US", "bleepingcomputer", "https://www.bleepingcomputer.com/feed/", "bleepingcomputer.com", "en"),
    ("US", "thehackernews", "https://thehackernews.com/feeds/posts/default", "thehackernews.com", "en"),
    ("NG", "techcabal", "https://techcabal.com/feed/", "techcabal.com", "en"),
    ("NG", "techpoint", "https://techpoint.africa/feed/", "techpoint.africa", "en"),
    ("ID", "dailysocial", "https://dailysocial.id/rss", "dailysocial.id", "id"),
    ("VN", "vietnamnet", "https://vietnamnet.vn/en/rss/news.rss", "vietnamnet.vn", "vi"),
    ("BR", "canaltech", "https://www.canaltech.com.br/rss/", "canaltech.com.br", "pt"),
    ("IN", "yourstory", "https://yourstory.com/feed", "yourstory.com", "en"),
    ("KR", "zdnet-kr", "https://zdnet.co.kr/rss/", "zdnet.co.kr", "ko"),
    ("IT", "punto-informatico", "https://www.punto-informatico.it/feed/", "punto-informatico.it", "it"),
    ("KR", "44bits", "https://www.44bits.io/ko/feed.xml", "44bits.io", "ko"),
    ("FI", "mikrobitti", "https://www.mikrobitti.fi/rss", "mikrobitti.fi", "fi"),
    ("NO", "digi", "https://www.digi.no/rss", "digi.no", "no"),
    ("UK", "theregister", "https://www.theregister.com/headlines.atom", "theregister.com", "en"),
    ("US", "slashdot", "https://rss.slashdot.org/Slashdot/slashdotMain", "slashdot.org", "en"),
    ("INT", "arxiv-lg", "https://rss.arxiv.org/rss/cs.LG", "arxiv.org", "en"),
]

ALT_PATHS = ["/feed", "/feed/", "/rss", "/rss/", "/atom.xml", "/index.xml",
             "/feed.xml", "/rss.xml", "/feeds/posts/default"]


def count_items(raw):
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return -1
    ns = "{http://www.w3.org/2005/Atom}"
    return len(list(root.iter(f"{ns}entry"))) or len(list(root.iter("item")))


def _get(url, headers=None, tls=False):
    if tls:
        from curl_cffi import requests as creq
        r = creq.get(url, impersonate="chrome", timeout=TIMEOUT)
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP{r.status_code}")
        return r.content
    import urllib.request
    req = urllib.request.Request(url, headers=headers or {"User-Agent": BROWSER_HEADERS["User-Agent"]})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read()


def probe(case):
    region, name, url, domain, lang = case
    out = {}
    for lbl, kw in (("plain", dict(headers={"User-Agent": BROWSER_HEADERS["User-Agent"]})),
                    ("hdr", dict(headers=BROWSER_HEADERS)),
                    ("tls", dict(tls=True))):
        try:
            out[lbl] = count_items(_get(url, **kw))
        except Exception as e:
            out[lbl] = type(e).__name__[:9]
    # Bing News RSS（国内可直连，无代理）
    try:
        u = f"https://www.bing.com/news/search?q=site%3A{domain}&format=RSS"
        out["bing"] = count_items(_get(u, headers={"User-Agent": BROWSER_HEADERS["User-Agent"]}))
    except Exception as e:
        out["bing"] = type(e).__name__[:9]
    # 官方替代端点
    alt = None
    p = urlparse(url)
    if not (isinstance(out.get("hdr"), int) and out["hdr"] > 0) and \
       not (isinstance(out.get("tls"), int) and out["tls"] > 0):
        for path in ALT_PATHS:
            try:
                n = count_items(_get(f"{p.scheme}://{p.netloc}{path}", headers=BROWSER_HEADERS))
                if n > 0:
                    alt = (p.netloc + path, n)
                    break
            except Exception:
                continue
    verdict = ""
    if isinstance(out.get("tls"), int) and out["tls"] > 0:
        verdict = "TLS指纹✅"
    elif isinstance(out.get("hdr"), int) and out["hdr"] > 0:
        verdict = "完整头✅"
    elif isinstance(out.get("plain"), int) and out["plain"] > 0:
        verdict = "基线✅"
    elif alt:
        verdict = f"替代端点✅{alt[0]}({alt[1]})"
    elif isinstance(out.get("bing"), int) and out["bing"] > 0:
        verdict = f"Bing聚合✅({out['bing']},二手)"
    return region, name, out, verdict


def main():
    print(f"{'地区':<4}{'源':<17}{'plain':>9}{'hdr':>9}{'tls':>9}{'bing':>7}  结论", flush=True)
    print("-" * 82, flush=True)
    ok = 0
    with cf.ThreadPoolExecutor(max_workers=7) as ex:
        for region, name, out, verdict in ex.map(probe, CASES):
            print(f"{region:<4}{name:<17}{str(out['plain']):>9}{str(out['hdr']):>9}"
                  f"{str(out['tls']):>9}{str(out['bing']):>7}  {verdict or '仍不可用'}", flush=True)
            if verdict:
                ok += 1
    print(f"\n可用：{ok}/{len(CASES)}", flush=True)


if __name__ == "__main__":
    main()
