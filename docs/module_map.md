# WRIT-FM 模块分工与入口

本文按“谁负责什么、从哪里启动、和谁配合”梳理这个项目的主要模块。

## 1. 总体分层

项目大致可以分成 5 层：

1. 启动与运维层
2. 流媒体运行时层
3. 内容生成层
4. 支撑能力层
5. 配置与输出层

主链路如下：

`schedule.py` 决定当前节目
-> `talk_generator.py` / `music_bumper_generator.py` / `listener_response_generator.py` 生产内容
-> `stream_gapless.py` 消费音频并推流到 Icecast
-> `api_server.py` 对外暴露 now playing、schedule、messages、history、discogs 等接口
-> `run_operator.sh` / `operator_daemon.sh` / `listener_daemon.sh` 负责日常补货和监听消息

---

## 2. 启动与运维层

### `writ`

- 职责：项目总控 CLI，负责启停 `icecast`、`stream`、`tunnel`、`music-gen`、`operator`、`listener` 等组件。
- 类型：顶层入口脚本。
- 入口：
  - `./writ start`
  - `./writ stop`
  - `./writ status`
  - `./writ generate talk`
  - `./writ generate music`
- 依赖关系：
  - 启动 `mac/stream_gapless.py`
  - 启动 `mac/operator_daemon.sh`
  - 启动 `mac/listener_daemon.sh`
  - 可连接外部 `music-gen.server`

### `run_operator.sh`

- 职责：读取 `mac/operator_prompt.md`，调用 Claude CLI 执行一轮“运维/补货”任务。
- 类型：单次运维入口。
- 入口：
  - `./run_operator.sh`
- 依赖关系：
  - 依赖 `claude` CLI
  - 依赖 `mac/operator_prompt.md`

### `mac/operator_daemon.sh`

- 职责：周期性执行 `run_operator.sh`，持续补 talk segment、bumper、消息处理等库存。
- 类型：守护进程入口。
- 入口：
  - `bash mac/operator_daemon.sh`
- 依赖关系：
  - 间接依赖整个内容生成链

### `mac/listener_daemon.sh`

- 职责：轮询 `~/.writ/messages.json`，发现未读消息后触发 `listener_response_generator.py` 生成即时回应音频。
- 类型：守护进程入口。
- 入口：
  - `bash mac/listener_daemon.sh`
- 依赖关系：
  - 依赖 `mac/content_generator/listener_response_generator.py`
  - 依赖 `~/.writ/messages.json`

---

## 3. 流媒体运行时层

### `mac/stream_gapless.py`

- 职责：整个电台的核心运行时。
- 具体负责：
  - 读取当前节目上下文
  - 从 `output/talk_segments/{show_id}` 取 talk 音频
  - 从 `output/music_bumpers/{show_id}` 取 AI bumper 音频
  - 用单个 `ffmpeg` 进程持续编码，保证无缝推流
  - 更新内存中的 now playing 状态
  - 把 now playing 原子写入 JSON 文件
  - 内嵌启动 API 线程
- 类型：主服务入口。
- 入口：
  - `uv run python mac/stream_gapless.py`
- 依赖关系：
  - 调用 `schedule.load_schedule()`
  - 调用 `api_server.start_api_thread()`
  - 调用 `play_history.get_history()`
  - 读取 `config/schedule.yaml`
  - 消费 `output/talk_segments/` 与 `output/music_bumpers/`

### `mac/api_server.py`

- 职责：对外暴露 HTTP API。
- 具体负责：
  - `/now-playing`
  - `/health`
  - `/stats`
  - `/schedule`
  - `/history`
  - `/messages`
  - `/discogs`
  - `/qr`
  - `POST /message`
- 类型：内嵌服务模块，不单独作为主进程启动。
- 入口：
  - 由 `stream_gapless.py` 调用 `start_api_thread(...)`
- 依赖关系：
  - 共享 `stream_gapless.py` 的 `_track_info`
  - 调用 `schedule.py`
  - 调用 `play_history.py`
  - 调用 `discogs_lookup.py`
  - 调用 `qr_generator.py`

### `mac/schedule.py`

- 职责：节目排期解析与当前节目决策。
- 具体负责：
  - 读取 YAML 排期
  - 校验排期覆盖是否完整
  - 支持 base + overrides
  - 支持跨午夜时间段
  - 在任意时间解析当前节目
- 类型：核心规则模块，也提供 CLI。
- 入口：
  - 代码调用：`load_schedule(...).resolve(...)`
  - 命令行：
    - `uv run python mac/schedule.py validate`
    - `uv run python mac/schedule.py now`
    - `uv run python mac/schedule.py shows`
- 依赖关系：
  - 读取 `config/schedule.yaml`
  - 被 `stream_gapless.py`、`talk_generator.py`、`listener_response_generator.py`、`api_server.py` 使用

