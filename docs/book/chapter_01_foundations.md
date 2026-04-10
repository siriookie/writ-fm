# WRIT-FM 从入门到精通

## 第一章：解剖一座运行中的电台

> "The frequency between frequencies"
> —— WRIT-FM 电台标语

---

### 前言：为什么值得研究这个项目

在 AI 应用爆发的今天，大多数项目都是 "给 LLM 套一个对话框"。WRIT-FM 不同——它是一个**全自主运行的 AI 系统**，没有人工干预地持续生产内容、调度播放、管理状态、对外提供服务。

从工程角度看，它是一个**微型分布式系统**的极佳教材：

- **生产者-消费者**模式（内容生成 vs. 流媒体播放）
- **进程间通信**（共享内存 + 原子文件写入）
- **有状态调度**（时间感知 + 优先级队列）
- **LLM 集成**（Prompt 工程、质量门控、重试策略）
- **流媒体协议**（PCM、MP3、Icecast）

本书的目标是：让你不仅能读懂每一行代码，还能理解**为什么这样写**，并具备独立改造和扩展这个系统的能力。

第一章是整本书的基础。我们将从项目的物理结构出发，逐步深入到每个子系统的设计意图，建立对整体架构的完整心智模型。

---

## 1.1 项目是什么：一句话定义

WRIT-FM 是一个 **7×24 小时全自动 AI 互联网电台**。

"全自动"意味着：
- 没有人工录制的节目内容
- 没有预先安排的播放列表
- 内容由 Claude AI 实时（提前批量）生成
- 音乐由 ACE-Step AI 模型按节目风格生成
- 整个系统启动后无需人工干预

"电台"意味着：
- 有固定的节目表（8 个节目，每周循环）
- 有多个"主持人"（5 个不同人格的 AI）
- 有谈话节目（10-20 分钟长篇）和音乐过场（1-2 分钟）
- 有听众互动（接收消息、在节目中回应）
- 通过 Icecast 向外广播 MP3 音频流

---

## 1.2 文件系统地图：代码住在哪里

理解一个项目，先要知道它的物理边界。

```
writ-fm/
│
├── mac/                          ← 主应用程序（核心代码都在这里）
│   ├── stream_gapless.py         ← 【核心】主进程 + 流媒体引擎（749行）
│   ├── api_server.py             ← REST API 服务器（492行）
│   ├── schedule.py               ← 调度系统（412行）
│   ├── play_history.py           ← 播放历史数据库（230行）
│   ├── music_gen_client.py       ← AI音乐生成 REST 客户端（97行）
│   ├── discogs_lookup.py         ← 唱片数据库查询
│   ├── qr_generator.py           ← QR码生成
│   ├── kokoro/
│   │   └── tts.py                ← Kokoro TTS 封装
│   ├── chatterbox/
│   │   └── tts.py                ← Chatterbox TTS 封装（GPU）
│   └── content_generator/        ← 内容生成子系统
│       ├── talk_generator.py     ← 【核心】脚本生成主流程（840行）
│       ├── persona.py            ← 主持人人格系统（373行）
│       ├── helpers.py            ← 共享工具函数（198行）
│       ├── music_bumper_generator.py  ← AI音乐过场生成
│       └── listener_response_generator.py  ← 听众回应生成
│
├── config/
│   └── schedule.yaml             ← 【配置】节目排期（130行）
│
├── output/                       ← 运行时生成的文件
│   ├── talk_segments/            ← 按 show_id 组织的 WAV 文件
│   │   ├── midnight_signal/
│   │   ├── sonic_archaeology/
│   │   └── ...
│   ├── music_bumpers/            ← AI生成的音乐过场（FLAC/MP3）
│   │   ├── midnight_signal/
│   │   └── ...
│   └── scripts/                  ← 脚本元数据 JSON
│
├── docs/                         ← 文档（包括本书）
└── pyproject.toml                ← Python 依赖（uv管理）
```

以及运行时创建的 `~/.writ/` 目录：
```
~/.writ/
├── history.db          ← SQLite 播放历史
└── messages.json       ← 听众留言队列
```

**关键认知**：这个项目没有前端框架、没有 Web 框架（FastAPI/Flask），甚至没有 ORM。它以 Python 标准库为基础，在需要的地方精准引入外部依赖。这是一个**工具性工程**而非**框架性工程**的典型代表。

---

## 1.3 系统架构：三层模型

在深入代码之前，先建立宏观的三层心智模型：

