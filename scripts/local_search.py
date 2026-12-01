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
import argparse, json, os, re, sqlite3, sys, time, urllib.request, urllib.parse
from xml.etree import ElementTree as ET

for _p in ("/opt/toolchain/pylibs",):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# 数据目录独立于 pua-pro 的状态目录（拆分后两个技能互不依赖）
# 数据必须放持久层：~ 在 /root，沙箱重置会被清（实测踩过，索引全丢）
DB = os.environ.get("OWN_SEARCH_DB", "/sandbox/workspace/.own-search/index.db")
UA = "pua-pro-skill/1.0 (local index)"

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
    "mikrobitti":("MikroBitti（芬兰）", "rss", "https://www.mikrobitti.fi/rss"),
    "bitport":   ("Bitport（匈牙利）", "rss", "https://bitport.hu/rss"),
    "digi":      ("Digi（挪威）", "rss", "https://www.digi.no/rss"),
}

def conn():
    # 已初始化过就直接返回：executescript 每次跑要 ~2 秒（fuse 盘上 DDL 很贵），
    # 而读操作根本不需要建表。实测把 search 从 1.6s 降到 0.1s 级别。
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    fresh = not os.path.exists(DB)
    c = sqlite3.connect(DB)
    if not fresh:
        try:
            c.execute("SELECT 1 FROM docs LIMIT 1")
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
    return c

def get(url, timeout=20, retries=2):
    last = None
    for _ in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            last = e; time.sleep(1)
    raise last

# 轻量 headless 浏览器：Zig 写的 lightpanda，单文件 75MB（Chromium 约 2GB），走 CDP，
# 选型依据：fastCRW 的渲染器自动档 chrome→lightpanda→http；社区实测比 Chromium 快 9-16 倍、省 10-16 倍内存
LIGHTPANDA = os.environ.get("PUA_LIGHTPANDA", "/sandbox/workspace/bin/lightpanda")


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

def parse_rss(raw):
    out = []
    try: root = ET.fromstring(raw)
    except ET.ParseError: return out
    ns = "{http://www.w3.org/2005/Atom}"
    items = list(root.iter(f"{ns}entry")) or list(root.iter("item"))
    for it in items:
        t = it.findtext(f"{ns}title") or it.findtext("title") or ""
        l = it.findtext(f"{ns}link") or it.findtext("link") or ""
        if not l:
            e = it.find(f"{ns}link")
            l = e.get("href", "") if e is not None else ""
        body = it.findtext(f"{ns}summary") or it.findtext("description") or ""
        d = it.findtext(f"{ns}published") or it.findtext("pubDate") or ""
        if l and len(out) < 60: out.append({"title": t.strip(), "url": l.strip(),
                          "body": re.sub(r"<[^>]+>", " ", body).strip(), "ts": d.strip()})
    return out

def parse_api(name, raw):
    """按数据结构判断，不靠源名硬编码——加新源时不必再改这里。
    Algolia/HN 返回 {"hits":[...]}；Qiita 返回 [...]。"""
    d = json.loads(raw)
    out = []
    if isinstance(d, dict) and "hits" in d:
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
        try:
            raw = get(url)
            rows = parse_api(name, raw) if kind == "api" else parse_rss(raw)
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
        return iter(qwen3_emb.embed(list(texts), batch=1))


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
    print(f"已生成向量 {done} 条（模型 {EMB_MODEL}）")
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
    i = sub.add_parser("index"); i.add_argument("--source")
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
    hy = sub.add_parser("hybrid"); hy.add_argument("query"); hy.add_argument("--limit", type=int, default=10); hy.set_defaults(f=cmd_hybrid)
    a = ap.parse_args()
    return a.f(a)

if __name__ == "__main__":
    sys.exit(main())
