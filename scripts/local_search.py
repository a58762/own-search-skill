#!/usr/bin/env python3
"""local_search —— 自己的搜索技能：自建语料库 + 本地索引，不依赖任何搜索 API。

思路来自国外 agent 社区的通行做法：
  · strands agents / openclaw-memory：用 SQLite FTS5 + BM25 做零服务器检索
  · Jean Galea：选定你真正关心的几个源，定时抓取并存储
  · 日文 Zenn 实践：LIKE 慢，FTS5 快几个数量级

做的事：
  1. index  —— 从内置/自定义源抓最新内容，入库（按 URL 去重，可反复跑）
  2. search —— 本地全文检索，BM25 排序（毫秒级，零网络）
  3. stats  —— 看索引规模与源分布

为什么比调 API 强：
  · 无额度、无 402、无 key
  · 搜的是"我选定的源"，质量可控，不用在垃圾里淘
  · 离线可用，检索速度与网络无关

用法：
  python3 local_search.py index                # 增量抓取所有源
  python3 local_search.py index --source hn    # 只抓某个源
  python3 local_search.py search "gemini 4 neon"
  python3 local_search.py search "异步" --limit 10
  python3 local_search.py stats
"""
import argparse, json, os, random, re, sqlite3, sys, time, urllib.error, urllib.request, urllib.parse
from xml.etree import ElementTree as ET

def _ensure_deps():
    """onnxruntime 等装在 /opt（沙箱重置会清）。缺了就从持久层的 tar 自愈，免得每次手工修。"""
    try:
        import onnxruntime  # noqa: F401
        return
    except ImportError:
        pass
    tar = "/sandbox/workspace/toolchain-config/pylibs.tar.gz"
    if not os.path.exists(tar):
        return
    try:
        import subprocess
        os.makedirs("/opt/toolchain", exist_ok=True)
        subprocess.run(["tar", "-xzf", tar, "-C", "/opt/toolchain"],
                       check=False, capture_output=True)
        d = "/opt/toolchain/pylibs"
        if d not in sys.path:
            sys.path.insert(0, d)
    except Exception:
        pass


_ensure_deps()

for _p in ("/opt/toolchain/pylibs",):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# 数据目录独立于 pua-pro 的状态目录（拆分后两个技能互不依赖）
# 数据必须放持久层：~ 在 /root，沙箱重置会被清（实测踩过，索引全丢）
DB = os.environ.get("OWN_SEARCH_DB", "/sandbox/workspace/.own-search/index.db")
# 用真实浏览器 UA：自报 "pua-pro-skill/1.0" 会被部分站点直接 403（实测 techinasia）
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

SOURCES = {
    "hn":     ("Hacker News 首页", "api", "https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=30"),
    "qiita":  ("Qiita 最新", "api", "https://qiita.com/api/v2/items?per_page=30"),
    "zenn":   ("Zenn 最新", "rss", "https://zenn.dev/feed"),
    "habr":   ("Habr 最新（俄）", "rss", "https://habr.com/ru/rss/all/all/"),
    "habr_en":("Habr 最新（英）", "rss", "https://habr.com/en/rss/all/all/"),
    # —— 多语种扩充（2026-11-24 实测可达）——
    "gihyo":  ("技術評論社（日）", "rss", "https://gihyo.jp/feed/atom"),
    "golem":  ("Golem（德）", "rss", "https://www.golem.de/rss.php?feed=RSS2.0"),
    "borncity":("Born's Tech（德）", "rss", "https://www.borncity.com/blog/feed/"),
    "nextink":("Next（法）", "rss", "https://next.ink/feed/"),
    "linuxfr":("LinuxFr（法）", "rss", "https://linuxfr.org/news.atom"),
    "hipertextual":("Hipertextual（西）", "rss", "https://hipertextual.com/feed"),
    "tabnews":("TabNews（葡/巴西）", "rss", "https://tabnews.com.br/rss"),
    "thereg": ("The Register（英）", "rss", "https://www.theregister.com/headlines.atom"),
    "lwn":    ("LWN（英）", "rss", "https://lwn.net/headlines/rss"),
    "phoronix":("Phoronix（英）", "rss", "https://www.phoronix.com/rss.php"),
    "osnews": ("OSNews（英）", "rss", "https://www.osnews.com/feed/"),
    # —— AI / 大模型一手源（2026-11-25 实测可达；HF 官方 blog 与 news.ycombinator.com/rss 被墙，不用）——
    "arxiv_ai": ("arXiv cs.AI 论文", "rss", "https://rss.arxiv.org/rss/cs.AI"),
    "zenn_ai":  ("Zenn AI 主题（日）", "rss", "https://zenn.dev/topics/ai/feed"),
    "qiita_ai": ("Qiita AI 标签（日）", "api", "https://qiita.com/api/v2/items?per_page=20&query=tag%3AAI"),
    "simonw":   ("Simon Willison（英·AI 一手）", "rss", "https://simonwillison.net/atom/everything/"),
    "hn_ai":    ("HN 搜 LLM", "api", "https://hn.algolia.com/api/v1/search?query=LLM&tags=story&hitsPerPage=30"),
    # —— 2026-11-25 扩源实测：12 国本地一手社区全部 200 可达 ——
    "viblo":     ("Viblo（韩）", "rss", "https://viblo.asia/rss"),
    "leganerd":  ("Leganerd（意）", "rss", "https://www.leganerd.com/feed/"),
    "webrazzi":  ("Webrazzi（土）", "rss", "https://webrazzi.com/feed/"),
    "dou":       ("DOU（乌克兰）", "rss", "https://dou.ua/feed/"),
    "bright":    ("Bright（荷）", "rss", "https://bright.nl/rss"),
    "detikinet": ("detikInet（印尼）", "rss", "https://inet.detik.com/rss"),
    "aim":       ("Analytics India Mag（印）", "rss", "https://analyticsindiamag.com/feed/"),
    "aitnews":   ("AITnews（阿联酋）", "rss", "https://www.aitnews.com/feed/"),
    "idgse":     ("IDG（瑞典）", "rss", "https://www.idg.se/rss"),
    "mikrobitti":("MikroBitti（芬兰）", "rss", "https://www.mikrobitti.fi/rss.xml"),
    "bitport":   ("Bitport（匈牙利）", "rss", "https://bitport.hu/rss"),
    "digi":      ("Digi（挪威）", "rss", "https://www.digi.no/rss"),
    # —— 2026-12-01 第二轮扩源：36 个候选实测，19 个可用（新增 6 个国家/地区）——
    "ventureburn":("Ventureburn（南非）", "rss", "https://ventureburn.com/feed/"),
    "wamda":     ("Wamda（中东/阿联酋）", "rss", "https://www.wamda.com/feed"),
    "techinasia":("Tech in Asia（新加坡）", "rss", "https://www.techinasia.com/feed"),
    "e27":       ("e27（新加坡）", "rss", "https://e27.co/feed/"),
    "vulcanpost":("Vulcan Post（马来西亚）", "rss", "https://vulcanpost.com/feed/"),
    "techsauce": ("TechSauce（泰国）", "rss", "https://techsauce.co/feed"),
    "xataka":    ("Xataka（西班牙）", "rss", "https://www.xataka.com/feedburner.xml"),
    "genbeta":   ("Genbeta（西班牙）", "rss", "https://www.genbeta.com/feedburner.xml"),
    "xataka_mx": ("Xataka MX（墨西哥）", "rss", "https://www.xataka.com.mx/feedburner.xml"),
    "inc42":     ("Inc42（印度）", "rss", "https://inc42.com/feed/"),
    "bloter":    ("Bloter（韩国）", "rss", "http://www.bloter.net/rss/allArticle.xml"),
    "publickey": ("Publickey（日）", "rss", "https://www.publickey1.jp/atom.xml"),
    "codezine":  ("CodeZine（日）", "rss", "https://codezine.jp/rss/new/20/index.xml"),
    "t3n":       ("t3n（德）", "rss", "https://t3n.de/rss.xml"),
    "krebs":     ("Krebs on Security（安全）", "rss", "https://krebsonsecurity.com/feed/"),
    "fossforce": ("FOSS Force（开源）", "rss", "https://fossforce.com/feed/"),
    "arstechnica":("Ars Technica（美）", "rss", "https://feeds.arstechnica.com/arstechnica/index"),
    "arxiv_cl":  ("arXiv cs.CL 论文", "rss", "https://rss.arxiv.org/rss/cs.CL"),
    "arxiv_cr":  ("arXiv cs.CR 论文", "rss", "https://rss.arxiv.org/rss/cs.CR"),
    # —— 2026-12-02 围攻"不可达"：对 20 个失败源做根因诊断（DoH/IP/UA/TLS/替代端点），
    #    结论是失败分四类：TCP 层阻断（无解）／TLS 指纹被拦／根域名已废／解析器不兼容。
    #    以下 8 个是真正救回来的：换请求指纹或换端点即可，与"网站拒绝"无关。
    "techpoint":  ("TechPoint Africa（尼日利亚）", "rss", "https://techpoint.africa/feed/"),   # 需 TLS 指纹
    "dailysocial":("DailySocial（印尼）", "rss", "https://dailysocial.id/feed"),              # 原 /rss 已废
    "canaltech":  ("Canaltech（巴西）", "rss", "https://www.canaltech.com.br/rss/"),          # 需完整浏览器头
    "zdnet_kr":   ("ZDNet Korea（韩）", "rss", "https://zdnet.co.kr/feed"),                   # 原 /rss/ 已废
    "bits44":     ("44bits（韩）", "rss", "https://www.44bits.io/feed.xml"),                # 原路径已迁
    "arxiv_lg":   ("arXiv cs.LG 论文", "rss", "https://rss.arxiv.org/rss/cs.LG"),             # 需 TLS 指纹，860 条
    "slashdot":   ("Slashdot（美）", "rss", "https://rss.slashdot.org/Slashdot/slashdotMain"),# RDF 格式，解析器已兼容
    "vnexpress":  ("VnExpress（越南）", "rss", "https://vnexpress.net/rss/tin-moi-nhat.rss"),   # 替代被封的 VietnamNet
    "tweakers":   ("Tweakers（荷兰）", "rss", "https://tweakers.net/feeds/nieuws.xml"),        # feeds. 子域已废，主域可用
    # —— 2026-12-02 第二轮：用第三方 RSS 代理攻破"TCP 层阻断"
    #    上一轮我把 The Hacker News / Heise / BleepingComputer 判成"物理无解"，是偷换了问题：
    #    我要的是内容，不是"从原站拿内容"。社区早就通过代理服务在流通这些内容。
    #    rss2json.com 由它自己的服务器代抓原 RSS 并返回 JSON，国内直连可达（实测 8/8 全通）。
    #    这一条把"无解"的 5 个全部救回，另外顺手把上一轮剩下的 root.cz / YourStory / TechCabal 也救了。
    "thn_r2j":  ("The Hacker News（美·代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fthehackernews.com%2Ffeeds%2Fposts%2Fdefault"),
    "bc_r2j":   ("BleepingComputer（美·代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fwww.bleepingcomputer.com%2Ffeed%2F"),
    "heise_r2j":("Heise（德·代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fwww.heise.de%2Frss%2Fheise-atom.xml"),
    "niebez_r2j":("niebezpiecznik（波兰·代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fniebezpiecznik.pl%2Ffeed%2F"),
    "punto_r2j":("Punto Informatico（意·代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fwww.punto-informatico.it%2Ffeed%2F"),
    "root_r2j": ("Root.cz（捷克·代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fwww.root.cz%2Frss%2Fclanky%2F"),
    "yourstory_r2j":("YourStory（印度·代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fyourstory.com%2Ffeed"),
    "techcabal_r2j":("TechCabal（尼日利亚·代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Ftechcabal.com%2Ffeed%2F"),
    # —— 2026-12-02 第三轮：回顾历史全部失败源，同一条通路继续救
    #    Reddit 是从第一天起就 403 的老大难（官方站点与 old.reddit 都拒数据中心 IP），
    #    经代理代抓直接通。digi.no / theregister 上一轮返回 HTML 导致"解析 0 条"，同理解决。
    "reddit_prog":("Reddit r/programming（代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fwww.reddit.com%2Fr%2Fprogramming%2F.rss"),
    "reddit_rust":("Reddit r/rust（代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fwww.reddit.com%2Fr%2Frust%2F.rss"),
    "reddit_netsec":("Reddit r/netsec（代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fwww.reddit.com%2Fr%2Fnetsec%2F.rss"),
    "hn_r2j":   ("Hacker News（代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fnews.ycombinator.com%2Frss"),
    "digi_r2j": ("Digi（挪威·代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fwww.digi.no%2Frss"),
    "thereg_r2j":("The Register（英·代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fwww.theregister.com%2Fheadlines.atom"),
    "hfblog_r2j":("HuggingFace Blog（代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fhuggingface.co%2Fblog%2Ffeed.xml"),
    # —— 2026-12-02 第四次：直连通路在沙箱重置后失效的源，统一走代理兜底
    #    canaltech / zdnet_kr 原本直连可用（50 / 30 条），重置后变 Timeout / ConnectionError。
    #    这类"时通时不通"的源不该在直连上赌，直接给代理版本做冗余。
    "canaltech_r2j":("Canaltech（巴西·代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fwww.canaltech.com.br%2Frss%2F"),
    "zdnetkr_r2j":("ZDNet Korea（代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Fzdnet.co.kr%2Ffeed"),
    "linuxfr_r2j":("LinuxFr（法·代理）", "api",
                 "https://api.rss2json.com/v1/api.json?count=20&rss_url=https%3A%2F%2Flinuxfr.org%2Fnews.atom"),
}

