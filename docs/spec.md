# OpenBiliClaw — 项目规格说明书 (SPEC) v0.3

> *你的跨平台 AI 内容朋友，比你更懂你想看什么* 🎯

---

## 1. 项目定位

OpenBiliClaw 是一个**本地优先、开源的跨平台个性化内容发现 AI Agent**。它像一个深度了解你的朋友或专属内容编辑——不仅知道你喜欢看什么，更理解你**为什么**喜欢，你**是一个什么样的人**，然后主动去 B 站、小红书、抖音、YouTube、TikTok、X、知乎、Reddit、Linux.do、Bangumi、V2EX、微博、GitHub、Instagram 和自定义网站发现流程（兼容公开 Web recipe） 等来源帮你发现那些你会喜欢但自己找不到的内容。

**核心理念**：
- 不是冷冰冰的推荐算法，而是一个**有温度的 AI 朋友**
- 不是被动过滤推荐流，而是**主动探索发现**
- 不是浅层兴趣匹配，而是**深层理解人格与需求**

### 与单平台官方推荐的区别

| 维度 | 单平台官方推荐 | OpenBiliClaw |
|------|------------|--------------|
| 推荐逻辑 | 协同过滤 + 热度，容易信息茧房 | LLM 深层理解 + 探索式发现 |
| 用户理解 | 隐式标签，用户不可见 | 深度人格画像，像朋友一样理解你 |
| 控制权 | 用户只能点"不感兴趣" | 对话式调整 + 主动"教"Agent |
| 发现方式 | 基于已有行为推荐相似内容 | 主动搜索、跨领域探索、挖掘潜在兴趣 |
| 推荐语气 | 算法式、无温度 | 朋友式、有人味、有洞察 |

---

## 2. 核心功能模块

### 2.1 🧠 用户灵魂引擎 (User Soul Engine)

**目标**：从"他做了什么"到"他为什么这样"到"他是一个什么样的人"——建立有深度和温度的用户理解。

#### 2.1.1 行为数据采集

**浏览器插件（核心采集入口）**：
- 通过统一 `PlatformAdapter` 捕捉 B 站 / 小红书 / 抖音 / YouTube / X / 知乎 / Linux.do 普通页面的交互行为；Reddit 初始化 saved/upvoted/subscribed 信号复用插件登录态任务桥，日常 discovery 默认使用 rdt-cli 登录态命令后端，不可用时 fallback 到插件任务。Linux.do 的隔离任务 tab 只运行同源只读 executor、不会启动普通 collector：公开 discovery 支持 search/hot/feed/creator/related，个人 bootstrap 支持 bookmarks/likes/read_history。其余行为链覆盖点击、滚动、停留、评论、点赞、收藏、分享、关注、搜索，以及 B 站特有投币；click 在 capture 阶段记录，scroll 同时覆盖页面和内部 feed / modal 滚动容器
- 微博公开 discovery 由后端匿名 visitor 完成；插件只在显式 guided init 时申请微博 host permission，使用隔离同源任务页只读导入收藏、关注和 mentions。后端不接收 Cookie，不做普通行为采集、站内写回或 native-save；个人 bootstrap 当前为 init-only
- Instagram 普通页面不启动被动行为采集。公开 topic/creator discovery 与显式 guided init 的 liked/saved/following 导入都在隔离任务 tab 中执行；`sessionid` 只上报存在性，current-account 数字 ID 才是账号分区证据。登录墙、challenge、HTML、429 与 partial 不得伪装成空结果；不执行 Instagram Search 或任何站内写入。
- GitHub 由后端调用官方 REST API：匿名即可发现公开 repository，可选 PAT 只增强限额并支持账号核验；公开用户名的 starred repositories 仅在 init/on-demand 映射为 `favorite`。GitHub 不增加浏览器权限、content script、Cookie/任务桥、媒体处理、native-save 或站内写入
- 记录行为发生时的**完整上下文**：对应的 DOM 页面快照、当前浏览路径、时间戳、平台来源与内容 ID；后端把来源平台、稳定内容 ID 和来源置信度写入 durable event ledger，旧事件无法确认时保留未知，不凭标题或任务名猜测
- 捕捉用户的**微行为**：鼠标悬停、视频进度条跳转、视频暂停 / 继续、页面导航等
- 采集用户亲手写的**评论 / 弹幕正文**（最强的兴趣表达之一）：X 回复正文与 B 站评论 / 弹幕正文均经 MAIN-world 网络 tap 在**提交成功后**采集（业务码校验），双端截断 200 字符 + 剥离控制字符后进入 `metadata.comment_text`（弹幕 `comment_kind="danmaku"`）
- **小红书赞 / 收藏强信号**由 MAIN-world `xhs-action-tap`（`obc-xhs-action`，与 token sniffer 隔离）在网络层认定：like/dislike/collect/uncollect 写端点业务成功才发，替代此前「按钮文案匹配、图标按钮漏采」的 DOM 路径；xhs adapter 声明 `tapAuthoritativeActions:{like,favorite,retraction}`，kernel 抑制对应 DOM 发射，事件 URL 与后端 note 键型互通以支持赞→撤销折价
- 记录用户的**主动反馈**：`dislike` 类动作统一规范成 `feedback` 事件，避免各平台负反馈语义分叉
- 插件 side panel 与桌面 / 移动 Web 使用同一 platform-neutral 保存契约：卡片先本地保存，保存页显式同步并轮询逐项任务；默认关闭自动同步，首次开启提示将修改对应平台账号；本地删除不删除平台记录
- 插件 side panel 与桌面 / 移动 Web 使用同一 30 天内容历史契约：recommendation-owned click、推荐展示和本地保存移除快照分别投影为「主动点开过 / 出现过但没点开 / 最近移除」，按 canonical identity 去重分页；保存移除项可恢复，封面不做整页预热，只按视口懒加载走现有图片代理缓存
- 本机调试可通过 `/api/extension/e2e/run` 驱动已安装插件在抖音 / 小红书 / X 真实页面执行白名单 DOM 操作，再由后端校验 `/api/events` 是否自然入库；runner 会把复用 tab 归位到平台入口并在回传结果前 flush 捕捉 buffer，该链路不伪造行为事件，用于验证捕捉层本身。`/api/events` 的每个 `event_id`、`/api/feedback` 与 `/api/recommendation-click` 的 `request_id` 都是 trim 后 1–400 字符的必填稳定键；缺失、空白或超长由请求模型在任何 event/projection 写入前返回 422。同一动作重试必须复用，服务端不补随机键。`/api/events` 在画像明确未初始化时会拒收普通行为事件，首轮画像信号只由 guided init 来源任务拉取；初始化后所有 accepted event 都先经统一 ingress commit，HTTP 只 wake、不等待 pipeline / LLM。app-owned `EventProcessingScheduler` 让 `profile_events` generic consumer 与 `content_feedback` consumer 按各自 durable cursor 扫描显式 owner，以 event row ID 生成稳定 signal，并用 `checkpointed_enqueue_batch()` 在同一个 `pipeline_state.json` snapshot 中原子发布 buffer+cursor，再由 owner 调 `tick_if_buffered()`；独立周期画像维护才调用完整 `tick()`。首次 app startup 只 await owner fence、本地 durable 准备与 scheduler admission，真正 scan/checkpoint/consume 在 scheduler-owned background task 中继续；provider 401、pending buffer LLM 或永不返回调用不能延迟 listener/health。shutdown 取消并 gather；热重载仍同步 pause/drain/recover/rebind，不缩短 owner pass 或破坏 cursor/buffer。5 秒 safety scan 继续覆盖丢 wake。retraction 投影在 generic cursor 前完成，hypothesis/import feedback 由其它 owner 处理或只越过 feedback cursor。两个 owner 首次接管都先按最大 event row id 发布 cutover fence，旧 direct-ingest 行不重学。`feedback_state.json` 只作迁移 provenance/兼容镜像，不是 owner 权威。`pending_signal_events` 仍只是 search / related_chain refresh 的触发水位，不是画像待处理数。`/api/feedback` 另明确采用 event-first 两次 commit：durable event 后才单独更新 recommendation projection，第二步失败由同 `request_id` duplicate retry 校验并补投影，不宣称跨表原子；相同 ID 的不同 payload 维持 409。

- 上述三个公开事件 ID 字段采用严格 JSON string 校验，不把数字、布尔或其它 JSON 类型自动转成
  字符串；这类非字符串输入与缺失、空白、超长输入一样在 route 前 422 且零写入。

**B 站数据接口**：
- 通过 B 站 API 获取结构化数据（历史记录、收藏夹、关注列表等）
- 作为浏览器插件采集的补充和验证

**Linux.do 只读扩展任务源**：

```mermaid
flowchart LR
    H[backend producer / init] --> Q[(linuxdo_tasks)]
    Q --> E[authenticated extension dispatcher]
    E --> T[isolated real linux.do tab]
    T --> G[same-origin GET only]
    G --> N[normalized topics / counts<br/>or structured error]
    N --> R[/api/sources/linuxdo/task-result]
    R --> P[events or pending-eval candidates]
```

- 上游网络请求必须全部使用 GET；不得发帖、点赞、收藏、关注、编辑或执行任何状态变更。
- 五个 discovery mode 固定为 `search / hot / feed / creator / related`；三个 bootstrap scope 固定为 `linuxdo_bookmarks / linuxdo_likes / linuxdo_read_history`，分别映射 `favorite / like / view`。
- 公开 discovery 的登录为 optional；个人 bootstrap 必须由 `GET /session/current.json` 正面确认 `current_user.username`。`_t` 只能作为“可能已登录”的布尔提示，其值不得上传。
- 扩展只回传白名单归一化字段与结构化错误；Cookie、CSRF 数据、原始 JSON/HTML、挑战页正文都不得离开浏览器。canonical 内容身份为 `content_id="topic:<topic_id>"`，`content_type="post"`。
- Linux.do executor 必须在扩展自己创建并持有的任务 tab 中隔离运行。生产 payload 的单请求超时默认且最多 30 秒；discovery 默认且最多 5 页，bootstrap 按每页 20 条和 limit 自动扩页（300 条为 15 页）且最多 15 页，输入列表最多 5 个、每分支最多 300 项、单响应最多 2 MiB。content executor 的 120 秒 / 50 页 / 20 输入 cap 只作第二层绝对防御，dispatcher 不允许合法后端任务触达。任务完成后只关闭自己的 tab。pending 领取等待约 3 分钟；`in_progress` 按任务形状最长约 29 分钟，再留 30 秒结果余量，后端 claim lease 约 35 分钟，共享 dispatcher mutex stale 窗口约 36 分钟。dispatcher 对已领取的非法 payload 必须立即回传失败；执行前必须把 task/tab/deadline 写入 session storage，MV3 重启必须先恢复 runner 再 polling，使存活 task tab 可继续回传而无需重跑站点请求。
- Linux.do bootstrap 的部分 scope 失败必须返回 `degraded`，保留已成功 scope 的事件与有界 `scope_errors`；discovery 分页或多输入中途失败也必须保留已得 topic 并返回 `degraded/input_errors`，让 producer 以部分完成入候选管线；零有效 item 的失败才返回 `failed`。bootstrap 的 `failed/degraded` 都不得进入默认 6 小时近期任务复用。
- guided init Stage-1 基础预算保持 30 分钟；使用默认预算时，Linux.do-only 至少给 32.5 分钟，Linux.do 与至少一个其它来源并选时给 62.5 分钟。显式 `collection_timeout_seconds` override 必须原样生效，不得静默扩容。
- `https://linux.do/*` host permission 只用于普通页面的统一行为 adapter，以及扩展创建的真实站点 task tab 中上述同源 GET；公开 discovery 不要求登录，个人 bootstrap 才复用登录会话。自动化任务协议、分页、cap、错误与隔离测试是合入门槛；真实已登录账号 E2E 当前尚未完成，发布前必须补做并记录结果。

#### 2.1.2 多层网状记忆架构 (Memory Architecture)

> 参考 MemGPT/Letta 的分层记忆设计和认知心理学模型，打造专为"理解一个人"设计的记忆系统。

**核心设计理念**：不是简单的数据存储，而是一个**活的、不断生长和自我修正的理解网络**。每一层之间有网状关联，上层理解会指导下层数据的解读，下层新数据会修正上层理解。

```
┌─────────────────────────────────────────────────────────────┐
│                   🌟 灵魂层 (Soul Layer)                     │
│  "他是一个什么样的人"                                         │
│  人格特质 · 核心价值观 · 深层需求 · 生活状态                     │
│  ↕ 双向修正                                                 │
├─────────────────────────────────────────────────────────────┤
│              💡 洞察层 (Insight Layer)                        │
│  "为什么他会这样"                                             │
│  动机分析 · 心理需求推断 · 潜在兴趣假设 · 行为模式归因            │
│  ↕ 双向修正                                                 │
├─────────────────────────────────────────────────────────────┤
│              📅 觉察层 (Awareness Layer)                      │
│  "每天他在发生什么变化"                                        │
│  每日观察笔记 · 兴趣趋势 · 情绪状态推测 · 阶段性总结             │
│  ↕ 双向修正                                                 │
├─────────────────────────────────────────────────────────────┤
│              📊 偏好层 (Preference Layer)                     │
│  "他喜欢什么/不喜欢什么"                                      │
│  兴趣标签(带权重+时间衰减) · 风格偏好 · 情境模式 · 探索倾向      │
│  ↕ 数据提取                                                 │
├─────────────────────────────────────────────────────────────┤
│              📝 事件层 (Event Layer)                          │
│  "他做了什么"                                                │
│  原始行为日志 · DOM快照 · 点击/搜索/收藏记录 · 评论/弹幕正文 · 反馈记录 │
└─────────────────────────────────────────────────────────────┘
```

