# 本地索引搜索：自建语料，不借任何搜索 API

## 认知转变

之前我做的是「抓别人的搜索结果」——不管抓 Bing 还是调 Tavily，本质都是**借别人的索引**。

agent 社区真正的做法是另一种：**选定自己关心的源，抓下来存本地，自己建索引。**

> Jean Galea：*"Pick the five sites you actually care about, scrape them on a schedule, store the results."*
> openclaw-memory：*"FTS5 has no external dependencies and ships with every standard SQLite build since 3.9.0"*
> strands agents：BM25 全文检索直接用 SQLite FTS5 做后端
> 日文 Zenn 实践：`LIKE` 慢到不可用，FTS5 快几个数量级

## 为什么这条路更对

| | 借别人的索引 | 自建语料 |
|---|---|---|
| 额度 | 有，用完就 402 | 无 |
| 质量 | 由别人决定（含大量 SEO 垃圾） | 由你选的源决定 |
| 离线 | 不行 | 行 |
| 速度 | 受网络影响 | 毫秒级 |
| 可控性 | 低 | 高（可自定义源） |

## 实现：`scripts/local_search.py`

```
抓取层：内置源（HN / Qiita / Zenn / Habr）× RSS 或官方 API
存储层：SQLite（docs 表，URL 唯一，INSERT OR IGNORE 增量）
索引层：FTS5 虚拟表 + trigram 分词（对中/日/英都能命中）
排序层：BM25（FTS5 内建，rank 越小越相关）
```

### 用法

```bash
python3 scripts/local_search.py index                 # 增量抓取全部源
python3 scripts/local_search.py index --source zenn   # 只抓一个源
python3 scripts/local_search.py search "gemini 4 neon"
python3 scripts/local_search.py search "エージェント"
python3 scripts/local_search.py stats
```

### 实测（2026-11-24）

```
建索引：hn 30 + qiita 30 + zenn 20 + habr 40 = 120 条，库 1.4 MB
搜 "gemini"      → 命中俄文 Habr 的 Gemini 4 Neon 分析
搜 "エージェント"  → 命中日文 Qiita 的 AI agent 教程
搜 "AI"（2 字符）  → trigram 失效，自动退化 LIKE 兜底（噪音略大）
```


## 多语种源：实测覆盖 29 个地区 / 50 个源（2026-12-01 第二轮扩源）

扩源方法：批量探测 36 个候选（`scripts/probe_sources.py`），**判据不是"能下载"，而是能解析出条目数**——很多站返回 200 但给的是 HTML 错误页。

**第二轮新增 19 个源（含 6 个新国家/地区）**：

| 地区 | 新增源 |
|---|---|
| 南非 | Ventureburn |
| 中东/阿联酋 | Wamda |
| 新加坡 | Tech in Asia / e27 |
| 马来西亚 | Vulcan Post |
| 泰国 | TechSauce |
| 墨西哥 | Xataka MX |
| 西班牙 | Xataka / Genbeta |
| 印度 | Inc42 |
| 韩国 | Bloter |
| 日本 | Publickey / CodeZine |
| 德国 | t3n |
| 美国 | Ars Technica / Krebs on Security（安全）/ FOSS Force（开源） |
| 国际 | arXiv cs.CL / cs.CR |

**"不可达"不是一类问题，是七类（2026-12-02 根因诊断）**

对 20 个失败源做了三层诊断（DoH 解析真实 IP → 完整浏览器头 → TLS/JA3 指纹 → 替代端点），
结论：它们的失败原因完全不同，而且**只有一个类别是真无解**。上一轮把七类混成一句"不可达"，
等于放弃了 9 个本可以救回来的源。

