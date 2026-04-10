# WRIT-FM API Server 深度解析

> 文件：`mac/api_server.py` · 492 行 · 端口 8001

---

## 一、架构定位

WRIT-FM 的 API Server 以 **守护线程（daemon thread）** 的形式内嵌在主流媒体进程（`stream_gapless.py`）中运行。它不是一个独立的服务进程，而是通过 **共享内存（shared mutable dict）** 与流媒体引擎实时同步状态：

```
┌─────────────────────────────────────────┐
│         stream_gapless.py (主进程)        │
│                                         │
│   _track_info = {}  ◄──────────────┐    │
│   _encoder_getter = lambda          │    │
│   _listener_fn = lambda             │    │
│                                     │    │
│   ┌─────────────────────────────┐   │    │
│   │  NowPlayingHandler (线程)    │───┘    │
│   │  port :8001                 │        │
│   └─────────────────────────────┘        │
└─────────────────────────────────────────┘
```

启动方式（无 FastAPI / Flask，纯 stdlib）：

```python
# api_server.py:467-491
def start_api_thread(track_info: dict, encoder_getter, listener_fn) -> threading.Thread:
    global _track_info, _encoder_getter, _listener_fn
    _track_info = track_info          # 直接引用主进程的字典，零拷贝同步
    _encoder_getter = encoder_getter  # 获取 ffmpeg 子进程句柄的 callable
    _listener_fn = listener_fn        # 实时拉取 Icecast 听众数

    def _serve():
        with ReusableTCPServer(("", PORT), NowPlayingHandler) as httpd:
            httpd.serve_forever()

    t = threading.Thread(target=_serve, daemon=True)  # daemon=True 随主进程退出
    t.start()
    return t
```

**亮点**：`allow_reuse_address = True`（`ReusableTCPServer`）解决了进程重启时的 `Address already in use` 问题，这在开发/调试场景中极为实用。

---

## 二、端点全览

| 方法 | 路径 | 功能 | Cache-Control |
|------|------|------|--------------|
| GET | `/` 或 `/now-playing` | 当前播放状态 | no-cache |
| GET | `/health` | 全组件健康检查 | — |
| GET | `/stats` | 运行统计 | — |
| GET | `/schedule` | 当前 + 未来节目表 | — |
| GET | `/history` | 播放历史（SQLite） | — |
| GET | `/messages` | 听众留言列表 | — |
| GET | `/discogs` | 专辑 Discogs 信息 | — |
| GET | `/qr` | Discogs 链接 QR 码（PNG） | public, max-age=60 |
| POST | `/message` | 提交听众留言（限速） | — |
| OPTIONS | `*` | CORS 预检 | — |

---

## 三、核心端点实现解析

### 3.1 `/now-playing` — 零延迟实时状态

```python
# api_server.py:301-305
def get_now_playing() -> dict:
    data = dict(_track_info)              # 浅拷贝，避免并发修改
    data["listeners"] = _listener_fn() if _listener_fn else 0
    return data
```

**响应结构**（音乐 track 场景）：

```json
{
  "track": "Miles Davis - Kind of Blue",
  "type": "music",
  "host": "liminal_operator",
  "show": "midnight_signal",
  "listeners": 42,
  "ai_generated": false
}
```

**响应结构**（AI 音乐 bumper 场景）：

```json
{
  "track": "ambient_bumper_20240109_023512",
  "type": "bumper",
  "ai_generated": true,
  "caption": "Brian Eno ambient, slow evolving organ tones",
  "model": "ACE-Step (music-gen.server)",
  "show": "deep_static"
}
```

**设计要点**：`type` 字段驱动前端差异化渲染逻辑 —— `"music"` 触发 Discogs 封面查询，`"bumper"` 展示 AI 生成元数据，`"talk"` 展示主持人信息。

---

### 3.2 `/health` — 多组件健康聚合