```
┌─────────────────────────────────────────────────────────────────┐
│                        第一层：内容生成层                          │
│                                                                 │
│   Claude CLI          ACE-Step Server        Kokoro TTS        │
│   (LLM脚本生成)        (AI音乐生成)           (文本转语音)         │
│        │                    │                     │            │
│        └─────────────┬──────┘─────────────────────┘            │
│                      │                                         │
│              输出：WAV/FLAC 音频文件到 output/                   │
└──────────────────────┼──────────────────────────────────────────┘
                       │ 文件系统
┌──────────────────────┼──────────────────────────────────────────┐
│                        第二层：流媒体引擎层                         │
│                      │                                         │
│          stream_gapless.py（主进程）                             │
│                      │                                         │
│   ┌──────────────────┼──────────────────────────────┐          │
│   │  播放队列管理      │  PCM 音频管道   音频质量控制   │          │
│   │  show_id → WAVs  ↓  decode→pipe   loudnorm      │          │
│   │                ffmpeg encoder                   │          │
│   └──────────────────┼──────────────────────────────┘          │
│                      │ MP3 stream                              │
│              Icecast Server :8000                               │
└──────────────────────┼──────────────────────────────────────────┘
                       │
┌──────────────────────┼──────────────────────────────────────────┐
│                        第三层：服务层                              │
│                      │                                         │
│   api_server.py（守护线程）    Cloudflare Tunnel                 │
│   :8001 REST API              (公网访问)                        │
│                                                                 │
│   /now-playing  /health  /schedule  /messages  /discogs        │
└─────────────────────────────────────────────────────────────────┘
```

**层间关系**：
- 第一层和第二层通过**文件系统**解耦（松耦合）
- 第二层和第三层通过**共享内存字典**耦合（紧耦合，同进程）
- 第一层可以独立运行（批量预生成内容）
- 第二、三层必须同时运行（stream_gapless.py 启动时拉起 api_server 线程）

---

## 1.4 启动流程：系统如何运转起来

阅读任何系统，从入口点开始。WRIT-FM 的入口是 `stream_gapless.py` 的 `run()` 函数：

```python
# stream_gapless.py:534-557
def run():
    global running, encoder_proc, force_segment, last_bumper_path

    # 1. 注册信号处理器（优雅退出）
    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)

    log("=== WRIT-FM Talk Radio Streamer ===")
    log(f"Talk segments: {TALK_SEGMENTS_DIR}")
    log(f"AI bumpers: {AI_BUMPERS_DIR}")
    log(f"Streaming to: {ICECAST_URL}")

    # 2. 加载节目排期（YAML → Python 对象）
    station_schedule = load_schedule(SCHEDULE_PATH)
    log(f"Loaded schedule with {len(station_schedule.shows)} shows")

    # 3. 启动 API 服务器（守护线程）
    from api_server import start_api_thread
    start_api_thread(current_track_info, lambda: encoder_proc, get_listener_count)
    log("API server started on port 8001")

    # 4. 盘点当前内容库存
    talk_count = 0
    if TALK_SEGMENTS_DIR.exists():
        for show_dir in TALK_SEGMENTS_DIR.iterdir():
            if show_dir.is_dir():
                c = len(list(show_dir.glob("*.wav")))
                talk_count += c
    log(f"Total talk segments: {talk_count}")
    ...
```

启动序列的**设计意图**：

1. **信号处理优先**：确保 Ctrl+C 和 `kill` 命令都能干净退出，不留孤儿进程
2. **配置先于一切**：Schedule 加载失败则整个系统无法运行（快速失败原则）
3. **API 作为附属服务**：API 线程在主循环启动前就绪，不影响流媒体
4. **库存检查**：启动时打印内容库存，帮助运维人员快速判断是否需要预生成内容

---

## 1.5 核心数据结构：系统的骨架

理解一个系统，就是理解它的数据结构。WRIT-FM 的核心数据结构分布在三个文件中。

### 1.5.1 节目定义：`Show` 和 `ResolvedShow`

```python
# schedule.py:109-123
@dataclass(frozen=True)
class Show:
    show_id: str           # 机器可读 ID，如 "midnight_signal"
    name: str              # 人类可读名，如 "Midnight Signal"
    description: str       # 节目简介
    host: str = "liminal_operator"    # 主持人 ID（对应 persona.py 中的 HOSTS key）
    topic_focus: str = ""             # 主题方向（对应 TOPIC_POOLS key）
    segment_types: list[str] = ...    # 可生成的节目段落类型列表
    bumper_style: str = "ambient"     # 音乐风格（用于 AI 生成的音乐过场）
    voices: dict[str, str] = ...      # 声音映射，如 {"host": "am_michael", "guest": "af_bella"}
    # 以下为遗留字段，talk-first 模式下不使用
    segment_after_tracks: int = 1
    podcasts_enabled: bool = False
    music: dict[str, Any] = ...
```

`frozen=True` 是个关键设计决策：`Show` 对象一旦从 YAML 创建就不可变。这保证了任何时刻读取 `Show` 都得到一致的快照，无需加锁。

`ResolvedShow` 是 `Show` 的"运行时投影"，由 `schedule.resolve(now)` 返回：

```python
# schedule.py:156-170
@dataclass(frozen=True)
class ResolvedShow:
    show_id: str
    name: str
    description: str
    host: str
    topic_focus: str
    segment_types: list[str]
    bumper_style: str
    voices: dict[str, str]
    # 遗留字段（向后兼容）
    segment_after_tracks: int = 1
    podcasts_enabled: bool = False
    podcast_hours: set[int] = field(default_factory=set)
    music_profile: dict[str, Any] = field(default_factory=dict)
```

**问**：`Show` 和 `ResolvedShow` 字段几乎一样，为什么需要两个类？