**层间关系 — 网状而非单向**：

- **自底向上**：事件层的新数据不断注入偏好层，偏好层的变化推动觉察层更新观察笔记，觉察层的发现修正洞察层的推断，洞察层最终塑造灵魂层的人格理解
- **自顶向下**：灵魂层的人格理解指导洞察层如何解读新行为，洞察层告诉觉察层应该关注什么变化，偏好层根据上层理解来校准标签权重
- **跨层关联**：一个事件可能直接触发灵魂层的修正（重大行为变化），灵魂层可能直接影响事件层的采集策略（关注特定类型的行为）

**记忆类型**（参考 MemGPT/Letta 模式）：

| 记忆类型 | 作用 | 对应层 | 存储方式 |
|---------|------|--------|---------|
| **核心记忆** (Core Memory) | 始终在 Agent 上下文中的关键信息 | 灵魂层 + 偏好层摘要 | JSON 文件(可自编辑) |
| **情景记忆** (Episodic Memory) | 具体的交互片段和发现故事 | 事件层 + 觉察层 | SQLite + 向量索引 |
| **语义记忆** (Semantic Memory) | 用户相关的事实和知识 | 偏好层 + 洞察层 | 知识图谱/JSON（当前实现使用 JSON，未引入知识图谱） |
| **工作记忆** (Working Memory) | 当前会话的即时上下文 | 运行时 | 内存 |

**自我编辑能力**：Agent 可以自主决定什么信息该记住、什么该遗忘、什么该从事件层提升到灵魂层。

#### 2.1.3 画像输出

**自然语言人格描述**（像一个了解你好多年的老朋友）：

> *"小白骨子里是一个追求'深度理解世界运作方式'的人——无论是 AI 原理、历史脉络还是一道菜的风味逻辑，他都想搞明白'为什么'。他表面上是个技术宅，但我观察到他对摄影的兴趣在增长，我怀疑这是他在寻找一种技术之外的创造性表达。工作压力大的时候他会刷 RPG 游戏实况来获得掌控感，这时候千万别推他技术视频。他最近在看探店视频——不是因为想学做菜，而是享受'发现隐藏的好东西'那种感觉。这个特质很有意思，也许可以给他推荐一些小众但高质量的 UP 主。"*

**结构化数据**：JSON 格式的多层记忆数据，供系统内部使用。

#### 2.1.4 用户自述通道 — 需求优先，有限探索

用户明确表达需求时直接接住；模糊但可以给出有用结果时先给一版。只有影响结果或
执行范围、且上下文和工具无法补齐的缺口才澄清。画像不完整不是继续追问的理由。

```
用户：最近只想看轻松的，别给我推荐烧脑的
Agent：好，最近按轻松、不烧脑的方向来。

用户：帮我探索一下自己的口味
Agent：你更喜欢知识讲解，还是看人做事情？
用户：看人做事
Agent：节奏更喜欢快一点还是慢一点？
用户：慢一点，少旁白
Agent：目前适合试试慢节奏、少旁白的手作或慢生活内容，先从这两个方向找。
```

普通聊天同一需求默认最多澄清一轮；仍缺执行参数则完成可做部分，说明限制并停下。
探索须由用户主动提出或同意，每轮一个问题，信息够用即总结，连续两轮提问后先给结论，
以陈述结束。用户主动继续才展开下一段；用户想停或让系统决定时不再追问。
这是共享提示词规则，不是硬计数器；已确认的稳定偏好进入学习，临时状态保留时间范围。

---

### 2.2 🔍 内容发现引擎 (Content Discovery Engine)

**目标**：像一个熟悉多个内容社区的专业编辑一样，通过多种方式主动发现好内容。

#### 2.2.1 不喜欢的即时推荐边界

普通 dislike 的语义是“不再推荐这张卡 / 已确认主题”，不是“禁止搜索这个词”。单卡反馈提交后同步把
recommendation 标为 processed 并失效推荐快照；主题 dislike 一旦写入 flat preference，
`SoulEngine.get_effective_disliked_topics()` 就把 flat preference、Soul 与用户 overrides 合成当前权威快照，
`get_profile()` 在完整 Soul 重建前也会带上它。

推荐历史缓存把该快照 digest 纳入命中条件；推荐首屏、换一批、追加、OpenClaw fallback 与主动通知在最终输出
边界再次按最新快照过滤。结构化 topic 精确命中始终排除；自然语言子串若误杀整个多卡窗口，只恢复没有精确
topic 命中的条目，单条 push 不恢复。异步 embedding + LLM 清池继续减少无效库存，但不再承担展示正确性。
Discovery 可以继续宽搜，普通 dislike 不撤销关键词或来源任务。

#### 发现策略

| 策略 | 说明 |
|------|------|
| **兴趣关键词搜索** | 根据用户画像生成关键词组合搜索；B 站生产路径在既有请求预算内预留 1 个 `pubdate` 请求（最多 5 条），与普通相关性结果交错进入评估窗口，只补近期供给而不改变 relevance/admission |
| **搜索灵感脑暴** | 可选地从 like 二级兴趣抽样；`OnionProfile.interest.likes` 会优先展开 specifics，一级 domain 只在缺少 specifics 时兜底，并按 parent 计数降权防止小窗口被同一领域占满；结合 recent interest selection count、关键词覆盖频次、raw candidate 数量 / 占比 / dominant content type 和最终候选池占比降权高频兴趣，coverage join 统一走 `_normalize_match_text()` 折叠大小写 / 空白漂移，画像整理会同步迁移 keyword 与 selection ledger 标签，完整 coverage 只在本地控制环使用，LLM payload 只携带 must-cover + 少量 cooldown 摘要；随后由 `discovery.keyword_brainstorm` 脑暴带 `kind_fit=regular|explore|both` 的搜索 probe branch，每兴趣最多 2 条，regular + explore 同轮触发时共用一次 brainstorm 和一次 grounding stage；按 `[discovery].inspiration_search_backends` 通过 search provider 链（默认已启用平台源 → Exa → You.com free MCP）grounding 具体实体 / 社区词 / 讨论点，stage 级搜索预算由 `inspiration_max_probe_searches_per_stage` 控制，平台源扇出由 `inspiration_platforms_per_probe` 控制，每 probe 翻页 / 扩量由 `inspiration_search_pages_per_probe` 控制，B 站 / 抖音 / X 等 risk-controlled 来源受 `inspiration_riskcontrolled_probe_budget` 与 cooldown / 限流约束；`platform_sources` 可复用已启用且可同步搜索的 B站 / 小红书 / 抖音 / YouTube / X / GitHub / 知乎 / Reddit / Bangumi / V2EX / 微博后端，只把标题 / URL / 摘要作为灵感 evidence，不入候选池；Linux.do 仍由异步扩展任务取数，不冒充同步 grounding 后端。GitHub formal / inspiration 共用 public query sanitizer 与持久 cooldown，私有行或异常结果 fail closed；泛词不是硬错误，会交给 curator 结合画像、平台 guide 和覆盖约束判断；再经 `discovery.keyword_inspiration` 做 Profile Curator / Detail Expander，优先生成按平台 keyed 的 `platform_keywords`；`platform_guides.query_style` 覆盖全部十四来源；写库前由系统侧执行 must-cover 排序、每平台二级兴趣 / lens family 上限、原样证据标题 / URL / 过长 query / 平台语言不匹配 / 平台检索语法不匹配过滤、grounding hint `source_interest` 校正、explore 横向 lens 校验，缺失 must-cover 兴趣时用 `discovery.keyword_inspiration.repair` 做一次 bounded repair，repair 仍缺词时用 deterministic platform-native backfill 补齐；新配置默认以混合模式开启，与旧 merged keyword planner 并行，admission yield 会回填 inspiration / expansion 反馈计数；实验开关可让 due 平台完全跳过旧 merged keyword planner，只用新流程产词，并在 B 站 explore 到期时写入 `keyword_kind="explore"` 的探索词池；`keyword-inspiration-dry-run` 可真实预览中间链路但不写关键词池，且使用独立 preview selection scope，`keyword-inspiration-report` 对比 inspiration / merged cohort、输出 production / preview 抽中分布并给出 replace 门禁 |
| **相关推荐链探索** | 从已知好内容出发，沿相关推荐不断深入 |
| **分区热门/排行榜** | 固定全站榜，并按本地洗牌轮转覆盖非 0 分区榜，结合用户画像筛选 |
| **UP 主追踪** | 追踪关注的和发现的优质 UP 主的新动态 |
| **评论区挖掘** | 从评论区发现用户推荐的其他内容/UP 主 |
| **跨领域探索** | 刻意推荐用户从未接触过但心理画像暗示可能喜欢的领域；当统一 `KeywordPlanner` 已有 merged keyword 调用、`explore_refresh_hours` 到期或即将到期且 B 站仍有补货空间时，默认会把 `explore_domains` 合并进同一次关键词生成，把探索 query 写入 B 站 `keyword_kind="explore"` query cache。开启 inspiration-only 替换模式后，这部分也改由 search-backed inspiration flow 生成 `query_kind="explore"` 的 B 站探索词。`ExploreStrategy` 后续从该 explore 候选池 claim query 搜索；池为空时不再单独打一次 explore 计划 LLM |
| **热点关联** | 追踪热点话题，判断是否与用户深层兴趣相关 |

Linux.do 同样纳入统一关键词 planner 的十四平台目标与 `platform_guides.query_style`；其 search query 使用社区话题风格，候选仍只进入统一待评估池。Linux.do 不是 inspiration grounding 的后端直连来源：真实取数依旧由扩展 task tab 完成。

GitHub 纳入统一关键词 planner 与 `platform_guides.query_style`，使用适合 repository search 的简洁技术主题词；CLI、正式 producer 与 inspiration provider 共用 public query sanitizer，来源级持久 cooldown 也由 formal / inspiration 共用。inspiration 只有在 producer 正常返回且结果仍满足 public-only normalizer 时才提供 evidence，异常、限流、清洗后空 query 或私有行一律 fail closed，不写候选池或推荐池。

#### 内容评估

> 评估的核心依据是**用户的 Soul（灵魂画像）和深层兴趣**，而非通用指标。

- **核心评估**：这个内容是否匹配这个用户的深层兴趣和当前状态？
- **时效性基准与三态推荐资格**：来源 `published_at` 与本轮精确 UTC `evaluated_at` 一起进入单条、批量及推荐池补分类 prompt；模型基于 prompt 可见正文原子输出 `temporal_class/confidence/reason`，以及 `validity_mode`（`none/explicit_deadline/event_state/version_state/freshness_only`）、`valid_until`、`scope`（`none/core/hook`）、逐字 `evidence` 和 `state`（`unknown/active/expired/superseded`）。代码侧统一生成 `temporal_evaluated_at/temporal_next_review_at/temporal_policy_version/temporal_evidence_complete`；`relevance_score` 与新旧完全解耦。确定性 policy 返回 `eligible/review_due/expired`：只有置信度 `>=0.80`、完整且作用于 `core` 的证据组经过逐字 grounding 后，已过 `explicit_deadline` 或结构化事件 `expired` / 版本 `superseded` 才 hard expire。deadline 必须从 Agent 实际可见文本中逐字取得日期、具体时刻和时区，并与规范化 `valid_until` 表示同一瞬间；active / 终态必须分别有正向、无条件的当前状态 / 结束替代语义，条件、假设、可能或未来态句子不能作为 state 证据。日期-only、反向证据、`hook`、低置信、缺字段、未 grounding、不一致状态和无效时间全部 fail-neutral。`breaking/current/versioned` 的 1 / 14 / 60 天是复审频率，不是死亡线；旧 v1 `breaking/current` 的 3 / 60 天窗口也仅生成 `review_due`，`versioned` v1 行另有 120 天准入 TTL。评估缓存绑定 prompt-visible 内容、发布时间摘要与独立小时桶，并由 v6 namespace 隔离旧契约。
- **近期供给、排序与生命周期复核**：B 站 API 主搜索与扩展 fallback 都只提供一个小型 recent lane；lane provenance 贯穿 `DiscoveredContent → discovery_candidates`，但不改变来源策略、相关性阈值或配额。合格候选间继续使用有界 publication bonus；推荐侧对每个候选窗口聚合比较“含 bonus”与“无 bonus”Top10/50/100，按 class/source/age 记录进入退出，shadow 不含候选身份/文本，写失败 fail-open，且本身不调整三态 policy。`review_due` 的 discovery candidate 回到待评估状态，正式池条目进入可逆 `temporal_review_hold`；两边都按逐行 1 / 2 / 4 / 8 / 16 / 24 小时 not-before 租约退避，候选租约未到时不可 claim、也不计 raw / projected / 来源容量。hold 不展示、不计库存，由现有 evaluator 复审后可恢复 `fresh`。评估落库后 admission 重读 durable row，仅最终状态仍为 `evaluated` 才能入池；`expired` 则转 `rejected_temporal_stale` / `stale`。`PoolServeSnapshot`、最终 recommendation + shown 写事务以及 API 1 秒快照都会使用同一证据组复核，避免连续刷新或 snapshot 竞态绕过 hold/expiry。
- **可选辅助指标**：播放量/点赞/弹幕质量等——由用户画像决定是否参考（有些用户在意质量指标，有些人不在意）
- **统一待评估池与准入**：API daemon 的不同来源 raw candidates 进入 `discovery_candidates` 后，由唯一 `CandidateEvalCoordinator` tokenized claim；默认 3 个 30 条 LLM worker 并行，任一完成即补位，SQLite 完成提交与 admission 串行。pipeline 单次 enqueue callback 立即唤醒这个 owner，refresh / managed producer 不再同步 drain。raw 清空且 projected 仍低于目标时，coordinator 调用 quota-aware supply wave，即时 tick 所有欠份额 producer 并执行 B 站 refresh；同平台周期 / 即时 tick 由 per-source lock 去重。补池生产性以真实 `inserted/enqueued` 为准，全部 duplicate 即使跑过策略也进入 30/60/120/300/600 秒退避，真实入队立即清零。串行 lane 先原子持久化全部 token-owned 相关性与 temporal v2 证据组，再按 `target - available - admitted_pending_available` 执行相关性门和三态 eligibility；`review_due` 重新排队复审，`expired` 终态拒绝，只有 `eligible` 可 admission。raw 重抓、旧缓存或不完整评估不能局部覆盖证据组，也不能复活 hold/stale 行。`admitted_pending_available` 只统计补齐表达后能进入当前 topic 三条展示窗口的 pending-copy，超过 headroom 的达标结果保留为 `evaluated`。评估输入包含正文 / 标签 / 互动指标；`[discovery].eval_prefilter_mode` 默认 shadow 只记录 would-filter，enforce 才会让明显低相似且非 explore 的候选本地低分缓存并跳过 LLM；多模态评估开启且模型支持图像时会复用运行时图片缓存。OpenClaw direct one-shot 不启动 daemon owner，`recommend(refresh_if_needed=True)` 的首轮 source supply / inline claim 固定 ≤4，并在 durable admission 后同步 drain ≤4 条 expression copy。调度 projected 固定为 `available + admitted_pending_available + evaluated_pending_admission`，普通 raw 与同 topic 深层 pending-copy 不计入；表达协调器以 `max(copy-ready 缺口, min(available 缺口, admitted_pending_available))` 接手已入池 eligible 素材。来源只影响取数方式、配额和 prompt 上下文，平台节流、raw ceiling 与相关性阈值不变。
- **评估主动取消**。直接评估和后台协调器按本批租约释放仍在评估的候选。保留排队时间和复核状态，只有评估失败才扣减失败预算。
- **评估服务失败**。同轮停止领取新批次和发起补救请求。保留已发出且有效的评分，日期证据需要修正时等修正流程结束后再缓存该条。所有任务退出后仍向上抛出原始异常。
- **来源主题和评分大类**。首次入队保留来源词，队列不为短标签追加向量请求。直接发现和补货优先对齐已有大类，无大类时的临时别名只影响当轮选卡。缓存和后续反馈保留各自的原来源词。
- **短词与大类**。同名标签优先匹配，其他标签先核对词序与词边界，再检查向量相似性。唯一最高分才能补齐大类。仅部分共有的词在补类时使用较严格门槛，当轮选卡继续使用原语义门槛。
- **历史搜索记录**。旧 B 站搜索卡片缺少主题时，读取侧按内容身份、来源、原队列及时间核实关键词。只在当前推荐和反馈返回值中补上核实过的主题。
- **来源定向回填**：主策略不足时，历史 `content_cache` backfill 先按本轮 strategy 的 `source_platform` 在 SQL 中过滤，再做平衡与 `LIMIT`；空 legacy 平台只归 B 站。一次 B 站 / YouTube / 抖音定向运行不能被其它平台的高分历史行补满。