```python
# api_server.py:188-204
def get_health_status() -> dict:
    icecast_ok = check_url(ICECAST_STATUS_URL)        # HTTP 探活 Icecast
    encoder = _encoder_getter() if _encoder_getter else None
    streamer_ok = encoder is not None and encoder.poll() is None  # ffmpeg 子进程存活
    tunnel_ok = check_process("cloudflared")          # pgrep -f cloudflared
    return {
        "status": "healthy" if icecast_ok and streamer_ok and tunnel_ok else "degraded",
        "components": {
            "icecast":  {"status": "up" if icecast_ok else "down"},
            "streamer": {"status": "up" if streamer_ok else "down"},
            "tunnel":   {"status": "up" if tunnel_ok else "down"},
            "api":      {"status": "up"},
        },
        "uptime_seconds": int(time.time() - SERVER_START_TIME),
    }
```

**亮点**：三种探活手段并用：
- **HTTP 探活**：`urllib.request.urlopen` 验证 Icecast 状态页
- **进程句柄**：`subprocess.poll() is None` 验证 ffmpeg 编码器存活
- **`pgrep`**：通过系统调用验证 Cloudflare 隧道进程

---

### 3.3 `/schedule` — 时间感知调度解析

```python
# api_server.py:308-348
def get_schedule_info() -> dict:
    schedule = load_schedule(schedule_path)
    now = datetime.now()
    current = schedule.resolve(now)       # 解析当前节目

    upcoming = []
    for minutes_ahead in range(30, 241, 30):   # 未来4小时，每30分钟一个采样点
        future = now + timedelta(minutes=minutes_ahead)
        future_show = schedule.resolve(future)
        if not upcoming or upcoming[-1]["show_id"] != future_show.show_id:
            upcoming.append({...})        # 去重：只追加节目发生变化的时间点
```

**响应示例**：

```json
{
  "current": {
    "show_id": "midnight_signal",
    "name": "Midnight Signal",
    "host": "liminal_operator",
    "topic_focus": "philosophy",
    "segment_types": ["deep_dive", "story", "listener_mailbag"]
  },
  "upcoming": [
    {"show_id": "morning_static", "name": "Morning Static", "starts_around": "06:00"},
    {"show_id": "daytime_drift",  "name": "Daytime Drift",  "starts_around": "10:00"}
  ]
}
```

---

### 3.4 `/discogs` — 智能缓存的 API 代理

这是整个 API Server 中逻辑最复杂的端点，实现了三层判断 + 缓存：

```python
# api_server.py:358-450（简化）
def get_discogs_info() -> dict:
    now_playing = get_now_playing()
    track_type = now_playing.get("type")

    # ① AI bumper 不走 Discogs，直接返回生成元数据
    if track_type == "bumper" and now_playing.get("ai_generated"):
        return {"ai_generated": True, "caption": ..., "model": "ACE-Step"}

    # ② 功能开关检查
    if not DISCOGS_ENABLED or not DISCOGS_HAS_CREDS:
        return {"enabled": False, "message": "..."}

    # ③ 非音乐 track 跳过
    if track_type != "music":
        return {"enabled": True, "discogs": None, "reason": "Not a music track"}

    track_name = now_playing.get("track")

    # ④ 内存缓存命中（包括 None 值，避免重复查询"未找到"的 track）
    if track_name in _discogs_cache:
        cached = _discogs_cache[track_name]
        return {"discogs": cached, "qr_data_url": _qr_data_url_for(cached)}

    # ⑤ 仅在 track 切换时触发真实 API 请求
    if track_name != _discogs_last_track:
        _discogs_last_track = track_name
        result = search_discogs(track_name, vibe)
        _discogs_cache[track_name] = result_dict if result else None
        ...
```

**缓存策略**：
- Key：曲目名称字符串
- Value：Discogs 结果字典 **或 `None`**（显式缓存"未找到"状态，防止重复请求）
- 失效条件：进程重启（无持久化，轻量设计）

---

### 3.5 `POST /message` — 有状态限流

```python
# api_server.py:135-159
MESSAGE_COOLDOWN = 300  # 5分钟
last_message_times: dict[str, float] = {}   # IP -> 上次发送时间戳

def do_POST(self):
    client_ip = self.client_address[0]
    now = time.time()

    # 限流检查：基于 IP 的令牌桶（简化版）
    if client_ip in last_message_times:
        elapsed = now - last_message_times[client_ip]
        if elapsed < MESSAGE_COOLDOWN:
            wait_time = int(MESSAGE_COOLDOWN - elapsed)
            return self._send_error(429, f"Please wait {wait_time}s")

    # 消息校验
    message = data.get('message', '').strip()
    if not message or len(message) > 280:      # Twitter 风格长度限制
        return self._send_error(400, "Invalid message")

    save_message(message, client_ip)
    last_message_times[client_ip] = now
    self._send_json({"status": "received"})
```