**答**：这是一个**分层关注点分离**的设计。`Show` 是静态配置对象（从 YAML 加载，永不变化）；`ResolvedShow` 是调度结果对象（可能包含从 override 合并的额外字段）。未来若需要在解析时注入运行时信息（如当前听众数量、天气数据等），可以在 `ResolvedShow` 中添加而不污染配置层。

### 1.5.2 时间块：`ScheduleBlock`

```python
# schedule.py:125-153
@dataclass(frozen=True)
class ScheduleBlock:
    start_minute: int      # 一天中的分钟数，如 0 (00:00), 240 (04:00)
    end_minute: int
    show_id: str
    days: set[int] | None  # None 表示每天（base），有值则为 override

    def is_cross_midnight(self) -> bool:
        return self.end_minute < self.start_minute

    def matches(self, now: datetime) -> bool:
        minute = now.hour * 60 + now.minute
        day = now.weekday()     # Python weekday: 周一=0
        prev_day = (day - 1) % 7

        if self.days is None:
            # Base 块：不感知星期几
            if self.end_minute > self.start_minute:
                return self.start_minute <= minute < self.end_minute
            # 跨午夜：如 22:00 - 02:00
            return minute >= self.start_minute or minute < self.end_minute

        # Override 块：感知星期几，包括跨午夜情况
        if self.end_minute > self.start_minute:
            return day in self.days and self.start_minute <= minute < self.end_minute

        # 跨午夜 override：属于开始那天，延续到第二天
        return (day in self.days and minute >= self.start_minute) or (
            prev_day in self.days and minute < self.end_minute
        )
```

时间表示用**分钟数**（0-1439）而非 `datetime` 对象，是一个精妙的设计：
- 比较运算变成简单的整数比较
- 跨午夜的处理逻辑清晰（`end_minute < start_minute` 即为跨午夜）
- 避免了时区和夏令时的复杂性

**跨午夜匹配逻辑详解**：

假设 override 块为：周五 22:00 - 周六 02:00（`days={4}`, `start=1320`, `end=120`）

```
当前时间 = 周五 23:00 (minute=1380, day=4, prev_day=3)
  → day(4) in days{4} ✓ AND minute(1380) >= start(1320) ✓
  → matches = True ✓

当前时间 = 周六 01:00 (minute=60, day=5, prev_day=4)
  → day(5) in days{4} ✗  （直接判断周六失败）
  → prev_day(4) in days{4} ✓ AND minute(60) < end(120) ✓
  → matches = True ✓
```

### 1.5.3 运行时状态：`ProgramContext` 和 `current_track_info`

```python
# stream_gapless.py:106-115
@dataclass
class ProgramContext:
    show_id: str
    show_name: str
    show_description: str
    host: str
    topic_focus: str
    segment_types: list[str]
    bumper_style: str
    voices: dict[str, str] = field(default_factory=dict)
```

`ProgramContext` 是 `ResolvedShow` 在主循环中的本地快照，每个循环开头刷新：

```python
# stream_gapless.py:118-133
def get_program_context(station_schedule=None) -> ProgramContext:
    resolved = station_schedule.resolve()    # 调用调度器，获取当前节目
    return ProgramContext(
        show_id=resolved.show_id,
        show_name=resolved.name,
        ...
    )
```

而 `current_track_info` 是一个**可变字典**，它是整个系统的状态中枢：

```python
# stream_gapless.py:68-77
current_track_info: dict = {
    "track": None,       # 当前曲目名称
    "type": None,        # "talk" | "music" | "bumper"
    "host": None,        # 主持人 ID
    "segment_type": None,# 节目段类型
    "show_id": None,
    "show": None,        # 节目名称（显示用）
    "listeners": 0,
}
```

这个字典在系统中承担三个角色：
1. **主进程写入**：`stream_gapless.py` 的 `update_now_playing()` 更新它
2. **API 线程读取**：`api_server.py` 的 `get_now_playing()` 直接引用它
3. **磁盘同步**：`update_now_playing()` 同时写入 `output/now_playing.json`

---

## 1.6 配置系统：YAML 如何变成行为

`config/schedule.yaml` 是整个系统的"大脑"配置，它定义了**系统能播什么**和**什么时候播什么**。

```yaml
# config/schedule.yaml（完整内容）

timezone: local

shows:
  midnight_signal:
    name: "Midnight Signal"
    description: "Philosophy, memory, and the transmissions that only come through after midnight."
    host: "liminal_operator"
    topic_focus: "philosophy"
    segment_types: ["deep_dive", "story", "interview", "listener_mailbag"]
    bumper_style: "ambient"
    voices:
      host: "am_michael"

  the_night_garden:
    name: "The Night Garden"
    description: "Dreams, darkness, and the things that bloom when no one is watching."
    host: "nyx"
    topic_focus: "night_philosophy"
    segment_types: ["deep_dive", "story", "interview"]
    bumper_style: "ambient"
    voices:
      host: "af_heart"

  # ... 共 8 个节目 ...

  crosswire:
    name: "Crosswire"
    description: "Two voices, one topic. Where ideas collide and sparks fly."
    host: "dr_resonance"
    topic_focus: "culture"
    segment_types: ["panel", "deep_dive", "interview"]
    bumper_style: "indie"
    voices:
      host: "bm_daniel"
      guest: "af_bella"     ← 注意：panel/interview 类节目需要第二个声音

schedule:
  base:                     ← 每天生效的基础排期
    - start: "00:00"
      end: "04:00"
      show: "midnight_signal"
    - start: "04:00"
      end: "06:00"
      show: "the_night_garden"
    ...
    - start: "22:00"
      end: "00:00"
      show: "the_night_garden"

  overrides:                ← 特定日期的覆盖排期
    - days: ["sun"]
      start: "18:00"
      end: "20:00"
      show: "listener_hours"  ← 周日18-20点播放听众互动节目
```

