# -*- coding: utf-8 -*-
"""
Google Ping 桌面悬浮小组件

- 常驻置顶的小窗，持续测量到 Google 的网络延迟
- 左键拖动移动窗口，双击立即刷新，右键打开菜单
- 菜单里可以改刷新间隔、目标地址、显示曲线、置顶、半透明、开机自启、退出

测量方式：对 https://www.google.com/generate_204 发 HTTP 请求（保持长连接复用），
只算一次往返的耗时；会自动读取 Windows 系统代理设置（支持 http 代理的 CONNECT 隧道）。
"""

from __future__ import annotations

import base64
import ctypes
import http.client
import json
import math
import os
import queue
import re
import socket
import ssl
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from collections import deque
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener, getproxies

APP_NAME = "GooglePingWidget"
CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), APP_NAME)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
LOG_PATH = os.path.join(CONFIG_DIR, "error.log")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "GooglePingWidget"

DEFAULT_TARGET = "https://www.google.com/generate_204"
TARGET_PRESETS = [
    ("Google 搜索", "https://www.google.com/generate_204"),
    ("Google 静态资源", "https://www.gstatic.com/generate_204"),
    ("Google 香港", "https://www.google.com.hk/generate_204"),
]

# 公网出口 IP 查询：按顺序尝试，任何一个返回可解析的 IP 就停
IP_ENDPOINTS = [
    "https://api.ipify.org?format=json",
    "https://ifconfig.me/ip",
    "https://icanhazip.com",
]

SIZES = [
    ("小", 0.8),
    ("标准", 1.0),
    ("大", 1.25),
    ("特大", 1.5),
]
SIZE_MIN, SIZE_MAX = 0.7, 2.0

# 历史柱状图的固定刻度：满高 = 700 ms（红色档起点）。
# 只画一条 350 ms 基准虚线做参照，避免小窗里参考线太密。
GRAPH_FULL_MS = 700.0
GRAPH_GUIDE_MS = 350

# 掉线后在这个时间内重连成功，仍算持续在线
ONLINE_GRACE_SECONDS = 300.0

DEFAULT_CONFIG = {
    "url": DEFAULT_TARGET,
    "interval": 2.0,
    "size": 1.0,
    "show_graph": True,
    "show_ip": True,
    "show_online": True,
    "topmost": True,
    "translucent": True,
    "auto_dim": False,
    "x": None,
    "y": None,
}

# 配色
BG = "#161b22"
BG_EDGE = "#30363d"
MUTED = "#7d8590"
GRID = "#21262d"
KEY_COLOR = "#010101"  # 透明色键，用来做圆角

STATUS_COLORS = [
    (150, "#3fb950"),
    (350, "#d29922"),
    (700, "#f0883e"),
    (float("inf"), "#f85149"),
]
ERR_COLOR = "#f85149"
WAIT_COLOR = "#8b949e"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) GooglePingWidget/1.0"


# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #
def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k in DEFAULT_CONFIG:
                if k in data:
                    cfg[k] = data[k]
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg: dict) -> None:
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def set_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # 每显示器 DPI 感知
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def dpi_scale() -> float:
    """主显示器缩放比例（1.0 = 100%）。"""
    try:
        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        pt = POINT(0, 0)
        user32 = ctypes.windll.user32
        hmon = user32.MonitorFromPoint(pt, 1)  # MONITOR_DEFAULTTOPRIMARY
        dpi_x = ctypes.c_uint()
        dpi_y = ctypes.c_uint()
        if ctypes.windll.shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0:
            if dpi_x.value:
                return dpi_x.value / 96.0
    except Exception:
        pass
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem()
        if dpi:
            return dpi / 96.0
    except Exception:
        pass
    return 1.0


def clamp_size(value) -> float:
    try:
        factor = float(value)
    except (TypeError, ValueError):
        return 1.0
    return max(SIZE_MIN, min(factor, SIZE_MAX))


def virtual_screen() -> tuple[int, int, int, int]:
    """整个虚拟桌面的边界（含多显示器），返回 (left, top, right, bottom)。"""
    try:
        gsm = ctypes.windll.user32.GetSystemMetrics
        left, top = gsm(76), gsm(77)
        width, height = gsm(78), gsm(79)
        if width > 0 and height > 0:
            return left, top, left + width, top + height
    except Exception:
        pass
    return 0, 0, 1920, 1080


# --------------------------------------------------------------------------- #
# 开机自启
# --------------------------------------------------------------------------- #
def autostart_command() -> str:
    exe = sys.executable or "python.exe"
    if exe.lower().endswith("python.exe"):
        candidate = exe[: -len("python.exe")] + "pythonw.exe"
        if os.path.exists(candidate):
            exe = candidate
    return f'"{exe}" "{os.path.abspath(__file__)}"'


def is_autostart() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, RUN_VALUE)
        return str(value) == autostart_command()
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_VALUE)
            except OSError:
                pass


