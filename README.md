# Google Ping Widget

一个常驻置顶的 Windows 桌面小组件，实时显示到 Google 的网络延迟，带迷你历史曲线。

Windows · Python 3.9+ · 仅用标准库 · 零第三方依赖

![预览](docs/preview.png)

---

## 中文说明

### 功能

- **实时延迟**：每隔 1–30 秒测一次到 Google 的延迟
- **历史曲线**：最近 34 次采样，最左最旧、最右最新
  - 柱高 = 那一次的延迟，固定 0–700 ms 刻度（虚线是 350 ms 基准）
  - 柱色 = 延迟档位：绿 <150 · 黄 <350 · 橙 <700 · 红 ≥700 ms
- **自动配色**：大号数字按延迟变色，右侧显示这段历史的平均值
- **公网出口 IP + 归属地**：底部显示当前 Google 看到的出口 IP 及其归属地（国家/省州/城市），走系统代理查询，每 5 分钟刷新一次，双击可立即刷新
- **持续在线时长**：底部显示已经连续在线多久（`时:分:秒`，超过一天显示天数），每秒刷新；掉线后 5 分钟内重连成功依旧算持续在线，掉线超过 5 分钟则重新计时
- **跟随系统代理**：自动读取 Windows 代理设置，支持 HTTP CONNECT 隧道
- **可缩放**：小 / 标准 / 大 / 特大四档，也能 `Ctrl` + 滚轮平滑缩放（0.7×–2.0×），重启后保持
- **无边框圆角窗**，可置顶，支持半透明和闲置自动淡出
- **记住**位置、大小、刷新间隔、目标地址
- **开机自启**（写入 `HKCU\...\Run`）

### 快速开始