YAML 解析和验证发生在 `load_schedule()` 函数中：

```python
# schedule.py:256-361（核心逻辑）
def load_schedule(path: Path) -> StationSchedule:
    payload = yaml.safe_load(path.read_text())

    # 解析 shows 字典
    shows: dict[str, Show] = {}
    for show_id, cfg in payload["shows"].items():
        shows[show_id] = Show(
            show_id=show_id,
            name=cfg["name"],
            host=cfg.get("host", "liminal_operator"),
            topic_focus=cfg.get("topic_focus", ""),
            segment_types=cfg.get("segment_types", ["deep_dive"]),
            bumper_style=cfg.get("bumper_style", "ambient"),
            voices={str(k): str(v) for k, v in cfg.get("voices", {}).items()},
            ...
        )

    # 解析 base 时间块（不感知星期几，days=None）
    base_blocks = [_parse_block(item, day_aware=False) for item in sched["base"]]
    # 解析 overrides 时间块（感知星期几）
    override_blocks = [_parse_block(item, day_aware=True) for item in sched.get("overrides", [])]

    schedule = StationSchedule(shows=shows, base=base_blocks, overrides=override_blocks)
    schedule.validate()    # ← 关键：加载时立即验证
    return schedule
```

验证逻辑是整个配置系统的**安全网**：

```python
# schedule.py:180-220
def validate(self) -> None:
    # 验证1：base 必须覆盖全天（1440分钟），无空洞、无重叠
    coverage = [0] * 1440
    for block in self.base:
        for a, b in _expand_minutes(block.start_minute, block.end_minute):
            for m in range(a, b):
                coverage[m] += 1

    uncovered = [i for i, c in enumerate(coverage) if c == 0]
    if uncovered:
        first = uncovered[0]
        raise ScheduleError(
            f"schedule.base does not cover the full day "
            f"(first gap at {first // 60:02d}:{first % 60:02d})"
        )

    overlapped = [i for i, c in enumerate(coverage) if c > 1]
    if overlapped:
        first = overlapped[0]
        raise ScheduleError(
            f"schedule.base overlaps itself "
            f"(first overlap at {first // 60:02d}:{first % 60:02d})"
        )

    # 验证2：所有引用的 show_id 必须存在
    for block in self.base + self.overrides:
        if block.show_id not in self.shows:
            raise ScheduleError(f"Schedule references unknown show: {block.show_id!r}")

    # 验证3：节目的 segment_types 必须都是已知类型
    for show in self.shows.values():
        for st in show.segment_types:
            if st not in VALID_SEGMENT_TYPES:
                raise ScheduleError(
                    f"Show {show.show_id}: unknown segment type {st!r}. "
                    f"Valid: {sorted(VALID_SEGMENT_TYPES)}"
                )
```

用 1440 个整数的数组做覆盖检测，是一个兼具**正确性**和**可读性**的经典算法。比线段树复杂，但对于每天只有几十个时间块的场景，线性扫描完全够用且直观。

**时间解析**：所有时间字符串转换为当天的分钟数：

```python
# schedule.py:41-51
def _parse_time_hhmm(value: str) -> int:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", value.strip())
    if not m:
        raise ScheduleError(f"Invalid time (expected HH:MM): {value!r}")
    hour = int(m.group(1))
    minute = int(m.group(2))
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        raise ScheduleError(f"Invalid time (out of range): {value!r}")
    return hour * 60 + minute  # "14:30" → 870
```

---

## 1.7 主循环：系统的心跳

主循环是 `run()` 函数的核心，它是整个系统的"心跳"。完整代码如下：

