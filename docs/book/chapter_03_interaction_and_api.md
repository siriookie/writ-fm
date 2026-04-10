# WRIT-FM 从入门到精通

## 第三章：听众不是旁观者——互动系统、API 服务与实时控制

> "Messages from the frequency — your transmissions received."
> —— WRIT-FM 听众留言提示语

---

### 前言：本章要解决的问题

前两章建立了系统的骨架（第一章）和内容生成引擎（第二章）。一个完整的电台还缺一个关键环节：**双向通信**。

听众不只是被动接收者——他们可以发送留言，留言会被 AI 主持人在节目中读出并回应。这条从"HTTP POST"到"电波播出"的链路，横跨三个子系统：

1. **API Server**：接收请求、执行限速、持久化留言
2. **Listener Response Generator**：将留言转化为可播出的音频段落
3. **Stream Engine**：将生成的音频段优先插队播出

除此之外，本章还覆盖：
- **无框架 HTTP 服务器**：Python 标准库 `http.server` 如何胜任生产环境
- **Discogs API 集成**：为 AI 电台注入真实唱片数据库的可信度
- **`command.txt` 消息总线**：极简的实时控制通道

---

## 3.1 API 服务器：无框架的设计哲学

### 3.1.1 为什么不用 FastAPI / Flask？

WRIT-FM 的 API Server 没有使用任何 Web 框架，只用了 Python 标准库的 `http.server`。这是一个有意识的决策，值得先理解它的逻辑。

```python
# api_server.py:9-10
import http.server
import socketserver
```

这个项目的 API 只有 8 个端点，全部是只读的（除了 `/message`），没有 ORM、没有中间件、没有路由注册。引入 FastAPI 意味着：

- 额外的依赖链（Starlette, Uvicorn, Pydantic...）
- 异步运行时（`async/await`）带来的复杂性
- 对于如此简单的接口，完全是 **杀鸡用牛刀**

`http.server.BaseHTTPRequestHandler` 足够完成这个任务，而且它的工作原理完全透明，没有任何"框架魔法"。

### 3.1.2 Handler 类结构

```python
# api_server.py:71-169
class NowPlayingHandler(http.server.BaseHTTPRequestHandler):

    def _send_json(self, data, cache_control=None):
        """统一的 JSON 响应方法，含 CORS 头。"""
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")    # 允许所有跨域请求
        if cache_control:
            self.send_header("Cache-Control", cache_control)
        self.end_headers()
        try:
            self.wfile.write(json.dumps(data).encode())
        except BrokenPipeError:
            pass  # 客户端已断开，静默忽略

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path.rstrip("/") or "/"

        if path in ("/now-playing", "/"):
            data = get_now_playing()
            track_stats_update(data)
            self._send_json(data, "no-cache, no-store, must-revalidate")  # 禁止缓存
        elif path == "/health":
            self._send_json(get_health_status())
        elif path == "/stats":
            self._send_json(get_stats())
        elif path == "/schedule":
            self._send_json(get_schedule_info())
        elif path.startswith("/history"):
            self._send_json(get_play_history())
        elif path == "/messages":
            self._send_json(get_messages())
        elif path == "/discogs":
            self._send_json(get_discogs_info())
        elif path == "/qr":
            # QR 码是二进制 PNG，单独处理
            qr_bytes = get_qr_code()
            if qr_bytes:
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "public, max-age=60")  # QR 可缓存1分钟
                self.end_headers()
                try:
                    self.wfile.write(qr_bytes)
                except BrokenPipeError:
                    pass
            else:
                self.send_response(404)
                ...
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass  # 屏蔽默认的请求日志（避免污染流媒体日志）
```

**几个设计细节**：

- `BrokenPipeError` 被静默捕获：客户端（浏览器、curl）在收到响应头后立即断开连接是正常行为，不应报错
- `/now-playing` 使用 `no-cache, no-store, must-revalidate`：这个端点每秒都可能变化，必须禁止任何层面的缓存
- `/qr` 使用 `public, max-age=60`：QR 码对应的 Discogs URL 至少 1 分钟内不会变，可以让浏览器缓存
- `log_message` 被覆盖为空操作：Python 的 `BaseHTTPRequestHandler` 默认会打印每一条请求日志，这会淹没流媒体引擎的结构化日志

### 3.1.3 OPTIONS 预检请求处理

```python
# api_server.py:161-166
def do_OPTIONS(self):
    """处理 CORS 预检请求。"""
    self.send_response(200)
    self.send_header("Access-Control-Allow-Origin", "*")
    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    self.send_header("Access-Control-Allow-Headers", "Content-Type")
    self.end_headers()
```

