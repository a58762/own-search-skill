#!/usr/bin/env python3
"""deep_diag.py —— 对剩余顽固源做二轮深挖。

失败模式分三类，对应三种不同解法：
  A) URLError / DNSError  → 疑似 DNS 污染。用阿里 DoH 查真实 IP，再 IP 直连（SNI 保留）
  B) HTTPError 403        → 换指纹。curl_cffi 试多档 impersonate（chrome124/safari17/firefox133/edge101）
  C) ParseError(-1)       → 返回了非 XML。dump 头部判断是 HTML 错误页 / JSON / 被重定向
"""
import json
import urllib.request

TIMEOUT = 8
HDR = {"User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")}


def doh(domain):
    """阿里 DoH，国内直连可用"""
    for base in ("https://223.5.5.5/resolve", "https://1.12.12.12/dns-query"):
        try:
            if "dns-query" in base:
                req = urllib.request.Request(
                    f"{base}?name={domain}&type=A",
                    headers={"accept": "application/dns-json", **HDR})
            else:
                req = urllib.request.Request(f"{base}?name={domain}&type=A", headers=HDR)
            with urllib.request.urlopen(req, timeout=6) as r:
                d = json.loads(r.read())
            ips = [a["data"] for a in d.get("Answer", []) if a.get("type") == 1]
            if ips:
                return ips
        except Exception:
            continue
    return []


def peek(url, tls_imp=None):
    """返回 (状态, 首 120 字节摘要)"""
    try:
        if tls_imp:
            from curl_cffi import requests as creq
            r = creq.get(url, impersonate=tls_imp, timeout=TIMEOUT)
            body = r.content[:200]
            return f"HTTP{r.status_code}", body[:120]
        req = urllib.request.Request(url, headers=HDR)
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return f"HTTP{r.status}", r.read(200)[:120]
    except Exception as e:
        return type(e).__name__, str(e)[:100].encode()


TARGETS = [
    # (地区, 名称, URL, 域名)
    ("DE", "heise", "https://www.heise.de/rss/heise-atom.xml", "www.heise.de"),
    ("PL", "niebezpiecznik", "https://niebezpiecznik.pl/feed/", "niebezpiecznik.pl"),
    ("CZ", "root.cz", "https://www.root.cz/rss/clanky/", "www.root.cz"),
    ("NL", "tweakers", "https://feeds.tweakers.net/Nieuws/nieuws.rss", "feeds.tweakers.net"),
    ("US", "bleepingcomputer", "https://www.bleepingcomputer.com/feed/", "www.bleepingcomputer.com"),
    ("US", "thehackernews", "https://thehackernews.com/feeds/posts/default", "thehackernews.com"),
    ("NG", "techcabal", "https://techcabal.com/feed/", "techcabal.com"),
    ("VN", "vietnamnet", "https://vietnamnet.vn/en/rss/news.rss", "vietnamnet.vn"),
    ("IN", "yourstory", "https://yourstory.com/feed", "yourstory.com"),
    ("IT", "punto-informatico", "https://www.punto-informatico.it/feed/", "www.punto-informatico.it"),
    ("NO", "digi", "https://www.digi.no/rss", "www.digi.no"),
    ("UK", "theregister", "https://www.theregister.com/headlines.atom", "www.theregister.com"),
    ("US", "slashdot", "https://rss.slashdot.org/Slashdot/slashdotMain", "rss.slashdot.org"),
]

IMPS = ["chrome124", "safari17_0", "firefox133", "edge101", "chrome110"]


def main():
    for region, name, url, domain in TARGETS:
        print(f"\n=== {region} {name} ===", flush=True)
        ips = doh(domain)
        print(f"  DoH解析: {ips[:3] if ips else '无结果'}", flush=True)
        got = None
        for imp in IMPS:
            st, head = peek(url, imp)
            ok = isinstance(head, bytes) and (b"<rss" in head or b"<feed" in head or b"<?xml" in head or b"<rdf" in head)
            print(f"  {imp:<12} {st:<12} {str(head)[:70]}", flush=True)
            if ok:
                got = imp
                break
        if got:
            print(f"  >>> 命中 impersonate={got}", flush=True)
        else:
            st, head = peek(url)
            print(f"  [plain] {st} {str(head)[:90]}", flush=True)


if __name__ == "__main__":
    main()
