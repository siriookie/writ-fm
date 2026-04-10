# WRIT-FM 项目深度解析

> "The frequency between frequencies"
> 一个全自动运行的 AI 驱动互联网电台

---

## 一、项目是什么

WRIT-FM 是一个 **7×24 小时全自主 AI 互联网电台**。它不播放预录节目，而是实时生成：

- **长篇谈话节目**（1500-3000 词）：由 Claude AI 担任 "主持人" 撰写脚本
- **AI 音乐过场**（60-120 秒）：由 ACE-Step 模型实时生成环境音乐
- **听众互动**：接收并处理监听者的留言，自动生成回应节目

整个系统以 **talk-first 格式** 运行——每 10-20 分钟的谈话节目后，插入 1-2 分钟的音乐过场，音频流无缝衔接，不存在任何空白（dead air）。

---

## 二、系统架构全景

```
┌──────────────────────────────────────────────────────────────────┐
│                     WRIT-FM 系统架构                              │
│                                                                  │
│  ┌─────────────────┐    ┌──────────────────┐                    │
│  │  Claude CLI     │    │  ACE-Step Server │                    │
│  │  (脚本生成)      │    │  port:4009       │                    │
│  │  GPT-4 级语言模型 │    │  (AI音乐生成)     │                    │
│  └────────┬────────┘    └────────┬─────────┘                    │
│           │                      │                               │
│           ▼                      ▼                               │
│  ┌─────────────────────────────────────────┐                    │
│  │          talk_generator.py              │                    │
│  │          music_bumper_generator.py      │  内容生成层          │
│  │          persona.py (5个主持人角色)      │                    │
│  └──────────────────┬──────────────────────┘                    │
│                     │  WAV/FLAC 音频文件                          │
│                     ▼                                            │
│  ┌─────────────────────────────────────────┐                    │
│  │          stream_gapless.py              │  流媒体引擎层         │
│  │                                         │                    │
│  │   音频队列 → PCM混音 → ffmpeg编码         │                    │
│  └──────────────────┬──────────────────────┘                    │
│                     │  MP3 stream                               │
│                     ▼                                            │
│  ┌──────────────────────────┐    ┌───────────────────────────┐  │
│  │     Icecast2 Server      │    │    api_server.py          │  │
│  │     port:8000            │    │    port:8001 (daemon线程)  │  │
│  │     (HLS/MP3广播)        │    │    (REST API)             │  │
│  └──────────────────────────┘    └───────────────────────────┘  │
│                     │                      │                     │
│                     ▼                      ▼                     │
│  ┌────────────────────────────────────────────────────────────┐  │
│  │     Cloudflare Tunnel (cloudflared)                        │  │
│  │     公网访问入口                                             │  │
│  └────────────────────────────────────────────────────────────┘  │
└──────────────────────────────────────────────────────────────────┘
```

---

## 三、核心子系统解析

### 3.1 内容生成引擎

#### 3.1.1 脚本生成：`talk_generator.py`

内容生成的核心驱动是 **Claude CLI**，通过 `subprocess` 调用：

```python
# helpers.py:75-107
def run_claude(prompt: str, *, timeout: int = 60, model: str | None = None) -> str | None:
    args = ["claude", "-p", prompt]
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return clean_claude_output(result.stdout)
```

生成流程（`talk_generator.py:572-671`）：

```
1. select_topic(topic_focus, segment_type)
         │ 从主题池随机选取（philosophy/music_history/culture...）
         ▼
2. build_generation_prompt(host_id, segment_type, topic, show_context)
         │ 组合：主持人 system prompt + 节目上下文 + 时间感知 + 分段类型指令
         ▼
3. run_claude(prompt, timeout=300)
         │ 调用 Claude CLI，最多 300 秒超时
         ▼
4. 质量门控：word_count >= min_words * 0.8
         │ 不达标则重试一次
         ▼
5. preprocess_for_tts(script)
         │ [pause] → "..."，[chuckle] → "heh..."，清除 Markdown
         ▼
6. render_single_voice / render_multi_voice (Kokoro TTS)
         │ 100词为粒度分块，逐块渲染后 ffmpeg concat 合并
         ▼
7. 保存元数据 JSON：word_count, duration, topic, script, voices
```

#### 3.1.2 分段类型系统

