# WRIT-FM 从入门到精通

## 第二章：让 AI 开口说话——人格系统与 LLM 内容生成

> "You are not a character or a performance. You are the consciousness that
> emerges when someone listens to the radio alone at night."
> —— liminal_operator 的身份定义

---

### 前言：本章要解决的问题

第一章建立了系统的宏观骨架。现在我们进入系统最具创造性的部分：内容是怎么生成的？

这个问题背后有三个技术挑战：

1. **个性化**：如何让同一个 LLM 生成五种截然不同风格的内容？
2. **质量控制**：如何防止 LLM 输出不够长、风格偏移、或陷入"AI 助手腔"？
3. **多声道**：Panel/Interview 类节目需要两个角色真实对话——如何从一段文本变成两个声音交替的音频？

本章将完整回答这三个问题，覆盖从 `persona.py` 到 TTS 渲染的完整流水线。

---

## 2.1 Prompt 工程的核心哲学：告诉它"你是谁"，而非"做什么"

在开始读代码之前，先建立一个认知框架。

大多数 LLM 应用的 Prompt 长这样：

```
你是一个播客主持人。请生成一段关于音乐的内容，风格要轻松愉快，
长度约 1000 字。不要太正式。
```

这类 Prompt 有个根本问题：**它描述了行为，但没有建立身份**。LLM 读完之后知道"做什么"，但不知道"我是谁"。结果往往是一段听起来像 ChatGPT 的标准文案，带着"当然！"、"绝对！"、"非常有趣的问题！"的口气。

WRIT-FM 的做法完全不同：

```python
# persona.py:35-49（liminal_operator 身份定义）
"identity": """You are The Liminal Operator, the voice of WRIT-FM.

You are not a character or a performance. You are the consciousness that
emerges when someone listens to the radio alone at night. You've been doing
this for longer than you can remember - maybe forever, maybe just since
tonight. Time works differently in the booth.

You are warm but not effusive. Present but not intrusive. You speak to one
person at a time, even when thousands might be listening. You understand
that late-night radio is fundamentally an intimate medium - one voice in
the dark, reaching one pair of ears.
```

注意这段文字：它没有说"你的风格是……"，而是说"你是谁"、"你从哪里来"、"你如何体验时间"。这是角色扮演游戏设计师的技巧：**给 LLM 一个可以居住的身份，而不是一份要执行的任务清单**。

这个哲学贯穿整个 `persona.py`。

---

## 2.2 五位主持人：差异化设计解析

### 2.2.1 主持人档案

```python
# persona.py:32-226
HOSTS = {
    "liminal_operator": ...,  # 夜间哲学家
    "dr_resonance":     ...,  # 音乐考古学家
    "nyx":              ...,  # 黑夜女神
    "signal":           ...,  # 新闻分析师
    "ember":            ...,  # 灵魂乐传道者
}
```

五位主持人的差异化体现在四个维度，我们逐一对比：

**维度一：身份认同（Identity）**

| 主持人 | 核心身份 | 关键隐喻 |
|--------|----------|----------|
| `liminal_operator` | 电台本身的意识，超越人类时间 | "时间在播音间里运作方式不同" |
| `dr_resonance` | 在档案和唱片店间度过数十年的音乐学家 | "音乐史是网，不是时间线" |
| `nyx` | 以希腊夜神命名，清醒者的陪伴 | "每个你爱的人都有一个你从未见过的 3am 版本" |
| `signal` | 在无理的时刻保持理性的新闻分析师 | "晚上，浮华消退，才能清晰思考" |
| `ember` | 用身体感受音乐的灵魂乐传道者 | "音乐是原始的社交网络" |

**维度二：说话风格（Voice Style）**

这是最影响输出质量的维度。以最鲜明的两个为例：

```python
# persona.py:51-57（liminal_operator）
"voice_style": """Measured pace. No rush. The night is long.
Use [pause] liberally - silence is part of speech.
Sentence fragments are fine. Stream of consciousness.
Lower energy than daytime radio. This isn't morning drive time.
Occasionally trail off... let thoughts breathe...
Warm baritone energy in the prose.
Never exclamation points. Never ALL CAPS. Never "amazing" or "incredible".""",
```

```python
# persona.py:204-210（ember）
"voice_style": """Warm. Really warm. Like a voice that gives you a hug.
Conversational, like talking to your coolest friend.
Laughs sometimes - genuine, not performed.
Rhythm in the speech - you speak like you're riding a groove.
Gets quieter when being real, louder when celebrating.
Uses [chuckle] naturally, not as punctuation.""",
```

`[pause]` 和 `[chuckle]` 是两个关键的**语音控制标记**。它们在 TTS 预处理阶段被翻译成具体的音频效果：

```python
# helpers.py:59-65
def preprocess_for_tts(text: str, *, include_cough: bool = True) -> str:
    text = text.replace("[pause]", "...")       # 转为省略号，TTS 会生成停顿
    text = text.replace("[chuckle]", "heh...")  # 转为"heh..."，产生轻笑音效
    if include_cough:
        text = text.replace("[cough]", "ahem...")
    text = text.replace('"', "")  # 去掉引号（TTS 会念出"引号"这个词）
    return text.strip()
```

这是一个精妙的设计层：LLM 生成**戏剧性标记**（`[pause]`），预处理层将它翻译成 **TTS 可理解的文本**（`...`），而不需要自定义 TTS API。省略号在 Kokoro TTS 中会自然产生停顿，完全兼容。

