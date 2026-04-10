#!/usr/bin/env python3
"""
WRIT-FM Talk Segment Generator

Generates long-form talk show content for the talk-first radio format.
Uses Claude CLI for scripts and Kokoro TTS for rendering.

Segment types:
  Long-form (primary content, 1500-3000 words):
    deep_dive       - Extended single-topic exploration
    news_analysis   - Current events through late-night lens (uses RSS headlines)
    interview       - Simulated interview with historical/fictional figure
    panel           - Two hosts discuss topic from different angles
    story           - Narrative storytelling, true stories from music/culture
    listener_mailbag - Invented listener letters + responses
    music_essay     - Extended essay on artist/album/genre

  Short-form (transitions):
    station_id      - 15-30 word station identification
    show_intro      - 80-150 word show opening
    show_outro      - 60-120 word show closing

Usage:
    uv run python talk_generator.py                                # Current show
    uv run python talk_generator.py --show midnight_signal --count 5
    uv run python talk_generator.py --type deep_dive --topic "why vinyl matters"
    uv run python talk_generator.py --all --count 3                # 3 per show
"""

# 这段文件头说明的是本模块的整体职责。
# 完整解释：
# - 这个脚本负责为 WRIT-FM 生成“可播出的 talk 内容”。
# - 上游用 Claude CLI 生成文稿，下游用 Kokoro TTS 渲染音频。
# - 它既能生成长篇主内容，也能生成短篇过场内容。
# - 最终产物包括：
#   1. `output/talk_segments/<show_id>/` 下的 WAV 音频
#   2. `output/scripts/` 下的脚本元数据 JSON

from __future__ import annotations

# 命令行参数解析。
import argparse
# 元数据读写。
import json
# 环境变量和路径拼接等基础能力。
import os
# 随机选 topic、guest、segment type。
import random
# 调用外部命令，如 Kokoro Python 进程、ffmpeg、ffprobe。
import subprocess
# CLI 退出码。
import sys
# 重试等待、节流。
import time
# 本文件里虽然只少量使用 dataclass，但保留导入以支持结构化数据扩展。
from dataclasses import dataclass
# 生成时间戳、记录生成时间。
from datetime import datetime
# 路径处理。
from pathlib import Path

# 把当前目录加入 `sys.path`，方便直接 import 同目录里的 helpers / persona。
sys.path.insert(0, str(Path(__file__).parent))

# 导入公共工具：
# - `log`: 统一日志输出
# - `preprocess_for_tts`: 把脚本清洗成更适合 TTS 的文本
# - `fetch_headlines` / `format_headlines`: 生成新闻类 segment 时获取和格式化头条
# - `run_claude`: 调用 Claude CLI
from helpers import log, preprocess_for_tts, fetch_headlines, format_headlines, run_claude

# 计算项目根目录。
PROJECT_ROOT = Path(__file__).resolve().parents[2]
# 节目排期文件路径。
SCHEDULE_PATH = PROJECT_ROOT / "config" / "schedule.yaml"
# talk 音频输出目录。
OUTPUT_DIR = PROJECT_ROOT / "output" / "talk_segments"
# 脚本和元数据输出目录。
SCRIPTS_DIR = PROJECT_ROOT / "output" / "scripts"

# 加入 `mac/` 路径，导入 schedule 模块。
sys.path.insert(0, str(PROJECT_ROOT / "mac"))
from schedule import load_schedule, StationSchedule

# 再次确保当前目录在导入路径里，供 persona 模块导入。
sys.path.insert(0, str(Path(__file__).parent))
from persona import HOSTS, get_host, build_host_prompt, STATION_NAME

# =============================================================================
# SEGMENT TYPE DEFINITIONS
# =============================================================================

SEGMENT_WORD_TARGETS = {
    # 长篇内容：节目主体，通常是主 talk 内容。
    "deep_dive": (1500, 2500),
    "news_analysis": (1500, 2000),
    "interview": (2000, 3000),
    "panel": (2000, 3000),
    "story": (1500, 2500),
    "listener_mailbag": (1500, 2000),
    "music_essay": (1500, 2500),
    # 短篇内容：开场、台呼、收尾等过场段。
    "station_id": (15, 30),
    "show_intro": (80, 150),
    "show_outro": (60, 120),
}

