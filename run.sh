#!/bin/bash
# 复旦校园 VPN —— 命令行一键启动
# 用法：./run.sh
# 功能：建立 aTrust 隧道 + 启动分流器 + 接管系统代理，实现校园网与外网(Clash)共存

set -e
cd "$(dirname "$0")"

VENV_PY=".venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
    echo "未找到虚拟环境，请先执行："
    echo "  /opt/homebrew/bin/python3.14 -m venv .venv"
    echo "  .venv/bin/pip install rumps PySocks"
    exit 1
fi

echo "=============================================="
echo "  复旦校园 VPN（分流式，与 Clash 共存）"
echo "=============================================="
echo ""
echo "连接后："
echo "  - 校园网域名 / 内网网段 -> 复旦 aTrust 隧道"
echo "  - 其余流量 -> 本机 Clash (127.0.0.1:7890)"
echo ""
echo "会自动打开浏览器让你登录，登录成功后自动建立隧道。"
echo ""

# 进入 CLI 模式：自动抓取 OAuth2 code 或走交互式登录
"$VENV_PY" app.py --cli "$@"
