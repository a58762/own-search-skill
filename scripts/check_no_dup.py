#!/usr/bin/env python3
"""check_no_dup.py —— 静态检查模块级重复定义（函数 / 常量）。

为什么需要：2026-12-03 发现 local_search.py 里 7 个函数被定义两次，
其中 cmd_chunk_embed 的两份实现不同——后定义的旧版静默覆盖了前一份优化版，
优化等于没做（吞吐 2.1 块/s vs 8.7 块/s）。pyflakes 只报函数重定义，
模块级常量重复它不报，所以单独写这个检查。

用法：python3 check_no_dup.py <file.py> [...]
退出码：0 无重复；1 有重复（逐条打印）。
"""
import ast
import collections
import sys


def check(path):
    tree = ast.parse(open(path, encoding="utf-8").read())
    names = collections.Counter()
    where = collections.defaultdict(list)
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names[n.name] += 1
            where[n.name].append(n.lineno)
        elif (isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
              and n.targets[0].id.isupper()):
            names[n.targets[0].id] += 1
            where[n.targets[0].id].append(n.lineno)
    dup = {k: v for k, v in names.items() if v > 1}
    for k in dup:
        print(f"{path}: 重复定义 {k} ×{dup[k]} @ {where[k]}")
    return len(dup)


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 4
    bad = sum(check(p) for p in sys.argv[1:])
    if bad:
        print(f"发现 {bad} 处重复定义")
        return 1
    print("无重复定义")
    return 0


if __name__ == "__main__":
    sys.exit(main())
