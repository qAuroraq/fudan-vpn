"""SOCKS5 分流器 —— 本项目核心。

监听 1082 端口，充当「唯一系统代理入口」，按 rules.conf 从上到下匹配每一条连接：

  - 命中校园网规则（复旦域名 / 内网网段 / 学术库）-> 转发到 aTrust 隧道口（1080）
  - 其余 -> 转发到本机 Clash（7890），让外网流量继续走节点

关键设计：
  1. 只有一个主人：系统代理只指向 1082，Clash 不再碰系统代理。
  2. 转交时保留域名：交给 Clash 时传的是域名（SOCKS5 的 ATYP=DOMAIN），
     而非解析后的 IP，否则 Clash 只能靠 GEOIP 猜，GPT/Google 容易被误判直连。
  3. 命中校园网规则时，域名交由隧道侧（1080）解析，避免 NXDOMAIN。
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import socketserver
import struct
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import socks

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RULES_FILE = PROJECT_ROOT / "rules.conf"

# 动作
TUNNEL = "TUNNEL"
DIRECT = "DIRECT"

log = logging.getLogger("splitter")


@dataclass
class Rule:
    kind: str          # DOMAIN / DOMAIN-SUFFIX / DOMAIN-KEYWORD / IP-CIDR
    value: str
    action: str        # TUNNEL / DIRECT

    def match(self, host: str) -> bool:
        host = host.lower()
        if self.kind == "DOMAIN":
            return host == self.value.lower()
        if self.kind == "DOMAIN-SUFFIX":
            return host == self.value.lower() or host.endswith("." + self.value.lower())
        if self.kind == "DOMAIN-KEYWORD":
            return self.value.lower() in host
        if self.kind == "IP-CIDR":
            try:
                ip = ipaddress.ip_address(host)
            except ValueError:
                return False
            return ip in ipaddress.ip_network(self.value, strict=False)
        return False


class RuleSet:
    """从 rules.conf 加载并匹配规则。"""

    def __init__(self, rules: list[Rule]):
        self.rules = rules

    @classmethod
    def from_file(cls, path: Path = DEFAULT_RULES_FILE) -> "RuleSet":
        rules: list[Rule] = []
        if not path.exists():
            log.warning("规则文件不存在：%s，使用内置默认规则", path)
            return cls.default()
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split(",")]
            # MATCH 规则允许两列（MATCH,动作），其余规则要求三列
            if len(parts) == 2 and parts[0].upper() == "MATCH":
                kind, action = parts
                value = ""
            elif len(parts) == 3:
                kind, value, action = parts
            else:
                log.warning("跳过无法解析的规则：%s", line)
                continue
            kind = kind.upper()
            action = action.upper()
            if action in ("PROXY", "TUNNEL"):
                action = TUNNEL
            if kind == "MATCH":
                rules.append(Rule("MATCH", value, action))
            elif kind in ("DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "IP-CIDR"):
                rules.append(Rule(kind, value, action))
            else:
                log.warning("跳过无法解析的规则：%s", line)
        return cls(rules)

    @classmethod
    def default(cls) -> "RuleSet":
        """内置默认规则：复旦域名 + 内网网段走隧道，其余直连（交给 Clash）。"""
        return cls.from_lines(DEFAULT_RULES_CONTENT)

    @classmethod
    def from_lines(cls, text: str) -> "RuleSet":
        rules: list[Rule] = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split(",")]
            if len(parts) == 2 and parts[0].upper() == "MATCH":
                kind, action = parts
                value = ""
            elif len(parts) == 3:
                kind, value, action = parts
            else:
                continue
            kind = kind.upper()
            action = action.upper()
            if action in ("PROXY", "TUNNEL"):
                action = TUNNEL
            if kind == "MATCH":
                rules.append(Rule("MATCH", value, action))
            elif kind in ("DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "IP-CIDR"):
                rules.append(Rule(kind, value, action))
        return cls(rules)

    def resolve(self, host: str) -> str:
        """返回该 host 应走的动作：TUNNEL 或 DIRECT。"""
        for rule in self.rules:
            if rule.kind == "MATCH":
                return rule.action
            if rule.match(host):
                return rule.action
        return DIRECT


DEFAULT_RULES_CONTENT = """\
# 复旦校园 VPN 分流规则（按从上到下顺序匹配，首条命中生效）
# TUNNEL = 走校园隧道；DIRECT = 交给本机 Clash / 直连

