#!/usr/bin/env python3
"""
WRIT-FM Play History Tracker

Tracks all played tracks to prevent repeats and enable analytics.
Uses SQLite for persistent storage.
"""

# 这段文件头说明的是本模块的作用。
# 完整解释：
# - 这个模块负责记录“播过什么”。
# - 记录播放历史的目的有两个：
#   1. 避免短时间内重复播放同一内容。
#   2. 为 API、统计和调试提供历史数据。
# - 存储层使用 SQLite，所以不需要额外部署数据库服务。

# 导入 SQLite 标准库，用于本地嵌入式数据库读写。
import sqlite3
# 导入 `json`，用于 CLI 输出统计结果时格式化为 JSON。
import json
# 导入 `Path`，统一管理数据库文件路径。
from pathlib import Path
# 导入 `datetime` 和 `timedelta`，用于计算“最近 N 小时内是否播过”。
from datetime import datetime, timedelta
# 导入 `Optional`，用于给全局单例加类型标注。
from typing import Optional

# 默认数据库路径。
# 这里把播放历史持久化到用户目录下的 `~/.writ/history.db`。
DEFAULT_DB_PATH = Path.home() / ".writ" / "history.db"


class PlayHistory:
    """Track play history with SQLite backend."""

    def __init__(self, db_path: Path = None):
        # 如果调用方没有传路径，就使用默认数据库文件。
        self.db_path = db_path or DEFAULT_DB_PATH
        # 确保数据库目录存在。
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # 初始化表结构和索引。
        self._init_db()

    def _init_db(self):
        """Initialize database schema."""
        # 每次初始化时都以“若不存在则创建”的方式保证 schema 就绪。
        with sqlite3.connect(self.db_path) as conn:
            # 主表 `plays` 记录每一次播放事件。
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
            # 为 `filepath` 建索引，优化“某首歌最近播过吗”这类查询。
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_filepath ON plays(filepath)
            """)
            # 为 `played_at` 建索引，优化 recent / time range 查询。
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_played_at ON plays(played_at)
            """)
            # 提交建表和建索引操作。
            conn.commit()

    def record_play(
        self,
        filepath: str,
        track_name: str = None,
        artist: str = None,
        vibe: str = None,
        time_period: str = None,
        listeners: int = 0,
    ):
        """Record a track play."""
        # 新增一条播放记录。
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO plays (filepath, track_name, artist, vibe, time_period, listeners)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (filepath, track_name, artist, vibe, time_period, listeners),
            )
            # 显式提交，确保记录立刻落盘。
            conn.commit()

    def was_played_recently(self, filepath: str, hours: int = 24) -> bool:
        """Check if track was played within the last N hours."""
        # 计算时间截止点，例如“现在往前推 24 小时”。
        cutoff = datetime.now() - timedelta(hours=hours)
        with sqlite3.connect(self.db_path) as conn:
            # 查询该 filepath 在 cutoff 之后出现过多少次。
            cursor = conn.execute(
                """
                SELECT COUNT(*) FROM plays
                WHERE filepath = ? AND played_at > ?
                """,
                (filepath, cutoff.isoformat()),
            )
            # 取出计数结果。
            count = cursor.fetchone()[0]
            # 只要大于 0，就说明最近播过。
            return count > 0

    def get_recent_plays(self, limit: int = 50) -> list[dict]:
        """Get recent plays."""
        with sqlite3.connect(self.db_path) as conn:
            # 打开 row_factory，这样每行结果可以转成 dict。
            conn.row_factory = sqlite3.Row
            # 按播放时间倒序取最近 N 条。
            cursor = conn.execute(
                """
                SELECT filepath, track_name, artist, vibe, time_period, listeners, played_at
                FROM plays
                ORDER BY played_at DESC
                LIMIT ?
                """,
                (limit,),
            )
            # 把结果集每一行都转成普通字典返回。
            return [dict(row) for row in cursor.fetchall()]

    def get_play_count(self, filepath: str) -> int:
        """Get total play count for a track."""
        with sqlite3.connect(self.db_path) as conn:
            # 统计某个 filepath 总共播放过多少次。
            cursor = conn.execute(
                "SELECT COUNT(*) FROM plays WHERE filepath = ?",
                (filepath,),
            )
            return cursor.fetchone()[0]

    def get_most_played(self, limit: int = 20) -> list[dict]:
        """Get most frequently played tracks."""
        with sqlite3.connect(self.db_path) as conn:
            # 开启字典行格式。
            conn.row_factory = sqlite3.Row
            # 按 filepath 聚合，统计播放次数、累计 listener 和最后播放时间。
            cursor = conn.execute(
                """
                SELECT filepath, track_name, COUNT(*) as play_count,
                       SUM(listeners) as total_listeners,
                       MAX(played_at) as last_played
                FROM plays
                GROUP BY filepath
                ORDER BY play_count DESC
                LIMIT ?
                """,
                (limit,),
            )
            # 返回最常播放的条目列表。
            return [dict(row) for row in cursor.fetchall()]

    def get_stats(self) -> dict:
        """Get overall statistics."""
        with sqlite3.connect(self.db_path) as conn:
            # 统计总播放次数。
            total = conn.execute("SELECT COUNT(*) FROM plays").fetchone()[0]

            # 统计去重后的唯一曲目/文件数。
            unique = conn.execute(
                "SELECT COUNT(DISTINCT filepath) FROM plays"
            ).fetchone()[0]

            # 汇总累计 listener 数。
            listeners = conn.execute(
                "SELECT SUM(listeners) FROM plays"
            ).fetchone()[0] or 0

            # 按节目时段 / 节目 ID 分组统计。
            cursor = conn.execute(
                """
                SELECT time_period, COUNT(*) as count
                FROM plays
                GROUP BY time_period
                """
            )
            # 转成 `{time_period: count}` 形式。
            by_period = {row[0]: row[1] for row in cursor.fetchall()}

            # 按 vibe 分组统计，例如 talk / ai_bumper / jazz 等。
            cursor = conn.execute(
                """
                SELECT vibe, COUNT(*) as count
                FROM plays
                WHERE vibe IS NOT NULL
                GROUP BY vibe
                ORDER BY count DESC
                """
            )
            # 转成 `{vibe: count}` 形式。
            by_vibe = {row[0]: row[1] for row in cursor.fetchall()}

            # 统计第一条和最后一条播放时间。
            first = conn.execute(
                "SELECT MIN(played_at) FROM plays"
            ).fetchone()[0]
            last = conn.execute(
                "SELECT MAX(played_at) FROM plays"
            ).fetchone()[0]

            # 返回整合后的统计结果。
            return {
                "total_plays": total,
                "unique_tracks": unique,
                "total_listeners": listeners,
                "by_time_period": by_period,
                "by_vibe": by_vibe,
                "first_play": first,
                "last_play": last,
            }

    def filter_recent(self, tracks: list[Path], hours: int = 24) -> list[Path]:
        """Filter out tracks played recently."""
        # 遍历传入的候选路径，剔除在最近 N 小时内已经播过的内容。
        return [t for t in tracks if not self.was_played_recently(str(t), hours)]