---

### 2.3 📬 推荐与呈现 (Recommendation & Delivery)

**目标**：像一个真正了解你的朋友，在合适的时候以真诚的方式推荐内容。

#### 推荐类型

- **即时推荐**：发现特别匹配的内容时即时推送
- **每日精选**：定时推荐列表
- **个人专题**：深度个性化的主题推荐——完全基于对这个人的理解，不是通用分类

> 专题示例（不是"周末放松包"这种通用的，而是只属于这个人的）：
> - *"你最近在探索摄影——这几个视频从你习惯的'搞明白原理'的角度讲构图和光影，我觉得很对你的胃口"*
> - *"最近工作是不是有点累？这两个 RPG 实况节奏特别好，适合你晚上用来切换状态"*
> - *"我发现一个 UP 主讲历史的方式跟你喜欢的那种'深层逻辑分析'风格很像，但他讲的是经济史，你说不定会打开一个新世界"*

#### 推荐表达（有温度、有洞察的朋友式推荐）

不是：*"因为你观看了相关视频，推荐以下内容"* ❌

而是：*"我觉得你会喜欢这个——这个 UP 主讲 AI 的角度很独特，有点像你喜欢的那种'把复杂的事情讲透'的风格，但他会加入很多生活化的类比。我理解你最近对 AI 的关注不仅是工作需要，更多是一种对未来的好奇，这个视频正好聊到了你可能感兴趣的方向。"* ✅

核心要素：
- **"我觉得"** — 有主观判断，像朋友一样
- **"我理解你"** — 展示对用户的深层理解
- **关联洞察** — 不只是"你看过类似的"，而是"我理解你为什么喜欢"
- **个性化** — 每一条推荐都只属于这个用户

---

### 2.4 🔄 反馈学习系统 (Feedback Loop)

- **隐式反馈**（浏览器插件自动采集）：是否点击、观看时长、是否收藏分享
- **显式反馈**：在插件中点赞/踩、对话式反馈
- **桌面端提交屏障**：普通推荐与正向/避雷探针的非聊天动作先即时更新 UI，10 秒内可真实撤销且不写后端；超时或页面离开才提交，失败恢复原状态。评论/聊天因依赖文本语义与服务端回复保持直接提交
- **记忆迭代**：反馈触发多层记忆网络更新——事件层记录事实，偏好层调整权重，觉察层写观察笔记，洞察层修正假设，灵魂层在必要时更新人格理解
- **策略自省**：Agent 自我评估推荐命中率，反思发现策略和理解模型的有效性

---

### 2.5 🔧 Skill 系统 (Extensible Skills)

**目标**：支持自定义扩展能力，让用户和社区可以为 Agent 增加新技能。

- **Skill 定义**：每个 Skill 是一个独立模块，包含说明文档 + 执行逻辑
- **内置 Skill**：B 站 / 知乎等来源搜索、内容浏览、评论区分析、作者追踪等
- **自定义 Skill**：用户可以创建新 Skill 扩展 Agent 的能力
  - 例如：新平台接入、特定领域的内容评估策略、新的推荐呈现方式
- **Skill 注册**：Agent 自动发现可用 Skill，根据任务需要选择调用

#### 2.5.1 Agent Bridge 能力协商与兼容边界

OpenClaw、Hermes、WorkBuddy 等宿主通过同一份 `agent-bridge/v2` 能力清单发现
OpenBiliClaw 的当前功能；`integrations/openclaw/skill.py` 是 descriptor 的唯一注册表，
`integrations/agent.py` 提供协议中立的 Python 别名，历史 `integrations.openclaw` 路径和
`openbiliclaw.integrations.openclaw.cli` 命令继续兼容。宿主启动或升级后先调用
`capabilities`，不得根据旧版 skill 名称猜测能力。

当前桥接边界覆盖多源推荐与分页消费、活动流和平台可用性、兴趣 / 避雷四态探针、惊喜反馈、
带 `turn_id` 的 durable 对话历史、画像编辑，以及 local-first 保存列表。所有写入动作都返回
稳定 request / turn 标识；外部账号 native-save 只能通过显式授权的 `sync_saved` 触发，不能把
本地 membership 当成平台同步成功。扩展 mutation 未观察到即时选中态时，只允许同一任务在终止
旧 document sender 后重载 exact URL；新 document generation 完成 READY 握手后执行只读 persisted-target
核对，且只有正面状态证据可升级成功。知乎目标是全局 `知乎收藏` 开关而非命名收藏夹，复核绝不点击“已收藏”。task-result 必须得到 2xx，同一 canonical terminal
payload 可幂等重放，变化后的晚回调不可覆盖首写。新增核心功能时必须同步更新 operation DTO / handler、skill
descriptor、CLI（适用时）、capability manifest、幂等测试和集成文档，保持宿主不会悄悄落后于内核。

---

### 2.6 📦 本机数据迁移

**目标**：让单用户 Agent 的可移植状态能安全、可理解地从一台机器搬到另一台机器，而不复制目标机器的网络身份或在运行中替换数据库。

- **用户入口**：桌面 Web「设置 → 通用 → 数据迁移」提供导出、导入、状态查询和取消 pending；四条 API 仅接受后端真实观察到的本机 loopback，请求来自浏览器时还必须同源，扩展、LAN 与远端调用不在授权范围。
- **包格式**：`.obcbackup` 是带版本、成员大小和 SHA-256 清单的标准 ZIP，明确为**未加密敏感文件**。它包含模型 / 来源凭据、SQLite、画像 / 记忆、平台 Cookie、图片缓存和少量安全 UI 偏好，但两层磁盘配置合并后会移除整段 `[api.auth]`，密码 / hash、session secret 和扩展设备 key 不进入包。配置快照来自磁盘两层，数据快照则固定读取本进程已持锁的 active data dir，不提前使用尚待重启的新目录。
- **可移植边界**：日志、旧备份、embedding / 评测 / 临时缓存、证书、自启动文件、OpenBiliClaw Web / 扩展访问会话、外部 CLI 凭据与环境变量值不导出；平台登录 Cookie 是明确包含的敏感状态。`source_omitted_environment_variables` 提示源机遗漏的变量名，`target_active_environment_variables` 单独提示目标进程仍会覆盖导入配置的变量名。
- **导入边界**：上传只做有界 ZIP 校验、checksum、配置构建与 SQLite integrity check，并发布私有 pending stage；active runtime 与 UI 偏好都不变化。导入携带 / 生成 UUID `request_id`；上传 / 校验期间 status 返回匹配 ID 的 `processing` 与 `uploading|validating` phase。连接结果不确定时，桌面端最多强制查询 3 次，对 `idle/cancelled` 间隔 500ms 再确认，不能以一次瞬时 `idle` 终结对账；每次打开「通用」也强制查询。重启前可取消 pending。下一次后端启动同时持有项目与 canonical data-dir 互斥锁后，通过 journaled replace 原子应用配置 / 数据；桌面端只在 status 已为 `applied` 后按 `migration_id` 为每个浏览器应用一次白名单偏好，用户后续修改不再被旧 status 覆盖。
- **故障与身份**：替换失败恢复原配置 / 数据；成功后原文件保留为 `pre-import` 回滚副本。目标机器的数据 / 数据库 / 日志路径、API host / port、网络 / TLS / 自启动和 CDP 设置继续生效；Bilibili 专用代理与本机浏览器可执行文件路径也保留目标值，目标证书 / 自启动文件保留。整段 `api.auth` 采用目标机现值，再轮换文件 session secret、把 auth epoch 严格提升为来源 / 目标当前值最大值加一以强制撤销旧会话，并清空 / 关闭扩展远程配对。

---

## 3. 系统架构

