# YouTube 模块

聊天打开 watch、短链、Shorts、live 或 embed 链接时先取可用字幕，没有可读字幕时用 oEmbed 取得标题和作者，注明缺口。

## 概述

YouTube 模块负责把用户在 YouTube 上的长期兴趣信号接入 OpenBiliClaw 画像链路，并在 discovery 阶段把 YouTube 视频作为候选供给。当前有四类入口：

- 浏览器扩展任务桥：`openbiliclaw init --yes-youtube` / `fetch-youtube` 入队 `yt_tasks(type="bootstrap_profile")`，扩展在已登录 YouTube 会话中读取观看历史、订阅和点赞。
- Google Takeout 离线导入：`openbiliclaw import-youtube <path>` 解析 `.zip` 或解压目录，把历史数据转换为统一事件。
- discovery 策略：`yt_search` / `yt_trending` / `yt_channel` 使用真实 YouTube 抓取结果产出 `source_platform="youtube"` 的 `DiscoveredContent`，由后台 producer 写入统一 `discovery_candidates` 待评估池。
- 后台 discovery producer：`YoutubeDiscoveryProducer` 在 YouTube 平台族低于候选池 quota 时独立 tick，不再由主 refresh replenishment plan inline 调度。

## 已实现功能

聊天阅读支持带时间点的发布字幕和自动字幕，优先中文和英文，保留语言与来源。

| 功能 | 状态 | 说明 |
|------|------|------|
| 聊天字幕 | ✅ | 保留所取轨的原始毫秒时间和文本，支持单链接索取后在聊天中保存 TXT 和 SRT。 |
| YouTube bootstrap 队列 | ✅ | `YtTaskQueue` 管理 `yt_tasks` 表，支持 pending / in_progress / completed / failed 状态、每日预算、过期 pending 清理、stale `in_progress` 租约回收（issue #178）和近期任务复用 |
| 扩展任务回写 | ✅ | 后端 `/api/sources/yt/task-result` 接收 `partial` / `ok` / `empty` / `failed`，单任务内合并去重，并通过 `source_bootstrap_state.json` 跳过跨任务旧条目 |
| YouTube bootstrap 选择器兼容 | ✅ | 扩展 `yt/task-executor.ts` 同时兼容 Polymer 旧卡片与 Lit 新卡片（`yt-video-card-renderer` / `yt-lockup-view-model` / `ytd-reel-item-renderer` 等），用 `queryIncludingShadow()` 递归读取 open shadow root 内的标题 / 链接 / 频道 / 封面，并优先匹配当前 `yt-lockup-view-model` 的 light DOM 类名（`a.ytLockupMetadataViewModelTitle` / `yt-content-metadata-view-model span.ytAttributedStringHost` / `yt-thumbnail-view-model img`），避免新版布局拉取 0 条或产生空标题信号（issue #173） |
| 扩展在线周期回拉 | ✅ | 默认由 `scheduler.source_incremental_enabled=false` 全局关闭；显式开启后，完整画像存在、初始化空闲且扩展 runtime-stream 在线时，runtime 才按 `[scheduler]` 全局/YouTube 间隔把同一 `bootstrap_profile` 任务纳入六来源全局串行 round-robin；手动初始化、手动拉取和 discovery 不受影响 |
| init 集成 | ✅ | `init --yes-youtube` 在抖音 collect 完成后才入队，避免多个前台 tab 任务争抢焦点 |
| 单源 smoke | ✅ | `fetch-youtube` 独立验证扩展、登录态和后端任务桥，不隐式重建画像 |
| Takeout 导入 | ✅ | `import-youtube` 支持 Google Takeout `.zip` 或目录，JSON / HTML watch history、subscriptions CSV、liked videos CSV |
| 统一事件转换 | ✅ | `yt_history -> view`、`yt_subscriptions -> follow`、`yt_likes -> like`，全部携带 `metadata.source_platform="youtube"` |
| `yt_search` discovery | ✅ | LLM 从真实画像生成 YouTube 搜索关键词，`scrapetube` 拉搜索结果（失败或 0 条时 fallback 到 `yt-dlp` 的 `ytsearchN:` 匿名搜索），再进入 LLM 相关性打分 |
| 自动搜索顺序 | ✅ | 优先选择未命中避雷的生成词或备用兴趣，保留用户输入顺序和总预算。 |
| `yt_trending` discovery | ✅ | 优先通过 YouTube InnerTube browse API 拉 trending feed；当前 `FEtrending` 返回 400 时会降级抓取 YouTube 公开 topic 页（gaming / sports / news / podcasts / live）的 `ytInitialData` 视频，再进入 LLM 过滤。刻意不加 `yt-dlp` 层：`/feed/trending` 已被 YouTube 下线（2026-07 实测重定向首页），yt-dlp flat 解析对 shelf 型 topic 页拿不到条目 |
| `yt_channel` discovery | ✅ | 从 DB 读取 `event_type=follow` 且 `metadata.source_platform="youtube"` 的订阅频道，优先 `scrapetube`（失败或 0 条时 fallback），频道 handle URL 走 `yt-dlp` fallback 拉最新视频 |
| 后台 discovery producer | ✅ | `YoutubeDiscoveryProducer` 独立调度 `yt_search` / `yt_trending` / `yt_channel`，按 `min_interval_minutes` 与每日执行 ledger 控制频率和预算；注入 `DiscoveryCandidatePipeline` 后只入待评估池并触发统一 batch 评估 / 入池 |
| 推荐点击回写 | ✅ | YouTube 推荐卡片打开时会把 `content_id / content_url / source_platform` 传给 `/api/recommendation-click`，事件和强画像信号保留 YouTube URL，不再退化成 B 站链接 |
| 原生保存与持久状态确认 | ✅ | favorite 精确使用 `OpenBiliClaw`，watch-later 只使用 renderer id 为 `WL` 的平台列表。legacy checkbox renderer 与新版 `toggleable-list-item-view-model` 都受支持；新版真实状态和点击点读取内层 `button[role=menuitem][aria-pressed]`，不会误点仅作 presentation 的外层组件。mutation 后页面未及时显示 selected 时，runner 会在终止旧 document sender 后重载同一视频；只有不同 `document_instance_id` 的新页面通过 READY，才执行 `verification_only` exact-row 检查。复核不创建 playlist、不点击 row，正面 membership 证据返回 `already_synced`，其它结果保留 `native_confirmation_not_observed`。任务 tab 从首次导航起禁止普通行为采集。 |