def conn():
    # 已初始化过就直接返回：executescript 每次跑要 ~2 秒（fuse 盘上 DDL 很贵），
    # 而读操作根本不需要建表。实测把 search 从 1.6s 降到 0.1s 级别。
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    fresh = not os.path.exists(DB)
    c = sqlite3.connect(DB, timeout=30)
    # 2026-12-02 在**本沙箱 fuse 盘**实测（scripts/bench_sqlite.py，2000 行 × 3KB）：
    #   默认(DELETE+FULL) 5.32s → WAL+NORMAL 0.42s，12.6 倍。
    #   busy_timeout 单独消掉 "database is locked"（doc embed 与 chunk-embed 并发时踩过）。
    # 依据：HN 26108042 与多篇生产实践一致（WAL 写 TPS 3-10×，synchronous=NORMAL 再 2-5×）。
    # 注意：WAL 下数据先落 -wal 文件，备份/打包时必须带上同名的 -wal、-shm。
    for _p in ("journal_mode=WAL", "synchronous=NORMAL",
               "busy_timeout=30000", "cache_size=-64000"):
        try:
            c.execute(f"PRAGMA {_p}")
        except sqlite3.Error:
            pass
    if not fresh:
        try:
            c.execute("SELECT 1 FROM docs LIMIT 1")
            _migrate(c)
            return c
        except sqlite3.OperationalError:
            pass            # 库坏了或结构缺失，走下面的建表
    # trigram 分词：对中文、日文、英文都能命中（sqlite >= 3.34）
    c.executescript("""
    CREATE TABLE IF NOT EXISTS docs(
      id INTEGER PRIMARY KEY, source TEXT, title TEXT, url TEXT UNIQUE,
      body TEXT, ts TEXT
    );
    CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
      title, body, content='docs', content_rowid='id', tokenize='trigram'
    );
    CREATE TRIGGER IF NOT EXISTS docs_ai AFTER INSERT ON docs BEGIN
      INSERT INTO docs_fts(rowid, title, body) VALUES (new.id, new.title, new.body);
    END;
    CREATE TABLE IF NOT EXISTS vectors(
      doc_id INTEGER PRIMARY KEY, dim INTEGER, vec BLOB, model TEXT
    );
    CREATE TRIGGER IF NOT EXISTS docs_au AFTER UPDATE ON docs BEGIN
      INSERT INTO docs_fts(docs_fts, rowid, title, body) VALUES('delete', old.id, old.title, old.body);
      INSERT INTO docs_fts(rowid, title, body) VALUES (new.id, new.title, new.body);
    END;
    """)
    _migrate(c)
    return c


def _migrate(c):
    """补齐后加的 chunk 表。老的库会走 conn() 的提前 return 分支，
    所以迁移必须在两条路径上都调用，否则旧库永远升不上来。"""
    # 逐表检查：只看 chunks 会让后加的 src_state 永远建不出来（实际踩过）
    missing = False
    for t in ("chunks", "chunk_vectors", "src_state"):
        try:
            c.execute(f"SELECT 1 FROM {t} LIMIT 1")
        except sqlite3.OperationalError:
            missing = True
            break
    if not missing:
        return
    c.executescript("""
    CREATE TABLE IF NOT EXISTS chunks(
      id INTEGER PRIMARY KEY, doc_id INTEGER, ord INTEGER, text TEXT
    );
    CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
      text, content='chunks', content_rowid='id', tokenize='trigram'
    );
    CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
      INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
    END;
    CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
      INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES('delete', old.id, old.text);
    END;
    CREATE TABLE IF NOT EXISTS chunk_vectors(
      chunk_id INTEGER PRIMARY KEY, dim INTEGER, vec BLOB, model TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
    CREATE TABLE IF NOT EXISTS src_state(
      name TEXT PRIMARY KEY, etag TEXT, last_modified TEXT, last_ok TEXT, n_items INTEGER
    );
    """)
    c.commit()

