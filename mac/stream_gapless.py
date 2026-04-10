#!/usr/bin/env python3
"""
WRIT-FM Gapless Streamer (Talk-First Edition)

Streams talk segments with music bumpers to Icecast.
Uses a single ffmpeg encoder fed by continuous PCM from decoded audio.

Flow: talk segment -> music bumper (60-120s) -> talk segment -> ...
"""

# 下面这段文件头说明的是本模块的定位。
# 完整解释：
# - 这是 WRIT-FM 的“无缝推流器”。
# - 它采用“talk-first”模式运行，也就是以口播为主，中间插入 AI 音乐过场。
# - 它不会为每段音频单独起一个 ffmpeg，而是维持一个持续存活的编码器进程。
# - 所有音频先被解码成连续 PCM，再不断写入同一个编码器，从而尽量避免 dead air 或切段爆音。
# - 基本播放流程是：一段 talk -> 若干段 music bumper -> 下一段 talk -> ...

# 导入 `subprocess`，用于启动 ffmpeg / ffprobe 等外部命令。
import subprocess
# 导入 `random`，用于打乱节目队列、随机选 bumper 数量和具体音频。
import random
# 导入 `signal`，用于监听 SIGTERM / SIGINT 等退出信号。
import signal
# 导入 `sys`，用于在关闭时显式退出进程。
import sys
# 导入 `os`，用于读取环境变量、处理路径分隔符等。
import os
# 导入 `re`，用于正则清洗文件名展示文本。
import re
# 导入 `json`，用于读写 now_playing、bumper 元数据等 JSON。
import json
# 导入 `time`，用于 sleep、缓存时间戳和重试等待。
import time
# 导入 `urllib.request`，用于请求 Icecast 状态页获取 listener 数。
import urllib.request
# 导入 `Path`，统一做跨平台路径处理。
from pathlib import Path
# 导入 `datetime`，用于日志时间、当前时间戳、节目时间语境等。
from datetime import datetime
# 导入 `dataclass` 和 `field`，用于定义节目上下文数据结构。
from dataclasses import dataclass, field

# 尝试导入播放历史模块。
# 如果导入成功，后面就可以记录“播放了什么、何时播放、听众数是多少”。
# 如果失败，则降级运行，不让核心推流逻辑因为历史功能缺失而中断。
try:
    from play_history import get_history
    # 标记播放历史功能可用。
    HISTORY_ENABLED = True
except ImportError:
    # 标记播放历史功能不可用。
    HISTORY_ENABLED = False

# 尝试导入节目排期模块。
# 这是 talk-first 模式的关键依赖，因为当前节目是谁、说什么、播什么都从 schedule 来。
try:
    from schedule import load_schedule, StationSchedule
    # 标记排期功能可用。
    SCHEDULE_ENABLED = True
except ImportError:
    # 标记排期功能不可用。
    SCHEDULE_ENABLED = False

# 计算项目根目录。
# 当前文件在 `mac/stream_gapless.py`，因此 `parents[1]` 会回到项目根目录。
PROJECT_ROOT = Path(__file__).resolve().parents[1]

# =============================================================================
# DIRECTORIES AND STATIC PATHS
# =============================================================================

# talk 音频目录。
# 内容生成器会把每个 show 的口播音频存到这里，streamer 从这里消费。
TALK_SEGMENTS_DIR = PROJECT_ROOT / "output" / "talk_segments"
# AI music bumper 目录。
# bumper 生成器会把每个 show 的过场音乐放在这里，streamer 从这里消费。
AI_BUMPERS_DIR = PROJECT_ROOT / "output" / "music_bumpers"

# 默认排期文件路径。
DEFAULT_SCHEDULE_PATH = PROJECT_ROOT / "config" / "schedule.yaml"
# 真正生效的排期路径。
# 优先读取环境变量 `WRIT_SCHEDULE_PATH`，没传就回退到默认配置。
SCHEDULE_PATH = Path(os.environ.get("WRIT_SCHEDULE_PATH", str(DEFAULT_SCHEDULE_PATH))).expanduser()

# =============================================================================
# ICECAST CONFIG
# =============================================================================

# Icecast 主机地址，默认本机。
ICECAST_HOST = os.environ.get("ICECAST_HOST", "localhost")
# Icecast 端口，默认 8000。
ICECAST_PORT = int(os.environ.get("ICECAST_PORT", "8000"))
# Icecast 挂载点，默认 `/stream`。
ICECAST_MOUNT = os.environ.get("ICECAST_MOUNT", "/stream")
# 推流用户名，Icecast source client 通常用 `source`。
ICECAST_USER = os.environ.get("ICECAST_USER", "source")
# 推流密码，需与 Icecast 配置一致。
ICECAST_PASS = os.environ.get("ICECAST_PASS", "writ_source_2024")
# 拼出 ffmpeg 真正使用的 Icecast 输出 URL。
ICECAST_URL = f"icecast://{ICECAST_USER}:{ICECAST_PASS}@{ICECAST_HOST}:{ICECAST_PORT}{ICECAST_MOUNT}"
# Icecast 状态接口 URL，用于读取 listener 数。
ICECAST_STATUS_URL = os.environ.get(
    "ICECAST_STATUS_URL",
    f"http://{ICECAST_HOST}:{ICECAST_PORT}/status-json.xsl",
)