## 公开 API

`YoutubeSearchStrategy.discover()` 自动选词时，依据完整生效画像调整优先级再应用查询上限。显式传入的查询列表保持原样。

`get_public_captions(video_id)` 使用既有 yt-dlp 及海外网络策略。只从校验过的视频 ID 构造公开 watch 请求，最多尝试三条原语言 JSON3 字幕，每条上限 2 MiB。忽略空轨、自动翻译和非字幕链接。无可用轨时返回 None。返回的 `Document.track` 包含字幕和时间信息，未提供的结束时间保持为空。只取字幕数据，不传账户 Cookie、下载媒体或公开签名地址。

```python
from openbiliclaw.sources.yt_tasks import YtTaskQueue, yt_bootstrap_items_to_events
from openbiliclaw.youtube.takeout import parse_takeout
from openbiliclaw.discovery.strategies.youtube import YoutubeSearchStrategy
from openbiliclaw.youtube.client import YtScraperClient

queue = YtTaskQueue(database)
task_id = queue.enqueue_with_id(
    "bootstrap_profile",
    {
        "scopes": ["yt_history", "yt_subscriptions", "yt_likes"],
        "max_items_per_scope": 300,
        "max_scroll_rounds": 10,
    },
)

# Chrome MV3 service worker 休眠会丢 setTimeout，扩展任务超时后可用
# 后端租约回收把 stale in_progress 置为 failed，避免队列永久卡死。
queue.expire_stale_in_progress(("bootstrap_profile",))

events = yt_bootstrap_items_to_events(
    [
        {
            "scope": "yt_history",
            "title": "How transformers work",
            "channel": "3Blue1Brown",
            "video_id": "abc1234defg",
            "url": "https://www.youtube.com/watch?v=abc1234defg",
        }
    ]
)

takeout = parse_takeout("~/Downloads/takeout.zip")

yt_search = YoutubeSearchStrategy(
    client=YtScraperClient(),
    llm_service=llm_service,
)
```

后台 producer 通常由 `RuntimeContext` 构造：

```python
from openbiliclaw.runtime.youtube_producer import YoutubeDiscoveryProducer

producer: YoutubeDiscoveryProducer
result = await producer.produce_if_due(limit=20)
```

行为说明：

- v0.3.165+：steady-state 的 yt-dlp、scrapetube search/channel、InnerTube POST 和公开页面 HTML fallback 全部读取同一 `[network].mode`。`direct` 强制忽略环境代理，`system` 明确继承，`custom` 使用指定 URL；插件登录态初始化任务不受该后端出口配置影响。
- runtime 构造时会注入共享 `DiscoveryCandidatePipeline`；producer 对每个 strategy 拉到的 raw items 调 `enqueue_candidates(..., source_context="youtube")`，再 `drain_pending()`。
- 未注入 candidate pipeline 的旧调用方仍可用直接 discovery fallback。
- 返回 payload 的 `discovered` 是本轮入队或 drain 处理过的候选量，不等同于已经可立即推荐的 `pool_available_count`。

CLI/API 入口：

```bash
openbiliclaw init --yes-youtube
openbiliclaw init --no-youtube
OPENBILICLAW_NO_YOUTUBE=1 openbiliclaw init
openbiliclaw fetch-youtube --wait-seconds 240
openbiliclaw import-youtube ~/Downloads/takeout.zip --dry-run
```