```python
# stream_gapless.py:583-727（主循环，已添加注释）
while running:                              # 外层循环：encoder 级别
    log("Starting encoder...")
    encoder_proc = start_encoder()          # 启动 ffmpeg 编码器进程

    if not wait_for_encoder_ready(encoder_proc):
        log("Encoder failed to connect, retrying in 10s...")
        time.sleep(10)
        continue                            # encoder 启动失败，重试

    log("Encoder connected to Icecast")

    while running and encoder_proc.poll() is None:    # 内层循环：节目级别
        # 第1步：感知当前时间，解析应播节目
        ctx = get_program_context(station_schedule)
        log(f"Show: {ctx.show_name} ({ctx.show_id})")

        # 第2步：加载该节目的待播内容（WAV文件队列）
        talk_queue = get_talk_segments(ctx.show_id)

        # 第3步：听众回应置顶排序
        lr_count = sum(1 for s in talk_queue if "listener_response" in s.name)
        if lr_count < len(talk_queue):
            priority = talk_queue[:lr_count]    # 听众回应
            rest = talk_queue[lr_count:]
            random.shuffle(rest)                # 其他内容随机排序
            talk_queue = priority + rest

        if talk_queue:
            for talk_seg in talk_queue:         # 第4步：逐段播放
                if not running or encoder_proc.poll() is not None:
                    break

                # 节目切换检测
                new_ctx = get_program_context(station_schedule)
                if new_ctx.show_id != ctx.show_id:
                    log(f"Show changed to {new_ctx.show_name} - switching...")
                    break

                # 播放谈话节目段
                seg_name = clean_name(talk_seg, is_speech=True)
                seg_type = _extract_segment_type(talk_seg)
                update_now_playing(seg_name, "talk", ...)   # 更新状态

                if not pipe_track(talk_seg, encoder_proc, is_speech=True):
                    log("Talk pipe failed, reconnecting...")
                    break

                # 播放后销毁（消费型队列）
                try:
                    talk_seg.unlink()
                    log(f"    (consumed)")
                except Exception:
                    pass

                record_play(talk_seg, seg_name, "talk", ctx.show_id)

                # 第5步：谈话结束后播放 3-4 首 AI 音乐
                if running and encoder_proc.poll() is None:
                    max_tracks = random.randint(3, 4)
                    set_count = 0

                    while running and set_count < max_tracks:
                        ai_bumper = select_ai_bumper(ctx.show_id)
                        if not ai_bumper:
                            break
                        bpath, bstart, bdur, bcaption, bdisplay = ai_bumper
                        update_now_playing(bdisplay or "AI Music", "bumper", caption=bcaption, ...)
                        pipe_track(bpath, encoder_proc, bstart, bdur)
                        bpath.unlink()    # 音乐也是消费型
                        set_count += 1

                # 第6步：检测是否有新的听众回应在播放过程中到达
                fresh = get_listener_responses(ctx.show_id)
                queued_names = {s.name for s in talk_queue}
                fresh = [f for f in fresh if f.name not in queued_names]
                for resp in fresh:
                    update_now_playing(clean_name(resp, is_speech=True), "talk", ...)
                    if pipe_track(resp, encoder_proc, is_speech=True):
                        resp.unlink()

        else:
            log(f"  No talk segments for {ctx.show_id}; waiting 30s")
            time.sleep(30)               # 内容不足时等待，不播放空白

    if running:
        log("Encoder died, restarting...")
        time.sleep(2)                    # encoder 崩溃后短暂等待重启
```

主循环的**设计模式分析**：

**双层循环 = 双层容错**

```
外层循环（encoder级别）
    ├── encoder 启动失败 → sleep(10) → 重试
    └── encoder 中途崩溃 → sleep(2) → 重启
        内层循环（节目级别）
            ├── encoder.poll() is not None → 退出内层，重启 encoder
            ├── 节目切换 → 退出内层，重新解析节目
            └── pipe_track 失败 → 退出内层，重启 encoder
```

这种设计使系统具备多级自恢复能力：Icecast 断开 → encoder 重连；节目时间到 → 自动切换；内容用完 → 等待补充。

**消费型队列（Consume-After-Play）**

注意 `talk_seg.unlink()` 和 `bpath.unlink()`——播放后立即删除文件。这不是随意的设计，而是**状态管理策略**：

- 文件存在 = 待播内容（文件系统即队列）
- 文件不存在 = 已播放
- 无需额外的"已播放"标记文件或数据库记录

代价是内容不可重播（重复需重新生成），但对 24/7 电台来说这是理想的——永不重复才是目标。

---

## 1.8 音频管道：从文件到 Icecast

这是系统中最底层但也最关键的部分：如何将多种格式的音频文件，无缝地传输到 Icecast 广播服务器。

### 1.8.1 解码器：`decode_to_pcm`

```python
# stream_gapless.py:396-437
def decode_to_pcm(
    filepath: Path,
    start_time: float = 0,
    duration: float = None,
    is_speech: bool = False
) -> subprocess.Popen:
    """解码任意格式音频为原始 PCM，输出到 stdout。"""
    cmd = ["ffmpeg", "-v", "warning"]

    if start_time > 0:
        cmd.extend(["-ss", str(start_time)])      # 跳转到指定位置

    cmd.extend(["-i", str(filepath)])

    if duration is not None:
        cmd.extend(["-t", str(duration)])         # 限制时长

    # 音量标准化：人声 vs 音乐用不同参数
    if is_speech:
        filters = ["loudnorm=I=-14:TP=-1.5:LRA=7"]   # 人声：-14 LUFS（更响）
    else:
        filters = ["loudnorm=I=-16:TP=-1.5:LRA=11"]  # 音乐：-16 LUFS

    # 仅音乐有淡入淡出
    if not is_speech:
        filters.append("afade=t=in:st=0:d=8")          # 8秒淡入
        if duration is not None and duration > 16:
            fade_out_start = max(0, duration - 8)
            filters.append(f"afade=t=out:st={fade_out_start}:d=8")  # 最后8秒淡出

    filters.append("aresample=44100")    # 统一重采样到 44100Hz

    cmd.extend([
        "-vn",                    # 去掉视频流（如果有）
        "-af", ",".join(filters), # 应用滤镜链
        "-f", "s16le",            # 输出格式：有符号16位小端整数
        "-acodec", "pcm_s16le",
        "-ar", "44100",           # 采样率 44100Hz
        "-ac", "2",               # 双声道
        "-"                       # 输出到 stdout
    ])

    return subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL    # 静默错误输出
    )
```

