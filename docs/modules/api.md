# 后端 API

## 推荐评论的撤回命令（待发布）

`POST /api/feedback` 接受 `feedback_type=comment` 和完整备注“撤回长期偏好：天文摄影”。接口保存原话，统一兴趣更新器按原批次规则在本地处理撤回。返回的事件 ID 表示已接收，最终状态以后台消费完成后的偏好记录为准。

## 委托循环恢复（待发布）

| 组件 | 行为 |
| --- | --- |
| `RuntimeContext.delegated_owner_health(*, recovering=frozenset())` | 分别检查发现和账号同步的心跳。对正在代管的任务使用更短的新鲜度窗口，避免同一条心跳被连续计数。 |
| API 生命周期 | 启动宽限期后持续监测。缺失的循环单独启动，外部心跳连续两次恢复时只取消对应的本地任务。停机时先停止监测。HTTP 接口保持不变。 |

## 推荐批次的平台分散（待发布）

| 接口 | 行为 |
| --- | --- |
| `GET /api/config` | 返回 `scheduler.batch_platform_cap`。旧配置缺省为 0，关闭平台分散。 |
| `PUT /api/config` | 只接受 0–10 的 JSON 整数。省略该字段时保留原值，传入布尔值、浮点数、字符串、`null` 或越界值时返回 HTTP 400，原配置不变。 |

旧客户端在 `PUT /api/config` 中只提交部分 `scheduler.pool_source_shares` 时，保留未提交平台的已有权重。例如仅调整 B 站权重时，微博权重和 `batch_platform_cap` 均保持原值。如需恢复某个平台的默认权重，显式提交该权重。

## 免费模型账户诊断（待发布）

| 已实现功能 | 公开接口与行为 |
| --- | --- |
| 设置探测 | `POST /api/config/probe-service` 的实例、链、向量和兼容免费探测沿用 HTTP 200。确认共享余额或安装额度错误时，`ok=false`、`retryable=false`，原有 `error_code` 返回 `BALANCE_LOW` 或 `QUOTA_EXCEEDED`。只依据本次探测，空向量不套用历史警告。 |
| 初始化与会话 | `GET /api/init-status`、`POST /api/init` 保留原来的未就绪原因和详情字段。向量失败提示与探测同批缓存，切换配置后失效。聊天 SSE 错误与持久化的失败轮次使用相同的安全提示。 |

## B 站搜索任务回调耐久性（待发布）

`GET /api/sources/bili/next-task` 返回 opaque lease ID；`POST /api/sources/bili/task-result` 原样回传该 ID，partial/final/fail 都进行 fencing，过期 ID 返回 409。canonical receipt 先落盘，再幂等投影候选，终态与关键词共同提交；已入库前的失败可重试。费用状态新增 `llm_daily_budget_state=unavailable`，不等于零花费。

## 安全边界与生命周期加固（2026-12-24）

| 已实现能力 | 行为与契约 |
| --- | --- |
| `GET /api/image-proxy` 路由 | 独立进程与进程内回退共用网络策略。知乎图片直连，若本机只返回合成地址且该域名允许使用已配置代理，可通过代理复核 DNS。使用代理的普通海外封面可在解析传输失败、429 或 5xx 后改用备用解析服务，仍验证全部地址。请求、成功响应和错误状态码不变。 |
| `/api/image-proxy` 光栅白名单与沙箱头 | 进程内回退与独立 `image-service` 转发双路径均强制 `media_type` 属于 `image/jpeg`/`image/png`/`image/webp`/`image/gif`/`image/avif`（拒绝 `image/svg+xml` 返回 `415`），并附带 `Content-Security-Policy: default-src 'none'; sandbox` 与 `X-Content-Type-Options: nosniff`。 |
| LLM `base_url` 变更防 Key 外泄 | `_apply_llm_update`（覆盖 `PUT /api/config`、`POST /api/config/probe-service`、`POST /api/config/discover-models`）在实例/旧 provider/embedding 变更 `base_url` 或 `provider_type` 且未显式提供新明文 Key 时清空原有 `api_key`。模型发现遵循目标实例的空密钥校验规则。需要密钥时不请求模型列表，允许免密钥时仅使用占位值，不把原地址密钥传给新地址，也不写入草稿。 |
| 远程配置高危字段限制与 TOCTOU 收敛 | 非可信本机请求通过 `PUT /api/config` 修改 `data_dir`、`bilibili.browser_executable`、`storage.db_path`、`logging.directory`/`filename` 及各平台 `cookie_env`/`token_env` 返回 `403 local_only`；写盘前在 `_CONFIG_SAVE_LOCK` 内重读最新配置并仅合并本请求改动段，防止覆盖并发写入的 `[api.auth]` 或 B 站 Cookie。 |
| `DELETE /api/bilibili/auth/session` | 在 `_CONFIG_SAVE_LOCK` 内同步清理 `data/bilibili_cookie.json`、staged cookie、`config.toml [bilibili].cookie`、`config_last_good` 与 `LIVE_PROBES`，同步清空共享客户端会话及排队中的配置副本，通知相关 worker 退出旧账号。 |
| 中间件顺序与 `lifespan` 迁移 | `CORSMiddleware` 移至最外层，`proxy_recommendation_api` 置于 `_init_active_write_guard` 与 `_degraded_mode_guard` 内层；`api/app.py` 与 `api/custom_sources.py` 全部 7 处已废弃 `on_event` 迁移至 FastAPI `lifespan`，补全停机/热重载/probe 资源与任务清理；scrypt 与同步 Ollama 启停下沉至 `asyncio.to_thread`。 |
| 日志清理白名单 | `logging_setup.py` 的 `_sweep_unmanaged_logs` 仅操作非符号链接的常规 `*.log*`（或配置日志前缀）文件，绝不截断或删除目录内任意非日志文件。 |

知乎与 Reddit 的发现任务可在 `GET /api/sources/{source}/next-task?discovery_lease=true` 选择租约协议。只读发现的终态 POST 应携带响应中的 `claim_token`；过期重领后旧 token 返回 409，同一 token 的重复终态保留首个结果并 ACK。旧扩展仍可按任务 ID 回传首次领取的发现结果。未领取、领取已满 15 分钟，或写入前已由新租约接手的旧回执返回 409。发现任务过期后仅支持带 `discovery_lease=true` 的扩展重领，避免旧回执覆盖新结果。旧扩展已暂存首个终态但未提交状态时，新扩展重领后使用新 token 原子完成该终态并保留已暂存的内容。个人行为导入和原生保存沿用各自协议。

## B 站主账号扫码登录（待发布）

| 接口 | 行为 |
| --- | --- |
| `POST /api/bilibili/auth/qrcode` | 创建登录会话，返回 `qrcode_url`、`qrcode_key` 和 `expires_in`（秒）。 |
| `POST /api/bilibili/auth/qrcode/poll` | 桌面 Web 以 JSON 请求体 `{"qrcode_key":"…"}` 查询状态，避免密钥出现在后端访问日志的 URL 中。 |
| `GET /api/bilibili/auth/qrcode/poll` | 接受 `qrcode_key` 或原生移动端旧参数 `key`（二选一）。旧参数仅在登录已保存并验证后返回移动端识别的 `confirmed`；手机确认后未保存或未验证时，使用旧客户端的终止状态 `expired` 停止轮询，`outcome` 和 `message` 保留具体结果。GET 也适用变更请求的 CSRF 检查，移动端已有对应请求头。 |

创建和轮询都要求可信本机或通过认证。`pending` 表示等待扫码，`scanned` 表示等待手机确认，`expired` 表示已过期。手机确认后沿用统一的凭据写入流程：`not_saved` 表示没有获得有效凭据且没有保存；`saved_unverified` 表示凭据已保存但因网络问题未能验证；`logged_in` 表示已保存且验证通过。浏览器停止请求不构成服务端撤销；若请求中断而没有回执，应先检查接入状态。不向前端返回 Cookie。

## 蓝鱼实验室（待发布）

| 已实现功能 | 接口与行为 |
|---|---|
| 手动运行 | `POST /api/fish/run` 缺省为预览。只有请求和已保存设置都显式允许发布才可能写；撞锁返回 `busy`。 |
| 配置与状态 | `PUT /api/fish/config` 原子合并并返回修正警告；`GET /api/fish/status` 返回账本健康、连续失败与未确认计数。扫码和粘贴均先验证再替换旧账号。 |

详见[蓝鱼实验室](fish.md)。

## 聊天内容研究（PR #150）

| 已实现能力 | 公开接口与行为 |
| --- | --- |
| 字幕轨附件 | `POST /api/chat/agent/stream` 与 `GET /api/chat/turns/{turn_id}` 的 `read_content` 成功事件可带 `caption_track`。`cues` 是按原顺序排列的 `[起始毫秒或 null, 结束毫秒或 null, 文本]` 数组，`complete` 标记当前字幕轨或分集是否完整。每轮最多一轨、两万条、512 KiB 行数据。旧客户端仍可读 `text`。 |
| 历史收录 | 受限平台的补查和后续本地读取中，历史正文返回 `material=snapshot`，简介仍为 `description`。两者都保留 `provenance`、未在线核实的 `gap` 和原搜索限制。只有标题不自动读。 |
| 字幕回放 | 同一已完成回合重发 `POST /api/chat/agent/stream` 复用已保存的附件、来源与时间码，不再取字幕。工具正文仍按页显示。 |
| 渠道回放 | `POST /api/chat/agent/stream` 和 `GET /api/chat/turns/{turn_id}` 的搜索 `tool_result` 复用可选 `summary`。同一批多个 `tool_call` 可先于结果到达，按 `step` 和 `tool_name` 配对。V2EX 可为聊天单独装配匿名读连接。 |
| 聊天研究工具 | `POST /api/chat/agent/stream` 复用现有工具事件和会话。运行时按源配置及可用连接装配默认角色的本地检索、平台搜索和按引用阅读工具。检索返回本批结果与游标，每次自动翻页、读取原链接均产生独立工具事件。最终结果可用 `GET /api/chat/turns/{turn_id}` 复核。 |
| 小红书聊天检索回调 | 通过既有 task-result 回调积累各批结果，仅供发起检索的会话读取。来源已启用、后台调度关闭时，next-task 仍可领取聊天显式提交的搜索；同队列的自动任务保留，间隔、冷却、每日预算和初始化隔离继续生效。扩展未取到可核验的笔记会明确提示。 |

## 惊喜推荐相对精选（2026-11-11，待发布）

| 已实现能力 / 公开 API | 契约 |
| --- | --- |
| `GET /api/delight/pending-batch` | 直接取共享存储的精确相对精选集合，先过滤再取名额；`limit` 只是展示上限，返回 `{items}` 结构不变 |
| `POST /api/delight/trigger` | 复用同一精选集合，手动触发也不能绕过当前避雷、已读和准入 |
| `POST /api/delight/respond` | 首次完成或补齐 `view/dismiss/dislike` 后发布 `delight.refreshed`，唤醒评估协调器并检查是否需要补货。已完成的浏览和移除或目标已不存在时只返回响应。浏览写入失败返回 500。 |
| 惊喜点赞与点踩重试 | 已保存的事件在库存写入中断后可按原时间补写。普通卡与惊喜卡使用同一内容的最新操作，已完成的点赞或点踩重试返回原回执，不重复唤醒补货。 |
| 三端补位 | 桌面与扩展已有队列刷新监听；移动端补上同一事件与重连恢复，输入期间等 blur 再更新卡片 |