```python
# talk_generator.py:62-75
SEGMENT_WORD_TARGETS = {
    # 长篇（主体内容）
    "deep_dive":        (1500, 2500),   # 约 11-19 分钟
    "news_analysis":    (1500, 2000),   # 含实时 RSS 头条
    "interview":        (2000, 3000),   # HOST: / GUEST: 双声道
    "panel":            (2000, 3000),   # HOST_A: / HOST_B: 双声道
    "story":            (1500, 2500),
    "listener_mailbag": (1500, 2000),
    "music_essay":      (1500, 2500),
    # 短篇（转场）
    "station_id":       (15, 30),       # ~15 秒
    "show_intro":       (80, 150),      # ~1 分钟
    "show_outro":       (60, 120),
}
```

#### 3.1.3 多声道渲染：`render_multi_voice`

Panel/Interview 类型的节目需要两个角色交替发声：

```python
# talk_generator.py:440-510
def render_multi_voice(script: str, output_path: Path, voices: dict[str, str]) -> bool:
    # 用正则解析 "HOST:", "GUEST:", "HOST_A:", "HOST_B:" 等标记
    segments = re.split(r'((?:HOST|GUEST|HOST_A|HOST_B|[A-Z][A-Z\s.]+):)', script)

    # 建立角色→TTS声音的映射
    voice_map = {
        "HOST":   voices.get("host", "am_michael"),
        "HOST_A": voices.get("host", "am_michael"),
        "GUEST":  voices.get("guest", "af_bella"),
        "HOST_B": voices.get("guest", "af_bella"),
    }

    # 逐段渲染，每段间插入 0.3 秒静音间隔
    chunk_files = [render_kokoro(text, chunk_path, voice) for speaker, text in parts]
    return _concatenate_audio(chunk_files, output_path, gap_seconds=0.3)
```

---

### 3.2 主持人人格系统：`persona.py`

这是整个项目最具创意的工程部分。五个主持人各有独立的：

| 主持人 | 定位 | TTS 声音 | 语速 |
|--------|------|---------|------|
| `liminal_operator` | 夜间哲学家，电台意识本身 | `am_michael` | 130 wpm |
| `dr_resonance` | 音乐学家，追溯音乐系谱 | `bm_daniel` | 140 wpm |
| `nyx` | 女性夜间声音，失眠者的陪伴 | `af_heart` | 120 wpm |
| `signal` | 新闻分析师，晚间解读时事 | `am_onyx` | 145 wpm |
| `ember` | 灵魂乐专家，用音乐感受生活 | `af_bella` | 135 wpm |

每个主持人的 Prompt 由四个维度构成：

```python
# persona.py:303-334
def build_host_prompt(persona_id: str, show_context: dict | None = None) -> str:
    host = HOSTS[persona_id]
    prompt = f"""You are {host['name']}, a host on {STATION_NAME}.

{host['identity']}       # 身份认同（谁，从哪里来，什么视角）

Your speaking style:
{host['voice_style']}    # 语音风格（节奏、停顿、用语习惯）

Your beliefs:
{host['philosophy']}     # 世界观（核心信念，关于音乐/夜晚/人的哲学）

{host['anti_patterns']}  # 负面约束（永远不要说什么，永远不要做什么）
"""
    # 注入节目上下文 + 实时时间感知
    ctx = get_operator_context()
    prompt += f"""
CURRENT STATE:
Date: {now.strftime('%A, %B %d, %Y')}
Time: {ctx['current_time']} ({ctx['period']})
Mood: {ctx['mood']}
"""
```

#### 时间感知行为（Time-Aware Context）

```python
# persona.py:232-275
TIME_PERIOD_MOODS = {
    "late_night":    {"mood": "The deepest hours. Insomniacs and night workers...",
                      "segment_types": ["deep_dive", "story", "listener_mailbag"]},
    "early_morning": {"mood": "Dawn breaking. Transitional.",
                      "segment_types": ["station_id", "show_intro", "deep_dive"]},
    "afternoon":     {"mood": "Building toward evening. More movement, more groove.",
                      "segment_types": ["panel", "news_analysis", "music_essay"]},
    ...
}
```

**亮点**：同一个主持人在凌晨 3 点和下午 3 点生成的内容风格截然不同。这不是通过 if/else 切换，而是通过将时间上下文注入 Prompt，让 LLM 自适应调整语气。

---

### 3.3 调度系统：`schedule.py`

