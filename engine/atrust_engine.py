"""复旦校园 VPN —— aTrust 隧道引擎封装。

复用 zju-connect（AGPL-3.0，Mythologyli/zju-connect）的 Go 二进制完成
深信服 aTrust 协议的认证与隧道建立，本模块负责进程生命周期管理与参数编排。

协议流程（vpn.fudan.edu.cn）：
  1. authConfig 获取认证方式 -> auth/httpsOauth2（复旦 UIS）
  2. OAuth2 授权码 / 扫码登录 -> 换取 SID + device-id + sign-key
  3. 建立 TLS 隧道，在本地监听 SOCKS5 端口（默认 1080）
"""

from __future__ import annotations

import os
import socket
import subprocess
import threading
import time
from pathlib import Path

from . import paths

BINARY_NAME = "zju-connect"

# 复旦 aTrust 服务器
FUDAN_SERVER = "vpn.fudan.edu.cn"
FUDAN_PORT = 443
FUDAN_LOGIN_DOMAIN = "id.fudan.edu.cn"
FUDAN_AUTH_TYPE = "auth/httpsOauth2"

# 本地端口约定
SOCKS_BIND = "127.0.0.1:1080"          # 裸隧道口：所有流量都从复旦出口（排错用）
SPLIT_BIND = "127.0.0.1:1082"          # 分流口：由 Python 分流器监听（本项目的核心）

CLIENT_DATA_FILE = paths.client_data_file()


class EngineError(Exception):
    """隧道引擎异常。"""


class ATTrustEngine:
    """管理 zju-connect 隧道进程的生命周期。"""

    def __init__(self, socks_bind: str = SOCKS_BIND):
        self.socks_bind = socks_bind
        self._proc: subprocess.Popen | None = None
        self._stdout: list[str] = []
        self._stderr: list[str] = []
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # 进程管理
    # ------------------------------------------------------------------
    @property
    def binary_path(self) -> Path:
        return paths.bin_dir() / BINARY_NAME

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _build_cmd(self, oauth2_code: str | None, username: str | None,
                   password: str | None) -> list[str]:
        cmd = [
            str(self.binary_path),
            "-protocol", "atrust",
            "-server", FUDAN_SERVER,
            "-port", str(FUDAN_PORT),
            "-login-domain", FUDAN_LOGIN_DOMAIN,
            "-auth-type", FUDAN_AUTH_TYPE,
            "-socks-bind", self.socks_bind,
            "-http-bind", "",                       # 关闭 HTTP 代理
            "-client-data-file", str(CLIENT_DATA_FILE),
            "-tcp-tunnel-mode",                     # 仅 TCP 隧道，无需 TUN/root 权限
            "-auto-detect-interface",               # 绑定物理网卡，绕过 Clash TUN 劫持
        ]
        # 用公共 DNS 解析服务器域名，避免被 Clash fake-ip 污染的系统 DNS 干扰
        # （tcp 优先，穿透 TUN 的 DNS 劫持更稳）
        cmd += ["-local-dns-server", "223.5.5.5"]
        if oauth2_code:
            cmd += ["-oauth2-code", oauth2_code]
        if username:
            cmd += ["-username", username]
        if password:
            cmd += ["-password", password]
        return cmd

    def start(self, oauth2_code: str | None = None, username: str | None = None,
              password: str | None = None, interactive: bool = False) -> None:
        """启动隧道进程（非阻塞）。

        interactive=True 时，stdin/stdout/stderr 直接透传到终端，
        用于 CLI 模式下 zju-connect 的 OAuth2 回调地址输入交互；
        否则用管道收集日志（GUI 模式）。
        """
        if self.running:
            raise EngineError("隧道引擎已在运行")

        cmd = self._build_cmd(oauth2_code, username, password)
        self._stdout = []
        self._stderr = []
        try:
            if interactive:
                # 前台交互：标准流全部透传，登录提示/输入都直接可见
                self._proc = subprocess.Popen(cmd)
            else:
                self._proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    bufsize=1,
                )
        except FileNotFoundError as exc:
            raise EngineError(f"未找到 zju-connect 二进制：{self.binary_path}") from exc

        # 仅后台模式需要收集日志（交互模式标准流已透传）
        if not interactive:
            threading.Thread(target=self._drain, args=(self._proc.stdout, self._stdout), daemon=True).start()
            threading.Thread(target=self._drain, args=(self._proc.stderr, self._stderr), daemon=True).start()

    @staticmethod
    def _drain(pipe, sink: list[str]) -> None:
        try:
            for line in pipe:
                sink.append(line.rstrip("\n"))
        except (ValueError, OSError):
            pass

    def stop(self) -> None:
        """停止隧道进程。"""
        if self._proc is None:
            return
        proc = self._proc
        self._proc = None
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    def wait_until_listening(self, timeout: float = 30.0) -> bool:
        """等待 SOCKS5 端口开始监听，返回是否成功。"""
        import socket
        host, port = self.socks_bind.rsplit(":", 1)
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.running:
                return False
            try:
                with socket.create_connection((host, int(port)), timeout=0.5):
                    return True
            except OSError:
                time.sleep(0.3)
        return False

    def logs(self, n: int = 40) -> str:
        """返回最近 n 行日志，用于排错与 UI 展示。"""
        with self._lock:
            lines = self._stdout + self._stderr
        return "\n".join(lines[-n:])


def get_auth_info() -> list[dict]:
    """查询复旦 aTrust 支持的认证方式（不登录）。"""
    proc = subprocess.run(
        [str(paths.bin_dir() / BINARY_NAME), "-protocol", "atrust",
         "-server", FUDAN_SERVER, "-port", str(FUDAN_PORT), "-auth-info"],
        capture_output=True, text=True, timeout=30,
    )
    import json
    out = proc.stdout.strip()
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        raise EngineError(f"解析 auth-info 失败：{out or proc.stderr}")