```text
抖音行为 → 区分首页及精选页空按钮与真实搜索、指向内容的点击 → 偏好和画像输入
行为事件 → 排除界面操作、画像裁决和无上下文的纯寒暄或身份提问 → 满意度筛选 → 按时段和输入预算拆批，空批沿用偏好
  有旧偏好 → 按原始对话判断单批容量 → 用户原话和被回复的问题按实际大小分批 → 与存量合并
  超长单条和格式重试 → 解码元数据 → 保留点踩、撤销、评论和对话目标 → 原话首尾尽量按句截取 → 复核容量
  紧凑带疑惑觉察 → 本轮和只读回看区分发言人 → 去掉与原话重复的预览 → 按本轮事件编号检查引用
偏好和觉察输入 → 仅合并原始导入关注 → 同平台单条新增与已有清单分别保留
普通画像与精简版带疑惑觉察 → 兴趣时间核对同秒冲突 → 无冲突的本地时间显示到秒，偏好抽取保持原分批依据
本地历史 → 排除界面与画像裁决 → 代表抽样 ┐
         → 近期觉察与有效洞察 ──────────┼→ 画像构建 → 本地快照
用户原话与明确确认 → 个人信息证据 ───────┘
超过 100 条历史 → 时间覆盖至少一半则分时段，时间不足按到达顺序保留明确互动
分时段抽样 → 保留明确互动与各段配额 → 同权重下延后重复浏览 → 按动作时间呈现
有行为描述的画像 → 还原反馈动作 → 标明撤销与误判降权 → 保留原生备注
仅按标题推断偏好 → 排除负向与撤销事件 → 抽样 → 按本次实际可见标题验证编号
免费画像历史 → 按平台和内容编号核对点踩与改赞 → 保留自述，按剩余标题抽样并核验编号
免费画像无可用标题、原话及用户确认 → 本地标明证据不足 → 同一认知快照
免费画像只有标题 → 读取完整偏好与引用 → 核实来源 → 本地生成待确认画像
画像快照 + 偏好 → 核对重复列表 → 觉察和洞察 → 验证引用、文字与数值后写入记忆
生效偏好和手动修改 → 按设置过滤归档并核对全部避雷项 → 各取前五项，手动避雷优先 → 核心记忆 → 对话和姿态判断
事件游标 → 有效行为计数或强信号 → 按编号分批觉察 → 逐批存进度，空窗口跳过请求
带疑惑觉察 → 本轮行为与历史回看共用紧凑视图 → 去掉历史编号 → 仅引用本轮证据
免费觉察输入超限 → 复核输出上限与拒绝原因 → 先移除只读历史 → 按需拆分当批，逐批保存引用与进度
紧凑画像 + 逐行事件 → 区分本轮与历史 → 分组保留完整记录 → 核对引用 → 只重试可恢复错误，保留进度
用户否定 → 保留裁决历史 → 从偏好摘要中移除 → 按新摘要复核评估缓存
OpenClaw 惊喜反馈 → 声明的平台 + 完整原站编号 → 唯一库存键
网页及 OpenClaw 浏览 / 移除 → 核对已读与已看账本 → 仅处理未完成的动作
普通卡与惊喜反馈 → 先保存回执 → 逐卡和逐内容核对后续操作 → 修复未完成动作
主题名和样本标题 → 预热向量 → 排除重合或不可用向量 → 仅合并其余近义标签 → 换批复用映射
推荐记录 + 库存里的带时间偏好 → 按内容取最新选择 → 混排、封面偏好和同批改票核对
负向事件 → 按平台与内容编号排除后续改赞 → 按 UTC 计算负例天数 → 发现评分与推荐池补分类
近期有效偏好 → 同一条内容的平台与作者 → 按平台匹配账号或有效昵称 → 候选排序
经典命令行与 API → 来源日期偏好与 PoolCurator → 选卡 → 推荐文案
活跃兴趣名 + 近期大类与细主题 → 保留两个新方向的领先分数 → 复核弱候选
经典推荐批次 → 同一事务内按排名复核 → 记录首条 ID → 首页和预览按批内排名读取 → 同批反馈降权 → 必要时错开相邻同分替代项
已处理反馈 → 从未读与通知移除 → 剩余卡片按时效与严格日期检查，首次提交同样复核日期
推荐通知 → 检查冷却 → 用当前避雷表和时效规则逐条筛选 → 有合适候选时返回一条，送达后确认
首页快照 → 核对严格日期范围、避雷摘要、最新批次、待展示记录和同批负反馈 → 命中时复用，变化时重新读取
惊喜与普通推荐的差评 → 关联内容标识 → 待展示列表、首页快照、未读数和通知共同排除

已看账本 → 按平台与内容标识检查待展示历史、快照、未读数和通知 → 越过已看记录后再取满
评分、入库、选卡和补位 → 核对站点与原生编号 → 仅 B 站兼容裸 BV 编号
混合队列 → 逐条核对探索策略 → 普通与探索候选共用请求、分别按指定模式评估
原始评分 → 系列限额 → 风格限额内只换同分项，保留话题和不同作者总数 → 入库
发现队列 → 留存来源 → 按内容键排除已看 → 各批评分与重试前复查 → 区分漏答与过期租约 → 仅未看的有效漏项重排 → 入库前复查
并发文本评分 → 核对实际提示与逐项标识 → 依据本方补评预算决定能否共用回复 → 核对原位置 → 分别绑定编号、复核时效并限制重复
后台评估 → 批内有限补评 → 整批未答则等待再领 → 有效评分按原规则入库
经典出卡 → 写入事务核对已看与直接差评 → 只返回已提交的卡

待展示记录 → 工作线程分段复核策略、准入、避雷、时效与系列上限 → 优先补齐 20 张 → 首页核对新批再取库存，预览只读复核
OpenClaw 经典非实时刷新 → SQLite 按请求来源分段读待展示记录 → 排除已指定内容 → 复核避雷表 → 无可用记录时才取新卡
经典推荐取新卡 → 原快照检查排除后的缺口 → 必要时先避雷再取每类前三 → 复核和排序
经典推荐输出 → HTTP 与 OpenClaw 复查原卡片和最新偏好 → 保留合格项原顺序 → 输出展示字段
各来源日期范围 → 队列轮转 → 请求前复核并归还暂缓项 → 评分保存 → 范围内复审与入库
缓存补评、经典文案和惊喜备货 → 核对严格发布日期 → 分配任务名额和复审时间
实时偏好或独立画像 → 同一库存快照排除精确避雷项 → 有替代时暂缓短语命中 → 按缺口补写
两种作者名 → 已写库存、待展示历史与通知分别核对短语 → 选择合格卡片
单条与批量文案 → 批量编号在拆批时保持不变 → 跳过语气回显 → 核对编号和原文归属 → 写回原卡或沿用本卡文案
画像 → 按开关过滤归档领域及子兴趣 → 按原序或权重取词 → 关键词缓存、统一与分站备用词
有效兴趣 → 按原序取相关推荐种子与前十个已知方向 → 探索查重
有效兴趣 → 按避雷表核对名称 → 前五项再核对别名 → B 站搜索加分与探索关联
有效兴趣 → 权重排序前 256 项 → 排除冲突与重复 → 预筛、评分和文案匹配
分站搜索与标签 → 保留完整查询视图并紧凑序列化 → 固定平台指令与本批数量 → 分站生成
分站取词回复 → 识别完整词与空列表 → 核对平铺和分层兴趣的分类歧义及避雷短语 → 去重与平台上限 → 搜索
B 站独立生成与扩展兜底 → 按完整避雷表调整自动词顺序 → 搜索与最新页名额。相关推荐保留作者名额。
合并取词回复 → 按站检查避雷表、近期与在途词族 → 缓存已生成的不同词 → 按缺口入队
合并取词失败或漏站 → 按权重分组备用兴趣 → 逐站冷却和同族去重 → 相容兴趣补位 → 按缺口入队
自动搜索与备用兴趣 → 完整画像检查整词和短语 → 优先其他选项，保留相邻搜索机会 → 按平台截断
评分及文案 → 先核对完整避雷表 → 补齐共享兴趣 → 评分补充未展示的标签，实时文案按本卡证据匹配
细主题与媒体加分 → 弹幕及关键帧限 B 站视频 → 逐帧校验维度 → 复用视觉偏好比较和兴趣向量
文本、文档和图像向量 → 校验有限值与 float32 舍入后的方向 → 缓存及兴趣匹配，坏行按未命中处理
探索方向 → 文字与语义去重 → 缓存核对相同向量 → 在额度内分配搜索词
画像台账 → 按连续相同的摘要计数，保留先后顺序 → 深层写入判断
角色与深层写入判断 → 有效证据 → 校验完整对象与字段 → 单项角色变化或原门控决策
聊天学习 → 记录事件 → 无锚纯寒暄或单独询问身份与功能时跳过提取 → 核对本轮原话、完整判断及引用 → 同轮去重与结算
         └ 绑定话题、脱离绑定、探针 → 不读取结算清单
候选池 + 分层画像 → 正文与独有简介 → 按平台写文案 → 核对 ID、主题和文案后写回
实时推荐 → 同批共享画像并保留逐条兴趣 → 有效结果或同条池文案 → 复核时效 → 写推荐历史
标题 + 简介 + 不同的正文 → 整条仅为重复标题时复用旧键或取单份 → 预筛 / 实时兴趣 / 多样性预热与只读查找
评分缓存 → 核对画像、提示内容及上下文 → 启用向量时另核对召回文本和模型 → 命中或重新评分
分层画像跳过空字段 + 候选原文 → 固定规则逐项评分 → 仅用可见证据复核时效
评估与文案 → 数组和逐行结果保留空位 / 评分映射只取完整条目 → 核对唯一标识 → 只重试缺项
后台文案 → 按并发数分派 → 限流时停止新增请求，完成已分派批次 → 汇总写入数量
后台文案拆批重试 → 重查剩余需求与原始素材 → 复核原批已判重与已写入的理由 → 只保存独立且有效的新文案
同轮后续文案批次 → 发出前复核剩余需求、原卡标识与素材 → 跳过空批
后台回复 → 读取排除主题 → 写锁内复查未写、未看、未推、时效与素材 → 同批提交有效文案
搜索画像 + 平台内去重的历史词 → 按缺口生成 → 分平台核对完整词和弃权 → 排除冷却词和同族词 → 按上限入库
偏好驱动的搜索灵感 → 核对归档与避雷 → 分领域选取子兴趣 → 去掉冲突父项名 → 无有效项跳过探测和生成
模型错误 → 区分状态码与 token 数量 → 429 退避，402 停止即时重试，确认超长后缩小请求
灵感生成 → 按分配规模设输出上限 → 仅对可恢复的超限下调重试一次 → 解析或按用途回退
灵感搜索 → 同源合并与证据编号 → 分池读历史 → 长编号缩写 → 按兴趣还原方向名 → 合并近似方向 → 按保留方向选词并保存提案 → 按入队词记录使用 → 按入选回填
B 站探索方向 → 跨方向去重 → 按轮次分配搜索词 → 按预算执行或经探索词队列领取
探索队列领取 → 已完成的词各自记录结果，遇冷却、超时或被取消的未完成词回到待搜状态
探索词编号 → 首次命中的视频 → 入池后计入关键词产出 → 汇总至对应的探索方向
B 站普通搜索词 → 合并同词各页命中与中断结果 → 分别记录已用或失败，归还未完成的词
同一批词再次补货 → 复用请求条件相同的成功页 → 搜索缺页 → 依计划顺序组装更大的候选窗口
```

B 站扩展 fallback 的任务数据流（主层级及候选 evaluator 不变）：

```text
Extension claim → opaque lease ID → SQLite canonical receipt
                                      ↓ replay on failure
                              idempotent candidate projection
                                      ↓
                              atomic task + keyword terminal
```

付费/未知成本的预算准入仍使用共享 SQLite 账本；pause/stop 在账本故障时拒绝受约束调用，不扩散到已确认的纯免费路径。

免费服务预置为普通 LLM 实例与独立 Embedding Provider，使用现有调用链与选择入口。图片能力可选，BGE-M3 仅生成文本向量；受保护传输封装在 adapter 内。

```text
SDK release lock → private v3 build → five signed archives → Core verification + Cargo audit → desktop / Docker
Existing install-only catalog → signed runtime installation only → retired on catalog replacement

admitted copy-ready content → unread / current dislikes / temporal / history filters
                           → exact Top 10% identities (ceil; nonempty min 1) → delight queue
                           └ remaining identities → ordinary feed / shared inventory
view / dismiss / dislike → committed state → delight.refreshed → UI refill + bounded supply wake

Blue Fish (opt-in): single writer → eligibility + account checks → current pool + comment snapshot
                    → interactive preview → isolated ledger only
                    → permitted action → durable reservation → acknowledgement / uncertain (no replay)

trusted local UI → private API; remote UI → password setup → authenticated HTTP / WS
Bilibili Web library selection → bounded, account-verified snapshot → confirmed per-list sync ↔ local saved lists; profile import remains separate
source metadata (including XHS note body / tag names) → candidate storage → semantic allowlist → LLM sparse v7 / Jev evaluation

Setup / popup / desktop / mobile / CLI → ordinary config API
  ├ llm.instances.<id> (siliconflow_free or BYOK) → default / module ordered chains
  │   → LLMService → LLMRegistry → selected provider adapter
  │       ├ price catalog / tariffs → per-call CNY estimate + cost_confidence
  │       ├ background gate → call-count + daily CNY cap (reserve) + peak windows
  │       └ siliconflow_free → two read-only instances: Qwen3-8B / Qwen3.5-4B
  └ llm.embedding → independent EmbeddingService
      ├ siliconflow_free → fixed BGE-M3 (1024 text dimensions, stable cache provenance)
      └ Ollama / other provider → its own endpoint and vector space
Protected adapter → verified signed-task IPC → Rust pool → SiliconFlow HTTPS / SSE
  OR configured HTTPS relay → device proof / short session → server Rust pool
Results → existing schema, source-evidence and temporal validation → normal business flow
Initial free profile: source-checked choices → tentative layers → profile commit barrier
Init awareness / insights → profile snapshot → summary API / CLI / Markdown
Free tool bridge → tagged actions / identified results; ordinary JSON stays data
Agent replies → tool-text guard + explicit-call evidence → SSE / saved reply
Wrapped runtime cause → bounded durable retry only before output or tool execution
Fallback → only the explicit ordered chain; no replay after streamed output or tools
Credential / policy failure → capability-scoped durable status → settings + message notices
Git / Docker / desktop + updater → pinned SDK verification → atomic activation
```

```text
LAN / system Tailscale interfaces + ready embedded helper + effective listener
  → GET /api/qr-info → shared mobile-connection.js → Web / extension QR
public/custom HTTP(S) URL ──────────────────────┘
  → phone camera → <prefix>/m/ Mobile Web
      → <prefix>/{api,shared,i18n/ui} + WebSocket + image proxy
  → native App camera / gallery → local QR decoder
      → saved backend + direct / embedded Tailscale transport
```

