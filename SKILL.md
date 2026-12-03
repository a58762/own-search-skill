---
name: own-search
description: "自建语料 + 本地索引的检索技能，不依赖任何搜索 API 额度。当需要查技术资料、找各国社区一手内容、抓网页正文、建本地检索库、或遇到 403/402 想绕开付费 API 时使用。含 SQLite FTS5(trigram) 全文检索、多语言向量语义检索（EmbeddingGemma-300m）、RRF 混合检索、Trafilatura 正文抽取、lightpanda JS 渲染、crawl/map 整站抓取、32 个地区语种源、74 个源。中文触发：自己搜/不依赖API搜/建索引/抓正文/查国外社区/找各国资料/本地检索/离线搜索。"
---

# own-search —— 不借任何人额度的检索

**核心命题**：检索能力的上限不该由某个 API 的额度决定。

三条铁律：
1. **不依赖付费 API**。所有能力都在本地（SQLite + ONNX 模型 + 自家抓取）。
2. **只取一手来源**。不做二手转述站，不收营销号聚合。
3. **数字成对给**。说"更快/更准"必须给出对比基准与设置，不给相对值就等于没说。

---

## 快速开始

```bash
# 0) 首次部署：模型 + JS 渲染器（约 272MB，支持 aria2c 加速）
bash scripts/setup_models.sh

# 1) 建库（抓源 + 补正文 + 生成向量）
python3 scripts/local_search.py index --fetch-body --body-limit 10 --workers 12
python3 scripts/local_search.py embed

# 2) 先起常驻服务（不启动的话每次查询要 20 秒以上）
bash scripts/daemon_up.sh

# 3) 三种检索（走 daemon，亚秒级）
python3 scripts/s.py "关键词"                    # hybrid，默认推荐
python3 scripts/s.py "自然语言描述" --mode sem    # 纯语义，跨语言
python3 scripts/s.py "关键词" --mode bm25         # 词面精确
python3 scripts/local_search.py hybrid "词"       # 等价，但冷启动慢（import 重）

# 3b) 块级检索（更准：R@1 +16.8%，R@5 +38.6%）
python3 scripts/local_search.py chunk-index     # 切分（917 篇 → 5892 块）
python3 scripts/local_search.py chunk-embed     # 向量化
python3 scripts/local_search.py sem-chunk "描述" --limit 5
python3 scripts/local_search.py sem-chunk "描述" --rerank   # 再加重排，R@1 再 +14%（延迟 4.6 倍）

# 4) 整站抓取
python3 scripts/local_search.py map https://example.com --limit 50
python3 scripts/local_search.py crawl https://example.com --limit 5 --depth 1

# 5) 定时更新（cron 可直接调用）
bash scripts/refresh.sh
```

**为什么默认用 `hybrid`**：纯 `sem` 会被高相似度的英文大站占满（实测 18 语种查询，Top5 里 54/90 是 arXiv），`hybrid` 引入词面匹配后各地本地内容才浮上来（韩文查询能命中土耳其、印度、越南）。

### 杀进程的铁律（2026-12-03 事故后写死）

**永远不要用 `pkill -f` / `killall` 按名字模式杀进程。** 实测：`bash -c "pkill -f sleep"; echo $?` → **143**，父 shell 的命令行里含 `sleep`，被自己一起 SIGTERM。

一律用 `scripts/safe.py`：

```bash
python3 scripts/safe.py ps [pattern]               # 先看（无参列全部）
python3 scripts/safe.py killpid 1234               # 首选：按记录的 PID
python3 scripts/safe.py killexe /opt/app/bin/srv   # 按 /proc/<pid>/exe 真实路径
python3 scripts/safe.py kill <pattern> --dry-run   # 文本匹配：先 dry-run，核对后实杀
```

保护范围：自身 + 全部祖先、PID 1、同进程组、所有 `safe.*` 调用，以及系统关键名单（`s6-svscan` / `s6-supervise` / `rc.init` / **`sleep infinity`** / `containerd-shim` / `dockerd`）。`killexe` 命中 `/usr/bin` 等系统目录时默认只列清单，必须 `--force`。