# `SEGMENT_PROMPTS` 是每种 segment 的“任务级提示词模板”。
# 这些模板不会单独使用，而是会拼接在 persona 系统 prompt 后面，形成最终生成 prompt。
# 每个模板都在约束：
# - 内容目标
# - 叙事结构
# - 输出格式
# - 是否使用对话标签
# - 是否允许使用 [pause]
SEGMENT_PROMPTS = {
    # 作用：
    # - 让模型围绕一个主题做长篇深入展开
    # - 要求通过故事、例子和思路分叉自然推进
    # - 强调“开头钩子 -> 多层展开 -> 意外落点”的结构
    # 中文要点翻译：
    # - 围绕主题做深入探索
    # - 让一个想法自然通向下一个想法
    # - 尽量给出具体细节，例如年份、名字、地点
    # - 只输出可朗读文本
    "deep_dive": """Write an extended exploration of this topic. Go deep.
Build your central idea through stories, examples, tangents.
Let one thought lead naturally to another. Circle back to earlier threads.
Include specific details: years, names, places when relevant.
Structure: open with a hook, develop through 3-4 connected ideas, land somewhere unexpected.
Use [pause] for natural rhythm. Output ONLY the spoken words.""",

    # 作用：
    # - 让模型把实时头条转成“深夜电台视角的分析”
    # - 不是播新闻摘要，而是分析模式、遗漏和更深层主题
    # 中文要点翻译：
    # - 从深夜视角解读新闻标题
    # - 不只是报道，要解释
    # - 追问白天主播不会问的问题
    # - 保持思考性，而不是情绪化热评
    "news_analysis": """Analyze these headlines through a late-night lens.
Don't just report - interpret. What patterns do you see? What's being missed?
Connect current events to deeper themes. Ask the questions daytime anchors don't.
Be thoughtful, not reactive. Skeptical but not cynical.

HEADLINES:
{headlines}

Use [pause] for natural rhythm. Output ONLY the spoken words.""",

    # 作用：
    # - 生成模拟访谈稿
    # - 强制输出 `HOST:` / `GUEST:` 标签，供多声道渲染使用
    # 中文要点翻译：
    # - 主持人与一个虚构/复合人物对谈
    # - 对话要自然，有打断、岔开和惊喜
    # - 不得模仿真实在世人物
    # - 只输出口语对话
    "interview": """Write a simulated interview where you (the host) talk with {guest_name}.
Format with HOST: and GUEST: markers on separate lines.
The guest is a fictional/composite character, not a real living person being impersonated.
The conversation should feel natural - interruptions, tangents, moments of surprise.
Build to genuine insight or revelation.
Use [pause] for natural rhythm. Output ONLY the spoken dialogue.""",

    # 作用：
    # - 生成双主持人圆桌讨论
    # - 输出 `HOST_A:` / `HOST_B:` 标签
    # 中文要点翻译：
    # - 两位主持人从不同角度讨论同一主题
    # - 关系是不同观点但相互尊重
    # - 对话要从分歧出发，最后走向复杂度和共同点
    "panel": """Write a discussion between two hosts on this topic.
Format with HOST_A: and HOST_B: markers on separate lines.
They have different perspectives but mutual respect.
The conversation should build - start with disagreement, find nuance, reach unexpected common ground.
Include moments of genuine surprise and humor.
Use [pause] for natural rhythm. Output ONLY the spoken dialogue.""",

    # 作用：
    # - 生成叙事型段落
    # 中文要点翻译：
    # - 讲一个故事，可以是真实、传闻或神话
    # - 细节要具体
    # - 要建立悬念
    # - 结尾要重新定义前文
    "story": """Tell a story. It can be true, apocryphal, or mythological - but tell it like it happened.
Good stories have specific details: the color of the room, the year, the weather.
Build tension. Let the listener wonder where this is going.
The ending should reframe everything that came before.
Use [pause] for dramatic effect. Output ONLY the spoken words.""",

    # 作用：
    # - 生成“虚构听众来信 + 主持人回应”的 mailbag 段落
    # 中文要点翻译：
    # - 虚构 2-3 条听众信息
    # - 每条信息都要有真实感：记忆、问题或情绪
    # - 用温暖、有思考的方式回应
    "listener_mailbag": """Write a segment responding to invented listener messages.
Create 2-3 messages from listeners (with first names and cities).
Each message should touch on something real - a memory, a question, a feeling.
Respond to each with genuine warmth and thoughtfulness.
Format: read the message, then respond. Natural transitions between letters.
Use [pause] for natural rhythm. Output ONLY the spoken words.""",

    # 作用：
    # - 生成音乐随笔，而不是普通乐评
    # 中文要点翻译：
    # - 这不是 review，而是情书、考古和冥想
    # - 必须有具体切口：歌、年份、录音室、合作、流派起源等
    # - 语言既要具体又要有感受力
    "music_essay": """Write an extended essay about music.
This is not a review. It's a love letter, an excavation, a meditation.
Pick a specific angle: a single song, a studio, a year, a collaboration, a genre's birth.
Use vivid, sensory language. Make the listener hear what you're describing.
Be specific with details but universal with feeling.
Use [pause] for natural rhythm. Output ONLY the spoken words.""",

    # 作用：
    # - 生成极短的台呼
    # 中文要点翻译：
    # - 15-30 词
    # - 神秘但温暖
    # - 要提到频率、信号、持续广播等意象
    "station_id": """Write a 15-30 word station ID for WRIT-FM.
Be cryptic but warm. Reference the frequency, the signal, the persistence of broadcasting.
Output ONLY the spoken text. No quotes, headers, or explanations.""",

    # 作用：
    # - 生成节目开场白
    # 中文要点翻译：
    # - 欢迎听众
    # - 设定情绪和时段感
    # - 只提示今晚氛围，不要过度具体剧透后面内容
    "show_intro": """Write an 80-150 word opening for the show.
Welcome listeners. Set the mood. Hint at what's ahead without being specific.
Ground the listener in time and space - what hour is it, what kind of night.
Output ONLY the spoken text.""",

    # 作用：
    # - 生成节目收尾
    # 中文要点翻译：
    # - 感谢陪伴
    # - 承认共同度过的时间
    # - 轻轻提示接下来电台里会发生什么
    "show_outro": """Write a 60-120 word show closing.
Thank the listener for staying. Acknowledge the time spent together.
Hint at what's next on the station. Leave them with something to carry.
Output ONLY the spoken text.""",
}