**LUFS（Loudness Units relative to Full Scale）**是现代音频响度标准。人声用 -14 LUFS（Netflix 标准），音乐用 -16 LUFS（Spotify 标准），使两者在感知响度上大致均衡。

**统一输出格式是无缝拼接的关键**：所有音频（WAV、FLAC、MP3）都被解码为相同格式的 PCM：
- 格式：s16le（有符号16位小端）
- 采样率：44100 Hz
- 声道数：2（立体声）

有了统一格式，才能将它们连续写入同一个编码器的 stdin。

### 1.8.2 编码器：`start_encoder`

```python
# stream_gapless.py:440-461
def start_encoder() -> subprocess.Popen:
    """启动持久化 ffmpeg 编码器，连接到 Icecast。"""
    return subprocess.Popen(
        [
            "ffmpeg", "-v", "warning",
            "-re",                           # 实时速率（防止过快送入数据）
            "-f", "s16le",                   # 从 stdin 读取 s16le PCM
            "-ar", "44100",
            "-ac", "2",
            "-i", "-",                       # stdin 作为输入
            "-acodec", "libmp3lame",         # 编码为 MP3
            "-b:a", "96k",                   # 码率 96kbps
            "-content_type", "audio/mpeg",
            "-ice_name", "WRIT-FM",
            "-ice_description", "The frequency between frequencies",
            "-ice_genre", "Talk Radio",
            "-f", "mp3",
            ICECAST_URL                      # 推流目标
        ],
        stdin=subprocess.PIPE,   # 从 Python 代码写入 PCM 数据
        stderr=subprocess.PIPE
    )
```

`ICECAST_URL` 的格式是 `icecast://source:password@host:port/mount`，ffmpeg 通过这个 URL 建立到 Icecast 的持久连接并持续推流。

**`-re` 参数的重要性**：没有 `-re`，ffmpeg 会以最快速度处理输入。当 PCM 数据生成速度比实时播放更快时（几乎必然发生），编码器的输入缓冲区会被撑满，导致延迟积压。`-re` 使编码器以实时速率消费输入，维持流的时效性。

### 1.8.3 管道：`pipe_track`

```python
# stream_gapless.py:478-527
def pipe_track(
    filepath: Path,
    encoder: subprocess.Popen,
    start_time: float = 0,
    duration: float = None,
    is_speech: bool = False
) -> bool:
    """解码一个音频文件并将 PCM 数据管道到编码器。"""
    global running, skip_current, force_segment

    if not running or encoder.poll() is not None:
        return False

    decoder = None
    try:
        decoder = decode_to_pcm(filepath, start_time, duration, is_speech=is_speech)

        while running and not skip_current:
            chunk = decoder.stdout.read(8192)    # 每次读取 8KB PCM 数据
            if not chunk:
                break                            # 文件读完了

            try:
                encoder.stdin.write(chunk)       # 写入编码器
                encoder.stdin.flush()
            except BrokenPipeError:
                # 编码器已死（Icecast 断开等）
                try:
                    stderr = encoder.stderr.read().decode() if encoder.stderr else ""
                    if stderr:
                        log(f"Encoder pipe broke: {stderr[:200]}")
                except Exception:
                    pass
                return False

            # 检查控制命令（skip/segment）
            cmd = check_command()
            if cmd == "skip":
                log("Skipping...")
                skip_current = True
                break
            elif cmd == "segment":
                log("Will play segment next...")
                force_segment = True

        return True

    except Exception as e:
        log(f"Error piping {filepath.name}: {e}")
        return False
    finally:
        if decoder:
            try:
                decoder.kill()
                decoder.wait(timeout=1)    # 确保 decoder 子进程被清理
            except Exception:
                pass
        if skip_current:
            skip_current = False           # 重置 skip 标志
```

**8KB 块大小的选择**：
- 44100 Hz × 2 声道 × 2 字节/样本 = 176400 字节/秒
- 8192 字节 ≈ 46ms 的音频数据
- 既不会因块太大导致响应延迟，也不会因块太小导致系统调用开销过大

**实时命令注入**：`check_command()` 在每次块传输后检查 `command.txt` 文件：

```python
# stream_gapless.py:237-245
def check_command() -> str | None:
    try:
        if COMMAND_FILE.exists() and (cmd := COMMAND_FILE.read_text().strip()):
            COMMAND_FILE.write_text("")    # 读后清空（消费型命令）
            return cmd
    except Exception:
        pass
    return None
```

