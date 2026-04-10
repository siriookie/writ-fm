#!/usr/bin/env python3
"""
WRIT-FM Now Playing API

HTTP server that exposes current track info, schedule, history, and more.
Runs as a daemon thread inside the streamer process.
"""

import http.server
import json
import os
import socketserver
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

# Import play history
try:
    from play_history import get_history
    HISTORY_ENABLED = True
except ImportError:
    HISTORY_ENABLED = False

# Import Discogs lookup and QR generation
try:
    from discogs_lookup import search_discogs, DiscogsResult, HAS_CREDENTIALS as DISCOGS_HAS_CREDS
    DISCOGS_ENABLED = True
except ImportError:
    DISCOGS_ENABLED = False
    DISCOGS_HAS_CREDS = False

try:
    from qr_generator import generate_qr_png, generate_qr_data_url, HAS_QRCODE
    QR_ENABLED = HAS_QRCODE
except ImportError:
    QR_ENABLED = False

# Discogs lookup cache to avoid repeated lookups for the same track
_discogs_cache: dict[str, dict | None] = {}
_discogs_last_track: str | None = None

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MESSAGES_FILE = Path.home() / ".writ" / "messages.json"

# Rate limiting for messages
MESSAGE_COOLDOWN = 300  # 5 minutes between messages per IP
last_message_times: dict[str, float] = {}

PORT = int(os.environ.get("WRIT_NOW_PLAYING_PORT", "8001"))
ICECAST_STATUS_URL = os.environ.get(
    "ICECAST_STATUS_URL",
    "http://localhost:8000/status-json.xsl",
)

# Shared state — set by start_api_thread()
_track_info: dict = {}
_encoder_getter = None
_listener_fn = None

# Server start time for uptime tracking
SERVER_START_TIME = time.time()
TRACKS_PLAYED = 0
TOTAL_LISTENERS_SERVED = 0
LAST_TRACK = None