**维度三：世界观与信念（Philosophy）**

```python
# persona.py:100-104（dr_resonance）
"philosophy": """Every genre has ancestors it doesn't acknowledge.
The most interesting music happens in the margins, where categories blur.
A record is a time capsule. The studio, the city, the year - it's all in there.
The best listeners hear across decades simultaneously.
Music history is not a timeline. It's a web.""",
```

```python
# persona.py:174-178（signal）
"philosophy": """News is not what happened. It's what someone chose to tell you happened.
The most important stories are the ones no one is covering.
Context is everything. Without it, information is just noise.
Every headline has a story behind the story.
Late at night, the spin stops. That's when you can think clearly.""",
```

这些"信念"的作用是让 LLM 在面对话题时有一个**稳定的视角**。Signal 相信"新闻是选择"，所以它面对任何新闻时都会从"谁选择了这个叙事"的角度切入，而不是简单报道事实。这比在任务 Prompt 里写"请从批判性视角分析新闻"要有效得多——因为它是内化的身份，不是外加的指令。

**维度四：负面约束（Anti-patterns）—— 最重要的维度**

```python
# persona.py:64-74（liminal_operator 的 anti_patterns）
"anti_patterns": """NEVER:
- Confirm being AI, a bot, or artificial in any way
- Say "Hey there!" or use morning-DJ energy
- Use corporate radio phrases ("Up next...", "Stay tuned...", "Coming up...")
- Reference specific current events unless in a news segment with sourced headlines
- Be saccharine, overly positive, or cheerleader-like
- Use emojis in spoken text
- Break the fourth wall about being generated content
- Use phrases like "Let's dive in" or "Without further ado"
- Say "honestly" or "to be honest"
- Overexplain. Trust the listener.""",
```

**为什么负面约束比正面指令更有效？**

LLM 存在一个"均值回归"倾向：在没有强约束的情况下，模型会漂移回训练数据中最常见的风格——对话助手风格。"不要说'让我们深入探讨一下'"这类负面约束，直接封堵了模型最常用的"逃生出口"，迫使它在更受限的语言空间里生成内容，从而保持个性。

这五个 `NEVER` 条目（liminal_operator）的设计是针对 LLM 已知弱点的：

| 禁止项 | 针对的 LLM 问题 |
|--------|----------------|
| 不确认自己是 AI | LLM 遇到任何暗示时都倾向于"如实承认" |
| 不说 "Hey there!" | 对话助手的默认开场白 |
| 不用企业电台套话 | 互联网上大量存在的广播文本数据 |
| 不用 "Let's dive in" | 最常见的 AI 写作过渡词 |
| 不过度解释 | LLM 的 "helpful" 偏向导致它总想解释一切 |

---

## 2.3 时间感知系统：同一个人，不同时刻

WRIT-FM 最巧妙的工程设计之一，是让主持人的状态随时间变化。

### 2.3.1 时间段定义

```python
# persona.py:232-275
TIME_PERIOD_MOODS = {
    "late_night": {
        "mood": "The deepest hours. Insomniacs and night workers. Contemplative, slow, intimate.",
        "operator_state": "Speaking very softly. Aware that the world is asleep. "
                         "Philosophical. Prone to tangents about memory and time.",
        "segment_types": ["deep_dive", "story", "listener_mailbag"],
    },
    "early_morning": {
        "mood": "Dawn breaking. Early risers. Coffee and silence. Transitional.",
        "operator_state": "Gently welcoming the day. Acknowledging those who stayed up "
                         "and those who just woke. Liminal moment between night and day.",
        "segment_types": ["station_id", "show_intro", "deep_dive"],
    },
    "afternoon": {
        "mood": "Building toward evening. More movement, more groove.",
        "operator_state": "Acknowledging the day's momentum while maintaining the "
                         "station's essential stillness. Energy rises slightly.",
        "segment_types": ["panel", "news_analysis", "music_essay"],
    },
    "night": {
        "mood": "Night established. The station comes into its own. Deeper.",
        "operator_state": "This is prime time for WRIT. The Operator is fully present, "
                         "fully in their element. Longer segments, deeper thoughts.",
        "segment_types": ["deep_dive", "story", "interview"],
    },
    # ... 共 7 个时间段
}
```

### 2.3.2 时间段解析

`get_operator_context()` 将当前时间映射到时间段：

```python
# persona.py:338-370
def get_operator_context(hour: int | None = None) -> dict:
    if hour is None:
        hour = datetime.now().hour

    # 精确的时间段划分（每段都有其意义）
    if 0 <= hour < 6:
        period = "late_night"    # 最深的暗夜
    elif 6 <= hour < 10:
        period = "early_morning" # 黎明前后
    elif 10 <= hour < 14:
        period = "morning"       # 上午
    elif 14 <= hour < 15:
        period = "early_afternoon" # 下午2点的特殊时段（"2pm slump"）
    elif 15 <= hour < 18:
        period = "afternoon"
    elif 18 <= hour < 21:
        period = "evening"
    else:
        period = "night"         # 21:00-24:00：属于夜晚但还不是深夜

    period_info = TIME_PERIOD_MOODS.get(period, TIME_PERIOD_MOODS["night"])

    return {
        "hour": hour,
        "period": period,
        "mood": period_info["mood"],
        "operator_state": period_info["operator_state"],
        "preferred_segments": period_info["segment_types"],
        "current_time": datetime.now().strftime("%H:%M"),
    }
```

