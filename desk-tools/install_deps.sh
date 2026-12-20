#!/usr/bin/env bash
# desk-tools 一键依赖安装（POSIX / 部署机）
# 用法：bash install_deps.sh
set -euo pipefail
cd "$(dirname "$0")"

if command -v python3 >/dev/null 2>&1; then
  PY=python3
elif command -v py >/dev/null 2>&1; then
  PY="py -3"
else
  echo "[错误] 未找到 Python 3，请先安装 Python 3.10+ 并加入 PATH" >&2
  exit 1
fi

echo "[1/3] 升级 pip ..."
$PY -m pip install --upgrade pip

echo "[2/3] 安装运行依赖（app/requirements.txt）..."
$PY -m pip install -r app/requirements.txt

echo "[3/3] 校验依赖 ..."
$PY -c "import webview, paramiko, PySide6; print('  pywebview', webview.__version__); print('  paramiko', paramiko.__version__); print('  PySide6  OK')"

echo
echo "完成。WebView2 Runtime 需在 Windows 上另行安装（aka.ms/webview2）。"
echo "回归测试：在仓库根目录运行 python3 .workbuddy/run_regression.py"
