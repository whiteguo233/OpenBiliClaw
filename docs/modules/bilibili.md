# B 站接入层

## 关注列表来源元数据

现有分页关注接口返回的明确特别关注标记（0/1）会保存在首次初始化或增量新增关注的事件中（`metadata.bilibili_special_follow`）；缺失或不可识别时保持未知。不改现有分页预算、排序、偏好权重或模型输入，不能保证包含预算之外的特别关注，也不会回填旧事件或把设为特别关注当作一次新关注。

`refresh_special_follow_group(owner_mid=...)` 供 RelatedChain 查询公开文档未保证的 `/x/relation/tag?tagid=-10` 账号分组响应。贡献者在 [#374](https://github.com/whiteguo233/OpenBiliClaw/pull/374) 报告真实账号返回数组；此实现未用真实账号复验。只在同一客户端会话经前后账号校验、结构正确且遇到短页时缓存正向成员；最多 5 页、每 15 分钟最多查一轮、整轮 6 秒；重复、异常、风控、达到页数上限一律不生产提示；旧提示最多存活 20 分钟，刷新失败即丢弃。空分组不推断取消，不修改关注事件、画像和持久化账号状态。

## 聊天内容研究（PR #150）

| 已实现能力 | 公开接口与行为 |
| --- | --- |
| 分集字幕 | `fetch_subtitle_track(url)` 读取原始起止时间和文字。`fetch_subtitle_text(url)` 保留文字接口。 |
| 本机转写 | `transcribe_preview(bvid, cid, title, *, extended=False, start=0)` 仅在用户明确要求单个视频链接的字幕、转写或讲解且字幕不可读时尝试。预览最多 3 MiB、60 秒、45 秒超时。明确要求完整或接续时从开头最多取 128 MiB，从指定秒起解码最多 30 分钟，10 分钟超时。只有从头读完且覆盖已知时长才标整集，续写文件保留原视频时间。 |
| 媒体边界 | 只读匿名可播分集，限 HTTPS bilivideo.com 子域，至多两次跳转且逐跳校验。FFmpeg 只处理临时本地文件，Whisper tiny 使用已有模型；Windows 后台任务不弹出命令行窗口。每进程一次一项，任务退出时清理。超时、缺组件、静音或起点超出可用媒体可能无结果，保留分集数据与缺口。 |
| 聊天阅读视频分集 | `get_subtitle_tracks(bvid, cid)` 取得该分集的字幕轨；播放器与研究阅读复用同一入口，播放器明确要求登录且没有可用字幕时抛出 `SubtitleLoginRequiredError`。按分集优先尝试中文、同语种人工轨，最多依次尝试三轨。不可读时保留播放、点赞、收藏、评论等整部作品统计、分集时长及简介。 |

扫码登录修复（2026-10-23）：`poll_qrcode()` 保留成功码 `0`，仅成功时返回本次响应的白名单 Cookie（内部字段 `cookie`，不返回前端）。主账号和大肥鱼扫码接口优先使用响应 Cookie，兼容旧 URL 参数回退；大肥鱼仍执行独立账号校验。网页、插件与移动端共用后端逻辑，CLI 登录路径未变。无配置、依赖或安装流程变更。

> API 优先的 B 站数据访问层，包含 Cookie 认证、核心 API 封装和 agent-browser 浏览器集成。

## 概述

`BilibiliAPIClient.get_video_comments()` 在 `CommentInfo` 中保留评论 `ctime`（Unix 秒）、`reply_count` 与 `avatar`；缺失时使用 `0 / 0 / ""`，经 HTTP 评论接口透传给原生客户端展示。

`CommentInfo` 还携带 `rpid` / `root` / `parent`（2026-10-19 起，默认 `0`）：`root` 是楼层根评论、`parent` 是被回复的那条，配合 `post_comment(root=..., parent=...)` 就能发楼中楼。蓝鱼实验室是第一个消费方；旧调用方不读这三个字段时行为逐字节不变。

`get_space_profile(mid)` 用 WBI 签名的 `/x/space/wbi/acc/info` 匿名查公开资料（`name` / `mid` / `sign`），供蓝鱼在主号 Cookie 失效时解析主人昵称；该接口可能返回 `-352 风控校验失败`，调用方按「查不到」处理。

`send_private_message(uid, text)` 走 `api.vc.bilibili.com/web_im/v1/web_im/send_msg`（与评论共用 Cookie + csrf，另带 `referer`）；蓝鱼实验室的「私信通知」用它，上游拒绝 / 风控返回真实错误码。

`get_reply_notifications(limit=...)` 读取消息中心的 `/x/msgfeed/reply`（「回复我的 / @我」）：每条通知带 `item.at_details`（这条评论 @ 了谁）与 `item.subject_id`（视频评论为 `aid`），蓝鱼实验室的 @ 主人联调用例靠它证明提及真的到达；生产链路不依赖该接口。

`get_video_comments(limit=...)` 同日改为**翻页取满**：`/x/v2/reply/main` 单次最多返回一页且会忽略过大的 `ps`，所以按 `cursor.next` 走到 `is_end` / 空页 / 游标缺失 / 上限 5 页为止（每次请求 `ps ≤ 20`）。上游没有 `cursor` 字段时仍只发一次请求，老的返回结构行为不变。

`bilibili/` 包是系统访问 B 站 API 的唯一出口；B 站 steady-state discovery 还会通过 `sources/bili_tasks.py`、`runtime/bilibili_producer.py` 和浏览器扩展提供搜索兜底任务桥。整体分四层：

1. **AuthManager** — Cookie 管理和登录验证
2. **BilibiliAPIClient** — HTTP API 封装（主访问路径）
3. **BilibiliBrowser** — agent-browser CLI 封装（API 无法覆盖的操作）
4. **Bili extension search fallback** — API 搜索进入冷却或暴露短期 DOM fallback 降级信号且扩展在线时，后端可入队搜索任务；扩展打开真实搜索页、抓渲染后的结果并回传统一候选池

## 已实现功能

| 任务 | 状态 | 说明 |
|------|------|------|
| 3.1 Cookie 认证 | ✅ | set / load / validate / clear + CLI auth 命令 + 运行时 cookie 回退 |
| 扩展 Cookie 自动同步 | ✅ | 浏览器扩展可 POST `/api/bilibili/cookie` 持久化 Cookie；后端在 background runtime-stream 连接且缺 Cookie 时会发 `bilibili_cookie_sync_requested` 主动要求扩展回传。guided init 期间异值推送暂存到 `data/runtime/staged_bilibili_cookie.json`、init 完成后自动应用（`runtime-status` 的 `bilibili_cookie_staged` 可见）；写入探针遭遇传输失败时短退避重试后以显式 unverified 标记落盘（账号同步每轮复检兜底），平台明确 -101 仍拒绝；凭据落盘即清 `account_sync_state.json` 残留的 `auth_expired` 横幅状态 |
| 同账号会话刷新 | ✅ | 同步后更新共享客户端的请求头和 CSRF 状态，保留后台循环。切换账号时先等待旧任务结束。 |
| 扫码登录 | ✅ | 成功码 0 精确判定，读取本次响应 Set-Cookie，调用方兼容 URL 参数 |
| 3.2 核心 API | ✅ | 10+ API 方法 + 限流 + 统一错误处理 |
| 移动端播放画质 | ✅ | DASH 候选先匹配请求的 `qn`，再在同画质内选择 `preferred_codec`；目标画质不可用时保留候选流回退，`video.qn` 始终表示实际返回的画质。 |
| 登录态诊断 | ✅ | 任意 `_get_json()` endpoint 返回 `-101` 时抛 `BilibiliAuthExpiredError`；日志使用固定 session-expired 文案提示重新登录或保持扩展在线，不复制远端 message/body。 |
| 搜索 WBI 化与 412 软降级 | ✅ | `search()` 现会先从 `nav` 获取 WBI key，走 `/x/web-interface/wbi/search/type`；遇到 `412 Precondition Failed` 时会记录 warning 并返回空结果，避免拖垮整轮 discover |
| 搜索风控冷却（分级） | ✅ | 412（显式 IP 封禁）即时进入硬冷却（base 600s）；`v_voucher`（多为 WBI key churn / 轻限流）改为**阈值化软冷却**——单个关键词耗尽重试只记一次 streak、不触发冷却（整轮其余关键词 + 共用此冷却的 explore 继续出货），但会打开短期 `search_dom_fallback_remaining()` 信号让扩展可补一轮真实搜索页；连续 `_SEARCH_VOUCHER_BLOCK_THRESHOLD`（默认 3）个关键词级耗尽才启用进程级 cooldown（base 缩到 180s）；一旦怀疑风暴（streak>0）后续关键词只做单次快探测、不再每词 ~21s 硬抗，任一成功即清零 streak。冷却与 DOM fallback 状态除在同进程所有 BilibiliAPIClient 实例间共享外，还会落盘到 `<data_dir>/bilibili_search_backoff.json`（墙钟 deadline，`memory/json_state.py` 文件锁读-改-写，fail-open），API 主进程 / worker / discovery worker 跨进程按「最保守者赢」合并；escalation 档位与 streak 只在事故窗口（最长冷却 1800s）内合并，任一进程搜索成功后清零并传播；冷却窗口过半时放行一次单 attempt 恢复探测（每窗口一次、跨进程共享预算），成功即提前解除冷却 |
| 扩展搜索兜底任务桥 | ✅ | `BilibiliExtensionSearchProducer` 在 `search_cooldown_remaining()>0` 或 `search_dom_fallback_remaining()>0`、扩展 presence 在线、B 站池子低于 quota 时入队 `bili_tasks(type="search")`；扩展后台打开 `search.bilibili.com/all?keyword=...`，content script 抓渲染后的搜索卡片并 POST `/api/sources/bili/task-result`，后端写入 `discovery_candidates`，后续仍由统一 evaluator 判断是否入池 |
| 近期供给 lane | ✅ | API 与扩展搜索都在既有请求/关键词预算内把每轮第 1 个 query 标为 `order="pubdate"`，最多取 5 条；它仍使用 `source_strategy="search"` / `bili-extension-search` 与同一 admission 规则，只用 `discovery_lane="recent"`、`source_context` 和 raw payload 保留可回放的检索来源。 |
| 弹幕 fetch outcome | ✅ | `get_danmaku_texts_result()` 区分 `success`（可为空）、`no_data` 与 `transient_failure`；HTTP、XML、限速和网络异常保留原因并交给上层重试。HTTP 200 但根元素不是 B 站 `<i>`（包括 HTML challenge）不会伪装成成功空结果。`get_danmaku_texts()` 继续提供只返回文本列表的兼容包装 |
| 初始化观看历史 | ✅ | 保留视频时长和播放位置。单凭跳转到片尾无法确认完播。 |
| 账户侧同步来源 | ✅ | 已支持 history / favorites / following 三类长期信号，供后台低频同步使用；favorites 会按收藏夹分页补齐到预算上限；同步事件会带 `metadata.signal_strength` 供偏好分析区分证据强弱 |
| 原生收藏 / 稍后再看写入 | ✅ | `BilibiliAPIClient` 新增认证 form POST、exact-title 收藏夹复用/创建、视频收藏和稍后再看写入；`BilibiliNativeSaveAdapter` 将 B 站 application code 归一化为 saved-sync 状态，并已由 `RuntimeContext` 注册到平台中立 `/api/saved/*`。UI 仍属后续任务；默认关闭自动同步，旧 B 站保存端点仍只写本地。 |
| 分区 id 与视频标签 | ✅ | `get_video_info()` 从同一 `/x/web-interface/view` 响应补填 `tid` / `tid_v2`（零额外请求）；新增 `get_video_tags(bvid)` 走 `/x/tag/archive/tags` 取标签名（匿名可用，响应远轻于 `/x/web-interface/view/detail`）。**实测（2026-09-11，8 个分区各 1 个样本）**：`/view` 响应**不含 `tag` 数组**，`tname` / `tname_v2` **恒为空字符串** —— 因此该路径下 `VideoInfo.tags` 保持 `None`，标签名只能由 `get_video_tags()` 显式获取。 |
| 3.3 agent-browser 集成 | ✅ | navigate / get_page_content + CLI browser 命令 |
| /view 进程内缓存 | ✅ | `get_video_view_data()` 对成功响应做进程级 LRU 缓存（TTL 600s、上限 512 条，键含 SESSDATA 指纹以区分匿名 / 登录响应）：同一轮 discovery 里推荐打分、danmaku / 字幕 / play 的 cid 解析、收藏写入的 aid 解析复用同一次请求，失败永不缓存 |

### Danmaku outcome API

`BilibiliAPIClient.get_danmaku_texts_result(cid, limit=...)` 返回
`DanmakuFetchResult(status, texts, reason)`；`status` 为 `success`、`no_data` 或
`transient_failure`。HTTP 200 的非 `<i>` 根元素也属于 `transient_failure`。持久化调用方必须使用该结果保留成功空结果与可重试失败的区别；旧
`get_danmaku_texts()` 仅作为返回文本列表的兼容包装。

## 公开 API

`poll_qrcode(qrcode_key)` 返回 `status/message/url/qrcode_key/raw_code/cookie`；`cookie` 仅包含成功响应的凭据白名单，供后端持久化，不对前端暴露。非成功状态不返回 Cookie，不能凭 URL 非空判定成功。

`BilibiliAPIClient.get_play_info(bvid, cid=None, qn=80, preferred_codec="avc")` 为 `/api/bilibili/player/play-url` 返回视频、音轨、选集、字幕与弹幕地址。B 站 DASH 响应可能同时包含多档清晰度，`qn` 匹配优先于编码偏好；不能直接取第一个 AVC 流，否则 480P 请求会错误返回 1080P。若目标画质不在实际候选中，保留既有回退行为，调用方应以响应中的 `video.qn` 判断实际画质。

### AuthManager

```python
from openbiliclaw.bilibili import AuthManager

manager = AuthManager(data_dir=Path("data"))
manager.set_cookie("SESSDATA=abc; bili_jct=xyz")  # 持久化到 data/bilibili_cookie.json
manager.load_cookie()                              # 从磁盘恢复

status = await manager.validate_cookie("SESSDATA=abc")
# AuthStatus(has_cookie=True, authenticated=True, username="alice", user_id=10086)

status = await manager.get_status()  # 加载本地 cookie 并验证
manager.clear_cookie()               # 删除 cookie 文件
```

### 运行时 Cookie 解析

```python
from openbiliclaw.bilibili.auth import resolve_runtime_cookie

cookie = resolve_runtime_cookie(
    data_dir=Path("data"),
    configured_cookie="",
)
# 优先使用 config.toml 中的显式 cookie；
# 若为空，则自动回退到 auth login 保存的 data/bilibili_cookie.json
```

### BilibiliAPIClient

`BilibiliAPIClient.try_refresh_cookie(cookie)` 在首次登录、同账号更新或退出时返回 `True`，同步清理 HTTP Cookie、WBI 和特别关注缓存。提交操作在限流等待后复核 CSRF，避免把旧令牌发给新会话。换号或无法判定旧账号时返回 `False`，由 API 交接旧任务并重建本地运行时。

```python
from openbiliclaw.bilibili import BilibiliAPIClient, BilibiliAuthExpiredError

# v0.3.153+：客户端 trust_env=False——恒直连，不继承环境变量 / 系统代理
# （代理出口 IP 常触发 B站 风控，已登录也会显示"未登录"）。
# 网络必须走代理时用 proxy= 显式指定（对应 config.toml [bilibili].proxy）。
client = BilibiliAPIClient(cookie="SESSDATA=abc", min_request_interval=0.2, proxy=None)

# 认证
try:
    nav = await client.get_nav_info()  # NavInfo(is_login=True, uname="alice", mid=10086)
except BilibiliAuthExpiredError:
    # Cookie 已过期或未登录；重新登录 B 站，或保持浏览器扩展在线自动同步新 Cookie
    raise

# 观看历史（cursor-based 分页）。progress 是最后播放位置（秒），跳转也会改变它。
history = await client.get_user_history(max_items=200)
all_history = await client.get_user_history(max_items=0)  # 拉取全部可用历史

# 搜索
results = await client.search("纪录片", page=1, order="pubdate")
# search 请求会使用 WBI 签名 + 搜索页 Referer；
# 若 B 站返回 412 或连续 v_voucher，则这里会保守返回 []，
# 并让进程内后续 search 短期冷却。
remaining = client.search_cooldown_remaining()

# 收藏
folders = await client.get_favorite_folders()  # list[FavoriteFolder]
folder_items = await client.get_favorites(media_id=folders[0].media_id, max_items=100)
all_fav = await client.get_all_favorites(
    max_folders=10,
    max_items_per_folder=50,
    max_total_items=300,
)
# max_total_items 是跨收藏夹总预算；不传时仅按每个收藏夹的 max_items_per_folder 控制。

# 原生保存（会修改 B 站账号；仅在用户明确触发同步后调用）
folder = await client.ensure_favorite_folder("OpenBiliClaw")
await client.add_video_to_favorite("BV1xx411c7mD", folder.media_id)
await client.add_video_to_watch_later("BV1xx411c7mD")

# 关注（mtime = 关注时间，epoch 秒；0 = 上游未返回）
following = await client.get_following(page=1, page_size=50)  # list[FollowingUser]

# 视频
video = await client.get_video_info("BV1xx411c7mD")  # VideoInfo
# video.cid / video.tid / video.tid_v2 都来自同一次 /view 响应（零额外请求）
# video.tags 在该路径下恒为 None：/view 不返回 tag 数组（实测 2026-09-11）
tags = await client.get_video_tags("BV1xx411c7mD")  # ["三角洲行动", ...]（匿名可用；失败会抛错）
related = await client.get_related_videos("BV1xx411c7mD")

# 评论
comments = await client.get_video_comments("BV1xx411c7mD", limit=20)  # list[CommentInfo]
notices = await client.get_reply_notifications(limit=20)  # 消息中心「回复/@我」，原始 item 列表

# 排行榜
ranking = await client.get_ranking(rid=0)

await client.close()
```

### BilibiliBrowser

```python
from openbiliclaw.bilibili.browser import BilibiliBrowser

browser = BilibiliBrowser(executable="agent-browser", headed=False)
print(browser.is_available)  # True / False

result = await browser.navigate("https://www.bilibili.com/video/BV1xx411c7mD")
content = await browser.get_page_content("https://www.bilibili.com/video/BV1xx411c7mD")
```

### BiliTaskQueue

```python
from openbiliclaw.sources.bili_tasks import BiliTaskQueue

queue = BiliTaskQueue(database)
task_id = queue.enqueue_with_id(
    "search",
    {
        "query": "机械键盘 声音",
        "limit": 5,
        "order": "pubdate",
        "discovery_lane": "recent",
        "source": "bili-extension-search",
    },
)
task = queue.next_pending()
# 扩展只能回传领取时返回的 opaque ID；后端先 stage 再投影并终结。
canonical = queue.stage_callback(
    task_id, task["claim_token"], status="ok",
    videos=[{"bvid": "BV...", "title": "..."}], debug=None, error="",
)
# 完成幂等候选入库后才调用 complete_projected_callback。

```

任务端点：

- `GET /api/sources/bili/next-task`：扩展领取最旧 pending / 过期任务，领取后标记 `in_progress` 并创建新 claim token。响应 `id` 是 opaque `task_id~claim_token`，旧扩展原样回传兼容。已有 staged final 优先本地恢复，返回 204，不重开搜索页。
- `POST /api/sources/bili/task-result`：接收 `ok` / `partial` / `empty` / `failed` 结果；先 fence 当前租约，再持久化 canonical partial/final payload，视频结果转换为 `DiscoveredContent` 后幂等写入 `discovery_candidates`。终态投影通过后任务与关键词同一 SQLite 事务终结；写入失败可重试或下一次 poll 恢复。过期的旧领取标识返回 409；升级前未带 token 的在飞任务立即可重领。任务 payload 带 `discovery_lane="recent"` 时，候选保存 `source_context="bili-extension-search:recent"` 与同名 raw provenance，但不改变策略、评分或 admission 阈值。
- `POST /api/sources/bili/kick`：通过 runtime stream 广播 `bili_task_available`，让扩展可立即 poll。

扩展侧协议：

- `background/bili-task-dispatcher.ts`：轮询 `/api/sources/bili/next-task`，收到 search task 后打开后台搜索页；近期任务会把 `order=pubdate` 写入真实 B 站 URL。tab ready 后向 B 站 content script 发送 `BILI_TASK_EXECUTE`；如果 Chrome 报 content script listener 暂未就绪，会在 8 秒窗口内短重试，避免真实页面 complete 早于 isolated content script 注册时把任务误标失败。
- `content/bili/task-executor.ts`：不直连 B 站 API，不生成 WBI 签名，只读取真实页面已渲染的 `.bili-video-card` / `.video-list-item` 等结果卡片，提取 `bvid/title/up_name/url/cover_url/view_count/duration/description`。
- `service-worker.ts`：监听 runtime stream 的 `bili_task_available` 事件做即时 poll，接收 `BILI_TASK_RESULT` 并回传后端；普通 alarm 作为兜底。

真实端到端验证：

```bash
BILI_EXTENSION_E2E=1 .venv/bin/pytest tests/test_bili_extension_browser_e2e.py -q -s
```

该 harness 使用临时后端和临时 SQLite，不污染生产数据；它等待真实扩展 runtime-stream presence，强制进程内 B 站 search cooldown，再由真实 `BilibiliExtensionSearchProducer` 入队，最后要求扩展打开真实 `search.bilibili.com` 页面并完成 DOM 结果回传。

### 数据结构

| 类 | 用途 |
|----|------|
| `NavInfo` | 登录用户基本信息（is_login, uname, mid） |
| `VideoInfo` | 视频详情（标题、UP主、播放/点赞/收藏数等） |
| `FavoriteFolder` | 收藏夹元数据（media_id, title, media_count） |
| `FavoriteFolderWithItems` | 收藏夹 + 内容列表 + truncated 标记 |
| `FollowingUser` | 关注用户（mid, uname, sign, mtime, special）；`mtime` 是 `/x/relation/followings` 返回的关注时间（epoch 秒），缺省为 0 表示上游没给——不拿抓取时刻顶替，否则一次同步会把整份关注列表写成同一秒；special 是三态布尔字段，缺失为 None |
| `CommentInfo` | 评论（mid, uname, message, like_count；`rpid` / `root` / `parent` 用于楼中楼回复，默认 0） |
| `AuthStatus` | 认证状态（has_cookie, authenticated, username 等；`network_error=True` 表示校验死在传输层——代理 / 风控 / 超时——而非 Cookie 失效） |
| `BilibiliAuthExpiredError` | 任意 `_get_json()` endpoint 返回 `-101` 时的专项异常，仍继承 `BilibiliAPIError` |
| `BilibiliFavoriteDuplicateError` | 仅最终 `/x/v3/fav/resource/deal` POST 返回 `11201` 时产生的安全 operation-tagged 异常；folder/resolver 同码不会变成 duplicate success。 |

`BilibiliAPIError.code` 保存可供 adapter 判定的数值 application code。认证 POST 在网络前通过 `SimpleCookie` 同时校验 `SESSDATA` 与 `bili_jct`；缺失时抛 `BilibiliAuthExpiredError(code=-101)`。GET/POST 共用脱敏 HTTP mapping，只暴露 method、endpoint 与安全 code，不复制 request/response body/message，也不输出 Cookie 或 CSRF；HTTP 412/429 分别转换成 `-412/-429` 并保留原始 HTTP exception 作为 cause。`-101` 在所有 `_get_json()` 路径统一使用固定脱敏异常/日志，不再只特判 `/nav`。

## 配置项

```toml
[bilibili]
auth_method = "cookie"  # "cookie" | "qrcode" | "none"
cookie = ""

[bilibili.browser]
executable = ""    # 留空使用全局安装的 agent-browser
headed = false     # 调试时设为 true
```

## 设计决策

1. **API 优先**：所有能通过 API 完成的操作走 API，browser 仅作备选
2. **统一请求助手 `_get_json()`**：收敛 HTTP 错误映射 + code≠0 检查 + 限流，并允许少量按请求覆盖 headers
3. **轻量限流**：per-client 最小间隔 0.2s，不做全局令牌桶
4. **Protocol DI**：`AuthManager` 通过 `api_client_factory` 注入 API 客户端，测试友好
5. **运行时优先级**：命令和本地服务优先使用显式配置的 cookie；若未配置，则自动回退到 `auth login` 已保存的 cookie，避免首次登录后还要重复把 cookie 写进 `config.toml`
6. **后端可主动请求扩展同步**：`/api/runtime-stream?client=background` 连接建立时，如果 `resolve_runtime_cookie()` 解析不到有效 Cookie，后端会先发 `bilibili_cookie_sync_requested`，扩展收到后立即 POST 当前浏览器 Cookie 到 `/api/bilibili/cookie`
7. **账户侧长期信号分层**：`history / favorites / following` 作为低频同步来源，用来补插件实时事件看不到的长期偏好变化
8. **搜索 WBI 对齐 + 保守降级**：B 站搜索已切到 WBI 路径；客户端现在会复用 `nav` 的 WBI key 对齐浏览器搜索链路，剩余 `412` / `v_voucher` 再降级为空结果，避免把单次 search 失败放大成整轮 refresh 错误
9. **Cookie 过期显式化**：所有 `_get_json()` endpoint 的 `-101` 都与普通业务错误分开处理，日志和异常文本使用固定 session expired / re-auth 提示，不复制远端 message/body；上层仍可按 `BilibiliAPIError` 统一兜底
10. **进程级 search 冷却（分级）**：`BilibiliAPIClient.search()` 把 412 与 `v_voucher` 拆开处理——412 即时硬冷却（base 600s）；`v_voucher` 走 `_record_voucher_block()` 阈值化，连续 `_SEARCH_VOUCHER_BLOCK_THRESHOLD`（默认 3）个关键词耗尽才设共享 cooldown（base 180s），单个被风控的关键词不再让整轮 search + explore 归零十几分钟，`_reset_search_cooldown_backoff()` 在任一成功时清零 streak 与升级档位。dedicated search clients 和主 runtime client 仍通过 `search_cooldown_remaining()` 共享同一状态；该状态经 `bilibili/search_backoff.py` 落盘 `<data_dir>/bilibili_search_backoff.json`（墙钟 deadline + 文件锁读-改-写，不可写时完全退回进程内行为），CLI 四进程布局下 API 主进程的 412 硬冷却与 worker 侧 v_voucher 软冷却 / DOM fallback 信号不再互相不可见；冷却窗口过半时 `search()` 放行一次单 attempt 恢复探测（探测预算经状态文件 `activated_at` / `last_probe_at` 跨进程共享，每窗口最多一次、失败经正常 412 / v_voucher 路径重新武装冷却），成功即清除全部冷却状态，风控解除的发现时间从最长 1800s 空转缩短到约半个窗口
11. **扩展兜底只做冷却时补位**：B 站 API 搜索仍是主路径；后端搜索任务只在服务端搜索冷却且浏览器 presence 在线时触发，避免常驻打开搜索页或把插件变成主 crawler。扩展侧只抓用户真实会话中可见的渲染结果，不在 isolated world 里伪造签名请求；background 对 `BILI_TASK_EXECUTE` 做短重试以吸收 content script 注入时序抖动；回传结果也不直接入正式池，而是进入统一候选待评估池，继续复用跨源评估、去重和 admission 规则。
12. **账号写入 fail closed**：收藏/稍后再看在视频信息 lookup 前先验证 `SESSDATA + bili_jct`；BV → aid 通过 `_get_json()` 解析 application code，只有非 bool 的正整数 aid 才允许发写 POST。只有最终 favorite resource-deal POST 的 `11201` 会被 client 包装成 `BilibiliFavoriteDuplicateError`，adapter 还要求 resolved action 为 favorite 才映射 `already_synced`；folder/resolver 的 generic `11201` 及非 favorite route 的 duplicate 异常保持 failed。watch-later 的 `90003` 是视频不可用并固定返回 failed。
13. **收藏夹并发单飞范围**：每个 `BilibiliAPIClient` 按 exact title 持有实例内 `asyncio.Lock`；进入锁后重新查询再决定创建，只避免同一个 client 实例内的并发调用重复创建 `OpenBiliClaw`。不同 client（即使使用同一账号）、不同进程或 event loop 之间没有协调；不宣称 account/process 级全局单飞。
14. **近期 lane 不扩张请求预算**：生产 composition 只把既有第 1 个 search query 改为 `pubdate` 并收窄到 5 条，不复制关键词、不新建 source strategy，也不提高候选 admission 配额；其 provenance 只用于回放与诊断，避免把“较新”误当成“更相关”。
15. **跨进程冷却清除、并发锁与凭据安全**：`search_backoff.py` 通过 `cleared_at`/`generation` 使恢复探针清除动作跨进程传播、禁止过期冷却复活、采用单锁原子 CAS `try_consume_search_recovery_probe()` 且不永久缓存失败的 `None` 状态路径；`BilibiliAPIClient` 为限频与 WBI key 刷新增加 `asyncio.Lock`，保护 `resp.json()` 解析，为 `/x/player/wbi/v2` 补齐 WBI 签名，并使 `get_related_videos()`/`get_ranking()` 统一经限频与 `code` 校验；`AuthManager` 复用 `SecretJsonStore` 实现 `0o600` 原子落盘与损坏 JSON 安全回退；`BilibiliBrowser` 为 `communicate()` 补充超时与取消强杀清理。

## B 站清单双向同步（#144）

桌面 Web 与移动 Web 的「内容库 → B 站清单」需要手动读取收藏夹、选择清单、再更新快照。现有收藏夹读取增加 `get_favorites_page`，保留原有 `get_favorites` 行为；`get_watch_later_page` 复用 B 站 [稍后再看页面](https://www.bilibili.com/watchlater/) 的 GET 分页路径 `/x/v2/history/toview/web`，只读 `count/list`，剔除分组标记。匿名返回登录要求。已在真实登录账号验收桌面和手机 Web 的收藏夹及跨页稍后再看读取；对真实账户没有发出修改请求。

最多选 5 个收藏夹，可另选稍后再看，每个列表最多 5 页 × 20 个条目，整轮最多 35 秒。只展示能确认 BV 号的视频；目录数量与实际行数不一致、上游丢字段、跨页重复、达到页数上限仍有更多数据等情况视为不完整。认证出错或整轮超时不发布；来源错误或不完整保留该清单旧快照，不用缺行推断删除。限流后本轮不再读后续清单。

手动核对选中列表与本地对应类型的 B 站条目后，可以逐条添加或移除任一侧的成员关系（另一侧不受影响），也可先预览确切的 BV 号并批量补入一侧（每批最多 8 条、只加不删）。本地两种清单仍保持扁平；不会自动把选中的不同 B 站收藏夹串起来，无后台任务、无自动删除传播。界面展示每个清单前 100 条；无异常的截断只表明未展示后续条目，不用缺行推断删除。出站新增使用独立的最多 300 条单清单核对预算来证明缺项，跨过该上限不新增；更大的清单仍可操作在前 100 条中已重新证实存在的条目。异常、漂移或限流时保留原快照、不提供修改。每次操作须确认方向、目标列表和条目，并重新核对当前登录、需要的存在或缺项证据和原侧实际存在；站内写入复用现有收藏/稍后再看接口，失败或结果未知停止批次，不自动补发。已接受的站内操作需要刷新快照独立核对，不能把 HTTP 成功等同于快照已更新。

B 站收藏参与画像的方式未变：初始化与用户主动开启的账号同步使用站内真实收藏、收藏时间及文件夹来源；清单浏览、复制到本地、稍后再看都不会另外合成画像行为。真实站内读已验收；新写入用真实 Web、FastAPI、SQLite 与上游接口夹具验收，未修改测试者的真实 B 站收藏。