```text
packaged desktop/shared scripts → DesktopAssets (ordered manifest; 2 content versions; precompressed gzip)
                               → /web/assets/desktop-bundle.js?v=… → one defer request from /web
shared sources / original asset paths → mobile / extension; no Node build or install/config changes

推荐卡片评论 → 事件保留类型和原话 → 单独的撤回指令只在本地移除保护标记
  其余评论 → 统一兴趣分析 → 核对冻结、有效避雷与唯一主题 → 保护明确长期兴趣
  保存兴趣和消费进度 → 按需重建画像

凭据写入 → API 在配置锁内刷新当前客户端 → 独立的凭据变更计数
  B 站登录变化 → 账号同步和发现 worker    TikTok 登录变化 → 发现 worker
  合并连续变更 → 相关 worker 重读磁盘。完整配置应用仍可重启全部子进程

Windows 主 API、推荐及图片进程 → Uvicorn + 当前 Proactor 的 AcceptEx 重试
  仅对方断连 → 保留监听并继续接入    全部监听失效 → 关停并让宿主报告故障

图片子进程 → 加载 [network] → 逐跳选择出口 → 校验并固定公网 IP
  知乎等国内 CDN → 本机 DNS → 固定公网地址直连
    仅当地址全在 198.18.0.0/15 且该域名允许使用已配置代理时，通过代理复核 DNS
    仅查询域名，图片仍直连。direct 模式与排除项不启用复核
  使用代理的普通封面 → 同代理并行查询 A 和 AAAA，Cloudflare 不可用时改查 Google
  仅发送域名，两个解析服务共享 5 秒。拒绝非公网和不合法回答

发现进程 / 账号同步进程 → 独立心跳 → API 按循环临时接管 → 连续两次恢复后归还
  刷新控制器 → 后台线程检查库存与来源缺口，处理关键词读写
  库存维护线程 → 分批恢复和裁剪 → 无净进展时等待库存变化或 10 分钟巡检

runtime-stream clients → API PresenceTracker (connect/disconnect; 20s heartbeat)
                      → atomic data/runtime/extension_presence.json (60s active lease)
                      → full/discovery worker presence gate → browser task queues

Douyin account bootstrap → MAIN profile/self + web parameters → self-scoped paginated API
                        → API rows only (including valid partial) → reject reported DOM/zero-API rows → staged task result → profile events
                        → affirmative empty stays empty; unknown page cards never become account signals

Douyin confirmed discovery failures → dy_tasks-derived retry_at (15/30m exponential; cap 6h)
                                   → producer pre-keyword-claim / client / pending-task gates
Douyin native search stream → original Response returned immediately to page
                            → bounded clone JSON frames → partial ACK / failed → dy_tasks
dy_tasks hot choices (6h) → fresh runtime plugin client → prefer unselected board words

config save → safe API handoff → committed generation (wait for settings queue)
            → parent supervisor → stop old children → reload workers / recommendation / images
                                └ retain parent's locked data path; durable candidates resume

Jev settings test (Web / actual MV3 / mobile Web)
  → authenticated draft probe → synthetic profile + one candidate → full evaluator (8 questions)
  → one native HTTP attempt → safe result; no config/DB write or real-profile read
full Jev evaluation → joint temporal outcome + representative excerpt (8 questions / item)
                    → hard-state claims bound to exact source and deadline → atomic validation
                    → native INVALID / contradiction → typed refusal → lease-CAS parking
                    → no same-context retry; recovery after endpoint/evidence context change

recommendation request → main API auth → optional recommendation process
                                       → authorized request + startup proof over Unix socket / loopback TCP
                                  → current SQLite snapshot → full ranking worker
                                  → atomic history + shown COMMIT → cards + exact platform inventory
main API ← validated response inventory / 2s active-client inventory watcher
         → runtime-stream pool_updated → client total + source badges
legacy outbox → immutable claimed batches → DB commit → acknowledge only that batch

optional Director (default off; separate decision credentials):
  local profile catalog → on-demand projection (intent / shortlist / byte budget)
  profile view + latest 3 experienced screens + bounded shortlist
    → shared screen policy (brief / evidence / soft roles)
      ├→ recurrent Jev pairs
      ├→ Agent horizon + Jev local repairs
      └→ Agent-only horizon (no Jev orchestration)
         Agent plan → local short refs / canonical restore → strict validation
                    → at most one correction within original deadline
    → tentative screen → fresh eligibility + state/fence/plan CAS → atomic commit
    → immutable batch → visible ACK / exact click & feedback → future drafts
  independent discovery semantic filter → shared bounded decision provider → Jev
    → evidence audit → soft defer / full LLM review; never a chat-LLM fallback

candidate full evaluator (settings switch; LLM default):
  Web / popup / mobile shared Jev connection form → config API → validated local settings
    → native endpoint + secret (never in read responses) + selected-model limits → runtime rebuild
  Jev: local profile catalog → per-candidate projection + selected-model context budget
    mandatory baseline + optional positive facts (borrow room before excerpting)
    + full candidate descriptions (no legacy 400-character trim; full-source cache identity)
    → detached snapshot → worker-thread source spans / coverage + profile projection
    → service-loop complete-question-group batch packing (cancellation dispatches nothing)
    → identical selected profile fields shared once → first-fit open-batch backfill
    dual byte ceilings use configured capacity integers (no extra 25%); not exact tokenizer
  named profile + negative evidence + candidate text → LLM OR pure Jev typed evaluation
    Jev: 8 questions / candidate; joint temporal outcome + independent representative excerpt
      hard-state options bind class/scope/state/source/deadline before one native request
      controlled taxonomy / IP + exact source spans + model-bound dual byte guards
  → shared metadata validation / separate cache → admission / legacy pool recovery
  local input overflow → typed InputBudgetFailure → lease-CAS failed_eval (no retry)
    → profile / negative evidence / evaluator context changed → bounded requeue

interactive (dialogue / config probe / agent.chat / agent.task) ┐
                                                    ├─ runtime total gate (default 4) ─ ordered instance chain ─ adapter
background ─ background admission (default 3) ──────┘
             ├─ refill: expression > evaluation > supply
             │  ├─ supply includes explore queries / source extraction while low
             │  └─ while queued: guarantee 2, may borrow all 3
             │     expression owner: 8 immediate / 3s fixed tail / 60 drain / 30×2 provider
             └─ maintenance: at most 1 while refill waits;
                parked when canonical available = 0

TikTok cookie sync: validated effective credential change → runtime lane handoff → refreshed search client
TikTok account tasks: enabled policy (startup / reload) -> bootstrap_profile(likes, favorites, following; history optional)
                      → inactive owned tab → durable scope acceptance ACK → viewer-owned active list only
                      → bounded durable scope results / same-account fence
                      → staged canonical result → account-scoped event receipt → profile
TikTok native save: local membership → durable broker → exact current video → selected bookmark → reload/read-only persisted proof

i18n: [general].language → canonical locale → UI catalogs (/i18n/ui → web/extension DOM) + CLI keys
                                         └ output_language directive → LLM user prompt (system prompt static)

guided init: signals → preferences → full profile commit
                                  → discovery → evaluation → copy → canonical pool ready
                                  → terminal → runtime schedules optional probes
             Instagram selected → init-owned topic/creator tasks → explicit small-batch flush
                                → same evaluator/copy; no unselected Bilibili fallback

Agent hosts (OpenClaw / Hermes / WorkBuddy)
        → capabilities(agent-bridge/v2) + JSON CLI / skill descriptors
        → integrations.agent alias / integrations.openclaw compatibility adapter
        → runtime / soul / recommendation / saved_sync owners

config recovery control plane (normal or degraded; business APIs stay gated)
                ├─ draft → /api/config/probe-service → temporary registry → total gate
                └─ draft → /api/config/discover-models → exact instance GET /models
                          → editable model list + local effort advisory (no config write)
config save control plane: persist first → HTTP 202 queued/apply_revision → latest-wins queue → runtime receipt/status
                           └─ data_dir changed → restart_required; active locked dir stays until full restart
embedded tailnet edge (default off): Android/iOS native App tsnet → user's tailnet → desktop Go helper :effective-port
                                      → strip/rebuild forwarding headers → fixed 127.0.0.1:same-port → FastAPI
                                      first login URL | Auth Key or OAuth Secret + tag over stdin
local settings enrollment: Desktop Web / extension → write-only PUT /api/config → private one-shot stage ─┘
                           real loopback only; no Funnel/Serve/public URL
publication-date preference: [sources.<name>] config → RuntimeContext → effective inventory → PoolCurator → serving score/gate
                             ├─ all thirteen sources; missing/invalid dates never become discovery time
                             └─ strict only → pre-eval reject + supported API/task date pushdown
migration control plane: local export → checksummed plaintext .obcbackup
                      → local import + request_id validates/stages ↔ status/cancel
                      → restart + runtime lock → journaled config/data replace → applied | rollback
XHS hidden search tab → MAIN search-response normalizer → isolated replay/DOM fallback → task final
XHS/DY/YT/Zhihu/Reddit/Linux.do/V2EX/Weibo task final: canonical staged result (source caps/fields enforced)
                                                     → durable event receipt → atomic bounded seen-key → terminal flip
                                                     stale lease reclaim replays first write; staged row rejects late mutation
V2EX identity ladder: PAT verified > browser observed > config/accepted
                    → mismatch pauses account projection only
                    → resolved identity-scoped seen/affinity + complete favorite 2-miss outbox
Website / RSS / Atom / JSON Feed chat → original user limits + prepare/trial → budget approval → source_id (independent share/cadence)
                     Ego trial failure → DOM-proven href / scoped structural candidate → one retrial → structural scope review → persist verified plan only
                     User link hints → page-local boolean query checks → redacted authoring evidence
                     Same-container repeated rows → bounded common structure → recurring selectors with original filters
                     → same-site versioned workflows → HTTP feeds / native Ego Lite → ordinary pending_eval → pool
                     public DNS preflight → all-fake-IP system answers → bounded verified DoH; unsafe answers fail closed
                     HTTP pins public IPs; Ego keeps native socket routing and explicit direct-host rules
                     Independent new source → own task-space session; shared Ego profile cookies, explicit reuse preserved
                     login/verification → durable pause → attention API → Web/native inbox + settings
                     3 ordinary failures / manual action → fenced SQLite transition → API diagnostics.alert relay
                       → existing anomaly feed + native history; success clears current warning, preserves recovery history
                       → human takeover → successful resume/trial → same draft/workflow
                     Blocked verification iframe → bounded origin choices → web/native explicit consent → interactive scope only
                     Interactive owned iframe → document/login guard before resume → shared request/byte budget; popups/workers blocked
                     desktop / popup / mobile → peer source settings cards + source_name labels
                     macOS deployment → automatic Ego setup → native handshake → on-demand startup
                     Windows Beta install → Authenticode → headless Ego → native Node parent PID + image check
                       → authenticated loopback → shared workflow and takeover
                     Explicit host routing → private network.json → system manual proxy rules + exact direct hosts on cold start
                     Committed parsed DOM stable 8s / complete DOM stable 1.5s → unchanged extraction/scope verification
                     Preparation complete / last session closed → shared 120s idle grace → stop only without session leases; CLI exit cleanup
                     Managed opening timeout → cleanup → idle-only managed host restart → one retry with saved task identity within original total budget
GitHub official REST API → public repository search/ranked/latest → raw text-card candidate
GitHub account scope: PAT `/user` verified > explicit public username accepted
                    → durable id mismatch pauses personal bootstrap only
                    → public starred repositories → favorite events → guided init
extension-online periodic re-pull: explicit opt-in → presence + profile/init/config gates → persisted round-robin
                                 → one active bootstrap across seven periodic task tables → EventHub → extension
Douyin source supply: daemon presence gate (explicit manual call bypasses it)
                     → one shared plugin-cycle wait budget → terminal dy_task → pending_eval
                     absent → zero enqueue; timeout/error/budget → bounded retry floor

cover display: UI → main API pooled internal HTTP → image service
                  (or in-process coordinator when service is unavailable)
cover bytes: foreground + background prefetch → coordinator(total 10 / bg 8, foreground priority)
             → disk cache hit / singleflight miss → allowlist + public DNS + pinned IP/TLS
                                                  → atomic original disk cache
foreground display only: original bytes → bounded 640px rendition LRU (128 / 16 MiB) → UI

Instagram manual replenish → producer/task locks + quota/budget → topic/creator
                          → explicit bounded eval/copy → usable supply or refresh.failed
dialogue entries → app-stable execution lease(max active 1; reload pause/drain)
  durable dialogue → confirmation entry(pending list / cards)
                 → chat_turn(reply_to_turn_id + payload + fixed turn time)
                 → server-frozen DialogueTurnBinding → pending SQLite
                 → rowid-ordered durable reply worker → SocraticDialogue(queued)
                 → visible completion CAS
                   transient/cancel → pending + bounded in-place retry; explicit invalid → failed CAS
  direct chat/probes → same lease through response + ctx-dependent side effects
  desktop main chat → share pending skills check → restore session + skill or use legacy stream
  chat agent loop (「聊一聊」) → POST /api/chat/agent/stream → API-owned durable producer
                 → session metadata.persona → turn-frozen agent_persona (expression only)
                 → same dialogue lease + terminal-state recheck → session-local context + bounded saved notes + skill tools + persona + AgentLoop
                   → dispatch limit per turn → whole source links and decoded character offsets for paged text
                   → SourceScope (before link ingestion and tool execution)
                     → ResearchTurn → local collections / live platform connections / public web
                       → ResearchChannels → batches of ≤3 independent searches, one extension job per batch
                         → round-robin reads → turn-local documents by exact URL
                           → native posts / timed captions / catalog / optional resumable local speech
                           → classified channel failure + explicit query + permitted scope
                             → same-platform archive: body > description; unverified even on follow-up
                           → bounded excerpts and provenance → citations or explicit gaps
                       → compare cited documents by source → repair once or return evidence and gaps
                       → purchase decisions → per-model specs + independent review + current offer → budget comparison
                     → shared tool events → source excerpts + optional caption track → TXT/SRT on desktop / mobile / popup
                 → public web search / URL reader; note CAS writes / approval-gated deletes
                 → raw user intent + ToolTextGuard(delta/final) + explicit named-call evidence
                 → missing evidence / protocol-only reply → one corrective attempt
                 → third identical read plan after two unchanged successful rounds → tool-free summary
                 → append payload.agent_events → SSE subscriber (disconnect keeps producer running)
                 → completion CAS + learning/effects; repeated turn → persisted event replay
                 → hard_write call → ApprovalStore pending card → approve endpoint re-dispatch → config_update_hook → settings apply queue / last-good + ledger audit
                   → five known agent knobs only: replace loop; other changes: drain owners + rebuild
                 → start_background_task confirm → POST /api/chat/tasks
                 → read-only AgentLoop(caller=agent.task, interactive lane) → steps → agent_tasks
                 → terminal report → agent_task_summary durable turn in source session
post-reply learning/object settlement (independent of durable reply backlog)
                 → typed settlement queue[all 11 declared kinds] → one actual worker + guard
                 → pending≤3 → user open(no cooldown) | system 12h+object 72h
                   → confirmation INSERT → attached user INSERT (created_at,rowid)
                 → one context digest → prompt/history/event/learn/settlement provenance
                 → anchor snapshot(kind + ref + generation) → existing insight extraction
                 → kind×relation matrix ┐
                 → hypothesis card action ┴→ frozen snapshot → worker-only apply
                   action≤1s: completed → 200 | blocked → 202 processing
                              └→ popup/mobile/desktop GET poll 1/2/5s, deadline 30s
                   pending open busy → 503 dialogue_busy/Retry-After → UI auto-retry ≤25m
                   active clarifying → only current holder; hide in sessions already showing it
                   confusion object failure → replay_queue(max 5, head-fenced) → 12h recovery
                   → lightweight ref winner receipt
                   → event → object → derived → rebuild-marker → applied
                   → publication-only retry → cross-session projection → exact-generation release
                   → stable-key audit observer (failure does not block applied)

degraded registry → provider-free ping(degraded) → static /web | /setup | /m
                  ├─ GET/PUT config → restart runtime
                  └─ skip hydration; recommendation / discovery / profile APIs stay 503

reshuffle HTTP → temporal review-hold / expiry retirement → PoolServeSnapshot → isolated serve DB worker/read transaction
               → greedy / incremental MMR → feedback check → style tie-break → optional near-tie platform swaps and spacing
                 (prepared embeddings and similarities stay within the batch)
               → final temporal recheck + short atomic recommendation+shown write
               → current-card exclusions + durable seen_items are mandatory guards
               → non-empty success records one neutral reshuffle event, never N dismisses
  PC Web platform tab → optional source_platform (additive, canonical)
                      → platform-scoped candidates, no cross-platform floor
                      → same curator / MMR / diversity / persist path
  platform-availability → isolated read of the canonical available set
                        → {total_available, by_platform}; total == sum(by_platform)
pool maintenance → isolated maintenance DB worker → ≤50 mutations/transaction
                 → commit/release lock → unchanged skip / 10m safety sweep
```