---

## 4. 内容生成层

### `mac/content_generator/persona.py`

- 职责：统一定义电台人格系统。
- 具体负责：
  - 定义多个主持人 persona
  - 定义各 persona 的 prompt
  - 定义不同时段的 mood / operator_state / segment_types
  - 拼装主持人系统 prompt
- 类型：内容生成基础模块，不直接产出音频。
- 入口：
  - 代码调用：`build_host_prompt()`、`get_host()`、`get_host_voice()`
- 依赖关系：
  - 被 `talk_generator.py` 和 `listener_response_generator.py` 使用

### `mac/content_generator/talk_generator.py`

- 职责：生成长短 talk segment，并把脚本转成可播音频。
- 具体负责：
  - 根据节目类型选择 topic
  - 拼接 persona prompt + 节目上下文 + segment prompt
  - 调 Claude CLI 生成文案
  - 质量门禁：字数过短则重试
  - 调用 Kokoro TTS 渲染
  - 对 panel/interview 做多声道角色渲染
  - 输出 `.wav` 和脚本元数据 `.json`
- 类型：内容生成主入口。
- 入口：
  - `uv run python mac/content_generator/talk_generator.py`
  - 常见参数：
    - `--show <show_id>`
    - `--type <segment_type>`
    - `--topic <topic>`
    - `--count <n>`
    - `--all`
    - `--status`
- 输出：
  - `output/talk_segments/{show_id}/*.wav`
  - `output/scripts/talk_*.json`
- 依赖关系：
  - 调用 `persona.py`
  - 调用 `helpers.py`
  - 调用 `schedule.py`
  - 调用 `mac/kokoro` 运行时

### `mac/content_generator/listener_response_generator.py`

- 职责：把听众留言转换成可播出的“即时回应片段”。
- 具体负责：
  - 读取 `~/.writ/messages.json`
  - 选取未读消息
  - 用当前节目和当前主持人口吻生成 listener response
  - 渲染为音频
  - 写入当前节目队列目录
  - 将消息标记为已读
- 类型：内容生成入口，偏实时互动。
- 入口：
  - `uv run python mac/content_generator/listener_response_generator.py`
  - 常见参数：
    - `--status`
    - `--max-batch <n>`
- 输出：
  - `output/talk_segments/{show_id}/listener_response_*.wav`
  - `output/scripts/listener_response_*.json`
- 依赖关系：
  - 调用 `persona.py`
  - 调用 `helpers.py`
  - 调用 `schedule.py`

### `mac/content_generator/music_bumper_generator.py`

- 职责：为各节目生成 AI bumper 音乐库存。
- 具体负责：
  - 维护各节目的 caption pool
  - 生成 instrumental / vocal bumper
  - 把生成音频与元数据落盘
  - 统计库存，按最小库存阈值自动补足
- 类型：音乐内容生成入口。
- 入口：
  - `uv run python mac/content_generator/music_bumper_generator.py`
  - 常见参数：
    - `--status`
    - `--show <show_id>`
    - `--all`
    - `--count <n>`
    - `--min <n>`
- 输出：
  - `output/music_bumpers/{show_id}/*.{flac|mp3|wav}`
  - 同名 `.json` 元数据
- 依赖关系：
  - 调用 `mac/music_gen_client.py`
  - 依赖外部 `music-gen.server`
  - 引用 `music_pools_expanded.py`

### `mac/content_generator/helpers.py`

- 职责：内容生成公共工具层。
- 典型职责：
  - 调用 Claude CLI
  - 清洗 LLM 输出
  - 预处理 TTS 文本
  - 拉取 RSS 头条
  - 格式化新闻输入
- 类型：共享工具模块。
- 入口：
  - 无独立 CLI，供生成器模块 import
- 依赖关系：
  - 被 `talk_generator.py`、`listener_response_generator.py` 使用

### `mac/content_generator/music_pools_expanded.py`

- 职责：扩展各节目可用的 AI 音乐 caption 池。
- 类型：纯数据模块。
- 入口：
  - 被 `music_bumper_generator.py` import

---

## 5. 支撑能力层

### `mac/music_gen_client.py`

- 职责：封装对 `music-gen.server` 的 REST 调用。
- 具体负责：
  - 健康检查 `/health`
  - 调用 `/generate`
  - 解码 base64 音频并保存到文件
- 类型：外部服务客户端。
- 入口：
  - 代码调用：`is_server_available()`、`generate_music()`
- 依赖关系：
  - 被 `music_bumper_generator.py` 使用

### `mac/play_history.py`

- 职责：持久化播放历史，避免重复并输出统计。
- 具体负责：
  - SQLite 初始化
  - 记录播放
  - 查询最近播放
  - 查询 most played
  - 统计 listeners / time_period / vibe
  - 过滤最近播过的内容