**消息持久化**（`save_message`）：

```python
# api_server.py:255-281
def save_message(message: str, ip: str):
    MESSAGES_FILE.parent.mkdir(parents=True, exist_ok=True)
    messages = json.load(MESSAGES_FILE) if MESSAGES_FILE.exists() else []
    messages.append({
        "message": message,
        "ip": ip,                           # 存储 IP 用于管理，对外不暴露
        "timestamp": datetime.now().isoformat(),
        "read": False,
    })
    messages = messages[-100:]              # 滚动窗口，保留最近 100 条
    json.dump(messages, MESSAGES_FILE)
```

**GET /messages 的隐私处理**：

```python
# api_server.py:284-298
def get_messages(limit: int = 20) -> list[dict]:
    return [
        {"message": m["message"], "timestamp": m["timestamp"], "read": m.get("read", False)}
        for m in reversed(messages[-limit:])   # 返回时剥除 IP 字段
    ]
```

---

### 3.6 `/stats` — 无锁统计计数器

```python
# api_server.py:207-235
TRACKS_PLAYED = 0
TOTAL_LISTENERS_SERVED = 0
LAST_TRACK = None

def track_stats_update(data: dict):
    global TRACKS_PLAYED, TOTAL_LISTENERS_SERVED, LAST_TRACK
    current_track = data.get("track")
    if current_track and current_track != LAST_TRACK:   # 检测 track 切换
        TRACKS_PLAYED += 1
        LAST_TRACK = current_track
    listeners = data.get("listeners", 0)
    if listeners > 0:
        TOTAL_LISTENERS_SERVED += listeners
```

**注意**：这里使用 Python GIL 保证的单线程写操作特性，避免了显式加锁。在 CPython 中，整数赋值和引用赋值均为原子操作，这是一个符合 Python 运行时特性的轻量设计选择。

---

## 四、CORS 全域放开

```python
# api_server.py:72-82, 161-166
def _send_json(self, data, cache_control=None):
    self.send_header("Access-Control-Allow-Origin", "*")  # 允许任意来源

def do_OPTIONS(self):
    self.send_header("Access-Control-Allow-Origin", "*")
    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    self.send_header("Access-Control-Allow-Headers", "Content-Type")
```

这是面向公共嵌入场景（如网页小部件、OBS 浏览器源）的设计决策，允许任何前端直接消费 API。

---

## 五、关键设计模式总结

| 模式 | 体现 | 优势 |
|------|------|------|
| **零拷贝共享状态** | `_track_info` 直接引用主进程字典 | 无序列化开销，实时同步 |
| **Callable 注入** | `encoder_getter`、`listener_fn` 作为参数传入 | 解耦 API 层与流媒体层 |
| **显式 None 缓存** | Discogs `_discogs_cache[key] = None` | 防止对"未找到"曲目的重复 API 请求 |
| **GIL 原子性依赖** | 统计计数器无锁 | 轻量，适合单机低并发场景 |
| **守护线程模式** | `daemon=True` | 主进程退出时自动清理，无需显式关闭 |
| **地址复用** | `allow_reuse_address = True` | 快速重启不报 `Address in use` |
| **隐私分层** | 存储含 IP 的完整消息，对外只返回内容 | 管理需要 vs 用户隐私的平衡 |

---

## 六、潜在扩展点

若需将此 API 演进为生产级服务，可考虑以下方向：

1. **持久化统计**：将 `TRACKS_PLAYED` 等写入 SQLite，跨重启保留
2. **限流升级**：当前 in-memory dict 在多进程部署下失效，可引入 Redis
3. **流式 SSE 推送**：`/now-playing` 改为 Server-Sent Events，前端无需轮询
4. **Webhook 支持**：track 切换时主动推送，支持第三方集成
5. **认证层**：`/messages` 管理接口（标记已读、删除）需要 Bearer Token 保护