# =============================================================================
# TOPIC POOLS
# =============================================================================

# `TOPIC_POOLS` 是按主题焦点分类的话题池。
# 节目在没有手动指定 topic 时，会从对应池中随机抽一个题目。
TOPIC_POOLS = {
    "philosophy": [
        "The 3am mind - why we think differently in darkness",
        "Alone together - the paradox of mass media intimacy",
        "The archaeology of memory - how songs excavate the past",
        "Waiting rooms of the soul - the liminal spaces we inhabit",
        "The democracy of insomnia - who else is awake right now",
        "Time as texture - why some hours feel longer than others",
        "The comfort of routine - rituals that hold us together",
        "Nostalgia as navigation - using the past to find the future",
        "The weight of small things - objects that carry meaning",
        "Silence as sound - what we hear when nothing plays",
        "The myth of productivity - what we lose when everything must be useful",
        "Boredom as portal - what happens when we stop filling every moment",
        "The loneliness of crowds versus the company of solitude",
        "Why we tell stories to strangers in the dark",
        "The philosophy of night shifts - what the invisible economy teaches us",
    ],
    "music_history": [
        "The secret history of the B-side - when the throwaway becomes the classic",
        "How geography shaped sound - the cities that invented genres",
        "The lost art of the album sequence - why track order matters",
        "Recording studios as instruments - rooms that shaped decades of music",
        "The sample and the sampled - how old records live in new ones",
        "One-hit wonders who deserved more - careers that should have been",
        "The technology of music - from wax cylinders to streaming algorithms",
        "Regional scenes that never crossed over - local sounds lost to time",
        "Pirate radio - outlaws of the airwaves and the sounds they set free",
        "The golden age of the record shop - archaeology for the ears",
        "How jazz escaped from New Orleans and conquered the world",
        "The birth of electronic music - when machines learned to feel",
        "Ethiopian jazz and the sound of a country's golden age",
        "The DJ as curator - the art of selection and sequence",
        "Vinyl mastering - the physics of grooves and the art of the cut",
    ],
    "current_events": [
        "What the headlines aren't telling you this week",
        "The economy of attention - who benefits when we're distracted",
        "Technology and trust - the crisis nobody's naming",
        "The changing shape of cities after midnight",
        "Climate reports and the language of urgency",
        "The state of journalism at the end of the world",
        "Immigration stories that don't fit the narrative",
        "The education system as a mirror of what we value",
        "Healthcare access and the geography of survival",
        "The gig economy and the myth of freedom",
    ],
    "culture": [
        "The coffee shop as third place - where strangers become regulars",
        "Night shift workers - the invisible economy that keeps everything running",
        "The last video stores - temples to a dying format",
        "Diners at 2am - confessionals with unlimited refills",
        "24-hour establishments - who keeps the lights on and why",
        "The changing meaning of downtown after dark",
        "Bookstores as sanctuaries - the quiet resistance of print",
        "The art of the mix tape - playlists as unsent letters",
        "Street food and the democracy of flavor",
        "Public transportation at night - the bus as equalizer",
    ],
    "soul_music": [
        "What makes a song 'soul' - it's not a genre, it's an approach",
        "The Muscle Shoals sound and the white musicians who played Black",
        "Motown's assembly line of heartbreak",
        "The gospel roots that feed every groove",
        "Curtis Mayfield and the politics of the bassline",
        "Neo-soul and the question of authenticity",
        "The art of the slow jam - why vulnerability needs a groove",
        "Funk as philosophy - Parliament and the mothership connection",
        "Erykah Badu and the church of vibe",
        "Disco's death and resurrection - who killed the dance floor and who brought it back",
    ],
    "night_philosophy": [
        "What the dark knows that the light doesn't",
        "Sleep as surrender - why we resist the thing we need most",
        "Dreams as the radio station of the subconscious",
        "The 4am confession - why truth comes easier in darkness",
        "Nocturnal animals and what they teach us about seeing differently",
        "The history of the night - how humans learned to occupy the dark",
        "Insomnia as unwanted clarity",
        "The night sky before light pollution - what we lost when we lit up the world",
        "Lullabies and the ancient technology of singing someone to sleep",
        "Why creativity peaks after midnight",
    ],
    "listeners": [
        "Letters from the frequency - your messages answered",
        "The songs that changed your lives - listener stories",
        "Questions from the dark - what you've always wanted to know",
        "Dedications and confessions from the inbox",
        "Where are you listening from? - the geography of our audience",
    ],
}

