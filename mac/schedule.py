#!/usr/bin/env python3
"""
WRIT-FM Weekly Scheduling

Loads `config/schedule.yaml` and resolves the currently-active show based on:
- day of week (mon..sun)
- local time (HH:MM)

The streamer can use this to:
- pick the host persona and topic focus
- determine segment types for the show
- select bumper music style for breaks
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import re
from typing import Any

import yaml


DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_TO_INDEX = {k: i for i, k in enumerate(DAY_KEYS)}
INDEX_TO_DAY = {i: k for k, i in DAY_TO_INDEX.items()}

VALID_SEGMENT_TYPES = {
    "deep_dive", "news_analysis", "interview", "panel", "story",
    "listener_mailbag", "listener_response", "music_essay",
    "station_id", "show_intro", "show_outro",
}


class ScheduleError(RuntimeError):
    pass


def _parse_time_hhmm(value: str) -> int:
    if not isinstance(value, str):
        raise ScheduleError(f"Invalid time (expected HH:MM string): {value!r}")
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", value.strip())
    if not m:
        raise ScheduleError(f"Invalid time (expected HH:MM): {value!r}")
    hour = int(m.group(1))
    minute = int(m.group(2))
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        raise ScheduleError(f"Invalid time (out of range): {value!r}")
    return hour * 60 + minute


def _normalize_day_token(token: str) -> str:
    t = token.strip().lower()
    aliases = {
        "monday": "mon",
        "tuesday": "tue",
        "wednesday": "wed",
        "thursday": "thu",
        "friday": "fri",
        "saturday": "sat",
        "sunday": "sun",
    }
    return aliases.get(t, t)


def _parse_days(value: Any) -> set[int]:
    if value is None:
        raise ScheduleError("Missing required field: days")
    if not isinstance(value, list) or not value:
        raise ScheduleError(f"Invalid days (expected non-empty list): {value!r}")

    expanded: list[str] = []
    for raw in value:
        if not isinstance(raw, str):
            raise ScheduleError(f"Invalid day token: {raw!r}")
        tok = _normalize_day_token(raw)
        if tok in ("daily", "all"):
            expanded.extend(list(DAY_KEYS))
            continue
        if tok == "weekday":
            expanded.extend(["mon", "tue", "wed", "thu", "fri"])
            continue
        if tok == "weekend":
            expanded.extend(["sat", "sun"])
            continue
        expanded.append(tok)

    days: set[int] = set()
    for tok in expanded:
        if tok not in DAY_TO_INDEX:
            raise ScheduleError(f"Invalid day token: {tok!r}")
        days.add(DAY_TO_INDEX[tok])
    return days


def _expand_minutes(start_minute: int, end_minute: int) -> list[tuple[int, int]]:
    if start_minute == end_minute:
        raise ScheduleError("Schedule block start and end cannot be the same")
    if 0 <= start_minute < 1440 and 0 <= end_minute < 1440:
        if end_minute > start_minute:
            return [(start_minute, end_minute)]
        # Cross-midnight: split into two ranges
        return [(start_minute, 1440), (0, end_minute)]
    raise ScheduleError("Schedule block times out of range")


@dataclass(frozen=True)
class Show:
    show_id: str
    name: str
    description: str
    host: str = "liminal_operator"
    topic_focus: str = ""
    segment_types: list[str] = field(default_factory=lambda: ["deep_dive"])
    bumper_style: str = "ambient"
    voices: dict[str, str] = field(default_factory=dict)
    # Legacy fields (optional, unused in talk-first mode)
    segment_after_tracks: int = 1
    podcasts_enabled: bool = False
    music: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ScheduleBlock:
    start_minute: int
    end_minute: int
    show_id: str
    days: set[int] | None = None  # None => every day (base)

    def is_cross_midnight(self) -> bool:
        return self.end_minute < self.start_minute

    def matches(self, now: datetime) -> bool:
        minute = now.hour * 60 + now.minute
        day = now.weekday()  # mon=0
        prev_day = (day - 1) % 7

        if self.days is None:
            # Base clock: day-agnostic
            if self.end_minute > self.start_minute:
                return self.start_minute <= minute < self.end_minute
            return minute >= self.start_minute or minute < self.end_minute

        # Overrides: day-aware, including cross-midnight behavior.
        if self.end_minute > self.start_minute:
            return day in self.days and self.start_minute <= minute < self.end_minute

        # Cross-midnight: belongs to the start day; continues into next day.
        return (day in self.days and minute >= self.start_minute) or (
            prev_day in self.days and minute < self.end_minute
        )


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
    # Legacy (kept for backward compat)
    segment_after_tracks: int = 1
    podcasts_enabled: bool = False
    podcast_hours: set[int] = field(default_factory=set)
    music_profile: dict[str, Any] = field(default_factory=dict)


@dataclass
class StationSchedule:
    # 所有节目定义，key 是 show_id，value 是解析后的 `Show` 对象。
    shows: dict[str, Show]
    # 基础排期块。
    # 这部分必须覆盖一天 24 小时的每一分钟，属于“默认时钟”。
    base: list[ScheduleBlock]
    # 覆盖排期块。
    # 这部分只在特定 `days + time range` 命中时生效，优先级高于 `base`。
    overrides: list[ScheduleBlock]
    # 兼容旧版 podcast 逻辑保留的小时集合。
    podcast_hours: set[int] = field(default_factory=set)

    def validate(self) -> None:
        # 基础排期不能为空，否则整个电台没有默认节目时钟。
        if not self.base:
            raise ScheduleError("schedule.base is empty")

        # 校验基础排期的覆盖完整性和互斥性。
        # 这里构造一个长度为 1440 的数组，对应一天中的每一分钟。
        # 每个基础 block 命中的分钟都会把对应位置 +1。
        # 最终要求：
        # - 每分钟都至少被覆盖一次
        # - 每分钟最多只能被覆盖一次
        coverage = [0] * 1440
        for block in self.base:
            # `_expand_minutes()` 会把跨午夜 block 拆成两个连续区间。
            for a, b in _expand_minutes(block.start_minute, block.end_minute):
                # 对 block 覆盖到的每一分钟做计数。
                for m in range(a, b):
                    coverage[m] += 1

        # 找出未被覆盖的分钟。
        uncovered = [i for i, c in enumerate(coverage) if c == 0]
        if uncovered:
            first = uncovered[0]
            raise ScheduleError(
                f"schedule.base does not cover the full day (first gap at {first // 60:02d}:{first % 60:02d})"
            )

        # 找出被多个 block 重叠覆盖的分钟。
        overlapped = [i for i, c in enumerate(coverage) if c > 1]
        if overlapped:
            first = overlapped[0]
            raise ScheduleError(
                f"schedule.base overlaps itself (first overlap at {first // 60:02d}:{first % 60:02d})"
            )

        # 校验所有基础块和覆盖块引用的 show_id 都真实存在。
        for block in self.base + self.overrides:
            if block.show_id not in self.shows:
                raise ScheduleError(f"Schedule references unknown show: {block.show_id!r}")

        # 校验每个节目的内部配置是否合法。
        for show in self.shows.values():
            if show.host:
                # 这里目前只做软校验，不检查 persona 系统里是否真的存在该 host。
                # 也就是说：只要 host 字段非空，这里就放行。
                pass
            # 校验每个节目声明的 segment 类型都在允许列表中。
            for st in show.segment_types:
                if st not in VALID_SEGMENT_TYPES:
                    raise ScheduleError(
                        f"Show {show.show_id}: unknown segment type {st!r}. "
                        f"Valid: {sorted(VALID_SEGMENT_TYPES)}"
                    )

    def resolve(self, now: datetime | None = None) -> ResolvedShow:
        # 如果调用方没传时间，就默认按当前本地时间解析。
        now = now or datetime.now()

        # 先检查 overrides。
        # 设计意图：
        # - overrides 的优先级高于 base
        # - 这样可以在某些特殊星期或特殊时段临时替换节目，而不用修改基础时钟
        for block in self.overrides:
            if block.matches(now):
                # 命中覆盖规则后，直接返回该 show 的解析结果，不再继续看 base。
                show = self.shows[block.show_id]
                return ResolvedShow(
                    show_id=show.show_id,
                    name=show.name,
                    description=show.description,
                    host=show.host,
                    topic_focus=show.topic_focus,
                    segment_types=list(show.segment_types),
                    bumper_style=show.bumper_style,
                    voices=dict(show.voices),
                )

        # 如果没有任何 override 命中，再回退到基础排期。
        for block in self.base:
            if block.matches(now):
                # 命中基础时钟后，返回标准化的 `ResolvedShow`。
                show = self.shows[block.show_id]
                return ResolvedShow(
                    show_id=show.show_id,
                    name=show.name,
                    description=show.description,
                    host=show.host,
                    topic_focus=show.topic_focus,
                    segment_types=list(show.segment_types),
                    bumper_style=show.bumper_style,
                    voices=dict(show.voices),
                )

        # 理论上只要 `base` 经过了 validate，这里不应该走到。
        # 一旦走到，通常意味着基础排期存在逻辑漏洞或输入时间解析异常。
        raise ScheduleError("No matching schedule block for current time (base clock may be invalid)")


def load_schedule(path: Path) -> StationSchedule:
    # 读取并解析 YAML 文件。
    # 这里把所有底层异常统一包装成 `ScheduleError`，方便上层按“排期配置错误”处理。
    try:
        payload = yaml.safe_load(path.read_text())
    except FileNotFoundError:
        # 文件不存在时保留原始异常类型，方便调用方区分“文件没找到”和“内容格式错误”。
        raise
    except Exception as exc:
        raise ScheduleError(f"Failed to read schedule YAML: {exc}") from exc

    # 顶层必须是一个字典结构。
    if not isinstance(payload, dict):
        raise ScheduleError("Schedule YAML must be a mapping at the top level")

    # 取出 `shows` 段。
    # 这里定义了所有节目本体：名字、主持人、主题、segment 类型、bumper 风格等。
    shows_raw = payload.get("shows")
    if not isinstance(shows_raw, dict) or not shows_raw:
        raise ScheduleError("Missing or invalid `shows` section")

    # 用于收集最终解析后的 `Show` 对象。
    shows: dict[str, Show] = {}
    # 逐个解析每个 show。
    for show_id, cfg in shows_raw.items():
        # 节目 ID 必须是非空字符串。
        if not isinstance(show_id, str) or not show_id.strip():
            raise ScheduleError(f"Invalid show id: {show_id!r}")
        # 每个 show 的配置必须是字典。
        if not isinstance(cfg, dict):
            raise ScheduleError(f"Show {show_id}: config must be a mapping")
        # `name` 和 `description` 是必填的人类可读字段。
        name = str(cfg.get("name", "")).strip()
        description = str(cfg.get("description", "")).strip()
        if not name or not description:
            raise ScheduleError(f"Show {show_id}: missing name/description")

        # 解析 talk-show 相关的主要字段。
        # - `host`: 对应 persona ID
        # - `topic_focus`: 节目主题焦点
        # - `segment_types`: 允许生成的 talk 段落类型
        # - `bumper_style`: 该节目偏好的 AI 音乐风格标签
        host = str(cfg.get("host", "liminal_operator")).strip()
        topic_focus = str(cfg.get("topic_focus", "")).strip()
        segment_types_raw = cfg.get("segment_types", ["deep_dive"])
        if not isinstance(segment_types_raw, list):
            raise ScheduleError(f"Show {show_id}: segment_types must be a list")
        # 统一把 segment 类型转成字符串并去掉首尾空白。
        segment_types = [str(s).strip() for s in segment_types_raw]
        bumper_style = str(cfg.get("bumper_style", "ambient")).strip()

        # 解析 voice 配置。
        # 一般是 `{"host": "...", "guest": "..."}` 这种结构。
        voices = cfg.get("voices") if isinstance(cfg.get("voices"), dict) else {}

        # 兼容旧字段。
        # 这些字段在当前 talk-first 主流程里不是核心，但仍然保留以兼容旧配置。
        segment_after_tracks = int(cfg.get("segment_after_tracks", 1))
        podcasts_enabled = bool(cfg.get("podcasts_enabled", False))
        music = cfg.get("music") if isinstance(cfg.get("music"), dict) else {}

        # 构造标准化的 `Show` 对象并放入字典。
        shows[show_id] = Show(
            show_id=show_id,
            name=name,
            description=description,
            host=host,
            topic_focus=topic_focus,
            segment_types=segment_types,
            bumper_style=bumper_style,
            voices={str(k): str(v) for k, v in voices.items()},
            segment_after_tracks=segment_after_tracks,
            podcasts_enabled=podcasts_enabled,
            music=dict(music) if music else {},
        )

    # 解析旧版 `podcasts` 配置。
    # 当前主链路基本不依赖它，但这里仍然保留读取能力，避免旧配置直接失效。
    podcasts_cfg = payload.get("podcasts") if isinstance(payload.get("podcasts"), dict) else {}
    # 取出 podcast hours；如果缺失则按空列表处理。
    hours_raw = podcasts_cfg.get("hours", [])
    if hours_raw is None:
        hours_raw = []
    # `hours` 必须是整数列表。
    if not isinstance(hours_raw, list):
        raise ScheduleError("podcasts.hours must be a list of integers")
    # 收集 podcast hour 集合，去重后便于后续判断。
    podcast_hours: set[int] = set()
    for item in hours_raw:
        if not isinstance(item, int):
            raise ScheduleError(f"podcasts.hours contains non-int value: {item!r}")
        podcast_hours.add(item)

    # 取出真正的排期区域 `schedule`。
    sched = payload.get("schedule")
    if not isinstance(sched, dict):
        raise ScheduleError("Missing or invalid `schedule` section")

    # `base` 是基础时钟，必须存在且非空。
    # 它负责覆盖一天中的每一分钟。
    base_raw = sched.get("base")
    if not isinstance(base_raw, list) or not base_raw:
        raise ScheduleError("schedule.base must be a non-empty list")

    # `overrides` 是覆盖规则，可选。
    # 允许在特定星期 / 时间段上覆盖 `base` 的节目定义。
    overrides_raw = sched.get("overrides", [])
    if overrides_raw is None:
        overrides_raw = []
    if not isinstance(overrides_raw, list):
        raise ScheduleError("schedule.overrides must be a list")

    def _parse_block(cfg: Any, *, day_aware: bool) -> ScheduleBlock:
        # 解析单个 schedule block。
        # `day_aware=False` 表示基础时钟 block，不需要 `days`。
        # `day_aware=True` 表示 override block，必须解析 `days`。
        if not isinstance(cfg, dict):
            raise ScheduleError(f"Schedule block must be a mapping: {cfg!r}")
        # 解析起止时间，最终都会被转换成“从午夜起的分钟数”。
        start = _parse_time_hhmm(str(cfg.get("start", "")))
        end = _parse_time_hhmm(str(cfg.get("end", "")))
        # 取出 block 对应的 show id。
        show_id = str(cfg.get("show", "")).strip()
        if not show_id:
            raise ScheduleError("Schedule block missing `show`")
        # 只有 override 需要关心 `days`；base 是“每天都适用”的时钟块。
        days = _parse_days(cfg.get("days")) if day_aware else None
        # 返回标准化 ScheduleBlock。
        return ScheduleBlock(start_minute=start, end_minute=end, show_id=show_id, days=days)

    # 解析基础排期块。
    base_blocks = [_parse_block(item, day_aware=False) for item in base_raw]
    # 解析覆盖排期块。
    override_blocks = [_parse_block(item, day_aware=True) for item in overrides_raw]

    # 组装最终的 `StationSchedule` 对象。
    schedule = StationSchedule(
        shows=shows,
        base=base_blocks,
        overrides=override_blocks,
        podcast_hours=podcast_hours,
    )
    # 做完整校验：
    # - base 是否覆盖全天
    # - base 是否重叠
    # - block 是否引用了未知 show
    # - segment_types 是否合法
    schedule.validate()
    # 返回可供 streamer / generator / API 复用的排期对象。
    return schedule


def _cli() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="WRIT-FM schedule tools")
    parser.add_argument(
        "--schedule",
        default=str(Path(__file__).resolve().parents[1] / "config" / "schedule.yaml"),
        help="Path to schedule.yaml",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("validate", help="Validate schedule file")

    p_now = sub.add_parser("now", help="Print current show")
    p_now.add_argument("--at", help="Override time (YYYY-MM-DD HH:MM)")

    sub.add_parser("shows", help="List all shows")

    args = parser.parse_args()

    schedule = load_schedule(Path(args.schedule).expanduser())
    if args.cmd == "validate":
        print("OK")
        return 0

    if args.cmd == "shows":
        for sid, show in schedule.shows.items():
            print(f"  {sid:25s} host={show.host:20s} {show.name}")
        return 0

    when = datetime.now()
    if args.cmd == "now" and args.at:
        try:
            when = datetime.strptime(args.at, "%Y-%m-%d %H:%M")
        except Exception as exc:
            raise ScheduleError(f"Invalid --at format: {exc}") from exc

    resolved = schedule.resolve(when)
    print(f"{INDEX_TO_DAY[when.weekday()]} {when:%H:%M} -- {resolved.name} ({resolved.show_id})")
    print(f"  Host: {resolved.host}")
    print(f"  Focus: {resolved.topic_focus}")
    print(f"  Segments: {', '.join(resolved.segment_types)}")
    print(f"  Bumper: {resolved.bumper_style}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