# =============================================================================
# RUNTIME STATE
# =============================================================================

# 全局运行标记。
# 为 True 时主循环持续运行；收到退出信号后改成 False。
running = True
# 当前活跃的 ffmpeg 编码器子进程。
encoder_proc = None
# 是否跳过当前正在播放的音频。
skip_current = False
# 是否强制下一个内容切换到 segment。
# 当前文件里这个标记被设置了，但主循环暂时没有使用它做额外分支，因此属于预留控制位。
force_segment = False
# 记录最近一次播放的 bumper 路径，用于避免连续重复。
last_bumper_path: Path | None = None
# 当前播放信息的共享内存字典。
# API 服务线程会直接读取这里，外部文件同步也从这里写出。
current_track_info: dict = {
    # 当前显示的曲目或 segment 名称。
    "track": None,
    # 当前播放类型，例如 `talk` / `bumper`。
    "type": None,
    # 当前主持人 ID，仅 talk 时通常会有值。
    "host": None,
    # 当前 segment 类型，例如 `deep_dive` / `listener_response`。
    "segment_type": None,
    # 当前节目 ID。
    "show_id": None,
    # 当前节目展示名。
    "show": None,
    # 当前 listener 数，供 API 和外部展示。
    "listeners": 0,
}

# 命令文件路径。
# 外部可以通过往这个文件写入命令来影响运行中的 streamer，例如 skip。
COMMAND_FILE = Path(
    os.environ.get("WRIT_COMMAND_FILE", str(PROJECT_ROOT / "command.txt"))
).expanduser()

# 默认的 now_playing JSON 输出路径。
DEFAULT_NOW_PLAYING = PROJECT_ROOT / "output" / "now_playing.json"
# 初始化输出路径列表，至少包含项目内部的 now_playing.json。
NOW_PLAYING_PATHS = [DEFAULT_NOW_PLAYING]

# 可选读取环境变量 `WRIT_NOW_PLAYING_PATHS`。
# 如果提供了多个路径，使用系统路径分隔符拆分并全部同步写出。
env_now_playing = os.environ.get("WRIT_NOW_PLAYING_PATHS")
if env_now_playing:
    NOW_PLAYING_PATHS = [
        Path(p).expanduser() for p in env_now_playing.split(os.pathsep) if p
    ]
else:
    # 如果用户有一个公开网站仓库目录，就自动额外写一份 now_playing.json 到那个公共目录。
    # 这是一种“顺手同步到静态站点”的约定式集成。
    public_repo_path = (
        Path.home() / "GitHub" / "keltokhy.github.io" / "public" / "now_playing.json"
    )
    # 只有当目标目录存在时才附加，避免无意义报错。
    if public_repo_path.parent.exists():
        NOW_PLAYING_PATHS.append(public_repo_path)

# 去重，避免同一路径被重复写。
NOW_PLAYING_PATHS = list(dict.fromkeys(NOW_PLAYING_PATHS))


# =============================================================================
# PROGRAM CONTEXT
# =============================================================================

@dataclass
class ProgramContext:
    # 当前节目 ID，例如 `midnight_signal`。
    show_id: str
    # 当前节目名称。
    show_name: str
    # 当前节目描述。
    show_description: str
    # 当前节目主持人 persona ID。
    host: str
    # 当前节目的主题焦点。
    topic_focus: str
    # 当前节目允许或偏好的 segment 类型列表。
    segment_types: list[str]
    # 当前节目使用的 bumper 风格标签。
    bumper_style: str
    # 当前节目绑定的 voice 配置。
    voices: dict[str, str] = field(default_factory=dict)


def get_program_context(station_schedule=None) -> ProgramContext:
    """Resolve the current show/program from the schedule."""
    # 明确要求必须传入 schedule 对象。
    # 因为 streamer 的主循环必须依赖排期来判断当前节目，缺失时直接报错。
    if station_schedule is None:
        raise RuntimeError("Station schedule is required")

    # 解析当前时刻对应的节目。
    resolved = station_schedule.resolve()
    # 把排期层返回的结构转成 streamer 自己的 ProgramContext。
    return ProgramContext(
        show_id=resolved.show_id,
        show_name=resolved.name,
        show_description=resolved.description,
        host=resolved.host,
        topic_focus=resolved.topic_focus,
        segment_types=resolved.segment_types,
        bumper_style=resolved.bumper_style,
        voices=dict(resolved.voices),
    )