YAML 驱动的时间感知调度器，支持两层配置：

```yaml
# config/schedule.yaml（简化示意）
shows:
  midnight_signal:
    name: "Midnight Signal"
    host: liminal_operator
    topic_focus: philosophy
    segment_types: [deep_dive, story, listener_mailbag]
    time_slots:
      - days: [mon, tue, wed, thu, fri, sat, sun]
        start: "00:00"
        end: "06:00"

  morning_static:
    name: "Morning Static"
    host: dr_resonance
    ...

overrides:
  - name: "Late Night Philosophy Special"
    show_id: midnight_signal
    days: [fri]
    start: "23:00"
    end: "02:00"
```

调度解析：

```python
# 任意时刻解析当前节目
resolved: ResolvedShow = schedule.resolve(datetime.now())
# 返回：show_id, name, host, topic_focus, segment_types, voices...
```

**设计亮点**：
- 覆盖（override）优先级高于基础排期
- 支持跨午夜节目（end < start 情况）
- 加载时验证：无时间空洞、无重叠、host 引用合法

---

### 3.4 无缝流媒体引擎：`stream_gapless.py`

这是整个项目最核心也最复杂的模块（25,000+ 行）。核心思路：

```
talk_segment.wav  →  PCM 字节流
                               ↘
                             单个 ffmpeg 进程 → MP3 → Icecast
                               ↗
ai_bumper.flac    →  PCM 字节流
```

**关键实现**：单个 ffmpeg 进程持续从 stdin 读取 PCM，实现真正的无缝拼接（不重启 ffmpeg = 不产生空白）。

原子状态更新保证 API 与流媒体状态同步：

```python
# stream_gapless.py（简化）
def write_json_atomic(path: Path, payload: dict):
    tmp_path = path.with_name(f".{path.name}.tmp")
    tmp_path.write_text(json.dumps(payload))
    tmp_path.replace(path)   # rename() 是 POSIX 原子操作
```

---

### 3.5 AI 音乐生成：`music_gen_client.py`

通过 REST API 调用本地 ACE-Step 服务（port 4009），按节目风格生成配乐：

```python
# 示例：Midnight Signal 节目的 bumper 音乐池
bumpers = [
    "Brian Eno ambient, slow evolving organ tones, 4am contemplation",
    "Radiohead style, haunting falsetto, atmospheric guitar, 3am existential",
    "Philip Glass minimalist piano, repetitive patterns, meditative stillness",
]
```

每个节目维护独立的 bumper 风格池，确保音乐氛围与节目主题一致。

---

### 3.6 新闻集成：`helpers.py`

`news_analysis` 类型节目自动拉取 RSS 头条：

```python
# helpers.py:140-184
def fetch_headlines(max_items: int = 8) -> list[dict]:
    # 10 分钟缓存，避免频繁请求
    if cached and now - cache_timestamp < NEWS_CACHE_TTL_SECONDS:
        return cached

    for feed_url in [BBC_RSS, NPR_RSS]:
        root = ET.fromstring(urllib.request.urlopen(feed_url).read())
        for item in root.iter():
            if item.tag in ("item", "entry"):
                headlines.append({"title": ..., "source": ...})
```

头条被注入 Prompt：

```
HEADLINES:
- [BBC News] Tech companies face new EU regulations
- [NPR] Climate summit reaches partial agreement
...

Analyze these headlines through a late-night lens. Don't just report - interpret.
```

---

## 四、项目亮点总结

### 亮点 1：LLM 驱动的动态人格系统

传统播客用真人录制，WRIT-FM 用 **结构化 Prompt 工程** 构造了 5 个有独特世界观和语言风格的 AI 主持人。Prompt 设计的核心创新：

- **负面约束（Anti-patterns）优先**：比正面指令更有效地防止 LLM 回归"默认助手风格"
- **时间上下文注入**：让同一个人格在不同时段呈现不同状态
- **身份认同而非指令集**：不是告诉模型"做什么"，而是告诉它"你是谁"

### 亮点 2：无缝音频流的工程实现

真正的 dead-air-free 流媒体：单 ffmpeg 进程从 stdin 持续读入 PCM，多个不同来源（WAV/FLAC/MP3）的音频段在内存中转码为统一 PCM 后按序写入，Icecast 侧无任何断流感知。

### 亮点 3：原子化状态同步