浏览器发送 `POST /message` 前，会先发一个 OPTIONS 预检请求确认跨域许可。不处理 OPTIONS 会导致所有来自前端页面的留言提交失败。这三行 CORS 头覆盖了最常见的使用场景。

### 3.1.4 可复用 TCP Server

```python
# api_server.py:463-464
class ReusableTCPServer(socketserver.TCPServer):
    allow_reuse_address = True
```

`allow_reuse_address = True` 设置了 `SO_REUSEADDR` socket 选项。没有它，进程重启时（如 Ctrl+C 后立即重启）会因为端口处于 `TIME_WAIT` 状态而报 `Address already in use` 错误，需要等待约 60 秒。这一行彻底解决了这个问题。

### 3.1.5 守护线程启动

```python
# api_server.py:467-491
def start_api_thread(track_info: dict, encoder_getter, listener_fn) -> threading.Thread:
    global _track_info, _encoder_getter, _listener_fn, SERVER_START_TIME
    _track_info = track_info         # 接收共享字典引用
    _encoder_getter = encoder_getter # 接收 encoder 进程 getter（Callable）
    _listener_fn = listener_fn       # 接收监听者计数 getter（Callable）
    SERVER_START_TIME = time.time()

    def _serve():
        try:
            with ReusableTCPServer(("", PORT), NowPlayingHandler) as httpd:
                httpd.serve_forever()
        except OSError as e:
            from stream_gapless import log
            log(f"API server failed to start: {e}")

    t = threading.Thread(target=_serve, daemon=True)  # daemon=True：主进程退出时自动终止
    t.start()
    return t
```

`daemon=True` 是关键。守护线程的生命周期与主线程绑定——当流媒体引擎（主线程）退出时，API 服务器线程自动终止，无需显式清理。如果不设置，Python 进程会一直等待所有非守护线程结束，导致 Ctrl+C 无法干净退出。

---

## 3.2 端点剖析

### 3.2.1 `/now-playing`：系统状态中枢

```python
# api_server.py:301-305
def get_now_playing() -> dict:
    data = dict(_track_info)  # 浅拷贝，防止并发修改期间数据不一致
    data["listeners"] = _listener_fn() if _listener_fn else 0
    return data
```

`_track_info` 是从 `stream_gapless.py` 传入的共享字典（第一章 1.9 节详解过），这里 `dict(...)` 浅拷贝是为了防止调用者遍历字典时主线程恰好在修改它。

典型响应示例：

```json
{
  "track": "Deep Dive",
  "type": "talk",
  "host": "liminal_operator",
  "segment_type": "deep_dive",
  "show_id": "midnight_signal",
  "show": "Midnight Signal",
  "timestamp": "2026-04-10T03:17:42.381Z",
  "listeners": 12
}
```

### 3.2.2 `/health`：四组件健康检查

```python
# api_server.py:188-204
def get_health_status() -> dict:
    icecast_ok  = check_url(ICECAST_STATUS_URL)          # HTTP 请求 Icecast 状态页
    encoder     = _encoder_getter() if _encoder_getter else None
    streamer_ok = encoder is not None and encoder.poll() is None  # poll()=None 表示进程还活着
    tunnel_ok   = check_process("cloudflared")            # pgrep 检查进程是否存在
    return {
        "status": "healthy" if icecast_ok and streamer_ok and tunnel_ok else "degraded",
        "timestamp": datetime.now().isoformat(),
        "components": {
            "icecast":  {"status": "up" if icecast_ok  else "down"},
            "streamer": {"status": "up" if streamer_ok else "down"},
            "tunnel":   {"status": "up" if tunnel_ok   else "down"},
            "api":      {"status": "up"},  # 如果能响应这个请求，api 必然是 up
        },
        "uptime_seconds": int(time.time() - SERVER_START_TIME),
    }
```

`check_process` 用 `pgrep` 检测进程：

```python
# api_server.py:172-177
def check_process(name: str) -> bool:
    try:
        return subprocess.run(
            ["pgrep", "-f", name],
            capture_output=True, timeout=5
        ).returncode == 0
    except:
        return False
```

`pgrep -f` 在完整命令行中搜索匹配字符串（而非仅进程名），对 `cloudflared` 这类 Go 程序很可靠。返回码 0 = 找到进程，非 0 = 未找到。

健康检查的设计原则：**快速失败、绝不阻塞**。每个检查都有超时（`check_url` 超时 2 秒，`check_process` 超时 5 秒），总计最坏情况 7 秒——对监控端点来说可以接受。

### 3.2.3 `/schedule`：带预测的排期信息