为什么 `sleep infinity` 也在名单里：本沙箱 PID 1 是 `s6-svscan`，`rc.init` 用 `top sleep infinity` 保活（实测 pid 80）。2026-12-03 误杀它 → 容器主进程退出 → 平台 502/504。**容器里最无害的 sleep 可能是命门。**

自测：`python3 scripts/safe_selftest.py`（9 项，全绿才算过）。

---

## 当前能力（实测数字，不是宣传）

**语料**：3151 条 / 32 个地区 / 74 个源 / 83% 有完整正文 / 42587 块

| 地区 | 源 |
|---|---|
| 日本 | 技術評論社 / Qiita / Zenn（含 AI 专项）/ Publickey / CodeZine |
| 美国 | HN / Phoronix / OSNews / LWN / Ars Technica / Krebs on Security / FOSS Force / Slashdot |
| 法国 | Next.ink / LinuxFr |
| 德国 | Golem / Born's Tech / t3n |
| 俄罗斯 | Habr（ru/en） |
| 英国 | The Register / Simon Willison |
| 韩国 | Viblo / Bloter / ZDNet KR / 44bits |
| 意大利 | Leganerd |
| 印尼 | detikInet / DailySocial |
| 印度 | Analytics India Mag / Inc42 |
| 土耳其 | Webrazzi |
| 巴西 | TabNews / Canaltech |
| 荷兰 | Bright.nl / Tweakers |
| 西班牙 | Hipertextual / Xataka / Genbeta |
| 瑞典 | IDG |
| 阿联酋 | AITnews / Wamda |
| 匈牙利 | Bitport |
| 乌克兰 | DOU |
| 芬兰 | MikroBitti |
| 挪威 | Digi |
| 南非 | Ventureburn |
| 新加坡 | Tech in Asia / e27 |
| 马来西亚 | Vulcan Post |
| 泰国 | TechSauce |
| 墨西哥 | Xataka MX |
| 尼日利亚 | TechPoint Africa |
| 越南 | VnExpress |
| 国际 | arXiv cs.AI / cs.CL / cs.CR / cs.LG |

**2026-12-02 追加：所有"不可达"源已全部打通**
用 `rss2json.com` 第三方代抓（`https://api.rss2json.com/v1/api.json?count=20&rss_url=<编码后原RSS>`），
把此前判为「TCP 层阻断 / Cloudflare / 451 法务 / 403」的 15 个源全部救回，每个 18–20 条：
The Hacker News、BleepingComputer、Heise、niebezpiecznik、Punto Informatico、Root.cz、
YourStory、TechCabal、**Reddit（r/programming、r/rust、r/netsec）**、Hacker News RSS、
Digi、The Register、HuggingFace Blog。

教训：判「不可达」之前先问——这站在它的本地正常吗？内容还有别的流通渠道吗？有第三方愿意替我抓吗？
把"我连不上"当成"拿不到"是偷懒。

**语义模型选型**（150 条语料 / 30 query / 标题做 query / doc 不含标题）：

| 模型 | 体积 | 维度 | R@1 | R@5 |
|---|---|---|---|---|
| **EmbeddingGemma-300m q4（现用）** | **197MB** | 768 | **0.733** | **0.833** |
| e5-large int8 | 561MB | 1024 | 0.600 | 0.700 |
| Harrier-OSS-V1-0.6B q4 | 399MB | 1024 | 0.567 | 0.767 |
| MiniLM-multilingual | 450MB | 384 | 0.400 | 0.433 |
| bge-m3 int8（HF 赞数第一 4041） | 542MB | 1024 | 0.133 | 0.267 |

**社区赞数与实测强弱不一致**——bge-m3 有 4041 赞，R@1 却只有 0.133（CLS pooling 对长文档稀释严重）。选型一律以 `bench_one.py` 的同条件实测为准。

**MRL 截断**（Gemma 原生支持）：512 维零损失（R@1 与 768 相同），省 1/3 存储；256 维 -3.3pt。语料上万条后再考虑截断。