class NowPlayingHandler(http.server.BaseHTTPRequestHandler):
    # 这个 Handler 是整个内嵌 HTTP API 的请求分发核心。
    # 它继承自标准库 `BaseHTTPRequestHandler`，负责把不同路径映射到不同的数据读取函数。

    def _send_json(self, data, cache_control=None):
        # 返回一个标准 JSON 响应。
        self.send_response(200)
        # 指定响应内容类型。
        self.send_header("Content-Type", "application/json")
        # 允许任意来源跨域访问，方便网页小组件、前端页面、OBS 浏览器源等直接请求。
        self.send_header("Access-Control-Allow-Origin", "*")
        # 如果调用方传入了缓存策略，就附加 `Cache-Control`。
        if cache_control:
            self.send_header("Cache-Control", cache_control)
        # 发送响应头结束标记。
        self.end_headers()
        try:
            # 将 Python 对象序列化为 JSON 并写入响应体。
            self.wfile.write(json.dumps(data).encode())
        except BrokenPipeError:
            # 客户端提前断开时忽略，避免无意义错误日志。
            pass

    def do_GET(self):
        # 解析请求路径，并把末尾的 `/` 规范化掉。
        # 如果路径为空，则回退到根路径 `/`。
        path = urllib.parse.urlparse(self.path).path.rstrip("/") or "/"

        if path in ("/now-playing", "/"):
            # `/` 和 `/now-playing` 都返回当前播放状态。
            data = get_now_playing()
            # 顺便更新统计计数，例如 tracks_played。
            track_stats_update(data)
            # 对 now-playing 显式禁用缓存，保证前端拿到的是实时状态。
            self._send_json(data, "no-cache, no-store, must-revalidate")
        elif path == "/health":
            # 返回各组件健康状态。
            self._send_json(get_health_status())
        elif path == "/stats":
            # 返回 API 运行时统计信息。
            self._send_json(get_stats())
        elif path == "/schedule":
            # 返回当前节目和接下来几个节目的排期概览。
            self._send_json(get_schedule_info())
        elif path.startswith("/history"):
            # 返回播放历史信息。
            self._send_json(get_play_history())
        elif path == "/messages":
            # 返回最近听众留言。
            self._send_json(get_messages())
        elif path == "/discogs":
            # 返回当前音乐对应的 Discogs 元数据，或 AI bumper 元数据。
            self._send_json(get_discogs_info())
        elif path == "/qr":
            # 返回当前音乐 Discogs 链接的二维码 PNG。
            qr_bytes = get_qr_code()
            if qr_bytes:
                self.send_response(200)
                # 注意这里返回的是 PNG，而不是 JSON。
                self.send_header("Content-Type", "image/png")
                self.send_header("Access-Control-Allow-Origin", "*")
                # 二维码允许短时间缓存，减少重复生成压力。
                self.send_header("Cache-Control", "public, max-age=60")
                self.end_headers()
                try:
                    self.wfile.write(qr_bytes)
                except BrokenPipeError:
                    pass
            else:
                # 如果当前没有可用 Discogs 信息，就返回 404 JSON 错误。
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                try:
                    self.wfile.write(json.dumps({"error": "No Discogs info available"}).encode())
                except BrokenPipeError:
                    pass
        else:
            # 未知路径统一返回 404。
            self.send_response(404)
            self.end_headers()

    def _send_error(self, code, msg):
        # 统一的 JSON 错误响应助手。
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps({"error": msg}).encode())

    def do_POST(self):
        # 解析 POST 路径。
        path = urllib.parse.urlparse(self.path).path.rstrip("/")
        if path != "/message":
            # 当前只支持 `POST /message`。
            self.send_response(404)
            self.end_headers()
            return

        # 记录客户端 IP，用于做简单限流。
        client_ip = self.client_address[0]
        now = time.time()
        # 如果该 IP 距上次发消息未满冷却时间，则返回 429。
        if client_ip in last_message_times and now - last_message_times[client_ip] < MESSAGE_COOLDOWN:
            wait_time = int(MESSAGE_COOLDOWN - (now - last_message_times[client_ip]))
            return self._send_error(429, f"Please wait {wait_time}s")

        try:
            # 读取请求体长度。
            content_length = int(self.headers.get('Content-Length', 0))
            # 解析 JSON 请求体。
            data = json.loads(self.rfile.read(content_length).decode('utf-8'))
            # 取出 message 字段并做首尾空白清理。
            message = data.get('message', '').strip()
            # 空消息或过长消息都视为非法。
            if not message or len(message) > 280:
                return self._send_error(400, "Invalid message")

            # 保存留言。
            save_message(message, client_ip)
            # 更新该 IP 的最近发送时间。
            last_message_times[client_ip] = now
            # 返回成功状态。
            self._send_json({"status": "received"})
        except Exception as e:
            # 任意异常统一返回 500，并把错误文本放进 JSON。
            self._send_error(500, str(e))

    def do_OPTIONS(self):
        # 处理 CORS 预检请求。
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def log_message(self, format, *args):
        # 覆盖标准库默认日志输出，避免每个 HTTP 请求都刷终端。
        pass  # Suppress logging


def check_process(name: str) -> bool:
    """Check if process is running."""
    try:
        return subprocess.run(["pgrep", "-f", name], capture_output=True, timeout=5).returncode == 0
    except:
        return False


def check_url(url: str, timeout: int = 2) -> bool:
    """Check if URL responds."""
    try:
        return urllib.request.urlopen(url, timeout=timeout).status == 200
    except:
        return False


def get_health_status() -> dict:
    """Get comprehensive health status of all components."""
    icecast_ok = check_url(ICECAST_STATUS_URL)
    encoder = _encoder_getter() if _encoder_getter else None
    streamer_ok = encoder is not None and encoder.poll() is None
    tunnel_ok = check_process("cloudflared")
    return {
        "status": "healthy" if icecast_ok and streamer_ok and tunnel_ok else "degraded",
        "timestamp": datetime.now().isoformat(),
        "components": {
            "icecast": {"status": "up" if icecast_ok else "down"},
            "streamer": {"status": "up" if streamer_ok else "down"},
            "tunnel": {"status": "up" if tunnel_ok else "down"},
            "api": {"status": "up"},
        },
        "uptime_seconds": int(time.time() - SERVER_START_TIME),
    }