```python
# api_server.py:308-349
def get_schedule_info() -> dict:
    schedule = load_schedule(schedule_path)
    now = datetime.now()
    current = schedule.resolve(now)

    # 向前探测 4 小时，每 30 分钟采样一次
    upcoming = []
    for minutes_ahead in range(30, 241, 30):
        from datetime import timedelta
        future = now + timedelta(minutes=minutes_ahead)
        try:
            future_show = schedule.resolve(future)
            # 去重：只记录节目变化的时刻
            if not upcoming or upcoming[-1]["show_id"] != future_show.show_id:
                upcoming.append({
                    "show_id": future_show.show_id,
                    "name": future_show.name,
                    "host": future_show.host,
                    "starts_around": future.strftime("%H:%M"),
                })
        except Exception:
            pass

    return {
        "current": {...},
        "upcoming": upcoming[:4],
        "timestamp": now.isoformat(),
    }
```

预测逻辑的巧妙之处在于**去重**：`if not upcoming or upcoming[-1]["show_id"] != future_show.show_id`。每隔 30 分钟采样一次，但只在节目发生切换时才记录，避免同一节目在 4 小时内被列出多次。最终返回最多 4 个即将播出的节目变更事件，而不是 8 个采样点。

---

## 3.3 留言系统：从 HTTP 到电波的全链路

这是本章最核心的部分。我们将完整追踪一条听众留言从 `POST /message` 到电台播出的全过程。

### 3.3.1 第一关：限速（Rate Limiting）

```python
# api_server.py:49-51
MESSAGE_COOLDOWN = 300           # 5 分钟间隔
last_message_times: dict[str, float] = {}  # IP → 上次发送时间戳
```

```python
# api_server.py:135-159（do_POST）
def do_POST(self):
    path = urllib.parse.urlparse(self.path).path.rstrip("/")
    if path != "/message":
        self.send_response(404)
        self.end_headers()
        return

    client_ip = self.client_address[0]   # 获取客户端 IP
    now = time.time()

    # 限速检查
    if client_ip in last_message_times and \
       now - last_message_times[client_ip] < MESSAGE_COOLDOWN:
        wait_time = int(MESSAGE_COOLDOWN - (now - last_message_times[client_ip]))
        return self._send_error(429, f"Please wait {wait_time}s")

    # 解析请求体
    try:
        content_length = int(self.headers.get('Content-Length', 0))
        data = json.loads(self.rfile.read(content_length).decode('utf-8'))
        message = data.get('message', '').strip()

        # 内容校验
        if not message or len(message) > 280:
            return self._send_error(400, "Invalid message")

        save_message(message, client_ip)
        last_message_times[client_ip] = now   # 记录发送时间
        self._send_json({"status": "received"})
    except Exception as e:
        self._send_error(500, str(e))
```

**这个限速实现的分析**：

| 特性 | 实现方式 | 局限性 |
|------|----------|--------|
| 基于 IP | `self.client_address[0]` | NAT 后的多用户共享 IP |
| 内存存储 | Python 字典 | 进程重启后重置 |
| 精确等待时间 | 计算剩余秒数 | — |
| 280 字符限制 | `len(message) > 280` | 与 Twitter/X 字符限制对齐 |

内存字典不做过期清理——`last_message_times` 会随着时间积累 IP 地址。对于日均不超过几百条留言的规模，这完全没问题。如果需要大规模部署，应该换成带 TTL 的 Redis。

**防护层设计**：

```
第一层：限速 (429) ← 5分钟/IP
第二层：长度校验 (400) ← 0字符或 >280字符
第三层：异常捕获 (500) ← JSON解析失败等
```

注意：IP 地址**被存储**在留言文件中（`save_message(message, client_ip)`），但 `get_messages()` 对外返回时**不暴露 IP**：

```python
# api_server.py:284-298（get_messages）
def get_messages(limit: int = 20) -> list[dict]:
    messages = json.load(f)
    return [
        {
            "message": m["message"],
            "timestamp": m["timestamp"],
            "read": m.get("read", False)
            # ip 字段被故意省略
        }
        for m in reversed(messages[-limit:])
    ]
```

存 IP 是为了未来可能的滥用溯源，但不对外暴露——这是最小权限原则在数据设计上的体现。

### 3.3.2 第二关：消息持久化

```python
# api_server.py:255-282（save_message）
def save_message(message: str, ip: str):
    MESSAGES_FILE.parent.mkdir(parents=True, exist_ok=True)

    # 加载现有消息（文件可能不存在）
    messages = []
    if MESSAGES_FILE.exists():
        try:
            with open(MESSAGES_FILE) as f:
                messages = json.load(f)
        except:
            messages = []   # 文件损坏时重置

    # 追加新消息
    messages.append({
        "message": message,
        "ip": ip,
        "timestamp": datetime.now().isoformat(),
        "read": False,           # 未读标志，供 response generator 使用
    })

    # 限制队列长度：只保留最近 100 条
    messages = messages[-100:]

    with open(MESSAGES_FILE, "w") as f:
        json.dump(messages, f, indent=2)
```