| # | 真实原因 | 无代理可解 | 涉及源 |
|---|---|---|---|
| A | TCP 层阻断 | ✅ **代理代抓已解决** | Heise、niebezpiecznik、The Hacker News |
| B | Cloudflare Turnstile | ✅ **代理代抓已解决** | BleepingComputer |
| C | 站点主动拒绝（451） | ✅ **代理代抓已解决** | punto-informatico |
| D | TLS/JA3 指纹被拦 | ✅ 已解决 | TechPoint、Canaltech、arXiv cs.LG |
| E | RSS 端点位迁移 | ✅ 已解决 | DailySocial `/feed`、ZDNet KR `/feed`、44bits `/feed.xml`、MikroBitti `/rss.xml`、Tweakers（`feeds.` 子域废→主域） |
| F | 解析器不兼容 | ✅ 已解决 | Slashdot（RDF/RSS 1.0，item 带默认命名空间） |
| G | 该语种另有可用源 | ✅ 已解决 | VietnamNet → VnExpress（51 条） |

**A/B/C 三类的关键是换问题定义（2026-12-02，用户点破）。**
原先我判"物理无解"，是把「我连不上原站」等同于「拿不到内容」。实际上：
德国人看 Heise 当然不用魔法，中文社区天天读 The Hacker News 的人也绝大多数不开代理——
他们走的是**第三方代抓服务**。

**解法**：`https://api.rss2json.com/v1/api.json?count=20&rss_url=<URL编码后的原RSS>`
由它的服务器代抓原 RSS 并返回 JSON，国内直连可达。实测把上表 A/B/C 三类 8 个源、
再加上历史遗留的 Reddit 三条 / Hacker News RSS / Digi / The Register / HuggingFace Blog，
**共 15 个全部打通，每个 18–20 条**。

**判"不可达"之前必须问三个问题**：
1. 这个站在**它的本地**正常吗？正常 → 问题在网络不在站。
2. **内容**还有别的流通渠道吗？转载 / 聚合 / 代理 / 镜像。
3. 有没有**第三方**愿意替我抓？rss2json、RSSHub 公共实例、feedx 等。
把"我连不上"直接当成"拿不到"，是偷懒，不是结论。

**关键教训：F 类最坑。** Slashdot 的 `<item>` 带默认命名空间 `{http://purl.org/rss/1.0/}item`，
用 `root.iter("item")` 一条都找不到，会被误判成"源坏了"而永久放弃。
**判"解析 0 条"时，先怀疑是解析器不认这个方言，而不是源不可用。**

**踩坑：UA 不能自报家门**
`UA = "pua-pro-skill/1.0 (local index)"` 会让部分站点直接 403（实测 Tech in Asia）。改成真实 Chrome UA 后正常。**爬虫自报身份在某些站会被当成机器人拦掉**。

**踩坑：光换 UA 不够**
Canaltech 用简单 UA + 完整浏览器头（Accept-Language / Sec-Fetch-*）两级才通；
TechPoint 和 arXiv cs.LG 必须上 TLS 指纹（curl_cffi）才通。
所以 `get()` 做成三级降级：简单 UA → 完整头 → TLS 指纹。**注意 `get_cond()` 也必须同步降级**——
之前只改了 `get()`，导致 TechPoint 单测能通、`index` 阶段却 403，白查了半小时。

**诊断工具**：`scripts/diagnose_dead_sources.py`（五方案并发探测）、
`scripts/deep_diag.py`（DoH + 五档 impersonate）、`scripts/alt_domains.py`（备用域名/镜像/feedburner）。

## 正文抓取：解决"搜不到正文里的词"

**问题**：RSS 只给标题 + 摘要。实测搜 `machine learning`、`Künstliche Intelligenz` 全部 0 命中——因为这些词只出现在正文里。

**解法**（社区评测结论）：用 **Trafilatura** 抽正文。
- OSTI 论文评测：Trafilatura F1 **0.937** 最高，Readability / Newspaper3k 次之
- **Newspaper3k 已被淘汰**（维护停滞、依赖过时、现代站点频繁失败）
- 另有 FiveFilters Full-Text RSS 托管服务（把部分 feed 转全文）

用法：
```bash
python3 scripts/local_search.py index --fetch-body --body-limit 6
```