# --------------------------------------------------------------------------- #
# 延迟测量
# --------------------------------------------------------------------------- #
class LatencyPinger:
    def __init__(self, url: str = DEFAULT_TARGET, timeout: float = 6.0):
        self.timeout = timeout
        self._conn: http.client.HTTPConnection | None = None
        self._count = 0
        self._last_used = 0.0
        self.set_url(url)

    def set_url(self, url: str) -> None:
        if "://" not in url:
            url = "https://" + url
        parts = urlsplit(url)
        scheme = (parts.scheme or "https").lower()
        host = parts.hostname or "www.google.com"
        port = parts.port or (443 if scheme == "https" else 80)
        path = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
        self.scheme, self.host, self.port, self.path = scheme, host, port, path
        self.url = urlunsplit((scheme, parts.netloc or host, parts.path or "/", parts.query, ""))
        self.close()

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = None
        self._count = 0

    # ---- 代理 ----
    def _proxy(self):
        try:
            proxies = getproxies()
        except Exception:
            return None
        host = self.host.lower()
        bypass = (proxies.get("no_proxy") or proxies.get("no") or "")
        for pattern in re.split(r"[,;\s]+", bypass):
            pattern = pattern.strip().lstrip(".").lower()
            if pattern and (host == pattern or host.endswith("." + pattern)):
                return None
        value = proxies.get(self.scheme) or (proxies.get("http") if self.scheme == "https" else None)
        if not value:
            return None
        value = value.split(";")[0].strip()
        if "://" not in value:
            value = "http://" + value
        parts = urlsplit(value)
        if not parts.hostname:
            return None
        return parts.hostname, parts.port or 8080, parts.username, parts.password

    def _connect(self):
        ctx = ssl.create_default_context()
        proxy = self._proxy()

        if proxy and self.scheme == "https":
            phost, pport, puser, ppass = proxy
            headers = {}
            if puser:
                token = base64.b64encode(f"{puser}:{ppass or ''}".encode("utf-8")).decode("ascii")
                headers["Proxy-Authorization"] = "Basic " + token
            conn = http.client.HTTPSConnection(phost, pport, timeout=self.timeout, context=ctx)
            conn.set_tunnel(self.host, self.port, headers=headers or None)
            conn._gp_path = self.path  # 隧道内部使用普通路径
            return conn

        if self.scheme == "https":
            conn = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout, context=ctx)
            conn._gp_path = self.path
            return conn

        if proxy:  # 明文 HTTP 走代理时必须连代理、发完整 URL
            phost, pport, puser, ppass = proxy
            conn = http.client.HTTPConnection(phost, pport, timeout=self.timeout)
            if puser:
                token = base64.b64encode(f"{puser}:{ppass or ''}".encode("utf-8")).decode("ascii")
                conn._gp_proxy_auth = "Basic " + token
            conn._gp_path = self.url
            return conn

        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        conn._gp_path = self.path
        return conn

    def measure(self):
        """返回 (毫秒, HTTP 状态码, 是否新建连接)。失败会自动重试一次。"""
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                return self._measure_once()
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                self.close()
                if attempt == 0:
                    time.sleep(0.06)
        assert last_exc is not None
        raise last_exc

    def _measure_once(self):
        if self._conn is not None and time.monotonic() - self._last_used > 15:
            self.close()  # 闲置太久，连接多半已被对端关闭，直接用新连接
        fresh = self._conn is None
        conn = self._conn if self._conn is not None else self._connect()
        start = time.perf_counter()
        headers = {"User-Agent": UA, "Cache-Control": "no-cache", "Accept": "*/*"}
        if getattr(conn, "_gp_proxy_auth", None):
            headers["Proxy-Authorization"] = conn._gp_proxy_auth
        try:
            conn.request(
                "GET",
                getattr(conn, "_gp_path", self.path),
                headers=headers,
            )
            response = conn.getresponse()
            response.read()
            elapsed = (time.perf_counter() - start) * 1000.0
        except Exception:
            self.close()
            raise

        self._count += 1
        self._last_used = time.monotonic()
        if response.will_close or self._count >= 50:
            self.close()
        else:
            self._conn = conn
        return elapsed, response.status, fresh


def describe_error(exc: BaseException) -> str:
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "超时"
    if isinstance(exc, socket.gaierror):
        return "DNS 失败"
    if isinstance(exc, ssl.SSLError):
        return "SSL 失败"
    if isinstance(exc, ConnectionRefusedError):
        return "连接被拒"
    if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (10060, 10061):
        return "超时"
    return "连接失败"


# --------------------------------------------------------------------------- #
# 公网出口 IP + 归属地查询
# --------------------------------------------------------------------------- #
IP_PATTERN = re.compile(r"\b(?:\d{1,3}(?:\.\d{1,3}){3}|[0-9a-fA-F:]{6,})\b")
# freeipapi 之类返回英文国名，这里补一层常见映射
COUNTRY_ZH = {
    "United States": "美国", "China": "中国", "Japan": "日本", "Korea": "韩国",
    "South Korea": "韩国", "Taiwan": "中国台湾", "Hong Kong": "中国香港",
    "Singapore": "新加坡", "Germany": "德国", "France": "法国", "United Kingdom": "英国",
    "Canada": "加拿大", "Australia": "澳大利亚", "Netherlands": "荷兰", "Russia": "俄罗斯",
    "India": "印度", "Thailand": "泰国", "Malaysia": "马来西亚", "Vietnam": "越南",
}
# vore 只翻译了国家，省州和城市仍可能是英文，这里补齐常见的美/日/欧地区
REGION_ZH = {
    "Virginia": "弗吉尼亚州", "California": "加利福尼亚州", "Texas": "得克萨斯州",
    "New York": "纽约州", "Washington": "华盛顿州", "Florida": "佛罗里达州",
    "Illinois": "伊利诺伊州", "Oregon": "俄勒冈州", "Nevada": "内华达州",
    "Arizona": "亚利桑那州", "Massachusetts": "马萨诸塞州", "New Jersey": "新泽西州",
    "Pennsylvania": "宾夕法尼亚州", "Ohio": "俄亥俄州", "Michigan": "密歇根州",
    "Georgia": "佐治亚州", "Colorado": "科罗拉多州", "Utah": "犹他州",
    "North Carolina": "北卡罗来纳州", "South Carolina": "南卡罗来纳州",
    "Maryland": "马里兰州", "Minnesota": "明尼苏达州", "Missouri": "密苏里州",
    "Indiana": "印第安纳州", "Wisconsin": "威斯康星州", "Tennessee": "田纳西州",
    "Hong Kong": "香港", "Taiwan": "台湾", "Tokyo": "东京都", "Osaka": "大阪府",
    "Seoul": "首尔", "Singapore": "新加坡", "England": "英格兰", "Scotland": "苏格兰",
    "Ontario": "安大略省", "Quebec": "魁北克省", "British Columbia": "不列颠哥伦比亚省",
    "New South Wales": "新南威尔士州", "Victoria": "维多利亚州",
    "Queensland": "昆士兰州", "Bavaria": "巴伐利亚州", "Hesse": "黑森州",
    "Ile-de-France": "法兰西岛", "Noord-Holland": "北荷兰省",
}
CITY_ZH = {
    "Ashburn": "阿什本", "Sterling": "斯特灵", "Reston": "雷斯顿",
    "Mountain View": "山景城", "San Jose": "圣何塞", "Los Angeles": "洛杉矶",
    "San Francisco": "旧金山", "Seattle": "西雅图", "Chicago": "芝加哥",
    "Dallas": "达拉斯", "Houston": "休斯顿", "Miami": "迈阿密",
    "New York": "纽约", "Boston": "波士顿", "Atlanta": "亚特兰大",
    "Denver": "丹佛", "Phoenix": "凤凰城", "Portland": "波特兰",
    "Toronto": "多伦多", "Vancouver": "温哥华", "Montreal": "蒙特利尔",
    "London": "伦敦", "Frankfurt": "法兰克福", "Amsterdam": "阿姆斯特丹",
    "Paris": "巴黎", "Berlin": "柏林", "Tokyo": "东京", "Osaka": "大阪",
    "Seoul": "首尔", "Singapore": "新加坡", "Sydney": "悉尼", "Melbourne": "墨尔本",
}


