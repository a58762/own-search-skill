#!/usr/bin/env bash
# 验证：结构化 argv 不经过 shell，特殊字符不丢
set -u
python3 - <<'PY'
import subprocess, tempfile, os
d = tempfile.mkdtemp()
names = ['a b.txt', 'c$d.txt', 'e"f.txt']
for n in names:
    open(os.path.join(d, n), 'w').close()
for n in names:
    r = subprocess.run(['ls', os.path.join(d, n)], capture_output=True)
    assert r.returncode == 0, f'argv 失败: {n}'
print('ARGV_OK')
PY