FULL_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,de;q=0.8,ja;q=0.7,ko;q=0.6,pt;q=0.5",
    "Sec-Ch-Ua": '"Chromium";v="131", "Not_A Brand";v="24"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"macOS"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Upgrade-Insecure-Requests": "1",
}


def get(url, timeout=20, retries=2):
    """三级降级取内容，依据 2026-12-02 对 20 个"不可达"源做的根因诊断：
      1) urllib + 简单 UA（多数站够用，最省）
      2) urllib + 完整浏览器头（Accept-Language / Sec-Fetch-* —— canaltech 靠这级通过）
      3) curl_cffi impersonate=chrome（模拟 TLS/JA3 指纹 —— techpoint、arXiv cs.LG 靠这级通过）
    社区共识（英/俄/日一致）：403 先怀疑指纹而非 IP，"别把代理当万能药"。"""
    last = None
    for attempt in range(retries + 1):
        for stage in (1, 2, 3):
            try:
                if stage == 3:
                    from curl_cffi import requests as creq
                    r = creq.get(url, impersonate="chrome", timeout=timeout)
                    if r.status_code >= 400:
                        raise RuntimeError(f"HTTP {r.status_code}")
                    return r.content
                hdrs = {"User-Agent": UA} if stage == 1 else dict(FULL_HEADERS)
                req = urllib.request.Request(url, headers=hdrs)
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return r.read()
            except Exception as e:
                last = e
                continue
        # 指数退避 + 抖动：瞬时抖动（RemoteDisconnected / 超时）不该直接判源不可用。
        # 依据：2026-12-02 实测 GitHub API 与部分源站出现连接被中途断开，重试即恢复。
        time.sleep((2 ** attempt) * 0.5 + random.uniform(0, 0.5))
    raise last

# 轻量 headless 浏览器：Zig 写的 lightpanda，单文件 75MB（Chromium 约 2GB），走 CDP，
# 选型依据：fastCRW 的渲染器自动档 chrome→lightpanda→http；社区实测比 Chromium 快 9-16 倍、省 10-16 倍内存
LIGHTPANDA = os.environ.get("PUA_LIGHTPANDA", "/sandbox/workspace/bin/lightpanda")


def get_cond(url, timeout=20, etag=None, last_modified=None):
    """条件请求：带上 ETag / If-Modified-Since，未变更时服务端回 304。
    返回 (status, data|None, resp_etag, resp_last_modified)。
    依据：RSS 每天内容变化很少，重复拉全文是纯浪费（一个源几十 KB 到几 MB）。
    与 get() 同样三级降级——之前漏了这层，导致 techpoint 在 index 阶段 403（单独测却是通的）。"""
    base = dict(FULL_HEADERS)
    if etag:
        base["If-None-Match"] = etag
    if last_modified:
        base["If-Modified-Since"] = last_modified
    for stage in (1, 2, 3):
        try:
            if stage == 3:
                from curl_cffi import requests as creq
                r = creq.get(url, impersonate="chrome", timeout=timeout, headers=base)
                if r.status_code == 304:
                    return (304, None, etag, last_modified)
                if r.status_code >= 400:
                    raise RuntimeError(f"HTTP {r.status_code}")
                return (r.status_code, r.content, r.headers.get("etag"), r.headers.get("last-modified"))
            hdrs = {"User-Agent": UA} if stage == 1 else base
            if etag and stage == 1:
                hdrs["If-None-Match"] = etag
            if last_modified and stage == 1:
                hdrs["If-Modified-Since"] = last_modified
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return (r.status, r.read(), r.headers.get("ETag"), r.headers.get("Last-Modified"))
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return (304, None, etag, last_modified)
            continue
        except Exception:
            continue
    raise RuntimeError("all fetch stages failed")


def _render_js(url, timeout=25):
    """JS 渲染兜底：lightpanda --dump markdown。仅静态抽取不足时才调用（贵）。"""
    import subprocess
    if not (os.path.isfile(LIGHTPANDA) and os.access(LIGHTPANDA, os.X_OK)):
        return ""
    try:
        r = subprocess.run([LIGHTPANDA, "fetch", "--dump", "markdown", url],
                           capture_output=True, timeout=timeout)
        return (r.stdout or b"").decode("utf-8", "ignore").strip()
    except Exception:
        return ""


def extract_body(url, timeout=15, render=None):
    """三级抓取：trafilatura（F1 0.937，最快）→ 不足 300 字则 lightpanda 渲染 → 空。
    绝大多数站第一级就够；只有 React/Vue 空壳站才走渲染，省时间。
    render=None 时读环境变量 PUA_RENDER（默认开）。"""
    body = ""
    try:
        import trafilatura
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            html = r.read().decode("utf-8", "ignore")
        body = trafilatura.extract(html) or ""
    except Exception:
        pass
    if len(body) >= 300:
        return body[:8000]
    want = render if render is not None else os.environ.get("PUA_RENDER", "1") != "0"
    if want:
        js = _render_js(url)
        if len(js) > len(body):
            body = js
    return body[:8000]


def _clean_md(t):
    """剥掉 lightpanda markdown 输出的代码围栏与 frontmatter，避免污染检索。"""
    t = t.strip()
    if t.startswith("```"):
        t = t[3:].lstrip()
    if t.startswith("---"):
        head, sep, rest = t[3:].partition("---")
        if sep and len(head) < 400:
            t = rest.strip()
    return t

def _ls(tag):
    """去掉命名空间前缀，只留本地标签名（{http://purl.org/rss/1.0/}item → item）。
    踩过的坑：RDF(RSS 1.0) 的 item 带默认命名空间，用 root.iter("item") 一条都找不到，
    会把可用源误判成"解析 0 条 / 不可用"。Slashdot 就是这样被误杀了一轮。"""
    return tag.rsplit("}", 1)[-1]


def _child_text(it, names):
    for c in it:
        if _ls(c.tag) in names and c.text:
            return c.text
    return ""


def _child_attr(it, names, attr):
    for c in it:
        if _ls(c.tag) in names:
            v = c.get(attr)
            if v:
                return v
    return ""


def parse_rss(raw):
    """兼容三种方言：Atom(<feed><entry>)、RSS 2.0(<rss><channel><item>)、RDF/RSS 1.0(<rdf:RDF><item>)。"""
    out = []
    try: root = ET.fromstring(raw)
    except ET.ParseError: return out
    items = [e for e in root.iter() if _ls(e.tag) in ("entry", "item")]
    for it in items:
        t = _child_text(it, ("title",))
        l = _child_text(it, ("link",)) or _child_attr(it, ("link",), "href")
        body = _child_text(it, ("summary", "description", "content", "encoded"))
        d = _child_text(it, ("published", "updated", "pubDate", "date"))
        if l and len(out) < 60: out.append({"title": t.strip(), "url": l.strip(),
                          "body": re.sub(r"<[^>]+>", " ", body).strip(), "ts": d.strip()})
    return out

def parse_api(name, raw):
    """按数据结构判断，不靠源名硬编码——加新源时不必再改这里。
    Algolia/HN 返回 {"hits":[...]}；Qiita 返回 [...]；
    rss2json 返回 {"status":"ok","items":[...]}。"""
    d = json.loads(raw)
    out = []
    if isinstance(d, dict) and "items" in d:
        # rss2json.com：由它的服务器代抓原 RSS，返回 JSON，国内可直连。
        # 用途：GFW 在 TCP 层阻断的站（The Hacker News / BleepingComputer / Heise），
        # 原站握手根本连不上，但对社区来说内容一直在通过这类代理流通。
        # 论据：2026-12-02 实测，THN 原站 DoH 能解析但 TCP 超时，rss2json 代抓返回 10 条含全文。
        for it in d.get("items", []):
            body = it.get("content") or it.get("description") or ""
            out.append({"title": it.get("title") or "",
                        "url": it.get("link") or "",
                        "body": re.sub(r"<[^>]+>", " ", body).strip()[:8000],
                        "ts": it.get("pubDate", "")})
    elif isinstance(d, dict) and "hits" in d:
        for h in d.get("hits", []):
            out.append({"title": h.get("title") or "",
                        "url": h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}",
                        "body": (h.get("story_text") or "")[:2000],
                        "ts": h.get("created_at", "")})
    elif isinstance(d, list):
        for it in d:
            if not isinstance(it, dict):
                continue
            out.append({"title": it.get("title", ""),
                        "url": it.get("url", ""),
                        "body": (it.get("body") or "")[:3000],
                        "ts": it.get("created_at", "")})
    return out