def _open_json(url: str, proxies: dict, timeout: float, headers: dict | None = None):
    """按 no_proxy 规则给单个 URL 选好代理，GET 回来并解析成 JSON。"""
    host = urlsplit(url).hostname or ""
    proxy_map = _proxy_for(proxies, host) or {}
    merged = {"User-Agent": UA, "Cache-Control": "no-cache"}
    if headers:
        merged.update(headers)
    opener = build_opener(ProxyHandler(proxy_map), HTTPSHandler())
    request = Request(url, headers=merged)
    with opener.open(request, timeout=timeout) as response:
        return json.loads(response.read(8192).decode("utf-8", "replace"))


def _dedupe_place(parts) -> list[str]:
    """去掉空值和重复项，比如“美国 / 美国 / Virginia”只留一个美国。"""
    out: list[str] = []
    for part in parts:
        text = (part or "").strip()
        if not text or text in out:
            continue
        out.append(text)
    return out


def _localize_place(parts) -> list[str]:
    """把英文的国/省/市尽量换成中文，换不到就保留原文。"""
    mapping = (COUNTRY_ZH, REGION_ZH, CITY_ZH)
    out: list[str] = []
    for index, part in enumerate(_dedupe_place(parts)):
        table = mapping[index] if index < len(mapping) else {}
        out.append(table.get(part, part))
    return _dedupe_place(out)


def _lookup_geo_vore(ip: str, proxies: dict, timeout: float) -> str | None:
    """中文归属地：国家 / 省州 / 城市。"""
    data = _open_json(f"https://api.vore.top/api/IPdata?ip={quote(ip)}", proxies, timeout)
    if data.get("code") != 200:
        return None
    detail = data.get("detail") or {}
    parts = [detail.get("country"), detail.get("state"), detail.get("city")]
    return " ".join(_localize_place(parts))


def _lookup_geo_freeipapi(ip: str, proxies: dict, timeout: float) -> str | None:
    data = _open_json(f"https://freeipapi.com/api/json/{quote(ip)}", proxies, timeout)
    parts = [data.get("countryName"), data.get("regionName"), data.get("cityName")]
    return " ".join(_localize_place(parts))


# 归属地源按顺序尝试；都失败时只显示 IP，不影响主功能
GEO_LOOKUPS = (_lookup_geo_vore, _lookup_geo_freeipapi)


def _parse_ip(text: str) -> str | None:
    """从回显服务的响应里提取 IP：兼容 {"ip": "..."} 和纯文本两种格式。"""
    text = (text or "").strip()
    if not text:
        return None
    if text.startswith("{"):
        try:
            value = json.loads(text).get("ip")
            if value:
                return str(value).strip()
        except (ValueError, AttributeError):
            pass
    match = IP_PATTERN.search(text)
    return match.group(0) if match else None


def _proxy_for(proxies: dict, host: str) -> dict | None:
    """按 no_proxy 例外列表决定某个主机是否走代理，并补齐 https 条目。"""
    bypass = proxies.get("no_proxy") or proxies.get("no") or ""
    host = host.lower()
    for pattern in re.split(r"[,;\s]+", bypass):
        pattern = pattern.strip().lstrip(".").lower()
        if pattern and (host == pattern or host.endswith("." + pattern)):
            return None
    if "https" not in proxies and proxies.get("http"):
        proxies = dict(proxies, https=proxies["http"])
    return {k: v for k, v in proxies.items() if k in ("http", "https")}


def fetch_public_ip(timeout: float = 5.0) -> tuple[str, str | None]:
    """查询公网出口 IP 及其归属地，返回 (ip, 归属地或 None)。

    IP 走系统代理查询；归属地必须按拿到的 IP 反查，
    因为代理常按域名分流，自查询接口看到的出口可能和这里不是同一个。
    """
    try:
        proxies = getproxies()
    except Exception:  # noqa: BLE001
        proxies = {}

    ip: str | None = None
    last_exc: Exception | None = None
    for url in IP_ENDPOINTS:
        host = urlsplit(url).hostname or ""
        proxy_map = _proxy_for(proxies, host) or {}
        try:
            opener = build_opener(ProxyHandler(proxy_map), HTTPSHandler())
            request = Request(url, headers={"User-Agent": UA, "Cache-Control": "no-cache"})
            with opener.open(request, timeout=timeout) as response:
                body = response.read(4096).decode("utf-8", "replace")
            ip = _parse_ip(body)
            if ip:
                break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
    if not ip:
        if last_exc is not None:
            raise last_exc
        raise OSError("没有回显服务返回可用 IP")

    location: str | None = None
    for lookup in GEO_LOOKUPS:
        try:
            location = lookup(ip, proxies, timeout)
            if location:
                break
        except Exception:  # noqa: BLE001
            continue
    return ip, location


# --------------------------------------------------------------------------- #
# 后台测量线程
# --------------------------------------------------------------------------- #
class Monitor(threading.Thread):
    def __init__(self, app: "LatencyWidget"):
        super().__init__(daemon=True)
        self.app = app
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()

    def refresh(self) -> None:
        self.wake_event.set()

    def run(self) -> None:
        pinger = self.app.pinger
        while not self.stop_event.is_set():
            try:
                ms, status, fresh = pinger.measure()
                if fresh:  # 新建连接的那次包含握手，重新测一次才是纯 RTT
                    time.sleep(0.05)
                    ms, status, fresh = pinger.measure()
                self.app.result_queue.put(("ok", ms, status))
            except Exception as exc:  # noqa: BLE001
                self.app.result_queue.put(("err", exc))
            interval = max(0.5, float(self.app.cfg.get("interval") or 2.0))
            self.wake_event.wait(interval)
            self.wake_event.clear()