# =============================================================================
# UTILITY FUNCTIONS
# =============================================================================


def record_play(filepath: Path, name: str, vibe: str, show_id: str):
    """Record a track play in the history database."""
    # 只有历史功能可用时才记录。
    if HISTORY_ENABLED:
        try:
            # 将一次播放事件写入 SQLite。
            get_history().record_play(
                # 文件路径字符串。
                filepath=str(filepath),
                # 展示名称。
                track_name=name,
                # 这里用 `vibe` 记录类型或风格，例如 talk / ai_bumper。
                vibe=vibe,
                # 记录所属节目 ID，便于后续按节目统计。
                time_period=show_id,
                # 顺便记录当前 listener 数。
                listeners=get_listener_count(),
            )
        except Exception:
            # 历史记录失败不影响直播主流程。
            pass


def signal_handler(signum, frame):
    # 需要修改全局运行状态和编码器进程句柄。
    global running, encoder_proc
    # 打印关闭日志。
    log("Shutting down...")
    # 通知主循环退出。
    running = False
    # 如果编码器存在，尝试终止它。
    if encoder_proc:
        encoder_proc.terminate()
    # 直接退出当前进程。
    sys.exit(0)


def log(msg: str):
    # 生成时:分:秒格式的时间戳。
    ts = datetime.now().strftime("%H:%M:%S")
    # 打印带时间戳日志，并强制 flush，避免长时间缓冲看不到输出。
    print(f"[{ts}] {msg}", flush=True)


# listener 数缓存秒数。
# Icecast 状态页不需要每次查询都请求，做一个短缓存即可。
LISTENER_CACHE_SECONDS = 15
# 上次读取到的 listener 数。
_last_listener_count = 0
# 上次实际请求 Icecast 状态页的时间戳。
_last_listener_check = 0.0


def get_listener_count() -> int:
    """Fetch listener count with a short cache."""
    # 需要读写全局缓存值。
    global _last_listener_count, _last_listener_check
    # 获取当前时间戳。
    now = time.time()
    # 如果距离上次请求还没超过缓存窗口，直接返回缓存值。
    if now - _last_listener_check < LISTENER_CACHE_SECONDS:
        return _last_listener_count

    # 更新“上次检查时间”。
    _last_listener_check = now
    try:
        # 请求 Icecast 状态接口。
        with urllib.request.urlopen(ICECAST_STATUS_URL, timeout=1.5) as resp:
            # 读取 JSON 响应。
            data = json.load(resp)
        # Icecast 状态结构里，source 节点下有 listeners 字段。
        source = data.get("icestats", {}).get("source", {})
        # 转成整数并存入缓存。
        _last_listener_count = int(source.get("listeners", 0) or 0)
    except Exception:
        # 请求失败时保留旧缓存值，不抛异常影响播放。
        pass

    # 返回缓存中的 listener 数。
    return _last_listener_count


def write_json_atomic(path: Path, payload: dict) -> None:
    """Write JSON atomically to avoid partial reads."""
    # 确保目标目录存在。
    path.parent.mkdir(parents=True, exist_ok=True)
    # 先写到临时文件，避免读方读到半截 JSON。
    tmp_path = path.with_name(f".{path.name}.tmp")
    # 把 payload 序列化为 JSON 文本。
    tmp_path.write_text(json.dumps(payload))
    # 通过 replace 原子替换目标文件。
    tmp_path.replace(path)


def update_now_playing(
    track: str,
    track_type: str,
    show_id: str | None = None,
    show_name: str | None = None,
    host: str | None = None,
    segment_type: str | None = None,
    caption: str | None = None,
):
    """Update current track info in-memory and write to disk for external sync."""
    # 构造新的播放状态快照。
    new_info = {
        # 当前展示名。
        "track": track,
        # 当前类型。
        "type": track_type,
        # 当前主持人。
        "host": host,
        # 当前段落类型。
        "segment_type": segment_type,
        # 当前节目 ID。
        "show_id": show_id,
        # 当前节目展示名。
        "show": show_name,
        # 当前更新时间戳。
        "timestamp": datetime.now().isoformat(),
        # 当前 listener 数。
        "listeners": get_listener_count(),
    }
    # 如果有 caption，说明这是 AI 生成内容，需要额外暴露说明信息。
    if caption is not None:
        new_info["ai_generated"] = True
        new_info["caption"] = caption
    # 先整体 update，避免 clear 后瞬间出现“空状态”。
    current_track_info.update(new_info)
    # 把旧键里不再存在于新状态中的字段删掉，避免残留上次播放留下来的字段。
    for k in list(current_track_info):
        if k not in new_info:
            del current_track_info[k]
    # 将当前状态同步写到所有外部路径。
    for path in NOW_PLAYING_PATHS:
        try:
            write_json_atomic(path, current_track_info)
        except Exception:
            # 某个同步路径失败不影响主流程。
            pass


