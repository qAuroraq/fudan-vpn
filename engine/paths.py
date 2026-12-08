"""资源路径解析 —— 兼容源码运行与 py2app 打包后的 .app 运行。

py2app 打包后，脚本运行在 .app 内，__file__ 指向
<.app>/Contents/Resources/ 下的路径；本项目所需的 bin/zju-connect、
rules.conf 等资源也会被打包到该目录，因此统一在此解析。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _is_frozen() -> bool:
    """是否运行在打包后的 .app 中。

    py2app 打包运行时设置 RESOURCEPATH 环境变量，这是最可靠的判断依据
    （新版 py2app 不再设置 sys.frozen，不能依赖它）。
    """
    return "RESOURCEPATH" in os.environ


def resource_dir() -> Path:
    """返回资源文件所在目录。

    - 源码运行：项目根目录（engine/ 的上一级）
    - 打包运行：.app/Contents/Resources/（由 RESOURCEPATH 指定）
    """
    if _is_frozen():
        # py2app：资源都在 Contents/Resources/ 下，环境变量直接给出
        return Path(os.environ["RESOURCEPATH"]).resolve()
    # 源码运行：本文件位于 engine/ 子目录，项目根目录是其上一级
    return Path(__file__).resolve().parent.parent


def bin_dir() -> Path:
    """zju-connect 二进制所在目录。"""
    return resource_dir() / "bin"


def rules_file() -> Path:
    """分流规则文件路径。"""
    return resource_dir() / "rules.conf"


def client_data_file() -> Path:
    """登录会话缓存文件路径（放在用户目录，避免 .app 内不可写）。"""
    home = Path.home() / ".fudan-vpn"
    home.mkdir(parents=True, exist_ok=True)
    return home / "client_data.json"


def data_dir() -> Path:
    """用户数据目录（日志、会话缓存等，确保可写）。"""
    d = Path.home() / ".fudan-vpn"
    d.mkdir(parents=True, exist_ok=True)
    return d