---

## 按需加载

| 场景 | 读 / 做 |
|---|---|
| 想搞清整体设计与边界 | `references/local-index.md` |
| 检索遇 403 / 站点被封 | `references/community-channels.md`（403 vs DNS 污染 vs IP 阻断三分法 + 检索 API 代抓） |
| 想理解自建搜索与通用搜索引擎的差别 | `references/own-search.md` |
| 换模型 / 加模型前先测 | `python3 scripts/bench_one.py <name>` |
| 验证某个源是否真生效 | `python3 scripts/source_check.py`（每源抽 2 条标题查回自己） |
| 测多语种覆盖 | `python3 scripts/coverage_test.py`（18 语种 × Top5） |
| 测 MRL 截断损失 | `python3 scripts/mrl_test.py` |
| 分块 / 块级检索 | `chunk-index` → `chunk-embed` → `sem-chunk`（`references/local-index.md` 有实测数据） |
| 评估 rerank 是否值得 | `python3 scripts/rerank_bench.py`（同时给 R@1 与延迟） |
| 清理跨源重复 | `python3 scripts/local_search.py dedup`（默认只报告） |
| 增量抓取（省流量） | 默认带 ETag；源站不支持时用 `index --full` |
| 装模型 / 渲染器 | `bash scripts/setup_models.sh`（有 aria2c 用 aria2c，实测 17MB/s） |
| 下载大文件 | `bash scripts/aria2c -x16 -s16 -k4M <url>`（持久化包装器，沙箱重置后仍可用） |
| 换机器后 aria2 不可用 | `bash scripts/get_aria2.sh`（从本机 aria2c 生成可移植包） |
| 定时更新语料 | `bash scripts/refresh.sh`（目录锁 + 有界抓取） |

---

## 模型推理的坑（换模型必看）

| 模型 | pooling | padding | 前缀 |
|---|---|---|---|
| EmbeddingGemma | mean（mask 加权） | **必须关闭 padding**（ONNX 图对变长 batch 不兼容） | query: `task: search result \| query: `；doc: `title: none \| text: ` |
| Harrier / Qwen3 | last-token | **必须左填充**（右填充会取到 pad 的隐状态） | `Instruct: ...\nQuery: ` |
| bge-m3 / XLM-R | **CLS**（不是 mean） | 右填充 | 无 |
| e5 系列 | mean | 右填充 | `query: ` / `passage: ` |
| Octen | last-token | 左填充 | 无（批维硬编码为 1） |

**评测设计的四个陷阱**（都踩过，改了三次才出正确数字）：
1. `gold` 用数据库 id 而 `topk` 是行号 → 全错
2. query 取自长正文中段，doc 只取前 1200 字 → 那句话不在被检索文本里
3. 取到的"句子"是图注碎片（`図2 images/fig02...`）→ 改用标题做 query
4. doc 含标题 → R@1 假性 1.0（泄漏）

---

## 边界（诚实说）

- **能力上限 = 语料上限**。没抓的源搜不到，这是设计取舍不是缺陷。
- **语义检索的语种均衡度受主题分布限制**：18 语种查询里只有 8 个命中本国内容，因为各国源当期鲜有同一主题。
- **强反爬站点**（Cloudflare 挑战页）过不去，也不打算做。
- **JS 渲染是兜底不是默认**：trafilatura 快得多，只有正文 <300 字才走 lightpanda。
- **无实时性**：语料要 `refresh.sh` 或 cron 更新，默认是上次抓取的快照。

---

## 与其它通道的分工

```
已知源的最新动态      → local_search.py（本地索引，毫秒级，零网络）
任意主题的全网检索     → own_search.py（零成本，但受 Bing 质量限制）
需要语义理解的复杂查询  → sem / hybrid（本地向量）
目标站点被封          → fetch_community.py --source X（检索 API 代抓）
必须绝对时效          → 外部 API（Tavily 等，付费）
```

**顺序**：先查本地（免费且快），没有再往外走。