实测：Zenn 单篇 HTML 122KB → 正文 8440 字；Qiita 282KB → 12657 字。
抓完后 `リリース` 从"标题命中 1"变成"正文命中 4"，能搜到真正的内容了。

**代价**：每篇 1–3 秒，全源抓一遍很慢。所以 `--body-limit` 默认 10，建议按需对重点源抓。

## 与 Tavily 的真实差距（不粉饰）

| 维度 | local_search | Tavily |
|---|---|---|
| 语料范围 | 我选的 14 个源 / 410 条 | 全网 |
| 正文 | 需显式 `--fetch-body` | 默认有 |
| 时效 | 手动 index，可能滞后 | 实时 |
| 速度 | 毫秒 | 秒级 |
| 成本 | 0 | 付费 |
| 语义理解 | 无（纯词匹配） | 有 |

**结论**：local_search 是"**我关心的源的快速检索**"，不是"全网搜索"。它替代不了 Tavily，但能把"反复查同样几个源"这件事的成本降到零。

**正确的组合**：
```
日常追我关心的源 → local_search（免费、毫秒）
碰到了不认识的领域 → Tavily（付费、懂语义）
```


## 语义检索：跨语言找内容（2026-11-25 落地）

**解决什么**：词面匹配救不了同义与跨语言——搜「大语言模型」找不到只写了「LLM」的文章。

**模型选型：三个维度对齐后才敢下结论（2026-11-26）**

**维度一：官方榜单（MTEB Multilingual v2，HF 模型卡一手数据）**

| 模型 | MTEB v2 分 | 维度 | 能否下载 |
|---|---|---|---|
| `harrier-oss-v1-27b` | **74.3**（检索列 0.7827 最高） | 5376 | 27B，放不下 |
| `KaLM-Embedding-Gemma3-12B` | 72.32（**官方 MMTEB 榜 #1**） | 3840 | 12B，放不下 |
| `Qwen3-Embedding-8B` | 70.58 | 7168 | 15GB，放不下 |
| `harrier-oss-v1-0.6b` | 69.0 | 1024 | 399MB ✅ |
| `harrier-oss-v1-270m` | 66.5 | 640 | 196MB ✅ |
| `google/embeddinggemma-2`（740M） | 61.36 | 768 | 174MB ✅ |
| `google/embeddinggemma-300m` | 61.15（English v2: **69.67**） | 768 | 197MB ✅ |

**维度二：社区用脚投票（HF 月下载，注意 HF 不公开累计总量）**

| 模型 | 月下载 | 点赞 |
|---|---|---|
| `all-MiniLM-L6-v2` | **1.65 亿** | 6178 |
| `bge-m3` | 3533 万 | 4041 |
| `paraphrase-multilingual-MiniLM-L12-v2` | 2483 万 | 1518 |
| `multilingual-e5-large` | 750 万 | 1292 |
| `Qwen3-Embedding-0.6B` | 697 万 | 1360 |
| `embeddinggemma-2` | 60 万 | 3475 |
| `harrier-oss-v1-0.6b` | 20 万 | 347 |

**维度三：本机实测（150 条语料 / 30 query / 标题做 query / doc 不含标题 / 1200 字）**

| 模型 | MTEB v2 | 月下载 | **R@1** | R@5 | 体积 |
|---|---|---|---|---|---|
| **embeddinggemma-300m** | 61.15 | 60 万 | **0.733** | **0.833** | 197MB |
| harrier-oss-v1-270m | 66.5 | 12 万 | 0.700 | 0.800 | 196MB |
| e5-large | — | 750 万 | 0.600 | 0.700 | 561MB |
| harrier-oss-v1-0.6b | 69.0 | 20 万 | 0.567 | 0.767 | 399MB |
| MiniLM-multilingual | — | 2483 万 | 0.400 | 0.433 | 450MB |
| bge-m3 | — | 3533 万 | 0.133 | 0.267 | 542MB |
| **all-MiniLM-L6-v2** | — | **1.65 亿** | **0.100** | 0.200 | 87MB |

