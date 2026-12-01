#!/usr/bin/env bash
# deps.sh —— 依赖自愈（幂等，几毫秒内返回）
# 背景：/opt 属于非持久层，沙箱重置会清掉 onnxruntime 等。持久副本在
#       /sandbox/workspace/toolchain-config/pylibs.tar.gz。任何脚本开头调一次即可。
set -u
PYLIBS=/opt/toolchain/pylibs
TAR=/sandbox/workspace/toolchain-config/pylibs.tar.gz

if python3 -c "import onnxruntime" 2>/dev/null; then
  echo "deps ok"
  exit 0
fi
if [ ! -f "$TAR" ]; then
  echo "缺少 $TAR，无法自愈" >&2
  exit 1
fi
mkdir -p /opt/toolchain
tar -xzf "$TAR" -C /opt/toolchain 2>/dev/null || true
mkdir -p "$(python3 -c 'import site;print(site.getsitepackages()[0])' 2>/dev/null || echo /usr/local/lib/python3.12/site-packages)"
PTH="$(python3 -c 'import site;print(site.getsitepackages()[0])' 2>/dev/null || echo /usr/local/lib/python3.12/site-packages)/zz_pylibs.pth"
echo "$PYLIBS" > "$PTH" 2>/dev/null || true

if PYTHONPATH="$PYLIBS" python3 -c "import onnxruntime" 2>/dev/null; then
  echo "deps restored"
  exit 0
fi
echo "恢复失败" >&2
exit 1