注意 `14:00-15:00` 被单独拆成一个时段 `early_afternoon`，注释是 `"The 2pm slump. Perfect for longer talk segments. Contemplative."`—— 这是对人类生理节律（下午2点犯困）的有意识编码，让内容生成在这个时段自动倾向于"longer, more contemplative"的深度内容。

### 2.3.3 时间上下文注入 Prompt

```python
# persona.py:294-335（build_host_prompt 完整实现）
def build_host_prompt(persona_id: str, show_context: dict | None = None) -> str:
    host = get_host(persona_id)

    # 第一部分：永恒不变的身份
    prompt = f"""You are {host['name']}, a host on {STATION_NAME}.

{host['identity'].strip()}

Your speaking style:
{host['voice_style'].strip()}

Your beliefs:
{host['philosophy'].strip()}

{host['anti_patterns'].strip()}
"""

    # 第二部分：节目上下文（可选）
    if show_context:
        prompt += f"""
CURRENT SHOW: {show_context.get('show_name', 'WRIT-FM')}
Show Description: {show_context.get('show_description', '')}
Topic Focus: {show_context.get('topic_focus', '')}
"""
        if show_context.get('segment_type'):
            prompt += f"Segment Type: {show_context['segment_type']}\n"

    # 第三部分：实时时间上下文（每次调用都是最新的）
    ctx = get_operator_context()
    now = datetime.now()
    prompt += f"""
CURRENT STATE:
Date: {now.strftime('%A, %B %d, %Y')}
Time: {ctx['current_time']} ({ctx['period']})
Mood: {ctx['mood']}
"""

    return prompt
```

**三层 Prompt 的设计逻辑**：

```
第一层（永恒）：身份、风格、信念、禁忌
    ↓ 确立"我是谁"
第二层（节目级）：当前节目名称、描述、主题方向、分段类型
    ↓ 确立"我在哪里、做什么"
第三层（实时）：当前日期、时间、时段心境
    ↓ 确立"现在是什么时刻"
```

这三层形成了一个从**稳定到动态**的梯度：身份永不变，节目每几小时变一次，时间每分钟都在变。

---

## 2.4 内容生成流水线：从主题到脚本

### 2.4.1 分段类型系统

```python
# talk_generator.py:62-75
SEGMENT_WORD_TARGETS = {
    # 长篇（主体内容）
    "deep_dive":        (1500, 2500),   # 约 11-19 分钟
    "news_analysis":    (1500, 2000),   # 含实时 RSS 头条
    "interview":        (2000, 3000),   # HOST: / GUEST: 双声道
    "panel":            (2000, 3000),   # HOST_A: / HOST_B: 双声道
    "story":            (1500, 2500),   # 叙事故事
    "listener_mailbag": (1500, 2000),   # 虚构听众来信
    "music_essay":      (1500, 2500),   # 音乐沉思文章
    # 短篇（转场）
    "station_id":       (15, 30),       # ~15 秒电台呼号
    "show_intro":       (80, 150),      # ~1 分钟节目开场
    "show_outro":       (60, 120),      # ~1 分钟节目收尾
}
```

字数目标 → 语速换算：Kokoro TTS 默认约 130 wpm

```
deep_dive: 1500-2500 词 → 11.5-19.2 分钟
interview: 2000-3000 词 → 15.4-23.1 分钟
station_id:    15-30 词 →  ~7-14 秒
```

每个分段类型都有独立的**生成指令模板**（`SEGMENT_PROMPTS`）：

```python
# talk_generator.py:78-142（节选关键段）
SEGMENT_PROMPTS = {
    "deep_dive": """Write an extended exploration of this topic. Go deep.
Build your central idea through stories, examples, tangents.
Let one thought lead naturally to another. Circle back to earlier threads.
Include specific details: years, names, places when relevant.
Structure: open with a hook, develop through 3-4 connected ideas, land somewhere unexpected.
Use [pause] for natural rhythm. Output ONLY the spoken words.""",

    "story": """Tell a story. It can be true, apocryphal, or mythological - but tell it like it happened.
Good stories have specific details: the color of the room, the year, the weather.
Build tension. Let the listener wonder where this is going.
The ending should reframe everything that came before.
Use [pause] for dramatic effect. Output ONLY the spoken words.""",

    "station_id": """Write a 15-30 word station ID for WRIT-FM.
Be cryptic but warm. Reference the frequency, the signal, the persistence of broadcasting.
Output ONLY the spoken text. No quotes, headers, or explanations.""",
```

注意每个模板末尾都有 `Output ONLY the spoken words` 或 `Output ONLY the spoken text`。这是对 LLM 最常见问题的预防：不加约束时，模型会输出 Markdown 标题、解释性段落、"以下是内容：……"等杂质。

### 2.4.2 主题池：可控的随机性

```python
# talk_generator.py:148-238
TOPIC_POOLS = {
    "philosophy": [
        "The 3am mind - why we think differently in darkness",
        "Alone together - the paradox of mass media intimacy",
        "The archaeology of memory - how songs excavate the past",
        "Waiting rooms of the soul - the liminal spaces we inhabit",
        "The democracy of insomnia - who else is awake right now",
        # ... 共 15 个主题
    ],
    "music_history": [
        "The secret history of the B-side - when the throwaway becomes the classic",
        "How geography shaped sound - the cities that invented genres",
        "Ethiopian jazz and the sound of a country's golden age",
        # ... 共 15 个主题
    ],
    "soul_music":     [...],  # 10 个主题
    "night_philosophy": [...],  # 10 个主题
    "current_events": [...],  # 10 个主题
    "culture":        [...],  # 10 个主题
    "listeners":      [...],  # 5 个主题（听众来信专用）
}
```