def get_stats() -> dict:
    """Get server statistics."""
    uptime = int(time.time() - SERVER_START_TIME)
    hours = uptime // 3600
    minutes = (uptime % 3600) // 60
    listeners = _listener_fn() if _listener_fn else 0

    return {
        "uptime": f"{hours}h {minutes}m",
        "uptime_seconds": uptime,
        "tracks_played": TRACKS_PLAYED,
        "total_listeners_served": TOTAL_LISTENERS_SERVED,
        "current_listeners": listeners,
        "api_started": datetime.fromtimestamp(SERVER_START_TIME).isoformat(),
    }


def track_stats_update(data: dict):
    """Update track statistics."""
    global TRACKS_PLAYED, TOTAL_LISTENERS_SERVED, LAST_TRACK

    current_track = data.get("track")
    if current_track and current_track != LAST_TRACK:
        TRACKS_PLAYED += 1
        LAST_TRACK = current_track

    listeners = data.get("listeners", 0)
    if listeners > 0:
        TOTAL_LISTENERS_SERVED += listeners


def get_play_history() -> dict:
    """Get play history from database."""
    if not HISTORY_ENABLED:
        return {"enabled": False, "message": "History tracking not available"}

    try:
        history = get_history()
        return {
            "enabled": True,
            "recent": history.get_recent_plays(50),
            "stats": history.get_stats(),
            "most_played": history.get_most_played(10),
        }
    except Exception as e:
        return {"enabled": True, "error": str(e)}


def save_message(message: str, ip: str):
    """Save a listener message to the queue."""
    MESSAGES_FILE.parent.mkdir(parents=True, exist_ok=True)

    # Load existing messages
    messages = []
    if MESSAGES_FILE.exists():
        try:
            with open(MESSAGES_FILE) as f:
                messages = json.load(f)
        except:
            messages = []

    # Add new message
    messages.append({
        "message": message,
        "ip": ip,
        "timestamp": datetime.now().isoformat(),
        "read": False,
    })

    # Keep only last 100 messages
    messages = messages[-100:]

    # Save
    with open(MESSAGES_FILE, "w") as f:
        json.dump(messages, f, indent=2)


def get_messages(limit: int = 20) -> list[dict]:
    """Get recent messages."""
    if not MESSAGES_FILE.exists():
        return []

    try:
        with open(MESSAGES_FILE) as f:
            messages = json.load(f)
        # Return newest first, hide IP
        return [
            {"message": m["message"], "timestamp": m["timestamp"], "read": m.get("read", False)}
            for m in reversed(messages[-limit:])
        ]
    except:
        return []


def get_now_playing() -> dict:
    """Read current track info from shared in-memory state."""
    data = dict(_track_info)
    data["listeners"] = _listener_fn() if _listener_fn else 0
    return data