**三个结论，每一个都反直觉**：
1. **下载量第一的最差**（all-MiniLM-L6-v2，1.65 亿下载，R@1 仅 0.100）——它是**纯英文模型**，我们语料含日/法/德/俄/中，读不懂就是读不懂。它的下载量来自 LangChain / LlamaIndex 的默认值，是生态惯性，不是能力证明。
2. **MTEB 总分与实测相反**：Harrier-0.6B 榜上 69.0 比 Gemma 的 61.15 高 7.85 分，实测却低 0.166。原因是 **MTEB 是多任务平均（分类/聚类/重排/STS），且它的检索任务多是短 passage**；我们的场景是「短 query → 1200 字长文档」，这是不同的任务形态。
3. **HF 只公开最近 30 天下载量，不提供累计总量**（API 的 `sort=downloadsAllTime` 会直接报错）。所以"总下载排名"这个指标在 HF 上不存在。

**唯一可靠的选型方式：在你自己语料上跑同条件 recall@k**（`scripts/bench_one.py`）。

## JS 渲染：抓 React/Vue 空壳站（2026-11-25 落地）

**问题**：现代站点正文由 JS 渲染，`requests` 拿到的 HTML 只有 `<div id="root"></div>`，trafilatura 提取出 0 字。

**社区怎么解**（多语种核对）：
- 德/俄/英三个语种的检索结果指向同一结论：**纯 HTTP 客户端看不到 JS 内容，必须渲染**。
- 商用方案是 API 代渲染（Firecrawl、olostep、browserless），要钱。
- 开源自托管两条路：**Crawl4AI**（Apache 2.0，但依赖 Playwright/Chromium ~2GB）、**fastCRW**（Rust 单二进制，渲染器自动档 `chrome → lightpanda → http`）。
- 关键发现是 **lightpanda**：Zig 从零写的 headless 浏览器，**75MB（Chromium 约 2GB）、快 9–16 倍、省 10–16 倍内存**，走 CDP 协议。

**落地**：`bin/lightpanda`（1.0.5）+ 三级抓取
```
trafilatura（HTTP，F1 0.937，最快）
   ↓ 正文 < 300 字
lightpanda fetch --dump markdown（真渲染）
   ↓ 仍失败
空
```
绝大多数站第一级就够，只有 React/Vue 空壳站才进第二级，不会为了少数站拖慢整体。

**实测**：`https://react.dev/learn` → 7,967 字正文（含标题/列表/代码块）；trafilatura 对同一页只能拿到 0 字。

**另一条零成本路**：SSR 框架会把数据序列化进 HTML（`__NEXT_DATA__`、`window.__INITIAL_STATE__`、`__APOLLO_STATE__`、Nuxt payload），直接从 HTML 里抠 JSON 就能拿到内容，不需要渲染。这条路对本仓库的「只取正文」目标收益有限，但可用于结构化数据抽取。

## 并发抓取

`--workers 12`（默认 8）。120 篇正文从串行 6 分钟降到约 1 分钟。

## crawl / map：补齐 Firecrawl 的能力

```bash
python3 scripts/local_search.py map https://lwn.net --limit 50    # 列站点 URL（sitemap 优先）
python3 scripts/local_search.py crawl https://lwn.net/Articles/ --limit 3 --depth 1
```

- `map`：先试 `/sitemap.xml`，取不到就解析首页链接
- `crawl`：BFS 抓同域页面，正文用 trafilatura 提取，入库时源标记为 `crawl:<域名>`

## 定时更新

```bash
bash scripts/refresh.sh          # 抓源 + 补正文 + 生成向量；目录锁防叠跑，日志 refresh.log
# cron: 17 7 * * * bash /path/to/scripts/refresh.sh     （分钟数用非整点，避开高峰）
```
环境变量：`PUA_BODY_LIMIT`（本次补抓正文条数，默认 10）、`PUA_WORKERS`（并发，默认 12）。
**注意**：`--fetch-body` 走真实网络，20+ 源全跑完需要数分钟，cron 里建议放后台或直接由 cron 承担。