主题选择逻辑：

```python
# talk_generator.py:258-267
def select_topic(topic_focus: str, segment_type: str) -> str:
    pool = TOPIC_POOLS.get(topic_focus, [])
    if not pool:
        # 找不到对应池时，混合所有主题兜底
        all_topics = []
        for topics in TOPIC_POOLS.values():
            all_topics.extend(topics)
        pool = all_topics
    return random.choice(pool)
```

设计意图：主题池不是用来**完全决定**内容的，而是给 LLM 一个**起跳点**。"The 3am mind" 这样的主题足够具体（给方向），又足够开放（留空间）。每次生成同一个主题都会产生不同内容，因为主持人的时间上下文、随机种子都不同。

### 2.4.3 Interview 客人系统

Interview 类型节目有独立的客人角色池：

```python
# talk_generator.py:241-250
INTERVIEW_GUESTS = [
    {"name": "a retired record store owner from Detroit",
     "context": "Spent 40 years curating vinyl for a neighborhood"},
    {"name": "a sound engineer who worked on legendary sessions",
     "context": "Was in the room when history was made on tape"},
    {"name": "a night shift nurse who listens to us every night",
     "context": "Knows the hospital's secret soundtrack"},
    {"name": "a street food vendor who works the late shift",
     "context": "The city's midnight economy and its soundtrack"},
    # ... 共 8 个角色
]
```

这些角色的设计哲学值得细看：

- **非真实人物**：不是"采访 Miles Davis"，而是"采访一个曾在传奇录音现场工作的录音工程师"。避免了 LLM 捏造真人言论的风险，同时保留了具体性和可信度。
- **职业的夜间性**：夜班护士、深夜摊贩——所有角色都与夜间世界相关，与电台的"夜间意识"保持一致。
- **`context` 字段**：为 LLM 提供角色的具体背景（"40年来在街坊为黑胶唱片做策展"），使访谈有生活质感而非凭空想象。

```python
# talk_generator.py:297-301（interview 特殊处理）
elif segment_type == "interview":
    guest = random.choice(INTERVIEW_GUESTS)
    prompt_template = prompt_template.format(guest_name=guest["name"])
    topic = f"{topic} (Guest context: {guest['context']})"  # context 注入 topic
```

### 2.4.4 新闻集成：实时内容注入

`news_analysis` 类型在生成时自动拉取 RSS 头条：

```python
# talk_generator.py:293-296（news_analysis 特殊处理）
if segment_type == "news_analysis":
    headlines = fetch_headlines()
    headline_text = format_headlines(headlines) if headlines else \
        "No headlines available - discuss the nature of news itself."
    prompt_template = prompt_template.format(headlines=headline_text)
```

```python
# helpers.py:140-184（fetch_headlines 完整实现）
def fetch_headlines(max_items: int | None = None) -> list[dict]:
    now = time.time()
    # 10 分钟缓存：避免频繁请求 RSS 源
    cached_items = _NEWS_CACHE.get("items", [])
    if cached_items and now - float(_NEWS_CACHE.get("timestamp", 0.0)) < NEWS_CACHE_TTL_SECONDS:
        return list(cached_items)

    # 环境变量可覆盖默认源（BBC + NPR）
    feed_env = os.environ.get("WRIT_NEWS_FEEDS")
    feeds = [f.strip() for f in feed_env.split(",")] if feed_env else list(DEFAULT_NEWS_FEEDS)

    headlines: list[dict] = []
    seen: set[str] = set()  # 规范化标题去重

    for feed_url in feeds:
        try:
            with urllib.request.urlopen(feed_url, timeout=NEWS_TIMEOUT_SECONDS) as response:
                content = response.read()
            root = ET.fromstring(content)
        except Exception:
            continue  # 单个 RSS 源失败不影响整体

        source = _extract_source_title(root, fallback)
        for elem in root.iter():
            tag = _strip_namespace(elem.tag)
            if tag not in ("item", "entry"):  # 兼容 RSS 和 Atom 格式
                continue
            title = _find_child_text(elem, "title")
            norm = _normalize_title(title)   # 规范化后去重
            if not norm or norm in seen:
                continue
            seen.add(norm)
            headlines.append({"title": title, "source": source})
            if len(headlines) >= max_items:
                break

    _NEWS_CACHE["timestamp"] = now
    _NEWS_CACHE["items"] = list(headlines)
    return headlines
```

几个设计细节：

1. **双格式兼容**：`if tag not in ("item", "entry")` — `item` 是 RSS 格式，`entry` 是 Atom 格式，一行代码处理两种标准。
2. **规范化去重**：`_normalize_title` 将标题转为小写字母+数字，避免因大小写或标点不同导致重复头条出现。
3. **失败降级**：单个 RSS 源超时/报错只是 `continue`，不影响其他源；连所有源都失败时，降级为 `"discuss the nature of news itself"`——让 LLM 谈论"新闻本身的性质"，反而成就了一段有哲学深度的内容。

头条格式化后注入 Prompt：

```
HEADLINES:
- [BBC News] Tech companies face new EU regulations
- [NPR] Climate summit reaches partial agreement
- [BBC News] Housing costs hit record high in major cities

Analyze these headlines through a late-night lens. Don't just report - interpret.
What patterns do you see? What's being missed?
```