- 类型：共享存储模块，也有 CLI。
- 入口：
  - 代码调用：`get_history()`
  - 命令行：
    - `uv run python mac/play_history.py stats`
    - `uv run python mac/play_history.py recent`
    - `uv run python mac/play_history.py most_played`
- 依赖关系：
  - 被 `stream_gapless.py`、`api_server.py` 使用
  - 存储到 `~/.writ/history.db`

### `mac/discogs_lookup.py`

- 职责：为当前播放音乐查 Discogs 元数据。
- 具体负责：
  - 解析曲名
  - 请求 Discogs API
  - 本地缓存命中和 miss
  - 生成统一结果结构
- 类型：外部元数据客户端。
- 入口：
  - 代码调用：`search_discogs()`、`get_discogs_url()`
  - 可直接用 `python mac/discogs_lookup.py` 做简单测试
- 依赖关系：
  - 被 `api_server.py` 使用
  - 依赖 `DISCOGS_TOKEN` 等凭证

### `mac/qr_generator.py`

- 职责：把 Discogs URL 生成 QR PNG / Data URL。
- 类型：工具模块。
- 入口：
  - 被 `api_server.py` 调用

### `mac/kokoro/tts.py`

- 职责：Kokoro TTS 封装与命令行测试入口。
- 类型：TTS 后端。
- 入口：
  - 作为命令行测试
  - 或被内容生成脚本内嵌调用
- 依赖关系：
  - 主要被 `talk_generator.py`、`listener_response_generator.py` 间接使用

### `mac/chatterbox/tts.py`

- 职责：另一套 TTS 能力，偏 voice cloning。
- 类型：备选 TTS 后端。
- 入口：
  - 命令行测试入口
- 依赖关系：
  - 当前主链路里并不是默认路径，更多是可选能力

---

## 6. 配置与数据层

### `config/schedule.yaml`

- 职责：定义所有节目、主持人、topic_focus、segment_types、bumper_style 和时段安排。
- 入口：
  - 被 `schedule.py` 解析

### `mac/config.yaml.example`

- 职责：本地运行示例配置。
- 入口：
  - 供手动复制为实际配置文件

### `config/icecast.xml.example`

- 职责：Icecast 配置模板。
- 入口：
  - 供本地 Icecast 服务使用

### `output/talk_segments/`

- 职责：talk 音频队列目录。
- 写入者：
  - `talk_generator.py`
  - `listener_response_generator.py`
- 消费者：
  - `stream_gapless.py`

### `output/music_bumpers/`

- 职责：AI bumper 音频库存目录。
- 写入者：
  - `music_bumper_generator.py`
- 消费者：
  - `stream_gapless.py`

### `output/scripts/`

- 职责：保存生成文本和音频元数据，便于追踪和调试。
- 写入者：
  - `talk_generator.py`
  - `listener_response_generator.py`

### `output/now_playing.json`

- 职责：对外同步当前播放信息。
- 写入者：
  - `stream_gapless.py`
- 消费者：
  - 前端 / 外部站点 / API 调试

### `~/.writ/messages.json`

- 职责：听众留言队列。
- 写入者：
  - `api_server.py` 的 `POST /message`
- 消费者：
  - `listener_response_generator.py`
  - `listener_daemon.sh`

### `~/.writ/history.db`

- 职责：播放历史 SQLite 数据库。
- 写入者：
  - `stream_gapless.py`
- 消费者：
  - `api_server.py`
  - `play_history.py`

---

## 7. 推荐阅读顺序

如果你要快速理解项目，建议按这个顺序读：

1. `README.md`
2. `config/schedule.yaml`
3. `mac/schedule.py`
4. `mac/content_generator/persona.py`
5. `mac/content_generator/talk_generator.py`
6. `mac/content_generator/music_bumper_generator.py`
7. `mac/content_generator/listener_response_generator.py`
8. `mac/stream_gapless.py`
9. `mac/api_server.py`
10. `writ`

---

## 8. 一句话总结每个核心入口

- `./writ`：总控台，负责启停系统。
- `uv run python mac/stream_gapless.py`：真正把节目播出去。
- `uv run python mac/content_generator/talk_generator.py`：生产主持人口播。
- `uv run python mac/content_generator/music_bumper_generator.py`：生产 AI 过场音乐。
- `uv run python mac/content_generator/listener_response_generator.py`：把听众留言变成可播回应。
- `uv run python mac/schedule.py ...`：校验并解析排期。
- `./run_operator.sh`：执行一轮 AI 运维。
- `bash mac/operator_daemon.sh`：持续自动运维。
- `bash mac/listener_daemon.sh`：持续监听留言并自动回信上播。