## 分块（chunking）：把"整篇一个向量"拆开（2026-12-01）

**问题**：整篇 1200 字压成一个向量，长文档的细节被稀释——检索能命中"这篇有关"，但定位不到"哪一段有关"。

**社区最佳实践（英语 + 日语共识）**
- 块太小丢上下文：FloTorch 2026 实测 43 token 碎片端到端准确率仅 **54%**
- 块太大稀释相关性
- overlap 取 **10–20%**：Firecrawl 建议 500 token 块配 50–100 token 重叠
- LREC 2026 论文：*prefer document-aware selection over a global default*

**本实现的块大小是实测扫出来的，不是照抄推荐值**

`chunk_sweep.py` 在同一批 150 篇文档上扫了四档（同模型 MiniLM，overlap 固定 20%）：

| size | 块/篇 | R@1 | R@5 | R@10 |
|---|---|---|---|---|
| **300** | 25.0 | **0.700** | **0.767** | **0.867** |
| 450（社区通用推荐） | 16.7 | 0.500 | 0.700 | 0.733 |
| 600 | 12.8 | 0.433 | 0.533 | 0.600 |
| 800 | 9.4 | 0.300 | 0.500 | 0.500 |

**300 比 450 高 40%（R@1 0.700 vs 0.500）**。

为什么与社区推荐相反：那些推荐值（Firecrawl 说的 500 token 配 50–100 重叠）面向的是**长技术手册**——那里小块会丢上下文。而本语料是**多语种新闻/博客**，信息密度高、段落天然短，450 会把两三个主题合并成一个向量，反而稀释。**这也是为什么不能照抄别人的参数**。

**最终配置**：`split_chunks()` 按段落优先切，size=**300** 字符、overlap=**60**（20%），过短碎片（<50 字）丢弃。
917 篇 → **8210 块**（平均 9.0 块/篇）。

**块里绝不能含标题**：第一次切分时把标题拼进了正文，而评测 query 就是标题，导致 R@1 虚高到 **0.967**（且 R@1=R@5=R@10，典型的泄漏特征）。修正为「只用正文，正文 <120 字才用标题兜底」后回到真实的 0.867。

**检索**：块级召回 top-K → 按 doc 聚合（取该 doc 最高块分）→ 返回文档 + **命中片段**

**实测（同模型 MiniLM，只改"整篇 vs 分块"一个变量）**：

| 方式 | R@1 | R@5 | R@10 |
|---|---|---|---|
| MiniLM doc 级 | 0.400 | 0.433 | — |
| gemma doc 级（现役主模型） | 0.733 | 0.833 | — |
| chunk 级（size=450，MiniLM） | 0.467 | 0.600 | 0.633 |
| chunk 级（size=300，MiniLM） | 0.700 | 0.767 | 0.867 |
| **chunk 级（size=300，gemma，最终配置）** | **0.867** | **0.933** | 0.933 |

**最终配置相对 gemma doc 级：R@1 +18%、R@5 +12%**。

**R@1 +16.8%，R@5 +38.6%**。R@5 提升尤其大——说明正确答案本来就在候选里，只是被整篇向量埋掉了。

**用法**
```bash
python3 scripts/local_search.py chunk-index      # 切分（幂等）
python3 scripts/local_search.py chunk-embed      # 向量化（gemma 约 2s/块；MiniLM 约 0.09s/块）
python3 scripts/local_search.py sem-chunk "描述" --limit 5
python3 scripts/s.py "描述" --mode chunk          # 走 daemon，~0.7s
```

**模型一致性**：块向量与 query 编码必须用同一个模型（实测踩过 384 vs 768 维度冲突）。
`_do_sem_chunk` 会读 `chunk_vectors.model` 自动选择对应编码器。

## 重排（rerank）：锦上添花，可选

**模型**：`bge-reranker-base` int8（279MB，XLM-R，输出 logits→sigmoid 即相关性分）
**区分度实测**：相关文本 0.9994 / 不相关 0.0000