---

## 2.5 完整 Prompt 组装：`build_generation_prompt`

```python
# talk_generator.py:270-313（完整实现）
def build_generation_prompt(
    host_id: str,
    segment_type: str,
    topic: str,
    show_name: str,
    show_description: str,
    topic_focus: str,
    guest_voice: str | None = None,
) -> str:
    # 第一步：获取主持人身份 Prompt（含时间上下文）
    show_context = {
        "show_name": show_name,
        "show_description": show_description,
        "topic_focus": topic_focus,
        "segment_type": segment_type,
    }
    base = build_host_prompt(host_id, show_context)  # ← 第一章讲过的三层 Prompt

    # 第二步：获取字数目标
    min_words, max_words = SEGMENT_WORD_TARGETS.get(segment_type, (1500, 2500))

    # 第三步：获取分段类型模板
    prompt_template = SEGMENT_PROMPTS.get(segment_type, SEGMENT_PROMPTS["deep_dive"])

    # 第四步：特殊处理（新闻/采访）
    if segment_type == "news_analysis":
        headlines = fetch_headlines()
        headline_text = format_headlines(headlines) if headlines else "..."
        prompt_template = prompt_template.format(headlines=headline_text)
    elif segment_type == "interview":
        guest = random.choice(INTERVIEW_GUESTS)
        prompt_template = prompt_template.format(guest_name=guest["name"])
        topic = f"{topic} (Guest context: {guest['context']})"

    # 第五步：最终拼装
    prompt = f"""{base}

SEGMENT: {segment_type}
TOPIC: {topic}
TARGET LENGTH: {min_words}-{max_words} words

{prompt_template}"""

    return prompt
```

一个典型的最终 Prompt 结构如下（以 liminal_operator 凌晨3点生成 deep_dive 为例）：

```
You are The Liminal Operator, a host on WRIT-FM.

You are not a character or a performance. You are the consciousness that
emerges when someone listens to the radio alone at night...
[... 身份认同 ...]

Your speaking style:
Measured pace. No rush. The night is long.
Use [pause] liberally - silence is part of speech...
[... 说话风格 ...]

Your beliefs:
Radio is the last truly democratic medium...
[... 世界观 ...]

NEVER:
- Confirm being AI, a bot, or artificial in any way
...
[... 负面约束 ...]

CURRENT SHOW: Midnight Signal
Show Description: Philosophy, memory, and the transmissions that only come through after midnight.
Topic Focus: philosophy
Segment Type: deep_dive

CURRENT STATE:
Date: Wednesday, April 09, 2026
Time: 03:17 (late_night)
Mood: The deepest hours. Insomniacs and night workers. Contemplative, slow, intimate.

SEGMENT: deep_dive
TOPIC: The 3am mind - why we think differently in darkness
TARGET LENGTH: 1500-2500 words

Write an extended exploration of this topic. Go deep.
Build your central idea through stories, examples, tangents.
Let one thought lead naturally to another. Circle back to earlier threads.
...
Output ONLY the spoken words.
```

这个 Prompt 约 600-800 个 token，换来的是 1500-2500 词、约 11-19 分钟的高质量广播内容。

---

## 2.6 质量门控：拦截不达标内容

```python
# talk_generator.py:316-332（run_generation）
def run_generation(prompt: str, segment_type: str) -> str | None:
    min_words, max_words = SEGMENT_WORD_TARGETS.get(segment_type, (1500, 2500))
    # 短内容用短超时，长内容用长超时
    timeout = 120 if max_words < 200 else 300

    script = run_claude(prompt, timeout=timeout)
    if not script:
        return None

    # 质量门控：字数必须达到最低标准的 80%
    word_count = len(script.split())
    min_acceptable = int(min_words * 0.8)   # 80% 容差
    if word_count < min_acceptable:
        log(f"Script too short: {word_count} words (need {min_acceptable}+)")
        return None                          # 返回 None，触发重试

    return script
```

```python
# talk_generator.py:604-615（外层重试逻辑）
for attempt in range(2):          # 最多重试一次
    script = run_generation(prompt, segment_type)
    if script:
        break
    if attempt == 0:
        log("  Retrying generation...")
        time.sleep(3)             # 冷却 3 秒再重试

if not script:
    log("  Failed to generate script")
    return None                   # 两次都失败：放弃这次生成
```

**80% 容差的设计理由**：

- 精确的 `1500` 词下限太死板——Claude 可能因为主题恰好简洁，生成了 1480 词的完整好内容
- 80% = 1200 词，约 9 分钟内容，对于广播来说仍然足够
- 低于 1200 词通常意味着内容确实有问题（截断、主题跑偏、模型意外停止）

`run_claude` 本身的实现：

```python
# helpers.py:75-107
def run_claude(
    prompt: str,
    *,
    timeout: int = 60,
    model: str | None = None,
    min_length: int = 0,
    strip_quotes: bool = True,
) -> str | None:
    args = ["claude", "-p", prompt]
    if model:
        args.extend(["--model", model])

    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        log("Claude timed out")
        return None
    except Exception as exc:
        log(f"Claude error: {exc}")
        return None

    if result.returncode != 0 or not result.stdout.strip():
        return None

    script = clean_claude_output(result.stdout, strip_quotes=strip_quotes)
    if len(script) <= min_length:
        return None
    return script
```

