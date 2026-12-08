"""py2app 打包配置。

用法：
    .venv/bin/python setup.py py2app

产物在 dist/FudanVPN.app，双击即用（仅菜单栏显示，不占 Dock）。
"""

from setuptools import setup

APP = ["app.py"]

# 资源文件：打包进 .app/Contents/Resources/
DATA_FILES = [
    ("", ["rules.conf"]),          # 分流规则
    ("", ["login.py"]),            # 自动化 OAuth2 登录（与 app.py 同目录，供 import）
    ("bin", ["bin/zju-connect"]),  # aTrust 隧道引擎二进制
]

OPTIONS = {
    "argv_emulation": False,
    "packages": ["rumps", "socks", "websocket", "requests"],
    "includes": ["login", "engine", "engine.atrust_engine", "engine.splitter",
                 "engine.proxy_manager", "engine.paths"],
    "excludes": ["tkinter", "PyQt5", "PySide2", "matplotlib", "numpy"],
    "plist": {
        "CFBundleName": "FudanVPN",
        "CFBundleDisplayName": "复旦 VPN",
        "CFBundleIdentifier": "com.fudan.vpn",
        "CFBundleVersion": "1.0.0",
        "CFBundleShortVersionString": "1.0.0",
        # 关键：仅菜单栏运行，不显示 Dock 图标
        "LSUIElement": True,
        "NSHumanReadableCopyright": "MIT License",
    },
}

setup(
    name="FudanVPN",
    app=APP,
    data_files=DATA_FILES,
    options={"py2app": OPTIONS},
    setup_requires=["py2app"],
)