`MESSAGES_FILE` 是 `~/.writ/messages.json`，存储在用户主目录下——与项目代码分离，重新部署不会丢失历史留言。

**滑动窗口限制**：`messages[-100:]` 保留最新的 100 条。这意味着留言队列是有界的：无论运行多久，文件大小都不会无限增长。代价是超出 100 条后最老的留言会被静默丢弃——对于电台场景（旧留言已无时效性）这是合理的取舍。

**注意这里没有原子写入**：`save_message` 直接写文件，没有用第一章介绍的 `write_json_atomic` 的 `rename()` 技巧。这里的竞态风险是：如果 API 线程在写文件过程中被中断，`messages.json` 可能损坏。但 `except: messages = []` 的容错处理保证了损坏时自动重置，不会造成系统崩溃——这是有意识的**容错换原子性**的权衡。

---

### 3.3.3 第三关：Listener Response Generator

`listener_response_generator.py` 是留言链路的核心处理器。它独立于 API Server 和流媒体引擎运行，可以手动触发，也可以作为定时任务。

**完整处理流程**：

```
~/.writ/messages.json
        │ get_unread_messages()
        │ 过滤 read=False 且长度 >= 2 的留言
        ▼
批处理（最多 3 条/批）
        │ build_response_prompt(host_id, show_name, messages)
        │ ← 复用 build_host_prompt()（继承主持人人格和时间感知）
        │ ← 插入格式化后的真实留言文本
        ▼
run_claude(prompt, timeout=120, min_length=30)
        │ 生成 100-400 词的回应脚本
        ▼
preprocess_for_tts(script)
render_audio(processed, output_path, voice)
        │ 保存到 output/talk_segments/{show_id}/listener_response_{timestamp}.wav
        ▼
mark_messages_read(timestamps)
        │ 更新 messages.json，设置 read=True + processed_at
        ▼
stream_gapless.py 主循环检测到新文件
        │ 优先队列：listener_response 排到最前面
        ▼
播出 ✓
```

#### 批处理尺寸设计

```python
# listener_response_generator.py:47-50
WORD_TARGET_SINGLE = (100, 200)   # 单条留言：简短个人回应
WORD_TARGET_BATCH  = (250, 400)   # 2-3条留言：mini 邮袋节目
MAX_BATCH = 3
```

为什么是 3？这与节目格式相关：

- 1 条留言：100-200 词 ≈ 45-90 秒，最短的有意义回应
- 3 条留言：250-400 词 ≈ 2-3 分钟，接近一个完整的"听众邮袋"小节

超过 3 条合并成一段会使内容过长且上下文跳跃，破坏听众体验。

#### 时间相对化：让 AI 主持人"感知"留言时效

```python
# listener_response_generator.py:106-128（format_messages_for_prompt）
def format_messages_for_prompt(messages: list[dict]) -> str:
    lines = []
    for i, m in enumerate(messages, 1):
        msg = m["message"].strip()
        ts = m.get("timestamp", "")
        time_note = ""
        if ts:
            try:
                msg_time = datetime.fromisoformat(ts)
                delta = datetime.now() - msg_time
                if delta.days > 0:
                    time_note = f" (sent {delta.days} day{'s' if delta.days > 1 else ''} ago)"
                elif delta.seconds > 3600:
                    hours = delta.seconds // 3600
                    time_note = f" (sent {hours} hour{'s' if hours > 1 else ''} ago)"
                else:
                    time_note = " (just now)"
            except Exception:
                pass
        lines.append(f"  Message {i}{time_note}: \"{msg}\"")
    return "\n".join(lines)
```

最终注入 Prompt 的留言格式：

```
  Message 1 (just now): "playing some great tunes, listening from Tokyo"
  Message 2 (sent 2 hours ago): "can you play something for my sister who's working night shift?"
  Message 3 (sent 1 day ago): "what's the station frequency in the dream world?"
```

时间相对化让 LLM 能够自然地区分"刚刚收到的新鲜消息"和"昨天的积压留言"，并在脚本中做出相应处理——对刚刚收到的留言更有即时感，对积压的留言则可以加一句"这条来得有点晚，但还是想回应..."。这是一个**将元数据转化为叙事能力**的精妙设计。

#### 回应 Prompt 的特殊标记