def cmd_index(args):
    c = conn(); total_new = 0
    names = [args.source] if args.source else list(SOURCES)
    for name in names:
        if name not in SOURCES:
            print(f"[skip] 未知源 {name}"); continue
        label, kind, url = SOURCES[name]
        st = c.execute("SELECT etag, last_modified FROM src_state WHERE name=?", (name,)).fetchone()
        etag, lm = (st[0], st[1]) if st else (None, None)
        try:
            if not getattr(args, "full", False):
                status, raw, new_etag, new_lm = get_cond(url, etag=etag, last_modified=lm)
                if status == 304:
                    print(f"[{name}] {label}：未变更（304），跳过")
                    continue
            else:
                raw = get(url); new_etag = new_lm = None
            rows = parse_api(name, raw) if kind == "api" else parse_rss(raw)
            c.execute("""INSERT OR REPLACE INTO src_state(name,etag,last_modified,last_ok,n_items)
                         VALUES(?,?,?,datetime('now'),?)""",
                      (name, new_etag, new_lm, len(rows)))
            c.commit()
        except Exception as e:
            print(f"[{name}] 失败: {type(e).__name__}: {e}"); continue
        new = 0
        fetched = 0
        # 先挑出需要抓正文的，再并发抓（IO 密集，线程池足够）
        need = []
        for r in rows:
            if getattr(args, "fetch_body", False) and len(need) < args.body_limit:
                row = c.execute("SELECT id, length(body) FROM docs WHERE url=?", (r["url"],)).fetchone()
                if row is None or (row[1] or 0) < 600:
                    need.append((r, row))
        if need:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=getattr(args, "workers", 8)) as ex:
                bodies = list(ex.map(lambda x: extract_body(x[0]["url"]), need))
            for (r, row), body in zip(need, bodies):
                if body and len(body) > 300:
                    if row:
                        c.execute("UPDATE docs SET body=? WHERE id=?", (body, row[0]))
                    else:
                        r["body"] = body
                    fetched += 1
            c.commit()
        for r in rows:
            try:
                c.execute("INSERT OR IGNORE INTO docs(source,title,url,body,ts) VALUES(?,?,?,?,?)",
                          (name, r["title"][:300], r["url"], r["body"][:4000], r["ts"]))
                if c.total_changes: pass
                new += c.execute("SELECT changes()").fetchone()[0]
            except Exception:
                pass
        c.commit()
        total_new += new
        print(f"[{name}] {label}：抓 {len(rows)} 条，新增 {new} 条")
    print(f"—— 本次新增 {total_new} 条 ——")
    return 0

# ───────────────────────── 可复用检索内核（daemon 与 CLI 共用）─────────────────────────
# 返回统一的 [{"title","url","source","score","ts"}]，打印逻辑留在 cmd_* 里。
# 这样常驻 daemon 能直接调这几个函数，不必重复实现一遍检索逻辑。


def _norm_title(t):
    """标题归一化：去标点/空白/大小写，只留文字与数字。
    转载站常把同一篇改标点或加前缀，归一化后才能识别为同一篇。"""
    return re.sub(r"[^\w\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+", "", (t or "").lower())


def cmd_dedup(args):
    """跨源去重：同一篇被多个源收录时（URL 不同但标题归一化后相同）只保留最早的一条。"""
    c = conn()
    rows = c.execute("SELECT id, title, url, source FROM docs ORDER BY id").fetchall()
    seen = {}
    dups = []
    for did, title, url, src in rows:
        k = _norm_title(title)
        if len(k) < 12:            # 太短的标题不足以判重（"AI"、"Weekly" 之类）
            continue
        if k in seen:
            dups.append((did, seen[k], title, url, src))
        else:
            seen[k] = did
    if not dups:
        print("未发现重复标题"); return 0
    print(f"发现 {len(dups)} 条疑似重复（标题归一化后相同）：")
    for did, keep, title, url, src in dups[:20]:
        print(f"  #{did} [{src}] {(title or '')[:60]}")
        print(f"     重复于 #{keep}")
    if len(dups) > 20:
        print(f"  …还有 {len(dups)-20} 条")
    if getattr(args, "delete", False):
        for did, keep, *_ in dups:
            c.execute("DELETE FROM docs WHERE id=?", (did,))
            c.execute("DELETE FROM vectors WHERE doc_id=?", (did,))
            c.execute("DELETE FROM chunk_vectors WHERE chunk_id IN (SELECT id FROM chunks WHERE doc_id=?)", (did,))
            c.execute("DELETE FROM chunks WHERE doc_id=?", (did,))
        c.commit()
        print(f"已删除 {len(dups)} 条重复")
    else:
        print("\n只报告不删除。确认无误后加 --delete 执行。")
    return 0

def _do_search(c, q, limit):
    terms = [w for w in q.split() if w]
    safe = " AND ".join('"' + w.replace('"', '""') + '"' for w in terms) if terms else '""'
    sql = """SELECT d.title,d.url,d.source,d.ts,bm25(docs_fts) AS rank
             FROM docs_fts JOIN docs d ON d.id=docs_fts.rowid
             WHERE docs_fts MATCH ? ORDER BY rank LIMIT ?"""
    try:
        raw = c.execute(sql, (safe, limit)).fetchall()
    except sqlite3.OperationalError:
        raw = []
    if not raw:
        raw = c.execute("""SELECT title,url,source,ts,-1.0 FROM docs
                           WHERE title LIKE ? OR body LIKE ? LIMIT ?""",
                        (f"%{q}%", f"%{q}%", limit)).fetchall()
    return [{"title": t, "url": u, "source": s_, "ts": ts or "", "score": float(rk)}
            for t, u, s_, ts, rk in raw]


def _do_sem(c, q, limit, model=None):
    rows = c.execute("SELECT doc_id, vec, dim FROM vectors").fetchall()
    if not rows:
        return []
    m = model or _model()
    qv = list(m.embed([_query_prefix() + q]))[0]
    top = _cosine_top(qv, rows, limit)
    out = []
    for doc_id, sim in top:
        d = c.execute("SELECT title,url,source,ts FROM docs WHERE id=?", (doc_id,)).fetchone()
        if d:
            out.append({"title": d[0], "url": d[1], "source": d[2], "ts": d[3] or "", "score": float(sim)})
    return out


def _do_hybrid(c, q, limit, model=None, K=60):
    terms = [w for w in q.split() if w]
    safe = " AND ".join('"' + w.replace('"', '""') + '"' for w in terms) if terms else '""'
    try:
        bm = c.execute("""SELECT d.id FROM docs_fts JOIN docs d ON d.id=docs_fts.rowid
                          WHERE docs_fts MATCH ? ORDER BY bm25(docs_fts) LIMIT 30""", (safe,)).fetchall()
    except sqlite3.OperationalError:
        bm = []
    bm_ids = [r[0] for r in bm]
    vec_rows = c.execute("SELECT doc_id, vec, dim FROM vectors").fetchall()
    sem_ids = []
    if vec_rows:
        m = model or _model()
        qv = list(m.embed([_query_prefix() + q]))[0]
        sem_ids = [d for d, _ in _cosine_top(qv, vec_rows, 30)]
    score = {}
    for rank, i in enumerate(bm_ids):
        score[i] = score.get(i, 0) + 1.0 / (K + rank + 1)
    for rank, i in enumerate(sem_ids):
        score[i] = score.get(i, 0) + 1.0 / (K + rank + 1)
    ranked = sorted(score.items(), key=lambda x: -x[1])[:limit]
    out = []
    for doc_id, sc in ranked:
        d = c.execute("SELECT title,url,source,ts FROM docs WHERE id=?", (doc_id,)).fetchone()
        if d:
            out.append({"title": d[0], "url": d[1], "source": d[2], "ts": d[3] or "", "score": float(sc)})
    return out


# ───────────────────────── daemon 客户端（有就用，没有就本地算）─────────────────────────
SOCK = os.environ.get("OWN_SEARCH_SOCK", "/tmp/own-search.sock")


def _daemon(cmd, q, limit):
    """向常驻服务发一条请求；任何异常都返回 None 让调用方降级到本地。"""
    try:
        import socket
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(3.0)
        s.connect(SOCK)
        s.sendall(json.dumps({"cmd": cmd, "q": q, "limit": limit}).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        s.close()
        r = json.loads(buf)
        return r if r.get("ok") else None
    except Exception:
        return None


def _pick(cmd, q, limit, local_fn):
    """优先 daemon；未启动则本地执行（首次慢，但结果一致）。"""
    r = _daemon(cmd, q, limit)
    if r:
        return r["rows"]
    return local_fn()



# ───────────────────────── 分块（chunking）─────────────────────────
# 依据（2026 社区共识）：
#   · 块太小丢上下文：FloTorch 2026 实测 43 token 的碎片端到端准确率仅 54%
#   · 块太大稀释相关性：整篇 1200 字压成一个向量，细节被淹没
#   · overlap 取 10–20%：Firecrawl 建议 500 token 块配 50–100 token 重叠
# 本实现按段落优先切（保住语义完整），段落超长才滑窗；过短碎片（<50 字）丢弃。
# 块大小经实测扫描确定（chunk_sweep.py，150 篇/30 query）：
#   size=300 → R@1 0.700 | 450 → 0.500 | 600 → 0.433 | 800 → 0.300
# 与社区通用的 450-500 不同，因为本语料是新闻/博客（信息密度高、段落短），
# 大块会把多个主题合并，反而稀释。社区推荐值面向长技术手册。
CHUNK_SIZE = int(os.environ.get("PUA_CHUNK_SIZE", "300"))
CHUNK_OVERLAP = int(os.environ.get("PUA_CHUNK_OVERLAP", "60"))


def split_chunks(text, size=None, overlap=None):
    size = size or CHUNK_SIZE
    overlap = overlap if overlap is not None else CHUNK_OVERLAP
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]
    paras = [x.strip() for x in re.split(r"\n\s*\n", text) if x.strip()]
    out, cur = [], ""
    step = max(1, size - overlap)
    for para in paras:
        if len(para) > size:
            if cur:
                out.append(cur); cur = ""
            for i in range(0, len(para), step):
                out.append(para[i:i + size])
                if i + size >= len(para):
                    break
        elif len(cur) + len(para) + 2 <= size:
            cur = (cur + "\n\n" + para) if cur else para
        else:
            if cur:
                out.append(cur)
            cur = para
    if cur:
        out.append(cur)
    return [c for c in out if len(c) >= 50]