后端 HTTP 端点：

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/sources/yt/next-task` | GET | 扩展轮询下一条 pending YouTube 任务 |
| `/api/sources/yt/task-result` | POST | 扩展回写单个 scope 的 partial / final 结果 |
| `/api/sources/yt/kick` | POST | CLI 入队后唤醒 runtime-stream，触发扩展立即 poll |

## 配置项

| 配置 | 默认值 | 说明 |
|------|------:|------|
| `OPENBILICLAW_NO_YOUTUBE` | 空 | 设为 `1` 时强制跳过 YouTube init，即使命令行传了 `--yes-youtube` |
| `OPENBILICLAW_YT_BOOTSTRAP_SCROLL_ROUNDS` | `10` | 每个 YouTube scope 的最大滚动轮数 |
| `OPENBILICLAW_YT_BOOTSTRAP_MAX_ITEMS` | `300` | 每个 YouTube scope 最多采集条目数 |
| `OPENBILICLAW_YT_BOOTSTRAP_WAIT_SECONDS` | `240` | CLI 等待扩展完成 bootstrap 的默认秒数 |
| `OPENBILICLAW_YT_BOOTSTRAP_DEDUPE_HOURS` | `6` | YouTube `bootstrap_profile` 近期任务复用窗口；设为 `0` 可关闭 |
| `OPENBILICLAW_YT_STALE_IN_PROGRESS_SECONDS` | `600` | YouTube `in_progress` 任务超过该秒数仍无终态时自动置 `failed`（issue #178） |
| `sources.youtube.enabled` | `false` | 是否启用 YouTube steady-state discovery 和候选池 quota |
| `sources.youtube.daily_search_budget` | `6` | `yt_search` 每日搜索 query 执行预算 |
| `sources.youtube.daily_trending_budget` | `50` | `yt_trending` 每日热门候选抓取预算 |
| `sources.youtube.daily_channel_budget` | `10` | `yt_channel` 每日订阅频道选择预算 |
| `sources.youtube.min_interval_minutes` | `60` | YouTube producer 两次执行之间的最小间隔；`0` 表示每个 refresh tick 都可检查执行 |

## 设计决策

- YouTube 默认在非交互式终端跳过。它需要浏览器登录态和前台 tab 滚动，脚本环境盲目启用容易抢焦点或得到 0 条信号。
- `OPENBILICLAW_NO_YOUTUBE=1` 优先级高于 `--yes-youtube`。环境变量用于机器级永久 opt-out，必须能覆盖脚本参数。
- YouTube 任务在抖音任务完成后才入队。两者都会打开前台 tab，串行执行能避免页面懒加载和焦点状态互相干扰。
- YouTube bootstrap 的任务表负责任务生命周期，`source_bootstrap_state.json` 负责跨任务事件去重；二者分离，保证原始 task result 仍可诊断，而旧条目不会重复进入画像更新。
- `yt_tasks` 只服务 bootstrap profile / smoke，不承载 steady-state discovery。日常补池由后端 `YoutubeDiscoveryProducer` 直接调用 YouTube strategies；正常 runtime 路径先写 `discovery_candidates`，再由共享 pipeline 做混源 batch 评估并 admission 到 `content_cache`。pool-source raw 统计会把待评估 YouTube 候选计入 raw material，避免重复过量抓取。
- stale `in_progress` 租约回收（issue #178）是第二道防线：MV3 service worker 休眠会丢失 `setTimeout`，扩展侧改用 `chrome.alarms` 做任务超时；后端在 `/api/sources/yt/next-task` 领取前和 `enqueue_yt_bootstrap` 入队前调用 `expire_stale_in_progress()`，把超过 `OPENBILICLAW_YT_STALE_IN_PROGRESS_SECONDS`（默认 600s）且没有 staged canonical 结果的 `in_progress` 任务置为 `failed`。带 `_openbiliclaw_terminal_status` 的 staged 结果保留不覆盖，仍由 `next_pending` 的 stale-reclaim 路径重新派发以修复投影。
- YouTube 新版卡片可能把内容渲染在 open shadow root 内；扩展侧 `queryIncludingShadow()` 按「light DOM 直查 → 自身 shadowRoot → 后代 shadowRoot」递归，且选择器覆盖新旧组件，避免 `Element.querySelector()` 不穿透 shadow root 导致 bootstrap 整页 0 条（issue #173）。
- Takeout 导入和扩展导入都走统一事件格式。下游 `analyze_events()`、`build_initial_profile()` 和 memory 层不需要理解 YouTube 原始文件或 DOM schema。
- discovery 输出统一使用 `source_platform="youtube"` 和 `content_id=<YouTube video id>`。`ContentDiscoveryEngine` 必须按跨源 content identity 去重和缓存，不能只按 B 站 `bvid`，否则多个 YouTube 候选会被空 `bvid` 合并成一条。