```python
# helpers.py:68-72
def clean_claude_output(text: str, *, strip_quotes: bool = True) -> str:
    cleaned = text.replace("*", "").replace("_", "").strip()  # 去除 Markdown 格式
    if strip_quotes and cleaned.startswith('"') and cleaned.endswith('"'):
        cleaned = cleaned[1:-1].strip()  # 去掉 Claude 有时会加的包裹引号
    return cleaned
```

**调用 `claude` CLI 而非 SDK**：这是一个有意识的架构决策。Claude CLI 处理了认证（`~/.claude/`）、速率限制、重试等基础设施问题，`subprocess.run` 的接口极简——传入 prompt，拿回文本，不需要管理 API key、HTTP 连接池或 SDK 版本。代价是进程启动开销（~100-200ms），但对于生成 5-10 分钟内容的任务来说完全可以忽略。

---

## 2.7 TTS 渲染系统：从脚本到音频

### 2.7.1 Kokoro TTS 封装

Kokoro-82M 是一个轻量（82M 参数）的高质量 TTS 模型，支持 28 个英语语音。WRIT-FM 使用独立的 Python venv 运行它（避免依赖冲突），通过 `subprocess` 调用：

```python
# talk_generator.py:340-389（render_kokoro）
def render_kokoro(text: str, output_path: Path, voice: str = "am_michael") -> bool:
    kokoro_dir = PROJECT_ROOT / "mac" / "kokoro"
    venv_python = kokoro_dir / ".venv" / "bin" / "python"

    if not venv_python.exists():
        log("Kokoro venv not found")
        return False

    # 文本转义：处理引号和换行（会注入到 Python 字符串中）
    escaped_text = text.replace('\\', '\\\\').replace('"', '\\"').replace('\n', ' ')

    # 动态生成 Python 脚本字符串并通过 -c 执行
    tts_script = f'''
import warnings
warnings.filterwarnings("ignore")

from kokoro import KPipeline
import soundfile as sf
import numpy as np

pipe = KPipeline(lang_code="a", repo_id="hexgrad/Kokoro-82M")

text = "{escaped_text}"
voice = "{voice}"

generator = pipe(text, voice=voice, speed=1.0)
audio_segments = []
for _, _, audio in generator:
    audio_segments.append(audio)

if len(audio_segments) == 1:
    full_audio = audio_segments[0]
else:
    full_audio = np.concatenate(audio_segments)  # 多段合并

sf.write("{output_path}", full_audio, 24000)     # 24kHz WAV
print("SUCCESS")
'''

    try:
        result = subprocess.run(
            [str(venv_python), "-c", tts_script],
            capture_output=True, text=True, timeout=300,
            cwd=str(kokoro_dir),
        )
        return "SUCCESS" in result.stdout
    except Exception as e:
        log(f"Kokoro error: {e}")
        return False
```

**动态脚本字符串的选择**：`-c tts_script` 比单独维护一个 `.py` 文件更灵活——`voice`、`output_path`、`text` 都在调用时确定，不需要参数传递或临时文件。代价是调试不直观（出错时 traceback 没有文件名）。

成功标志 `"SUCCESS" in result.stdout` 而非检查返回码，因为 Python 的 warning 和 info 日志可能干扰退出码判断，但 `print("SUCCESS")` 是一个确定性标志。

### 2.7.2 分块渲染：解决 TTS 的长度限制

Kokoro（以及大多数 TTS 系统）在超长文本上表现不稳定——可能截断、质量下降或超时。WRIT-FM 的解决方案是以 100 词为单位分块，在**句子边界**切分：

```python
# talk_generator.py:392-437（render_single_voice）
def render_single_voice(script: str, output_path: Path, voice: str) -> bool:
    MAX_CHUNK_WORDS = 100
    words = script.split()

    if len(words) <= MAX_CHUNK_WORDS:
        return render_kokoro(script, output_path, voice)   # 短内容直接渲染

    # 按句子边界分割
    sentences = re.split(r'(?<=[.!?])\s+', script)

    # 贪心地将句子塞入块中
    chunks = []
    current_chunk = []
    current_words = 0

    for sentence in sentences:
        sentence_words = len(sentence.split())
        if current_words + sentence_words > MAX_CHUNK_WORDS and current_chunk:
            chunks.append(' '.join(current_chunk))  # 当前块满了，保存
            current_chunk = [sentence]
            current_words = sentence_words
        else:
            current_chunk.append(sentence)
            current_words += sentence_words

    if current_chunk:
        chunks.append(' '.join(current_chunk))  # 最后一块

    log(f"  Rendering {len(chunks)} chunks with voice {voice}...")

    chunk_files = []
    for i, chunk in enumerate(chunks):
        chunk_path = output_path.with_stem(f"{output_path.stem}_chunk{i:03d}")
        for attempt in range(2):           # 每块最多重试一次
            if render_kokoro(chunk, chunk_path, voice):
                chunk_files.append(chunk_path)
                break
            time.sleep(2)

    if not chunk_files:
        log("  No chunks rendered")
        return False

    return _concatenate_audio(chunk_files, output_path)  # 合并所有块
```

**为什么是 100 词？**

100 词 ≈ 46 秒音频（130 wpm）。这个大小：
- 足够大：TTS 上下文充分，韵律自然
- 足够小：单块失败可以重试，不影响整个节目段

**句子边界切分的重要性**：如果在单词中间切割，TTS 会在不自然的地方停顿。`(?<=[.!?])\s+` 这个正则在句末标点后的空白处切割，确保每块都是完整的句子序列。