这是一个简单而有效的**文件系统作为消息总线**的模式。运维人员只需 `echo "skip" > command.txt` 就能跳过当前音频，无需复杂的 IPC 机制。

---

## 1.9 状态同步：API 与流媒体的协调

这是系统中最精妙的工程部分。API 服务器（守护线程）和流媒体引擎（主线程）如何在不产生竞态条件的情况下共享状态？

### 1.9.1 三种传递机制

**机制1：共享字典引用（最核心）**

```python
# stream_gapless.py:556（API 服务器启动时）
start_api_thread(current_track_info, lambda: encoder_proc, get_listener_count)
```

```python
# api_server.py:467-479
def start_api_thread(track_info: dict, encoder_getter, listener_fn) -> threading.Thread:
    global _track_info, _encoder_getter, _listener_fn
    _track_info = track_info         # 直接引用，不是拷贝！
    _encoder_getter = encoder_getter
    _listener_fn = listener_fn
```

API 线程和主线程持有**同一个字典对象**的引用。当主线程修改 `current_track_info`，API 线程立即看到变化，无需任何通知机制。

**机制2：Callable 注入（延迟求值）**

`lambda: encoder_proc` 和 `get_listener_count` 不是值，而是**函数**。每次 API 调用时才求值，确保获取到最新状态：

```python
# api_server.py:301-305
def get_now_playing() -> dict:
    data = dict(_track_info)                      # 浅拷贝防止并发修改
    data["listeners"] = _listener_fn() if _listener_fn else 0   # 调用时才求值
    return data
```

**机制3：原子文件写入（跨进程同步）**

对于需要持久化或供外部程序读取的状态，使用文件系统的原子性：

```python
# stream_gapless.py:194-199
def write_json_atomic(path: Path, payload: dict) -> None:
    """原子写入 JSON，避免读取到残缺文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp")
    tmp_path.write_text(json.dumps(payload))
    tmp_path.replace(path)    # rename() 是 POSIX 原子操作
```

`tmp_path.replace(path)` 底层调用 POSIX 的 `rename()` 系统调用，这是原子的：观察者要么看到旧文件，要么看到新文件，不会看到写了一半的文件。

### 1.9.2 并发安全分析

```python
# stream_gapless.py:225-229（update_now_playing 中的更新逻辑）
current_track_info.update(new_info)    # 原子性：Python dict.update 是线程安全的
for k in list(current_track_info):    # 删除旧键
    if k not in new_info:
        del current_track_info[k]
```

Python 的 GIL（全局解释器锁）保证了字典操作在 CPython 中的线程安全性。但这里有一个微妙之处：`update()` 之后、删除旧键之前，字典处于一个"中间态"（有多余的旧键）。

在 `get_now_playing()` 中用 `dict(_track_info)` 浅拷贝来减轻这个问题：

```python
def get_now_playing() -> dict:
    data = dict(_track_info)   # 浅拷贝：在某一时刻取得字典快照
    data["listeners"] = _listener_fn() if _listener_fn else 0
    return data
```

虽然快照可能偶尔包含旧键，但对于 now-playing 这类"最终一致性"的数据，这是可以接受的。

---

## 1.10 播放历史：SQLite 的简单运用

`play_history.py` 展示了在不需要 ORM 的情况下如何干净地使用 SQLite：

```python
# play_history.py:19-48
class PlayHistory:
    def __init__(self, db_path: Path = None):
        self.db_path = db_path or DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self):
        """建表（幂等）。"""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS plays (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    filepath TEXT NOT NULL,
                    track_name TEXT,
                    artist TEXT,
                    vibe TEXT,
                    time_period TEXT,
                    listeners INTEGER DEFAULT 0,
                    played_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_filepath ON plays(filepath)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_played_at ON plays(played_at)")
            conn.commit()
```

两个索引的选择值得关注：
- `idx_filepath`：优化"检查某曲目是否最近播过"的查询（`was_played_recently`）
- `idx_played_at`：优化"获取最近播放记录"的查询（`get_recent_plays`）

`filter_recent` 是这个模块最重要的方法，直接影响播放体验：

```python
# play_history.py:182-184
def filter_recent(self, tracks: list[Path], hours: int = 24) -> list[Path]:
    """过滤掉最近 N 小时内播过的曲目。"""
    return [t for t in tracks if not self.was_played_recently(str(t), hours)]
```

在 `select_ai_bumper()` 中被调用：

```python
# stream_gapless.py:356-365
if HISTORY_ENABLED:
    try:
        history = get_history()
        fresh = history.filter_recent(audio_files, hours=4)   # 4小时内不重复
        if fresh:
            candidates = fresh
    except Exception:
        pass   # 历史功能失败不影响主流程
```

**单例模式的惯用法**：

```python
# play_history.py:188-195
_history: Optional[PlayHistory] = None

def get_history() -> PlayHistory:
    global _history
    if _history is None:
        _history = PlayHistory()    # 懒初始化
    return _history
```

在模块级别用函数封装单例，比直接暴露模块级对象更容易测试（可以替换 `_history`）。

---

