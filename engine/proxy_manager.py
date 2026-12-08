"""系统代理管理 —— 唯一入口。

macOS 全机只有一份系统代理设置，本模块负责把 SOCKS 代理指向分流口（1082），
并在退出时恢复。关键点：只允许分流器当「主人」，Clash 不得再写系统代理。
"""

from __future__ import annotations

import subprocess

SPLITTER_PORT = 1082
DEFAULT_UPSTREAM = 7890


def _run(cmd: list[str]) -> str:
    return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()


def get_socks_proxy(service: str = "Wi-Fi") -> tuple[bool, str, int] | None:
    """返回 (enabled, server, port)。"""
    out = _run(["networksetup", "-getsocksfirewallproxy", service])
    enabled = False
    server = ""
    port = 0
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("Enabled:"):
            enabled = line.split(":", 1)[1].strip() == "Yes"
        elif line.startswith("Server:"):
            server = line.split(":", 1)[1].strip()
        elif line.startswith("Port:"):
            try:
                port = int(line.split(":", 1)[1].strip())
            except ValueError:
                port = 0
    return (enabled, server, port)


def set_socks_proxy(port: int = SPLITTER_PORT, service: str = "Wi-Fi") -> None:
    """把系统 SOCKS 代理指向 127.0.0.1:<port>。"""
    _run(["networksetup", "-setsocksfirewallproxy", service, "127.0.0.1", str(port)])


def enable_socks_proxy(service: str = "Wi-Fi") -> None:
    _run(["networksetup", "-setsocksfirewallproxystate", service, "on"])


def disable_socks_proxy(service: str = "Wi-Fi") -> None:
    _run(["networksetup", "-setsocksfirewallproxystate", service, "off"])


def restore_socks_proxy(port: int = DEFAULT_UPSTREAM, service: str = "Wi-Fi") -> None:
    """退出时把系统代理指回 Clash（7890），避免断网。"""
    set_socks_proxy(port, service)
    enable_socks_proxy(service)