def check_command() -> str | None:
    """Check for pending command."""
    try:
        # 如果命令文件存在，并且里面有内容，就读取命令。
        if COMMAND_FILE.exists() and (cmd := COMMAND_FILE.read_text().strip()):
            # 读取成功后立即清空，避免重复执行同一命令。
            COMMAND_FILE.write_text("")
            # 返回命令字符串给调用方处理。
            return cmd
    except Exception:
        # 命令读取失败时静默忽略。
        pass
    # 没有命令则返回 None。
    return None


def clean_name(filepath: Path, is_speech: bool = False) -> str:
    # 先取不带扩展名的文件名作为基础展示文本。
    name = filepath.stem

    # 如果这是 speech segment，则按 segment 类型映射成更友好的播出标题。
    if is_speech:
        # 这里不是 LLM prompt，但这些字符串会出现在日志、API、now_playing 中，
        # 相当于“对外展示话术”，所以按块说明其作用。
        # 作用解释：
        # - 把文件名里的技术型 segment key 转成更适合展示给听众或前端看的名称。
        # - 例如 `deep_dive_xxx.wav` 会显示成 `Deep Dive`。
        # - 老旧类型也做了兼容映射，避免历史内容显示得太原始。
        segment_types = {
            "listener_response": "Listener Mail",
            "deep_dive": "Deep Dive",
            "news_analysis": "Signal Report",
            "interview": "The Interview",
            "panel": "Crosswire",
            "story": "Story Hour",
            "listener_mailbag": "Listener Hours",
            "music_essay": "Sonic Essay",
            "station_id": "WRIT-FM",
            "show_intro": "Show Opening",
            "show_outro": "Show Closing",
            # Legacy types
            "long_talk": "The Operator Speaks",
            "music_history": "Sonic Archaeology",
            "late_night": "Late Night Transmission",
            "monologue": "Midnight Musings",
            "dedication": "For the Night Owls",
            "weather": "Conditions Unknown",
            "news": "Signals from Elsewhere",
            "poetry": "Verse from the Void",
        }
        # 依次检查文件名中是否含有某个 segment key。
        for key, friendly in segment_types.items():
            if key in name.lower():
                # 命中后返回友好名称。
                return friendly
        # 如果没有命中任何已知类型，就统一显示为 `Transmission`。
        return "Transmission"

    # 如果是普通音乐文件，则做常见垃圾后缀清洗。
    patterns = [
        r'\s*\(Official.*?\)', r'\s*\[Official.*?\]',
        r'\s*\(Full Album.*?\)', r'\s*\[Full Album.*?\]',
        r'\s*\(HD\)', r'\s*\[HD\]', r'\s*\(Audio\)', r'\s*\[Audio\]',
        r'\s*\(Lyrics\)', r'\s*\[Lyrics\]', r'\s*\(Visualizer\)',
        r'\s*\|.*$', r'\s*\u29f9.*$', r'_seg\d+_\d+$',
    ]
    # 逐个应用正则，把 YouTube 风格、分段后缀等展示噪音去掉。
    for p in patterns:
        name = re.sub(p, '', name, flags=re.IGNORECASE)
    # 返回清洗后的名称。
    return name.strip()


def get_track_duration(filepath: Path) -> float | None:
    """Get track duration in seconds using ffprobe."""
    try:
        # 调用 ffprobe 获取媒体总时长。
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(filepath)],
            capture_output=True, text=True, timeout=10
        )
        # 成功且 stdout 有值时，转成 float 秒数。
        if result.returncode == 0 and result.stdout.strip():
            return float(result.stdout.strip())
    except Exception:
        # 失败时返回 None。
        pass
    return None


# =============================================================================
# TALK SEGMENT MANAGEMENT
# =============================================================================

def get_talk_segments(show_id: str) -> list[Path]:
    """Load pre-generated talk segments for a show.

    Listener responses are sorted to the front so they air first.
    """
    # 计算当前节目对应的 talk 目录。
    show_dir = TALK_SEGMENTS_DIR / show_id
    # 如果目录不存在，说明当前节目还没有库存，直接返回空列表。
    if not show_dir.exists():
        return []

    # 按修改时间排序，较早生成的内容会排在前面。
    segments = sorted(show_dir.glob("*.wav"), key=lambda p: p.stat().st_mtime)

    # 监听器回应类 segment 需要优先播出，所以单独分组。
    listener_responses = [s for s in segments if "listener_response" in s.name]
    # 其余 talk 内容作为普通队列。
    other_segments = [s for s in segments if "listener_response" not in s.name]
    # 返回“听众回应优先、其他内容随后”的组合列表。
    return listener_responses + other_segments