**收益与代价（30 query，top-20 重排）**：

| 方式 | R@1 | R@5 | 延迟/query |
|---|---|---|---|
| 无重排 | 0.467 | 0.600 | 166 ms |
| **+bge-reranker** | **0.533** | 0.567 | 762 ms |

**R@1 +14%，延迟 4.6 倍**。所以做成开关（`--rerank`）而不是默认开：
- 要"最准的第一条"（如问答、Agent 取证据）→ 打开
- 要"快速扫几条"（如人肉浏览）→ 关掉

R@5 轻微下降（0.600→0.567）是因为重排按 top-1 优化，会把部分正确答案往后挪——这是 cross-encoder 的固有特性，不是 bug。

## 增量抓取：ETag / 304

**问题**：`refresh.sh` 每次把 21 个源的 RSS 全量重下，多数天内容没变，纯浪费流量与时间。

**实现**：`get_cond()` 带 `If-None-Match` / `If-Modified-Since`，服务端回 **304** 就直接跳过解析。
- 源状态存 `src_state(name, etag, last_modified, last_ok, n_items)`
- `index --full` 可强制忽略 ETag 重拉（源站不支持 ETag 时用）

**正文抓取本来就有增量**：只对「URL 不存在」或「正文 <600 字」的条目抓，已完整的跳过。

## 跨源去重

**问题**：同一篇文章被多个源收录（转载），标题可能只差标点或前缀。

**实现**：`dedup` 命令
- 标题归一化（去标点/空白/大小写，只留文字数字）
- 归一化后 `<12` 字符的不参与判重（"AI"、"Weekly" 这类短标题误判率太高）
- 默认**只报告不删除**，确认后加 `--delete`

实测在 917 条里发现 2 条疑似重复。


## 为什么暂时不做 ANN 索引（2026-12-01 量化）

常听到"向量检索要用 HNSW/IVF"，但那是百万级才成立的说法。实测暴力全扫的代价：

| 块数 | 单次全扫 | 内存（float32, 768 维） |
|---|---|---|
| **8,800（现状）** | **1.0 ms** | 26 MB |
| 88,000 | 14.2 ms | 258 MB |
| 880,000 | 需 2.6 GB，本机放不下 | — |

结论：**50 万块以下用 numpy 暴力扫描完全够**。引入 ANN 会把 1ms 变成 0.1ms——在一个总耗时 700ms 的请求里没有意义，却要付出索引构建、参数调优、召回率损失的代价。

**触发条件**：语料涨到 50 万块以上（约 5 万篇长文档），或单次查询预算被压到 10ms 以内，再考虑 HNSW。

## 性能：为什么必须有常驻服务（2026-12-01）

**优化前的实测延迟**（每次 CLI 调用）：

| 操作 | 耗时 | 拆解 |
|---|---|---|
| `search`（BM25） | 1.63 s | python 启动 43ms + import 513ms + **`conn()` 的 `executescript` 1.95s** |
| `sem` | **22.8 s** | 上面之外，**每次重新加载 197MB 模型**约 8s + 冷启动 IO |
| `hybrid` | **27.5 s** | = sem + BM25 |

**根因三条，都不是"算法慢"**：
1. **`conn()` 每次执行 `executescript` 建表** —— 读操作根本不需要 DDL，而 fuse 盘上 DDL 极慢（补丁：已初始化就直接返回，`search` 1.63s → 1.03s）
2. **每次 CLI 都要重新加载模型** —— 197MB ONNX 加载 5–8 秒
3. **每次都要从 fuse 盘读 917 条向量 BLOB** —— 约 900ms

**社区方案**（CocoIndex 博客、StackOverflow 一致）：**常驻 daemon 把模型和数据留在内存里**。原话是「daemon 的搜索能在 1 秒内返回，不用 daemon 每次要几秒」。