```python
# listener_response_generator.py:155-175
prompt = f"""{base}

SEGMENT: Listener Response (PRIORITY — these are REAL messages from listeners)

You have received {count} real message{'s' if count > 1 else ''} from listener{'s' if count > 1 else ''} \
through the {STATION_NAME} website. Respond on air.

MESSAGES:
{msg_text}

Guidelines:
- Read each message aloud (paraphrase very short or unclear ones naturally)
- Respond to each with genuine warmth and your personality
- For song requests you can't play, acknowledge the taste and riff on why that artist matters
- For greetings from specific places, acknowledge the geography warmly
- For questions about the station, answer in character with mystery and charm
- If a message is in another language, acknowledge it warmly — you can respond in English
- This is part of the natural flow of the show, not a separate formal segment
- Keep to {min_w}-{max_w} words total
- Use [pause] between different messages
- Output ONLY the spoken words..."""
```

注意 `PRIORITY — these are REAL messages from listeners` 这个标记。它让 LLM 理解这不是虚构内容（如 `listener_mailbag` 里的虚构听众信），而是真实的、需要个性化回应的真实互动。没有这个标记，LLM 可能会将留言当作创作素材自由发挥，而不是老实地回应具体的留言内容。

#### 失败后仍标记已读

```python
# listener_response_generator.py:426-429
# Mark as read regardless (don't retry failed messages forever)
mark_messages_read([m["timestamp"] for m in batch])
total_processed += len(batch)
```

即使脚本生成失败或 TTS 渲染失败，留言也会被标记为已读。这是一个**有意识的设计**：防止同一批失败留言被无限重试，永远占用生成资源。代价是偶尔有留言"悄无声息地丢失"了。

对于这个场景，这是正确的取舍——留言不是关键数据，播不出来比阻塞整个队列更能接受。

#### 环境变量覆盖

```python
# listener_response_generator.py:32-33
import os
os.environ.pop("CLAUDECODE", None)  # 移除 CLAUDECODE 环境变量
```

这行代码解决了一个微妙问题：在 Claude Code 开发环境中运行时，`CLAUDECODE` 环境变量会被设置，这可能导致 Claude CLI 在某些环境下拒绝执行（避免递归调用）。`os.environ.pop("CLAUDECODE", None)` 在进程启动时移除这个变量，让 Claude CLI 能正常运行。

### 3.3.4 第四关：主循环中的优先队列

留言回应生成完毕后，文件落地到 `output/talk_segments/{show_id}/listener_response_{timestamp}.wav`。流媒体引擎在下一个播放循环中检测到它，并通过**优先队列**逻辑使其排在普通内容前面：

```python
# stream_gapless.py（主循环中的优先排序）
talk_queue = get_talk_segments(ctx.show_id)

# 听众回应置顶
lr_count = sum(1 for s in talk_queue if "listener_response" in s.name)
if lr_count < len(talk_queue):
    priority = talk_queue[:lr_count]    # 所有 listener_response 文件
    rest = talk_queue[lr_count:]
    random.shuffle(rest)                # 普通内容随机排序
    talk_queue = priority + rest        # 回应在前，普通内容在后
```

文件名中含有 `listener_response` 字符串（命名规范：`listener_response_{timestamp}.wav`）——命名约定本身成了优先级标志，无需额外的元数据文件或数据库记录。

**还有实时检测机制**：在播放过程中，每播完一段内容，主循环都会重新扫描目录，把播放期间新到达的回应文件插入当前队列：

```python
# stream_gapless.py（播放循环内的实时插队）
fresh = get_listener_responses(ctx.show_id)
queued_names = {s.name for s in talk_queue}
fresh = [f for f in fresh if f.name not in queued_names]  # 只取新到达的
for resp in fresh:
    update_now_playing(clean_name(resp, is_speech=True), "talk", ...)
    if pipe_track(resp, encoder_proc, is_speech=True):
        resp.unlink()
```

这意味着：如果听众在当前节目播放过程中发了留言，response generator 处理完毕后，最快在当前音频段结束时就能播出——延迟只取决于内容生成时间（约 1-3 分钟），而非等到下一个完整节目循环。

---

## 3.4 实时控制：`command.txt` 消息总线

### 3.4.1 设计

```python
# stream_gapless.py:79-81
COMMAND_FILE = Path(
    os.environ.get("WRIT_COMMAND_FILE", str(PROJECT_ROOT / "command.txt"))
).expanduser()
```

```python
# stream_gapless.py:237-245
def check_command() -> str | None:
    """Check for pending command."""
    try:
        if COMMAND_FILE.exists() and (cmd := COMMAND_FILE.read_text().strip()):
            COMMAND_FILE.write_text("")    # 读后立即清空（消费型命令）
            return cmd
    except Exception:
        pass
    return None
```

在 `pipe_track` 的内层循环中，每传输 8KB PCM 数据（约 46ms）检查一次：

```python
# stream_gapless.py（pipe_track 内）
while running and not skip_current:
    chunk = decoder.stdout.read(8192)
    if not chunk:
        break
    encoder.stdin.write(chunk)
    encoder.stdin.flush()

    cmd = check_command()     # 每 46ms 检查一次
    if cmd == "skip":
        skip_current = True
        break
    elif cmd == "segment":
        force_segment = True  # 标志位，下一轮循环起效
```