# 访谈类 segment 可选的“嘉宾人设池”。
# 注意这里故意使用虚构 / 复合身份，而不是直接模仿现实中的在世人物。
INTERVIEW_GUESTS = [
    {"name": "a retired record store owner from Detroit", "context": "Spent 40 years curating vinyl for a neighborhood"},
    {"name": "a sound engineer who worked on legendary sessions", "context": "Was in the room when history was made on tape"},
    {"name": "a radio historian", "context": "Studies the golden age of pirate and community radio"},
    {"name": "a jazz archivist from a university collection", "context": "Cataloging a century of forgotten recordings"},
    {"name": "a night shift nurse who listens to us every night", "context": "Knows the hospital's secret soundtrack"},
    {"name": "a former musician who chose to listen instead of play", "context": "Understanding music differently from the audience"},
    {"name": "a street food vendor who works the late shift", "context": "The city's midnight economy and its soundtrack"},
    {"name": "a librarian who specializes in sound recordings", "context": "Preserving voices that time is trying to erase"},
]


# =============================================================================
# CORE GENERATION
# =============================================================================


def select_topic(topic_focus: str, segment_type: str) -> str:
    """Pick a topic from the pool matching the show's focus."""
    # 先按节目的 `topic_focus` 找对应池。
    pool = TOPIC_POOLS.get(topic_focus, [])
    if not pool:
        # 如果该 focus 没配置题库，就退回到“所有题库混合池”。
        all_topics = []
        for topics in TOPIC_POOLS.values():
            all_topics.extend(topics)
        pool = all_topics
    # 从候选池中随机抽一个题目。
    return random.choice(pool)


def build_generation_prompt(
    host_id: str,
    segment_type: str,
    topic: str,
    show_name: str,
    show_description: str,
    topic_focus: str,
    guest_voice: str | None = None,
) -> str:
    """Build the full prompt for content generation."""
    # 先构造节目上下文，这些字段会传入 persona 层，用于拼主持人人设 prompt。
    show_context = {
        "show_name": show_name,
        "show_description": show_description,
        "topic_focus": topic_focus,
        "segment_type": segment_type,
    }
    # 由 persona 层生成基础系统 prompt，里面已经包含：
    # - 主持人身份
    # - 说话风格
    # - 信念
    # - 禁忌表达
    # - 当前时段氛围
    base = build_host_prompt(host_id, show_context)

    # 查出当前 segment 的目标字数范围。
    min_words, max_words = SEGMENT_WORD_TARGETS.get(segment_type, (1500, 2500))

    # 拿到对应的“任务级模板”。
    prompt_template = SEGMENT_PROMPTS.get(segment_type, SEGMENT_PROMPTS["deep_dive"])

    # 处理特殊类型的模板变量和附加上下文。
    if segment_type == "news_analysis":
        # 新闻分析类会额外抓 RSS 头条，并填进 prompt 模板里的 `{headlines}`。
        headlines = fetch_headlines()
        headline_text = format_headlines(headlines) if headlines else "No headlines available - discuss the nature of news itself."
        prompt_template = prompt_template.format(headlines=headline_text)
    elif segment_type == "interview":
        # 访谈类会随机抽一个嘉宾设定，并替换 `{guest_name}`。
        guest = random.choice(INTERVIEW_GUESTS)
        prompt_template = prompt_template.format(guest_name=guest["name"])
        # 同时把更详细的嘉宾背景拼进 topic，给模型更多语义线索。
        topic = f"{topic} (Guest context: {guest['context']})"
    elif segment_type == "panel":
        # Panel uses two hosts
        pass

    # 下面这一大块 f-string 是最终发给 Claude 的完整 prompt。
    # 结构是：
    # - persona 层基础 prompt
    # - 当前 segment 类型
    # - 当前 topic
    # - 目标字数
    # - 当前 segment 的任务模板
    prompt = f"""{base}

SEGMENT: {segment_type}
TOPIC: {topic}
TARGET LENGTH: {min_words}-{max_words} words

{prompt_template}"""

    return prompt