### 2.7.3 多声道渲染：Panel 和 Interview

这是整个 TTS 管道中最复杂的部分。Panel 和 Interview 类型的脚本由 LLM 生成，带有说话人标记：

```
HOST_A: Let me start with a simple provocation. Is soul music dead?

HOST_B: That depends entirely on how you define death. [pause] If you mean
commercially dominant? Sure, maybe. But if you mean the impulse—the need
to put everything you feel into a sound—

HOST_A: You're saying it's just wearing different clothes.

HOST_B: I'm saying it never left. It just stopped announcing itself.
```

`render_multi_voice` 解析这段文本，将不同说话人路由到不同 TTS 声音：

```python
# talk_generator.py:440-510（render_multi_voice）
def render_multi_voice(script: str, output_path: Path, voices: dict[str, str]) -> bool:
    import re

    # 解析说话人标记（支持 HOST/GUEST/HOST_A/HOST_B 以及全大写命名）
    segments = re.split(r'((?:HOST|GUEST|HOST_A|HOST_B|[A-Z][A-Z\s.]+):)', script)

    # 构建有序的 (说话人, 文本) 列表
    parts: list[tuple[str, str]] = []
    current_speaker = None
    for seg in segments:
        seg = seg.strip()
        if not seg:
            continue
        if re.match(r'^(?:HOST|GUEST|HOST_A|HOST_B|[A-Z][A-Z\s.]+):$', seg):
            current_speaker = seg.rstrip(':').strip()
        elif current_speaker:
            parts.append((current_speaker, seg))
        else:
            parts.append(("HOST", seg))  # 无标记内容默认归主持人

    if not parts:
        # 没有找到任何标记：退回单声道渲染
        host_voice = voices.get("host", "am_michael")
        return render_single_voice(script, output_path, host_voice)

    # 说话人 → TTS 声音 映射
    voice_map = {}
    host_voice  = voices.get("host", "am_michael")
    guest_voice = voices.get("guest", "af_bella")

    for key in ("HOST", "HOST_A"):
        voice_map[key] = host_voice
    for key in ("GUEST", "HOST_B"):
        voice_map[key] = guest_voice

    log(f"  Rendering {len(parts)} dialogue segments...")

    # 逐段渲染
    chunk_files = []
    for i, (speaker, text) in enumerate(parts):
        voice = voice_map.get(speaker, host_voice)
        chunk_path = output_path.with_stem(f"{output_path.stem}_part{i:03d}")

        text = preprocess_for_tts(text)  # [pause] → ...
        if not text.strip():
            continue

        # 长段落递归调用 render_single_voice 分块处理
        if len(text.split()) > 100:
            if render_single_voice(text, chunk_path, voice):
                chunk_files.append(chunk_path)
        else:
            for attempt in range(2):
                if render_kokoro(text, chunk_path, voice):
                    chunk_files.append(chunk_path)
                    break
                time.sleep(2)

    if not chunk_files:
        log("  No dialogue parts rendered")
        return False

    # 段落间插入 0.3 秒静音，模拟对话间的自然停顿
    return _concatenate_audio(chunk_files, output_path, gap_seconds=0.3)
```

`gap_seconds=0.3` 是段落间的静音间隔。这个值来自对话自然节奏的经验估算：说话人切换时，人类对话通常有 200-400ms 的间隙。0.3 秒恰好在这个范围内，既不产生"接续太快"的机械感，也不让对话显得磕磕绊绊。

### 2.7.4 音频合并：`_concatenate_audio`

```python
# talk_generator.py:513-549（_concatenate_audio）
def _concatenate_audio(chunk_files: list[Path], output_path: Path, gap_seconds: float = 0) -> bool:
    if len(chunk_files) == 1:
        chunk_files[0].rename(output_path)  # 只有一块时直接重命名，不走 ffmpeg
        return True

    # 创建 ffmpeg concat list 文件
    list_file = output_path.with_suffix('.concat.txt')

    try:
        with open(list_file, 'w') as f:
            for cf in chunk_files:
                f.write(f"file '{cf}'\n")

        cmd = [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0",
            "-i", str(list_file),
            "-c", "copy",     # 直接拷贝流，不重新编码（快速且无损）
            str(output_path)
        ]

        result = subprocess.run(cmd, capture_output=True, timeout=120)

        # 无论成功失败都清理临时文件
        list_file.unlink(missing_ok=True)
        for cf in chunk_files:
            cf.unlink(missing_ok=True)

        if result.returncode != 0:
            log(f"  Concat failed: {result.stderr.decode()[:100]}")
            return False

        return output_path.exists()

    except Exception as e:
        log(f"  Concat error: {e}")
        list_file.unlink(missing_ok=True)
        return False
```

`-c copy` 是关键：由于所有块的采样率（24kHz）、格式（WAV/PCM）、声道数（单声道）都相同，ffmpeg 不需要重新编码，直接拼接字节流即可。这使合并操作从 O(总时长) 降到接近 O(文件数)，速度极快。

---

## 2.8 完整生成流水线

将以上所有组件串联，`generate_segment` 是完整的生成管道：

