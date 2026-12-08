"""复旦校园 VPN —— 自动化 OAuth2 登录辅助工具。

通过 Chrome DevTools Protocol (CDP) 监听浏览器网络请求，自动捕获
`vpn.fudan.edu.cn/passport/v1/auth/httpsOauth2?code=...` 中的授权码，
彻底免去手动复制回调地址的麻烦。

用法：
    python3 login.py               # 自动启动临时 Chrome，抓取 code 后打印
    python3 login.py --launch      # 同时启动隧道（配合 zju-connect -oauth2-code）

依赖：
    pip install websocket-client requests
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import threading
import urllib.parse
import urllib.request
from pathlib import Path

try:
    import websocket
except ImportError:
    print("缺少依赖 websocket-client，请先执行：pip install websocket-client requests")
    sys.exit(1)

# 复旦 aTrust 登录地址（从 auth-info 获取）
LOGIN_URL = (
    "https://id.fudan.edu.cn:443/idp/authCenter/authenticate"
    "?client_id=vpn"
    "&redirect_uri=https%3A%2F%2Fvpn.fudan.edu.cn%2Fpassport%2Fv1%2Fauth%2FhttpsOauth2%3FsfDomain%3Did.fudan.edu.cn"
    "&response_type=code"
)

# 需要匹配的回调路径与 code 参数
CALLBACK_PATH = "/passport/v1/auth/httpsOauth2"
DEBUG_PORT = 9222


class CodeCaptured(Exception):
    """捕获到授权码。"""

    def __init__(self, code: str, full_url: str):
        self.code = code
        self.full_url = full_url
        super().__init__(code)


def _start_chrome_debug() -> subprocess.Popen | None:
    """启动一个带远程调试端口的独立 Chrome 实例。

    使用独立的临时 user-data-dir，不干扰用户日常使用的 Chrome。
    """
    chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if not chrome.exists():
        print("未找到 Google Chrome，回退到手动粘贴模式")
        return None

    profile = Path.home() / ".fudan-vpn" / "chrome-profile"
    profile.mkdir(parents=True, exist_ok=True)

    cmd = [
        str(chrome),
        f"--remote-debugging-port={DEBUG_PORT}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        LOGIN_URL,
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return proc


def _get_ws_url() -> str | None:
    """从 CDP 获取页面 websocket 调试地址。"""
    for _ in range(50):  # 最多等 ~10 秒
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{DEBUG_PORT}/json", timeout=1
            ) as resp:
                pages = json.load(resp)
            for page in pages:
                if page.get("type") == "page":
                    return page["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.2)
    return None


def capture_code_via_cdp() -> str:
    """通过 CDP 监听网络请求，捕获 OAuth2 code。"""
    ws_url = _get_ws_url()
    if not ws_url:
        raise RuntimeError("无法连接到 Chrome 调试端口")

    ws = websocket.create_connection(ws_url, timeout=30)
    result: dict[str, str] = {}

    def send(cmd_id: int, method: str, params: dict | None = None):
        msg = {"id": cmd_id, "method": method}
        if params:
            msg["params"] = params
        ws.send(json.dumps(msg))

    # 开启网络监听
    send(1, "Network.enable")

    captured = threading.Event()

    def listener():
        while not captured.is_set():
            try:
                raw = ws.recv()
            except Exception:
                break
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            method = msg.get("method", "")
            params = msg.get("params", {})
            if method == "Network.requestWillBeSent":
                url = params.get("request", {}).get("url", "")
                parsed = urllib.parse.urlparse(url)
                if parsed.path == CALLBACK_PATH:
                    code = urllib.parse.parse_qs(parsed.query).get("code", [""])[0]
                    if code:
                        result["code"] = code
                        result["url"] = url
                        captured.set()

    threading.Thread(target=listener, daemon=True).start()

    print("=" * 60)
    print("已打开浏览器，请在 Chrome 中完成复旦 UIS 登录")
    print("（学号 + 密码 + 可能的二次认证/扫码）")
    print("登录成功后，我会自动捕获授权码……")
    print("=" * 60)

    captured.wait(timeout=180)  # 最多等 3 分钟

    try:
        ws.close()
    except Exception:
        pass

    if not result.get("code"):
        raise RuntimeError("超时：未捕获到授权码。请确认是否在弹窗浏览器中完成了登录")

    print(f"\n✓ 已捕获授权码：{result['code'][:12]}...")
    return result["code"]


def manual_fallback() -> str:
    """CDP 不可用时，回退到手动粘贴回调地址。"""
    print("=" * 60)
    print("请在浏览器打开以下地址并登录：")
    print(f"\n  {LOGIN_URL}\n")
    print("登录后，浏览器会短暂跳到带 code= 的地址，然后跳转。")
    print("请用开发者工具（Network 面板勾选 Preserve log）")
    print("找到 URL 含 passport/v1/auth/httpsOauth2?code= 的请求，")
    print("复制完整 URL 粘贴到下面：")
    print("=" * 60)
    url = input("粘贴回调 URL（或直接粘贴 code= 的值）：").strip()

    # 兼容：用户可能直接贴 code 值
    if "code=" in url:
        parsed = urllib.parse.urlparse(url)
        code = urllib.parse.parse_qs(parsed.query).get("code", [""])[0]
    else:
        code = url
    if not code:
        raise RuntimeError("未能解析出授权码")
    return code


def main():
    parser = argparse.ArgumentParser(description="复旦 VPN 自动化 OAuth2 登录")
    parser.add_argument("--no-launch", action="store_true",
                        help="不自动启动 Chrome，手动在现有浏览器登录")
    parser.add_argument("--output", "-o", default=None,
                        help="把 code 写入文件（供后续脚本使用）")
    args = parser.parse_args()

    chrome_proc = None
    try:
        if not args.no_launch:
            chrome_proc = _start_chrome_debug()
            if chrome_proc:
                try:
                    code = capture_code_via_cdp()
                except RuntimeError as e:
                    print(f"\n[CDP 捕获失败] {e}")
                    code = manual_fallback()
            else:
                code = manual_fallback()
        else:
            code = manual_fallback()
    finally:
        if chrome_proc and chrome_proc.poll() is None:
            chrome_proc.terminate()

    print(f"\n授权码已获取：{code}")
    if args.output:
        Path(args.output).write_text(code)
        print(f"已写入 {args.output}")

    # 提示下一步
    print("\n下一步：用该 code 启动隧道，例如：")
    print(f'  ./run.sh --code "{code}"')
    return code


if __name__ == "__main__":
    main()