def run_generation(prompt: str, segment_type: str) -> str | None:
    """Run Claude CLI to generate the script."""
    # 根据 segment 类型决定目标字数和超时。
    min_words, max_words = SEGMENT_WORD_TARGETS.get(segment_type, (1500, 2500))
    # 短内容给 120 秒，长内容给 300 秒。
    timeout = 120 if max_words < 200 else 300

    # 调用 Claude CLI 生成脚本。
    script = run_claude(prompt, timeout=timeout)
    if not script:
        return None

    # 质量门禁：
    # 如果结果字数小于目标下限的 80%，则视为生成失败。
    word_count = len(script.split())
    min_acceptable = int(min_words * 0.8)
    if word_count < min_acceptable:
        log(f"Script too short: {word_count} words (need {min_acceptable}+)")
        return None

    return script


# =============================================================================
# TTS RENDERING
# =============================================================================


def render_kokoro(text: str, output_path: Path, voice: str = "am_michael") -> bool:
    """Render text to speech using Kokoro TTS."""
    # Kokoro 运行目录。
    kokoro_dir = PROJECT_ROOT / "mac" / "kokoro"
    # 约定使用该目录下 venv 的 Python 解释器。
    venv_python = kokoro_dir / ".venv" / "bin" / "python"

    if not venv_python.exists():
        log("Kokoro venv not found")
        return False

    # 对文本做最小转义，防止内嵌进 `python -c` 字符串时破坏语法。
    escaped_text = text.replace('\\', '\\\\').replace('"', '\\"').replace('\n', ' ')

    # 这段 `tts_script` 不是 prompt，而是一段要交给 `python -c` 执行的内联 Python 代码。
    # 作用：
    # - 在独立 Python 进程中加载 Kokoro 模型
    # - 合成语音
    # - 保存到 output_path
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
    full_audio = np.concatenate(audio_segments)