def get_listener_responses(show_id: str) -> list[Path]:
    """Check for new listener response segments (for mid-queue injection)."""
    # 定位当前节目目录。
    show_dir = TALK_SEGMENTS_DIR / show_id
    # 不存在则说明没有可插队的 listener response。
    if not show_dir.exists():
        return []
    # 只取 `listener_response_*.wav`，用于在节目播放过程中动态插入。
    return sorted(
        (f for f in show_dir.glob("listener_response_*.wav")),
        key=lambda p: p.stat().st_mtime,
    )


def select_ai_bumper(show_id: str, exclude: set[Path] | None = None) -> tuple[Path, float, float, str | None, str | None] | None:
    """Pick a pre-generated AI music bumper for the current show.

    Returns (path, start_time, duration, caption, display_name) or None if unavailable.
    """
    # 获取当前节目对应的 bumper 目录。
    show_dir = AI_BUMPERS_DIR / show_id
    # 如果目录不存在，说明该节目没有可用 bumper。
    if not show_dir.exists():
        return None

    # 收集目录下所有支持的音频文件。
    audio_files = [
        f for f in show_dir.iterdir()
        if f.is_file() and f.suffix.lower() in {".flac", ".mp3", ".wav"}
    ]
    # 没有音频文件则返回 None。
    if not audio_files:
        return None

    # 初始候选集就是全部音频。
    candidates = audio_files
    # 如果播放历史可用，则优先过滤掉最近 4 小时内已经播过的 bumper。
    if HISTORY_ENABLED:
        try:
            history = get_history()
            fresh = history.filter_recent(audio_files, hours=4)
            if fresh:
                candidates = fresh
        except Exception:
            # 历史过滤失败时退回全部候选，不影响播放。
            pass

    # 构建“本次要跳过”的集合。
    # 可以传入外部 exclude，同时自动把最近一次播过的 bumper 排除掉。
    skip = set(exclude) if exclude else set()
    if last_bumper_path is not None:
        skip.add(last_bumper_path)
    # 真正执行过滤。
    if skip:
        candidates = [c for c in candidates if c not in skip]
        # 如果过滤后一个都不剩，则放弃选取。
        if not candidates:
            return None

    # 随机选一条 bumper。
    track = random.choice(candidates)
    # 尝试读取时长。
    duration = get_track_duration(track)

    # 初始化 caption 和展示名。
    caption = None
    display_name = None
    # 同名 JSON 里通常保存 AI 生成元数据。
    meta_path = track.with_suffix(".json")
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text())
            caption = meta.get("caption")
            display_name = meta.get("display_name")
        except Exception:
            # 元数据坏掉不影响播音频本体。
            pass

    # 返回：
    # - 音频路径
    # - 起始时间（当前实现固定从 0 开始播）
    # - 时长（若取不到则默认 90 秒）
    # - 生成 caption
    # - 展示名
    return (track, 0.0, duration or 90.0, caption, display_name)


# =============================================================================
# AUDIO PIPELINE
# =============================================================================

def decode_to_pcm(filepath: Path, start_time: float = 0, duration: float = None, is_speech: bool = False) -> subprocess.Popen:
    """Decode audio file to raw PCM, output to stdout."""
    # 准备 ffmpeg 解码命令。
    cmd = ["ffmpeg", "-v", "warning"]

    # 如果指定了起播时间，就从该时间点开始解码。
    if start_time > 0:
        cmd.extend(["-ss", str(start_time)])

    # 指定输入文件。
    cmd.extend(["-i", str(filepath)])

    # 如果指定了播放时长，则截取对应片段。
    if duration is not None:
        cmd.extend(["-t", str(duration)])

    # 口播和音乐使用不同的响度标准。
    # 作用解释：
    # - 口播通常需要更靠前、更清晰，因此目标响度设为 -14 LUFS。
    # - 音乐略保守一些，设为 -16 LUFS，给动态留更多空间。
    if is_speech:
        filters = ["loudnorm=I=-14:TP=-1.5:LRA=7"]
    else:
        filters = ["loudnorm=I=-16:TP=-1.5:LRA=11"]

    # 对音乐 bumper 加入淡入淡出，降低切入切出突兀感。
    if not is_speech:
        # 从开头开始 8 秒淡入。
        filters.append("afade=t=in:st=0:d=8")
        # 如果整段时长超过 16 秒，就在结束前 8 秒淡出。
        if duration is not None and duration > 16:
            fade_out_start = max(0, duration - 8)
            filters.append(f"afade=t=out:st={fade_out_start}:d=8")

    # 统一重采样到 44100Hz，保证后续编码输入一致。
    filters.append("aresample=44100")

    # 输出格式统一成双声道 16-bit PCM，写到 stdout。
    cmd.extend([
        "-vn",
        "-af", ",".join(filters),
        "-f", "s16le",
        "-acodec", "pcm_s16le",
        "-ar", "44100",
        "-ac", "2",
        "-"
    ])

    # 启动 ffmpeg 解码进程。
    return subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL
    )