完整边界见 [推荐模块](recommendation.md#相对精选与边界2026-11-11待发布)。


小红书元信息修复（2026-11-06）：搜索响应仅转交当前 note_card 的公开正文与标签名；`POST /api/sources/xhs/observed-urls` 将有界正文同时保存为 body_text、标签保存为 tags，使评估不再只收到标题/短简介。缺失内容不猜测；[验收范围](../testing/2026-11-06-security-metadata.md)。


## 默认远程访问限制（2026-11-06）

| 已实现能力 / 公开 API | 契约 |
| --- | --- |
| 关闭密码时的私有接口 | 仅 trusted-local 可达；远程 HTTP `401 auth_setup_required`、runtime WebSocket `4401`。不触发模型或业务处理。 |
| `GET /api/auth/status` | 关闭时增加 `setup_required`；authenticated 仅表示当前调用者是否可信本机。 |
| 桌面 / 手机登录入口 | 未设置密码显示本机设置指引；重新检查后正常登录。 |

详见 [API Auth](api-auth.md)。

## 硅基流动固定实例（2026-11-07，待随应用发布）

| 已实现能力 | 行为 |
| --- | --- |
| 普通 LLM 实例 | Qwen3-8B 与 Qwen3.5-4B 各是一个固定实例，与自有渠道共用实例列表、默认链和模块链；卡片标注只读，只有测试入口，不能编辑、删除、停用或复制。 |
| 独立 Embedding | 在原 Embedding Provider 下拉选择硅基流动 BGE-M3（1024维）或本地 Ollama；与聊天实例独立，不覆盖另一份隐藏配置。 |
| 初始化与切换 | 初始化保存普通实例和向量配置；PC / 插件可把另一免费实例加入备用链，手机可选择主实例，完整链编辑通过 PC 设置。选择免费服务不隐式添加付费备用。 |
| 安装、探测与通知 | 内置实例测试自动准备签名组件，普通实例探测只测该实例，Embedding 单独探测。凭据通知按实际启用能力保留，状态刷新保留恢复按钮和未保存草稿。 |

公开接口：内置实例的 `read_only=true` 由后端计算；`PUT /api/config` 拒绝其任意字段修改及新建副本，整体替换实例列表时保留被省略的内置项；仅改变调用链可生效。`GET/PUT /api/config` 使用 `llm.instances`、`default_chain`、`routes` 与 `embedding`；`POST /api/config/probe-service` 使用 `kind=llm_instance`（带 `instance_id`）或 `kind=embedding`；模型发现返回获批的两个 ID。组件就绪和凭据通知仍通过兼容的 `llm.sponsored` 元信息输出，组件安装沿用 `POST /api/config/sponsored/prepare`，不向页面暴露共享 Key、路径或任意运行命令。

共享前端 `syncInstance()` / `syncEmbedding()` 只控制普通字段；`renderNotice()` / `updateStatus()` 渲染无凭据通知。原 `mount()` 独立方案表单已移除。已有免费开关配置在后端迁移为实例和链。免费实例仅启用文本 / JSON / 工具能力，BGE 不支持图片向量；图片能力是可选能力，不影响初始化。

## 抖音账号导入来源校验（2026-11-06）

| 接口 | 状态 | 契约 |
|---|---|---|
| `POST /api/sources/dy/task-result` | ✅ | `bootstrap_profile` 回报非零 `debug.dom_items_harvested`，或携带视频却明确回报 `api_items_harvested=0` 时，在 staging / 事件入库前拒绝，任务记 failed，返回 HTTP 200 `{ok:true,rejected:"untrusted_bootstrap_source"}`。 |

旧客户端可能在身份识别失败后，把同一批推荐卡片重复当作作品、收藏和喜欢。新扩展只返回本人 API 记录；后端额外阻止明确承认 DOM 回退或零 API 的结果。混合 DOM/API 包无法逐项辨别来源，整包拒绝；无 provenance 字段的历史协议保持兼容，因此该检查不等于验证任意客户端主张。既有终态重试仍 ignored，已冻结 final 的崩溃恢复仍使用原 canonical payload，后续回调不能推翻它。有效 API partial 和真实空列表保留原协议。

## 手机连接地址发现（2026-10-26）

| 已实现能力 / 公开 API | 行为 |
| --- | --- |
| `GET /api/qr-info` | 保留 `lan_ip`，新增 `api_host`、`api_port` 和 `tailscale_addresses: [{host, port, source}]`；`source` 为 `system` 或 `embedded`。 |
| 独立网络 | LAN 探测排除 Tailscale 的 IPv4 / IPv6 地址；系统网卡枚举与 fresh LAN 探测在线程中并行，不运行模型探针。 |
| 实际监听信息 | CLI / 桌面包将本次有效 host / port 写入 app state；扫码使用启动覆盖后的端口，应用内 helper 使用 ready 事件的端口。 |
| `GET /m/` 手机入口 | 经反代去除部署前缀后仍使用原入口；手机页面从当前 `/m/` 位置解析 API、共享脚本、语言目录、封面与 WebSocket 地址，保留二维码中的协议、端口和路径前缀。无新增接口或配置。 |

端点继续公开、降级模式可用，响应 `Cache-Control: no-store`；应用内节点仅在功能开启且状态为 `ready` 时公布。只返回地址，不返回入网凭据、登录 URL 或会话。新旧前端 / 后端兼容；详见[连接协议](../mobile-connection.md)。

## Jev 草稿完整评估探测（2026-11-06）

| 接口 / 能力 | 状态 | 契约 |
|---|---|---|
| `POST /api/config/probe-service`，`kind="jev"` | ✅ | 对当前配置内存副本应用 `config.decision` / `config.discovery.jev_evaluation` 草稿，走真实 native provider 与完整 8 题评估；仅一次 HTTP 尝试，传输最长 15 秒、总计 20 秒 |
| `api.jev_probe.probe_jev_config(config, update)` | ✅ | 固定合成画像与内容，不读取真实画像、不落候选、不写配置、不热重载；有效完整结果才返回 `ok=true` |
| 三端草稿状态 | ✅ | 复用配置写鉴权；请求中禁止重复点击，编辑后旧成功状态失效；错误只返回安全原因码，不返回 Token 或远端正文 |
| `GET /api/runtime-status` → `candidate_eval_invalid_evidence_blocked` | ✅ | 默认 0；统计时效矛盾及 native INVALID 的停放候选，不混入输入超限数；同上下文不重复付费，修正端点或有效上下文后有界恢复 |
| 后台评估调度快照 | ✅ | `RuntimeContext` 以日期范围内的评分数触发时效复审。接口仍可显示物理库存，不新增响应字段。 |

本地装不下返回 `input_budget_exhausted` 且不发送请求。测试使用固定模型及双预算，
不会切换到 LLM；按钮提示可能计费。合成测试成功不代表真实大画像或模型质量均通过。
后台 Jev 的候选本地打包不再同步占住 API 事件循环；接口、返回格式、请求次数和
生产评估预算不变，取消等待不会继续派发模型请求。

## 每日 LLM 花费状态（issue #353）

| 接口 / 字段 | 状态 | 契约 |
|---|---|---|
| `GET /api/runtime-status` → `llm_daily_budget_cny` | ✅ | 浮点，`[scheduler].daily_budget_cny` 的生效值；`0` 表示未启用 |
| `llm_daily_budget_on_exceed` | ✅ | `pause` / `stop` / `warn`，与配置一致 |
| `llm_today_cost_cny` | ✅ | 本地日历日 `llm_usage.estimated_cost_cny` 累计；只读，不触发模型请求 |
| `llm_daily_budget_reserved_cny` | ✅ | 当前在途预留合计（共享 SQLite reservation ledger） |
| `llm_daily_budget_remaining_cny` | ✅ | 上限 - 已花 - 在途预留，clamp 到 0 |
| `llm_daily_budget_state` | ✅ | `disabled` / `ok` / `exceeded`；桌面与插件据此显示“今日已花 / 上限” |
| `llm_daily_budget_day` | ✅ | 本地日期 `YYYY-MM-DD`，用于说明何时重置 |
| `llm_background_budget_*` | ✅ | 已有请求级次数预算字段（#344），此前被响应模型丢弃，现一并返回 |

这些字段来自 `LLMConcurrencyGate.status_payload()`，随 runtime-status 的短 TTL 缓存一起返回；金额是本地估算，`llm.cost_multiplier` 已在校准时应用。响应不含 prompt、正文、密钥或 provider 账单原文。

## Jev 预算停放诊断（2026-10-27）

| 接口 / 字段 | 状态 | 契约 |
|---|---|---|
| `GET /api/runtime-status` → `candidate_eval_input_budget_blocked` | ✅ | 新增整数，默认 0；表示持久化的输入预算停放数，读取不触发模型请求 |
| `candidate_eval_last_error` | ✅ | 沿用已有字段，预算停放提供 `input_budget_exhausted` 原因及扩大容量/减少必需输入建议；不暴露画像、正文或 Token |

现有 `PUT /api/config` / apply-status 仍是三端共用配置入口；保存不同容量后下一次有效唤醒重新检查停放项，
保存相同设置不会重复付费评估。未新增配置字段、CLI 命令、安装依赖或付费探测开关。

## 抖音发现冷却与失败回传（issue #332）

| 行为 | 状态 | 说明 |
|---|---|---|
| 新发现任务领取暂停 | ✅ | 共享 `dy_tasks` 冷却生效时，`GET /api/sources/dy/next-task` 不领取 pending search / hot / feed；没有其它合格任务时仍返回 204。原已领取 lease / staged 修复和显式 bootstrap 按原协议处理。 |
| 有效 partial 后失败 | ✅ | 扩展先 POST partial 并等 2xx，再 POST failed；新采集的视频因此能与错误一起保留。直接在 failed body 放 videos 不代替 partial 协议。 |

公开路径与响应字段未变；冷却时刻由 `DyTaskQueue.discovery_retry_at()` 读取，并在客户端日志显示。
不能把已连接、来源 ready 或 204 当作本轮上游取数成功，也不能把冷却当作登录凭据失效。

热词的跨客户端轮换复用已有任务 payload，不增加 REST 字段或改变领取 / 终态协议。
已入队的 `hot_items.sentence_id` 保留为 6 小时内的选择记录；其它类型和过期选择不参与。

## 扩展在线心跳跨进程共享（issue #332）

| 接口 | 状态 | 契约 |
|---|---|---|
| `WS /api/runtime-stream` | ✅ | 连接和断开立即发布共享 presence；服务端 reader 在空闲时每 20 秒续约，正常与降级 API 共用同一 reader。保持既有握手鉴权、事件格式和多客户端计数。 |
| `GET /api/sources/dy/next-task` | ✅ | worker 可依据共享在线状态正常入队后，仍通过现有原子 claim 返回任务；无可领取任务继续返回 204。 |

组合根将正常与降级 `PresenceTracker` 固定绑定 `data/runtime/extension_presence.json`。full/discovery worker 读取原子替换的文件，不依赖 API 内存中的 WebSocket 计数，也不会用自己的零连接覆盖在线状态。活动租约超过 60 秒失效；正常断开按已有 grace 配置处理。HTTP/WS 客户端、扩展资源、登录态和四个产品面的协议不变，无客户端升级要求。独立的 direct-cookie HTTP 403 仍由 `douyin direct request returned HTTP 403` 日志识别；共享 presence 只修复插件任务生产准入，不声称解决上游风控或所有 `empty_signals` 原因。

## 桌面首屏静态脚本（2026-10-23）

| 接口 | 状态 | 契约 |
|---|---|---|
| `GET /web`、`/web/`、`/web/index.html` | ✅ | 返回同一份 `no-store` 页面，将 12 个依赖脚本按原顺序替换为一次带内容版本的请求；主题和其他内联启动代码保持原位。 |
| `GET /web/assets/desktop-bundle.js?v=<version>` | ✅ | 只拼接固定包内清单，不接受用户文件路径。应用内保留最近两个构建版本；命中版本返回对应的原始或预压缩 gzip 内容、表示相关的 ETag、`Vary: Accept-Encoding` 与一年 immutable 缓存。未知或已淘汰版本返回 `404 no-store`，不把新内容放进旧 URL。无版本请求使用 `no-cache`；不接受任何可用编码时返回 406。 |

`api.desktop_assets.DesktopAssets` 检查 HTML、全部 15 个脚本和 5 个样式表的文件签名，输入变化才重建内容摘要及 gzip；构建由锁合并，压缩在同步路由工作线程执行。简体、聊天、来源管理、扫码、收藏同步等代码仍使用相同的独立源码；来源管理脚本与样式均参与版本失效，`/shared/*` 与原桌面脚本路径继续服务移动端、插件及开发工具。`gzip;q=0` 被正确保留，外层压缩中间件不会再次压缩已协商内容。静态脚本仍公开，业务 API 的密码门禁不变。无需 Node 构建、额外依赖或配置，安装包仍使用原包内资源。

## 首屏健康查询不阻塞请求（2026-10-23）

| 接口 | 状态 | 契约 |
|---|---|---|
| `GET /api/health` | ✅ | LAN 地址探测转到工作线程；并发冷查询合并一次探测，仍缓存 30 秒。慢 `ipconfig` / `ifconfig` 不再阻塞推荐、封面或 ping 的 HTTP 事件循环；探测异常不缓存，后续请求可重试。 |
| `GET /api/qr-info` | ✅ | 每次强制重新探测地址，与健康探测串行发布结果；保留 `lan_ip`，新增有效监听参数与独立 Tailscale 地址。端点继续公开。 |

网页、插件、移动端共用这些端点；不新增配置、依赖或 CLI 行为，git / Docker / 桌面安装均使用同一路径。并发 HTTP 回归覆盖慢探测期间 ping 可用、健康查询合并、二维码新地址胜出及失败后重试。

## 封面转发与显示缓存（2026-10-23）

`GET /api/image-proxy` 对独立图片服务复用 app-owned HTTPX 连接池，关闭应用时释放；内部连接不继承系统代理，连接超时 1 秒、读取超时 30 秒，服务不可用时仍回退进程内 coordinator，非 200 响应仍原样转发。成功响应与鉴权契约不变。独立服务和进程内模式共用 `image_cache.render_cover_for_display`，避免原图命中磁盘后重复缩图。

扫码登录修复（2026-10-23）：`poll_qrcode()` 保留成功码 `0`，仅成功时返回本次响应的白名单 Cookie（内部字段 `cookie`，不返回前端）。主账号和大肥鱼扫码接口优先使用响应 Cookie，兼容旧 URL 参数回退；大肥鱼仍执行独立账号校验。网页、插件与移动端共用后端逻辑，CLI 登录路径未变。无配置、依赖或安装流程变更。

`POST /api/recommendations/refresh` 的显式补库现包含 Instagram：来源启用且有配额缺口时运行一次有界 producer → eval → copy，不受后台 scheduler 开关影响。来源失败投影 `manual_refresh_state=failed` 和 `refresh.failed`，不再变成“成功但无候选”；部分已入库内容不回滚。`GET /api/image-proxy` 对每个重定向执行 DNS/IP 拒绝与数字连接地址固定，非公网目的地址返回 403，非标准端口返回 400；证书验证、大小和媒体类型限制保持。

`POST /api/init` 选择 Instagram 时，第 4 阶段复用正式 topic/creator producer，任务在通知扩展前登记到该 init run（含恢复采用的任务），因此 `next-task` 的 init-only ID 过滤继续生效。未选择 B 站的 Instagram 初始化不再调用旧的 B 站四策略；关闭后台 scheduler 仍可显式执行。小批候选即时评估并同步生成文案，不改评分阈值；其它旧来源的第 4 阶段路由本次保持兼容。

## Jev 完整候选评估配置

`GET/PUT /api/config` 支持 `discovery.eval_scorer="jev"` 及
`discovery.jev_evaluation` 的预算 / 受控词表。只读 `discovery.jev_provider` 报告
provider 准备情况，不返回凭据。保存前校验启用状态、固定版本、凭据和多模态 / 预过滤
冲突，失败不得写配置或留下表面成功的旧路由。运行时的完整评估器由共享独立 decision
provider 提供；单条 / 批量 / 旧池恢复均使用它，聊天、搜索与推荐表达保持原有 LLM 路由。

`discovery.jev_provider.context_limits` / `context_budget` 分别只读暴露容量登记表与当前精确模型的
生效 token 限制、字节护栏、来源与策略指纹；未知容量使 readiness=false，并拒绝启用 Jev
完整评估。容量表支持下述 API 或 TOML 配置，不提供模型自动切换。评估两个旧字节字段默认
改为 0（自动），非零只可收紧，不可绕开所选模型限制；错误保存不得持久化。
自动预算现在使用容量整数作为字节上限（标准 64,000/32,000 bytes），不再额外扣 25%；
`JevEvaluationConfigOut.max_candidates_per_request` 默认 64，实际合批取决于双容量。
三端读取同一合同并保留旧手动小上限，readiness 仍只说明配置就绪，不等于已联网测试。

`PUT /api/config` 新增严格部分更新 `decision.providers.jev`：`enabled`、`endpoint_url`
（完整 Jev 原生接口，不是 Chat Completions）、`api_key`、`api_key_env`、固定 `model`、
`timeout_seconds`、`max_attempts`、`context_limits`。可与 `discovery.eval_scorer="jev"`
原子保存；无效更新不写配置。`api_key` 省略/空串保留，`clear_api_key=true` 明确清除，
不能同时替换和清除。URL 变化必须重新填写 Token；外部仅 HTTPS，回环测试可 HTTP，
禁止 URL 账号密码/query/fragment 及重定向。容量表是完整替换，`{}` 恢复自动。
共享表单提交其它模型条目的副本，避免编辑一个模型丢掉别的登记。

只读 `discovery.jev_provider` 新增 `endpoint_url`、`api_key_configured`、
`credential_source=config|environment|missing`、超时和重试次数。任何响应（包括旧
`reveal_keys=true`）、校验失败和 CLI 都不回显 Token。保存值优先于环境变量；仅本机
TOML 持久化，POSIX 权限 0600，非加密密钥库。后台按既有 apply revision 热重建，
202 只表示已保存/排队；readiness 表示本机配置校验，不是模型联网或质量验证。

`decision.providers.jev.base_url` 是设置更新的可选输入别名，与 `endpoint_url` 互斥；
解析为完整原生 endpoint 后持久化，读取仍返回 `endpoint_url`。服务根或代理前缀追加
`/v1/systemone`，已有 `/v1` 只补 `/systemone`。完整 endpoint 不允许误填进 Base 模式；
自定义原生路径走 `endpoint_url`。相同解析目标可沿用 Token，新目标必须同时提供新 Token。
只读 `discovery.jev_provider.base_url_supported=true` 声明此写入能力；旧后端未声明时
共享表单保留完整地址模式，不发送可能被旧后端忽略的 Base 字段。协议、HTTPS 和凭据规则不变。

## 概述

`src/openbiliclaw/api/` 暴露本地 FastAPI 契约，并把 UI 请求编排到 durable storage、Soul、Dialogue 与 runtime。本文记录配置、迁移、推荐和对话等公开端点；通用鉴权见 [api-auth.md](api-auth.md)，初始化端点见 [init.md](init.md)。

`GET /api/config` 和 `PUT /api/config` 的 LLM 配置支持 `api_route`，API Key 按既有凭据掩码及清除规则处理；`POST /api/config/discover-models` 可用 API Route 实例草稿查询其 OpenAI 兼容 `GET /models`。

`GET /api/config` 和 `PUT /api/config` 的 LLM 配置支持 `cheaperinference`（Cheaper Inference），API Key 按既有凭据掩码及清除规则处理；`POST /api/config/discover-models` 可用 Cheaper Inference 实例草稿查询其 OpenAI 兼容 `GET /models`，只返回 `type` 为 `text` 的聊天模型。

`GET /api/config` 和 `PUT /api/config` 的 LLM 配置支持 `opencode_go`（OpenCode Go 订阅网关），API Key 按既有掩码 / 清除规则处理，`llm.opencode_go.api_key` 也在可重置字段里。`POST /api/config/discover-models` 对 `opencode_go` 返回 `ok=false`：Go 的模型目录在 `/inference/go/v1/models`，不在 OpenAI 兼容 base_url 下，响应会提示去 OpenCode 控制台复制模型 ID。

## 本地向量 CPU 回退后的健康检查

| 接口 | 状态 | 契约 |
|---|---|---|
| `GET /api/health` | ✅ | 本地 Ollama 已因 runner 错误切到 CPU 时，probe 超时返回 `embedding_ready=false`；provider 返回全零、非有限或超出 float32 数值范围的向量也视为探活失败。探活取得有效向量后恢复为 true。普通未回退冷加载仍沿用原兼容策略。 |
| 初始化 / embedding 诊断 | ✅ | 正式请求与诊断共享 CPU 选择，CPU 也失败时保留具体故障；不把 `/api/version` 成功当作模型可用。 |

## 推荐通知测试生命周期

### 默认关闭的导演屏协议

启用 `[director]` 后，`GET /api/recommendations?stream_ref=default` 仅恢复精确屏，不 top-up、不请求模型；空屏返回 `director.requires_generation=true`。关闭时不增加空 director/batch 字段，保持旧响应形状。

| 端点 | 合同 |
|---|---|
| `GET /api/recommendations/director/status` | enabled / mode / strategy，无模型请求 |
| `POST /api/recommendations/director/generate` | request_id、stream_ref、intent=NEXT/STAY、limit=1..20、source_platform、explicit_intent、excluded_bvids；稳定 ID 幂等，返回精确屏及 post-commit 库存 |
| `GET /api/recommendations/director/restore` | stream_ref 对应最新屏，纯恢复 |
| `POST /api/recommendations/director/present` | batch_ref、ack_id、item_keys，只 ACK 实际可见子集；重试去重，错批次／卡片 409 |
| 既有 `append` / `reshuffle` | 启用时 NEXT / STAY，接受稳定 request_id / stream_ref / explicit_intent；首次无根 STAY 返回 409，由客户端显式 NEXT |
| 既有 `feedback` / `recommendation-click` | 可选 batch_ref；先核对 exact recommendation ID，canonical ingress 后投影同一事件，不重复写学习事件 |

状态改变、候选失效、计划 CAS 或配置换代冲突返回 409，不能部分提交。三端共用 `shared/director-client.js`，区分恢复、生成、可见 ACK；隐藏页和预加载不是曝光。新前缀仍走既有推荐进程代理和鉴权。配置使用 TOML，未增加图形设置／付费探测。详见 [导演](director.md)。

### 通知回归约定

`POST /api/recommendations/append` 会在响应关键路径外安排推荐池状态通知。验证该通知的测试使用 `httpx.AsyncClient` + `ASGITransport`，让请求和有界异步等待共享 pytest 的事件循环；不得在请求级同步 `TestClient` portal 已关闭后用阻塞等待验证后台任务。追加推荐回归覆盖无延迟及 50ms 状态读取延迟，并保持完整响应与通知内容断言。生产接口、通知调度及应用启动流程不变。

## B 站评论展示字段

`GET /api/bilibili/video/comments` 的每条评论除作者、正文和点赞数外，返回 `ctime`（Unix 秒）、`reply_count` 和 `avatar`，供原生客户端显示本地日期、回复数量和头像。时间文本由客户端格式化，后端不输出语言相关日期字符串。

## 初始化期间的配置探测

缺少本地 Ollama 向量模型时，初始化自动拉取与 `POST /api/embedding/repair` 都要检查模型卷。可用空间低于 2 GiB 时，初始化跳过拉取，手动修复返回 HTTP 409 和 `disk_full`。`TestEmbeddingDiagnosisAndRepair` 单独模拟磁盘容量，保留实际的预检和接口分支。

`GET /api/runtime-status` 的 `discovery_failure_message` 是安全的用户提示，默认空串。已保存画像但 guided init 首轮发现以 `discovery_partial/discovery_timeout` 结束、尚无可用候选/推荐时返回失败与恢复下一步；不透传上游异常、账号或 URL。较新的初始化及已恢复的可用候选/推荐优先，不能被历史失败遮盖。客户端不得把 `pending_signal_events > 0` 当作 worker 正在运行，也不能把只完成关键词规划或未执行的 success 当作内容发现已恢复。

该端点有一项有界本地 reconciliation：首次观察到当前失败 init 已有可用供给时，在 `memory/init_discovery_resolution.json` 原子记录唯一 `run_id`。不改 init 原始结果，不写上游/业务内容；恢复后的自然消费、库存归零或进程重启不会让历史失败复活。新 init ID 不继承旧凭据。写入持有文件锁，并重查当前 owner 与实时供给，已被 force re-init 退休的推荐历史不算恢复。

`POST /api/config/probe-service` 只在内存副本上应用设置页草稿并真实探测 LLM、默认链、embedding 或网络策略，不写 `config.toml`、不热重载 runtime。它因此不受 guided init 的 HTTP 写端 409 门控；初始化运行时仍可测试，LLM 请求继续经过进程级稳定 total gate。LLM 实例 / 链探测的 outer deadline 按草稿 `[llm].timeout` 取值并夹在 10–120 秒，超时以 `ok=false` 和稳定错误文案返回；图形客户端使用 125 秒预算，覆盖本地模型冷启动而不允许无界挂起。`PUT /api/config` 仍在初始化期间返回 `409 init_running`，避免替换本轮任务正在使用的组件。

## Tailnet 配置与一次性入网凭据

`GET /api/config` 的 `tailnet` 返回持久字段 `enabled / hostname`，以及只读的
`bootstrap_credential_staged / state / dns_name / ips / port`。状态读取只采用 helper status 的
安全白名单，不返回 `auth_url`、原始 error message 或任何 secret。

`PUT /api/config` 的 `tailnet` 对象支持 `enabled / hostname`，以及三个不进入 TOML 的控制字段：

- `bootstrap_credential`：write-only 的 `tskey-auth-…` Auth Key 或 `tskey-client-…` OAuth Client Secret；
- `advertise_tags`：OAuth Client Secret 必填，最多 16 个合法 `tag:name`；
- `clear_bootstrap_credential`：删除尚未消费的待用凭据，不删除节点身份。

凭据写入只接受真实 loopback transport 上的同源桌面 Web 或浏览器扩展 Origin；从 LAN、Tailnet、
反代或其它远程 transport 发起时返回 403。后端原子暂存为配置 data dir 下的私有文件，下一次
helper 启动成功写入 stdin 后删除，API 响应只返回布尔 staged 状态。Tailnet 开关、节点名或凭据
变更都会保存后返回 `restart_required=true`；环境变量 / `config.local.toml` 覆盖的持久字段继续
按 provenance 返回 409，防止设置页显示“已保存”但重启后被高优先级来源盖回。

视觉预热配置也属于同一事务契约：`PUT /api/config` 对 `keyframe_max_frames (1..12)`、
`keyframe_fetch_limit (1..200)`、`danmaku_fetch_limit (1..200)` 和
`danmaku_max_chars (100..2000)` 做范围校验，保存后由 RuntimeContext 透传到推荐引擎；配置文件
与 API round-trip 保持这些数值。配置字段仍默认关闭视觉 / 弹幕功能，不会改变默认排序。

Discovery 配置响应与更新白名单同时公开 `keyword_digest_grace_hours`，默认 `24`、合法范围
`0..168`。`PUT /api/config` 拒绝布尔值、非整数和越界值；合法值进入同一次 TOML 持久化与
runtime apply。`0` 是只关闭跨 digest 关键词复用的回滚值，不会关闭统一 planner 或删除历史行。

Discovery 配置模型也公开 `eval_scorer="llm|shadow|learned"`。`GET /api/config` 返回当前模式；`PUT /api/config` 会小写规范化并只接受这三个值，非法值返回 422 且不落盘。`shadow` 与 `learned` 的运行时安全语义、审计和只读 gate 见 [内容发现引擎](discovery.md)；API 不会因 gate 报告自动改配置。

账号增量配置中的 `scheduler.source_incremental_enabled` 默认返回 `false`。旧配置没有该字段时
也按关闭处理；每个来源还公开 `sources.<slug>.incremental_enabled`（默认 `false`）。只有通过
`PUT /api/config` 或 TOML 显式把总开关设为 `true`，且对应来源开关也为 `true`，runtime 才会按
`source_incremental_hours` 和逐源覆盖自动创建扩展账号任务。关闭态在 presence 检查前返回，
不会打开或切换平台标签页；关闭某来源时其 scheduler-owned 待执行任务会被标记失败，手动任务不受影响。
`scheduler.douyin_incremental_hours` 仍额外默认 `0`，省略或发送
`null` 都保持抖音关闭。总开关、来源开关与周期字段都不控制手动初始化、手动 `fetch-*` 或正常 discovery。

## 配置保存与后台应用

> 接口测试即使注入了数据库并替换了 `load_config`，保存时仍会按项目根目录定位备份，热重载也会按配置重新打开数据库。`isolated_api_runtime` 为相关用例指定临时项目目录。配置保护测试同时核对运行时数据路径和保存前的备份内容。

多进程部署：完整 `_rebuild_runtime_with_lane_handoff()` 成功后才递增 app-owned `backend_config_generation`，父 supervisor 等待整条配置队列结束后重启子进程，使后台评估、推荐文案和推荐服务一起读取新配置。构造失败不发布 generation，后置恢复失败先回滚；仅已知聊天字段局部应用不触发重启。该 generation 是进程内协作接口，不新增 HTTP 字段；API 的 `applied` 表示主运行时已完成，后台子进程会在下一次约 5 秒巡检切换，实际运行状态仍看 worker heartbeat。

`PUT /api/config` 把“持久化成功”和“运行时已经切换”分成两个明确阶段。请求仍在 `_CONFIG_SAVE_LOCK` 内完成校验、`config.toml.bak` 快照、`config.toml` 写入和凭据存储，然后统一立即返回 `202 apply_state="queued"`、`apply_revision` 与已脱敏配置快照；运行时 lane 由 app-owned latest-wins 队列在后台安全应用，前端通过 `GET /api/config/apply-status` 或 runtime event 观察终态，不把 202 当作失败。

`GET /api/config` 和 `PUT /api/config` 同时公开 B 站发布日期偏好：`recommendation_date_preset`、
`recommendation_date_start`、`recommendation_date_end`、`recommendation_date_weight`。PUT 会先把
合并后的完整值交给同一策略校验器；非法日期、preset 或权重返回 HTTP 400，配置对象、磁盘文件和运行时
均保持不变。合法保存完成后，RuntimeContext 重建 `PoolCurator`，新偏好在下一次推荐请求中生效。

`general.data_dir` 不支持热切换。若保存值的 canonical 路径与当前 runtime 已打开、已持有进程级锁的 active data dir 不同，磁盘配置仍记录新值，但 202 返回 `restart_required=true`；后台只把其它字段应用到继续绑定旧 active data dir 的 `RuntimeContext`。同一次请求涉及的抖音 / X 外部凭据也读写旧 active 目录，避免在尚未持有新目录锁时写入。完整退出并重新启动、取得新 canonical data-dir lock 后才启用新路径；因此 apply status 的 `applied` 不代表目录已切换。

Phase 2 cognition rollout 在配置 API 中也是 task-scoped：`soul` GET/PUT 模型公开
`preference_prompt_view`、`awareness_prompt_view`、`insight_prompt_view` 三个
`legacy|compact-v1` 字段，默认分别为 `legacy / compact-v1 / legacy`。旧的聚合
`cognition_prompt_view` 不在响应模型或更新白名单中。热重载后 Awareness 字段只影响
`soul.awareness_confusions`；普通 `soul.awareness` 固定使用 `legacy`，其余两个值各自只影响
对应 analyzer。

聊天批准后的 `update_config` 同样通过 API 的 `config_update_hook(key, value)` 进入这条队列：在保存锁内加载最新磁盘配置、应用单字段补丁、校验并快照，再等待该修订的实际应用结果。成功更新同一 last-good 基线；失败回滚并将审批置为 failed，不提前改 live Config，也不把热重载失败报告成执行成功。尚未开始的聊天修订被后续保存替代时，会明确报告被替代。

若完整候选配置只改变 `[agent]` 的 `loop_enabled`、`loop_max_steps`、`tool_result_max_chars`、`session_title_enabled`、`task_max_steps` 五个已确认独立的字段，队列在同一 reload lock 内调用 `RuntimeContext.try_apply_agent_config()`，替换聊天 loop 与配置引用；LLM service、工具、审批存储、画像和对话学习 owner 保持原实例，不暂停、排空或取消后台任务。在途回合保留旧 loop/预算，新回合使用新值。完整候选与当前配置严格相等时直接完成修订，连 loop 也不替换。该路径仍更新 last-good、完成审批 future 并广播 `config_reloaded`。含其他未应用字段、未来新增 agent 字段变化、降级运行时或需要重启的修订均走原完整 handoff。

热重载按审批文件的规范路径复用原 `ApprovalStore`；项目相对路径或符号链接别名变化不会重建同文件的内存状态机，正在执行的批准仍由原任务结算为 `executed/failed`，重复批准不重新入队。

局部应用资格仅由上述五个键的聊天审批授予。普通 `PUT /api/config` 仍完整重载，因为 Cookie 等独立文件可能改变而 `Config` 值不变；普通修订尚未执行就被合并，或执行失败后由新修订接替时，其完整重建要求继续传递，不会被后续聊天设置覆盖。

后台配置应用队列为 app-owned、latest-wins：正在应用的修订不会被取消，尚未开始的多个修订会合并为最新一份；因为每次 PATCH 都基于最新已落盘配置构建，合并不会丢掉前一轮已保存字段。成功广播 `config_reloaded`；失败且没有更新修订等待时恢复最后一次已生效配置并广播 `config_reload_failed`，若已有更新修订则不回滚覆盖它，直接继续应用最新值。进程在排队期间退出也不会丢配置，下一次启动直接从已落盘 `config.toml` 构建运行时。

`applying` 的状态消息随交接阶段更新：等待画像/反馈任务、等待当前对话、等待对话学习任务并重建运行时、恢复后台任务。等待画像/反馈任务时尚未暂停对话 lane，仍可使用旧配置聊天；进入对话交接后才等待已有对话结束。进度消息不改变原有排空时限、回滚条件或 `queued/applying/applied/failed` 状态契约。

| 方法与路径 | 状态 | 契约 |
|---|---|---|
| `PUT /api/config` | ✅ | 持久化成功后统一返回 `202 queued`；响应新增 `apply_state`、`apply_revision`，原有 `reloaded` / `rollback_applied` / `restart_required` 保持兼容。`discovery.eval_scorer` 接受 `llm / shadow / learned` 并进入同一次持久化与热重载。改变 canonical `data_dir` 时 `restart_required=true`，新路径仅在完整重启后启用。 |
| `GET /api/config/apply-status` | ✅ | 返回 `state`、最新请求修订、最后已应用修订、消息、非敏感错误分类和更新时间；不包含配置内容或凭据。`applied` 只确认本进程可应用部分，不取消 PUT 已返回的目录重启要求。 |

guided init 不与待应用配置并行：队列为 `queued/applying` 时 `POST /api/init` 返回 `409 config_applying`；init 已开始时 `PUT /api/config` 仍返回既有 `409 init_running`。

桌面 Web 已补齐 Instagram 来源卡：`sources.instagram` 的 enabled、source_modes、两类日预算、request_interval_seconds、min_interval_minutes、bootstrap_limit，以及 `scheduler.pool_source_shares.instagram` 均沿用此保存 / apply-status / 回读协议。来源启用、占比建议请求与建议回填也包含 Instagram。该补齐不新增 API 或配置字段，不接收 Cookie，也不能代替扩展的站点权限确认与浏览器登录。

## 本机数据迁移

桌面 Web 的「设置 → 通用 → 数据迁移」使用四条独立 API。它们在正常和 `llm_registry_unavailable` 降级态都保持可达，但不继承“已登录即可远程管理”的范围：每次请求必须由后端真实解析为 loopback transport（直接连接，或可信代理正确报告的 loopback client）并显式携带 `X-OBC-Auth: 1`；浏览器请求还必须通过 Origin / Host 同源检查，扩展 Origin 明确拒绝，无 Origin 的本机 CLI / curl 仍可使用。迁移判定独立于 `[api.auth].trust_loopback`，远端 Bearer / Cookie、局域网客户端，以及由 Caddy / TLS Proxy / 容器转发过来的非 loopback 客户端都不能借密码门禁绕过。guided init 活动期间导出 / 导入返回 `409 init_active`；状态查询与取消暂存继续可用，便于对账或撤销此前已经暂存的导入。

| 方法与路径 | 请求 | 成功响应与副作用 |
|---|---|---|
| `POST /api/migration/export` | JSON body 可选；桌面端发送 `{"frontend": {...}}`，后端只接受主题模式、色相、强调风格、自动续页和侧抽屉开关 | `200 application/vnd.openbiliclaw.backup+zip`，下载 `openbiliclaw-backup-YYYYMMDD-HHMMSS.obcbackup`。响应使用 `Cache-Control: no-store, private`；临时导出目录在文件传输结束后删除。配置保存锁忙时返回 `409 config_busy`。后端读取并合并磁盘上的 `config.toml` / `config.local.toml`（不烘焙环境变量），移除整段 `[api.auth]` 后只写包内 `config/config.toml`，不携带密码、password hash、session secret 或扩展设备 key；数据文件始终从当前进程已持锁的 active data dir 导出，尚待重启的新 `data_dir` 不会被提前读取。 |
| `POST /api/migration/import` | 原始 `.obcbackup` bytes，不是 multipart；必须带 `X-OBC-Migration-Confirm: replace-all`。可选 `X-OBC-Migration-Request-ID: <UUID>`；未提供时服务端生成 UUID，非法值返回 `400 invalid_request_id`。压缩包上限 2 GB，服务端流式写临时文件 | `202 state="staged"`，返回迁移 ID、规范化的 `request_id`、源版本、文件数、解压大小、安全 UI 偏好、被目标机设置覆盖的字段、`source_omitted_environment_variables`、导入当时的 `target_active_environment_variables` 和 `restart_required=true`。此时当前配置、SQLite 与 runtime 均未替换。 |
| `GET /api/migration/status` | 无 body | 返回 `idle`、`processing`、`staged`、`applied`、`failed` 或 `cancelled`。上传 / 校验仍在进行时，`processing` 携带规范化 `request_id`、`phase="uploading|validating"` 与 `restart_required=false`；`staged` 携带 `migration_id`、`request_id`、两类环境变量名、调整字段与 `restart_required=true`；`applied` 携带 `migration_id` 和白名单 `frontend`。响应不会暴露包内凭据。 |
| `DELETE /api/migration/pending` | 无 body | 删除尚未应用的 pending stage，返回 `cancelled=true, state="cancelled"`；没有 pending 时是 `cancelled=false, state="idle"` 的幂等空操作。它不修改当前配置或用户数据；若迁移已进入启动期 apply journal 则返回 `409`。 |

导出响应是**未加密且包含敏感信息**的 ZIP 容器；API 不宣称也不实现服务端加密。模型 / 来源凭据和平台 Cookie 会迁移，但源机器的整段 `[api.auth]` 不进入包。启动应用时会重新读取目标机最新磁盘配置，以当时整段 `api.auth` 为基线，再轮换文件 session secret、关闭扩展远程访问并清空设备 key；prepared DB 同时把 `auth_epoch` 设为来源与目标当前 epoch 最大值再加一，严格高于两者并撤销两台机器的旧 Web 会话，即使目标 session secret 由环境变量固定也不会延续。因此源包不会覆盖目标机密码门禁策略，旧会话或扩展配对也不会继续有效。

导入完整校验 manifest、成员类型 / 路径 / 大小、SHA-256、配置和 SQLite 后，才把内容发布到项目根下的私有暂存区。`request_id` 是上传结果的关联 / 对账 ID，不是服务端自动去重键；收到不确定结果时应先 `GET /api/migration/status`，不要盲目重复上传。匹配同一 `request_id` 的 `processing` 表示后端仍在上传或校验，不是失败；断连后的单次瞬时 `idle` 也不能单独作为本次请求的终局。桌面端最多强制查询 3 次，遇到 `idle/cancelled` 会间隔 500ms 再确认，匹配 request ID 的 `processing/staged` 则立即收口；每次打开「通用」还会绕过本地已加载标记重新查询。

配置、SQLite、画像、白名单 UI 偏好和其它数据都要等下一次 `openbiliclaw start`、`openbiliclaw serve-api` 或桌面包启动取得 migration runtime lock 并成功 apply 后才生效；status 的 staged / applied 响应都只可能携带白名单 `frontend`，桌面端会忽略 staged 值。`state="applied"` 后，每个浏览器会把 `migration_id` 记为本地一次性交接回执，只应用该迁移的偏好一次；之后用户修改主题或滚动设置，即使旧 applied status 仍持久存在也不会再次覆盖。详见[存储层的可移植数据迁移](storage.md#可移植数据迁移)。再次提交合法迁移包会替换尚未应用的暂存包，也可在重启前调用 `DELETE /api/migration/pending` 取消。

## GitHub 配置、初始化与推荐 DTO

已实现修复（2026-11-05）：`POST /api/init` 的 GitHub 来源选择一直传递到正式补池入口；公开 Star 画像生成后，使用 GitHub producer、同步评估及推荐文案，不落入 B站旧发现计划。接口字段不变。

`GET /api/config` 的 `sources.github` 返回启用状态、公开用户名、固定
`token_env="OPENBILICLAW_GITHUB_TOKEN"`、三种 discovery mode、预算 / 节流和 bootstrap
上限；秘密只用 `access_token_set` 表示是否存在，`access_token` 永不回显。`PUT /api/config`
只接受 write-only PAT，并通过只读 `GET /user` 的验证门；明确空串清除，省略或回传掩码保持不变。
运行时不会读取 `GITHUB_TOKEN` / `GH_TOKEN`，也不会把 PAT 权限用于读取私有仓库。

`GET /api/sources/status` 与 `GET /api/sources/credentials` 都只读本地 verdict / producer
ledger，不在轮询时访问 GitHub。无 PAT 时公开 discovery 是正常匿名能力；有 PAT 时另行显示
`verified / failed / unverified` 与 token rejection。discovery 健康只聚合当前配置的
`source_modes`，并与正式 / inspiration producer 共用持久限流冷却。正式 discovery 记录的 401
拒绝标记只匹配当前 PAT 指纹，并同步让 sources/status 与 init-status 的 profile / bootstrap 轴
显示 unavailable；轮换或清除 PAT 后旧标记不再生效。坏 PAT 不会把独立的匿名公开 discovery
能力误报成不可用。

`POST /api/init` 的 `sources` 可包含 `github`，`source_options.github` 只接受
`username` 与 write-only `access_token`。GitHub-only 且二者都缺失时返回
`409 no_profile_signal_sources`；混合初始化则跳过该画像分支、保留公开 discovery。PAT `/user`
与公开 username `/users/{username}` 的 numeric id 冲突时返回稳定身份错误，不混合两个账号。
阶段 1 只把公开 starred repositories 转为 `favorite` 事件；后页超时在已有完整页时保留事件并
把 init 标成 `github_partial`，零完整页则失败。请求和状态响应都不回传 PAT。

`RecommendationOut.source_metadata` 是 additive、来源 normalizer 拥有的有界对象。GitHub 可在
这里保留 `node_id`、owner、language、topics、license、forks、issues、watchers 与上游时间字段；
raw upstream payload 不会直接暴露。当前桌面 / 移动 / popup JavaScript 尚未消费该对象，卡片只
可见 owner/name、description 与 stars 映射的收藏数。保存输入接受
`github:repository:<numeric-id>` canonical key，但 GitHub 没有 native-save adapter，保存只在本地
终结且不创建扩展任务。

## V2EX 配置与来源状态

`GET /api/config` 的 `sources.v2ex` 返回启用状态、公开用户名、PAT 是否已配置、五个
discovery 分支、Node/Tab 过滤和预算；`access_token` 永远不回传明文。`PUT /api/config` 支持
保存这些字段，非空 PAT 会先以只读 `GET /api/v2/member` 校验，环境变量
`OPENBILICLAW_V2EX_TOKEN`（或 `token_env` 指定的变量）优先于配置文件。

`GET /api/sources/status` 通过统一 source-auth provider 返回 V2EX 的匿名 / PAT 状态；无 PAT
是 `auth_required=false` 的 `no_auth`，有 PAT 时可为 `unverified`、`verified`、`failed` 或
`rate_limited`。浏览器登录态是独立的布尔心跳和 observed identity，不会被 PAT 状态替代。
V2EX 任务桥提供 `POST /api/sources/v2ex/login-state`、`GET|POST /identity`、
`GET /next-task`、`POST /task-result` 和 `POST /kick`；任务结果先合并为 canonical staged
result，再经过后端身份门禁转换统一事件和账号分区 Node affinity。PAT verified、浏览器 observed、
配置 / accepted 证据不一致时账号投影暂停但公开 discovery 不停。端点不接收或保存 Cookie 值、
页面 HTML、私信或 CSRF 字段。

## 动态网站来源

动态来源使用独立的 `/api/custom-sources` 命名空间。一个网站有稳定 `source_id`、
独立占比与间隔，可持有多个发现 workflow；推荐 DTO 添加 `source_id/source_name`，
惊喜单条、批量、手动推送和后台推送同样保留这两个字段，缺失时为兼容的空字符串；
内容平台仍为 `source_platform="web"`。三端显示网站名，各站点与内置平台平级分配候选池。
`/api/config` 的 `sources.web` 与其他来源一样往返并校验 `recommendation_date_preset/start/end/weight`，默认 `all`；日期策略按 Web 族统一准入，并非动态实例各自编辑。
旧 `/api/sources` typed HTTP recipe 的兼容边界见下一节。

| 方法与路径 | 契约 |
|---|---|
| `GET /api/custom-sources` | `{items,executors}`；每项含 `source_id,name,entry_url,origin,intent,target_share,interval_minutes,enabled,session_id,health,workflows`；Ego 返回 `id,installed,available,platform_supported,connection_state,setup_state,phase,managed,detail,network_guarantee,dns_pinned`；纯只读状态检查不安装、不启动应用或首次设置，已安装不等于原生握手成功 |
| `POST /api/custom-sources/executors/ego/prepare` | 显式准备或重试托管 Ego；HTTP `202` 返回准备状态，同一 worker 复用正在执行的任务，跨进程由管理器锁协调；外部宿主或不支持的系统返回 `409`；成功准备不等于网站试跑成功 |
| `POST /api/custom-sources/executors/playwright/install` | 历史 Playwright 流程的显式维护入口，新来源 UI 不调用；接受后 HTTP `202`、`{status:"installing"}`，旧执行器状态通过 `installing/ready/failed` 表达 |
| `PATCH /api/custom-sources/{source_id}` | 部分更新 `name,target_share,interval_minutes,enabled`，返回 `{source}`；占比 1–20，间隔 5–10080 分钟 |
| `DELETE /api/custom-sources/{source_id}` | 归档来源并停止后续发现 |
| `GET /api/custom-sources/attention` | 只读返回 `{items}`；每项 `id,source_id,draft_id,name,code,title,message,action,action_label`。`action=source_login/draft_login/source_settings`；普通故障含 failure_count/next_retry_at。展示启用来源的暂停任务或连续失败达到 3 次的任务及未发布待登录草稿，同来源恢复草稿不重复。无需启动 Ego，可在重启后从数据库恢复 |
| `GET /api/custom-sources/{source_id}/runs` | `{items}`；摘要包括 `run_id,workflow_id,version,executor,status,started_at,completed_at,discovered_count,enqueued_count,error` |
| `POST /api/custom-sources/drafts` | `{url,intent,name?,executor,source_id?,workflow_id?,separate_source?,session_id?}`；新来源 executor 为 `auto/http/ego`，普通网页使用 Ego，明确解析为 Feed 才自动选 HTTP；更新旧流程时 auto 保留原执行器；创建待试跑草稿，尚不启用定期发现 |
| `POST /api/custom-sources/drafts/{draft_id}/trial` | 重试该草稿，返回相同草稿响应形状 |
| `POST /api/custom-sources/drafts/{draft_id}/activate` | 接受可选 `target_share,interval_minutes`，确认启用后返回 `{source}` |
| `POST /api/custom-sources/{source_id}/login` | 创建人工登录接管；同一来源已有活跃的已批准流程登录窗口时复用其草稿，返回 `draft_id,takeover_url,…` |
| `POST /api/custom-sources/drafts/{draft_id}/takeover` | 打开或刷新人工会话；返回的 `suggested_login_origins` 是当前有界授权选项，明确验证页可包含被拒 iframe 域。可提交其中一个 `login_origin` 显式授权；普通广告、静态资源与未观察域不自动取得权限 |
| `POST /api/custom-sources/drafts/{draft_id}/action` | 人工点击／输入／按键后刷新同一授权选项；输入不写入草稿、不进入模型。空的 `suggested_login_origins` 应清除客户端旧按钮，不能回退到旧诊断列表 |
| `GET /api/custom-sources/drafts/{draft_id}/screenshot` | 返回实际 PNG、`Cache-Control: no-store`；Ego 先恢复人工会话的最小化窗口并等待完成。已知浏览器执行异常返回 409 和安全原因，保留同一会话供重试，不再成为未处理的 500 |
| `POST /api/custom-sources/drafts/{draft_id}/close` | 幂等释放人工登录窗口，返回 `{ok:true}`；保留网站凭据，不试跑、不发布、不改变来源启用状态；原生页面退出时调用，异常断连由 15 分钟会话超时兜底 |

草稿公开响应含 `draft_id,status,source_id?,name,intent,executor,sample_items,detail`，
更新草稿另含 `workflow_id,base_version,requires_activation`；同时传 `source_id+workflow_id` 才更新既有流程，
服务端校验归属、读取当前版本，拒绝未知/跨来源流程及 `separate_source=true`。
`base_version/requires_activation` 是只读响应字段，客户端不能指定。只传 `source_id` 仍为追加流程。
成功试跑后调用 activate 才以版本 CAS 替换流程；保留 seen 与运行历史，清除旧租约/错误/检查点。
审批后版本若已变化则拒绝执行，需重新准备；已发布草稿重复执行保持幂等。
登录 `/drafts/{draft_id}/resume` 会恢复试跑；更新草稿即使返回 ready 也不自动发布，
仍须调用 activate 确认替换，原有已批准流程的重新登录恢复保留自动发布行为。
草稿和每个 workflow 摘要另含从存储计划推导的 `kind,request_origins,content_origins`；
`kind` 为 `feed/sitemap/listing/browser`，未编译草稿为空字符串，旧行无需迁移。
请求域是网络权限，Feed 的文章域仅为链接接收范围。
按草稿状态可另含 `entry_url,takeover_url,query_mode,trial_success`，不回传内部 workflow 或会话凭据。
`status` 为 `ready/needs_login/needs_details/failed`。`health` 提供
`status,last_error,last_success_at,next_run_at,attention_required,attention_count,attention_code,attention_action,message`；需要提醒时另含 title/action_label/failure_count/next_retry_at。前两次普通失败已有安全 message，尚不进入当前提醒。
暂停流程不计入 `next_run_at`，没有可调度流程时为 0。草稿可带 `attention_code`，
区别 `verification_required/login_required`；提醒不包含原始错误或凭据。workflow 摘要提供
`workflow_id,version,executor,status,intent`；UI 根据实际健康与运行证据显示结果，
不会把「已创建草稿」当成已启用或成功发现。

聊天工具 `prepare_discovery_source/trial_discovery_source` 为 `soft_write`；
`activate_discovery_source/manage_discovery_source` 为 `hard_write`，由聊天确认卡批准后调用。
Ego 草稿观察可将 `intent` 中明确的空值链接模板转成有界 `requested_link_patterns`，
链接的 `href_query_checks` 仅返回路径／参数存在及原属性分隔符布尔证据；查询值和其他
参数名仍脱敏。该内部观察不增加 HTTP 请求字段或授权范围。托管原生连接或初始只读导航命令超时
清理后自动重试一次，原任务身份及总预算保留；取消、外部宿主和身份错误不重试。

来源列表 GET 的同步运行环境检查由 FastAPI worker 线程承载；响应字段不变，
旧浏览器环境检查或进程查询变慢时，不再占住处理 Ego 授权和原生命令回包的事件循环。
Ego 编制向模型提供 120 秒总预算默认建议（明确用户限制优先），单次入口观察上限
为 120 秒；实际试跑和调度仍执行保存计划中的预算，已有 45 秒计划不会被静默加长。
`POST /drafts` 的 `separate_source=true` 为没有显式来源／会话引用的新来源生成独立
session ID，避免继承同站旧来源丢失、被接管或占用的 task space。追加来源／更新流程
继续复用当前会话，显式传入的旧会话仍须属于同站。Ego profile 与 Cookie 共享规则不变。
已知模型提供者执行失败按工作流失败处理，草稿保留为 `failed`、`trial_success=false`，
提供可重试的模型错误说明；不会因此激活来源或返回未处理的 HTTP 500。

设置页的保存、启停和「准备 Ego Lite」按钮属于用户显式动作，直接调用已鉴权 API，不另走聊天审批；
归档在界面确认后发送 DELETE。工具职责见 [Agent 模块](agent.md#动态网站来源的对话与管理)。

实际 CLI `start` / `serve-api` 与桌面首次启动使用
`create_app(prepare_ego_on_startup=True)`，在 router startup 中为尚未准备完成的 macOS
托管环境安排一次后台准备，不等待聊天，也不阻塞 HTTP/UI 就绪。该参数默认
为 `False`，嵌入、自检或仅构建应用不安装；worker 子进程不启用。桌面入口先完成
迁移、单实例检查与最终配置重读，准备器使用实际数据库父目录。
上述 API、桌面和 CLI 服务启动检查在 `ready` 且 `installed=true` 时跳过，
即使宿主 offline 也不会重下或启动；
已有 preparing 不重复排队。单次准备内有界恢复暂时失败；最终失败后不无限排队，下次实际服务启动会再尝试；
退出时取消并等待本进程拥有的准备任务。设置按钮与 CLI 保留显式重试入口。

源码本机安装在依赖完成后、`--skip-start` 返回前使用安装环境准备 macOS Ego；
重跑安装仍执行显式 `sources prepare-ego` 和握手验证，必要时启动离线宿主，不适用上述服务启动跳过规则。
普通网页的聊天工具、CLI 和 `POST /drafts` 仍共用 `WorkflowService.prepare` 补救未完成
的环境；安装与初始化发生在页面观察的 60 秒预算之外。已准备宿主离线时，实际打开
会话才按需启动。HTTP Feed 不依赖这条准备路径；准备失败或环境不支持时返回真实原因，
不改用 Playwright。

共享设置组件展示部署准备状态；「准备 Ego Lite」用于显式准备或失败后重试。
`setup_state` 为 `idle/preparing/ready/failed/unsupported`，`phase` 标明
`download/verify/install/onboarding/restart/handshake/ready` 等阶段。仅准备进行中且组件
可见时每 3 秒轮询 GET，停止显示或销毁后停止轮询；刷新不覆盖来源卡片未保存的输入。
API 退出会取消本 worker 的准备任务；进程意外退出留下的无锁 preparing 状态被只读检查
呈现为 failed，可重新准备。`ready` 表示初始化已完成，仍可能因宿主退出而
`available=false`；下次实际工作再启动，GET 本身没有启动副作用。

`connection_state=unverified` 表示尚需实际连接验证，聊天新增入口仍可使用。
任一 `OPENBILICLAW_EGO_BROWSER`、`OPENBILICLAW_EGO_SERVER_NAME`、`OPENBILICLAW_EGO_PROFILE` 非空配置切换为外部宿主，
`managed=false`，不显示托管准备按钮，也不自动改动该宿主。列表始终保留执行器的
installed/available/platform_supported 事实；仅托管 preparing/failed/unsupported 的
准备详情覆盖 detail，外部连接详情保持原样。HTTP Feed 不依赖 Ego。

登录交互使用后端页面 `/web/source-login.html?draft_id=…`。三端来源管理只接受同后端
origin、该路径并带 draft ID 的跳转地址。用户在接管页面登录并继续，不向聊天或来源
配置粘贴 Cookie/密码。执行器能力由 `executors` 的 available/detail 表达；Ego 所需的
宿主应用不能从安装 Skill 或从 CLI 可调用这一点推断为 Linux/Docker 原生可用。

## 旧版公开 Web recipe 与来源状态

通用 Web 是匿名、discovery-only 的 recipe 来源。只读 probe 可以从用户粘贴的公开 URL 生成
待检查的 `feed / sitemap / listing` 草稿；正式端点仍只管理用户显式确认保存的计划。它不会把
任意 URL 自动变成 crawl，也不会接受 Cookie、token、登录心跳或 JavaScript 执行配置。字段、
安全传输和 parser 契约见
[Web 来源文档](web.md)。

| 方法与路径 | 状态 | 契约 |
|---|---|---|
| `GET /api/sources` | ✅ | 列出 recipe；Web 行附只读 `runtime` 摘要，但不返回 ETag、Last-Modified、cursor 或 lease token |
| `POST /api/sources/web/probe` | ✅ 只读 | body 只接受 `{url}`；按 exact origin、robots、公共 DNS/socket pin 与共享 deadline 有界识别直接 Feed/Sitemap、HTML alternate、`/sitemap.xml` 和保守静态列表，返回 `ready/no_match`、样例与 compiler-ready 草稿；不写 recipe/state/seen/candidate。guided init 与 LLM degraded recovery 中仍可使用，非法 URL/未知字段为 422 |
| `POST /api/sources` | ✅ | `source_type="web"` 时用 typed compiler 校验可编辑字段、入口 URL、exact-origin allowlist、预算和 listing selector；未知字段及 server-owned 字段返回 422 |
| `PUT /api/sources/{recipe_id}` | ✅ | 部分更新可编辑顶层字段；一旦携带 `config` 就必须提交可独立编译的完整 config，不支持 nested patch。执行计划 fingerprint 改变时清理该 recipe 的旧 checkpoint 与 seen，名称、cadence、权重或开关变化不伪装成计划变化 |
| `DELETE /api/sources/{recipe_id}` | ✅ | 删除用户 recipe，并清理对应 Web state / seen；system recipe 仍不可删 |
| `GET /api/sources/status` | ✅ | 纯本地聚合全局 Web 开关、enabled recipe 数与已观察运行健康；无 recipe 或从未成功运行时为 `discovery_state="unverified"`，不会假报 ready，也不因轮询出网 |
| `GET /api/sources/credentials` | ✅ | Web 返回 `form.kind="none"`，明确没有凭据输入面 |
| `POST /api/sources/web/verify` | ✅ | 固定为 `verify_method="none"`；不会借显式验证动作访问用户 recipe |
| `POST /api/sources/web/credential` | ✅ 拒绝 | Web 不支持任何 credential kind，拒绝 Cookie、token 与 login state 写入 |

`POST /api/sources/web/probe` 的候选按 `feed → sitemap → deterministic listing` 能力顺序发现；
HTML 页面里的同源 `rel="alternate"` 是 feed 分支，`/sitemap.xml` 是 sitemap 分支。响应中的
`recipe` 已通过当前 compiler，但仍只是客户端可检查的草稿。`ready` 不代表已创建来源，
`no_match` 也不代表可放宽到浏览器或登录态；只有后续独立的 `POST /api/sources` 才会写入。
该端点被精确加入 guided init 与 LLM degraded recovery 的只读 allowlist，不会因此放开其它
recipe CRUD。

请求模型只有一个去除首尾空白后的严格字符串 `url`（长度 `1..4096`），未知字段、private-IP
literal、userinfo、非默认端口、专属平台 URL 或其它 compiler 拒绝的目标返回 422。成功响应固定为：

- 顶层 `status=ready|no_match`、安全截断的 `detail`、`requested_url`、`final_url`、
  `page_title` 与 `candidates[]`；
- 每个 candidate 含 `strategy=feed|sitemap|listing`、`entry_url`、
  `discovery_method=direct|html_alternate|well_known|html_structure`、
  `confidence=high|medium`、`detail`、最多 3 条
  `sample_items[{title,content_url,author_name,published_at}]` 与 `recipe`；
- `recipe` 只含可编辑的 `name / strategy / config / target_share / enabled`，默认
  `target_share=4`、`enabled=true`；最小 `config` 至少含 `entry_url`，listing 草稿另含受限 selector。

安全取数失败、登录墙、challenge 或没有识别到结构都会收敛为 HTTP 200 + `no_match`，不会回传
上游 body 或 DNS 诊断。进程内最多同时执行 2 个 probe；无排队槽时返回 429
`web_probe_busy` 与 `Retry-After: 1`，不会建立无界内存等待队列。

legacy `state="no_auth"` / `logged_in=true` 只表示无需凭据；取数是否可用必须读独立
`discovery_state`。聚合结果可为 `disabled / unverified / partial / rate_limited / error / ready`；
只有所有 enabled recipe 都已有完整 `ok / empty / not_modified` 成功证据时才可进入 ready。

## V2EX 浏览器任务桥

| 方法与路径 | 状态 | 契约 |
|---|---|---|
| `POST /api/sources/v2ex/login-state` | ✅ | 只接收 `logged_in` 布尔心跳；扩展本地检查登录 Cookie，但不上传 Cookie 值 |
| `POST /api/sources/v2ex/identity` | ✅ | 默认接收页面观察到的公开用户名（`observed`）；只有显式 `accept=true` 才保存用户接受的身份（`accepted`），不会伪造 `verified` |
| `GET /api/sources/v2ex/identity` | ✅ | 本地只读解析 PAT / 浏览器 / 配置 / accepted 身份证据，返回 `resolved / identity_mismatch / unknown`、账号 bootstrap 门禁与私有 scope 可用性；不出网、不返回 token |
| `GET /api/sources/v2ex/next-task` | ✅ | 从 `v2ex_tasks` 原子领取 `bootstrap_profile`，支持四个只读 scope |
| `POST /api/sources/v2ex/task-result` | ✅ | 冻结首份 `ok / partial / empty` canonical 结果；服务端净化 DOM 字段、聚合 Reply、执行 identity gate，并只对 `scope_complete=true` 的收藏集合推进双快照 / durable retraction outbox；事件、账号 affinity 和 effect ack 完成后才终结任务 |
| `POST /api/sources/v2ex/kick` | ✅ | 请求来源任务调度；仍受来源开关、扩展在线状态和全局 bootstrap 串行准入约束 |

四个 scope 是 `public_topics`、`public_replies`、`favorite_topics` 和 `favorite_nodes`。首次完整 guided 收藏 scope 会种下账号基线；之后第一次完整快照缺失只增加 missing streak，连续第二次完整快照仍缺失才生成 `retraction(favorite|follow)`；错误 route、条目 / 页数截断、登录 / 网络 / 解析失败和身份冲突都不会推进。PAT verified identity 最多信任 6 小时，浏览器 observed identity 最多信任 72 小时；明确 PAT 拒绝与浏览器登出分别清理匹配证据。桌面设置页与 popup 会读取 `GET /identity` 展示冲突 claims，并允许用户显式接受当前浏览器账号；账号切换任务只暂存新账号证据，guided init 的 Soul Profile 提交成功后才激活该账号，旧账号事件 / Node Affinity / 收藏快照不会混入。

普通 `POST /api/events` 中，V2EX Topic 的 `content_page_exit` 只有可见阅读时间达到 30 秒、canonical HTTPS Topic URL / Topic ID / Node slug 全部一致且当前 observed 浏览器账号不与 active profile 冲突时，才按 distinct Topic 幂等增加账号分区的 `engaged_view_count`。事件先获得 durable receipt，投影失败时请求失败并由同一 `event_id` 重试修复，不会重复计数。

## 公开项目统计

| 方法与路径 | 状态 | 契约 |
|---|---|---|
| `GET /api/project-stats` | ✅ | 桌面 Web 与扩展读取 GitHub Star 数量的公开同源端点。后端通过海外网络策略请求 GitHub，持久化 12 小时缓存并使用 ETag 条件请求；遇到 403 / 429 时遵循 `Retry-After` / `X-RateLimit-Reset` 有界退避。GitHub 失败不会透传为 HTTP 错误：有缓存返回 `source="cache", stale=true`，无缓存返回 `source="unavailable", stale=true` 且省略 `github_stars`，两者均为 200。该端点不包含用户数据，在密码门禁和降级模式下保持公开。 |

## 惊喜推荐消费契约

| 方法与路径 | 状态 | 契约 |
|---|---|---|
| `POST /api/delight/respond` | ✅ | `response="dismiss"` 是三端“× / 看过了，不再推荐”的永久消费动作：服务端按 `bvid` 解析 `content_cache` 中的 canonical `source_platform/content_id`，先写 `seen_items`，再置 `delight_seen=1`；后续普通推荐与惊喜推荐均硬排除。`view` 只置用户已看（`delight_seen=1`），`dislike` 另记录负偏好，`like/chat` 继续保留当前候选。 |
| 惊喜卡已读与永久移除重试 | ✅ | 先浏览仍可永久移除。只写入已看账本时重试会补齐已读标记，已完成则不重置冷却、不重复检查补货。 |
| `GET /api/delight/pending-batch` | ✅ | 动态阈值、候选查询与不喜欢主题过滤在线程池完整执行；返回 liked/delivered 队列成员，避免读取阻塞主 API 的推荐转发。参数与响应不变。 |
| `POST /api/delight/sent` | ✅ | 仅确认主动通知已送达并维护推送冷却，不代表用户已看，不写 `seen_items`，也不置 `delight_seen`；该候选仍会被 `GET /api/delight/pending-batch` 返回用于 popup 重灌。UI 叉号不得把它作为消费路径。 |

## 推荐反馈端点

### 推荐输出与 dislike 的即时一致性

经典首页和只读预览读取前后同时比对避雷摘要和严格日期范围。日期偏好改变或跨本地午夜使滚动范围移动时，立即按新范围取待展示卡。软偏好不改变可见性。接口参数与响应字段不变。

回归测试除了传入卡片数据库，还用 `isolated_api_runtime` 指定各自的项目根目录。首页、预览、反馈重放和相关聊天接口在构造应用时也会读取项目路径，单独指定数据库不能隔离这些访问。

经典首页和预览按最新配置复核分数。存储层提供的 `source_strategy` 只有规范化后恰为 `explore` 才使用探索门槛，缺失或近似名称使用普通门槛。接口不返回该内部字段。见[边界验证](../testing/2026-12-28-recommendation-quality.md#探索准入)。

`GET /api/recommendations` 和预览通过同一查询，每次读 40 条待展示记录。按分数、最新避雷、时效和同系列最多两条的上限，取前 20 张合适的卡片。读够即停，内置 SQLite 全部遍历在同一工作线程完成。找不到合适内容时，沿用首段的短语兜底。旧适配器保留单次读取。首页可见卡不足 10 张、有库存且未在初始化时，沿用预生成文案尝试补充一批，最多 10 张。仅原始待展示窗口为空时可跳过 30 秒间隔。预览只读，不占用补位机会。见[首页补位回放](../testing/2026-12-28-recommendation-quality.md)和[分段回放](../testing/2026-12-29-recommendation-value.md)。

经典首页在确定可见卡片后调用 `get_batch_dislike_signals` 和 `prioritize_batch_alternatives`。只在同批内调整顺序，不增加模型调用或写推荐历史。调整在下一次读取时可见，已经显示的列表仍由客户端控制。导演模式继续恢复持久化的原屏。

经典首页复用快照前确认最新推荐 ID、首段至多 40 条待展示记录和实际补入的至多 20 张候选，以及可见卡片对应的同批负反馈。与窗口中卡片无关的浏览事件不触发重读。如果补位期间记录被另一服务改写，至多追加一次只读刷新。预览绕过缓存。见[跨服务回放](../testing/2026-12-28-recommendation-quality.md#跨服务首页快照)。

经典首页和预览按同一规则展示负反馈调整后的卡片。若调整使相同作者或系列集中，可再调换一对相邻同分替代项，保留调整后的首条与负反馈命中位置。沿用已读的可见卡片，不改存储排名、返回字段和推荐 ID。

在 `POST /api/delight/respond` 对同一内容点不喜欢后，经典首页和预览下一次读取时会移除对应卡片。首页即使在快照有效期内也会检查。点赞仍允许稍后打开，操作不删除历史。

对惊喜和普通推荐提交反馈后，`request_id` 重试仅确认原操作。两种卡片共用库存反馈，旧操作不能因网络重发撤销较新的选择。惊喜卡的点踩已完成且已通知时，再次收到同一回执不会刷新推送冷却。

惊喜 `dismiss` 写入已看账本后，同一内容从经典首页、预览、未读数和通知候选中消失。仅调用 `view` 会改变惊喜队列的已读状态，普通推荐仍按自己的规则处理。若账号同步或浏览事件也将该条写入已看账本，则不再推荐。

经典首页、预览和主动通知在有避雷短语时也检查 `author_name`。保留原有响应字段。

预览读完历史后复核日期和避雷策略、最新推荐 ID 及读到的待展示 ID。变化时至多再读一次，仍不取画像、不补位。首页只有库存足够且准备补位时，在取画像前和返回后检查最新批次。发现已有新批时沿用一次只读重查。该检查无法阻止两个进程在最后一次复核之后同时开始补位。

| 方法与路径 | 状态 | 契约 |
|---|---|---|
| `GET /api/recommendations/preview` | ✅ | 只读预览，读库期间出现新批次或待展示项已被处理时重读一次。可选 limit（1–20，默认 10）、source_platform（精确匹配平台名）、stream_ref（导演模式）。与首页使用同一策略门槛，先筛选再截取，可能不足请求数。沿用推荐鉴权。 |
| `GET /api/recommendations` | ✅ | 按过滤与系列限额后的可见数量决定是否补位。经典模式先读新批次，同批默认保留引擎排序。当前批的有效负反馈可使分数接近的其他内容提前，预览共用该顺序。1 秒快照同时核对时效、B 站严格发布日期范围、避雷摘要、待展示窗口和同批负反馈。 |
| `POST /api/recommendations/reshuffle` / `append` | ✅ | 经典推荐在取卡后、返回前再次读取避雷表，与 OpenClaw 共用原卡片检查。两种作者名分别参与短语匹配，简介与标签参与检查但无需新增响应字段。 |
| `GET /api/notifications/pending` | ✅ | 控制器返回空值时本轮直接返回 `{"item": null}`，尊重冷却与偏好。缺少控制器时仍可直接查询。内置存储按置信度逐条检查日期、时效和避雷规则，精确命中和短语命中均不推送。 |
| profile edit / `POST /api/feedback` | ✅ | durable edit 或单卡反馈 projection 完成后立即失效 recommendation snapshot；单卡反馈仍由 `exclude_processed` 同步隐藏。 |

这些边界不阻止 discovery 搜索，也不等待异步语义清池或完整 Soul rebuild。

### 30 天内容历史（issue #112）

> 历史点赞的浏览器用例在独立临时项目中执行。桌面、移动端和扩展共用真实的本机历史与反馈接口，刷新后核对点赞状态和事件数量。项目星标数由离线测试服务返回，避免这组测试请求 GitHub 或写入开发者的统计缓存。

| 方法与路径 | 状态 | 契约 |
|---|---|---|
| `GET /api/content-history?category=clicked\|shown\|removed&limit=12&cursor={opaque}` | ✅ | 分页返回最近 30 天的「主动点开过 / 出现过但没点开 / 最近移除」。每类按 canonical `item_key` 去重，并以 `occurred_at DESC, source_kind DESC, source_id DESC, item_key ASC` 形成全序。首屏省略 `cursor` 和 `offset`；响应通过 `next_cursor` / `has_more` 驱动续页。`limit` 为 1–50；旧客户端仍可在不传 cursor 时单独使用非负 `offset`，越过 SQLite signed integer 范围会在参数校验阶段返回 422。端点只读本地数据、在 LLM 降级态仍可用；仍受现有 API auth middleware 保护。 |

cursor 是版本化、base64url 编码的 opaque token，调用方不得解析或拼装。服务端严格校验其完整 shape、长度和类型，并绑定请求 `category`、固定 30 天 retention、上一页完整排序位置以及首屏看到的 events / recommendations / removal 三个最大行 ID；坏格式、跨 category 重放以及 cursor 与任何显式 offset 并用都返回 422。续页因此不会因首屏后以新行追加的头部事实（event、removal 或新 recommendation）发生 OFFSET 式重复/跳项；`total` 仍统计锚定集合中当前符合该 category 的全部卡片，不是 cursor 后剩余数，`has_more` 由 `limit + 1` 判断。该 token 不是跨请求 MVCC 快照：既有行的更新/删除、保存恢复状态和滚动 30 天边界仍按续页请求时的当前投影可见。

响应每项继续保留顶层 `context` / `restored` 兼容字段；`removed` 另返回 `contexts: [{context, occurred_at, restored}]`，同一内容可同时包含 `favorite`、`watch_later`、`dismiss`、`dislike` 的各自最新事实。收藏与稍后再看分别按对应 membership 计算 restored，互不遮挡；反馈 context 的 restored 固定为 false。`clicked` / `shown` 在 SQL 投影前复用平台 registry 规范 source alias 和 item-key 前缀（包括 `x/yt/xhs`），使 alias 与 canonical 事件折叠到同一身份，且 `shown` 能正确排除已点击卡片。

三套图形界面每组默认只请求 12 条，续页只回传上一页的 `next_cursor`。历史输出会把 `content_url` 与 `cover_url` 中的协议相对 URL `//...` 统一补成 `https://...`，并只返回无凭据、无空白/控制字符且结构有效的绝对 HTTP(S) URL；非法内容链接仅在平台和内容 ID 能安全构造 canonical 链接时回退，否则返回空串，非法封面直接返回空串。封面继续交给 `/api/image-proxy`，前端使用 lazy / low-priority 图片，不在打开历史页时预热整月封面。

### 公开事件写入口的幂等 ID

以下三个公开写入口都要求调用方显式提供稳定 ID；字段会先去除首尾空白，再校验非空且最长 400 字符：

| 入口 | 必填字段 | 重试规则 |
|---|---|---|
| `POST /api/events` | 批次中每个 event 的 `event_id` | 同一个具体动作的网络重试必须复用；两个外观相同但实际独立的动作必须使用不同 ID。 |
| `POST /api/feedback` | `request_id` | 相同推荐、动作和备注重试复用原回执。改动载荷返回 409。迟到的重试不能撤销较新的选择。 |
| `POST /api/recommendation-click` | `request_id` | 同一 concrete click 重试复用；稳定身份优先使用 recommendation/content ID，不把会轮换的签名 URL 或重渲染标题纳入 identity。 |

ID 字段是严格 JSON string，不接受数字、布尔或其它类型的自动转换。

字段缺失、空串、纯空白或去空白后超过 400 字符均由请求模型返回 HTTP 422；此时 route handler 尚未运行，不会写 `events`、`seen_items`、recommendation feedback 投影或其它数据库状态。服务端不会为这些 HTTP 入口补随机 ID，因为响应丢失后重新生成会把一次动作变成两次 durable fact。扩展、移动 Web 与桌面 Web 会把 pending ID 持久化到动作成功；顶层 `openbiliclaw feedback` 在省略 `--request-id` 时生成并打印一个 ID，跨命令重试必须复用该输出；OpenClaw CLI/skill 则把 `request_id` 设为必填。

### 事件来源字段

`POST /api/events` 的 `source_platform` 是兼容可选字段；新插件事件会发送规范平台名，内容 ID 继续从统一的 `content_id` / `bvid` / `note_id` / `tweet_id` / `question_id` 等稳定字段注册表承接。服务端统一按“显式来源 → metadata 来源 → 规范 URL → B 站兼容默认”解析，并将结果提升到事件顶层 `source_platform`，同时保留 metadata 镜像；`source_confidence` 分别为 `exact`、`inferred` 或 `legacy_unknown`。因此旧 payload 省略来源但带有 X / YouTube 等规范 URL 时不会误归 B 站；只有没有更强证据时才使用 `legacy_unknown`。来源统计的兼容读取优先使用事件顶层字段，只有旧行顶层为空时才回退 metadata。旧数据库在首次补列时做一次保守回填；没有足够证据的历史行保持未知，不会根据标题或任务名猜测。

`POST /api/feedback` 的成功边界是 **event-first 的两次 commit**，不是跨表原子事务：先由 `EventIngressService` 把带 `request_id` 幂等键的 `feedback` event 提交到 durable ledger，再单独调用 `update_recommendation_feedback()` 提交 recommendation 展示投影。若进程或数据库故障发生在 event commit → recommendation projection 之间，本次请求会失败；客户端用同一 `request_id` 重试时，event ingress 返回 duplicate receipt，API 校验 durable row 中的 recommendation/type/note 与请求一致后重新执行投影，从而修复间隙。相同 `request_id` 携带不同反馈返回 409，不能驱动投影。之后只唤醒 event scheduler 并立即返回；HTTP 不获取 pipeline lock，也不等待 LLM。

重复请求返回原反馈的事件 ID 和 `duplicate=true`。该回执确认原操作已接收。用户之后改变选择时，卡片保留新选择。若最新事件在落库后、写入卡片前中断，可重发该事件的请求 ID 修复，沿用事件原始时间。

当 `scheduler.unified_interest_line=true`（默认）时，`events` 表是 durable ingress queue：app-owned `EventProcessingScheduler` 先由 generic `profile_events` consumer 领取显式归其所有的普通行为/推荐点击，再由 `content_feedback` consumer 领取 `like/dislike/comment/dismiss` 内容反馈；二者都以 event row ID 派生稳定 signal ID，通过 `checkpointed_enqueue_batch()` 把 buffer 与各自 cursor 原子发布到同一份 `pipeline_state.json`，随后 owner 调用 `tick_if_buffered()`。只有独立周期画像维护调用 `tick()`。首次 app startup 只同步发布 owner cutover fence 并 admission 一个由 scheduler 持有的 recovery task，lifespan 不 await event scan、buffer consume 或 LLM，因而 provider 401、慢响应或永不返回都不能阻止 HTTP listener/health 就绪；scheduler 在 shutdown 负责取消并 gather 该任务。配置热重载仍先 pause+drain，再同步 recover 遗留 event，最后恢复新 runtime 后台任务，保持旧 owner 到新 owner 的顺序屏障。两条生命周期都覆盖 HTTP commit→wake、event scan→checkpoint 或 checkpoint→consume 的崩溃窗口。旧名 `FeedbackBatchScheduler` 仅为兼容 alias。

`POST /api/events` 将 raw `dislike` 规范为 `feedback`。统一线下，显式内容反馈只唤醒上述 durable cursor owner，不再同时进入 generic `signals_from_events()` / profile backfill；hypothesis / import feedback 属于其它 owner，同样不进 generic 增量路径且只由 feedback cursor 越过；retraction 仍保留 generic pipeline 的折价与 tombstone 路径。`unified_interest_line=false` 时维持旧 feedback batch 与 generic event 行为。

## 来源任务结果的两阶段完成

`POST /api/sources/{xhs,dy,yt,zhihu,reddit,linuxdo,v2ex,weibo}/task-result` 的最终回调不再先把任务写成 `completed`。后端先在 `BEGIN IMMEDIATE` 中合并并冻结第一份 canonical result（含 XHS `self_info` 私有快照），任务仍保持非终态；随后只从这份持久结果重放来源事件、seen-key 和来源专属投影，全部成功后才执行不替换 `result_json` 的 terminal flip。若进程分别退出在 canonical merge→event ingress、event ingress→seen-key 或 seen-key→terminal 三个窗口，后续 callback 会忽略变化后的 body，用第一份结果补齐缺口。队列把 staged marker 视为业务 mutation 的逻辑终态：并发/迟到的 partial、final、fail、rate-limit 都不能改写它；但它继续遵守各源 claim lease，丢失非 2xx 响应后由 lease reclaim 自动触发修复（Linux.do 长任务为约 35 分钟）。seen-key 通过 `update_source_bootstrap_state()` 原子、严格落盘并按源保留最新 5,000 个身份键，失败会阻止 terminal flip；事件稳定键不含 task ID，因此 ingress 已提交但 marker 未写时的重放只返回 duplicate receipt。Reddit post/comment/subreddit/user 使用各自稳定身份，comment URL fallback 只接受含 comment id 的完整 permalink，不能把 post id 或标题误作 comment key；Linux.do 使用正整数 topic ID，canonical `content_id="topic:<id>"`。GitHub 不创建浏览器任务，公开 Star 直接从官方 REST 转成事件，因此不进入这套 task-result staging。

周期任务 payload 带 `incremental=true`；七个周期来源（XHS / 抖音 / YouTube / 知乎 / Reddit / Linux.do / V2EX）的 handler 在 guided init 外给 durable event 标记 `profile_update_owner="generic"`，在 init-owned 回调中只落事实、由阶段 2/3 统一建模。事件 ingress 成功或 duplicate receipt 后才按响应顺序 checkpoint seen key，再翻 terminal；没有 handler 直接调用画像 pipeline。扩展离线时 runtime 不创建任务，也不推进调度时间。微博与 GitHub 均不加入该周期回拉。

### Linux.do 任务与登录态端点

| 方法与路径 | 状态 | 契约 |
|---|---|---|
| `GET /api/sources/linuxdo/next-task` | ✅ | 使用 authenticated extension 请求原子领取最早的 pending Linux.do 任务；无任务返回 bodyless 204。约 35 分钟未完成的 claim 才可重领，init active 时只暴露本轮拥有的 task ID。 |
| `POST /api/sources/linuxdo/task-result` | ✅ | 接受 `task_id/status/items/scope_counts/debug`；discovery 结果只供 waiting producer，明确带 `profile_update` 或 `incremental` 的 `bootstrap_events` 才进入 durable event ingress。部分 bootstrap scope 或 discovery 分页 / 输入失败可用 `degraded` 保留已得 items；零有效 item 的失败才是 `failed`。Cookie 和原始 Linux.do 响应不属于 payload。 |
| `POST /api/sources/linuxdo/kick` | ✅ | 经 runtime-stream 广播 `linuxdo_task_available`，让在线扩展立即 poll；不直接访问 Linux.do。 |
| `POST /api/sources/linuxdo/login-state` | ✅（兼容端点） | 只接受 strict boolean `logged_in`，持久化扩展对 `_t` 存在性的观察；不接受 Cookie 字符串。公开 discovery 的 `auth_required` 仍为 false。 |

Linux.do 站点访问全部发生在真实 `linux.do` task tab 内，且只允许同源 JSON `GET`。个人 bootstrap 先以 `/session/current.json` 正面确认 username；`_t=true` 只是 source-auth 心跳，不能替代任务内身份确认。结构化错误只包含 code/status/path，不把 challenge HTML、JSON body、Cookie 或 CSRF 字段带进回调。dispatcher 在执行前把 task/tab/deadline 写入扩展 session storage；MV3 service worker 重启时先恢复 runner，仍存活的任务 tab 可把结果交给恢复后的 handler 重试后端回传，不会重跑上游 GET。完整契约见 [Linux.do 来源文档](linuxdo.md)。
### Instagram 任务与登录态端点

| 端点 | 行为 |
| --- | --- |
| `POST /api/sources/instagram/login-state` | 只接受严格布尔 `logged_in`，保存 `sessionid` 存在性与更新时间；不接受 Cookie value |
| `GET /api/sources/instagram/next-task` | 扩展通过 authenticated backend session 原子领取一个 `discover` / `bootstrap_events` 任务；无任务为 bodyless 204。init 活跃时只放行当前 run 登记的任务，包括阶段 4 新建与恢复的 discover，不放行其它旧后台任务 |
| `POST /api/sources/instagram/task-result` | 接收 claim token、canonical rows、scope counts/completeness 与结构化错误；canonical payload 先 stage，投影完成后才 terminal |
| `POST /api/sources/instagram/kick` | 只向 runtime stream 广播 `instagram_task_available`；不访问 Instagram |

task shape、mode/scope 和 cap 由后端冻结。Discover 只接受 `topic` / `creator`；bootstrap 只接受 liked/saved/following。个人结果没有正向数字 current-account ID 时一律拒绝投影；后端仅保存派生 account key。Cookie、header、raw JSON/HTML 和 challenge body 都不属于 API schema。只有 route-specific envelope 明确终止才能报告 `empty` / complete，已有 rows 的限流、challenge、cap 或 schema failure 使用 partial 并保留 staged rows。

公开页专属不可用标题与断链正文共同确认的软 404 使用 `public_page_unavailable`，不是 empty。Producer 读取 completed 与 failed 两种终态的 staged canonical payload，保留原始 machine code；只有这个 page-local 错误允许继续下一个 seed，其余 auth / challenge / rate / schema 失败停止任务后缀。HTTP schema 和账号校验不变。

`challenge_required` 必须来自明确上游诊断、验证表单或最终验证路由；Instagram 首页脚本中的路由名不是证据。API 意外返回首页 HTML 时保留 `html_response`，不能引导用户重复完成并不存在的验证。已有 task-result first-final 记录不会因分类器升级被改写，历史错误需按对应安装版本解读。

## B 站与抖音浏览器任务边界

`DyTaskQueue.fail()` 在原子终态转换中保留已接收的 `videos`、scope counts 和 debug，并追加失败原因。
客户端可以继续评估已接收的发现候选，但任务状态仍为 `failed`；迟到回调不能覆盖终态或 staged final。

| 方法与路径 | 状态 | 契约 |
|---|---|---|
| `POST /api/sources/dy/task-result` | ✅ | 接收 partial 后的失败保留原视频与 scope counts；原子 failed / staged final 仍阻止迟到结果覆盖，不把 partial 的可用性冒充任务整体成功。 |
| `POST /api/sources/bili/task-result` | ✅ | B 站扩展搜索任务 payload 带 `discovery_lane="recent"` 时，结果仍以 `source_strategy="bili-extension-search"` 进入统一 evaluator，同时保存 `source_context="bili-extension-search:recent"` 和 raw lane provenance；该标记不改变相关性、阈值或 admission。 |
| `GET /api/sources/dy/next-task` | ✅ | 对 legacy discovery 的 `dy_tasks` 执行 durable source-wide single-flight：`BEGIN IMMEDIATE` 内若已有未超过 15 分钟的 `in_progress` lease，则返回 bodyless 204，不让另一个扩展 ID/Profile 领取第二条任务；过期或缺失 `claimed_at` 的 lease 可按 FIFO 重领。此门禁不涵盖先于 legacy queue 检查的 native-save job。 |
| `GET /api/sources/tiktok/next-task` | ✅ | 对 `tiktok_tasks` 执行与抖音相同的 durable source-wide single-flight 领取（`BEGIN IMMEDIATE` + 15 分钟 stale lease 重领）；无任务返回 bodyless 204。scheduler 增量任务在来源或总开关关闭时先被标记 `failed`，不参与领取。 |
| `POST /api/sources/tiktok/task-result` | ✅ | 接受扩展 dispatch 的 `partial / ok / degraded / empty / failed` 结果。`ok / degraded / empty`（`empty` 仅限 `bootstrap_profile`）走两阶段 staged completion：先在单事务冻结第一份 canonical payload 与 staged marker，再经 `tiktok_bootstrap_videos_to_events` 重放事件入口并写 seen-key，最后只翻 terminal status；`failed` 直接落终态。scope 映射：点赞→`like`、收藏→`favorite`、观看历史→`view`、关注→`follow`。 |
| `POST /api/sources/tiktok/kick` | ✅ | 经 `/api/runtime-stream` 广播 `tiktok_task_available`，让扩展 dispatcher 立即轮询而不是等下一个 alarm；幂等、best-effort，失败不影响任务状态。 |

抖音的 15 分钟 stale lease 与 producer 的 15 分钟基础设施失败退避来自 2026-08-09 真实扩展 E2E：正常任务约 15–35 秒，而执行上下文丢失会耗尽 180 秒 watchdog。它们是防止重复 claim/分钟级重试风暴的工程安全值，不是抖音官方限额；任务 watchdog、lease 或调度 cadence 改动时必须重新校准。

## 封面代理与抓取状态

`GET /api/image-proxy?url=...` 先在线程中读取本地 `data/image-cache/`；命中不占网络槽并返回原始图片类型、`Cache-Control`、`nosniff` 与 `X-Image-Cache: hit`。未命中进入 app-owned `ImageFetchCoordinator`：API 前台请求和 `ContinuousRefreshController` 后台预取共用总上限 4，后台最多 3，队列有前台请求时优先放行；同一 `image_cache_key(url)` 只产生一个 upstream task。单个 HTTP waiter 取消不会取消共享抓取，>=500 失败仍会在线程中做一次“并发写入已落盘”的 cache race fallback。成功响应保留 `X-Image-Cache: miss`。

抓取继续复用统一 SSRF 边界：域名白名单、每次 redirect 重验、`image/*`、10MB 上限，以及国内 CDN 直连 / 境外 CDN 继承代理。微博封面只允许域名边界匹配的 `sinaimg.cn` / `*.sinaimg.cn`，并归入国内直连；形如 `evilsinaimg.cn` 的后缀伪装仍被拒绝。真实新浪图床在共享浏览器 UA 下要求防盗链头，因此当前 redirect 目标属于 `sinaimg.cn` 时附 `Referer: https://weibo.com/`，跳到其它白名单 CDN 后立即移除。磁盘写入使用同目录临时文件 `flush + fsync + os.replace`，失败只保留旧文件或无文件，不暴露半写结果。日志只记录 host、cache hash 前缀和错误类别，不记录签名路径/query；`GET /api/runtime-status` 公开 `image_fetch_active/waiting/inflight_keys` 与 `upstream_started/singleflight_joins/peak_active/peak_background`，这些字段只含整数，不含 URL 或 token。协调器不随 `RuntimeContext` 热重载替换；新 controller 在后台任务恢复前重绑同一实例，shutdown 先停 refresh producer 再取消协调器持有的 active/queued upstream task。

## 异常报警与恢复历史

| 方法与路径 | 契约 |
| --- | --- |
| `GET /api/diagnostics/alerts?since_id=&source_since_id=&limit=` | 合并 LLM／Embedding 进程内报警和来源持久历史，返回 `{alerts,summary,source_cursor,generated_at}`，最新在前，limit 最大 500；summary 含 total/errors/warnings/recovered |

共同字段为 `id,category,code,severity,source,message,first_seen,last_seen,count`。
来源事件另含 `source_id,source_name,workflow_id,failure_count,source_event_id`；其 id 为
`source:<递增数字>`，severity 为 warning 或恢复时的 info。`source_since_id` 只过滤来源历史，
下一次传回 `source_cursor`；既有数值 `since_id` 继续只过滤内存缓冲，不混用两个游标。

普通来源连续 3 次失败触发一个故障事件，登录／验证立即触发；同一故障期间的自动重试不刷屏。
成功完成采集（包括合法 empty/not_modified）或试采成功后发布版本，会写 source_recovered。
来源原因含 verification_required、login_required、source_timeout、source_network_error、
source_rate_limited、source_parse_error、source_runtime_unavailable、source_access_denied、
source_not_found、source_queue_error、source_fetch_failed；仅使用固定文案，不返回原始错误内容。
多个 workflow 各自恢复，当前提醒由 attention 接口按来源合并，不能用某条恢复历史推断整站健康。

`WorkflowStore` 在完成租约事务内保存 `custom_source_alert_events`，最多保留最近 500 条；
来源归档和服务重启不会清空历史。API 启动一个每 2 秒读取已提交转移的任务，经既有
`diagnostics.alert` 推到 `/api/runtime-stream`，重复启动幂等，退出取消；启动时不重放旧历史。
因此独立采集 worker 也能进入事件流。LLM／Embedding 仍用原进程内 100 条缓冲、60 秒合并窗口，
不落盘、不改变热路径和故障切换。

Web／扩展沿用「设置 → 日志 → 异常报警」；原生 App 使用「设置 → 异常记录」及来源页历史入口。
原生历史页前台每 15 秒刷新，打开对应来源或进入后台暂停；当前提醒前台每 30 秒及打开消息时同步。
数据库暂不可读时响应 `source_history_available=false`，客户端保留原历史并显示刷新失败；
这不是空历史。历史读取不启动浏览器，不新增系统推送或邮件。

## 降级配置恢复

`PUT /api/config` 在 `llm_registry_unavailable` 降级态下不再只写盘并要求重启。服务端会复用当前进程已经初始化的数据库、MemoryManager、事件总线、任务注册表和 LLM total gate，通过正常热重载路径原子构造完整的 LLM Registry、Soul、Discovery、Recommendation、来源客户端与 runtime controller。构造全部成功后才解除业务 API 的 503 guard，并在后台应用状态进入 `applied` 后广播 `config_reloaded`；`/setup/` 会等待该终态，插件与桌面设置页也会观察同一状态后继续。

如果核心运行时构造失败，已有 `config.toml` 会从事务备份恢复，响应为 HTTP 503、`ok=false`、`rollback_applied=true`，降级 guard 保持不变。若核心已经成功发布、只是附属后台循环重启失败，则保留已生效的新配置与健康运行时，返回 `ok=true`、`reloaded=true` 并携带 warning，避免把磁盘配置回滚成与内存运行时不一致的旧版本。只有没有可回滚旧文件且进程内激活失败的异常 bootstrap 路径，才保留 `restart_required=true` 兼容兜底。

## 小红书任务安全边界

提交搜索回执前，先从 `GET /api/sources/xhs/next-task` 领取任务并沿用返回的 ID。向 `POST /api/sources/xhs/task-result` 提交不存在的任务 ID 会得到 HTTP 409 和 `task_result_conflict`，已领取任务保持原状。可用 `XHS_E2E_SMOKE=1 .venv/bin/pytest tests/test_xhs_e2e_smoke.py` 对临时 SQLite 验证未知 ID、有结果和空结果三个分支。

> `tests/test_api_xhs_ingest.py` 中直接创建应用的笔记入库用例同时指定临时项目目录和数据库路径。只注入测试数据库时，应用仍会按配置解析数据目录。初始化状态的接口测试也使用独立的项目目录。

| 方法与路径 | 状态 | 契约 |
|---|---|---|
| `GET /api/sources/xhs/next-task` | ✅ | native-save job 仍是用户显式动作；自动 discovery 的 search / creator / bootstrap 则在每次 claim 前动态检查 `sources.xiaohongshu.enabled` 与 `scheduler.enabled`。任一关闭时返回 bodyless 204，既有任务保持 pending，不会再驱动扩展打开页面。search / creator 的 `task_interval_seconds` 是目标值，后端按任务 ID 施加 ±25% 稳定抖动并持久化实际下一次时间；处于节流或平台冷却时返回 204，存在明确等待时间时附 `Retry-After`。 |
| `POST /api/sources/xhs/task-result` | ✅ | 除 `ok / partial / empty / error` 外接受 `status="rate_limited"`。legacy task 命中后终结该任务、按连续轮次持久化 `1h → 2h → 4h … → 24h` 平台冷却，并将关联 `source_keyword_id` 从 executing 无损退回 pending；同一活动冷却内的重复报告不增加轮次，native-save 结果命中同样打开平台级冷却。冷却后的正常 search / creator 完成会重置轮次，活动冷却中的晚到成功不会提前解封。search / creator 的 `empty` 仍作为可重试失败，但缺失 error 的旧插件 payload 会归一为 `xhs_empty_result`；扩展结构化 debug 只允许 pathname、页面生命周期和 route anchor 计数，不要求或存储搜索词、验证页全文或页面 state。 |
| `POST /api/sources/xhs/observed-urls` | ✅ | URL-only 与带 note metadata 两条分支都接受 `/explore/{id}`、旧 `/discovery/item/{id}` 和 `/search_result/{id}` 三种笔记路由；`/search_result?keyword=...` 搜索列表页本身不计入 accepted。metadata 继续进入 `discovery_candidates`，URL-only 继续写 observed ledger 并参与 token 回填。 |
| `GET /api/sources/status` | ✅ | 来源仍开启且冷却生效时，将小红书 legacy 状态投影为 `state="rate_limited"`、`feed_paused=true` 并显示连续触发轮次和剩余分钟；来源已关闭时不让冷却覆盖 `enabled=false` 的正交配置事实。该端点只读本地状态，不访问小红书。 |

## 知乎任务边界

| 方法与路径 | 状态 | 契约 |
|---|---|---|
| `POST /api/sources/{reddit,zhihu}/task-result` | ✅ | 发现任务支持旧扩展已领取的无令牌回执和新扩展的租约回执。旧扩展可在首次领取后 15 分钟内回传 `partial`、`ok`、`empty` 或 `failed`。缺失或未知状态返回 422（`invalid_task_status`），保留已有分批结果和任务状态。若已暂存终态，重试只按已存结果完成任务。任务被新租约接手后，旧回执返回 409。 |
| `GET /api/sources/zhihu/next-task` | ✅ | native-save job 仍是用户显式动作；自动 bootstrap / discovery 在每次 claim 前动态检查 `sources.zhihu.enabled` 与全局 scheduler / 增量总开关。来源关闭时返回 bodyless 204，scheduler-owned 的增量任务会被标记 `failed`（避免卡住其它来源的调度），手动 pending 任务保留为 `pending`，重新开启后可继续领取；扩展因此不会因已排队任务打开知乎前台页。 |

## 对话确认端点

### Turn 级上下文绑定（2026-08-01）

`chat_turns.reply_to_turn_id` 是用户 turn 指向 durable card/question 的唯一显式关系。带关系的
请求只提交 target ID；服务端在 user row INSERT 前读取 completed target 与 settlement queue 的
exact admission snapshot，生成并冻结 `payload.dialogue_binding`（`bound`、canonical context、
完整 `context_digest`）。`kind/ref/generation/title/evidence` 等客户端字段不被采信，冲突的
scope/subject 返回错误；无关系请求继续区分 `ordinary` 与 `detached`。

回复、历史关系前缀、raw dialogue event、learn envelope、engine provenance 与卡片结算都消费
同一冻结 binding。绑定 target 在 POST 前已过期、被保留、失败或不存在时不会创建 fallback user
row；相同 `turn_id` 的同一 normalized request 仍幂等，任何 relation/message 分歧返回
`turn_id_conflict`。

| 方法与路径 | 状态 | 契约 |
|---|---|---|
| `POST /api/chat/turns` | ✅ | 普通消息在 user row INSERT 前解析可选 `reply_to_turn_id`，冻结 server-owned canonical `DialogueTurnBinding`（bound/ordinary/detached）和 context digest；随后落成 `pending` 并立即返回，只向 app-owned `DurableChatReplyScheduler` 发 wake；单 worker 按 `chat_turns.rowid` 严格串行生成回复，启动会分页恢复全部 pending。provider、限流、配置、超时与取消都保持 pending 并原位有界退避，不能被后续 turn 越过；只有显式无效/空响应可终结为 failed。例外（issue #213）：连续 3 次快速失败且均被分类为 `no_provider`（模块路由 / 全局链解析不到任何 chat-capable 实例的配置型错误，重试不可能自愈）时，turn 以带修复提示的 failed 终态发布，避免无限「正在思考」并阻塞后续 turn。`scope="hypothesis"` 时服务端生成结构化卡片 payload（`type/kind/ref/title/evidence_refs/actions/state`），直接返回 `status="completed"`，不会调用 LLM worker。若双轨冷却允许，普通 durable 用户消息会先原子插入一条系统确认卡/问题，再写用户 turn；payload 的 `attached_to_turn_id` 负责重试与重启去重。M5 起 body 支持可选 `session_id`（多会话归属）：缺省落默认会话，显式未知 id 返回 404，响应与 `ChatTurnOut` 回显实际归属；显式 `session_id` 参与同 `turn_id` 重试的请求一致性比较。payload 保留键（server-owned，客户端提交即 422 `reserved_payload_key`）：canonical binding 组（`dialogue_binding/source_type/kind/ref/generation/anchor_origin_turn_id/title/evidence/evidence_labels/context_digest/context/mode/inventory_settles_allowed`，声明 reply 关系时连 `evidence_refs/evidence_ref`）、M2 的 `agent_events`（流回放日志）与 `agent_persona`（回合冻结的表达风格）、M10 的 `agent_task_summary/task_id/task_status` 及 `payload.type="agent_task_summary"`（后台任务汇总卡只能由 AgentTaskRunner 写入）。 |
| `POST /api/chat/agent/stream` | ✅ | 「聊一聊」多跳 agent loop 的真流式端点（M2）。body 复用 `ChatTurnIn`（`message` 必填，可带 `turn_id`）；整个 loop 在 `DialogueExecutionCoordinator` 租约内运行，经 `SocraticDialogue.stream_agent_reply()` 共享 persona prompt / 长期记忆 / 学习队列，短期消息上下文按 `session_id` 隔离并从本会话恢复。每个 `AgentEvent` 发一条 SSE event（event 名 = `type`：`thinking` / `tool_call` / `tool_result` / `approval_request`（M7）/ `delta`（token 级增量片段，只服务实时渲染、不落 `agent_events`，旧客户端可安全忽略）/ `step_limit_reached` / `final`），`final` 后紧跟端点级 `done`（`reply` + `turn_id` + `skill`）；LLM 异常映射为单个 `error` 事件。**租约准入有 30 秒上限**：配置热重载暂停/排空或前一个回复占用对话 lane 时请求不再无限挂起，超时返回单个 `error` 事件，文案按 paused/active 区分「正在重载配置」与「对话通道正忙」；此时带 `turn_id` 的 turn **保持 pending**（loop 未开始），端点会唤醒 durable 兜底 worker，待 lane 恢复后由它重跑同一 agent loop 完成该 turn。带 `turn_id`（须先以 `streaming=True` 创建 pending turn）时按 CAS 完成/失败落库，并将除 `delta` 外的事件逐条追加到 `chat_turns.payload.agent_events`（JSON 数组，免迁移）供历史回放；不带 `turn_id` 为临时运行。**兜底一致性**：streaming turn 在创建时由服务端写入 `payload.agent_stream`（+ 可选 `agent_skill`，chat 回合包含冻结的 `agent_persona`）标记（客户端伪造会被 422 拒绝）；HTTP 断连仅关闭订阅，app-owned producer 继续当前 loop 并完成 turn；重复请求在 lease 内重读终态并重放已有事件，不重复执行工具。进程关闭/从未建立流的 pending turn 仍由 `DurableChatReplyScheduler` 恢复，同 skill、工具子集与 canonical reply binding。审批结果逐事件追加，不会被流结束时覆盖。M4 起 body 支持可选 `skill` 字段绑定会话角色（缺省 = 默认 `taste-companion`，未知名返回 422 并附可选清单）：loop 工具集 = `agent_tool_registry.subset(skill.tools)` + `suggest_skill` 元工具，skill 人设叠加在 socratic system prompt 之上；会话中切换 = 下一回合带新 `skill` 值，agent 只能通过 `suggest_skill` 工具调用（`skill` / `reason` 参数随 `tool_call` 事件流出，前端渲染切换卡片）提议切换。`[agent] loop_enabled=false` 时返回 503；旧 `/api/chat` 不受影响，旧 `/api/chat/stream` 自 token streaming 起同样支持真流式（`SocraticDialogue.respond_stream()` 逐 token 下发 `content` 事件，替换原切片假流式；但生产装配的 legacy dialogue 带 SOURCE_TOOLS，工具回合按设计保持一次性工具流，最终回复作为单个 `content` 事件下发——逐 token 效果仅在无工具配置如 CLI `chat` 下可见）。事件协议详见 [agent 模块](agent.md)。**SSE 心跳**（本端点与旧 `/api/chat/stream` 共用 `_sse_heartbeat_wrap`）：相邻事件静默超过 10 秒（`_SSE_HEARTBEAT_INTERVAL_SECONDS`，含首个字节前的 LLM 首跳）时服务端插入一行 SSE 注释 `: ping`——防止代理缓冲 / NAT idle / 网络切换把连接静默掐死，并喂活三端前端的 60s 读看门狗；心跳推进在 shielded task 中进行，超时不会取消在飞的 LLM 调用。注释行按 SSE 规范被三端解析器跳过。 |
| 流式保活与完成回放 | ✅ | `: ping` 是保活注释，不写入业务事件。以相同身份重试已完成的 `turn_id` 时，回放已存事件，无须再次运行对话。独立探针的 `event: ping` 仍是有数据的事件。 |
| 对话内链接摄入（issue #83） | ✅ | 三个聊天端点（`POST /api/chat`、`/api/chat/stream`、`/api/chat/agent/stream`）共用 `ctx.dialogue` 装配的 `LinkIngestor`（`sources/link_ingest.py`，runtime_context 构建，`bilibili_client` + `MemoryManager.propagate_event` 事件 sink）：用户消息含 B站/知乎/小红书等链接时，先展开 b23.tv / xhslink.com 短链，再按平台抓取摘要（B站走 /view API，其余抓 og 元数据），注入当轮 prompt 并把抓取成功的链接记为 `share` 偏好事件；抓取失败降级为纯文本继续，端点协议与响应字段完全不变。 |
| `GET /api/chat/agent/ping` | ✅ | 流式链路活体探针（无状态、不调 LLM）：每秒发一个 `event: ping`（data `{"seq": N}`），共 10 个（`_SSE_PING_EVENT_COUNT` / `_SSE_PING_INTERVAL_SECONDS`）。用户可直接在手机浏览器打开该 URL 验证整条代理链路是否保流式：序号在到达 10 之前停住即说明中间环节在缓冲或断流。 |
| `GET /api/chat/personas` | ✅ | 六种聊天表达风格：`{example_prompt, personas:[{id,title,description,example,default}]}`。与功能 skill 独立，不含内部 prompt 或工具权限。 |
| `GET /api/chat/skills` | ✅ | 列出全部可用 chat skill（内置 4 个 + `data/skills/` 用户自定义）：`{"skills": [{name, title, description, tools, source, builtin, default}]}`；`source` ∈ `builtin` / `custom`，同名用户 skill 覆盖内置。skill 格式与加载语义见 [agent 模块](agent.md)。 |
| `GET /api/chat/contexts/{reply_to_turn_id}` | ✅ | 只读返回 canonical context preview（target、kind/ref/generation、可读 evidence、digest）。不创建 queue job、anchor、event，也不修改 card；三端只持久化 target ID，并用 preview 校验恢复。 |
| `GET /api/chat/turns?session=<label>` | ✅ | `session` 只过滤当前 UI 可见 turn；插件、移动 Web、桌面 Web 的主聊天统一使用 `session=popup` 并读取完整 `chat/hypothesis/confusion` 可见历史，因此三端共享普通消息、确认卡和澄清问题；其它 session 仍可用于隔离集成。不同 UI 仍共享一份认知 history。列表中的每个非终态卡片只 submit `card.reconcile` 到唯一结算队列并返回本次 durable 快照；request task 不直接写 card/object/anchor。 |
| `GET /api/chat/turns/{turn_id}` | ✅ | 返回单个 durable turn。普通 turn 仍为 pending 时只幂等唤醒同一 reply worker，重复轮询不会复制 queued/in-flight/backoff 工作。若读到非终态卡片，只同步 admission `card.reconcile` 并立即返回快照。worker 会为 `applied=1` receipt 补 stable audit、跨 session projection 与 exact-generation 解锚，也会把没有对应 active anchor 的 orphan `discussing` 校正回 `pending`；因此 publication gap 的第一次 GET 可仍见旧态，queue 完成后的下一次 GET 见权威状态。 |
| `POST /api/chat/sessions` | ✅ | 创建多会话对话（M5）。body `{"session_id?", "title?", "metadata?}`：`session_id` 缺省自动生成 `chat-<uuid>`；`title` 可留空，首条 chat 消息后服务端异步自动生成（见下）；`metadata` 是 additive JSON bag，`metadata.persona` 可指定已知聊天风格，非法值在创建前返回 422；读回缺省为 natural。同 id 幂等。返回 `ChatSessionOut`。 |
| `GET /api/chat/sessions` | ✅ | 会话列表（M5），按 `last_activity` 倒序（并列时 turn_count 多的在前）。每项带 `title / archived / metadata / turn_count / active_turns`（pending 回复数，即“活跃”指示）/ `last_message_preview`（120 字符截断）/ `last_activity / last_message_at / created_at / updated_at`。`?include_archived=true` 含已归档；`?limit=` 上限 500。 |
| `GET /api/chat/sessions/{session_id}` | ✅ | 会话详情 + turns 分页（M5）：`{"session": ChatSessionOut, "items": [ChatTurnOut], "total, limit, offset}`，`items` 为页内升序展示序；`?scope=` 可按 `chat/hypothesis/...` 过滤。未知 id 404。默认会话（`session_id='default'`）收编全部 `session_id=''` 的 pre-M5 legacy turn，历史全部保留可查。 |
| `PATCH /api/chat/sessions/{session_id}` | ✅ | 改名 / 归档（M5）：body `{"title?": 非空字符串, "archived?": bool, "persona?": 已知风格 ID}`；persona 原子更新 metadata 的单一字段并保留其他键，不重载配置；非法风格在写入前返回 422。空标题 422，归档默认会话 422，未知 id 404。不提供 DELETE——删除即归档。 |
| `POST /api/chat/tasks` | ✅ | 发起 durable 后台任务（M6 任务中心）。body `{"prompt"（必填）, "session_id?", "title?", "skill?"}`：`session_id` 缺省为默认会话（显式未知 id 404），是完成后汇总消息的回写目标；`skill` 可选绑定角色（未知名 422 并附可选清单），其白名单与只读上限求交。任务立即以 `pending` 落库并在 `BackgroundTaskRegistry` 登记的后台 asyncio task 里运行**只读** AgentLoop（`filter_by_permission("read")` + `propose_suggestion` 元工具，跳数预算 `[agent] task_max_steps`）；写动作只产出结构化建议清单。`[agent] loop_enabled=false` 时 503。返回 `AgentTaskOut`（此时通常 pending/running，`steps` 为空）。 |
| `GET /api/chat/tasks` | ✅ | 任务列表（M6），`created_at` 倒序 + 分页：`?status=`（pending/running/completed/failed/cancelled/interrupted，非法值 422）、`?session_id=`、`?limit=`（≤200）/`?offset=`，返回 `{"items": [AgentTaskOut], "total, limit, offset}`；列表项**不含** `steps` 执行记录。 |
| `GET /api/chat/tasks/{task_id}` | ✅ | 任务详情（M6），`AgentTaskOut` 含完整 `steps` 执行记录（AgentEvent 形状 JSON 数组，≤200 条，超限以 `steps_truncated` 标记收尾）与 `suggestions` 建议清单（`{action, summary, payload}`）。未知 id 404。 |
| `POST /api/chat/tasks/{task_id}/cancel` | ✅ | 取消在途任务（M6）：CAS 落 `cancelled` 终态并取消后台 asyncio task；未知 id 404，已终态 409。取消不写回会话消息；服务重启/热重载中断的任务由服务端标 `interrupted`（不自动恢复）。 |
| `GET /api/chat/pending-confirmations` | ✅ | 读取前在 settlement worker 空闲时扫描 orphan claim：只有 `clarifying` claim 已超过 30 秒创建安全窗、ask-turn identity 未变化、且 durable turn 仍不存在时才释放；worker 正忙时跳过该次修复并直接返回 durable 快照，避免只读 UI 被长 LLM job 卡住，下一次空闲读取/open 会继续修复。随后返回 `{"count":N,"items":[...]}`；只列未结算的高优先级对象且最多 10 条（窗口内积压在 `total` 字段返回）：未验证假设 `confidence>=0.60`、active 疑惑 `interpretation_confidence>=0.50`。**（issue #352）** 待聊是「可操作收件箱」而非归档：`user_verdict` 非空的假设不再进入候选（结算收据按标题 hash8 存，标题改写后收据对不上，只有判词能持久阻止已裁决假设回列表）；最后活跃时间超过 `_PENDING_CONFIRMATION_MAX_AGE_DAYS`（30 天，与 72h ask 冷却 × 10 个可见槽位同源校准）的假设同样不再进入列表与 `total`。最后活跃时间 = `InsightHypothesis.last_seen_at`（洞察合并时刷新）或回落的 `created_at`，排序与窗口共用该时间戳；不删除数据，超龄假设仍参与画像/洞察视图。因此 `total` 是**窗口内**去重后候选数，不再是全量历史积压。已 defer 的假设在 `deferred_until` 到期前不进入该列表，到期后自动恢复；用户主动 open 仍按“手动绕过冷却”处理。无活跃澄清时疑惑固定预留 1 席；已有全局 `clarifying` 时只保留该持有者，隐藏必然无法 claim 的其它 open 疑惑。UI 传 `?session=popup|webui` 后，若该持有者已在本 session 有 turn，则不重复显示；同一 session 已打开/未结算的假设同样不再重复进入待聊列表，其它 session 仍可打开同一 ref 并获得本地 turn。列表会按标题归一化相似度折叠近似重复的待聊，只保留最高置信度副本。`?count_only=1` 保留轻量只读响应 `{"count":N,"total":T}`，其中 `count` 是本次返回列表长度、`total` 是窗口内去重后的候选数，供兼容客户端/诊断使用；当前 service worker 明确不调用它，工具栏角标只表达后端不可达或未初始化，待聊数字只在 popup、移动 Web 与桌面 Web 的对话入口显示。`openbiliclaw questions` 读取完整响应且不复制筛选规则。用户主动列表不套用系统冷却。 |
| `POST /api/chat/pending-confirmations/{ref}/open` | ✅ | body 为 `{"session":"popup|webui|..."}`。若唯一 settlement worker 正在处理长 LLM job 或处于原子交接，端点在任何 claim/turn 写入前返回 `503 detail.code="dialogue_busy"` 与 `Retry-After: 2`；popup、移动 Web 与桌面 Web 共享 helper，最长按安全热重载窗口自动重试并显示等待态。空闲后，假设生成 completed card；疑惑通过 required `confusion.open.sync` 进入 `clarifying`，再由 required `anchor.establish` 以 `pending_open` 建锚，不使用会超时后继续执行的 1 秒 fast path，因此不会留下“claim 已完成、turn 未创建”的半截状态。相同 `(ref,session)` 原子复用，跨 session 各自产 turn；API 不在 request task 执行 protected mutation。 |
| `GET /api/chat/approvals` | ✅ | M7 L2 审批门：列出 hard_write 待批准动作（`?status=pending|approved|executing|rejected|executed|failed|expired` 过滤，非法 status 422，`?limit=` 默认 50，按创建时间倒序）。返回 `{"count", "items":[ApprovalRecord]}`：每条含 `approval_id` / `tool_name` / `arguments` / `summary`（做什么）/ `reason`（为什么）/ `impact`（影响说明）/ `session` / `session_id` / `turn_id` / `status` / 时间戳 / `result` / `error`。存储为 `{data_dir}/chat_approvals.json`（免迁移）；审批未接线时 503。前端轮询本端点跟踪执行进展：`executing` = 后台执行中（建议显示「执行中」），`executed`/`failed` 为终态（结果分别在 `result` / `error`）。 |
| `POST /api/chat/approvals/{approval_id}/approve` | ✅ | 批准一项待批准动作并**异步执行**：状态机 `pending→approved→executing→executed / failed`。端点只做快速状态迁移并立即返回（**不在请求内执行工具**——update_config 等会触发热重载排空，可能耗时数分钟），真实 dispatch 由 `BackgroundTaskRegistry` 登记的后台任务（`chat_approval_execute`，热重载 `cancel_all` 豁免）完成：用登记时的原 arguments 对 `ctx.agent_tool_registry` 二次 dispatch 真写入，完成后迁移终态、写审计台账（`profile_update_ledger`，`write_point=agent.approval.<tool>`、`gate_verdict=approved`）并往来源 turn 的 `payload.agent_events` 追加 `approval_result` 事件。首次响应 `{"approval"(status=executing), "executed": false, "queued": true, "already_queued": false, "ok": null, "result": ""}`；执行中重复 approve 返回 `already_queued=true`（不重复入队）；已到终态的记录返回 `{"already_executed": true, "queued": false, "ok", "result"}`（幂等，不重执行）。rejected/expired 409，未知 id 404，工具未接线 503。**前端迁移**：approve 响应不再携带执行结果，需轮询 `GET /api/chat/approvals` 直到 `executed`/`failed`；进程崩溃会把 `executing` 恢复为 `approved`，重新 approve 即重试。 |
| `POST /api/chat/approvals/{approval_id}/reject` | ✅ | 拒绝一项待批准动作（body 可带 `{"reason": "..."}`，可空）：`pending→rejected`，动作永不执行；写审计台账（`gate_verdict=rejected`）并追加 `approval_result` 回放事件。重复 reject 幂等返回现状且不重复写审计；已 approved/executing/executed/failed 的记录 409，未知 id 404。 |
| `POST /api/chat/cards/{turn_id}/action` | ✅ | body 为 `{"action":"confirm|reject|discuss|defer"}`。四动作分别 submit `settle.hypothesis`、`card.discuss`、`card.defer` 到唯一队列；confirm/reject 与锚定 `support/contradict/revise/answer`、普通 chat settles、legacy endpoint 共用 immutable ref winner。discuss 在 worker 内 `pending→discussing→建锚`，建锚失败立即补偿回 pending；defer 只对 pending/discussing 卡在 worker 内更新卡片/冷却，若卡由 pending-open 建锚但仍保持 `pending`，会按 origin turn 精确释放同代锚，若卡已 confirmed/rejected 则返回权威终态的 `already_settled` 且不写 cooldown。HTTP 最多等本地 job 1 秒，完成保持同步 `200`，队头阻塞返回 `202 processing` 且不会取消已入队 job。 |
| `POST /api/insights/feedback` | deprecated | 保留旧客户端响应结构和 `Deprecation: true`，内部通过共同 façade submit 同一队列，台账 `source="legacy_endpoint"`；1 秒内未完成时同样返回 HTTP `202`，不新增 legacy 专用 executor。**锚冲突返回 `409`**：当另一张卡片持有对话锚时结算会被拒绝（`outcome=stale_anchor` / `anchor_dependency_failed`），此时 `card_settlements` 与台账都没有写入，端点返回 `409` 并在 detail 里说明原因，`Deprecation` / `Link` 头仍然保留。旧行为把这种拒绝包装成 `200 {"ok":true,"matched":false}`，老客户端会误以为确认成功。 |

### 卡片 action 返回

- `outcome="applied"`：本次已由 worker 完成 event/object/derived/rebuild marker 并发布 `applied=1`。
- `outcome="already_settled"`：已存在 `applied=1` 的对象结算；返回既有 verdict 并刷新本卡片投影。
- HTTP `202` + `outcome="processing"`：本地 1 秒等待预算耗尽；入队 completion 被 shield、继续在唯一 worker 执行，不会把 `applied=0` 伪装成终态。
- `outcome="discussing"` / `"deferred"`：分别表示活锚已建立 / 当前卡片已延期。
- `state="revised"`（终态，文案「已按你的修正记下」）：修正式结算——原假设被替换、派生假设已写入。它**不是** `rejected`；把 revise 投影成否定会让刚说完「我认可修正版」的用户看到「已标记不准」。
- `outcome="stale_anchor"` / `"anchor_dependency_failed"`（`state="stale"`）：对话锚被另一张卡片占用，本次结算被拒绝，`card_settlements` 与台账均无写入。前端共享 helper 把这两个 outcome 归入 `retryable_error`：乐观态回滚到操作前的真实状态，提示用户先结束当前正在聊的那条再重试——**不得**回落到乐观终态，否则卡片会显示「已确认」而后端什么都没记。

待聊确认列表按当前完整标题 tuple 缓存去重后的保留索引；缓存不保存卡片内容，状态字段每次请求重新投影。相似度比较先用 SequenceMatcher 安全上界跳过不可能达阈值的比较，保留既有阈值和结果；已展示的 confirmation refs 按请求批量读取，避免逐候选打开数据库连接。

## 一致性边界

所有生产 `dialogue.respond()` 入口（durable reply、惊喜 chat、legacy `/api/chat`、兴趣探针 chat、避雷探针 chat）共享 app-owned `DialogueExecutionCoordinator`，同一时刻最多一个 active execution。调用方拿到 lease 后才解析当前 `ctx.dialogue` 与对应 Soul speculator，并把回复后的认知、事件与状态副作用一并留在 lease 内。配置热重载先暂停 admission、排空 active execution，才发布新 runtime；等待中的请求恢复后解析新 owner。25 分钟内不能排空时不调用 rebuild，恢复旧 lane 并回滚配置。guided init 的 `resume_execution_lanes=false` 只控制 event lane，不会把独立 chat lane 留在 paused。交互式 agent 流（`/api/chat/agent/stream`）的 lease 准入带 30 秒上限：热重载或前一个回复占用通道时不再无限挂起；超时向客户端发 `error` 事件，文案按 paused/active 区分“正在重载配置”与“对话通道正忙”，durable turn 保持 pending 并由兜底 worker 在 lane 恢复后重跑 agent loop 完成；durable worker 与 legacy 路径仍使用无限等待（自带退避重试）。

新 agent chat turn 创建时由服务端冻结 `payload.agent_persona`，客户端提交该保留键返回 422；
会话随后改风格不改变该回合，SSE 与 durable worker 均使用冻结值，旧 turn 缺省 natural。

agent stream 以已存 turn 的 message/session/skill 为权威：未知 `turn_id` 返回 404，冲突消息、显式会话或 skill 返回 409，省略 skill 时沿用持久化绑定。创建 streaming turn 时即拒绝未知 skill。交互与恢复路径都传递 canonical `DialogueTurnBinding`，完成 CAS 和 scope 对应的学习/探针副作用留在同一 lease 内。

durable reply 的可见终态使用 `WHERE status='pending'` compare-and-swap：模型调用在进程崩溃窗口可能至少一次，但 completed/failed 只发布一次。`/api/runtime-status` 以 SQLite 的真实 pending 数暴露 `chat_reply_depth`，另有 `chat_reply_active/last_error/processed`；即使 runtime controller 降级不可用也保留 event/chat scheduler 状态，且字段不含用户消息或回复内容。

`event_lane_depth` 只表示调度器当前是否有 dirty wake（`0/1`），不是 SQLite event backlog，也不是两个 durable cursor 之后的待处理行数。真实恢复依据是 `events` 表与 `pipeline_state.json` 中各 consumer checkpoint；`event_lane_active/last_error/processed` 只描述 app-owned owner pass。

所有声明的对话结算入口只进入一个 `DialogueSettlementQueue`、一个 actual worker。confirm/reject 的顺序固定为：`INSERT OR IGNORE` 固化 immutable winner → event identity 与 event 同事务 → object → derived → rebuild marker + stable audit → `applied=1` → 跨 session projection → exact-generation 解锚。卡片 action、legacy endpoint、锚关系与无锚 chat 的 speculation/insight/confusion settles 共用这条 ref 路径；只有 `applied=1` 可生成终态投影。protected façade 校验 actual worker Task + lifecycle nonce；worker 内嵌套 settle 由该 task 直接 `_apply_*`，不会 submit/inline dispatcher。API request、active child 与跨 job detached child 均不能写或冒充队外 producer。

`card_settlements` 不再保存 claim/lease/token/`seg_*`，也没有文件锁、takeover 或恢复 scanner。rebuild marker 仍使用同目录临时文件 `flush+fsync` 后原子替换；写盘失败会使 job 失败且 receipt 保持 `applied=0`，不会提前投影卡片。后续同 ref 显式重试采用原 winner，幂等 effect 补齐缺口。

对话内结算（锚归属 `support/contradict/revise/answer`）落库在**回复完成之后**——worker 还要跑归属判断和队列 job。因此桌面 Web 在回复完成后继续按 1/2/5/5/5/5/5 秒重读对话，直到卡片进入终态或用完 ~30 秒预算（与卡片 action 的 `CARD_ACTION_POLL_DEADLINE_MS` 同量级）；只在屏幕上确有未结算卡片时才轮询。少了这步，用户说完「我认可修正版」后卡片会一直停在「正在聊这条」直到手动刷新——真机浏览器 E2E 实测 8 秒预算会漏掉。

队列本身是进程内、非 durable 的：若进程在 `202` 后重启，尚未执行的 job 可以丢失，但 durable card/receipt 不会伪终态。popup、移动 Web 与桌面 Web 对 `202 processing` 按 `1s/2s/5s`（之后保持 5s）读取 `GET /api/chat/turns/{turn_id}`，总截止 30 秒；终态立即停止，超时、读取持续失败或页面 abort 显示本地 `retryable_error`，允许刷新或重试 action。三端的 active insights/认知更新区保持只读；CLI/OpenClaw 也不消费该 HTTP action 契约。

系统抛出的两个 gate 必须同时满足：距上次全局抛出至少 12 小时，且同 ref 的 `last_asked_at` / `deferred_until` 已超过 72 小时；两者持久化在 `memory/dialogue_confirmation_state.json`。用户主动 open 明确绕过这两个时间 gate，但疑惑仍受数据库 `clarifying <= 1` 约束。附着 turn 与用户 turn 同秒时，以 `(created_at,rowid)` 保证卡/问题在前；空消息校验与既有 `turn_id` 幂等检查均发生在附着前。

## 客户端入口约束（Wave D）

popup、移动 Web 与桌面 Web 只有 durable 对话中的假设卡片保留 confirm/reject/discuss/defer 主动动作，并共享上述按需轮询 helper；同步 `200` 不启动额外轮询。三端画像/认知更新区均只读。`openbiliclaw questions` 也只发 GET 并展示列表。`POST /api/insights/feedback` 仍为旧客户端保留并转发共同队列，但新客户端不再调用它；因此“对话是唯一主动 UI 确认入口”与 legacy 兼容同时成立。

带 `turn_id` 的 `POST /api/chat/agent/stream` 与 durable worker 在同一执行 lease
内复查终态并完成落库。客户端 GET 轮询触发 worker 与 SSE 同时到达时，只执行
一轮模型和工具；等待者及完成后的重试回放已存 `agent_events`（包括审批结局）和
`done`，失败回合回放 `error`。没有 `turn_id` 的临时对话仍是每次独立执行。
批准/拒绝可以先于最终回复完成；保存整轮事件时会保留并去重此前落库的
`approval_result`，使完成后的历史与重连保持执行结局。

失败结算也在同一 lease 内完成，避免排队 worker 在失败尚未落盘时重复启动工具。
首个模型输出或工具事件会持久标记已开始；中断后的恢复只报告失败，不重放这轮执行。
只有无输出、无工具动作的免费实例瞬时错误允许最多两次持久重试，重试判定与失败写入
只执行一次；已取得 lease 的失败和尚未准入的等待超时分别处理。

## Runtime stream 保活与重连

`GET ws://.../api/runtime-stream` 在 20 秒没有业务事件时发送 `{"type":"runtime.heartbeat","sent_at":"..."}`。心跳与普通事件共用唯一 writer，避免并发 `send_json`；鉴权撤销仍在每次发送前和 15 秒 watchdog 中 fail closed。桌面 Web 收到心跳即确认“实时连接正常”，异常 close 则显示“实时流重连中”、记录 close code/reason，并按 3 秒节奏重连；页面进入后台时仍按 visibility 生命周期主动关闭，不把该主动关闭显示成后端离线。

`dy_task_available` 等 task-available 帧用于唤醒浏览器扩展 dispatcher，不是用户活动。桌面 Web 会在运行时状态投影之前丢弃 `dy_task_available`，避免把原始 wire type 显示成首页“现在在忙”；扩展仍照常消费该事件并立即轮询任务。

## 推荐库存响应与多进程同步（2026-09-07）

调度快照中的 `evaluated_waiting_total` 优先使用 `evaluated_in_date_range`。旧存储未报告时才读取 `evaluated`，避免因暂不合格的评分反复调度写请求。

| 已实现能力 | 接口 |
| --- | --- |
| 卡片与库存一起返回 | `POST /api/recommendations/reshuffle`、`POST /api/recommendations/append` 在已有字段旁新增可空 `pool_status`；库存读取失败为 null，旧客户端可忽略该字段。 |
| 库存读取版本 | `GET /api/recommendations/platform-availability` 新增 `pool_status_version`，和 mutation / `refresh.pool_updated` 共用读取开始时的 Unix 毫秒版本。 |
| 跨进程广播 | socket 代理把成功响应库存桥接到主 API 的事件总线，补货变动由单个 app-owned 观察任务同步。 |
| 本地换批与追加 | 有效的 HTTP 库存快照原样发到 `refresh.pool_updated`，总量、来源和版本来自同一次读取。引擎提交和后续补货仍可产生独立通知。通知失败不撤销已提交的卡片，旧存储读取不到库存时保留空值和后台刷新。 |

`pool_status` 示例：`{"pool_available_count":26,"platform_available_counts":{"bilibili":20,"github":6},"pool_status_version":1788750000000}`。两个数量来自同一 canonical 查询；平台没有键即为零。客户端必须保留现有列表和最后一次成功库存，拒绝低版本响应覆盖。失败请求不会返回假推荐 ID 0。手机 Web 读完整 JSON 正文后才清理计时器，换批 / 追加均有 12 秒前端截止时间；失败保留卡片并恢复操作入口。

### 推荐接口反代的入口上下文（2026-09-14）

推荐进程运行同一套认证中间件，因此反代必须让它看到与入口一致的请求上下文，否则 CSRF 同源判定会失败。

传输选择由父进程 `ensure_recommendation_transport_env()` 统一决定并经环境变量共享给反代与子进程：`OPENBILICLAW_RECOMMENDATION_PORT` 存在走 loopback TCP，否则走 `OPENBILICLAW_RECOMMENDATION_SOCK` 的 Unix socket；POSIX 下 socket 路径字节长度达到 `sun_path` 上限（104 字节含 NUL）时父进程自动改选 TCP 并记 WARNING，反代因此始终与子进程同一传输，不会出现一边 Unix 一边 TCP。TCP 端口由父进程从基准值起递增探测（有界 21 个候选）后写回 env，反代连接的即是子进程实际 bind 的端口。

| 已实现能力 | 接口 |
| --- | --- |
| 推荐入口鉴权 | 主 API 在转发 `/api/recommendations` 和子路由前鉴权并检查 CSRF。受管理的推荐进程通过 Unix socket 或回环 TCP 核验启动凭据，使用主 API 的即时决定。客户端提供的同名内部头会被替换。公开请求参数与错误码不变。 |
| 代理保留原始 Host | 代理原样转发浏览器的 `Host`，兼容无共享启动凭据的独立推荐服务自行校验 CSRF。 |
| 代理归一化入口 scheme | 转发前用主 API 的 effective 视角（含受信代理与 uvicorn 改写后的 scheme）判定 `Origin`：同源时改写为 `http://<Host>`，与 `tls_proxy` 对内置 TLS 线程的做法一致，使 Caddy 等外部 TLS 终结下 https 页面的写请求也能通过推荐进程的同源校验；跨站或 scheme 不匹配的 Cookie 写请求在主 API 拒绝；允许跨源的 Bearer 请求保留原始 `Origin`。 |
| 代理剥离入口上下文头 | 不再向推荐进程转发 `X-Forwarded-Proto` / `X-Forwarded-Host`：Unix socket 对端没有地址、回环 TCP 对端默认被信任，scheme 与 host 锚点必须由主 API 在上游重建。`X-Forwarded-For` / `X-Real-IP` / `Forwarded` 保持透传 —— `auth_core` 视「loopback 对端 + 存在转发头」为 fail-closed，剥离它们会放宽本机免登录判定。 |

scheme 归一化的前提是入口能算出外部有效 host：反向代理保留原始 `Host`，或终结器列入 `auth.trusted_proxies` 并提供 `X-Forwarded-Host`。nginx 默认会把 `Host` 重写为上游地址（`proxy_set_header Host $proxy_host`）；这类部署需要显式改成 `proxy_set_header Host $host`，否则主 API 自身的 CSRF 同源判定对所有写接口同样不通过，并不只是推荐反代这一跳。

### 惊喜队列的交互隔离（2026-09-08）

已实现：`GET /api/delight/pending-batch` 使用 FastAPI 同步路由在线程池执行动态阈值、候选历史与不喜欢主题的读取，避免手机刷新时旁路请求阻塞主 API 的换批转发。公开参数、队列上限、筛选与 liked/delivered 行处理及响应字段不变；每次仍读取现有数据，不增加陈旧结果缓存。

### 活动动态的交互隔离（2026-09-07）

已实现：`GET /api/activity-feed` 的 runtime、认知和数据库聚合在工作线程完成，异步锁串行进入既有 TTL 缓存，避免并发重复扫描真实候选历史阻塞主 HTTP 事件循环。公开响应结构不变。真实验收见 [报告](../verification/2026-09-07-recommendation-live.md)。

### 对话 Web 来源入口

`POST /api/chat/agent/stream` 在默认口味伙伴与系统管家中暴露只读 `probe_web_source`，返回一个候选、可选策略、最多两个样例与完整 `create_source_arguments`。`create_source(source_type="web", ...)` 继续使用已有 hard-write 审批端点和三端审批卡；只有批准后才经同一 typed compiler 保存到 `/api/sources` 列表。探测与拒绝审批不写 recipe。独立 `/api/sources/web/probe` 的多候选响应契约保持不变。

### Web 来源份额建议

`GET /api/config/source-share-suggestion` 与 `POST /api/config/source-share-suggestion` 都按当前数据库中的 enabled Web recipe 计算有效来源；新增或停用最后一个 Web recipe 后，下一次建议立即变化。POST 仍结合尚未保存的表单来源开关，Web 总开关和有效 recipe 必须同时满足；不把只有全局开关的全新安装计为已有 Web 供给。

### Agent 网页工具与聊天笔记

既有 `/api/chat/skills` 回显新增 search_web/read_webpage 权限；口味伙伴/探寻师还
允许 delete_memory。继续使用 durable turn → Agent SSE → 通用工具事件与审批 API，
不新增另一套聊天端点。delete_memory 由现有 hard_write 审批门拦截，批准时重新
核对 expected_value，期间笔记已变化则执行失败并保留新值。

### 2026-10-02 legacy SSE 重试与恢复

`POST /api/chat/stream` 对 durable turn 在执行 lease 内重新读取状态：已完成/失败只重放；新回复也在 lease 内提交完成，防止 GET 触发的后台恢复与 SSE 重复摄取链接/学习。缺失 turn 或消息、会话等身份冲突提前拒绝。该保证覆盖并发与已完成请求重试，不扩展为任意中途取消的副作用 exactly-once 保证。

服务未就绪等 lease 准入错误仍转换为 SSE 错误说明，未执行的 durable turn 保持 pending，不在未获得执行权时标成 completed。

## TikTok 账号任务结果边界（2026-10-11）

`GET /api/sources/tiktok/next-task` 返回冻结的 bootstrap_profile/scopes/max_items_per_scope/profile_update。`POST task-result` 的成功/partial/degraded 需 viewer_handle（可选 viewer_sec_uid）；后端规范化并散列 observed claim，首次绑定画像账号，跨任务切号返回 409 `tiktok_account_switch_requires_reset`，已 staged 的首份结果不被重试覆盖。`videos` 非数组返回 422；scope 与累计预算在后端限制，超额裁剪的最终结果标记 degraded，后续重试不能洗掉该状态。同一 handle 的可选 secUid 补齐/暂缺不改变 account_key，已知 secUid 冲突仍拒绝。

仅 profile_update、incremental 或当前 init-owned 任务进入画像 ingress；普通 smoke 不写 seen、画像或全局账号绑定。账号身份不冒充上游 verified。协议桥与崩溃恢复测试见 [台账](../platform-source-acceptance.tiktok.md)。


### B 站和 TikTok 凭据同步与运行时刷新

| 已实现功能 | 接口与行为 |
| --- | --- |
| B 站会话 | `POST /api/sources/bilibili/credential` 与旧入口 `POST /api/bilibili/cookie` 共用校验、暂存与写入流程。同一账号更新请求头、CSRF 和缓存，切换账号仍等待旧任务交接。 |
| TikTok 会话 | `POST /api/sources/tiktok/credential` 更新有效客户端和搜索策略。如果环境变量优先生效且凭据未变，继续使用原客户端。 |
| 重试与重启 | `PersistResult.runtime_dirty` 表示本地客户端需要刷新，失败后相同凭据重投也会重试。`login_changed` 和 `account_changed` 决定通知哪些后台进程。仅凭据同步不会递增完整配置版本，响应结构不变。 |


### TikTok 默认账号范围与周期启用（2026-10-13）

`POST /api/init` 的 TikTok 默认范围是喜欢、收藏、关注，观看历史不再是必要输入；`next-task` / `task-result` 协议不变，显式历史任务仍按原契约执行。非空结果沿账号隔离、staged result 与幂等 ingress 进入 generic 画像消费路径，重复回调及下轮重复收藏不会重复写事件。正常 runtime 构建/热重载现在向周期调度器传递 TikTok 来源开关，保持全局和逐源双 opt-in，不新增端点或权限。

### 多语言端点（v0.3.230+）

- `GET /api/i18n/locales`：返回 `default`、`active`（由 `[general].language` 规范化）与
  `locales`（`id` / `native_name` / `english_name` / `html_lang`），供客户端与集成方发现可选语言；
  当前 Web 与插件内置同一份列表以避免首屏多一次请求。
- `GET /i18n/ui/<locale>.json`：静态挂载的客户端 UI 目录（`zh-Hans` / `zh-Hant` / `en`），
  与 Web 页面同源，插件构建时复制同一份文件。
- `PUT /api/config` 的 `language` 接受规范 id 与已知别名（`zh`、`zh-TW`、`en-US`…），
  落盘前规范化；未知值返回 `400 unsupported_language` 并列出支持值。
- `GET /api/config` 的 `language` 始终返回规范 id（`zh-Hans` / `zh-Hant` / `en`）。

## 动态来源预算与安装恢复（2026-10-23）

已实现：草稿的公开 presentation 增加 `max_items/max_pages`，来自真实编译计划，
尚无可执行计划时为 0；启用确认摘要展示该预算。HTTP 草稿输入不增加
`request_limits` 字段，此参数仅由聊天 dispatch 的用户原话约束提供。
`scope_limits` 随草稿和发布工作流持久化，更新／修复继承它。

部署准备的一次调用内会有限恢复下载、幂等系统命令和宿主初始化超时；只有最终失败
才落 `failed`。API 不再排队无限重试，已有 ready/installed 的环境仍跳过启动准备。
安装预算 1200 秒，初始化与连接独立预算 300 秒，未放宽签名、监听归属和握手校验。

托管 Ego 状态约定：`setup_state=ready`、`installed=true` 且 `connection_state=offline` 是环境已准备但宿主因空闲退出，`available=false` 不代表需要重新安装。来源组件显示按需后台启动；外部宿主、失败或未验证状态不适用。


### 普通实例探测与模型切换

| 已实现能力 / 公开 API | 契约 |
| --- | --- |
| `POST /api/config/probe-service` | `llm_instance` 构造以目标 ID 为首项的临时 registry，其他未配置的默认实例不拦截探测；不会用备用结果冒充目标成功。Embedding 与 LLM 独立探测。 |
| `POST /api/config/discover-models` | 免费实例直接返回两个签名目录模型 ID，不请求任意上游 URL。 |
| `PUT /api/config` | 免费实例与向量模型、维度、凭据和地址覆盖在保存前拒绝；切换 Embedding Provider 清除旧凭据和地址，避免跨服务携带。 |
| `RuntimeContext.try_apply_llm_instance_config(new_config)` | 完整比较配置，仅默认实例链及其兼容别名变化时即时应用，实例本身不可编辑；仍经过原保存/修订/回滚锁。PC/插件整表保存附带未修改的 Tailnet 字段也可进入此路径，不等待学习队列。实际网络/凭据修改仍走重建或重启。新请求查普通 registry，独立 worker 通过现有 generation 重启同步。 |

旧 `kind=sponsored` 草稿探针保留兼容用途；新客户端统一使用普通探针。业务不再调用全局 sponsored 拦截器，内部 SDK 设置不覆盖模块路由。

### 免费聊天恢复的 SSE 与持久状态契约

| 已实现能力 / 公开接口 | 行为 |
| --- | --- |
| 免费实例错误链识别 | 流式入口和后台回复 worker 都通过 `find_sponsored_error()` 识别 adapter / registry / service 包装中的实际错误码；仅无输出、无工具动作的瞬时错误允许最多两次持久重试，鉴权/策略等错误立即终止。 |

`POST /api/chat/agent/stream` 对尚未开始的免费请求遇到瞬时故障时返回 `event: error`，附 `retrying: true`；消息保持 `pending`，现有 `GET /api/chat/turns/{turn_id}` 最终返回 completed/failed。后台最多两次附加尝试（SDK内部另有有界重试），失败次数以 `payload.agent_events` 中的 `sponsored_retry` 错误码事件保存，重启不清零。首个delta只保存 `execution_started` 边界，不保存内容片段；语义/工具事件照常保存。已有事件的未完成Agent轮次被显式终止，防止恢复时重复执行写操作。完成消息重连只回放；HTTP订阅断开不取消API持有的执行任务。未知事件可由旧客户端忽略。Key/策略等持久故障直接终止，并沿用设置/消息通知。

四端范围：插件与手机API保留 `agentRetrying` 标记，页面继续轮询而不将消息本地标为failed；桌面已有历史刷新读取权威状态并显示后台重试提示；CLI复用SDK传输重试，不创建HTTP持久消息。[验收与限制](../testing/2026-11-05-sponsored-resilience.md)。


## 免费中继与元信息交付（v0.3.234）

| 已实现能力 | 公共接口与边界 |
| --- | --- |
| api | 设置和连接探测识别配置的 HTTPS 免费中继，准备组件时不再下载本地 Key SDK。独立 `sponsored_relay.create_relay` 暴露 POST `/v1/session`、POST `/v1/task`、GET `/healthz`；它不挂在用户后端，不允许 URL/model/header 覆盖，不读取用户数据库。部署保持 worker loopback + Caddy HTTPS，详见 [部署](../sponsored-relay.md)。 |


### 2026-11-09 免费实例长任务验收补充

`POST /api/config/probe-service` 的 `kind=embedding` 在 provider 为 `siliconflow_free` 时沿用业务向量 180 秒预算，覆盖本地 RPM 窗口等待；Ollama 主动探测仍为 45 秒，其他远端主动探测及后台 health 的 15 秒边界不变。PC / 插件探测客户端给 Embedding 190 秒，首次设置已有 190 秒。忙碌/超时仍返回 `EMBEDDING_BUSY`、`retryable=true`，没有把失败当成功。

`RuntimeContext.try_apply_llm_instance_config()` 在比较完整配置时规范等价语言标签（例如 `zh` / `zh-Hans`），避免 PC 整表保存仅切换默认链却误入后台学习排空。真实语言、端点、模块路由及向量空间变化仍不走该快捷路径；在途调用保留旧 adapter，新调用使用新链。实测与限制见[完整流程验收](../testing/2026-11-08-free-full-e2e.md)。


### B 站清单对账（#144）

`POST /api/bilibili/library/catalog` 取当前账号目录和上次快照，`POST /api/bilibili/library/refresh` 按选择刷新。两个变更入口用短期账号版本、选定清单键、确切 BV、方向、明确确认，并复核调用的是同源 OpenBiliClaw 客户端。

- `POST /api/bilibili/library/membership`：手动设置单条目的本地或站内存在状态。
- `POST /api/bilibili/library/reconcile`：手动确认最多 8 条明确的单向添加，不接受批量删除。
- `accepted` 只表示站内接收操作，不代表快照已经更新。部分、未知和账号切换结果停止剩余操作，不会自动重试。若不能安全核对缺项则不新增。

详见 [B 站接入层文档](bilibili.md#b-站清单双向同步144)。
