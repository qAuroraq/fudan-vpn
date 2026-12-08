"""复旦校园 VPN —— macOS 菜单栏 App。

与 Clash 和平共存的关键：本 App 是系统代理的「唯一主人」，把流量引到分流口
1082，由分流器决定校园流量走 aTrust 隧道、外网流量交给 Clash。

用法：
    python3 app.py          # 启动菜单栏 App
    python3 app.py --cli    # 命令行模式（无 GUI，用于服务器/调试）
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from engine.atrust_engine import ATTrustEngine, get_auth_info, EngineError
from engine.splitter import run_splitter_in_thread
from engine import proxy_manager

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(name)s] %(message)s")
log = logging.getLogger("fudan-vpn")

TUNNEL_PORT = 1080
SPLITTER_PORT = 1082
UPSTREAM_PORT = 7890


class VPNController:
    """连接状态机：管理隧道 + 分流器 + 系统代理。"""

    def __init__(self):
        self.engine = ATTrustEngine(socks_bind=f"127.0.0.1:{TUNNEL_PORT}")
        self._splitter = None
        self._splitter_thread = None
        self.connected = False

    def start_tunnel(self, oauth2_code=None, username=None, password=None, interactive=False):
        self.engine.start(oauth2_code=oauth2_code, username=username,
                          password=password, interactive=interactive)
        if not self.engine.wait_until_listening(timeout=60):
            log.error("隧道未能建立，日志：\n%s", self.engine.logs())
            self.engine.stop()
            raise EngineError("隧道建立失败，请检查日志")

    def start_splitter(self):
        self._splitter, self._splitter_thread = run_splitter_in_thread(
            bind=("127.0.0.1", SPLITTER_PORT),
            tunnel=("127.0.0.1", TUNNEL_PORT),
            upstream=("127.0.0.1", UPSTREAM_PORT),
        )

    def connect(self, oauth2_code=None, username=None, password=None, interactive=False):
        """完整连接流程：隧道 -> 分流器 -> 接管系统代理。"""
        if self.connected:
            return
        self.start_tunnel(oauth2_code, username, password, interactive)
        self.start_splitter()
        proxy_manager.set_socks_proxy(SPLITTER_PORT)
        proxy_manager.enable_socks_proxy()
        self.connected = True
        log.info("已连接：系统代理 -> 127.0.0.1:%d", SPLITTER_PORT)

    def disconnect(self):
        if not self.connected:
            return
        self.engine.stop()
        if self._splitter:
            self._splitter.shutdown()
            self._splitter.server_close()
            self._splitter = None
        proxy_manager.restore_socks_proxy(UPSTREAM_PORT)
        self.connected = False
        log.info("已断开：系统代理恢复 -> 127.0.0.1:%d", UPSTREAM_PORT)

    def shutdown(self):
        self.disconnect()


def _acquire_oauth2_code(no_browser: bool = False) -> str | None:
    """自动化获取 OAuth2 授权码。

    优先尝试通过 Chrome CDP 自动抓取；失败则回退到手动粘贴。
    返回 code，若用户选择交互式则返回 None。
    """
    # 先尝试自动化抓取
    code = _capture_code_auto(no_browser)
    if code:
        return code

    # 回退：手动粘贴回调地址
    print("")
    print("=" * 60)
    print("自动抓取未成功，改用手动方式：")
    print("  1. 打开浏览器，访问登录页并完成 UIS 登录")
    print("  2. 用开发者工具（Network 勾选 Preserve log）")
    print("     找到含 passport/v1/auth/httpsOauth2?code= 的请求")
    print("  3. 复制完整 URL 粘贴到下面（或直接输入 code= 的值）")
    print("     （留空则回到交互式登录）")
    print("=" * 60)
    raw = input("回调 URL / code：").strip()
    if not raw:
        return None
    if "code=" in raw:
        import urllib.parse
        parsed = urllib.parse.urlparse(raw)
        code = urllib.parse.parse_qs(parsed.query).get("code", [""])[0]
        return code or None
    return raw


def _capture_code_auto(no_browser: bool = False) -> str | None:
    """通过 Chrome CDP 自动捕获 code。"""
    try:
        from login import capture_code_via_cdp, _start_chrome_debug, manual_fallback
    except ImportError:
        return None

    if no_browser:
        return None

    chrome_proc = _start_chrome_debug()
    if chrome_proc is None:
        return None
    try:
        code = capture_code_via_cdp()
        return code
    except RuntimeError as exc:
        print(f"\n[自动抓取失败] {exc}")
        return None
    finally:
        if chrome_proc.poll() is None:
            chrome_proc.terminate()


def run_cli(args):
    """命令行模式。"""
    code = args.oauth2_code
    if not code:
        code = _acquire_oauth2_code(no_browser=args.no_browser)

    ctrl = VPNController()
    try:
        if code:
            # 已有 code：直接以 -oauth2-code 方式建立隧道（非交互）
            ctrl.connect(oauth2_code=code, interactive=False)
        else:
            # 无 code：走 zju-connect 的交互式登录（stdin 透传）
            ctrl.connect(interactive=True)
        print("")
        print("复旦校园 VPN 已连接 ✓")
        print("  校园网域名/内网 -> 复旦隧道；其余 -> Clash(7890)")
        print("  按 Ctrl+C 断开")
        import time
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n断开中...")
    finally:
        ctrl.shutdown()


def run_gui():
    """菜单栏 GUI 模式。"""
    import rumps

    ctrl = VPNController()
    oauth2_code = [None]
    username = [None]
    password = [None]

    class FudanVPNApp(rumps.App):
        def __init__(self):
            super().__init__("复旦 VPN", icon=None, quit_button="退出")
            self.menu = [
                rumps.MenuItem("连接", callback=self.on_connect),
                rumps.MenuItem("断开", callback=self.on_disconnect),
                None,
                rumps.MenuItem("状态：未连接"),
                None,
                rumps.MenuItem("登录方式", [
                    rumps.MenuItem("扫码/OAuth2（推荐）", callback=self.set_oauth2),
                    rumps.MenuItem("账号密码", callback=self.set_password),
                ]),
                rumps.MenuItem("编辑分流规则", callback=self.edit_rules),
            ]

        def set_oauth2(self, _):
            oauth2_code[0] = rumps.Window(
                message="请输入 OAuth2 授权码（从登录页跳转后复制），或留空走交互式登录：",
                title="登录",
                default_text="",
            ).run().text.strip() or None
            rumps.notification("复旦 VPN", "登录方式", "已设置为 OAuth2 扫码登录")

        def set_password(self, _):
            win = rumps.Window(
                message="请输入学号和密码，格式：学号 密码（空格分隔）",
                title="账号密码登录",
            ).run()
            if win.clicked:
                parts = win.text.strip().split()
                if len(parts) >= 2:
                    username[0] = parts[0]
                    password[0] = " ".join(parts[1:])
                    rumps.notification("复旦 VPN", "登录方式", "已设置为账号密码登录")

        def on_connect(self, _):
            if ctrl.connected:
                rumps.notification("复旦 VPN", "连接", "已经处于连接状态")
                return
            self.menu["状态：未连接"].title = "状态：连接中..."
            threading.Thread(target=self._do_connect, daemon=True).start()

        def _do_connect(self):
            try:
                code = oauth2_code[0]
                if not code and not username[0]:
                    # 无凭据：自动打开浏览器抓取授权码
                    self.menu["状态：未连接"].title = "状态：请在浏览器登录..."
                    code = _capture_code_auto()
                    if not code:
                        raise EngineError("未能自动获取授权码，请重试")
                ctrl.connect(oauth2_code=code,
                             username=username[0], password=password[0],
                             interactive=False)
                self.menu["状态：未连接"].title = "状态：已连接 ✓"
                rumps.notification("复旦 VPN", "连接", "已连接：校园网 + 外网同时可用")
            except Exception as exc:  # noqa: BLE001
                self.menu["状态：未连接"].title = "状态：未连接"
                rumps.notification("复旦 VPN", "连接失败", str(exc))

        def on_disconnect(self, _):
            ctrl.disconnect()
            self.menu["状态：未连接"].title = "状态：未连接"
            rumps.notification("复旦 VPN", "断开", "已断开，系统代理恢复")

        def edit_rules(self, _):
            import subprocess
            from engine import paths
            rules = paths.rules_file()
            subprocess.Popen(["open", "-a", "TextEdit", str(rules)])

    FudanVPNApp().run()


def main():
    parser = argparse.ArgumentParser(description="复旦校园 VPN（分流式，与 Clash 共存）")
    parser.add_argument("--cli", action="store_true", help="命令行模式")
    parser.add_argument("--oauth2-code", help="OAuth2 授权码")
    parser.add_argument("--username", help="学号")
    parser.add_argument("--password", help="密码")
    parser.add_argument("--no-browser", action="store_true",
                        help="不自动打开浏览器，直接手动粘贴回调地址")
    parser.add_argument("--auth-info", action="store_true",
                        help="仅查询认证方式并退出")
    args = parser.parse_args()

    if args.auth_info:
        import json
        print(json.dumps(get_auth_info(), ensure_ascii=False, indent=2))
        return

    if args.cli:
        run_cli(args)
    else:
        run_gui()


if __name__ == "__main__":
    main()