def start_encoder() -> subprocess.Popen:
    """Start persistent ffmpeg encoder to Icecast."""
    # 这里启动的是“唯一的、持续存活的”推流编码器。
    # 作用解释：
    # - 输入：stdin 持续写入的 PCM 数据
    # - 输出：MP3 流，发送到 Icecast
    # - 元数据字符串 `"WRIT-FM"`、`"The frequency between frequencies"`、`"Talk Radio"`
    #   不是 prompt，而是流媒体服务端展示信息，会出现在播放器或 Icecast 页面里。
    return subprocess.Popen(
        [
            "ffmpeg", "-v", "warning",
            "-re",
            "-f", "s16le",
            "-ar", "44100",
            "-ac", "2",
            "-i", "-",
            "-acodec", "libmp3lame",
            "-b:a", "96k",
            "-content_type", "audio/mpeg",
            "-ice_name", "WRIT-FM",
            "-ice_description", "The frequency between frequencies",
            "-ice_genre", "Talk Radio",
            "-f", "mp3",
            ICECAST_URL
        ],
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE
    )


def wait_for_encoder_ready(encoder: subprocess.Popen, timeout: float = 2.0) -> bool:
    """Wait briefly to ensure encoder connected."""
    # 当前实现没有用 `timeout` 做循环，而是简单等待一小段时间。
    # 这相当于给 ffmpeg 一点时间去建立 Icecast 连接。
    time.sleep(0.3)
    # 如果进程已经退出，说明启动失败。
    if encoder.poll() is not None:
        try:
            # 尝试读 stderr，方便定位失败原因。
            stderr = encoder.stderr.read().decode() if encoder.stderr else ""
            if stderr:
                log(f"Encoder error: {stderr[:200]}")
        except Exception:
            pass
        return False
    # 进程还活着，视为就绪。
    return True


def pipe_track(filepath: Path, encoder: subprocess.Popen, start_time: float = 0, duration: float = None, is_speech: bool = False) -> bool:
    """Decode a track and pipe PCM to encoder. Returns False if encoder died."""
    # 需要访问和修改这些全局控制位。
    global running, skip_current, force_segment

    # 如果系统正在退出，或者编码器已经死了，就没必要继续播放。
    if not running or encoder.poll() is not None:
        return False

    # 先置空，方便 finally 中安全清理。
    decoder = None
    try:
        # 启动解码进程。
        decoder = decode_to_pcm(filepath, start_time, duration, is_speech=is_speech)

        # 不断从解码器 stdout 读 PCM chunk，再写进编码器 stdin。
        while running and not skip_current:
            chunk = decoder.stdout.read(8192)
            # 读不到 chunk 说明这段音频已经结束。
            if not chunk:
                break
            try:
                # 将原始 PCM 写给编码器。
                encoder.stdin.write(chunk)
                encoder.stdin.flush()
            except BrokenPipeError:
                # 编码器管道断裂，说明 ffmpeg 侧可能已退出。
                try:
                    stderr = encoder.stderr.read().decode() if encoder.stderr else ""
                    if stderr:
                        log(f"Encoder pipe broke: {stderr[:200]}")
                except Exception:
                    pass
                return False

            # 每个 chunk 间隙顺便查看有无外部命令。
            cmd = check_command()
            if cmd == "skip":
                log("Skipping...")
                skip_current = True
                break
            elif cmd == "segment":
                log("Will play segment next...")
                force_segment = True

        # 正常把一段音频写完，返回 True。
        return True

    except Exception as e:
        # 任何播放过程中的异常都记日志并返回 False。
        log(f"Error piping {filepath.name}: {e}")
        return False
    finally:
        # 无论成功失败，都清理解码进程。
        if decoder:
            try:
                decoder.kill()
                decoder.wait(timeout=1)
            except Exception:
                pass
        # 如果本段是被 skip 中断的，把标志复位，避免影响下一段。
        if skip_current:
            skip_current = False


# =============================================================================
# MAIN LOOP - TALK FIRST
# =============================================================================