独立 `decision/` 与 `[llm]` 凭据和路由隔离。默认关闭的 `[director]` 接通 Jev 逐对、
Agent+Jev 修补、Agent-only 三策略，`[discovery.semantic_filter]` 独立控制过滤。
三策略共用屏 brief／事件证据／软角色策略：先定本屏任务，再比较每对的增量价值和整屏覆盖。
Jev 每步一次联合选择 pair + role；Agent 先判断有用供给，再规划具体多屏目标，修补带上原角色与剩余草稿。
Agent 模型 seam 使用本次 `c0..` 短引用，只还原所选／遗漏，不翻译证据引用；所有既有校验仍执行。
首次 JSON／结构／引用／覆盖不合法时至多纠正一次，总调用 ≤2，共用原默认 20 秒 deadline；
用量累计、网络／超时不重试，无新配置、不提高生产预算。生成建议 completion 在先，旧 JSON 键顺序仍兼容。
Agent 预排 → 目标覆盖／合法短尾校验 → 初始 completion 留痕；修补不机械补满语义短尾。
提前停排必须说明遗漏候选并通过剩余硬可行性检查；仅给定前缀的验证，不证明语义质量或全局最优。
角色不是固定比例或硬配额，整屏自检是模型指令；程序仅报告规范化标题重复，不认证语义质量。
最多 40 张 shortlist、20 张屏、3 屏预排是工程上限；模型提案经 fresh eligibility / fencing / CAS
后整屏提交，实际可见 ACK 才计曝光，点击与明确反馈精确关联批次。三端和 CLI 接通协议，
模式设置使用 TOML，未增加图形探测或安装依赖；未实测真实模型质量。见
[决策模块](modules/decision.md)、[导演运行时](modules/director.md)及[设计](plans/2026-09-26-director-jev-modes.md)。

可选 `run_director_live_e2e.py --real` 用源库只读 backup 与白名单 memory 副本，经真实 loopback TCP
HTTP／SQLite／Soul／Luna 验收；测试反馈只写临时副本，报告只留安全结构数据。关闭 ASGI lifespan，
不覆盖 discovery、长期学习、后台恢复或 Jev；`--serve` 仅供临时浏览器检查，启动成功不代表验收通过。

应用内 Tailnet 的产品边界是“让电脑端应用本身成为一个 tailnet 节点”，而不是要求电脑全局
开启 Tailscale。`[tailnet].enabled=false` 保持默认；开启时 CLI / 桌面入口在 uvicorn 外层托管
Go helper。桌面安装包随包携带 helper，源码 checkout 通过 Go 1.26.6 显式构建，Docker 首版
不内置。节点状态保存在 `data/tailnet/` 并排除跨机器迁移；首次登录可走浏览器 URL。桌面 Web
和浏览器插件的通用设置可单次提交 Auth Key，或 OAuth Client Secret + 已授权设备 tag；API
字段 write-only 且只允许真实本机 transport，凭据以私有权限暂存到下一次启动，经 stdin 交付
后删除，不进入 config / argv / status / 日志。无人值守环境仍可从父进程注入并优先于暂存输入。
OAuth helper 注册为持久、预授权、tag-owned 节点。helper 只监听用户
tailnet、固定连接 `127.0.0.1:<本次入口有效端口>`；该端口通常来自 `[api].port`，也跟随
`start` / `serve-api --port` 和桌面 `OPENBILICLAW_PORT` 覆盖，所以 API host 需为
loopback/localhost/wildcard，失败只降级远程入口。配置优先级依次为显式 Tailnet 环境变量、
local、base；入网凭据 / helper path 仅为 runtime-only。本功能不配置 Tailscale Funnel / Serve，不承诺
浏览器扩展可直接使用 `http://100.x`；首版远端消费面只包括已内嵌 tsnet 的 Android / iOS 原生
App，不包括 Web / Linux / macOS / Windows Flutter 构建，且建议叠加 API 密码门禁。helper 构建
会移除 Tailscale logtail 上传和未用的管理 Web UI，但控制面 / DERP 的隐私边界仍保留。

Durable agent stream 的执行任务归 API application；HTTP 断连只结束 SSE 订阅，原执行继续并逐事件持久化。稳定对话 lease 内重读 turn 终态，完成请求重试直接回放，避免重复调用模型和工具；应用关闭后仍 pending 的 turn 由 durable worker 恢复。短期上下文按会话隔离，长期记忆共享，回复目标 binding 贯穿 prompt 与学习。

对话回复与其后的 11-kind learning/settlement 是相邻但独立的 lane：Web/API durable runtime
先由 app-owned 单 worker 按 `chat_turns.rowid` 领取 pending，再在稳定
execution lease 内使用 `SocraticDialogue(queued)`；成功写入 user+agent 历史并用
`WHERE status='pending'` 发布一次 completion CAS 后，同步
提交 typed `learn`，由唯一 `DialogueSettlementQueue` worker 在线内 await
`learn_from_dialogue`；CLI/OpenClaw 只在两个兼容构造点使用 `legacy_direct`，保持
既有 detached direct learning，位于 queue/guard 外。其余 10 个 typed kind 的
卡片四动作、锚建立/释放/恢复、普通 chat settles、探针/疑惑 reply/open/replay、
GET reconcile 与 legacy façade 也已全部接入同一个 production dispatcher/worker；
protected mutation 只允许 actual worker Task；嵌套 settle 沿该 task 的调用栈直调
`_apply_*`，不 submit、不 inline dispatcher，也不存在 child 临时授权。继承 context
的 active/detached child 对 mutation 与递归 admission 均 fail closed。
队列 job 不持久化：action 本地等待 1 秒后按需返回 202，popup/移动/桌面在 30 秒内读取
durable turn，重启丢 job 时允许同 action 重新提交；不增加 job table 或恢复 scanner。
pending-open 是更严格的 required local transaction：长 LLM job 占住 worker 时不先
admission，而返回 `dialogue_busy` 让 popup/移动/桌面带等待态自动重试；热重载保持 admission
直到队列 idle，再原子 pause/revoke，25 分钟安全窗覆盖 20 分钟 provider timeout。
两条学习路径都使用 task-local bypass 跳过 background admission、保留 total gate，
避免空库存反向阻塞纠偏。若学习真正新增长期避雷项，则在偏好落盘后立即复用共享
dislike writeback，精确清池与后续语义精判不等待完整画像重建。provider、限流、配置、
失败/超时与取消都会回滚临时用户历史并保持 durable `pending`，在队头原位有界退避；
只有显式空/无效响应才持久化安全错因与 `failed / reply=""`。桌面 Web 的推荐、
runtime 与次级 hydration 是独立分支；已有卡片的后台恢复跳过可能补池的推荐 GET，
只同步 runtime / 库存状态，空列表或明确手动刷新才读取推荐快照。