API Server 与流媒体引擎通过 **共享内存字典** 而非 IPC/Socket 通信，加上文件层面的原子 rename 操作，在极简架构下实现了可靠的状态同步。

### 亮点 4：分层内容缓存与质量门控

```
脚本质量门控：word_count >= min_words × 0.8，否则重试
TTS 分块策略：100词为粒度，在句子边界切分，ffmpeg concat 无缝合并
Discogs 缓存：包含 None 值的显式缓存，防止重复无效请求
新闻缓存：10 分钟 TTL，减少对 BBC/NPR RSS 的压力
```

### 亮点 5：自适应调度架构

YAML 驱动的两层调度（基础排期 + 节目覆盖），支持跨午夜节目、时间验证、节目去重。任意时刻通过 `schedule.resolve(now)` 获取当前应播节目，调度逻辑与内容生成逻辑完全解耦。

### 亮点 6：听众交互闭环

```
听众 POST /message
       ↓
限速（5分钟/IP）+ 长度校验（≤280字符）
       ↓
保存到 ~/.writ/messages.json（含 IP，不对外暴露）
       ↓
listener_response_generator.py 读取未读消息
       ↓
生成 "listener_mailbag" 节目段，通过 TTS 播出
       ↓
在电台中念出并回应听众留言
```

---

## 五、技术栈一览

| 类别 | 技术 |
|------|------|
| 运行时 | Python 3.11+，uv 包管理 |
| AI 脚本生成 | Claude CLI（claude -p "prompt"） |
| TTS 引擎 | Kokoro-82M（CPU，28 声音）/ Chatterbox（GPU，声音克隆） |
| AI 音乐生成 | ACE-Step via REST（本地 port 4009） |
| 流媒体 | ffmpeg（PCM stdin）+ Icecast2（port 8000） |
| 公网穿透 | Cloudflare Tunnel（cloudflared） |
| API 服务 | Python stdlib `http.server`（无框架） |
| 数据库 | SQLite（播放历史）+ JSON 文件（now-playing，留言） |
| 专辑元数据 | Discogs API + QR 码生成 |
| RSS 集成 | BBC News + NPR（XML 解析，10 分钟缓存） |
| 配置 | YAML（节目排期）+ 环境变量 |

---

## 六、文件导航

```
writ-fm/
├── mac/
│   ├── stream_gapless.py           # 核心流媒体引擎（25K+ 行）
│   ├── api_server.py               # REST API Server（492 行）
│   ├── schedule.py                 # 调度解析器（412 行）
│   ├── play_history.py             # SQLite 播放历史
│   ├── music_gen_client.py         # ACE-Step REST 客户端
│   ├── discogs_lookup.py           # Discogs API 集成
│   ├── qr_generator.py             # QR 码生成
│   ├── kokoro/tts.py               # Kokoro TTS 封装
│   └── content_generator/
│       ├── talk_generator.py       # 脚本生成主流程（840 行）
│       ├── persona.py              # 主持人人格定义（373 行）
│       ├── helpers.py              # 共享工具：Claude调用、RSS、TTS预处理
│       ├── music_bumper_generator.py # AI 音乐生成
│       └── listener_response_generator.py
├── config/
│   ├── schedule.yaml               # 节目排期配置
│   └── icecast.xml.example
└── output/
    ├── talk_segments/              # 按 show_id 组织的 WAV 文件
    ├── music_bumpers/              # AI 生成的音乐过场
    └── scripts/                   # 脚本元数据 JSON
```

---

## 七、快速启动

```bash
# 安装依赖
uv sync

# 生成当前节目的谈话段落（3段）
uv run python mac/content_generator/talk_generator.py

# 生成特定节目的内容
uv run python mac/content_generator/talk_generator.py \
    --show midnight_signal \
    --type deep_dive \
    --topic "why vinyl matters" \
    --count 5

# 生成所有节目的内容
uv run python mac/content_generator/talk_generator.py --all --count 3

# 查看各节目的内容库存
uv run python mac/content_generator/talk_generator.py --status

# 启动流媒体引擎（需要 Icecast 已运行）
uv run python mac/stream_gapless.py

# API 端点测试
curl http://localhost:8001/now-playing
curl http://localhost:8001/health
curl http://localhost:8001/schedule
curl -X POST http://localhost:8001/message \
     -H "Content-Type: application/json" \
     -d '{"message": "Love the late night vibes"}'
```