def run():
    # 这些全局值会在主循环中被更新。
    global running, encoder_proc, force_segment, last_bumper_path

    # 注册退出信号处理器。
    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)

    # 启动日志。
    log("=== WRIT-FM Talk Radio Streamer ===")
    log(f"Talk segments: {TALK_SEGMENTS_DIR}")
    log(f"AI bumpers: {AI_BUMPERS_DIR}")
    log(f"Streaming to: {ICECAST_URL}")

    # 加载节目排期。
    if not SCHEDULE_ENABLED:
        raise RuntimeError("Schedule module is unavailable")
    if not SCHEDULE_PATH.exists():
        raise FileNotFoundError(f"Schedule file not found: {SCHEDULE_PATH}")

    # 读取 schedule.yaml 并构建排期对象。
    station_schedule = load_schedule(SCHEDULE_PATH)
    log(f"Loaded schedule with {len(station_schedule.shows)} shows")

    # 启动内嵌 API 服务线程。
    # 作用解释：
    # - 把 `current_track_info` 作为共享状态暴露给 API
    # - 通过 `lambda: encoder_proc` 让 API 可以检查编码器是否存活
    # - 通过 `get_listener_count` 让 API 能返回 listener 数
    from api_server import start_api_thread
    start_api_thread(current_track_info, lambda: encoder_proc, get_listener_count)
    log("API server started on port 8001")

    # 统计 talk 音频库存，方便启动时快速了解当前可播内容量。
    talk_count = 0
    if TALK_SEGMENTS_DIR.exists():
        for show_dir in TALK_SEGMENTS_DIR.iterdir():
            if show_dir.is_dir():
                c = len(list(show_dir.glob("*.wav")))
                talk_count += c
                if c > 0:
                    log(f"  {show_dir.name}: {c} segments")
    log(f"Total talk segments: {talk_count}")

    # 统计 AI bumper 库存。
    bumper_count = 0
    if AI_BUMPERS_DIR.exists():
        audio_exts = {".flac", ".mp3", ".wav"}
        for show_dir in AI_BUMPERS_DIR.iterdir():
            if show_dir.is_dir():
                c = sum(1 for f in show_dir.iterdir() if f.suffix.lower() in audio_exts)
                bumper_count += c
    if bumper_count > 0:
        log(f"AI music bumpers: {bumper_count} (will use instead of local music)")
    else:
        log("AI music bumpers: none")

    # 外层循环负责“编码器生命周期”。
    # 只要系统还在运行，就会在编码器断开后重新拉起一个新的编码器。
    while running:
        log("Starting encoder...")
        encoder_proc = start_encoder()

        # 若连接 Icecast 失败，则等待后重试。
        if not wait_for_encoder_ready(encoder_proc):
            log("Encoder failed to connect, retrying in 10s...")
            time.sleep(10)
            continue

        log("Encoder connected to Icecast")

        # 内层循环负责“正常播放周期”。
        while running and encoder_proc.poll() is None:
            # 根据当前时间解析当前节目上下文。
            ctx = get_program_context(station_schedule)

            # 打印当前节目和主持人信息。
            log(f"Show: {ctx.show_name} ({ctx.show_id})")
            log(f"  Host: {ctx.host} | Focus: {ctx.topic_focus}")

            # 读取这个节目对应的 talk 队列。
            talk_queue = get_talk_segments(ctx.show_id)
            # 统计 listener response 数量。
            # 设计意图：
            # - listener response 是更实时的互动内容，优先级高
            # - 其他普通 talk 可以打乱顺序，提高轮播变化感
            lr_count = sum(1 for s in talk_queue if "listener_response" in s.name)
            if lr_count < len(talk_queue):
                priority = talk_queue[:lr_count]
                rest = talk_queue[lr_count:]
                random.shuffle(rest)
                talk_queue = priority + rest

            # 如果当前节目有可播的 talk 内容。
            if talk_queue:
                log(f"  Talk queue: {len(talk_queue)} segments")
                if lr_count:
                    log(f"  Listener responses queued: {lr_count} (priority)")

                # 逐条消费 talk segment。
                for talk_seg in talk_queue:
                    # 如果系统要停了，或编码器挂了，中断当前节目循环。
                    if not running or encoder_proc.poll() is not None:
                        break

                    # 每次准备播放新 segment 前再次检查节目是否切换。
                    # 这样可避免跨时段后还继续播旧节目的库存。
                    new_ctx = get_program_context(station_schedule)
                    if new_ctx.show_id != ctx.show_id:
                        log(f"Show changed to {new_ctx.show_name} - switching...")
                        break

                    # 为当前 talk 文件生成更友好的展示名。
                    seg_name = clean_name(talk_seg, is_speech=True)
                    # 从文件名里抽取 segment 类型。
                    seg_type = _extract_segment_type(talk_seg)
                    log(f"  TALK: {seg_name}")
                    # 更新 now playing。
                    update_now_playing(
                        seg_name, "talk",
                        show_id=ctx.show_id,
                        show_name=ctx.show_name,
                        host=ctx.host,
                        segment_type=seg_type,
                    )

                    # 实际播出这段 talk。
                    if not pipe_track(talk_seg, encoder_proc, is_speech=True):
                        log("Talk pipe failed, reconnecting...")
                        break

                    # 播完后删除源文件。
                    # 设计意图：
                    # - 这里把 talk segment 当作“消费型队列”
                    # - 播完即删，避免重复播出同一个口播库存
                    try:
                        talk_seg.unlink()
                        log(f"    (consumed)")
                    except Exception:
                        pass

                    # 记录播放历史。
                    record_play(talk_seg, seg_name, "talk", ctx.show_id)

                    # 每段 talk 后插入一个小 music set。
                    # 注释里原文写的是“2-3 songs”，但当前实现是 `random.randint(3, 4)`，
                    # 也就是实际会播 3 到 4 段 bumper。
                    if running and encoder_proc.poll() is None:
                        max_tracks = random.randint(3, 4)
                        set_count = 0

                        while (running and encoder_proc.poll() is None
                               and set_count < max_tracks):
                            # 选择一个适合当前节目的 AI bumper。
                            ai_bumper = select_ai_bumper(ctx.show_id)
                            if not ai_bumper:
                                if set_count == 0:
                                    log("  No AI bumpers available, skipping break")
                                break

                            # 解包 bumper 信息。
                            bpath, bstart, bdur, bcaption, bdisplay = ai_bumper
                            # 展示名优先用元数据里的 display_name，否则显示通用名。
                            bname = bdisplay or "AI Music"
                            set_count += 1
                            log(f"  MUSIC {set_count}: {bname} ({int(bdur)}s)")
                            # 如果有 caption，打印一小段供调试观察内容风格。
                            if bcaption:
                                log(f"    {bcaption[:70]}...")
                            # 更新 now playing。
                            update_now_playing(
                                bname, "bumper",
                                show_id=ctx.show_id,
                                show_name=ctx.show_name,
                                caption=bcaption,
                            )
                            # 播放 bumper。
                            if not pipe_track(bpath, encoder_proc, bstart, bdur):
                                log("Music pipe failed, continuing...")
                                break

                            # 记录播放历史。
                            record_play(bpath, bname, "ai_bumper", ctx.show_id)
                            # bumper 同样是消费型库存，播完即删。
                            try:
                                bpath.unlink()
                                log(f"    (consumed)")
                            except Exception:
                                pass
                            # 更新“最近播放过的 bumper”，避免下一次立刻重复。
                            last_bumper_path = bpath

                        # 本段 music set 完成后打日志。
                        if set_count > 0:
                            log(f"  Music set: {set_count} tracks")

                    # 在普通 talk 和 talk 之间，额外检查有没有新生成的 listener response。
                    # 设计意图：
                    # - 这些内容可能是在节目播放过程中，由 listener daemon 刚刚生成出来的
                    # - 不必等下轮刷新，允许“中途插队”提升实时性
                    if running and encoder_proc.poll() is None:
                        fresh = get_listener_responses(ctx.show_id)
                        # 只取那些当前初始队列里还没有的文件，避免重复插入。
                        queued_names = {s.name for s in talk_queue}
                        fresh = [f for f in fresh if f.name not in queued_names]
                        for resp in fresh:
                            if not running or encoder_proc.poll() is not None:
                                break
                            resp_name = clean_name(resp, is_speech=True)
                            log(f"  LISTENER RESPONSE (live): {resp_name}")
                            update_now_playing(
                                resp_name, "talk",
                                show_id=ctx.show_id,
                                show_name=ctx.show_name,
                                host=ctx.host,
                                segment_type="listener_response",
                            )
                            # 播放实时回应。
                            if pipe_track(resp, encoder_proc, is_speech=True):
                                # 播完删除，仍然按消费型队列处理。
                                try:
                                    resp.unlink()
                                    log(f"    (consumed)")
                                except Exception:
                                    pass

            else:
                # 当前节目没有 talk 库存时，不做空播，直接等 30 秒再刷新。
                log(f"  No talk segments for {ctx.show_id}; waiting 30s")
                time.sleep(30)

            # 一轮队列结束后，重新进入下一轮刷新。
            if running and encoder_proc.poll() is None:
                log("Queue complete, refreshing...")

        # 内层循环退出但系统仍在运行，说明编码器挂了，准备重启。
        if running:
            log("Encoder died, restarting...")
            time.sleep(2)

    # 主循环彻底结束。
    log("=== Stream stopped ===")


def _extract_segment_type(filepath: Path) -> str:
    """Extract segment type from filename."""
    # 统一转成小写，方便做包含判断。
    name = filepath.name.lower()
    # 支持识别的新老 segment 类型列表。
    types = [
        "listener_response",  # Priority: real listener messages
        "deep_dive", "news_analysis", "interview", "panel", "story",
        "listener_mailbag", "music_essay", "station_id", "show_intro", "show_outro",
        # Legacy
        "long_talk", "monologue", "late_night", "music_history",
        "dedication", "weather", "news", "poetry",
    ]
    # 依次匹配文件名中是否包含某个类型 key。
    for t in types:
        if t in name:
            return t
    # 全都没命中时，统一回退到通用 `talk`。
    return "talk"


if __name__ == "__main__":
    # 作为脚本直接运行时，进入主推流循环。
    run()