def get_schedule_info() -> dict:
    """Get current and upcoming show schedule."""
    # 上面这段 docstring 的中文翻译：
    # 获取当前节目以及接下来几个节目的排期信息。

    try:
        # 在这里按需导入 `load_schedule`，避免模块顶层强依赖 `schedule.py`。
        from schedule import load_schedule
        # 约定排期文件位于项目根目录下的 `config/schedule.yaml`。
        schedule_path = PROJECT_ROOT / "config" / "schedule.yaml"
        # 读取并解析排期文件。
        schedule = load_schedule(schedule_path)
        # 以当前本地时间为基准计算“当前节目”和“接下来节目”。
        now = datetime.now()
        # 解析当前时刻命中的节目。
        current = schedule.resolve(now)

        # 计算接下来 4 小时内的节目变化。
        # 实现方式不是逐分钟扫描，而是每隔 30 分钟取一个采样点：
        # 30, 60, 90, ... , 240 分钟。
        # 这样可以用较低成本得到一个足够实用的 upcoming 列表。
        upcoming = []
        for minutes_ahead in range(30, 241, 30):
            from datetime import timedelta
            # 构造未来时间点。
            future = now + timedelta(minutes=minutes_ahead)
            try:
                # 解析该未来时间点命中的节目。
                future_show = schedule.resolve(future)
                # 只有在节目发生变化时才追加一条 upcoming。
                # 这样做的目的是去重：
                # 例如未来 30 分钟、60 分钟、90 分钟都还是同一个节目，
                # 列表里就只保留第一次出现的那一条。
                if not upcoming or upcoming[-1]["show_id"] != future_show.show_id:
                    upcoming.append({
                        # 节目 ID。
                        "show_id": future_show.show_id,
                        # 节目展示名称。
                        "name": future_show.name,
                        # 主持人 persona ID。
                        "host": future_show.host,
                        # 节目主题焦点。
                        "topic_focus": future_show.topic_focus,
                        # 这是一个近似起始时间，不一定是精确切换点。
                        # 它表示“在这个采样时刻左右，你会进入这个节目”。
                        "starts_around": future.strftime("%H:%M"),
                    })
            except Exception:
                # 某个未来时间点解析失败时，忽略该点，继续往后算。
                pass

        # 返回统一结构：
        # - `current`: 当前节目详情
        # - `upcoming`: 去重后的未来节目概览（最多取前 4 条）
        # - `timestamp`: 本次计算时的服务器时间
        return {
            "current": {
                "show_id": current.show_id,
                "name": current.name,
                "description": current.description,
                "host": current.host,
                "topic_focus": current.topic_focus,
                "segment_types": current.segment_types,
                "bumper_style": current.bumper_style,
            },
            "upcoming": upcoming[:4],
            "timestamp": now.isoformat(),
        }
    except Exception as e:
        # 如果加载排期或解析未来节目失败，返回错误信息而不是直接抛异常。
        return {"error": str(e)}


def _qr_data_url_for(discogs_data: dict | None) -> str | None:
    if not QR_ENABLED or not discogs_data or not discogs_data.get("url"):
        return None
    return generate_qr_data_url(discogs_data["url"])


def get_discogs_info() -> dict:
    """Get Discogs info for the currently playing track.

    Returns a dict with Discogs release info, or an error/status message.
    For AI-generated bumpers, returns the generation metadata instead.
    Caches results to avoid repeated API calls for the same track.
    """
    global _discogs_cache, _discogs_last_track

    # Get current track
    now_playing = get_now_playing()
    track_name = now_playing.get("track")
    track_type = now_playing.get("type")

    # AI-generated bumper: return generation metadata instead of Discogs
    if track_type == "bumper" and now_playing.get("ai_generated"):
        return {
            "enabled": True,
            "ai_generated": True,
            "track": track_name,
            "caption": now_playing.get("caption"),
            "model": "ACE-Step (music-gen.server)",
            "show": now_playing.get("show"),
        }

    if not DISCOGS_ENABLED:
        return {"enabled": False, "message": "Discogs lookup not available"}

    if not DISCOGS_HAS_CREDS:
        return {
            "enabled": False,
            "message": "Discogs API requires authentication",
            "setup": "Set DISCOGS_TOKEN env var. Get token at https://www.discogs.com/settings/developers"
        }

    vibe = now_playing.get("vibe")

    # Only look up music tracks, not segments or podcasts
    if not track_name or track_type != "music":
        return {"enabled": True, "track": track_name, "discogs": None, "reason": "Not a music track"}

    # Check cache
    if track_name in _discogs_cache:
        cached = _discogs_cache[track_name]
        if cached is None:
            return {"enabled": True, "track": track_name, "discogs": None, "reason": "Not found on Discogs"}
        return {
            "enabled": True,
            "track": track_name,
            "discogs": cached,
            "qr_data_url": _qr_data_url_for(cached),
        }

    # Perform lookup (only if track changed)
    if track_name != _discogs_last_track:
        _discogs_last_track = track_name
        result = search_discogs(track_name, vibe)

        if result:
            discogs_data = {
                "release_id": result.release_id,
                "title": result.title,
                "artist": result.artist,
                "year": result.year,
                "url": result.url,
                "thumb_url": result.thumb_url,
                "label": result.label,
                "format": result.format,
            }
            _discogs_cache[track_name] = discogs_data
            return {
                "enabled": True,
                "track": track_name,
                "discogs": discogs_data,
                "qr_data_url": _qr_data_url_for(discogs_data),
            }
        else:
            _discogs_cache[track_name] = None
            return {"enabled": True, "track": track_name, "discogs": None, "reason": "Not found on Discogs"}

    # Track hasn't changed, return cached or pending
    if track_name in _discogs_cache:
        cached = _discogs_cache[track_name]
        if cached is None:
            return {"enabled": True, "track": track_name, "discogs": None, "reason": "Not found on Discogs"}
        return {
            "enabled": True,
            "track": track_name,
            "discogs": cached,
            "qr_data_url": _qr_data_url_for(cached),
        }

    return {"enabled": True, "track": track_name, "discogs": None, "reason": "Lookup pending"}


