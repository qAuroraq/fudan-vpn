# 复旦校园 VPN

在校园网外连回校内的轻量客户端，**与 Clash 和平共存**：校园网流量走复旦 aTrust 隧道，
外网流量继续走你的 Clash 节点，不用二选一。

## 为什么会有冲突

macOS 全机只有一份系统代理设置。Clash 开系统代理写 `7890`，aTrust 客户端连上写自己的端口，
**谁后写谁生效**，另一个凭空失效。于是「GPT 能开但校内站打不开」或反过来。

本项目用「分流器」解决：系统代理只指向分流口 `1082`，由它按规则决定每条连接去哪——

```
           浏览器 / 终端 / 各类 App
                     │
                     ▼
        ┌────────────────────────────┐
        │ 系统代理 127.0.0.1:1082    │  ← 全机唯一入口
        └──────────────┬─────────────┘
                       │ 按 rules.conf 匹配
        ┌──────────────┴─────────────┐
  命中校内规则│                       │ 其余全部
             ▼                       ▼
   ┌─────────────────┐      ┌─────────────────┐
   │ aTrust 隧道 1080 │      │ Clash 7890      │
   │ 从学校出口出去   │      │ 按节点规则再分流 │
   └─────────────────┘      └─────────────────┘
   icourse / ehall / 10.x      GPT / Google / 国内
```

## 安装

```bash
# 1. 依赖
pip install -r requirements.txt

# 2. 隧道引擎（zju-connect，AGPL-3.0）
#    已包含在 bin/ 目录（darwin-arm64）。其他平台从
#    https://github.com/Mythologyli/zju-connect/releases 下载对应版本
```

## 使用

### 菜单栏 App

```bash
python3 app.py
```

菜单栏图标点击 →「连接」→ 扫码或输入账号 → 状态变「已连接」即可。
此时校园网和外网同时可用。

### 命令行

```bash
# 一键启动（推荐）：自动打开浏览器抓取授权码，登录后自动建立隧道
./run.sh

# 查询认证方式
python3 app.py --auth-info

# 手动指定授权码（跳过浏览器自动抓取）
python3 app.py --cli --oauth2-code <code>

# 不自动开浏览器，手动粘贴回调地址
python3 app.py --cli --no-browser
```

`./run.sh` 会自动：

1. 打开一个独立的 Chrome 窗口（通过 Chrome DevTools 协议监听网络）
2. 你在里面完成复旦 UIS 登录（学号 + 密码 + 二次认证/扫码）
3. 登录成功后自动捕获授权码，建立隧道、启动分流器、接管系统代理

全程无需手动复制回调地址。

## 分流规则

编辑 `rules.conf`（App 菜单里也有入口），格式与 Clash 相同，改完即生效：

```
DOMAIN-SUFFIX,fudan.edu.cn,TUNNEL      # 复旦域名走隧道
IP-CIDR,10.0.0.0/8,TUNNEL             # 内网网段走隧道
DOMAIN-SUFFIX,cnki.net,TUNNEL          # 学术库走隧道
MATCH,DIRECT                           # 其余交给 Clash
```

## 端口约定

| 端口 | 用途 |
|------|------|
| 1080 | aTrust 裸隧道（全部走复旦出口，排错用） |
| 1082 | 分流口（系统代理指向这里） |
| 7890 | Clash（上游出口） |

## 排错

- **GPT 能开但校内站打不开**：系统代理被 Clash 抢了。确认系统代理指向 `1082`：
  `networksetup -getsocksfirewallproxy Wi-Fi`
- **校内站能开但 GPT 打不开**：Clash 没开，或分流器没把「其余」交给 `7890`。
- **连校内服务器**：SSH 走分流口即可，内网地址会被规则判为 TUNNEL。

## 许可

本项目代码以 MIT 许可发布。隧道引擎 `zju-connect` 由
[Mythologyli/zju-connect](https://github.com/Mythologyli/zju-connect) 提供，
遵循 AGPL-3.0。

> 免责声明：本工具仅供个人学习与合法访问校内资源使用，请遵守学校网络管理规定。