运维操作只需一行 shell 命令：

```bash
echo "skip" > command.txt      # 跳过当前音频段
echo "segment" > command.txt   # 强制切换到下一个节目段
```

### 3.4.2 文件系统作为消息总线的优缺点

**优点**：
- 零依赖：不需要 Redis、消息队列、进程间通信库
- 持久化：命令写入后即使进程暂时忙碌也不会丢失
- 可调试：`cat command.txt` 可以随时查看当前待执行命令
- 多语言：任何能写文件的工具都能发送命令（shell、Python、cron）

**缺点**：
- 不支持命令队列：第二条命令会覆盖第一条（`write_text("")` 清空后再写）
- 轮询延迟：最坏情况延迟 = 一次 8KB 块的传输时间（~46ms）+ 文件 I/O
- 跨机器不适用：文件系统是本地的，分布式场景需要换成真正的消息队列

对于单机、单进程的 WRIT-FM 来说，文件系统消息总线是完美的选择——简单、可靠、零外部依赖。

---

## 3.5 监听者计数：带缓存的 Icecast 查询

```python
# stream_gapless.py:170-191
LISTENER_CACHE_SECONDS = 15
_last_listener_count = 0
_last_listener_check = 0.0

def get_listener_count() -> int:
    global _last_listener_count, _last_listener_check
    now = time.time()

    # 15 秒缓存：避免对 Icecast 的频繁 HTTP 请求
    if now - _last_listener_check < LISTENER_CACHE_SECONDS:
        return _last_listener_count

    _last_listener_check = now
    try:
        with urllib.request.urlopen(ICECAST_STATUS_URL, timeout=1.5) as resp:
            data = json.load(resp)
        source = data.get("icestats", {}).get("source", {})
        _last_listener_count = int(source.get("listeners", 0) or 0)
    except Exception:
        pass  # 查询失败时继续使用上次的缓存值

    return _last_listener_count
```

`ICECAST_STATUS_URL` 默认指向 `http://localhost:8000/status-json.xsl`，这是 Icecast 内置的 JSON 格式状态端点。返回结构：

```json
{
  "icestats": {
    "source": {
      "listeners": 12,
      "mount": "/stream",
      "title": "Deep Dive"
    }
  }
}
```

**两个容错设计**：
1. `timeout=1.5`：如果 Icecast 无响应，最多等 1.5 秒，不阻塞主循环
2. `except Exception: pass`：查询失败时静默保留上次的计数值，而不是归零——这避免了短暂网络抖动导致监听者计数归零的假象

15 秒缓存意味着：`/now-playing` 端点每秒可以被查询多次（比如前端页面轮询），但实际只有每隔 15 秒才向 Icecast 发一次 HTTP 请求。

---

## 3.6 Discogs 集成：为 AI 电台注入唱片可信度

### 3.6.1 为什么需要 Discogs？

WRIT-FM 目前主要播放 AI 生成的音乐过场（bumper），而非真实唱片。但系统保留了完整的 Discogs 集成，用于两个场景：

1. **未来的真实音乐模式**：如果播放了真实唱片，即时显示专辑封面、发行年份、厂牌
2. **当前 AI bumper 模式**：返回 AI 生成元数据（模型名称、生成描述）作为替代信息

### 3.6.2 核心查询逻辑

```python
# discogs_lookup.py:125-278（search_discogs 简化版）
def search_discogs(track_name: str, vibe: str = None) -> Optional[DiscogsResult]:
    if not HAS_CREDENTIALS:
        return None

    cache = _load_cache()
    cache_key = track_name.lower()

    # 检查磁盘缓存（1小时 TTL）
    if cache_key in cache:
        entry = cache[cache_key]
        if time.time() - entry.get("timestamp", 0) < CACHE_TTL_SECONDS:
            data = entry.get("data")
            if data is None:
                return None  # ← 缓存了"未找到"，防止重复请求
            return DiscogsResult(**data)

    # 解析曲目名称
    artist, title = _clean_track_name(track_name)  # "Miles Davis - Kind of Blue" → ("Miles Davis", "Kind of Blue")

    # vibe → Discogs genre 映射
    genre_map = {
        "jazz":       "jazz",
        "soul":       "soul",
        "ambient":    "electronic",
        "dub":        "reggae",
        "bossa":      "bossa nova",
        "downtempo":  "electronic",
        # ...
    }
    genre = genre_map.get(vibe, "")

    # 构建查询
    params = {"q": f"{artist} {title}" if artist else title,
              "type": "release", "per_page": 5}
    if genre:
        params["genre"] = genre

    # 限速（2.5秒间隔，保守地远低于 60次/分钟的 API 限制）
    _rate_limit()

    # 发送请求（Token 认证）
    headers = {"User-Agent": "WRIT-FM/1.0 +https://radio.khaledeltokhy.com"}
    if DISCOGS_TOKEN:
        headers["Authorization"] = f"Discogs token={DISCOGS_TOKEN}"

    # ...（HTTP 请求和结果解析）

    # 缓存命中结果
    cache[cache_key] = {"timestamp": time.time(), "data": {...}}
    _save_cache()
    return result
```

