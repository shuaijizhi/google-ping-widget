# Google Ping Widget

A tiny always-on-top desktop widget that shows your live latency to Google — with a mini history graph, latency-based coloring, and proxy awareness.

Windows · Python 3.9+ · standard library only · no dependencies

![preview](docs/preview.png)

## Features

- **Live latency** to Google, refreshed every 1–30 s
- **History bars** — last 34 samples, oldest on the left, newest on the right
  - bar height = latency on a fixed 0–700 ms scale (dashed guide line at 350 ms)
  - bar color = latency tier: green <150 · yellow <350 · orange <700 · red ≥700 ms
- **Auto color-coded** big number, plus a rolling average on the right
- **Proxy aware** — follows Windows system proxy settings, including HTTP CONNECT tunnels
- **Resizable** — Small / Standard / Large / Extra-large presets, or hold `Ctrl` and scroll for smooth zoom (0.7×–2.0×). Remembered across restarts.
- **Frameless, rounded, always-on-top**, optional translucency and idle fade-out
- **Remembers** position, size, interval, and target across restarts
- **Start with Windows** toggle (writes `HKCU\...\Run`)

## Quick start

1. Install [Python 3.9+](https://www.python.org/downloads/) and tick **Add python.exe to PATH**.
2. Double-click **`启动延迟小组件.vbs`** — it starts silently, with no console window.

The widget appears in the top-right corner of your primary display.

### Controls

| Action | Result |
| --- | --- |
| Left-drag | Move the widget (position is saved) |
| Double-click | Measure right now |
| Right-click | Open the menu |
| `Ctrl` + scroll wheel | Zoom in/out |

### Menu

- **Refresh interval** — 1 / 2 / 3 / 5 / 10 / 30 seconds
- **Target** — Google Search / Google static / Google Hong Kong / custom URL
- **Window size** — Small / Standard / Large / Extra-large
- **Show graph** — toggle the history bars
- **Always on top**, **Translucent**, **Fade when idle**
- **Start with Windows**
- **Reset position**, **Quit**

## How latency is measured

The widget sends `GET https://www.google.com/generate_204` and times a single round trip.
That endpoint returns `204 No Content` with an empty body, so nothing is downloaded and the
number is close to pure network latency.

Details that matter:

- **Connection reuse.** One keep-alive connection is kept and reused, so the reported number
  is a single request/response round trip. The very first request on a fresh connection also
  pays for DNS + TCP + TLS, so it is discarded and re-measured.
- **Not ICMP ping.** Plain `ping` to Google is frequently rate-limited or routed differently,
  and it does not reflect success over a proxy. An HTTP request measures what you actually use.
- **Proxy support.** Windows system proxy settings are read automatically (including the
  `no_proxy` bypass list and proxy auth), so the number reflects your real path to Google.
- **Stale connections are retried.** Servers and proxies silently drop idle keep-alive
  connections; a failed request is retried once on a fresh connection instead of showing red.

### Color thresholds

| Color | Latency |
| --- | --- |
| Green | < 150 ms |
| Yellow | < 350 ms |
| Orange | < 700 ms |
| Red | ≥ 700 ms, or the request failed |

Failures are reported as `超时` (timeout), `DNS 失败` (DNS failure), `SSL 失败` (TLS failure),
or `连接失败` (connection failure).

## Command line

```powershell
# Measure once in the console, without opening a window (useful for debugging)
py GooglePingWidget.pyw --measure

# Measure against a different URL
py GooglePingWidget.pyw --measure --url=https://www.gstatic.com/generate_204
```

## Files

| File | Purpose |
| --- | --- |
| `GooglePingWidget.pyw` | The whole application, single file, stdlib only |
| `启动延迟小组件.vbs` | Silent launcher (no console flash) |

## Configuration and logs

- Config: `%APPDATA%\GooglePingWidget\config.json`
- Crash log: `%APPDATA%\GooglePingWidget\error.log`

Delete the config file to reset everything to defaults.

## Notes

- Windows only, because it relies on `-transparentcolor`, the registry, and Win32 DPI APIs.
- The `.pyw` extension is what makes Python start without a console window.
- Tested on Windows 11 25H2 (build 26200) with Python 3.14.

---

## 中文说明

一个常驻置顶的桌面小组件，实时显示到 Google 的网络延迟，带迷你历史曲线。

**启动**：双击 `启动延迟小组件.vbs`（不会闪黑窗口）。需要先装 Python 3.9+。

**操作**：左键拖动移动 · 双击立即测一次 · 右键打开菜单 · `Ctrl` + 滚轮缩放。

**竖着的柱状条**：最近 34 次测量结果，最左最旧、最右最新。柱高代表那一次的延迟
（固定 0–700 ms 刻度，虚线是 350 ms 基准），颜色代表档位：绿 <150 / 黄 <350 /
橙 <700 / 红 ≥700 ms。高度有时长有时短，就是网络延迟在波动。

**窗口大小**：右键 → 窗口大小，可选 小 / 标准 / 大 / 特大；也能 `Ctrl` + 滚轮平滑缩放。

**测的是什么**：对 `https://www.google.com/generate_204` 发 HTTP GET，复用长连接，
只计一次往返。不是 ICMP ping，会跟随 Windows 系统代理，所以反映的是你实际访问 Google 的延迟。

配置在 `%APPDATA%\GooglePingWidget\config.json`，删掉即可恢复默认。

## License

[MIT](LICENSE)