```
LAN clients ─ HTTP（默认）────────────→ IPv4 0.0.0.0 + IPv6 [::] listeners → one uvicorn / FastAPI app
public clients ─ HTTPS（可选）→ Caddy :443 ─ shared-loopback HTTP ─────────────────────────────┤
trusted LAN ─ HTTPS（可选）──→ TLS Proxy :8443 ─ loopback/Compose HTTP ───────────────────────┘
native Android/iOS App（内嵌 tsnet）→ tailnet → app-owned Go tsnet helper :effective-port
                                                   └─ fixed loopback HTTP → 127.0.0.1:same-port ─┘
local Desktop Web / extension Settings → write-only /api/config → private bootstrap → stdin ─┘

┌──────────────────────────────────────────────────────────────┐
│                  用户交互层 (浏览器插件)                        │
│  ┌──────────────┐  ┌──────────────┐  ┌─────────────────┐    │
│  │ 统一行为采集   │  │ 推荐展示 UI   │  │ 对话/确认入口    │    │
│  │ Adapter: B/XHS│  │ (LUI 界面)   │  │ (durable turn) │    │
│  │ +DY/YT/X/ZH   │  │ +真实可换数   │  │                │    │
│  │ +停留满意度   │  │ +文字卡渲染   │  │ 待聊列表/卡片   │    │
│  └──────────────┘  └──────────────┘  └─────────────────┘    │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ bili/xhs/dy/yt/zhihu/reddit/linuxdo/v2ex/weibo/instagram 任务调度 + 源开关/比例配置（后台 tab / 初始化导入 / 配比建议）│ │
│  │ Instagram: local claim / progress / outbox → 同 claim 重启恢复 → ACK 后清理；丢 tab 明确 failed / partial │ │
│  │ Instagram init: form + PolarisViewer → native Likes Bloks / saved+following GET（只返回白名单数据） │ │
│  │ 微博任务仅在显式 guided init 运行：同源只读导入收藏、关注、mentions；不上传 Cookie、不采集普通行为 │ │
│  │ GitHub 仅显示配置/状态/init/文字卡；官方 REST 调用全在后端，不加入扩展任务或权限 │ │
│  │ XHS 自动任务：source/scheduler 领取门 → SQLite 节流/风控冷却 → 关闭/限流时不再开任务 tab │ │
│  │ XHS search：inactive tab → MAIN 搜索响应归一化 → isolated replay / DOM 兜底          │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ runtime-stream 20s idle 心跳 + B站/抖音/X Cookie 请求与扩展回传│   │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ 扩展捕捉 E2E：run -> runtime-stream -> 入口归位 -> DOM 操作 -> /api/events │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │普通 events/推荐点击 → generic durable cursor ─┐      │   │
│  │内容 feedback → content_feedback cursor ───────┴→ atomic buffer+cursor checkpoint│ │
│  │首启 fence+task admission→listener；后台 owner→tick_if_buffered│ │
│  │反馈达标 → 偏好分析可用空池闲置名额，补货优先，仍计预算│ │
│  │热重载 pause/drain/recover→rebind；周期画像维护→tick       │   │
│  │对话 → typed settlement worker → learning；旧反馈批仅 false 回退│ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ delight / interest.probe / avoidance.probe 主动推送（含probe_mode）│ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ 后台 LLM 请求暂停配置（设置页调度区 + presence gate）          │   │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ 开机自启动开关：/api/autostart-status + apply（本机可写）     │   │
│  │ CLI / 冻结桌面入口 -> runtime.autostart.reconcile -> OS 登录项│   │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ 配置离线缓存 + 降级模式静态恢复 UI（/web /setup /m，保存后原地恢复）│   │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ 手机版二维码：桌面/插件 -> 同 scheme /api/qr-info -> /m      │   │
│  │ App 相机/截图本机识别；手机网页保留代理前缀访问 API/资源/WS  │   │
│  │ 跳过 /api/health readiness / embedding probe                 │   │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │封面：proxy前台 + refresh预取 → app-stable 4/3优先lane → singleflight│ │
│  │     → 白名单 CDN → tmp+fsync+replace cache → UI              │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ 海外网络：config/UI -> direct|system|custom -> LLM/YT/GitHub 来源/更新/统计 │   │
│  │ 公开 Feed → network 路由 → 本机 DNS / 代理 DoH → 固定 IP → robots │   │
│  │ 国内客户端保持独立直连；微博 httpx trust_env=false，不消费海外路由策略 │   │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ API Auth Gateway（可选）：/api/* 密码门禁中间件             │   │
│  │   本机/扩展免登录 · LAN/远程需密码 · auth_epoch 撤销         │   │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ 推荐点击：content_id/url/source_platform -> source-aware click signal │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │30天历史：click events + recommendations + saved_item_removals│ │
│  │ -> /api/content-history 三分类分页 -> 插件/移动/桌面 lazy 封面 │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ durable chat：session=popup -> 插件/移动/桌面；主历史含 probe 聊天 │   │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ 推荐/探针反馈：即时 UI -> 10s 可撤销 -> event commit/HTTP 200 -> 5s owner │ │
│  │ 对话/反馈新增长期避雷 -> shared dislike purge -> purged_by_dislike │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ runtime status：available/raw/pending 库存 -> 插件/移动/桌面 │   │
│  │ 补池：available-by-source deficit + raw-material headroom     │   │
│  │ 推荐消费池后：ServeResult 扣减快照 -> 精确异步复读 -> 三端收敛 │   │
│  │ 桌面已有卡片后台恢复：跳过可能补池的推荐 GET，只同步库存状态 │   │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ 画像编辑：编辑面板 -> /api/profile/edit -> 覆盖层（插件/移动/桌面三端） │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ 引导初始化：来源 + 前置清单 -> /api/init；微博经 heartbeat/uid，GitHub 经 username/PAT 导入公开 Star │ │
│  │ 待确认内容画像 + 已有觉察/洞察快照 -> 完整画像提交              │ │
│  │ 完整画像提交 -> 发现/评估/表达 -> canonical ready              │ │
│  └──────────────────────────────────────────────────────┘   │
├──────────────────────────────────────────────────────────────┤
│                      Agent 核心层                             │
│  ┌──────────────────────────────────────────────────────┐   │
│  │           Agent Orchestrator (自研)                   │   │
│  │   (任务调度 / 策略决策 / 多步推理 / 自省 / Skill 调度)    │   │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────┐ ┌──────────────┐ ┌────────────────┐      │
│  │ User Soul    │ │ Content      │ │ Recommendation │      │
│  │ Engine       │ │ Discovery    │ │ Engine         │      │
│  │ (词表画像+探针)│ │ (发现+待评估池)│ │ (排序+表达)     │      │
│  └──────────────┘ └──────────────┘ └────────────────┘      │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ 探针空位 → 按来源分配避雷候选 → 逐条校验 → 待确认池 │   │
│  │     PoolCurator + 双轴 fatigue + per-group 窗口 + 新兴趣放大保护 │ │
│  │     request_replenishment + 定时/手动补货 + B/XHS/DY/YT/X/Zhihu/Reddit/Linux.do/Bangumi/V2EX/Weibo/GitHub=5/1/1/1/1/1/1/1/1/1/1/1 │ │
│  │     raw断供 → 欠份额 producer 即时并行唤醒 → 真实新增计数 / 无产出阶梯退避 │ │
│  │ API CandidateEvalCoordinator: available + eligible copy-pending + evaluated -> 3×30 -> serial admit │ │
│  │ 服务失败 → 停发同轮请求 → 回收在途有效评分并报错       │  │
│  │ 主动取消 → 核对租约 → 按原顺序归队，保留复审退避       │  │
│  │ 直接发现 → 核对文字 → 同轮复用向量 → 唯一匹配才补类   │  │
│  │ 临时主题只用于选卡 → 原来源词进入补货、缓存和反馈     │  │
│  │ evaluator: time-neutral relevance + atomic grounded temporal evidence -> tri-state eligibility │ │
│  │ temporal policy: 1/14/60d review clock; versioned 120d TTL; deadline/terminal evidence expires; gaps fail-neutral │ │
│  │ OpenClaw refresh: first source/eval <=4 -> copy <=4/no split retry -> canonical subset; both hosts recover first │ │
│  │ delight: copy/topic ready + seen_items guard -> score/snapshot -> UI × writes seen ledger │ │
│  │ reshuffle: current IDs + seen_items -> retire/snapshot -> greedy or MMR selection        │ │
│  │ classic feed -> optional platform swaps and spacing -> final recheck and atomic persist   │ │
│  │ maintenance worker: isolated connection -> <=50 mutations/batch -> commit/yield │ │
│  │     内容元数据：时长/互动/发布时间 -> candidates -> content_cache -> API -> 四端 │ │
│  │     Query inspiration cache: search preview -> inspiration/expansion -> keyword provenance │ │
│  │     InspirationKeywordPipeline: axis library learning loop (yield backfill/lifecycle) + breadth config │ │
│  │     LLM gate: scheduler + extension presence          │   │
│  │     Soul taxonomy: CATEGORY_VOCAB + category migration + homonym-aware consolidation │ │
│  │     Cognitive profile pipeline: 单对话锚(ref+generation) + 归属矩阵 + 台账 │ │
│  │       + 待聊≤3/主动零冷却/系统12h+对象72h/attached_to 去重             │ │
│  │       + frozen admission / worker-only apply / 轻量 ref winner / applied 投影 │ │
│  │       + confusions FIFO(≤5/队头 fencing/12h 补扫) + 冻结/held 重放 + 深层门控 │ │
│  │       (off/shadow 默认/enforce · 两接入点: 深层对话候选/soul 重建; 管线 VALUES·CORE 已封死) │ │
│  │     Event provenance: created_at 永不入 prompt · 无 timestamp = 时间未知 · 存量关注聚合成一行 │ │
│  │     Autostart: user login item + Ollama preflight/self-heal + Ollama.app runtime 校验 │ │
│  │     Bili DOM fallback + XHS/Douyin/YouTube/X/Zhihu/Reddit/Linux.do/Bangumi/V2EX/Weibo/GitHub producers: 按平台缺口独立补池 │ │
│  │     CLI discover --source douyin -> 同一正式 producer -> 统一关键词终态 -> pending eval │ │
│  │     Hot reload one-shots: interest/avoidance force_tick │   │
│  │     Probe arbiter: interest / avoidance 每轮最多推送一条   │   │
│  │     Interest probes: near 5 + challenge 3 独立 active 额度 │   │
│  │     Probe memory: domain / axis / distance + exploration buffer │ │
│  │     AccountSync: B站+X 账号增量 -> 48h 跨源去重 -> Pipeline │   │
│  │     Guided init: stage 3 full-profile commit barrier -> stage 4 discover/evaluate/copy/canonical verify │ │
│  │     Pool readiness: servable/raw/pending 统一库存口径       │   │
│  │     Atomic maintenance: canonical protected -> topic/source/raw -> invariant/rollback │ │
│  │     Source bootstrap seen-key guard -> Memory/Profile      │   │
│  │     Extension-online re-pull -> seven periodic bootstrap tables (global serial) -> installed extension │ │
│  │       -> staged durable ingress -> atomic seen keys (5000/source) -> terminal │ │
│  │     Profile overrides overlay: 用户编辑 -> profile_overrides.json │ │
│  │       -> get_profile()/sync_profile_files 读时叠加（抗画像重建）│ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ /api/saved/* -> membership 先提交 -> native_save_tasks/items 快照 -> router │
│  │ -> BilibiliNativeSaveAdapter（收藏夹/稍后再看）-> durable task-item poll │
│  │ 六平台 adapter -> ExtensionNativeSaveBroker -> extension_native_save_jobs -> native_save multiplex │
│  │ extension_native_save_jobs -> /api/sources/<slug>/next-task -> installed extension                │
│  │ exact OpenBiliClaw / YouTube Watch Later targets -> authenticated safe task-result                 │
│  │ trusted-local extension E2E exact auth -> single saved sync item -> six-field safe callback        │
│  │ -> /api/sources/{xhs,dy,yt,x,zhihu,reddit}；unsupported_adapter_missing 可重试 │
│  │ 微博/GitHub membership 仅本地：无 native adapter / 站内写回；GitHub 不创建任何扩展任务 │
│  │ -> 插件/桌面/移动 saved UI；CLI config-show（自动同步默认关闭）    │
│  │ NATIVE_SAVE_EXECUTE/RESULT：tab-launch mutex（XHS exact manual 可越过）+ per-task deadline + bounded replay │
│  │ shared MV3 recovery barrier 在领取任务前清理全部 runner-owned orphan tabs       │
│  │ task tab 从 about:blank 起登记 owner，首次加载/重载均停普通 collector；删除失败保留 recovery owner │
│  │ 未观察到确认：abort+await mutation sender → fresh document READY/不同 ID → read-only verifier │
│  │ verifier 仅 exact execution 的 already_synced 可升级；exact terminal callback replay 幂等 ACK │
│  │ final/source URL 与 tab/task/item 严格关联；Reddit/X/YT/XHS/DY/Zhihu 6/6 已接 │
│  │ （fixture 全覆盖；2026-07-14 六平台 favorite + watch-later/fallback 真实终态均成功）│
│  │ Zhihu typed ID -> exact identity control/dialog -> OpenBiliClaw checked proof │
│  │ YT favorite 精确 OpenBiliClaw；重复 exact 行优先 checked/稳定复用；Watch Later 只认 WL │
│  │ unsupported_content_type 保持 local-only                         │
│  │ UI: pending + 空 task_id 可手动同步；非空 task_id / syncing 禁重复 │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │              Skill System (可扩展技能)                 │   │
│  │  [搜索] [浏览] [评论分析] [UP主追踪] [自定义...]         │   │
│  └──────────────────────────────────────────────────────┘   │
├──────────────────────────────────────────────────────────────┤
│           多源适配层 (SourceAdapter Protocol, v0.3.0+)         │
│  ┌──────────────┐  ┌──────────────────┐  ┌─────────────┐    │
│  │ 后端 API 来源 │  │ 登录态扩展任务桥   │  │ Web 来源    │    │
│  │ Bili/BGM/WB/GH│  │ XHS/DY/YT/ZH/RD   │  │ source_id   │    │
│  │ 官方/只读 HTTP│  │ Linux/V2EX/Weibo   │  │ workflows   │    │
│  │ + 各自 producer│ │ bounded task/result│  │ HTTP/浏览器 │    │
│  └──────────────┘  └──────────────────┘  └─────────────┘    │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ 知乎 / Reddit：共享执行槽 → 只读发现租约 / 回执 → 分支级待评估 │ │
│  │ V2EX / GitHub / Bangumi / 微博：各分支完成后立即提交候选     │ │
│  │ Web 抽取 → 完整 URL 身份 → 去重；原生平台 ID 保留           │ │
│  │ GitHub/Instagram init → 所选 producer → 评估/文案 → 可用库存 │ │
│  │ sources.platforms：十五来源 alias / strategy / URL host      │ │
│  │                  → 统一 pool accounting / viewed identity │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ DouyinProducer -> Service: search/hot/feed 独立终态 -> raw candidates │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ YoutubeDiscoveryProducer: 后端直连 yt_search/trending/channel │   │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ TiktokDiscoveryProducer: Web API 访客身份 feed/tag/user/search │ │
│  │ formal/inspiration → TiktokRequestState → shared pacing/429   │ │
│  │   (签名+curl_cffi, mode=auto 时 yt-dlp 兜底, 实验性)            │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ XAdapter + XDiscoveryProducer: 服务端 cookie 重放(twitter-cli) │ │
│  │   search / feed / creator + likes/bookmarks 共用源健康状态机 │   │
│  │   行为采集: 扩展 MAIN-world GraphQL tap + generic collector   │   │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ ZhihuDiscoveryProducer: 插件登录态 search/hot/feed/creator/related -> pending eval │ │
│  │   fetch-zhihu 只做 smoke；guided init 勾选知乎才进首版画像       │   │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ RedditDiscoveryProducer: rdt-cli 默认 + 插件 fallback search/hot/subreddit/related -> pending eval │ │
│  │ [network].mode -> X twitter-cli / Reddit rdt-cli·OpenCLI；插件 fallback 跟随浏览器网络设置       │ │
│  │   Reddit bootstrap_events: saved/upvoted/subscribed -> 首版画像信号 │   │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ LinuxdoDiscoveryProducer: 插件同源 GET search/hot/feed/creator/related -> pending eval │ │
│  │   bookmarks/likes/read_history -> favorite/like/view；Cookie/raw response 不上传 │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ BangumiDiscoveryProducer: 默认匿名 API search/ranked/latest；可选个人令牌读私密收藏(401降级) │ │
│  │   显式公开 username collections -> 首版画像信号；无 Cookie、无站内写入 │ │
│  │   扩展身份桥(bgm.tv/bangumi.tv): 上报公开 uid+用户名做零配置账号识别，非任务桥/无行为采集 │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ GitHubDiscoveryProducer: 官方 REST search/ranked/latest，仅 public repository │ │
│  │   匿名 discovery + 可选 PAT；公开 starred -> favorite init/on-demand │ │
│  │   无扩展权限/任务/Cookie/增量账号同步/native-save/站内写入 │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ V2EXDiscoveryProducer: 匿名 API/Feed search/node/tab/hot/latest；PAT 可选，401/403 降级匿名 │ │
│  │   有界 Topic 详情 + PAT Reply digest -> v2ex:<topic_id> 文字卡；Reply 不单独入池 │ │
│  │   四只读 scope + route/耗尽证明 -> staged ingress -> identity gate -> 账号分区 Node affinity │ │
│  │   首个 complete 收藏 scope 种基线；后续连续两次缺失 -> durable retract/restore │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ Dynamic Web: 原话预算 + chat prepare/trial -> approval -> source_id + 独立份额/间隔 │ │
│  │   Ego 草稿失败 -> href 证据／原范围结构候选 -> 一次重试 -> 结构修正审核实际样例 -> 验证后保存 │ │
│  │   用户链接模板 -> 页面内路径／参数布尔证据 -> 查询值仍脱敏               │ │
│  │   同容器重复行 -> 有界共享结构证据 -> 避免固定单条内容编号，保留过滤条件 │ │
│  │   同站多个 versioned workflow -> HTTP Feed/Ego Lite -> ordinary eval/pool │ │
│  │   全合成 DNS -> 有界 DoH 验证；HTTP 固定公网 IP，Ego 仅预检、原出口不变 │ │
│  │   失败阈值／人工处理 -> SQLite 转移记录 -> API 异常事件流；恢复保留历史 │ │
│  │   独立新来源 -> 独立 task space 会话；profile Cookie 共享、显式会话可复用 │ │
│  │   人工登录 takeover/resume；desktop/popup/mobile 平级来源卡 + source_name │ │
│  │   自有交互 iframe -> 恢复前守卫 -> 共享请求/流量预算；弹窗/worker 拒绝 │ │
│  │   被拒验证框 -> 有界域名选项 -> Web/原生逐域确认；普通广告不授权     │ │
│  │   macOS 自动准备 / Windows Beta 手动安装 → 原生握手 → 按需启动    │ │
│  │   显式域名路由 → 私有 network.json → 系统手动代理 + 精确域名直连 │ │
│  │   准备完成 / 末个会话关闭 → 120 秒保温 → 租约保护回收；CLI 退出清理 │ │
│  │   托管初始只读打开超时 → 清理 → 原总预算内复用身份重试一次         │ │
│  │ Legacy HTTP recipe: URL probe -> draft -> explicit add/create_source approval │ │
│  │   feed/sitemap/listing -> exact-origin + robots + DNS pin -> shared eval │ │
│  │   token-fenced lease + state/seen；此兼容路径不支持登录/JS/任意 crawl │ │
│  │ InstagramDiscoveryProducer: optional-session topic/creator → canonical public media → eval │ │
│  │   liked/saved/following → like/favorite/follow；sessionid 只作 bool，账号由 current-user 正证 │ │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ Cookie/登录态、runtime-stream presence、任务持久化/claim、seen-key 去重 │ │
│  └──────────────────────────────────────────────────────┘   │
├──────────────────────────────────────────────────────────────┤
│      模块路由 → LLM 实例链 → Provider 适配 + Embedding（独立双层缓存） │
│  配置恢复草稿（正常/降级）→ probe 临时 registry / 精确实例 GET /models（不写盘）│
│  ┌──────────────────────────┐  ┌────────────────────────┐   │
│  │ OpenAI / Claude / Gemini │  │ EmbeddingService       │   │
│  │ DeepSeek / Ollama /      │  │ L1 内存 + L2 SQLite    │   │
│  │ OpenRouter / OrcaRouter  │  │ Ollama bge-m3 兜底可选  │   │
│  │ Requesty / API Route     │  │                        │   │
│  │ Cheaper Inference        │  │                        │   │
│  │ OpenCode Go              │  │                        │   │
│  └──────────────────────────┘  └────────────────────────┘   │
│  可选视觉 / 弹幕预热：质心、关键帧、完整 document embedding；endpoint provenance + stable slot retry │
│  Local embedding: auto GPU → runner failure → CPU → validated vector      │
│  Desktop bundle: official Ollama.app runtime (ollama + runner dylibs/assets) │
│  LLMService caller bucket → inherit global chain / custom chain │
│    └→ OpenAI retries + final usage → ledger → daily spend     │
│  cognition named views → task gate: awareness_confusions compact; others legacy │
│    └→ token diet: preference packing + weighted recent/judged/relevant/important insight≤40 → full merge │
│  discovery evaluator: text + metrics + optional compressed cover image input │
│    └→ embedding prefilter shadow → privacy-safe decision → raw score/admission join → read-only gate │
│  OpenAI auth_mode: api_key / experimental Codex ChatGPT transport│
│  结构化 JSON helper: wrapper / fenced / JSONL / schema echo / MiMo 容错 │
├──────────────────────────────────────────────────────────────┤
│                    多层网状记忆存储                             │
│  ┌───────────┐ ┌─────────────┐ ┌────────────┐ ┌─────────┐  │
│  │ 核心记忆    │ │ 情景记忆     │ │ 语义记忆    │ │ 工作记忆 │  │
│  │ (JSON)     │ │ (SQLite +   │ │ (知识图谱/  │ │ (内存)  │  │
│  │ Soul+偏好   │ │  向量索引)   │ │  JSON)     │ │         │  │
│  └───────────┘ └─────────────┘ └────────────┘ └─────────┘  │
│  SQLite: events(inferred_satisfaction) / seen_items(views+saves+snapshot)   │
│          discovery_candidates → relevance + temporal eligible/review_due/expired admission │
│          evaluator_prefilter_shadow_audit (30d / 20k bounded, no raw content) │
│          eval_scorer: llm / shadow(LLM authoritative) / learned hybrid │
│          evaluator_learned_scorer_shadow_audit (30d / 20k bounded, no raw) │
│          discovery_keywords → 24h safe cross-digest pending reconcile (0=hard expiry) │
│          admitted pending copy → bounded copy-ready watermark → serve/refill │
│          discovery_keywords(+cohort gate) / discovery_inspiration_*│
│          content_cache(item_key; review_due → temporal_review_hold; expired → stale) │
│          recommendations(item_key) / chat_turns / card_settlements / avoidance_state          │
│          saved_items/memberships/native_save_states + durable task ledger │
└──────────────────────────────────────────────────────────────┘
```