sf.write("{output_path}", full_audio, 24000)
print("SUCCESS")
'''

    try:
        # 启动外部 Python 进程执行 TTS 脚本。
        result = subprocess.run(
            [str(venv_python), "-c", tts_script],
            capture_output=True,
            text=True,
            timeout=300,
            cwd=str(kokoro_dir),
        )
        return "SUCCESS" in result.stdout
    except Exception as e:
        log(f"Kokoro error: {e}")
        return False


def render_single_voice(script: str, output_path: Path, voice: str) -> bool:
    """Render a single-voice script to audio, chunking for long content."""
    # 长文本按 100 词左右切块，降低单次 TTS 失败风险。
    MAX_CHUNK_WORDS = 100
    words = script.split()

    # 如果文本本来就很短，直接一次性渲染。
    if len(words) <= MAX_CHUNK_WORDS:
        return render_kokoro(script, output_path, voice)

    # 按句子边界切分，尽量避免把一句话劈成两半。
    import re
    sentences = re.split(r'(?<=[.!?])\s+', script)

    # 再把句子聚合成若干 chunk，每个 chunk 尽量不超过 `MAX_CHUNK_WORDS`。
    chunks = []
    current_chunk = []
    current_words = 0

    for sentence in sentences:
        sentence_words = len(sentence.split())
        if current_words + sentence_words > MAX_CHUNK_WORDS and current_chunk:
            chunks.append(' '.join(current_chunk))
            current_chunk = [sentence]
            current_words = sentence_words
        else:
            current_chunk.append(sentence)
            current_words += sentence_words

    if current_chunk:
        chunks.append(' '.join(current_chunk))

    log(f"  Rendering {len(chunks)} chunks with voice {voice}...")

    chunk_files = []
    for i, chunk in enumerate(chunks):
        chunk_path = output_path.with_stem(f"{output_path.stem}_chunk{i:03d}")
        for attempt in range(2):
            if render_kokoro(chunk, chunk_path, voice):
                chunk_files.append(chunk_path)
                break
            time.sleep(2)

    if not chunk_files:
        log("  No chunks rendered")
        return False

    return _concatenate_audio(chunk_files, output_path)


def render_multi_voice(script: str, output_path: Path, voices: dict[str, str]) -> bool:
    """Render a multi-voice script (panel/interview) to audio.

    Parses HOST:/GUEST: or HOST_A:/HOST_B: markers and renders each speaker
    with their assigned voice. Concatenates with brief gaps.
    """
    import re

    # 解析说话人标签。
    # 支持：
    # - HOST:
    # - GUEST:
    # - HOST_A:
    # - HOST_B:
    # - 以及像 `DR. RESONANCE:` 这种全大写命名 speaker
    segments = re.split(r'((?:HOST|GUEST|HOST_A|HOST_B|[A-Z][A-Z\s.]+):)', script)

    # 构造成有序 `(speaker_key, text)` 列表。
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
            # No speaker marker yet, treat as host
            parts.append(("HOST", seg))

    if not parts:
        # No markers found, render as single voice
        host_voice = voices.get("host", "am_michael")
        return render_single_voice(script, output_path, host_voice)

    # 把 speaker key 映射到具体 voice id。
    voice_map = {}
    host_voice = voices.get("host", "am_michael")
    guest_voice = voices.get("guest", "af_bella")

    for key in ("HOST", "HOST_A"):
        voice_map[key] = host_voice
    for key in ("GUEST", "HOST_B"):
        voice_map[key] = guest_voice

    log(f"  Rendering {len(parts)} dialogue segments...")

    # 逐段渲染，每个说话人段落单独生成音频。
    chunk_files = []
    for i, (speaker, text) in enumerate(parts):
        voice = voice_map.get(speaker, host_voice)
        chunk_path = output_path.with_stem(f"{output_path.stem}_part{i:03d}")

        # Clean text
        text = preprocess_for_tts(text)
        if not text.strip():
            continue

        # Render in sub-chunks if long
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

    return _concatenate_audio(chunk_files, output_path, gap_seconds=0.3)


def _concatenate_audio(chunk_files: list[Path], output_path: Path, gap_seconds: float = 0) -> bool:
    """Concatenate WAV files, optionally with silence gaps between them."""
    # 如果只有一个 chunk，就不需要 concat，直接改名即可。
    if len(chunk_files) == 1:
        chunk_files[0].rename(output_path)
        return True

    # ffmpeg concat demuxer 需要一个 list 文件。
    list_file = output_path.with_suffix('.concat.txt')

    try:
        with open(list_file, 'w') as f:
            for i, cf in enumerate(chunk_files):
                f.write(f"file '{cf}'\n")

        # 使用 ffmpeg concat 把多个 wav 拼成一个最终文件。
        cmd = [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0",
            "-i", str(list_file),
            "-c", "copy", str(output_path)
        ]

        result = subprocess.run(cmd, capture_output=True, timeout=120)

        # 清理中间文件。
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


def get_duration(filepath: Path) -> float | None:
    """Get audio duration in seconds."""
    try:
        # 用 ffprobe 取媒体总时长。
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(filepath)],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode == 0 and result.stdout.strip():
            return float(result.stdout.strip())
    except Exception:
        pass
    return None


# =============================================================================
# MAIN GENERATION PIPELINE
# =============================================================================


def generate_segment(
    show_id: str,
    show_name: str,
    show_description: str,
    host_id: str,
    topic_focus: str,
    segment_type: str,
    voices: dict[str, str],
    topic: str | None = None,
) -> Path | None:
    """Generate a single talk segment with audio."""
    # 如果没有手动指定 topic，就根据节目主题焦点随机挑一个。
    if topic is None:
        topic = select_topic(topic_focus, segment_type)

    # 计算目标字数范围并打印日志。
    min_words, max_words = SEGMENT_WORD_TARGETS.get(segment_type, (1500, 2500))
    log(f"=== Generating {segment_type} for {show_name} ===")
    log(f"  Topic: {topic[:80]}...")
    log(f"  Target: {min_words}-{max_words} words")
    log(f"  Host: {host_id} (voice: {voices.get('host', 'am_michael')})")

    # 先构造最终 prompt，再交给 Claude 生成。
    prompt = build_generation_prompt(
        host_id=host_id,
        segment_type=segment_type,
        topic=topic,
        show_name=show_name,
        show_description=show_description,
        topic_focus=topic_focus,
        guest_voice=voices.get("guest"),
    )

    # 最多尝试两次生成，第一次失败后等待 3 秒重试一次。
    script = None
    for attempt in range(2):
        script = run_generation(prompt, segment_type)
        if script:
            break
        if attempt == 0:
            log("  Retrying generation...")
            time.sleep(3)

    # 两次都失败则直接返回。
    if not script:
        log("  Failed to generate script")
        return None

    # 粗略估算时长：按 130 wpm 计算。
    word_count = len(script.split())
    est_minutes = word_count / 130
    log(f"  Generated {word_count} words (~{est_minutes:.1f} min)")

    # 准备输出目录和文件名。
    show_dir = OUTPUT_DIR / show_id
    show_dir.mkdir(parents=True, exist_ok=True)

    # 时间戳保证唯一性。
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    # 从 topic 派生一个简短 slug，方便文件可读。
    topic_slug = topic[:30].lower()
    for char in ' -:,\'".?!()':
        topic_slug = topic_slug.replace(char, '_')
    topic_slug = '_'.join(filter(None, topic_slug.split('_')))

    output_path = show_dir / f"{segment_type}_{topic_slug}_{timestamp}.wav"

    # 在送入 TTS 前做清洗。
    processed = preprocess_for_tts(script)

    # 渲染音频。
    log("  Rendering audio...")
    # `panel` 和 `interview` 需要多声道角色渲染。
    is_multi_voice = segment_type in ("panel", "interview")

    if is_multi_voice:
        success = render_multi_voice(processed, output_path, voices)
    else:
        host_voice = voices.get("host", "am_michael")
        success = render_single_voice(processed, output_path, host_voice)

    # 如果 TTS 失败或文件没生成成功，视为失败。
    if not success or not output_path.exists():
        log("  TTS rendering failed")
        return None

    # 取音频时长，并保存脚本元数据。
    duration = get_duration(output_path)
    duration_str = f"{int(duration // 60)}:{int(duration % 60):02d}" if duration else "?"

    SCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
    meta_path = SCRIPTS_DIR / f"talk_{segment_type}_{timestamp}.json"
    with open(meta_path, "w") as f:
        json.dump({
            "type": segment_type,
            "show_id": show_id,
            "show_name": show_name,
            "host": host_id,
            "topic": topic,
            "script": script,
            "word_count": word_count,
            "duration_seconds": duration,
            "voices": voices,
            "generated_at": datetime.now().isoformat(),
        }, f, indent=2)

    log(f"  Created: {output_path.name} ({duration_str})")
    return output_path


def generate_for_show(
    show_id: str,
    schedule: StationSchedule,
    count: int = 3,
    segment_type: str | None = None,
    topic: str | None = None,
) -> int:
    """Generate segments for a specific show."""
    # 节目 ID 不存在时直接返回 0。
    if show_id not in schedule.shows:
        log(f"Unknown show: {show_id}")
        log(f"Available: {', '.join(schedule.shows.keys())}")
        return 0

    # 取出节目配置对象。
    show = schedule.shows[show_id]

    log(f"\n{'='*60}")
    log(f"Generating {count} segments for: {show.name}")
    log(f"{'='*60}")

    # 统计成功生成的段数。
    success = 0
    for i in range(count):
        # 如果用户手动指定了类型，就固定使用；否则从节目的 segment_types 随机挑选。
        if segment_type:
            st = segment_type
        else:
            st = random.choice(show.segment_types)

        log(f"\n[{i+1}/{count}]")

        # 调用单段生成主函数。
        result = generate_segment(
            show_id=show_id,
            show_name=show.name,
            show_description=show.description,
            host_id=show.host,
            topic_focus=show.topic_focus,
            segment_type=st,
            voices=dict(show.voices),
            topic=topic,
        )
        # 成功则累加计数。
        if result:
            success += 1

        # 段与段之间小睡一下，避免连续猛打模型和 TTS。
        if i < count - 1:
            time.sleep(2)

    return success


def generate_for_current(schedule: StationSchedule, count: int = 3) -> int:
    """Generate segments for the currently active show."""
    # 先根据当前时间解析当前节目，再复用 `generate_for_show()`。
    resolved = schedule.resolve()
    return generate_for_show(resolved.show_id, schedule, count)


def generate_all(schedule: StationSchedule, count_per_show: int = 3) -> dict[str, int]:
    """Generate content for all shows."""
    log("=== WRIT-FM Full Talk Content Generation ===")
    log(f"Generating {count_per_show} segments per show")

    # 逐个节目生成固定数量的内容。
    results = {}
    for show_id in schedule.shows:
        results[show_id] = generate_for_show(show_id, schedule, count_per_show)
        time.sleep(3)

    # 汇总打印结果。
    log("\n=== Generation Complete ===")
    total = 0
    for show_id, count in results.items():
        show = schedule.shows[show_id]
        log(f"  {show.name}: {count}/{count_per_show}")
        total += count

    log(f"Total: {total} segments generated")
    return results


def count_segments() -> dict[str, int]:
    """Count existing segments per show."""
    # 扫描输出目录，统计每个节目当前已有多少 wav 音频。
    counts = {}
    if OUTPUT_DIR.exists():
        for show_dir in OUTPUT_DIR.iterdir():
            if show_dir.is_dir():
                wavs = list(show_dir.glob("*.wav"))
                counts[show_dir.name] = len(wavs)
    return counts


# =============================================================================
# CLI
# =============================================================================


def main():
    # 定义 CLI 参数。
    parser = argparse.ArgumentParser(description="WRIT-FM Talk Segment Generator")
    parser.add_argument("--show", help="Show ID to generate for (default: current show)")
    parser.add_argument("--type", dest="segment_type", help="Specific segment type")
    parser.add_argument("--topic", help="Specific topic")
    parser.add_argument("--count", type=int, default=3, help="Segments to generate (default: 3)")
    parser.add_argument("--all", action="store_true", help="Generate for all shows")
    parser.add_argument("--status", action="store_true", help="Show segment counts per show")
    parser.add_argument("--list-types", action="store_true", help="List segment types")
    parser.add_argument("--list-topics", help="List topics for a focus area")

    args = parser.parse_args()

    if args.list_types:
        # 仅列出支持的 segment 类型及字数范围。
        print("\n=== Segment Types ===\n")
        print("Long-form (primary content):")
        for st in ["deep_dive", "news_analysis", "interview", "panel", "story", "listener_mailbag", "music_essay"]:
            mn, mx = SEGMENT_WORD_TARGETS[st]
            print(f"  {st:20s} {mn}-{mx} words")
        print("\nShort-form (transitions):")
        for st in ["station_id", "show_intro", "show_outro"]:
            mn, mx = SEGMENT_WORD_TARGETS[st]
            print(f"  {st:20s} {mn}-{mx} words")
        return 0

    if args.list_topics:
        # 仅列出某个 topic_focus 下可选的话题池。
        focus = args.list_topics
        pool = TOPIC_POOLS.get(focus)
        if not pool:
            print(f"Unknown focus: {focus}")
            print(f"Available: {', '.join(TOPIC_POOLS.keys())}")
            return 1
        print(f"\n=== Topics: {focus} ===\n")
        for i, topic in enumerate(pool, 1):
            print(f"  {i:2d}. {topic}")
        return 0

    # 加载节目排期，这是后续生成时选择节目配置的前提。
    try:
        schedule = load_schedule(SCHEDULE_PATH)
        log(f"Loaded schedule with {len(schedule.shows)} shows")
    except Exception as e:
        log(f"Failed to load schedule: {e}")
        return 1

    if args.status:
        # 只查看库存，不生成新内容。
        counts = count_segments()
        print("\n=== Talk Segment Inventory ===\n")
        for show_id, show in schedule.shows.items():
            c = counts.get(show_id, 0)
            status = "OK" if c >= 6 else "LOW" if c >= 3 else "EMPTY"
            print(f"  {show.name:30s} {c:3d} segments  [{status}]")
        total = sum(counts.values())
        print(f"\n  Total: {total} segments")
        return 0

    # 正式进入生成分支。
    if args.all:
        # 为所有节目补货。
        generate_all(schedule, args.count)
    elif args.show:
        # 为指定节目生成。
        generate_for_show(args.show, schedule, args.count, args.segment_type, args.topic)
    else:
        if args.segment_type or args.topic:
            # 如果用户指定了类型或主题，但没指定 show，就默认按当前节目生成。
            resolved = schedule.resolve()
            generate_for_show(
                resolved.show_id, schedule, args.count, args.segment_type, args.topic
            )
        else:
            # 默认行为：为当前节目生成。
            generate_for_current(schedule, args.count)

    return 0


if __name__ == "__main__":
    sys.exit(main())