# 复旦域名及其子域全部走隧道
DOMAIN-SUFFIX,fudan.edu.cn,TUNNEL

# 内网网段
IP-CIDR,10.0.0.0/8,TUNNEL
IP-CIDR,172.16.0.0/12,TUNNEL
IP-CIDR,192.168.0.0/16,TUNNEL

# 按学校出口授权访问的学术库（按需增删）
DOMAIN-SUFFIX,cnki.net,TUNNEL
DOMAIN-SUFFIX,webofscience.com,TUNNEL
DOMAIN-SUFFIX,ieee.org,TUNNEL

# 兜底：其余全部直连（交给 Clash）
MATCH,DIRECT
"""


# ----------------------------------------------------------------------
# SOCKS5 服务器
# ----------------------------------------------------------------------
class SplitterHandler(socketserver.StreamRequestHandler):
    """SOCKS5 连接处理：握手 -> 解析目标 -> 按规则分流。"""

    @property
    def rules(self) -> "RuleSet":
        return self.server.rules

    @property
    def tunnel_addr(self) -> tuple[str, int]:
        return self.server.tunnel_addr

    @property
    def upstream_addr(self) -> tuple[str, int]:
        return self.server.upstream_addr

    def _read_exact(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = self.connection.recv(n - len(data))
            if not chunk:
                raise ConnectionError("连接被对端关闭")
            data += chunk
        return data

    def handle(self) -> None:
        try:
            self._negotiate()
        except (ConnectionError, OSError, socks.SOCKS5Error) as exc:
            log.debug("握手/转发失败 %s: %s", self.client_address, exc)
        finally:
            try:
                self.connection.close()
            except OSError:
                pass

    def _negotiate(self) -> None:
        # 1. 握手：读取版本 + 认证方法
        ver, nmethods = self._read_exact(2)
        if ver != 5:
            raise ConnectionError("非 SOCKS5 协议")
        methods = self._read_exact(nmethods)
        # 只支持无认证（0x00）
        self.connection.sendall(b"\x05\x00")

        # 2. 请求：读取目标地址
        header = self._read_exact(4)
        ver, cmd, _rsv, atyp = header
        if ver != 5 or cmd != 0x01:  # 仅支持 CONNECT
            self.connection.sendall(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
            raise ConnectionError(f"不支持的命令 {cmd}")

        if atyp == 0x01:        # IPv4
            host = socket.inet_ntoa(self._read_exact(4))
        elif atyp == 0x03:      # 域名
            length = self._read_exact(1)[0]
            host = self._read_exact(length).decode("utf-8", "replace")
        elif atyp == 0x04:      # IPv6
            host = socket.inet_ntop(socket.AF_INET6, self._read_exact(16))
        else:
            self.connection.sendall(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
            raise ConnectionError(f"未知地址类型 {atyp}")

        port = struct.unpack(">H", self._read_exact(2))[0]

        # 3. 分流决策
        action = self.rules.resolve(host)
        if action == TUNNEL:
            target = self.tunnel_addr
            remote_host = host  # 交给隧道侧解析
            via = "TUNNEL"
        else:
            target = self.upstream_addr
            remote_host = host  # 保留域名交给 Clash
            via = "DIRECT"

        log.info("[%s] %s:%d -> %s", via, host, port, target)

        # 4. 建立上游连接
        try:
            upstream = socket.create_connection(target, timeout=15)
        except OSError as exc:
            self.connection.sendall(b"\x05\x04\x00\x01\x00\x00\x00\x00\x00\x00")
            raise ConnectionError(f"连接上游失败 {target}: {exc}") from exc

        # 5. 向上游发起 SOCKS5 握手与 CONNECT
        #    第一步：方法协商（仅支持无认证 0x00）
        upstream.sendall(b"\x05\x01\x00")
        greeting = self._recv_exact(upstream, 2)
        if len(greeting) < 2 or greeting[1] != 0x00:
            upstream.close()
            self.connection.sendall(b"\x05\x05\x00\x01\x00\x00\x00\x00\x00\x00")
            raise ConnectionError("上游 SOCKS5 方法协商失败")

        #    第二步：CONNECT 请求（保留域名，交给上游解析）
        req = b"\x05\x01\x00"
        if self._is_ip(remote_host):
            req += b"\x01" + socket.inet_aton(remote_host)
        else:
            encoded = remote_host.encode("utf-8")
            req += b"\x03" + bytes([len(encoded)]) + encoded
        req += struct.pack(">H", port)
        upstream.sendall(req)

        resp = self._recv_exact(upstream, 4)
        if len(resp) < 4 or resp[1] != 0x00:
            upstream.close()
            self.connection.sendall(b"\x05\x05\x00\x01\x00\x00\x00\x00\x00\x00")
            raise ConnectionError("上游 SOCKS5 拒绝连接")

        # 读掉剩余的地址字段
        atyp_up = resp[3]
        if atyp_up == 0x01:
            self._recv_exact(upstream, 4 + 2)
        elif atyp_up == 0x03:
            length = self._recv_exact(upstream, 1)[0]
            self._recv_exact(upstream, length + 2)
        elif atyp_up == 0x04:
            self._recv_exact(upstream, 16 + 2)

        # 6. 返回成功，开始双向转发
        self.connection.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
        self._relay(upstream)

    @staticmethod
    def _is_ip(host: str) -> bool:
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return False

    def _recv_exact(self, sock: socket.socket, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = sock.recv(n - len(data))
            if not chunk:
                break
            data += chunk
        return data

    def _relay(self, upstream: socket.socket) -> None:
        """双向并发转发数据。"""
        import selectors
        sel = selectors.DefaultSelector()
        upstream.setblocking(False)
        self.connection.setblocking(False)
        sel.register(self.connection, selectors.EVENT_READ, upstream)
        sel.register(upstream, selectors.EVENT_READ, self.connection)
        try:
            while True:
                events = sel.select(timeout=30)
                if not events:
                    break
                for key, _ in events:
                    src = key.fileobj
                    dst = key.data
                    try:
                        data = src.recv(65536)
                    except (BlockingIOError, OSError):
                        continue
                    if not data:
                        return
                    dst.sendall(data)
        except (OSError, ValueError):
            pass
        finally:
            sel.close()
            upstream.close()


class SplitterServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr: tuple[str, int], rules: RuleSet,
                 tunnel_addr: tuple[str, int], upstream_addr: tuple[str, int]):
        self.rules = rules
        self.tunnel_addr = tunnel_addr
        self.upstream_addr = upstream_addr
        super().__init__(addr, SplitterHandler)


def run_splitter(
    bind: tuple[str, int] = ("127.0.0.1", 1082),
    tunnel: tuple[str, int] = ("127.0.0.1", 1080),
    upstream: tuple[str, int] = ("127.0.0.1", 7890),
    rules_path: Path = DEFAULT_RULES_FILE,
) -> SplitterServer:
    """启动分流器（阻塞），返回服务器实例以便外部 stop。"""
    rules = RuleSet.from_file(rules_path)
    server = SplitterServer(bind, rules, tunnel, upstream)
    log.info("分流器启动：%s:%d 隧道=%s:%d 上游=%s:%d",
             *bind, *tunnel, *upstream)
    server.serve_forever()
    return server


def run_splitter_in_thread(
    bind: tuple[str, int] = ("127.0.0.1", 1082),
    tunnel: tuple[str, int] = ("127.0.0.1", 1080),
    upstream: tuple[str, int] = ("127.0.0.1", 7890),
    rules_path: Path = DEFAULT_RULES_FILE,
) -> tuple[SplitterServer, threading.Thread]:
    """在后台线程运行分流器，返回 (server, thread)。"""
    rules = RuleSet.from_file(rules_path)
    server = SplitterServer(bind, rules, tunnel, upstream)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    log.info("分流器启动：%s:%d 隧道=%s:%d 上游=%s:%d",
             *bind, *tunnel, *upstream)
    return server, thread