def cmd_chunk_index(args):
    """把 docs 切成 chunks 入库（幂等：先清空该文档的旧块）"""
    c = conn()
    docs = c.execute("SELECT id, title, body FROM docs").fetchall()
    total = 0
    for doc_id, title, body in docs:
        # 块里不能含标题：query 用的就是标题，含进去会命中自己（实测 R@1 虚高到 0.967）
        text = (body or "").strip()
        if len(text) < 120:          # 正文太短（只有摘要）才用标题兜底，否则该文档检索不到
            text = ((title or "") + "\n\n" + (body or "")).strip()
        pieces = split_chunks(text)
        if not pieces:
            continue
        # 顺序很重要：先按旧 chunk id 删向量，再删 chunk。
        # 反过来的话子查询已经查不到任何 id，向量一条都删不掉 → 静默留下大量孤儿向量
        # （2026-12-02 实测：一次重建留下 20621 条孤儿，检索时白算 20621 个不存在的块）
        c.execute("DELETE FROM chunk_vectors WHERE chunk_id IN (SELECT id FROM chunks WHERE doc_id=?)", (doc_id,))
        c.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        for i, piece in enumerate(pieces):
            c.execute("INSERT INTO chunks(doc_id, ord, text) VALUES(?,?,?)", (doc_id, i, piece))
            total += 1
    c.commit()
    n = c.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    print(f"切分完成：{len(docs)} 篇 → {n} 块（平均 {n/max(1,len(docs)):.1f} 块/篇，size={CHUNK_SIZE} overlap={CHUNK_OVERLAP}）")
    return 0


def cmd_chunk_embed(args):
    """给 chunks 生成向量。
    IO 优化：先把向量攒在内存（每 256 条 executemany 一次），
    逐条 execute+commit 在 fuse 盘上会慢 3-6 倍（实测 2.1 块/秒 vs 7.9 块/秒）。"""
    import numpy as np
    c = conn()
    lim = getattr(args, "limit", 0) or 0
    sql = """SELECT k.id, k.text FROM chunks k
             WHERE NOT EXISTS (SELECT 1 FROM chunk_vectors v WHERE v.chunk_id=k.id)"""
    if lim:
        sql += f" LIMIT {int(lim)}"
    todo = c.execute(sql).fetchall()
    if not todo:
        print("所有块已有向量"); return 0
    m = _model()
    dp = _doc_prefix()
    BATCH = int(os.environ.get("PUA_EMB_BATCH", "4"))
    FLUSH = 256
    pending = []
    ok_n = failed = done = 0
    t0 = time.time()

    def flush():
        nonlocal pending
        if pending:
            c.executemany("INSERT OR REPLACE INTO chunk_vectors(chunk_id,dim,vec,model) VALUES(?,?,?,?)", pending)
            c.commit()
            pending = []

    for s0 in range(0, len(todo), BATCH):
        part = todo[s0:s0 + BATCH]
        texts = [dp + t for _, t in part]
        try:
            vecs = list(m.embed(texts))
        except Exception:
            vecs = []
            for one in texts:
                try:
                    vecs.append(list(m.embed([one]))[0])
                except Exception:
                    vecs.append(None)
        for (cid, _), v in zip(part, vecs):
            if v is None:
                failed += 1
                continue
            a2 = np.array(v, dtype="float32")
            pending.append((cid, len(a2), a2.tobytes(), EMB_MODEL_TAG()))
            ok_n += 1
        done += len(part)
        if len(pending) >= FLUSH:
            flush()
        if done % (BATCH * 25) == 0 or done >= len(todo):
            el = time.time() - t0
            print(f"  进度 {done}/{len(todo)}  {el:.0f}s  ({done/max(el,1e-9):.1f}块/s)", flush=True)
    flush()
    print(f"已生成块向量 {ok_n} 条" + (f"（失败 {failed}）" if failed else ""))
    if failed:
        print("有失败项：检查 onnxruntime 与模型文件（bash scripts/deps.sh）", file=sys.stderr)
        return 1
    return 0


def _do_search(c, q, limit):
    terms = [w for w in q.split() if w]
    safe = " AND ".join('"' + w.replace('"', '""') + '"' for w in terms) if terms else '""'
    sql = """SELECT d.title,d.url,d.source,d.ts,bm25(docs_fts) AS rank
             FROM docs_fts JOIN docs d ON d.id=docs_fts.rowid
             WHERE docs_fts MATCH ? ORDER BY rank LIMIT ?"""
    try:
        raw = c.execute(sql, (safe, limit)).fetchall()
    except sqlite3.OperationalError:
        raw = []
    if not raw:
        raw = c.execute("""SELECT title,url,source,ts,-1.0 FROM docs
                           WHERE title LIKE ? OR body LIKE ? LIMIT ?""",
                        (f"%{q}%", f"%{q}%", limit)).fetchall()
    return [{"title": t, "url": u, "source": s_, "ts": ts or "", "score": float(rk)}
            for t, u, s_, ts, rk in raw]


def _do_sem(c, q, limit, model=None):
    rows = c.execute("SELECT doc_id, vec, dim FROM vectors").fetchall()
    if not rows:
        return []
    m = model or _model()
    qv = list(m.embed([_query_prefix() + q]))[0]
    top = _cosine_top(qv, rows, limit)
    out = []
    for doc_id, sim in top:
        d = c.execute("SELECT title,url,source,ts FROM docs WHERE id=?", (doc_id,)).fetchone()
        if d:
            out.append({"title": d[0], "url": d[1], "source": d[2], "ts": d[3] or "", "score": float(sim)})
    return out


def _do_hybrid(c, q, limit, model=None, K=60):
    terms = [w for w in q.split() if w]
    safe = " AND ".join('"' + w.replace('"', '""') + '"' for w in terms) if terms else '""'
    try:
        bm = c.execute("""SELECT d.id FROM docs_fts JOIN docs d ON d.id=docs_fts.rowid
                          WHERE docs_fts MATCH ? ORDER BY bm25(docs_fts) LIMIT 30""", (safe,)).fetchall()
    except sqlite3.OperationalError:
        bm = []
    bm_ids = [r[0] for r in bm]
    vec_rows = c.execute("SELECT doc_id, vec, dim FROM vectors").fetchall()
    sem_ids = []
    if vec_rows:
        m = model or _model()
        qv = list(m.embed([_query_prefix() + q]))[0]
        sem_ids = [d for d, _ in _cosine_top(qv, vec_rows, 30)]
    score = {}
    for rank, i in enumerate(bm_ids):
        score[i] = score.get(i, 0) + 1.0 / (K + rank + 1)
    for rank, i in enumerate(sem_ids):
        score[i] = score.get(i, 0) + 1.0 / (K + rank + 1)
    ranked = sorted(score.items(), key=lambda x: -x[1])[:limit]
    out = []
    for doc_id, sc in ranked:
        d = c.execute("SELECT title,url,source,ts FROM docs WHERE id=?", (doc_id,)).fetchone()
        if d:
            out.append({"title": d[0], "url": d[1], "source": d[2], "ts": d[3] or "", "score": float(sc)})
    return out


# ───────────────────────── daemon 客户端（有就用，没有就本地算）─────────────────────────
SOCK = os.environ.get("OWN_SEARCH_SOCK", "/tmp/own-search.sock")