# 全局单例。
# 设计意图：
# - 让其他模块通过 `get_history()` 共享同一个 PlayHistory 实例。
# - 避免到处重复初始化数据库对象。
_history: Optional[PlayHistory] = None


def get_history() -> PlayHistory:
    """Get or create the global PlayHistory instance."""
    # 需要读写模块级单例变量。
    global _history
    # 第一次调用时才真正创建实例。
    if _history is None:
        _history = PlayHistory()
    # 返回共享实例。
    return _history


# CLI interface
if __name__ == "__main__":
    # 仅在直接运行脚本时才导入 `sys` 并进入 CLI 分支。
    import sys

    # 获取共享历史对象。
    history = get_history()

    # 至少需要一个子命令，否则给出用法提示。
    if len(sys.argv) < 2:
        # 这行不是 prompt，而是 CLI 用法提示文本。
        # 作用：告诉使用者该脚本支持哪几个命令。
        print("Usage: play_history.py [stats|recent|most_played]")
        sys.exit(1)

    # 读取子命令。
    cmd = sys.argv[1]

    if cmd == "stats":
        # 输出整体统计信息。
        stats = history.get_stats()
        print(json.dumps(stats, indent=2, default=str))

    elif cmd == "recent":
        # 读取可选 limit 参数，默认 20。
        limit = int(sys.argv[2]) if len(sys.argv) > 2 else 20
        # 查询最近播放记录。
        plays = history.get_recent_plays(limit)
        # 逐行打印：时间 | 曲目名（若无曲目名则回退文件路径）。
        for p in plays:
            print(f"{p['played_at'][:19]} | {p['track_name'] or p['filepath']}")

    elif cmd == "most_played":
        # 读取可选 limit 参数，默认 10。
        limit = int(sys.argv[2]) if len(sys.argv) > 2 else 10
        # 查询最常播放列表。
        tracks = history.get_most_played(limit)
        # 输出：播放次数 x | 曲目名（若无则回退文件路径）。
        for t in tracks:
            print(f"{t['play_count']:3d}x | {t['track_name'] or t['filepath']}")

    else:
        # 子命令未知时给出错误提示。
        print(f"Unknown command: {cmd}")
        sys.exit(1)