### 3.1 视觉 embedding 与候选预热契约

推荐的可选视觉链路由封面视觉加成（P1 cover）、用户视觉画像质心（P1 profile）和视频关键帧
（P3）组成；弹幕是独立的纯文本 P2 信号。`keyframe_enabled` 单独开启时，只要多模态
embedding 可用，仍会构建 P1/P3 共用的视觉质心；P1 cover bonus 仍只由
`visual_profile_enabled` 控制。

所有持久化向量都带 embedding provider / model fingerprint 与维度。质心命名空间、关键帧
sampling signature（包含算法版本与 `keyframe_max_frames`）或维度变化时，旧行视为待重建；
弹幕已有摘要时优先重嵌入，不重复抓取源数据。关键帧和弹幕 fetch / parse / embed 结果区分
`success`、确认的 `no_data` 与 `transient_failure`，只有安全成功条件才写完成状态，瞬时失败
保留下一轮重试资格。

预热只处理当前 fresh、可服务候选池，并使用 `keyframe_fetch_limit` / `danmaku_fetch_limit`。
`danmaku_max_chars` 控制完整摘要的 document embedding/cache 输入，不静默截断固定前缀。跨
平台 bonus 以 0 为固定点，正负两侧分别按平台内极值缩放；0、缺失和全零保持 0，禁止凭空
生成相反符号。离线视觉报告必须镜像生产评分。

远程浏览器扩展认证独立于平台登录态：管理员通过 CLI 生成设备密钥，后端只保存摘要；扩展向 `/api/auth/extension-token` 换取短会话。普通 HTTP 使用 Bearer Header，WebSocket 与图片代理只携带短会话 query。该能力默认关闭，撤销设备密钥会使全部现有会话立即失效。

可选 HTTPS 只增加传输入口，不改变 FastAPI 业务数据流。公网域名 Docker 部署叠加 Caddy
overlay：自动证书、REST / WebSocket 反代、shared-loopback upstream、宿主机 `8420` 仅 loopback，
并让 Uvicorn 只信任 `127.0.0.1` 的 forwarded headers。LAN/self-managed TLS Proxy 则要求
Web Origin 与 Host 的 host+port 精确同源，Chrome/Firefox 扩展 Origin 走现有扩展认证契约；
代理把 TLS cookie 标为 `Secure` 并转发真实 WebSocket。其证书生成使用 `[tls]` extra 的
`cryptography`，首次远程部署必须显式给出访问 IP/hostname SAN；缺少远程 SAN 时只承诺
localhost。两个入口互斥，默认 HTTP 不变。

---

可选关键词 grounding：在 `[discovery].inspiration_search_backends` 中加入 `parallel`；默认链不变，见 [Discovery](modules/discovery.md#可选-parallel-grounding)。也可加入 `keenable`，见 [Discovery](modules/discovery.md#可选-keenable-grounding)。

```text
query inspiration → configured provider chain
                  ├ optional Parallel Search MCP ← title / URL / excerpts  ← https://search.parallel.ai/mcp
                  ├ optional Keenable Search API ← title / URL / snippets  ← https://api.keenable.ai/v1/search/public
                  → keyword grounding (no direct recommendation-pool writes)
```

## 4. 技术选型

| 模块 | 技术方案 | 说明 |
|------|---------|------|
| 编程语言 | **Python** (后端) + **TypeScript** (插件) | 后端 AI 生态 + 前端插件 |
| LLM 接入 | **多模型**：OpenAI / Claude / DeepSeek / 本地模型等 | 全部支持，优先效果 |
| B 站交互 | **API 优先** (bilibili-api-python)（实际实现使用自研 `BilibiliAPIClient`，不依赖此库）+ **agent-browser** (浏览器操作) | API 快速高效，agent-browser 补充复杂交互 |
| 浏览器操作 | **[agent-browser](https://github.com/vercel-labs/agent-browser)** | Vercel 的 AI Agent 专用浏览器 CLI |
| 浏览器插件 | **Chrome Extension** (Manifest V3) | 行为采集 + 交互 UI + LUI |
| 可选 HTTPS 入口 | **Caddy Docker overlay** + **Python stdlib TLS Proxy / cryptography `[tls]` extra** | 默认关闭；公网域名自动证书，或 LAN/self-managed 本地 CA/SAN，两种入口互斥 |
| Agent 框架 | **自研轻量框架**，按需扩展 | 灵活可控，支持 Skill 系统 |
| 记忆存储 | **SQLite** + **向量索引** + **JSON** | 分层存储，匹配不同记忆类型需求 |
| 任务调度 | **asyncio runtime loops** + `[scheduler]` 配置 | 按前端可换候选缺口、raw-material headroom、行为阈值和策略间隔执行内容发现；pending raw 评估有独立 loop；推荐 serve 与 pool maintenance 使用分离的单线程 SQLite worker，维护按 ≤50 行事务分批让锁；不依赖 cron |
| 运行模式 | **本地运行** | 用户自己的电脑上执行 |

---

## 5. 版本规划

### v0.1 — MVP：最小推荐闭环

> **核心目标**：证明"深度理解用户 → 主动发现内容 → 有温度地推荐"是可行的。

- [ ] 项目骨架搭建（Python 后端 + Chrome 插件 + 配置管理）
- [ ] B 站 API 接入 + agent-browser 集成
- [ ] 浏览器插件 MVP：基础行为采集（点击/浏览/搜索 + 页面快照）
- [ ] 多层记忆架构基础版（事件层 + 偏好层 + 灵魂层）
- [ ] 基础 Soul Engine：从行为数据中构建初步人格理解
- [ ] 基础内容搜索与推荐
- [ ] 插件内 UI：查看推荐、提供反馈、基础对话
- [ ] 多 LLM 支持框架

### v0.2 — 更深层的理解

- [ ] 完整行为采集（微行为、DOM 上下文、浏览路径）
- [ ] 完整五层记忆架构 + 网状关联 + 自我编辑能力
- [ ] 苏格拉底式深度对话（追问/假设/确认/调整）
- [ ] 多策略内容发现（相关推荐链、排行榜、评论区挖掘）
- [ ] "发现惊喜"模式：跨领域探索
- [ ] Skill 系统 v1：内置 Skill + 自定义 Skill 支持
- [ ] 推荐质量自省和策略迭代

### v0.3 — 更好的体验

- [ ] 插件 UI 升级：丰富的 LUI 交互体验
- [ ] 情境感知推荐（时间/情绪/场景自适应）
- [ ] 定时自动发现和推送
- [ ] 记忆可视化（查看 Agent 对你的理解）
- [x] 配置页跨机器导出 / 导入可移植用户状态
- [ ] UP 主追踪和新视频提醒

### v1.0 — 成熟的开源工具

> 注：项目已确定为严格单用户设计，不再计划多用户支持。

- [ ] 多用户支持 + 配置系统
- [ ] 完善的安装和使用文档
- [ ] 插件商店发布
- [ ] 社区 Skill 市场
- [x] 跨平台内容发现（已落地 B 站 / 小红书 / 抖音 / YouTube / X / 知乎 / Reddit / Linux.do / Bangumi / V2EX / 微博 / GitHub / 动态网站来源及旧版公开 Web recipe，后续继续扩展更多 adapter；来源与执行环境的真实验收状态以各自 ledger 为准）

---

## 6. 设计原则

1. **灵魂优于标签** — 理解一个人，而不是给他贴标签
2. **有温度的表达** — Agent 的每一次输出都像朋友在说话
3. **主动追问和假设** — 不等用户说，主动猜测并验证
4. **用户掌控权** — 用户可以查看、修正、引导 Agent 的理解
5. **隐私本地化** — 所有数据和计算在本地；用户可导出可移植状态，但迁移包含明文敏感信息，边界必须显式可见
6. **开放可扩展** — 通用开源设计 + Skill 系统

---

*文档版本: v0.3 | 日期: 2026-08-09 | 状态: 持续更新*

TikTok 封面：`image_cache → DoH 解析/公网地址验证 → IP 固定（保持 Host/SNI 与 network 代理）→ 有界缓存`。

## macOS 构建分发补充

桌面打包 → Developer ID 内层/应用签名 → Apple 公证并附票据 → ZIP/DMG → DMG 签名、公证和 Gatekeeper 检查；正式 DMG 拖入 Applications 安装。此构建链不改变 §3 的运行时数据流。详见[架构分发链](architecture.md#macos-分发构建链)与[打包接口](modules/packaging.md)。


中继使用独立部署的 `sponsored_relay.py`，不是用户私有 API 的公开代理。服务端只接收已签任务契约；客户端沿用工具解析、模型切换、流中断和向量校验。官方中继地址尚未配置时，发行包保留本地兼容模式；地址验证后切换 `runtime/relay_release.py`，打包门禁拒绝混入旧 Key SDK。历史元信息修复从同平台同 ID 的已存证据补空字段，冲突和无证据字段保持未知。[部署与威胁边界](sponsored-relay.md)。

请求预算数据流（2026-11-08，待发布）：`llm.timeout → LLM 注册表 / 免费适配器 → Rust IPC timeout_ms → HTTP 剩余预算`。初始化根据注册表预算计算阶段期限；组件边界和签名模型输入不变。