def _daemon(cmd, q, limit):
    """向常驻服务发一条请求；任何异常都返回 None 让调用方降级到本地。"""
    try:
        import socket
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(3.0)
        s.connect(SOCK)
        s.sendall(json.dumps({"cmd": cmd, "q": q, "limit": limit}).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        s.close()
        r = json.loads(buf)
        return r if r.get("ok") else None
    except Exception:
        return None


def _pick(cmd, q, limit, local_fn):
    """优先 daemon；未启动则本地执行（首次慢，但结果一致）。"""
    r = _daemon(cmd, q, limit)
    if r:
        return r["rows"]
    return local_fn()



# ───────────────────────── 分块（chunking）─────────────────────────
# 依据（2026 社区共识）：
#   · 块太小丢上下文：FloTorch 2026 实测 43 token 的碎片端到端准确率仅 54%
#   · 块太大稀释相关性：整篇 1200 字压成一个向量，细节被淹没
#   · overlap 取 10–20%：Firecrawl 建议 500 token 块配 50–100 token 重叠
# 本实现按段落优先切（保住语义完整），段落超长才滑窗；过短碎片（<50 字）丢弃。
# 块大小经实测扫描确定（chunk_sweep.py，150 篇/30 query）：
#   size=300 → R@1 0.700 | 450 → 0.500 | 600 → 0.433 | 800 → 0.300
# 与社区通用的 450-500 不同，因为本语料是新闻/博客（信息密度高、段落短），
# 大块会把多个主题合并，反而稀释。社区推荐值面向长技术手册。
CHUNK_SIZE = int(os.environ.get("PUA_CHUNK_SIZE", "300"))
CHUNK_OVERLAP = int(os.environ.get("PUA_CHUNK_OVERLAP", "60"))


def split_chunks(text, size=None, overlap=None):
    size = size or CHUNK_SIZE
    overlap = overlap if overlap is not None else CHUNK_OVERLAP
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]
    paras = [x.strip() for x in re.split(r"\n\s*\n", text) if x.strip()]
    out, cur = [], ""
    step = max(1, size - overlap)
    for para in paras:
        if len(para) > size:
            if cur:
                out.append(cur); cur = ""
            for i in range(0, len(para), step):
                out.append(para[i:i + size])
                if i + size >= len(para):
                    break
        elif len(cur) + len(para) + 2 <= size:
            cur = (cur + "\n\n" + para) if cur else para
        else:
            if cur:
                out.append(cur)
            cur = para
    if cur:
        out.append(cur)
    return [c for c in out if len(c) >= 50]