1. 安装 [Python 3.9+](https://www.python.org/downloads/)，安装时务必勾选 **Add python.exe to PATH**
2. 双击 **`启动延迟小组件.vbs`**，它会静默启动，不会闪黑窗口

小组件会出现在主屏右上角。

### 操作

| 操作 | 效果 |
| --- | --- |
| 左键拖动 | 移动窗口（位置会保存） |
| 双击 | 立即测一次 |
| 右键 | 打开菜单 |
| `Ctrl` + 滚轮 | 缩放窗口 |

### 右键菜单

- **刷新间隔** —— 1 / 2 / 3 / 5 / 10 / 30 秒
- **目标地址** —— Google 搜索 / Google 静态资源 / Google 香港 / 自定义 URL
- **窗口大小** —— 小 / 标准 / 大 / 特大
- **显示曲线** —— 开关历史柱状图
- **显示公网 IP** —— 开关底部的出口 IP 和归属地行
- **显示持续在线** —— 开关底部的持续在线时长行
- **窗口置顶** / **半透明** / **闲置时淡出**
- **开机自启**
- **重置到右上角** / **退出**

### 竖着的柱状条是什么

那是最近 **34 次**测量结果，**最左最旧、最右最新**，每次采样一根柱子。

- **高度**代表那一次的延迟，刻度固定 0–700 ms
- **颜色**代表档位：绿 <150 / 黄 <350 / 橙 <700 / 红 ≥700 ms
- 某次连不上时，底部会画一根很矮的红条

高度有时长有时短，就是网络延迟本身在波动。顶部大号数字是**最新一次**，右侧 `均 xxx` 是这段历史的平均值。

### 公网出口 IP 与归属地

底部那一行显示的是 Google 看到的出口 IP，以及按这个 IP 反查出来的归属地。

**IP 来源**（依次尝试，第一个成功即停）：

| 服务 | 地址 |
| --- | --- |
| ipify | `https://api.ipify.org?format=json` |
| ifconfig.me | `https://ifconfig.me/ip` |
| icanhazip | `https://icanhazip.com` |

**归属地来源**（同样依次尝试）：

| 服务 | 地址 | 返回 |
| --- | --- | --- |
| VORE API | `https://api.vore.top/api/IPdata?ip=<ip>` | 中文国家/省州/城市 |
| FreeIPAPI | `https://freeipapi.com/api/json/<ip>` | 英文，程序内置常见地名映射转中文 |

两个关键点：

- **归属地是按 IP 反查的，不是自查询**。代理常按域名分流，直接访问 `myip.ipip.net`
  这类接口看到的出口可能和访问 Google 用的出口不是同一个；按已拿到的 IP 反查才准。
- **全部走系统代理**，并遵守 `no_proxy` 例外列表。所有请求都在后台线程，失败只影响这一行，
  不影响延迟测量。

窗口窄的时候会自动降级：先去掉城市，再去掉省州，只留 `IP 1.2.3.4`，不会被裁字。

### 测的是什么

对 `https://www.google.com/generate_204` 发 HTTP GET，复用长连接，只计**一次往返**。
该地址返回 `204 No Content` 且无正文，所以几乎就是纯网络延迟。

几个关键设计：

- **复用连接**。保持一条 keep-alive 连接反复使用，报出来的就是单次请求/响应往返。
  新连接的第一发还要付 DNS + TCP + TLS 的开销，所以会被丢弃并重测一次。
- **不是 ICMP ping**。直接 `ping` Google 经常被限速或走不同路径，而且无法反映代理是否通畅。
  发 HTTP 请求测的是你实际使用时的延迟。
- **支持代理**。自动读取 Windows 系统代理（含 `no_proxy` 例外列表和代理认证），
  所以数字反映的是你真实访问 Google 的路径。
- **失效连接会重试**。服务器和代理会悄悄关闭闲置的长连接，失败时会在新连接上重试一次，
  而不是直接报红。

### 颜色阈值

| 颜色 | 延迟 |
| --- | --- |
| 绿 | < 150 ms |
| 黄 | < 350 ms |
| 橙 | < 700 ms |
| 红 | ≥ 700 ms，或请求失败 |

失败时会显示 `超时`、`DNS 失败`、`SSL 失败` 或 `连接失败`。

### 命令行

```powershell
# 只在控制台测一次，不开窗口（排查网络问题时很有用）
py GooglePingWidget.pyw --measure

# 换一个目标地址
py GooglePingWidget.pyw --measure --url=https://www.gstatic.com/generate_204
```

### 文件说明

| 文件 | 作用 |
| --- | --- |
| `GooglePingWidget.pyw` | 全部代码，单文件，只用标准库 |
| `启动延迟小组件.vbs` | 静默启动器（不闪控制台窗口） |

### 配置与日志

- 配置：`%APPDATA%\GooglePingWidget\config.json`
- 崩溃日志：`%APPDATA%\GooglePingWidget\error.log`

删掉配置文件即可恢复全部默认设置。

### 已知限制

- **仅支持 Windows**，因为用到了 `-transparentcolor`、注册表和 Win32 DPI 接口。
- 需要本机装有 Python 3.9+。想做成不依赖 Python 的独立 exe，可以用 PyInstaller 打包。
- 测的是到 Google 的延迟，**网络不通时会显示红色错误**，这是预期行为，不是程序 bug。
- 在 4K + 高缩放比环境下如需调整，可用 `Ctrl` + 滚轮微调。

### 环境

在 Windows 11 25H2（build 26200）上开发，Python 3.14，100% 与 150% 显示缩放均验证通过。

---

## English

A tiny always-on-top desktop widget that shows your live latency to Google — with a mini
history graph, latency-based coloring, and proxy awareness.

### Features

- **Live latency** to Google, refreshed every 1–30 s
- **History bars** — last 34 samples, oldest left, newest right
  - bar height = latency on a fixed 0–700 ms scale (dashed guide at 350 ms)
  - bar color = tier: green <150 · yellow <350 · orange <700 · red ≥700 ms
- **Auto color-coded** number, plus a rolling average
- **Public exit IP + location** — the IP Google sees plus its country/region/city, refreshed every 5 minutes through the system proxy (double-click to refresh)
- **Continuous online time** — how long the connection has been continuously up (`HH:MM:SS`, or days + time); ticks every second. Reconnecting within 5 minutes of a failed measurement keeps the timer running; staying offline for more than 5 minutes restarts it
- **Proxy aware** — follows Windows system proxy settings, including CONNECT tunnels
- **Resizable** — Small / Standard / Large / Extra-large presets, or `Ctrl` + scroll for
  smooth zoom (0.7×–2.0×). Remembered across restarts.
- **Frameless, rounded, always-on-top**, optional translucency and idle fade-out
- **Remembers** position, size, interval, and target
- **Start with Windows** toggle (writes `HKCU\...\Run`)

### Quick start

1. Install [Python 3.9+](https://www.python.org/downloads/) and tick **Add python.exe to PATH**
2. Double-click **`启动延迟小组件.vbs`** — it starts silently, with no console window

The widget appears in the top-right corner of your primary display.

### How latency is measured

The widget sends `GET https://www.google.com/generate_204` and times a single round trip.
That endpoint returns `204 No Content` with an empty body, so the number is close to pure
network latency.

- **Connection reuse.** One keep-alive connection is kept and reused, so the reported number
  is a single request/response round trip. The first request on a fresh connection also pays
  for DNS + TCP + TLS, so it is discarded and re-measured.
- **Not ICMP ping.** Plain `ping` to Google is frequently rate-limited or routed differently,
  and it does not reflect success over a proxy. An HTTP request measures what you actually use.
- **Proxy support.** Windows system proxy settings are read automatically (including the
  `no_proxy` bypass list and proxy auth), so the number reflects your real path to Google.
- **Stale connections are retried.** Servers and proxies silently drop idle keep-alive
  connections; a failed request is retried once on a fresh connection instead of showing red.

### Public exit IP and location

The bottom line shows the public IP that Google sees, followed by its location.

- **IP sources** (tried in order): `api.ipify.org`, `ifconfig.me`, `icanhazip.com`
- **Location sources** (tried in order): `api.vore.top` (returns Chinese names), then
  `freeipapi.com` (English, mapped to Chinese by a small built-in table for common places)

The location is looked up **for the IP we already have**, not by asking an echo service
"who am I". Proxies often route by domain, so a self-query endpoint can report a different
exit IP than the one reaching Google. Everything honors the Windows proxy settings and the
`no_proxy` list, runs on a background thread, and degrades gracefully: when the window is
narrow the city, then the region, are dropped so text is never clipped.

Toggle the line with **显示公网 IP** in the context menu. The continuous online time line below it can be toggled with **显示持续在线**.

### Command line

```powershell
py GooglePingWidget.pyw --measure
py GooglePingWidget.pyw --measure --url=https://www.gstatic.com/generate_204
```

### Configuration and logs

- Config: `%APPDATA%\GooglePingWidget\config.json`
- Crash log: `%APPDATA%\GooglePingWidget\error.log`

Delete the config file to reset everything to defaults.

### Limitations

- Windows only, because it relies on `-transparentcolor`, the registry, and Win32 DPI APIs.
- Requires Python 3.9+ on the machine. Use PyInstaller if you want a standalone `.exe`.

## License

[MIT](LICENSE)