def get_qr_code() -> bytes | None:
    """Get QR code PNG for the current track's Discogs page."""
    if not QR_ENABLED:
        return None
    discogs_data = get_discogs_info().get("discogs")
    if not discogs_data or not discogs_data.get("url"):
        return None
    return generate_qr_png(discogs_data["url"])


class ReusableTCPServer(socketserver.TCPServer):
    allow_reuse_address = True


def start_api_thread(track_info: dict, encoder_getter, listener_fn) -> threading.Thread:
    """Start the HTTP API server in a daemon thread.

    Args:
        track_info: Mutable dict shared with the streamer (mutated in-place).
        encoder_getter: Callable returning the current encoder subprocess.
        listener_fn: Callable returning the current listener count.
    """
    # 上面这段 docstring 的中文翻译：
    # 在一个守护线程中启动 HTTP API 服务。
    #
    # 参数说明：
    # - `track_info`：与 streamer 共享的可变字典；streamer 会原地更新它，API 直接读取。
    # - `encoder_getter`：一个可调用对象，用于返回当前 ffmpeg 编码器子进程。
    # - `listener_fn`：一个可调用对象，用于返回当前 listener 数。

    # 这里把调用方传进来的共享对象 / 回调函数绑定到模块级全局变量。
    # 设计意图：
    # - `NowPlayingHandler` 是由 `http.server` 框架实例化的，不能方便地直接携带外部上下文。
    # - 因此这里选择通过模块级共享状态，把 streamer 的运行时信息“注入”给 API 层。
    global _track_info, _encoder_getter, _listener_fn, SERVER_START_TIME
    # 保存当前播放信息字典的引用。
    # 注意这里不是拷贝，而是直接共享引用，所以 streamer 一更新，API 就能读到最新值。
    _track_info = track_info
    # 保存“获取当前编码器进程”的函数。
    _encoder_getter = encoder_getter
    # 保存“获取 listener 数”的函数。
    _listener_fn = listener_fn
    # 重置 API 启动时间，用于 `/stats` 和 `/health` 里的 uptime 计算。
    SERVER_START_TIME = time.time()

    def _serve():
        # 线程真正执行的服务函数。
        try:
            # 绑定到 `PORT` 端口，并使用 `NowPlayingHandler` 处理请求。
            with ReusableTCPServer(("", PORT), NowPlayingHandler) as httpd:
                # 持续阻塞式处理请求，直到进程退出或服务异常。
                httpd.serve_forever()
        except OSError as e:
            # 如果端口占用或绑定失败，记日志。
            from stream_gapless import log
            log(f"API server failed to start: {e}")

    # 创建守护线程。
    # `daemon=True` 的意思是：主进程退出时，这个线程会随之结束，不要求显式 join。
    t = threading.Thread(target=_serve, daemon=True)
    # 启动线程，让 API 服务在后台开始监听。
    t.start()
    # 返回线程对象，方便调用方在需要时保留引用或做状态观察。
    return t