### 3.6.3 三层缓存架构

```
┌─────────────────────────────────────────────────────────┐
│ 层1：api_server.py 的内存缓存                             │
│   _discogs_cache: dict[str, dict | None]                 │
│   _discogs_last_track: str | None                        │
│   ← 每个曲目只查询一次，同一首曲目播放期间不重复请求        │
└─────────────────────────────┬───────────────────────────┘
                              │ 未命中
┌─────────────────────────────▼───────────────────────────┐
│ 层2：discogs_lookup.py 的磁盘缓存                         │
│   ~/.writ/discogs_cache.json                             │
│   TTL: 3600 秒（1小时）                                  │
│   ← 跨进程重启持久化，减少 API 调用                        │
└─────────────────────────────┬───────────────────────────┘
                              │ 缓存过期
┌─────────────────────────────▼───────────────────────────┐
│ 层3：Discogs API                                         │
│   https://api.discogs.com/database/search                │
│   限速：2.5 秒/请求（主动节流）                           │
│   认证：Token 或 Key+Secret                              │
└─────────────────────────────────────────────────────────┘
```

### 3.6.4 缓存"未找到"——防止重复无效请求

```python
# discogs_lookup.py:228-232（未找到时的缓存）
if not results:
    cache[cache_key] = {"timestamp": time.time(), "data": None}  # ← 缓存 None！
    _save_cache()
    return None
```

```python
# discogs_lookup.py:151-153（读取缓存时）
if data is None:
    return None  # 缓存的"未找到"，直接返回 None，不发请求
```

这是一个重要的优化：当 Discogs 上没有某首曲目的数据时，`data: null` 被明确缓存下来。下次查询同一首曲目时，直接返回 None，无需再发一次注定失败的 API 请求。

如果不这样做，每次播放这首找不到的曲目都会发一次 Discogs 请求，消耗宝贵的限速配额。

### 3.6.5 曲目名称解析

```python
# discogs_lookup.py:104-112（_clean_track_name）
def _clean_track_name(name: str) -> tuple[str, str]:
    name = re.sub(r"^\d+[\s\-\.]+", "", name.strip())  # 去掉 "03 - " 这样的曲目编号
    if " - " in name:
        artist, title = name.split(" - ", 1)
        return artist.strip(), title.strip()
    # 处理 "Title (Artist)" 格式
    if match := re.match(r"(.+?)\s*\(([^)]+)\)\s*$", name):
        return match.group(2).strip(), match.group(1).strip()
    return "", name  # 无法解析时，整个名称作为 title
```

三种格式的处理：

| 输入格式 | 解析结果 |
|----------|----------|
| `"Miles Davis - Kind of Blue"` | `("Miles Davis", "Kind of Blue")` |
| `"03 - Three Little Birds"` | `("", "Three Little Birds")` |
| `"My Funny Valentine (Chet Baker)"` | `("Chet Baker", "My Funny Valentine")` |

### 3.6.6 API Server 侧的分支处理

```python
# api_server.py:358-450（get_discogs_info 简化）
def get_discogs_info() -> dict:
    now_playing = get_now_playing()
    track_type = now_playing.get("type")

    # AI 生成的 bumper：不查 Discogs，返回生成元数据
    if track_type == "bumper" and now_playing.get("ai_generated"):
        return {
            "ai_generated": True,
            "track": now_playing.get("track"),
            "caption": now_playing.get("caption"),  # AI 生成时的描述性标注
            "model": "ACE-Step (music-gen.server)",
        }

    # 未启用 Discogs
    if not DISCOGS_ENABLED:
        return {"enabled": False, "message": "Discogs lookup not available"}

    # 未配置凭证（提供设置指引）
    if not DISCOGS_HAS_CREDS:
        return {
            "enabled": False,
            "message": "Discogs API requires authentication",
            "setup": "Set DISCOGS_TOKEN env var..."
        }

    # 非音乐类型（talk/bumper 非 AI 生成）
    if track_type != "music":
        return {"enabled": True, "discogs": None, "reason": "Not a music track"}

    # 检查进程内内存缓存
    if track_name in _discogs_cache:
        cached = _discogs_cache[track_name]
        return {"discogs": cached, "qr_data_url": _qr_data_url_for(cached)}

    # 只在曲目切换时发起新查询
    if track_name != _discogs_last_track:
        _discogs_last_track = track_name
        result = search_discogs(track_name, vibe)
        _discogs_cache[track_name] = ...
        return {...}

    return {"discogs": None, "reason": "Lookup pending"}
```