class IpMonitor(threading.Thread):
    """后台定期查询公网出口 IP，结果丢进同一个队列交给界面线程。"""

    def __init__(self, app: "LatencyWidget", interval: float = 300.0):
        super().__init__(daemon=True)
        self.app = app
        self.interval = interval
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()

    def refresh(self) -> None:
        self.wake_event.set()

    def run(self) -> None:
        while not self.stop_event.is_set():
            if self.app.cfg.get("show_ip", True):
                try:
                    ip, location = fetch_public_ip()
                    self.app.result_queue.put(("ip", ip, location))
                except Exception as exc:  # noqa: BLE001
                    self.app.result_queue.put(("ip_err", exc))
            self.wake_event.wait(self.interval)
            self.wake_event.clear()


# --------------------------------------------------------------------------- #
# 悬浮窗
# --------------------------------------------------------------------------- #
class LatencyWidget(tk.Tk):
    WIDTH = 152      # 标准尺寸下的逻辑宽度
    HEIGHT = 84      # 标准尺寸、带曲线时的逻辑高度
    HEIGHT_BARE = 50  # 不带曲线时的逻辑高度
    IP_LINE = 13     # 显示 IP 时额外增加的一行高度
    ONLINE_LINE = 13  # 显示持续在线时长时额外增加的一行高度
    HISTORY = 34

    def __init__(self, cfg: dict):
        super().__init__()
        self.cfg = cfg
        self.scale = dpi_scale()
        self.zoom = clamp_size(cfg.get("size", 1.0))
        self.pinger = LatencyPinger(cfg.get("url") or DEFAULT_TARGET)
        self.result_queue: queue.Queue = queue.Queue()
        self.history: deque[float | None] = deque(maxlen=self.HISTORY)
        self.last_ms: float | None = None
        self.last_error: str | None = None
        self.last_status: int | None = None
        self.public_ip: str | None = None
        self.ip_location: str | None = None
        self.ip_error: str | None = None
        self.online_since: float | None = None
        self.offline_since: float | None = None
        self.transparent = False
        self._hiding: float | None = None
        self._save_job = None
        self._closing = False

        self.title(APP_NAME)
        self.overrideredirect(True)
        self.configure(bg=BG)

        try:
            self.attributes("-topmost", bool(cfg.get("topmost", True)))
        except tk.TclError:
            pass
        try:
            self.attributes("-alpha", 0.93 if cfg.get("translucent", True) else 1.0)
        except tk.TclError:
            pass
        try:
            self.attributes("-transparentcolor", KEY_COLOR)
            self.transparent = True
        except tk.TclError:
            pass

        self._build_fonts()

        self.canvas = tk.Canvas(
            self,
            width=self.width_px(),
            height=self.height_px(),
            bd=0,
            highlightthickness=0,
            bg=KEY_COLOR if self.transparent else BG,
        )
        self.canvas.pack()

        self._drag_offset = None
        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Double-Button-1>", lambda _e: self._refresh_all())
        self.canvas.bind("<Button-3>", self._on_context_menu)
        self.canvas.bind("<Control-Button-1>", self._on_context_menu)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.bind("<MouseWheel>", self._on_wheel)

        self._place_window()
        self.render()

        self.bind("<Enter>", lambda _e: self._on_hover(True))
        self.bind("<Leave>", lambda _e: self._on_hover(False))
        self._start_hide_timer()

        self.monitor = Monitor(self)
        self.monitor.start()
        self.ip_monitor = IpMonitor(self)
        self.ip_monitor.start()
        self.after(120, self._poll)
        self.after(1000, self._online_tick)
        self.after(15000, self._keep_on_top)

    # ---- 尺寸 ----
    def px(self, value: float) -> int:
        """把“标准尺寸下的逻辑像素”换算成实际像素（含 DPI 与用户缩放）。"""
        return max(1, int(round(value * self.scale * self.zoom)))

    def height_px(self) -> int:
        base = self.HEIGHT if self.cfg.get("show_graph", True) else self.HEIGHT_BARE
        if self.cfg.get("show_ip", True):
            base += self.IP_LINE
        if self.cfg.get("show_online", True):
            base += self.ONLINE_LINE
        return self.px(base)

    def width_px(self) -> int:
        return self.px(self.WIDTH)

    def set_zoom(self, factor: float, persist: bool = True) -> None:
        factor = clamp_size(factor)
        if abs(factor - self.zoom) < 1e-4:
            return
        self.zoom = factor
        self.cfg["size"] = round(factor, 3)
        if persist:
            save_config(self.cfg)
        self._rebuild_fonts()
        self.canvas.configure(width=self.width_px(), height=self.height_px())
        self.render()

    def _build_fonts(self) -> None:
        self.f_value = tkfont.Font(family="Segoe UI", size=-self.px(19), weight="bold")
        self.f_unit = tkfont.Font(family="Segoe UI", size=-self.px(9))
        self.f_footer = tkfont.Font(family="Microsoft YaHei UI", size=-self.px(8))
        self.f_msg = tkfont.Font(family="Microsoft YaHei UI", size=-self.px(13))

    def _rebuild_fonts(self) -> None:
        # 复用字体对象，避免反复 new Font 泄漏 Tk 资源
        self.f_value.configure(size=-self.px(19))
        self.f_unit.configure(size=-self.px(9))
        self.f_footer.configure(size=-self.px(8))
        self.f_msg.configure(size=-self.px(13))

    def _on_wheel(self, event) -> None:
        if not (event.state & 0x0004):  # 只有按住 Ctrl 才缩放，否则让滚轮正常滚屏
            return
        step = 0.08 if event.delta > 0 else -0.08
        self.set_zoom(self.zoom + step, persist=False)
        if getattr(self, "size_var", None) is not None:
            self.size_var.set(round(self.zoom, 3))
        # 滚轮会连续触发，停顿后再写盘
        if getattr(self, "_save_job", None) is not None:
            self.after_cancel(self._save_job)
        self._save_job = self.after(600, self._save_after_wheel)

    def _save_after_wheel(self) -> None:
        self._save_job = None
        self.cfg["x"], self.cfg["y"] = self.winfo_x(), self.winfo_y()
        save_config(self.cfg)
        self.geometry(f"+{self._clamp(self.winfo_x())}+{self._clamp_y(self.winfo_y())}")

    # ---- 位置 ----
    def _place_window(self) -> None:
        x, y = self.cfg.get("x"), self.cfg.get("y")
        if x is None or y is None:
            # 默认贴主屏右上角
            x = self.winfo_screenwidth() - self.width_px() - self.px(28)
            y = self.px(56)
        self.geometry(f"+{self._clamp(x)}+{self._clamp_y(y)}")

    def _clamp(self, x) -> int:
        left, top, right, bottom = virtual_screen()
        return int(max(left, min(int(x), right - self.width_px() - self.px(4))))

    def _clamp_y(self, y) -> int:
        left, top, right, bottom = virtual_screen()
        return int(max(top, min(int(y), bottom - self.height_px() - self.px(4))))

    def _reset_position(self) -> None:
        self.cfg["x"] = None
        self.cfg["y"] = None
        save_config(self.cfg)
        self._place_window()

    def _set_size_preset(self, factor: float) -> None:
        self.set_zoom(factor)
        if getattr(self, "size_var", None) is not None:
            self.size_var.set(round(self.zoom, 3))
        # 缩放后窗口可能超出屏幕边缘，重新夹一下
        self.geometry(f"+{self._clamp(self.winfo_x())}+{self._clamp_y(self.winfo_y())}")

    # ---- 闲置自动淡出，鼠标移上去再显示 ----
    def _on_hover(self, inside: bool) -> None:
        if inside:
            if self._hiding is not None:
                self.after_cancel(self._hiding)
                self._hiding = None
            self._fade_in()
        else:
            self._start_hide_timer()

    def _start_hide_timer(self) -> None:
        if self._hiding is not None:
            self.after_cancel(self._hiding)
            self._hiding = None
        if not self.cfg.get("auto_dim", True):
            return
        self._hiding = self.after(4000, self._fade_out)

    def _mouse_inside(self) -> bool:
        try:
            px, py = self.winfo_pointerxy()
            return (
                self.winfo_x() <= px <= self.winfo_x() + self.winfo_width()
                and self.winfo_y() <= py <= self.winfo_y() + self.winfo_height()
            )
        except tk.TclError:
            return False

    def _fade_out(self) -> None:
        self._hiding = None
        if self._mouse_inside():
            self._start_hide_timer()
            return
        target = 0.28 if self.cfg.get("translucent", True) else 0.38
        try:
            current = float(self.attributes("-alpha"))
        except (tk.TclError, TypeError):
            current = 1.0
        step = 0.08
        if current - step <= target:
            self.attributes("-alpha", target)
            self._watch_hover()
            return
        try:
            self.attributes("-alpha", round(current - step, 3))
        except tk.TclError:
            return
        self._hiding = self.after(30, self._fade_out)

    def _watch_hover(self) -> None:
        self._hiding = self.after(400, self._hover_check)

    def _hover_check(self) -> None:
        self._hiding = None
        if self._mouse_inside():
            self._fade_in()
        else:
            self._watch_hover()

    def _fade_in(self) -> None:
        full = 0.93 if self.cfg.get("translucent", True) else 1.0
        try:
            current = float(self.attributes("-alpha"))
        except (tk.TclError, TypeError):
            current = full
        step = 0.12
        if current + step >= full:
            self.attributes("-alpha", full)
            self._hiding = self.after(1800, self._hover_exit_check)
            return
        try:
            self.attributes("-alpha", round(current + step, 3))
        except tk.TclError:
            return
        self._hiding = self.after(25, self._fade_in)

    def _hover_exit_check(self) -> None:
        self._hiding = None
        if self._mouse_inside():
            self._hiding = self.after(800, self._hover_exit_check)
        else:
            self._start_hide_timer()

    def _on_press(self, event) -> None:
        self._drag_offset = (event.x_root - self.winfo_x(), event.y_root - self.winfo_y())

    def _on_drag(self, event) -> None:
        if not self._drag_offset:
            return
        dx, dy = self._drag_offset
        self.geometry(f"+{event.x_root - dx}+{event.y_root - dy}")

    def _on_release(self, _event) -> None:
        self._drag_offset = None
        self.cfg["x"], self.cfg["y"] = self.winfo_x(), self.winfo_y()
        save_config(self.cfg)

    # ---- 菜单 ----
    def _build_menu(self) -> tk.Menu:
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="立即刷新", command=self._refresh_all)
        menu.add_separator()

        interval_menu = tk.Menu(menu, tearoff=0)
        self.interval_var = tk.DoubleVar(value=float(self.cfg.get("interval", 2.0)))
        for seconds in (1, 2, 3, 5, 10, 30):
            interval_menu.add_radiobutton(
                label=f"{seconds} 秒",
                value=float(seconds),
                variable=self.interval_var,
                command=lambda s=float(seconds): self._set_interval(s),
            )
        menu.add_cascade(label="刷新间隔", menu=interval_menu)

        target_menu = tk.Menu(menu, tearoff=0)
        for label, url in TARGET_PRESETS:
            target_menu.add_command(label=label, command=lambda u=url: self._set_target(u))
        target_menu.add_separator()
        target_menu.add_command(label=f"当前：{self.pinger.host}", state="disabled")
        target_menu.add_command(label="自定义…", command=self._ask_target)
        menu.add_cascade(label="目标地址", menu=target_menu)

        size_menu = tk.Menu(menu, tearoff=0)
        self.size_var = tk.DoubleVar(value=round(self.zoom, 3))
        for label, factor in SIZES:
            size_menu.add_radiobutton(
                label=label,
                value=float(factor),
                variable=self.size_var,
                command=lambda f=float(factor): self._set_size_preset(f),
            )
        size_menu.add_separator()
        size_menu.add_command(label="按住 Ctrl + 滚轮 也可缩放", state="disabled")
        menu.add_cascade(label="窗口大小", menu=size_menu)

        menu.add_separator()
        self.graph_var = tk.BooleanVar(value=bool(self.cfg.get("show_graph", True)))
        menu.add_checkbutton(label="显示曲线", variable=self.graph_var,
                             command=lambda: self._toggle_graph(self.graph_var.get()))
        self.show_ip_var = tk.BooleanVar(value=bool(self.cfg.get("show_ip", True)))
        menu.add_checkbutton(label="显示公网 IP", variable=self.show_ip_var,
                             command=lambda: self._toggle_ip(self.show_ip_var.get()))
        self.show_online_var = tk.BooleanVar(value=bool(self.cfg.get("show_online", True)))
        menu.add_checkbutton(label="显示持续在线", variable=self.show_online_var,
                             command=lambda: self._toggle_online(self.show_online_var.get()))
        self.topmost_var = tk.BooleanVar(value=bool(self.cfg.get("topmost", True)))
        menu.add_checkbutton(label="窗口置顶", variable=self.topmost_var,
                             command=lambda: self._toggle_topmost(self.topmost_var.get()))
        self.translucent_var = tk.BooleanVar(value=bool(self.cfg.get("translucent", True)))
        menu.add_checkbutton(label="半透明", variable=self.translucent_var,
                             command=lambda: self._toggle_translucent(self.translucent_var.get()))
        self.autodim_var = tk.BooleanVar(value=bool(self.cfg.get("auto_dim", False)))
        menu.add_checkbutton(label="闲置时淡出", variable=self.autodim_var,
                             command=lambda: self._toggle_auto_dim(self.autodim_var.get()))
        menu.add_separator()
        self.autostart_var = tk.BooleanVar(value=is_autostart())
        menu.add_checkbutton(label="开机自启", variable=self.autostart_var,
                             command=lambda: self._toggle_autostart(self.autostart_var.get()))
        menu.add_separator()
        menu.add_command(label="重置到右上角", command=self._reset_position)
        menu.add_separator()
        menu.add_command(label="退出", command=self._quit)
        return menu

    def _on_context_menu(self, event) -> None:
        if self._hiding is not None:
            self.after_cancel(self._hiding)
            self._hiding = None
        self._fade_in()
        self.menu = self._build_menu()
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def _set_interval(self, seconds: float) -> None:
        self.cfg["interval"] = float(seconds)
        save_config(self.cfg)
        if getattr(self, "interval_var", None) is not None:
            self.interval_var.set(float(seconds))
        self.monitor.refresh()
        self.render()

    def _set_target(self, url: str) -> None:
        self.pinger.set_url(url)
        self.cfg["url"] = self.pinger.url
        save_config(self.cfg)
        self.history.clear()
        self.last_ms = None
        self.last_error = None
        self.last_status = None
        self.online_since = None
        self.offline_since = None
        self.render()
        self.monitor.refresh()

    def _ask_target(self) -> None:
        from tkinter import simpledialog

        value = simpledialog.askstring(
            "目标地址",
            "要测延迟的 URL（建议用返回 204 的地址）：",
            initialvalue=self.cfg.get("url", DEFAULT_TARGET),
            parent=self,
        )
        if value and value.strip():
            self._set_target(value.strip())

    def _toggle_graph(self, value: bool | None = None) -> None:
        if value is None:
            value = not bool(self.cfg.get("show_graph", True))
        self.cfg["show_graph"] = bool(value)
        save_config(self.cfg)
        self.canvas.configure(height=self.height_px())
        self.geometry(f"+{self._clamp(self.winfo_x())}+{self._clamp_y(self.winfo_y())}")
        self.render()

    def _toggle_ip(self, value: bool | None = None) -> None:
        if value is None:
            value = not bool(self.cfg.get("show_ip", True))
        self.cfg["show_ip"] = bool(value)
        save_config(self.cfg)
        self.canvas.configure(height=self.height_px())
        self.geometry(f"+{self._clamp(self.winfo_x())}+{self._clamp_y(self.winfo_y())}")
        self.render()
        if self.cfg["show_ip"] and self.public_ip is None:
            self.ip_monitor.refresh()

    def _toggle_online(self, value: bool | None = None) -> None:
        if value is None:
            value = not bool(self.cfg.get("show_online", True))
        self.cfg["show_online"] = bool(value)
        save_config(self.cfg)
        self.canvas.configure(height=self.height_px())
        self.geometry(f"+{self._clamp(self.winfo_x())}+{self._clamp_y(self.winfo_y())}")
        self.render()

    def _refresh_all(self) -> None:
        self.monitor.refresh()
        self.ip_monitor.refresh()

    def _toggle_topmost(self, value: bool | None = None) -> None:
        if value is None:
            value = not bool(self.cfg.get("topmost", True))
        self.cfg["topmost"] = bool(value)
        save_config(self.cfg)
        try:
            self.attributes("-topmost", self.cfg["topmost"])
        except tk.TclError:
            pass

    def _toggle_translucent(self, value: bool | None = None) -> None:
        if value is None:
            value = not bool(self.cfg.get("translucent", True))
        self.cfg["translucent"] = bool(value)
        save_config(self.cfg)
        if not self.cfg.get("auto_dim", False):
            try:
                self.attributes("-alpha", 0.93 if self.cfg["translucent"] else 1.0)
            except tk.TclError:
                pass

    def _toggle_auto_dim(self, value: bool | None = None) -> None:
        if value is None:
            value = not bool(self.cfg.get("auto_dim", False))
        self.cfg["auto_dim"] = bool(value)
        save_config(self.cfg)
        if self.cfg["auto_dim"]:
            self._start_hide_timer()
        else:
            if self._hiding is not None:
                self.after_cancel(self._hiding)
                self._hiding = None
            try:
                self.attributes("-alpha", 0.93 if self.cfg.get("translucent", True) else 1.0)
            except tk.TclError:
                pass

    def _toggle_autostart(self, value: bool | None = None) -> None:
        from tkinter import messagebox

        desired = (not is_autostart()) if value is None else bool(value)
        try:
            set_autostart(desired)
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"设置开机自启失败：{exc}", parent=self)
            if getattr(self, "autostart_var", None) is not None:
                self.autostart_var.set(is_autostart())

    def _keep_on_top(self) -> None:
        if getattr(self, "_closing", False):
            return
        if self.cfg.get("topmost", True):
            try:
                self.attributes("-topmost", True)
            except tk.TclError:
                pass
        self.after(15000, self._keep_on_top)

    def _quit(self) -> None:
        self.cfg["x"], self.cfg["y"] = self.winfo_x(), self.winfo_y()
        save_config(self.cfg)
        self.monitor.stop_event.set()
        self.monitor.wake_event.set()
        if getattr(self, "ip_monitor", None) is not None:
            self.ip_monitor.stop_event.set()
            self.ip_monitor.wake_event.set()
        # 取消所有挂着的 after 定时器，避免销毁后回调报错
        if self._hiding is not None:
            try:
                self.after_cancel(self._hiding)
            except tk.TclError:
                pass
            self._hiding = None
        if self._save_job is not None:
            try:
                self.after_cancel(self._save_job)
            except tk.TclError:
                pass
            self._save_job = None
        self._closing = True
        self.destroy()

    # ---- 结果 ----
    def _poll(self) -> None:
        if getattr(self, "_closing", False):
            return
        try:
            while True:
                kind, *payload = self.result_queue.get_nowait()
                if kind == "ok":
                    ms, status = payload
                    self.last_ms = round(ms, 1)
                    self.last_status = status
                    self.last_error = None
                    now = time.monotonic()
                    if self.online_since is None:
                        self.online_since = now
                    elif (self.offline_since is not None
                          and now - self.offline_since > ONLINE_GRACE_SECONDS):
                        # 掉线超过 5 分钟，重新开始计算持续在线时长
                        self.online_since = now
                    self.offline_since = None
                    self.history.append(ms)
                elif kind == "ip":
                    self.public_ip = payload[0]
                    self.ip_location = payload[1] if len(payload) > 1 else None
                    self.ip_error = None
                elif kind == "ip_err":
                    self.ip_error = describe_error(payload[0])
                    self.public_ip = None
                    self.ip_location = None
                else:
                    self.last_error = describe_error(payload[0])
                    self.last_status = None
                    if self.online_since is not None and self.offline_since is None:
                        self.offline_since = time.monotonic()
                    self.history.append(None)
                self.render()
        except queue.Empty:
            pass
        self.after(150, self._poll)

    def _online_tick(self) -> None:
        if getattr(self, "_closing", False):
            return
        if (self.online_since is not None and self.offline_since is None
                and self.cfg.get("show_online", True)):
            self.render()
        self.after(1000, self._online_tick)

    @staticmethod
    def _format_duration(seconds: float) -> str:
        seconds = max(0, int(seconds))
        days, rem = divmod(seconds, 86400)
        hours, rem = divmod(rem, 3600)
        minutes, secs = divmod(rem, 60)
        if days:
            return f"{days}天 {hours:02d}:{minutes:02d}:{secs:02d}"
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"

    def _color(self) -> str:
        if self.last_error:
            return ERR_COLOR
        if self.last_ms is None:
            return WAIT_COLOR
        for limit, color in STATUS_COLORS:
            if self.last_ms < limit:
                return color
        return ERR_COLOR

    # ---- 绘制 ----
    def render(self) -> None:
        c = self.canvas
        c.delete("all")
        cw = self.width_px()
        ch = self.height_px()
        pad = self.px(10)
        color = self._color()

        if self.transparent:
            self._round_rect(1, 1, cw - 1, ch - 1, self.px(11), BG, BG_EDGE)
        else:
            c.create_rectangle(0, 0, cw, ch, fill=BG, outline=BG_EDGE)

        # 状态点
        dot_cx, dot_cy = pad + self.px(5), pad + self.px(11)
        r = self.px(4)
        c.create_oval(dot_cx - r, dot_cy - r, dot_cx + r, dot_cy + r, fill=color, outline="")

        # 主数值
        if self.last_error:
            value_text = self.last_error
            value_font = self.f_msg
            value_text_color = ERR_COLOR
        elif self.last_ms is None:
            value_text = "连接中"
            value_font = self.f_msg
            value_text_color = WAIT_COLOR
        else:
            ms = self.last_ms
            value_text = str(int(round(ms))) if ms < 1000 else f"{ms / 1000:.1f}"
            value_font = self.f_value
            value_text_color = color

        text_x = pad + self.px(14)
        text_y = pad - self.px(1)
        c.create_text(text_x, text_y, text=value_text, anchor="nw",
                      fill=value_text_color, font=value_font)

        if self.last_ms is not None and not self.last_error:
            unit = "ms" if self.last_ms < 1000 else "s"
            width = value_font.measure(value_text)
            c.create_text(text_x + width + self.px(4), text_y + self.px(9), text=unit,
                          anchor="nw", fill=MUTED, font=self.f_unit)

        # 右侧：均值
        valid = [s for s in self.history if s is not None]
        if valid and not self.last_error:
            avg = sum(valid) / len(valid)
            c.create_text(cw - pad, text_y + self.px(7), text=f"均 {avg:.0f}", anchor="ne",
                          fill=MUTED, font=self.f_unit)

        # 历史柱状图：最左最旧、最右最新，固定 0-700ms 刻度
        if self.cfg.get("show_graph", True):
            gx0, gx1 = pad, cw - pad
            gy = pad + self.px(27)
            gh = self.px(20)

            # 基线 + 350ms 参考虚线
            c.create_line(gx0, gy + gh, gx1, gy + gh, fill=BG_EDGE)
            guide_y = gy + gh - min(1.0, GRAPH_GUIDE_MS / GRAPH_FULL_MS) * gh
            c.create_line(gx0, guide_y, gx1, guide_y, fill=GRID, dash=(1, 3))

            samples = list(self.history)
            if samples:
                step = (gx1 - gx0) / self.HISTORY
                bar_w = max(1.0, step * 0.66)
                start = len(samples) - 1
                for index, sample in enumerate(samples):
                    x_center = gx1 - (start - index + 0.5) * step
                    if sample is None:  # 那次没测通
                        c.create_rectangle(x_center - bar_w / 2, gy + gh - self.px(3),
                                           x_center + bar_w / 2, gy + gh, fill=ERR_COLOR, outline="")
                        continue
                    ratio = min(1.0, sample / GRAPH_FULL_MS)
                    height = max(2.0, ratio * gh)
                    bar_color = next(col for limit, col in STATUS_COLORS if sample < limit)
                    c.create_rectangle(x_center - bar_w / 2, gy + gh - height,
                                       x_center + bar_w / 2, gy + gh, fill=bar_color, outline="")

        # 底部说明
        host = self.pinger.host
        if len(host) > 22:
            host = host[:21] + "…"
        if self.last_error:
            foot = f"{host} · {self.last_error}"
        elif self.last_status and not (200 <= self.last_status < 300):
            foot = f"{host} · HTTP {self.last_status}"
        else:
            interval = float(self.cfg.get("interval", 2.0))
            label = f"{interval:g}"
            foot = f"{host} · {label}s"
        show_ip = bool(self.cfg.get("show_ip", True))
        # 说明行位置按“不含 IP 行”的高度算，保证曲线、数字布局不变
        base_h = self.px(self.HEIGHT if self.cfg.get("show_graph", True) else self.HEIGHT_BARE)
        foot_y = base_h - pad - self.px(9)
        c.create_text(pad, foot_y, text=foot, anchor="nw", fill=MUTED,
                      font=self.f_footer)

        # 公网出口 IP + 归属地（放在说明行下方新增的那一行）
        line_y = foot_y
        if show_ip:
            line_y += self.px(self.IP_LINE)
            if self.public_ip:
                ip_text = self._compose_ip_line(cw - pad * 2)
                ip_color = MUTED
            elif self.ip_error:
                ip_text = self._fit_text(f"IP 获取失败 · {self.ip_error}",
                                         cw - pad * 2 - self.px(2), self.f_footer)
                ip_color = ERR_COLOR
            else:
                ip_text = "IP 查询中"
                ip_color = WAIT_COLOR
            c.create_text(pad, line_y, text=ip_text, anchor="nw",
                          fill=ip_color, font=self.f_footer)

        # 持续在线时长：从第一次成功测量开始计时；
        # 掉线 5 分钟内重连不归零，超过 5 分钟则重新计时
        if self.cfg.get("show_online", True):
            line_y += self.px(self.ONLINE_LINE)
            if self.online_since is not None and self.offline_since is None:
                elapsed = time.monotonic() - self.online_since
                online_text = f"持续在线 {self._format_duration(elapsed)}"
                online_color = MUTED
            elif self.last_error:
                online_text = "当前离线"
                online_color = ERR_COLOR
            else:
                online_text = "持续在线 --:--:--"
                online_color = WAIT_COLOR
            online_text = self._fit_text(online_text, cw - pad * 2 - self.px(2), self.f_footer)
            c.create_text(pad, line_y, text=online_text, anchor="nw",
                          fill=online_color, font=self.f_footer)

    def _compose_ip_line(self, max_width: int) -> str:
        """拼 IP + 归属地；窗口太窄时逐级放弃城市、省州，保证不裁字。"""
        # 留一点余量：font.measure 是浮点，实际绘制取整后会比它宽 1-2 px
        budget = max_width - self.px(2)
        ip = self.public_ip or ""
        place = (self.ip_location or "").split()
        for keep in range(len(place), -1, -1):
            suffix = " ".join(place[:keep])
            text = f"IP {ip} · {suffix}" if suffix else f"IP {ip}"
            if self.f_footer.measure(text) <= budget:
                return text
        # 连 IP 本身都放不下（超长 IPv6），退化成截断
        return self._fit_text(f"IP {ip}", budget, self.f_footer)

    def _fit_text(self, text: str, max_width: int, font) -> str:
        """超宽时从尾部截断并加省略号，避免文字被窗口边缘裁掉。"""
        if font.measure(text) <= max_width:
            return text
        ellipsis = "…"
        while text and font.measure(text + ellipsis) > max_width:
            text = text[:-1]
        return text + ellipsis

    def _round_rect(self, x1, y1, x2, y2, r, fill, outline) -> None:
        r = max(1, min(r, (x2 - x1) // 2, (y2 - y1) // 2))
        points = []
        centers = (
            (x2 - r, y1 + r, -90, 0),
            (x2 - r, y2 - r, 0, 90),
            (x1 + r, y2 - r, 90, 180),
            (x1 + r, y1 + r, 180, 270),
        )
        for cx, cy, start, end in centers:
            steps = 6
            for i in range(steps + 1):
                angle = math.radians(start + (end - start) * i / steps)
                points.extend((cx + r * math.cos(angle), cy + r * math.sin(angle)))
        self.canvas.create_polygon(points, fill=fill, outline=outline)


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def run_measure_once(url: str) -> int:
    pinger = LatencyPinger(url)
    print(f"目标: {pinger.url}")
    try:
        ms, status, _ = pinger.measure()
        ms2, status2, _ = pinger.measure()
        print(f"HTTP {status} / {status2}  →  首次 {ms:.1f} ms，第二发 {ms2:.1f} ms")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"失败: {type(exc).__name__}: {exc}")
        return 1


def main() -> int:
    set_dpi_awareness()
    cfg = load_config()

    target_override = None
    for arg in sys.argv[1:]:
        if arg.startswith("--url="):
            target_override = arg.split("=", 1)[1]
    if target_override:
        cfg["url"] = target_override

    if "--measure" in sys.argv:
        return run_measure_once(cfg["url"])

    app = LatencyWidget(cfg)
    if "--selftest" in sys.argv:
        app.after(4000, app._quit)
    app.mainloop()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001
        import traceback

        message = traceback.format_exc()
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(LOG_PATH, "a", encoding="utf-8") as log:
                log.write(time.strftime("%Y-%m-%d %H:%M:%S\n") + message + "\n")
        except OSError:
            pass
        try:
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(APP_NAME, message)
            root.destroy()
        except Exception:
            print(message, file=sys.stderr)
        sys.exit(1)