**本仓库实现**：`scripts/search_daemon.py`（UNIX socket，单线程顺序处理）
- 启动时 `warm()`：加载模型 + 建立常驻 DB 连接 + **把 917 条向量载入一个 (917, 768) numpy 矩阵**
- 空闲 1800s 自动退出，不长期占内存
- socket 放 `/tmp`（沙箱重置会清，daemon 随之重启，可接受）

**优化后实测（三次取中位）**：

| 操作 | 优化前 | 优化后 | 提升 |
|---|---|---|---|
| `sem` | 22.8 s | **0.29–0.36 s** | **约 65 倍** |
| `hybrid` | 27.5 s | **0.62–0.67 s** | 约 43 倍 |
| `bm25` | 1.63 s | **0.46–0.62 s** | 约 3 倍 |

剩余 ~0.3s 主要是 python 解释器启动（271ms），已接近下限。

**两个客户端，用途不同**：
- `local_search.py`：建库/抓取/向量化等重活（import 重，513ms 起）
- `s.py`：日常查询（只 import socket/json/sys，冷启动 ~60ms，**且不 import 重型模块**）

**daemon 未启动时不静默降级**：`s.py` 会直接报错并提示，避免用户以为很快其实在本机算了 20 秒。`local_search.py` 则降级本地执行（建库时需要）。

```bash
bash scripts/daemon_up.sh          # 启动（幂等，已在跑就只打印状态）
python3 scripts/s.py "关键词"       # hybrid，~0.6s
python3 scripts/s.py "描述" --mode sem --limit 5
python3 scripts/s.py --status
```

## 与 Firecrawl 的对比（402 的那个）

| 能力 | Firecrawl | local_search |
|---|---|---|
| search | ✅ 额度受限 | ✅ 本地 BM25+向量，无限 |
| scrape（单页正文） | ✅ | ✅ Trafilatura |
| crawl（整站） | ✅ 额度受限 | ✅ 无限制（自己控速） |
| map（列 URL） | ✅ | ✅ sitemap/首页 |
| 语义检索 | ❌ 无 | ✅ 跨语言 |
| JS 渲染 | ✅ 云端浏览器集群 | ✅ lightpanda（75MB 本地，无额度） |
| 成本 | 402 后停摆 | **0** |
| 数据归属 | 在对方服务器 | **本地 SQLite，自己拥有** |

**超越点**：语义检索（Firecrawl 没有）、无限额度、数据自主、JS 渲染不消耗外部额度。
**仍不如它**：全网覆盖与代理池（它有自建抓取基础设施）、强反爬站点（Cloudflare 挑战页等）、SERP 级搜索广度。

## 关键设计点

1. **trigram 分词**：默认的 `unicode61` 对中日文无效（整句当一个 token）。`trigram` 按 3 字符滑窗切分，中/日/英通吃。代价是索引变大。
2. **2 字符查询走 LIKE 兜底**：trigram 需要 ≥3 字符，短词必须退化。
3. **URL 唯一 + INSERT OR IGNORE**：可以反复跑 `index`，不会重复入库。
4. **trigram 对中文需要 ≥3 字**：「人工智能」能命中，「模型」（2 字）只能走 LIKE。

## 边界（诚实说）

- **能力上限 = 语料上限**。没抓的源就搜不到。这是设计取舍，不是缺陷。
- **中文语料目前为零**：内置源是英/日/俄。要搜中文，得自己加中文源（但按一手原则，中文二手站不在推荐范围）。
- **只有标题 + 摘要**，没有全文。要读全文仍需抓页面。
- **需要定期跑 `index`**（可配合 cron 或 GitHub Actions）。不跑就永远是最旧的快照。
- **trigram 索引比普通 FTS5 大 2–3 倍**，语料上万条后要注意库体积。

## 与其它通道的分工

```
已知源的最新动态      → local_search.py（自建索引，毫秒级）
任意主题的全网检索     → own_search.py（零成本，但受 Bing 质量限制）
精确技术问题          → Tavily（付费，语义理解好）
目标站点被封           → fetch_community.py --source X（检索 API 代抓）
```

**顺序**：先查本地（免费且快），没有再用外部。