`if track_name != _discogs_last_track` 这个检查防止了对同一首正在播放的曲目发起多次 Discogs 查询——即使前端每秒轮询 `/discogs`，也只会在曲目切换时触发一次实际查询。

---

## 3.7 统计追踪：轻量的运行时指标

```python
# api_server.py:224-236（track_stats_update）
TRACKS_PLAYED = 0
TOTAL_LISTENERS_SERVED = 0
LAST_TRACK = None

def track_stats_update(data: dict):
    global TRACKS_PLAYED, TOTAL_LISTENERS_SERVED, LAST_TRACK

    current_track = data.get("track")
    if current_track and current_track != LAST_TRACK:
        TRACKS_PLAYED += 1   # 只在曲目切换时计数（避免重复累加）
        LAST_TRACK = current_track

    listeners = data.get("listeners", 0)
    if listeners > 0:
        TOTAL_LISTENERS_SERVED += listeners
```

这个统计每次调用 `/now-playing` 时触发。`TRACKS_PLAYED` 精确记录切换次数；`TOTAL_LISTENERS_SERVED` 是每次 `/now-playing` 请求时的监听者数量之和（不是唯一监听者数，而是累计"在线-时刻"数）。

这些指标全部是内存中的，进程重启后清零。对于需要持久化运营统计的场景，应该将它们写入 SQLite（与 `play_history.py` 集成）。

---

## 3.8 章节总结：无框架服务的边界

本章展示了一个仅用 Python 标准库构建的 HTTP 服务，在特定场景下能够完整支撑生产需求。

**适合"无框架"方案的条件**：

| 条件 | WRIT-FM 是否满足 |
|------|----------------|
| 端点数量少（< 10） | ✓（8 个） |
| 流量低（< 100 QPS） | ✓（广播电台 API） |
| 无复杂路由/中间件需求 | ✓ |
| 无请求验证/鉴权 | ✓（公开 API） |
| 维护成本比性能更重要 | ✓（个人项目） |

**超出这些边界时该换方案**：如果需要每秒处理 1000+ 请求、或添加 JWT 鉴权、或接入数据库 ORM，`http.server` 会变成负担，应该换用 FastAPI 或 Starlette。

**听众留言闭环的系统性亮点**：

```
HTTP POST → 内存限速 → JSON 持久化
          → LLM 回应生成（继承人格系统）
          → TTS 渲染
          → 文件系统优先队列
          → 流媒体引擎实时插播
```

整条链路没有任何消息中间件、事件总线或微服务通信——纯粹的文件系统 + 共享内存 + 进程间协调，却实现了完整的异步双向通信。这是"能用简单解决的，就不引入复杂性"原则的最佳实践。

---

## 第三章习题

1. **限速漏洞**：现有的限速实现基于 IP，能被 Cloudflare 后面的用户（多人共享同一 IP）正常使用吗？如果要改为基于用户 token 的限速，需要修改哪些地方？

2. **消息队列扩展**：`messages[-100:]` 的滑动窗口保留策略会静默丢弃超出的留言。设计一个替代方案：用 SQLite 替代 JSON 文件存储留言，使留言不丢失但仍然有边界（提示：用 `rowid` 和 `LIMIT 100` 查询）。

3. **追踪 Discogs 缓存**：当 `get_discogs_info()` 连续被调用 10 次，且曲目没有变化时，实际发出了几次 HTTP 请求到 Discogs API？每一层缓存各发挥了什么作用？

4. **扩展控制命令**：`command.txt` 目前支持 `skip` 和 `segment` 两个命令。设计并实现第三个命令 `volume_up`，让下一首音乐的 loudnorm 目标值从 -16 LUFS 调整到 -13 LUFS。需要修改哪些函数？

---

## 下一章预告

第四章将深入 WRIT-FM 的**AI 音乐生成系统**——从 ACE-Step 模型的调用方式，到音乐过场的选取策略，再到无缝拼接时音量标准化的精确参数。

我们将回答：
- `music_gen_client.py` 如何与 ACE-Step REST Server 通信？
- 每个节目的 `bumper_style` 如何映射到具体的音乐生成参数？
- `select_ai_bumper()` 的选曲算法：随机还是加权？历史过滤如何工作？
- 为什么谈话内容用 -14 LUFS，音乐用 -16 LUFS？EBU R128 响度标准的工程意义
- 淡入淡出的 8 秒参数从何而来？与流媒体的交互效果