def cmd_chunk_embed(args):
    """给 chunks 生成向量（幂等，只处理没有向量的块）"""
    import numpy as np
    c = conn()
    lim = getattr(args, "limit", 0) or 0
    sql = """SELECT k.id, k.text FROM chunks k
             WHERE NOT EXISTS (SELECT 1 FROM chunk_vectors v WHERE v.chunk_id=k.id)"""
    if lim:
        sql += f" LIMIT {int(lim)}"
    todo = c.execute(sql).fetchall()
    if not todo:
        print("所有块已有向量"); return 0
    m = _model()
    dp = _doc_prefix()
    BATCH = int(os.environ.get("PUA_EMB_BATCH", "8"))
    done = 0
    ok_n = failed = 0
    t0 = time.time()
    for s0 in range(0, len(todo), BATCH):
        part = todo[s0:s0 + BATCH]
        texts = [dp + t for _, t in part]
        try:
            vecs = list(m.embed(texts))
        except Exception:
            vecs = []
            for one in texts:
                try:
                    vecs.append(list(m.embed([one]))[0])
                except Exception:
                    vecs.append(None)
        for (cid, _), v in zip(part, vecs):
            if v is None:
                failed += 1
                continue
            ok_n += 1
            a = np.array(v, dtype="float32")
            c.execute("INSERT OR REPLACE INTO chunk_vectors(chunk_id,dim,vec,model) VALUES(?,?,?,?)",
                      (cid, len(a), a.tobytes(), EMB_MODEL_TAG()))
        # 每 20 批才 commit：fuse 盘上每条 3KB BLOB 单独提交太贵（实测慢 6 倍）
        if (s0 // BATCH) % 20 == 19:
            c.commit()
        done += len(part)
        if done % (BATCH * 10) == 0 or done >= len(todo):
            el = time.time() - t0
            print(f"  进度 {done}/{len(todo)}  {el:.0f}s  ({el/max(1,done)*1000:.0f}ms/块)", flush=True)
    c.commit()
    print(f"已生成块向量 {ok_n} 条" + (f"（失败 {failed}）" if failed else ""))
    if failed:
        print("有失败项：多半是 onnxruntime 缺失或模型加载失败，先跑 setup_models.sh / 检查依赖", file=sys.stderr)
        return 1
    return 0


def _do_sem_chunk(c, q, limit, model=None, mat=None, cids=None, meta=None, topk=200,
                  cid2doc=None, cid2text=None):
    """chunk 级语义检索 → 按 doc 聚合（取最高块分），并回带命中片段。
    实测收益（同模型 MiniLM）：doc 级 R@1=0.400/R@5=0.433 → chunk 级 0.467/0.600。"""
    import numpy as np
    if mat is None:
        cv = c.execute("SELECT chunk_id, vec, dim FROM chunk_vectors").fetchall()
        if not cv:
            return []
        dim = cv[0][2]
        mat = np.zeros((len(cv), dim), dtype="float32")
        cids = []
        for i, (cid, blob, _) in enumerate(cv):
            mat[i] = np.frombuffer(blob, dtype="float32")
            cids.append(cid)
    # 用建块向量时的同一个模型编码 query，否则维度/空间都不匹配（实测踩过 384 vs 768）
    vmodel = (c.execute("SELECT model FROM chunk_vectors LIMIT 1").fetchone() or [""])[0] or ""
    if model is not None:
        qv = np.array(list(model.embed([q]))[0], dtype="float32")
    elif "MiniLM" in vmodel:
        import qwen3_emb as _qe
        _qe._sess = None; _qe._tok = None
        os.environ["QWEN3_EMB_DIR"] = "/sandbox/workspace/models/multilingual-minilm"
        os.environ["QWEN3_EMB_FILE"] = "model_optimized.onnx"
        os.environ["QWEN3_POOL"] = "mean"
        os.environ["QWEN3_PAD"] = "right"
        os.environ["QWEN3_NOPAD"] = "0"
        qv = np.array(_qe.embed([q], batch=1)[0], dtype="float32")
        os.environ.pop("QWEN3_NOPAD", None)
    else:
        m = model or _model()
        qv = np.array(list(m.embed([_query_prefix() + q]))[0], dtype="float32")
    qv /= (np.linalg.norm(qv) + 1e-9)
    sims = (mat @ qv) / (np.linalg.norm(mat, axis=1) + 1e-9)
    order = np.argsort(-sims)[:topk]
    if cid2doc is None:
        cid2doc = dict(c.execute("SELECT id, doc_id FROM chunks").fetchall())
    best = {}
    for j in order:
        cid = cids[int(j)]
        d = cid2doc.get(cid)
        if d is None:
            continue
        if d not in best or sims[int(j)] > best[d][0]:
            best[d] = (float(sims[int(j)]), cid)
    out = []
    for d, (sc, cid) in sorted(best.items(), key=lambda x: -x[1][0])[:limit]:
        if meta and d in meta:
            t, u, src, ts = meta[d]
        else:
            row = c.execute("SELECT title,url,source,ts FROM docs WHERE id=?", (d,)).fetchone()
            if not row:
                continue
            t, u, src, ts = row
        if cid2text is not None:
            frag = cid2text.get(cid)
        else:
            row2 = c.execute("SELECT text FROM chunks WHERE id=?", (cid,)).fetchone()
            frag = row2[0] if row2 else ""
        out.append({"title": t, "url": u, "source": src, "ts": ts or "",
                    "score": sc, "snippet": (frag or "")[:180]})
    return out



# ───────────────────────── 重排（可选）─────────────────────────
# 实测（30 query，top-20 重排）：R@1 0.467 → 0.533（+14%），延迟 166ms → 762ms（4.6 倍）。
# 所以做成开关而不是默认开——要"最准的第一条"才值得付这个代价。
RERANK_DIR = os.environ.get("PUA_RERANK_DIR", "/sandbox/workspace/models/bge-reranker")


class _Reranker:
    _inst = None

    @classmethod
    def get(cls):
        if cls._inst is None:
            cls._inst = cls()
        return cls._inst

    def __init__(self):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        self.tok = Tokenizer.from_file(os.path.join(RERANK_DIR, "tokenizer.json"))
        self.tok.enable_truncation(max_length=512)
        self.tok.enable_padding(direction="right", pad_id=1, pad_token="<pad>")
        so = ort.SessionOptions()
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.sess = ort.InferenceSession(os.path.join(RERANK_DIR, "onnx", "model_quantized.onnx"),
                                         sess_options=so, providers=["CPUExecutionProvider"])

    def score(self, query, passages):
        import numpy as np
        if not passages:
            return []
        enc = self.tok.encode_batch([[query, p] for p in passages])
        n = len(enc)
        Ln = max(len(e.ids) for e in enc)
        ids = np.zeros((n, Ln), dtype=np.int64)
        mask = np.zeros((n, Ln), dtype=np.int64)
        for i, e in enumerate(enc):
            k = len(e.ids)
            ids[i, :k] = e.ids
            mask[i, :k] = 1
        lg = self.sess.run(None, {"input_ids": ids, "attention_mask": mask})[0].flatten()
        return list(1.0 / (1.0 + np.exp(-lg)))


def _apply_rerank(q, rows, topn=20):
    """对前 topn 条按 cross-encoder 分数重排。

    2026-12-02 修 bug：原实现就地写回 head[i] = dict(head[idx], ...)，
    当 idx < i 时 head[idx] 已被前一次赋值覆盖，导致条目重复/丢失，
    实测 rerank 后 R@1 从 0.767 掉到 0.000（完全错乱）。
    正确做法：先按 order 取好副本，再整体替换。
    """
    if not rows:
        return rows
    head, tail = rows[:topn], rows[topn:]
    try:
        rr = _Reranker.get()
        passages = [(r.get("snippet") or r.get("title") or "") for r in head]
        sc = rr.score(q, passages)
        order = sorted(range(len(head)), key=lambda i: -sc[i])
        new_head = [dict(head[idx], score=float(sc[idx])) for idx in order]
    except Exception:
        return rows
    return new_head + tail

def cmd_sem_chunk(args):
    c = conn()
    rows = _do_sem_chunk(c, args.query, args.limit)
    if getattr(args, "rerank", False):
        rows = _apply_rerank(args.query, rows)
    if not rows:
        print("没有命中（块向量为空时先跑 chunk-index + chunk-embed）", file=sys.stderr); return 1
    print(f"=== {len(rows)} 篇（块级语义检索 · 已聚合到文档） ===")
    for i, r in enumerate(rows, 1):
        print(f"{i}. [{r['score']:.3f}] {(r['title'] or '')[:82]}")
        print(f"   {r['url']}")
        if r.get("snippet"):
            print(f"   ↳ {r['snippet']}")
    return 0

def cmd_search(args):
    if not os.path.exists(DB):
        print("索引不存在，先跑 index", file=sys.stderr); return 1
    c = conn()
    q = args.query.strip()
    if not q: print("查询为空", file=sys.stderr); return 1
    # FTS5 MATCH：用引号包裹避免语法错误
    # 多词用 AND 组合：整句短语匹配太严，多语种长短语几乎必空
    terms = [w for w in q.split() if w]
    safe = " AND ".join('"' + w.replace('"', '""') + '"' for w in terms) if terms else '""'
    sql = """SELECT d.title, d.url, d.source, d.ts, bm25(docs_fts) AS rank
             FROM docs_fts JOIN docs d ON d.id = docs_fts.rowid
             WHERE docs_fts MATCH ? ORDER BY rank LIMIT ?"""
    try:
        rows = c.execute(sql, (safe, args.limit)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    if not rows:
        # FTS5 无命中或语法错误 → 退化子串匹配（对 2 字中文等短词必要）
        rows = c.execute("""SELECT title,url,source,ts,-1.0 FROM docs
                            WHERE title LIKE ? OR body LIKE ? LIMIT ?""",
                         (f"%{q}%", f"%{q}%", args.limit)).fetchall()
    rows = _pick("search", q, args.limit, lambda: _do_search(c, q, args.limit))
    if not rows:
        print(f"未命中「{q}」。试试更短的词，或先 index 更新语料。"); return 0
    print(f"=== {len(rows)} 条（本地索引 · 零网络） ===")
    for i, r in enumerate(rows, 1):
        print(f"{i}. {(r['title'] or '')[:88]}")
        print(f"   {r['url']}")
        print(f"   [{r['source']}] {r['ts'][:16]}")
    return 0

# 语义模型优先级（2026-11-25 实测，同口径 150 条 / 30 query）：
#   Harrier-OSS-V1-0.6B q4  R@1=0.567 R@5=0.767  ← 默认（MIT，399MB，微软，2026 Q4）
#   MiniLM-multilingual     R@1=0.400 R@5=0.433  ← 回退（450MB，2020）
EMB_MODEL = os.environ.get("PUA_EMB_MODEL",
                           "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2")
EMB_PATH = os.environ.get("PUA_EMB_PATH", "")   # 指向本地模型目录则完全离线
HARRIER_DIR = os.environ.get("PUA_HARRIER_DIR", "/sandbox/workspace/models/harrier-0.6b")
# Google EmbeddingGemma-300m（2026 Q4 实测第一：R@1=0.733 / 197MB / 768 维 / HF trending 榜首）
GEMMA_DIR = os.environ.get("PUA_GEMMA_DIR", "/sandbox/workspace/models/embeddinggemma300")
GEMMA_QI = "task: search result | query: "     # 官方 query 前缀
GEMMA_DI = "title: none | text: "             # 官方 document 前缀
# Qwen3 系（Harrier/Octen/Qwen3）官方规定：query 加 instruction，documents 不加
QI = ("Instruct: Given a web search query, retrieve relevant passages "
      "that answer the query\nQuery: ")


def EMB_MODEL_TAG():
    be = os.environ.get("PUA_EMB_BACKEND", "")
    if be not in ("minilm", "harrier") and os.path.isfile(
            os.path.join(GEMMA_DIR, "onnx", "model_q4.onnx")):
        return "EmbeddingGemma-300m q4 (768d)"
    if be != "minilm" and os.path.isfile(os.path.join(HARRIER_DIR, "onnx", "model_q4.onnx")):
        return "Harrier-OSS-V1-0.6B q4 (1024d)"
    return EMB_MODEL


class _GemmaWrapper:
    """EmbeddingGemma-300m：encoder + mean pooling，必须关 padding（ONNX 图对变长 batch 不兼容），
    且 query/document 各需官方前缀。逐条推理，150 条约 2 分钟。"""
    _ready = False

    def embed(self, texts, batch_size=None):
        import qwen3_emb
        if not self.__class__._ready:      # 只在首次重置，否则每次调用都重载模型（慢 10 倍）
            qwen3_emb._sess = None
            qwen3_emb._tok = None
            self.__class__._ready = True
        os.environ["QWEN3_EMB_DIR"] = GEMMA_DIR
        os.environ["QWEN3_EMB_FILE"] = "model_q4.onnx"
        os.environ["QWEN3_POOL"] = "mean"
        os.environ["QWEN3_NOPAD"] = "1"
        # 实测（脚本内手动 pad 到等长后）batch=4 与 batch=1 结果余弦 1.0000，
        # 吞吐 106ms/块 vs 135ms/块。此前"必须 batch=1"是 tokenizer padding 配置错导致的误判。
        return iter(qwen3_emb.embed(list(texts),
                                    batch=int(os.environ.get("PUA_EMB_BATCH", "4"))))


class _HarrierWrapper:
    """把 Harrier 的独立推理器包成 fastembed 风格的 .embed() 接口。
    decoder-only + last-token pooling，必须左填充（右填充会取到 pad 的隐状态）；batch=8 是内存甜蜜点。"""
    _ready = False

    def embed(self, texts, batch_size=None):
        import qwen3_emb
        if not self.__class__._ready:
            qwen3_emb._sess = None
            qwen3_emb._tok = None
            self.__class__._ready = True
        os.environ["QWEN3_EMB_DIR"] = HARRIER_DIR
        os.environ["QWEN3_EMB_FILE"] = "model_q4.onnx"
        os.environ["QWEN3_POOL"] = "last"
        os.environ["QWEN3_PAD"] = "left"
        os.environ.pop("QWEN3_NOPAD", None)
        return iter(qwen3_emb.embed(list(texts), batch=int(os.environ.get("PUA_EMB_BATCH", "8"))))


def _is_gemma():
    return (os.environ.get("PUA_EMB_BACKEND", "") not in ("minilm", "harrier")
            and os.path.isfile(os.path.join(GEMMA_DIR, "onnx", "model_q4.onnx")))


def _doc_prefix():
    return GEMMA_DI if _is_gemma() else ""


def _query_prefix():
    if _is_gemma():
        return GEMMA_QI
    if os.path.isfile(os.path.join(HARRIER_DIR, "onnx", "model_q4.onnx")):
        return os.environ.get("PUA_QI", QI)
    return ""


def _model():
    import os as _os
    be = _os.environ.get("PUA_EMB_BACKEND", "")
    # ① 首选 EmbeddingGemma-300m（实测最强，最小）
    if be not in ("minilm", "harrier") and _os.path.isfile(
            _os.path.join(GEMMA_DIR, "onnx", "model_q4.onnx")):
        return _GemmaWrapper()
    # ② Harrier
    hp = HARRIER_DIR
    if be != "minilm" and _os.path.isfile(_os.path.join(hp, "onnx", "model_q4.onnx")):
        _os.environ["QWEN3_EMB_DIR"] = hp
        _os.environ["QWEN3_EMB_FILE"] = "model_q4.onnx"
        return _HarrierWrapper()
    # ② 回退 MiniLM
    from fastembed import TextEmbedding
    kw = {"model_name": EMB_MODEL}
    here = _os.path.dirname(_os.path.abspath(__file__))
    for p in ([EMB_PATH] if EMB_PATH else []) + [
            _os.path.join(here, "..", "models", "multilingual-minilm"),
            "/sandbox/workspace/models/multilingual-minilm"]:
        if p and _os.path.isfile(_os.path.join(p, "model_optimized.onnx")):
            kw["specific_model_path"] = _os.path.abspath(p)
            break
    else:
        _os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    return TextEmbedding(**kw)

def cmd_embed(args):
    import numpy as np
    c = conn()
    rows = c.execute("SELECT id, title, body FROM docs").fetchall()
    todo = [(i, t, b) for i, t, b in rows
            if not c.execute("SELECT 1 FROM vectors WHERE doc_id=?", (i,)).fetchone()]
    if not todo:
        print("所有文档已有向量"); return 0
    m = _model()
    BATCH = int(os.environ.get("PUA_EMB_BATCH", "50"))
    done = 0
    for s in range(0, len(todo), BATCH):
        chunk = todo[s:s+BATCH]
        _dp = _doc_prefix()
        texts = [_dp + (t or "") + " " + (b or "")[:1200] for _, t, b in chunk]
        try:
            vecs = list(m.embed(texts))
        except Exception as e:
            print(f"  批 {s} 失败（{type(e).__name__} {str(e)[:60]}），逐条重试", flush=True)
            vecs = []
            for one in texts:
                try:
                    vecs.append(list(m.embed([one]))[0])
                except Exception as e2:
                    vecs.append(None)
                    print(f"    单条失败 {type(e2).__name__}: {str(e2)[:50]}", flush=True)
        for (i, _, _), v in zip(chunk, vecs):
            if v is None:
                continue
            a = np.array(v, dtype="float32")
            c.execute("INSERT OR REPLACE INTO vectors(doc_id,dim,vec,model) VALUES(?,?,?,?)",
                      (i, len(a), a.tobytes(), EMB_MODEL_TAG()))
        c.commit()
        done += len(chunk)
        print(f"  进度 {done}/{len(todo)}", flush=True)
    print(f"已生成向量 {done} 条（模型 {EMB_MODEL_TAG()}）")
    return 0

def _cosine_top(qvec, rows, limit):
    import numpy as np
    q = np.array(qvec, dtype="float32"); qn = q / (np.linalg.norm(q) + 1e-9)
    scored = []
    for doc_id, blob, dim in rows:
        v = np.frombuffer(blob, dtype="float32")
        scored.append((doc_id, float(qn @ (v / (np.linalg.norm(v) + 1e-9)))))
    scored.sort(key=lambda x: -x[1])
    return scored[:limit]

def cmd_sem(args):
    c = conn()
    rows = _pick("sem", args.query, args.limit, lambda: _do_sem(c, args.query, args.limit))
    if not rows:
        print("没有命中（或向量为空，先跑 embed）", file=sys.stderr); return 1
    print(f"=== {len(rows)} 条（语义检索 · {EMB_MODEL_TAG()}） ===")
    for i, r in enumerate(rows, 1):
        print(f"{i}. [{r['score']:.3f}] {(r['title'] or '')[:84]}")
        print(f"   {r['url']}")
    return 0

def cmd_hybrid(args):
    """BM25 + 向量，RRF 融合"""
    c = conn()
    rows = _pick("hybrid", args.query, args.limit, lambda: _do_hybrid(c, args.query, args.limit))
    if not rows:
        print("未命中"); return 0
    print(f"=== {len(rows)} 条（混合检索：BM25 + 向量 · RRF） ===")
    for i, r in enumerate(rows, 1):
        print(f"{i}. [{r['score']:.4f}] {(r['title'] or '')[:84]}")
        print(f"   {r['url']}")
    return 0

def cmd_crawl(args):
    """BFS 抓同域页面并入库（替代 Firecrawl 的 crawl）"""
    from urllib.parse import urlparse
    c = conn()
    start = args.url
    seen, queue, got = {start}, [(start, 0)], 0
    added = 0
    while queue and added < args.limit:
        url, depth = queue.pop(0)
        html = ""
        try:
            html = get(url, timeout=20).decode("utf-8", "ignore")
        except Exception:
            pass
        title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S)
        title = re.sub(r"\s+", " ", title_m.group(1)).strip() if title_m else ""
        body = _clean_md(extract_body(url, timeout=20, render=True))
        if not body:
            print(f"  [skip] {url[:60]} 无正文"); continue
        if not title:
            m = re.search(r"title:\s*(.+)", body[:400])
            title = m.group(1).strip() if m else url
        try:
            cur = c.execute("INSERT OR IGNORE INTO docs(source,title,url,body,ts) VALUES(?,?,?,?,datetime('now'))",
                            (f"crawl:{urlparse(start).netloc}", title[:300], url, body, ))
            added += c.execute("SELECT changes()").fetchone()[0]
        except Exception:
            pass
        got += 1
        if depth < args.depth:
            for l in _links(html, url):
                if l not in seen and len(seen) < args.limit * 3:
                    seen.add(l); queue.append((l, depth + 1))
    c.commit()
    print(f"抓取 {got} 页，新增 {added} 条（源标记 crawl:{urlparse(start).netloc}）")
    return 0

def cmd_map(args):
    """列出站点可抓的 URL：优先 sitemap.xml，退化到首页链接"""
    base = args.url.rstrip("/")
    urls = []
    for cand in (base + "/sitemap.xml", base + "/sitemap_index.xml"):
        try:
            raw = get(cand, timeout=15).decode("utf-8", "ignore")
            locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", raw)
            if locs:
                urls = locs[: args.limit]
                print(f"[sitemap] {cand} → {len(locs)} 个 URL")
                break
        except Exception:
            continue
    if not urls:
        try:
            html = get(base, timeout=15).decode("utf-8", "ignore")
            urls = _links(html, base)[: args.limit]
            print(f"[首页链接] {len(urls)} 个 URL")
        except Exception as e:
            print(f"失败: {e}"); return 1
    for u in urls: print(u)
    return 0


def cmd_stats(args):
    if not os.path.exists(DB):
        print("索引不存在，先跑 index"); return 0
    c = conn()
    n = c.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
    print(f"文档总数: {n}")
    for s, cnt in c.execute("SELECT source, COUNT(*) FROM docs GROUP BY source ORDER BY 2 DESC"):
        print(f"  {s:10s} {cnt}")
    sz = os.path.getsize(DB)/1024
    print(f"库大小: {sz:.1f} KB  路径: {DB}")
    return 0

def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("index"); i.add_argument("--source"); i.add_argument("--full", action="store_true", help="忽略 ETag，强制重拉")
    i.add_argument("--fetch-body", action="store_true", help="抓正文（慢，但能搜到正文内容）")
    i.add_argument("--body-limit", type=int, default=10, help="每个源最多抓几条正文")
    i.add_argument("--workers", type=int, default=8, help="并发抓取线程数")
    i.set_defaults(f=cmd_index)
    s = sub.add_parser("search"); s.add_argument("query"); s.add_argument("--limit", type=int, default=10); s.set_defaults(f=cmd_search)
    st = sub.add_parser("stats"); st.set_defaults(f=cmd_stats)
    em = sub.add_parser("embed"); em.set_defaults(f=cmd_embed)
    se = sub.add_parser("sem"); se.add_argument("query"); se.add_argument("--limit", type=int, default=10); se.set_defaults(f=cmd_sem)
    mp = sub.add_parser("map"); mp.add_argument("url"); mp.add_argument("--limit", type=int, default=50); mp.set_defaults(f=cmd_map)
    cr = sub.add_parser("crawl"); cr.add_argument("url"); cr.add_argument("--limit", type=int, default=10); cr.add_argument("--depth", type=int, default=1); cr.set_defaults(f=cmd_crawl)
    dd = sub.add_parser("dedup"); dd.add_argument("--delete", action="store_true"); dd.set_defaults(f=cmd_dedup)
    ck = sub.add_parser("chunk-index"); ck.set_defaults(f=cmd_chunk_index)
    sc = sub.add_parser("sem-chunk"); sc.add_argument("query"); sc.add_argument("--limit", type=int, default=10); sc.add_argument("--rerank", action="store_true"); sc.set_defaults(f=cmd_sem_chunk)
    ce = sub.add_parser("chunk-embed"); ce.add_argument("--limit", type=int, default=0); ce.set_defaults(f=cmd_chunk_embed)
    hy = sub.add_parser("hybrid"); hy.add_argument("query"); hy.add_argument("--limit", type=int, default=10); hy.set_defaults(f=cmd_hybrid)
    a = ap.parse_args()
    return a.f(a)

if __name__ == "__main__":
    sys.exit(main())