## 1.11 环境变量：系统的配置接口

WRIT-FM 没有配置文件（除了 schedule.yaml），而是通过**环境变量**控制行为。这是 12-Factor App 原则的实践：

```python
# stream_gapless.py:47-57（核心配置）
ICECAST_HOST = os.environ.get("ICECAST_HOST", "localhost")
ICECAST_PORT = int(os.environ.get("ICECAST_PORT", "8000"))
ICECAST_MOUNT = os.environ.get("ICECAST_MOUNT", "/stream")
ICECAST_USER = os.environ.get("ICECAST_USER", "source")
ICECAST_PASS = os.environ.get("ICECAST_PASS", "writ_source_2024")
ICECAST_URL = f"icecast://{ICECAST_USER}:{ICECAST_PASS}@{ICECAST_HOST}:{ICECAST_PORT}{ICECAST_MOUNT}"
```

```python
# api_server.py:53-57（API 配置）
PORT = int(os.environ.get("WRIT_NOW_PLAYING_PORT", "8001"))
ICECAST_STATUS_URL = os.environ.get(
    "ICECAST_STATUS_URL",
    "http://localhost:8000/status-json.xsl",
)
```

```python
# helpers.py:22-23（新闻配置）
NEWS_CACHE_TTL_SECONDS = int(os.environ.get("WRIT_NEWS_CACHE_TTL", "600"))
NEWS_TIMEOUT_SECONDS = int(os.environ.get("WRIT_NEWS_TIMEOUT", "6"))
```

所有环境变量都有合理的默认值，使系统"开箱即用"，生产环境再通过环境变量覆盖。

---

## 1.12 章节总结：系统的本质

通过本章的阅读，我们建立了对 WRIT-FM 的整体认知：

**它本质上是一个生产者-消费者系统**

```
生产者（content_generator/）
    │ 写入 WAV/FLAC 文件到 output/
    ▼
队列（文件系统目录）
    │ stream_gapless.py 读取并删除
    ▼
消费者（stream_gapless.py）
    │ 解码 → PCM → 编码 → Icecast
    ▼
监控（api_server.py）
    读取共享内存状态，对外提供 REST API
```

**它的核心设计原则**

| 原则 | 体现 |
|------|------|
| **文件系统作为队列** | 音频文件的存在即待播状态，播后删除 |
| **进程隔离** | 内容生成和流媒体播放完全独立，通过文件解耦 |
| **快速失败** | 配置错误在启动时即暴露（schedule.validate()）|
| **最小依赖** | 除 ffmpeg/Icecast 外，无需外部服务即可运行 |
| **可观察性** | API Server 随时暴露系统内部状态 |
| **自恢复** | 双层循环处理 encoder 崩溃和节目切换 |

**关键文件及其职责**（速查表）

| 文件 | 职责 | 关键函数/类 |
|------|------|------------|
| `stream_gapless.py` | 主进程，流媒体引擎 | `run()`, `pipe_track()`, `update_now_playing()` |
| `api_server.py` | REST API（守护线程） | `NowPlayingHandler`, `start_api_thread()` |
| `schedule.py` | 时间感知调度 | `StationSchedule.resolve()`, `load_schedule()` |
| `content_generator/talk_generator.py` | AI 脚本生成 + TTS | `generate_segment()`, `render_multi_voice()` |
| `content_generator/persona.py` | 主持人人格系统 | `build_host_prompt()`, `HOSTS` |
| `content_generator/helpers.py` | 共享工具 | `run_claude()`, `fetch_headlines()` |
| `play_history.py` | 播放历史（SQLite） | `PlayHistory`, `filter_recent()` |
| `music_gen_client.py` | AI 音乐生成 | `generate_music()` |

---

## 第一章习题

1. **理解数据流**：画出从"听众提交留言"到"节目中被播出"的完整数据流，标注每一步涉及的文件和函数。

2. **分析跨午夜**：`schedule.yaml` 中 22:00-00:00 的 `the_night_garden` 节目，和 00:00-04:00 的 `midnight_signal` 节目，在 `ScheduleBlock.matches()` 中各自如何被匹配？

3. **追踪原子性**：`update_now_playing()` 中的 `current_track_info.update(new_info)` 是线程安全的吗？如果 API 线程恰好在 `update()` 执行中途读取字典，会发生什么？

4. **扩展练习**：如果需要添加一个新的节目类型 `live_concert`（直播音乐会），需要修改哪些文件？提示：`VALID_SEGMENT_TYPES`、`SEGMENT_WORD_TARGETS`、以及 `clean_name()` 中的映射表。

---

## 下一章预告

第二章将深入 WRIT-FM 最具创意的子系统——**主持人人格系统与 LLM 内容生成**。

我们将回答：
- 如何用 Prompt 工程构造一个"活生生"的 AI 主持人？
- `build_host_prompt()` 中的四个维度各自解决了什么问题？
- 为什么"负面约束"比"正面指令"更有效？
- 多声道对话（Panel/Interview）是如何从一段 Claude 输出变成两个声音交替的音频的？
- 质量门控（word count check）如何防止 LLM 输出不达标内容进入播放队列？