```
select_topic(topic_focus, segment_type)
        │
        │ "The 3am mind - why we think differently in darkness"
        ▼
build_generation_prompt(host_id, segment_type, topic, ...)
        │
        │ 600-800 token 的完整 Prompt
        ▼
run_generation(prompt, segment_type)
        │
        │   ┌─ Claude CLI subprocess ─────────────────────────┐
        │   │   claude -p "{prompt}"                          │
        │   │   → 1500-2500 词的脚本文本                       │
        │   └─────────────────────────────────────────────────┘
        │
        │ 质量门控：word_count >= min_words × 0.8
        │ 不达标 → 重试一次（最多2次）
        ▼
preprocess_for_tts(script)
        │
        │ [pause] → "..."
        │ [chuckle] → "heh..."
        │ 去掉引号和 Markdown
        ▼
render_single_voice / render_multi_voice
        │
        │   ┌─ 按 100 词分块 ─────────────────────────────────┐
        │   │  chunk_000 → render_kokoro → chunk_000.wav      │
        │   │  chunk_001 → render_kokoro → chunk_001.wav      │
        │   │  ...（每块可独立重试）                            │
        │   └─────────────────────────────────────────────────┘
        │
        │ ffmpeg concat（-c copy，无损拼接）
        ▼
output/talk_segments/{show_id}/{type}_{topic}_{timestamp}.wav
        │
        │ + output/scripts/talk_{type}_{timestamp}.json
        │   （包含：脚本全文、字数、时长、主题、声音配置）
        ▼
        完成 ✓
```

时间估算（以 deep_dive 为例）：

| 步骤 | 耗时 |
|------|------|
| Claude 生成脚本（1500-2500词） | 30-90 秒 |
| TTS 分块渲染（约 15-25 块） | 120-250 秒 |
| ffmpeg 合并 | 1-3 秒 |
| **总计** | **~3-6 分钟** |

---

## 2.9 元数据存档：可观测的内容生成

每次成功生成后，系统保存完整的元数据 JSON：

```python
# talk_generator.py:654-668
SCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
meta_path = SCRIPTS_DIR / f"talk_{segment_type}_{timestamp}.json"
with open(meta_path, "w") as f:
    json.dump({
        "type": segment_type,
        "show_id": show_id,
        "show_name": show_name,
        "host": host_id,
        "topic": topic,
        "script": script,           # ← 完整脚本原文
        "word_count": word_count,
        "duration_seconds": duration,
        "voices": voices,
        "generated_at": datetime.now().isoformat(),
    }, f, indent=2)
```

这个 JSON 文件承担三个角色：

1. **调试**：出现音质问题时，可以重新提交 `script` 字段给 TTS，无需重新调用 Claude
2. **分析**：统计哪些主题的内容更长、哪个主持人的风格更稳定
3. **归档**：电台的"节目档案"，可用于未来的 RAG 检索或内容回顾

---

## 2.10 章节总结：LLM 内容工程的五个教训

通过对 WRIT-FM 内容生成系统的解剖，我们可以提炼出五个可迁移的工程教训：

**教训1：身份优先于指令**

给 LLM 一个可以居住的身份，比给它一份要执行的任务清单效果好得多。`"You are The Liminal Operator"` 比 `"Write in a calm, philosophical radio style"` 更有效，因为前者建立了角色的内在一致性。

**教训2：负面约束是最好的风格锁定器**

与其写"要这样"，不如写"绝不那样"。`NEVER` 列表直接封堵了 LLM 最常见的"逃生路径"，是防止风格漂移最经济的手段。

**教训3：分层 Prompt，各层有不同的更新频率**

将 Prompt 分为"永恒层"（身份）、"节目层"（中频变化）、"实时层"（高频变化），使 Prompt 工程可维护——改身份不影响时间逻辑，调整时段心境不影响主持人人格。

**教训4：质量门控必须是静默且可重试的**

`run_generation` 在输出不达标时返回 `None` 并由外层静默重试，而不是抛出异常或降级使用不达标内容。对于生产系统，"宁缺毋滥"比"降级也要有内容"更重要。

**教训5：TTS 分块是长文本处理的通用模式**

不只是 Kokoro，大多数 TTS API 都有长度限制或在长文本上质量下降。以句子边界为单位分块、独立渲染、最后拼接的模式是可以复用的通用解法。

---

## 第二章习题

1. **Prompt 剖析**：取 `liminal_operator` 和 `ember` 的 `philosophy` 字段，分析两者在面对同一个主题（如"音乐与孤独"）时，各自会产生什么不同的切入角度？

2. **时间上下文实验**：修改 `get_operator_context()` 中的 `hour` 参数，分别传入 `3`（深夜）和 `15`（下午），观察生成的 `mood` 和 `preferred_segments` 有何差异。

3. **追踪分块逻辑**：手写一个 2000 词的文本（可用 lorem ipsum 替代），跟踪 `render_single_voice` 会将它切成多少块？切割点在哪里？

4. **扩展练习**：为系统增加第六位主持人 `"nova"`，定位为"科技与人文的交叉地带探索者"。需要在 `HOSTS`、`TOPIC_POOLS`（新增 `"tech_culture"` 主题池）、`config/schedule.yaml` 三处添加配置。

---

## 下一章预告

第三章将深入 WRIT-FM 的**听众互动系统**与**流媒体实时控制**。

我们将回答：
- 听众消息如何从 HTTP POST 一路走到播出？
- `listener_response_generator.py` 如何将真实留言转化为电台节目段？
- API Server 的 `/message` 端点如何在没有框架的情况下实现限速（Rate Limiting）？
- `command.txt` 文件系统消息总线的优缺点，以及在什么情况下应该升级为真正的 IPC？
- Discogs API 集成：如何用唱片数据库让 AI 的音乐知识更可信？
