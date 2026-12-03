#!/usr/bin/env python3
"""audit_data.py —— 索引数据不变量检查（只读，2026-12-03 建）。

为什么需要：检索出的「查不到」往往是数据坏了但不报错——向量维度不符、
模型标签混杂（不同模型算余弦=噪音）、孤儿向量、FTS 与主表不同步、
全零向量（相似度恒 0）。这些都不会抛异常，只会让结果悄悄变差。

用法：python3 audit_data.py [--db PATH]
退出码：0 全绿；1 有异常项。
"""
import os
import sqlite3
import sys

DB = os.environ.get("OWN_SEARCH_DB", "/sandbox/workspace/.own-search/index.db")
for i, a in enumerate(sys.argv):
    if a == "--db" and i + 1 < len(sys.argv):
        DB = sys.argv[i + 1]

bad = 0


def chk(name, cond, detail=""):
    global bad
    if cond:
        print(f"  PASS {name:<40}{detail}")
    else:
        bad += 1
        print(f"  FAIL {name:<40}{detail}")


c = sqlite3.connect(DB, timeout=30)

# 1. 向量维度与 blob 长度一致
n_bad = c.execute("SELECT count(*) FROM vectors WHERE length(vec) != dim*4").fetchone()[0]
chk("vectors 维度与字节数一致", n_bad == 0, f"{n_bad} 条不符")
n_bad = c.execute("SELECT count(*) FROM chunk_vectors WHERE length(vec) != dim*4").fetchone()[0]
chk("chunk_vectors 维度与字节数一致", n_bad == 0, f"{n_bad} 条不符")

# 2. 维度统一
dims = [r[0] for r in c.execute("SELECT DISTINCT dim FROM vectors")]
chk("vectors 维度统一", len(dims) == 1, f"dims={dims}")
dims2 = [r[0] for r in c.execute("SELECT DISTINCT dim FROM chunk_vectors")]
chk("chunk_vectors 维度统一", len(dims2) == 1, f"dims={dims2}")

# 3. 模型标签统一（混杂=余弦无意义）
models = c.execute("SELECT model, count(*) FROM vectors GROUP BY model").fetchall()
chk("vectors 模型标签统一", len(models) <= 1, str(models))
models2 = c.execute("SELECT model, count(*) FROM chunk_vectors GROUP BY model").fetchall()
chk("chunk_vectors 模型标签统一", len(models2) <= 1, str(models2))

# 4. 孤儿向量
o1 = c.execute("SELECT count(*) FROM vectors v LEFT JOIN docs d ON d.id=v.doc_id WHERE d.id IS NULL").fetchone()[0]
chk("无 doc 孤儿向量", o1 == 0, f"{o1} 条")
o2 = c.execute("SELECT count(*) FROM chunk_vectors cv LEFT JOIN chunks ch ON ch.id=cv.chunk_id WHERE ch.id IS NULL").fetchone()[0]
chk("无 chunk 孤儿向量", o2 == 0, f"{o2} 条")

# 5. 覆盖：docs 有向量 / chunks 有向量
nd = c.execute("SELECT count(*) FROM docs").fetchone()[0]
nv = c.execute("SELECT count(DISTINCT doc_id) FROM vectors").fetchone()[0]
chk("docs 向量覆盖", nv >= nd * 0.99, f"{nv}/{nd}")
nc = c.execute("SELECT count(*) FROM chunks").fetchone()[0]
ncv = c.execute("SELECT count(DISTINCT chunk_id) FROM chunk_vectors").fetchone()[0]
chk("chunks 向量覆盖", ncv >= nc * 0.99, f"{ncv}/{nc}")

# 6. FTS 与主表同步
chk("docs_fts 行数一致", c.execute("SELECT count(*) FROM docs_fts").fetchone()[0] == nd, "")
miss = c.execute("SELECT count(*) FROM docs d LEFT JOIN docs_fts f ON f.rowid=d.id WHERE f.rowid IS NULL").fetchone()[0]
chk("docs 全在 FTS 中", miss == 0, f"{miss} 篇缺失")

# 7. 字段质量
chk("无空 title", c.execute("SELECT count(*) FROM docs WHERE trim(coalesce(title,''))=''").fetchone()[0] == 0,
    str(c.execute("SELECT count(*) FROM docs WHERE trim(coalesce(title,''))=''").fetchone()[0]))
chk("无空 url", c.execute("SELECT count(*) FROM docs WHERE trim(coalesce(url,''))=''").fetchone()[0] == 0,
    str(c.execute("SELECT count(*) FROM docs WHERE trim(coalesce(url,''))=''").fetchone()[0]))
dup = c.execute("SELECT count(*) FROM (SELECT url FROM docs GROUP BY url HAVING count(*)>1)").fetchone()[0]
chk("url 无重复", dup == 0, f"{dup} 组重复")

# 8. chunk 文本有效（空 chunk 会稀释相似度）
empty_chunk = c.execute("SELECT count(*) FROM chunks WHERE trim(coalesce(text,''))=''").fetchone()[0]
chk("无空 chunk 文本", empty_chunk == 0, f"{empty_chunk} 条")

# 9. 抽样检查全零向量（相似度恒 0，静默失效）
zero = 0
sample = c.execute("SELECT vec FROM chunk_vectors LIMIT 300").fetchall()
for (blob,) in sample:
    if blob and not any(blob[:4096]):
        zero += 1
chk("抽样无全零向量（前300）", zero == 0, f"{zero} 条")

# 10. chunk 归属一致
bad_ord = c.execute("""SELECT count(*) FROM chunks ch LEFT JOIN docs d ON d.id=ch.doc_id
                       WHERE d.id IS NULL""").fetchone()[0]
chk("chunk 都挂在存在的 doc 上", bad_ord == 0, f"{bad_ord} 条")

print(f"\n文档 {nd} 篇 / 块 {nc} 个 / 向量 {nv}+{ncv}")
print(f"---- {'全部通过' if bad == 0 else str(bad) + ' 项异常'}")
sys.exit(0 if bad == 0 else 1)
