# 灵魂引擎

## 已确认的长期兴趣轮换（离线原型）

如果每天只轮换一个主题，48 个主题至少需要 48 天才能各轮到一次。只看近 30 天记录，会让第 31 天刚满窗口的主题和从未轮到的主题并列。若总是按确认月份数打破平局，后面的主题可能一直排不上。上游能提供完整历史时，原型按真实等待天数调度。确认月份数只用于等待时间相同的情况。

```text
明确授权的主题 − 撤回和禁用项 → 按主题去重确认月份
完整覆盖历史 + 本轮可用性     → 按等待天数、确认月份数、主题 ID 排序
已过滤的候选和固定前缀        → 最多前移一项，其余相对顺序不变
```

### 离线接口

| 函数 | 输入和行为 |
| --- | --- |
| `evidence_months(active, references, excluded=(), *, revoked_at=None)` | `active` 仅包含用户当前明确授权的主题，`excluded` 优先。确认日期接受有效的 `YYYY-MM`、`YYYY-MM-DD` 及带日历日期的 ISO 时间戳。时间戳沿用记录所在时区的日期。无有效记录的授权主题保留空集合。重新授权时，`revoked_at` 传各主题最后撤销日，只计严格晚于该日的确认。撤销当月仅有月份的记录忽略，撤销日格式无效则报错。 |
| `rotation_order(months, recent, *, unavailable=(), complete_history=False)` | `recent` 传入主题 ID 和距覆盖的天数，重复时取最近一次。完整历史传 `complete_history=True`，缺席代表确认从未覆盖，排在有记录的主题之前。默认保留 #387 的 30 天窗口，忽略负天数，缺席和超过窗口的记录仍按 30 天并列。历史不明要显式传 `(id, None)`，与冷却或不可用的 `unavailable` 主题一起跳过。完整模式跳过未来记录对应的主题。 |
| `promote_one(items, keys, order, *, fixed_prefix=0)` | 上游先做平台、质量和负反馈过滤。保留固定前缀，跳过前缀已包含的主题，按轮换顺序将首个可用主题的第一项移到前缀之后。无可用项时保持原顺序。 |

运行 `python -m pytest -q tests/test_memory_rotation.py`。合成测试以 48 个持续可用的主题、每天模拟一次成功覆盖、完整历史为条件，连续三轮检查每轮每个主题各出现一次。另以 100 个同等证据的主题回放 120 天，默认窗口覆盖 30 个，完整历史覆盖 100 个。截断历史、供给中断或持续新增主题时，不承诺相同的最长等待时间。

### 旧版画像兼容性

本原型不要求迁移或回写旧版画像，沿用 `memory/soul.json`、`memory/preference.json` 和 `memory/discovery_runtime.json` 的原有格式。旧画像缺少生命周期字段时仍按 `state="active"` 读取。这个字段描述兴趣的生命周期，轮换所需的 `active` 则由调用方单独提供，必须有当前明确授权。仅凭旧的确认来源、历史反馈、浏览时间或出现次数，不能推断用户现在仍然授权。缺少可靠的覆盖历史时，保留默认窗口或显式标为未知。

回归测试包含从 `backend-v0.3.0`、`backend-v0.3.182` 和 `backend-v0.3.241` 写入格式精简出的合成样本，覆盖缺少确认历史、缺少生命周期字段和已有归档状态。测试在临时目录检查兴趣字段往返、授权集合为空时不排入轮换、原 JSON 字节不变且不创建数据库。

### 设计依据与接入边界

借鉴 [信息年龄调度](https://arxiv.org/abs/1801.01803) 的最长等待优先策略。每次只分配一次机会，单独记录上一次成功覆盖时间。可用主题集合固定、每轮成功且按天轮换时，已服务的主题排到未服务主题之后。对不同成本或不断变化的库存不作全局最优保证。

在离线关键词规划回放中，从截断前的合格候选挑选。原窗口有四个位置时，调用 `promote_one(items, keys, order, fixed_prefix=3)[:4]` 只调整最后一位。前缀已覆盖的主题不再占位。该函数只重排，撤回、父级屏蔽和质量过滤应先应用到候选本身。历史导入、预览、曝光和用户确认是独立事件，不能互相推断。

先在关键词规划阶段离线回放，保持原预算和固定项。上游需统一主题别名、父子级撤销范围和时区，区分用户明确确认与浏览推断。分别统计近 7 天和 30 天的规划、关键词生成、候选入池、实际展示和反馈。抽样成功后未产出关键词的主题可暂时冷却，不能算作已经展示。

轮换函数和合成测试不读取账号或聊天，不接入线上推荐、持久化、模型调用或客户端。

## 日常账号同步历史关注分流（issue #381，待发布）

| 已实现能力 | 公共接口与行为 |
| --- | --- |
| 原始行为时间分流 | `event_provenance.py` 公开共享常量 `INIT_RECENT_EVIDENCE_WINDOW`（90 天）与 `SOURCE_TIME_CLOCK_SKEW_TOLERANCE`（10 分钟时钟偏移容忍）。`PreferenceAnalyzer.analyze_events()` 在日常调用及 `SoulEngine.analyze_events()` 非归档初始化回退路径（`ground_init_awareness=True, archive_historical_interests=False`）中，仅对带导入/同步来源标记的事件按原始行为时间分流：超出 90 天窗口或远超偏移容忍的异常未来时间按历史背景处理；缺失时间或仅知入库/快照时间的记录仅在属于显式 `snapshot`、`import_source` 或导入关注类库存时归入历史背景。实时无日期事件、非导入关注及无时间戳的增量点赞/收藏（如 X `account_sync` 增量点赞/书签）仍走正常活跃合并；混合批次按近期/活跃/历史拆成独立分析批次，并防止首同步 `snapshot=True` 中的近期关注在活跃批次提示词里被错误折叠为历史存量。 |
| 历史批次合并 | 仅含历史导入证据的批次沿用 `merge_preferences(..., historical_init=True)`：未见主题以零权重进入 `archived_interests`，不写 `first_seen` / `last_seen` / `last_decay_at`；已有活跃或用户固定兴趣不触发时间衰减，其权重、证据时钟及实时 `style` / `context` / `exploration_openness` / `cognitive_style` / `source_platform_mix` 均保持不变，重复同步不重复追加、不复活已归档背景。近期关注与近期主动行为仍按普通合并激活兴趣。 |

## 认知管线一致性、并发安全与持久化可靠性加固（审计修复）

| 修复项 | 行为与契约 |
| --- | --- |
| 结算队列满载守卫 | `DialogueSettlementQueue.submit()` 将 `max_depth` 非 completion 丢弃检查提前到序列号分配及 `AnchorAdmissionRegistry.reserve()` / `snapshot()` 之前，避免毒化逻辑队头与泄漏引用计数。 |
| 猜测兴趣转正双写同步 | `ProfileUpdatePipeline._run_speculator_tick()` 在 `await tick(...)` 完成后进入 `_ingest_lock` 重新加载最新 `preference.json` 与 `soul.json`，通过 `merge_confirmed_interest_into_preference()` 与 `merge_confirmed_interest()` 同步双写，避免并发覆盖与下轮 `populate_from_flat_preference()` 抹除已转正兴趣。 |
| 事件与反馈防丢失 | `_update_interest()` / `_update_role()` 不再吞掉 LLM/解析异常返回 `changed=False`；`ProfileUpdatePipeline._update_layer()` 在 `Exception` 与 `BaseException`（含 `asyncio.CancelledError`）路径均将已 `drain()` 信号放回缓冲，且任一画像字段变化即落盘 `soul.json`。 |
| 偏好合并、平台占比与生命周期 | `PreferenceAnalyzer.merge_preferences()` 不再用 `_normalize_preference()` 预填的空串 / `0.5` 覆盖历史 `style` / `context` / `exploration_openness`，并跨分块并集合并 `speculative_interests`；`compute_source_platform_mix()` 与 `_is_explicit_negative_feedback()` 兼容顶层 `source_platform` 列与 JSON 字符串 `metadata`；`SoulEngine._deserialize_event()` 保留自然语言字符串 `context`；`_decay_interests()` 保护 `state="archived"` 且 `_normalize_interest()` 保留全部生命周期字段；`interest_tag_from_dict()` 正确解析 `first_seen` / `last_seen`；`ProfileConsolidator.run_if_due()` 在静态摘要未变时仍执行时间驱动的 `scan_lifecycle()`。 |
| 洞察 `user_verdict` 闭环 | `apply_feedback_object()` 将 `user_verdict` 纳入变更检测；`_sync_insight_to_soul_snapshot()` 同步 `user_verdict` 至 `soul.json`；`InsightAnalyzer._same_semantic_state()` 允许未裁决近义改写假说归并至已有 `rejected` / `confirmed` 条目并锁定原裁决；`CognitionCycle._run_insight()` 在 `await` 后重读最新洞察避免覆盖并发裁决。 |
| 重建锁、Speculator 冷却与 Confusion 回放 | `run_pending_rebuild_if_due()` 用 `try/finally` 保证取消或异常后重置 `_rebuild_running`；`InterestSpeculator` / `AvoidanceSpeculator` 在生成完成（含 0 候选通过质量门）后原子持久化 `last_generation_at`；`apply_confusion_freeze()` 接入 `_update_interest()`、`analyze_events()` 与旧反馈批；`ConfusionManager.resolve("real_interest")` 不再提前写 `replay_submitted_at`，改由 `begin_replay()` 在真正提交回放时落盘，`replay_held_updates()` 落盘后同步 `soul.json`。 |
| 原子写入、历史上限、锁粒度与词表分桶 | `profile_renderer.py`、`consolidator.py`、`cognition_cycle.py`、`pipeline.py`、`engine.py` 统一改用 `memory.json_state` 唯一临时文件原子替换；`awareness.json`（≤500）、`insight.json`（≤300 保留已裁决）、`cognition_updates.json`（≤200，统一头插最新在前）与 `insight_candidates.json`（≤300）均设上限；`SocraticDialogue` 限制内存历史（单会话 ≤200 条、agent 会话缓存 ≤64 LRU）且 `respond_stream()` / `stream_agent_reply()` 不再跨 `yield` 持有 `_respond_lock`；`taxonomy._vocab_vectors` 按 `(model, dim)` 分桶缓存。 |

「聊一聊」追问上一答第几条时，从同一会话最近一条助手回复的编号清单或带链接的项目符号列表解析原链接，交给当前工具范围复核。只用收藏时，逐字引用直接取自收藏记录。

## 聊天内容研究（PR #150）

| 已实现能力 | 公开接口与行为 |
| --- | --- |
| 指定链接综合 | `SocraticDialogue.stream_agent_reply` 只为内置口味伙伴的限定链接聊天准备精简提示，保留共享对话规则、语气、表达风格及工作纪律；用户同名覆盖和其他角色保留完整提示。 |
| 接续转写 | `SocraticDialogue.stream_agent_reply` 将“继续转写”“完整转写”解析至本会话连续的本机转写回复。要求上游用户只给一条链接，每次响应原链接都一致。起点来自最近一次覆盖范围。`original_user_message` 向研究工具提供解析后的指令，聊天历史仍保留真实输入。 |
| 来源限制 | `SocraticDialogue.stream_agent_reply` 在抓取链接和载入笔记前确定 `SourceScope`，在同一会话仅从用户消息继承本地、平台或链接限制。指代式追问可沿用限制，换话题或明确放宽时重置。 |
| 收藏限定与追问 | `SocraticDialogue.stream_agent_reply` 在明确限定本地收藏的研究中跳过链接摄取，按当前会话中的用户指代延续范围。 |
| 选购追问 | 同一会话的连续选购追问可接续型号和预算。原文、报价和可核对的引用由当轮聊天工具重新获取。 |

## 免费模型初始画像完整性（2026-11-11，待发布）

| 已实现功能 | 公共接口与行为 |
| --- | --- |
| 有来源的初步画像 | `ProfileBuilder.build(...)` / `SoulEngine.build_initial_profile(...)` 签名不变。免费模型选择 `information_preferences` 的闭集种类与当前请求标题索引；通过校验后，后端把它投影为核心特质、需求、价值偏好、驱动力、认知风格和内容侧当前关注。四个推测层持久化「内容侧初步推测，待确认」，不再无条件清空，也不把它们当作稳定心理事实。 |
| 只返回信息偏好 | 仅有标题时，允许省略由程序生成的字段。核验每个完整对象的种类与本次来源，拒绝从半截数字恢复编号，同批保留通过校验的项。 |
| 证据为空 | 免费画像若既无可用标题、也无原话和用户明确确认，本地直接生成原有的保守结果。自动验证或模型推测无法代替明确确认。 |
| 统一 Provider 标识 | 同时识别当前 `siliconflow_free`、旧 `sponsored` 和实际免费模块路由，正常实例适配器改写 Provider 名称后仍执行同一画像处理。自有模型路径保持原语义。 |
| 完整性失败不覆盖旧画像 | 有内容来源而无有效信息偏好时，最多重试一次；重试保留最多 12 个标题并重新编号，持续失败抛出 `SoulProfileBuildError`，在画像提交屏障前终止，不覆盖 `soul.json`。12 是修复后紧凑重试的来源预算，不是人格置信度阈值。 |
| 初始化认知快照 | `ProfileBuilder` 返回画像同时携带最新 8 条有效觉察、6 条未被否定的洞察，保留证据、近似归属标记和验证状态；修复它们已在长期层存在但摘要 API 读取的画像快照为空的问题。窗口沿用认知周期同步合同。 |
| 自述与内容线索共存 | 免费自述 prompt 同时保留独立内容来源；直接自述字段优先，缺少的内容侧字段再由有效信息偏好补齐。对话标题不充当内容来源。 |

MBTI 和现实身份仍需相应自述，不能仅靠观看/收藏补造。免费被动历史画像的 MBTI 保持未知，四端和 Markdown 明示原因。无负面行为、无创作者信号、无有效时间线时不虚构避雷、常看作者或阶段变化；猜测兴趣/避雷与新增认知仍遵循初始化后原有调度。已有空画像需重新初始化或等待画像重建，本次不自动改写用户数据或编辑覆盖。

验证范围见[验收记录](../testing/2026-11-11-profile-completeness.md)。

## 初始化偏好分析批次与恢复（2026-11-08，待发布）

| 已实现能力 | 公共接口与行为 |
| --- | --- |
| 请求大小预规划 | `PreferenceAnalyzer.analyze_events(..., event_chunk_size=N)` 把 N 作为事件数上限，再按现有完整 prompt 预算预拆成独立批次，有限并发执行；每个计划批次完成即报告进度，不再等整个 200 条父批次。 |
| 旧偏好入参预算 | 过滤前的对话长度和行数只用于判断能否随单批带上已有偏好。实际分批、证据时效、来源占比和进度都按筛选结果计算。 |
| 偏好学习区分双方发言 | 常规和紧凑偏好提取都保留用户原话、被回答的问题、锚点及撤销标志。只从请求副本移除当轮助手回答及其在标准上下文末尾的副本。 |
| 带疑惑的紧凑觉察 | 对本轮和只读历史复用发言人区分，去掉助手在当前轮的回答。用户原话、回复对象、撤销标记和事件顺序保留。历史记录不能占用本轮引用编号。 |
| 原话预览去重 | 对话标题与完整原话前 60 字完全一致时，可在偏好分析和带疑惑的紧凑觉察中省去这一份重复。保留独立标题、问题、撤销和回复关系。 |
| 偏好精简重试 | 数据库 JSON 文本与即时字典统一解码。超长单条和无效回答后的精简请求保留明确反馈、强度、撤销标记、弹幕及评论内容，只选择已允许的字段。 |
| 精简时保留回复目标 | 对话单条超长或首次输出无效时，在字段长度内保留用户原话和回复目标。首尾摘录尽量沿句界分开，减少截掉否定词。只出现一次的标题信息仍保留。 |
| 初始化预算 | 新增 `PreferenceAnalyzer.planned_batch_count(events, *, event_chunk_size, ground_init_awareness=False)`，由 `SoulEngine.preference_analysis_batch_count(...)` 暴露给共享初始化编排，采用相同过滤、近期证据隔离与空偏好种子计算请求批次。 |
| 免费模型偏好提取 | 实际调用链包含免费实例时，偏好提取的输出预算最多 4096 token；未显式指定思考强度时关闭额外思考。既有字段校验、事实落地和全部输入事件仍保留。 |
| 分批限流重试 | `PreferenceAnalyzer.analyze_events()` 优先检查 SDK 的原始错误。免费配额耗尽、余额不足、本地预算用尽或 SDK 已等过的本地限流直接返回失败。上游临时限流仍可等待 65 秒后重试，最多两次。 |
| 有界故障恢复 | 沿异常原因链识别免费 SDK 的 `REQUEST_TOO_LARGE` 并拆批；免费超时以及明确的上游传输断连（TLS peer closed / reset / aborted / unexpected EOF / broken pipe）只允许一层恢复，多事件顺序重试两半，单事件最多再试一次。持续故障仍失败，不无限重放，不将鉴权／配额／策略错误、证书验证失败、返回格式或模型错误当临时断连。自动单请求路径也采用同样规则。 |

完整上下文上限仍由公共 SDK 入口校验；偏好分析使用更小的业务请求预算以限制延迟，不能把上下文容量当作完成时间保证。复现、真实请求与验证范围见[验收记录](../testing/2026-11-08-free-model-init-timeouts.md)。

## Provider 结构统一（2026-11-06，应用待发布）

| 已实现能力 | 公共接口与行为 |
| --- | --- |
| 按模块链使用免费小模型约束 | ProfileBuilder、AwarenessAnalyzer、Consolidator 与历史重建经 `uses_sponsored_route(service, caller)` 判断实际路由，保留小批量和事实落地校验；同一安装中的自有 Soul 模块链不受免费默认链影响。公开业务调用接口不变。 |

配置见 [Config](config.md#硅基流动作为普通-provider)，验证见 [本次验收](../testing/2026-11-06-unified-providers.md)。

## 免费觉察引用纠错（2026-11-06）

| 已实现能力 | 合同 |
| --- | --- |
| 当前批次与回看分离 | 免费模式recent_events仅保留可引用批次；历史内容放read_only_lookback，不带可引用id。 |
| 一次有原因的纠错 | 越界引用/连续天数校验失败，原有唯一重试带具体invalid_field；持续失败不推进水位。 |

公开API与调用约定：`AwarenessAnalyzer.analyze_with_confusions(..., validation_feedback="")` 新增可选参数。`AwarenessGroundingError` 继承原生成错误并提供 `code`，认知周期把白名单错误码送到下一次调用。system说明始终静态，当前id/历史/反馈均进入user消息。

`AwarenessAnalyzer.analyze_with_confusions()` 把历史交给 `render_awareness_lookback`，使用 `confusions_prompt_view`。`analyze()` 与带疑惑觉察的 `legacy` 模式保留原缩进，回看仍限免费路线。


> `SoulEngine` 接受 runtime-owned gate，内部服务与主服务共享同一对象；`SocraticDialogue` 优先复用 Soul 服务。Prompt、token 与成本语义未变。

> 用户深度理解核心 — 从行为数据到人格画像的推理引擎。

## 概述

推荐导演与 Jev 完整评估通过公共纯函数 `profile_views.build_profile_catalog(profile)` 和
`select_profile_context(catalog, query_texts=..., max_bytes=..., purpose=...)` 按需消费有效画像。
完整目录只在本地；视图完整保留负偏好原树、风格和场景，再选本任务相关兴趣、全局偏好与
近期事实。返回不可变 `ProfileContextProjection`（payload 每次复制、digest、fits、used_bytes、
included_interest_names）；必需内容超过容量则 fits=false，不能当成功摘要使用。无全局
兴趣条数截断、无摘要模型调用、无源画像写入。归档正偏好和用户否定洞察不进入视图，
推测保留置信度／来源，不含人格散文和创作者列表。旧 `build_director_profile_view` 保留兼容，
不再是生产导演入口。具体上下文见[导演](director.md)与[使用登记](../profile-usage.md)。

`resize_profile_context(payload, max_bytes=..., query_texts=...)` 仅对命名按需视图重新选择
已经加载的整条可选事实，供更长的 audit/repair 包二次适配；不补入未加载事实，未知字段
作为必需语义保留，未知 schema 拒绝。最小必需块装不下仍返回 fits=false。

`build_shared_evaluation_profiles(contexts)` 为完整 Jev 评估拆出相同的负偏好、风格和场景，
多候选时还可共享每条候选都已选中且完全相同的整字段（含兴趣/核心特质）。
共享 `profile` 叠加目标 `candidate_profiles.cN` 必须精确还原它的原选择；
字段缺失或不同则不共享，不能借用同行的兴趣。单条仍保留原布局，预算探针稳定。
该纯函数复制输入，不改事实、源画像、画像选择顺序或导演视图，不做字符串摘要。

`soul/` 包实现了用户理解的核心逻辑，包括：

- **SoulEngine** — 编排器，从事件出发驱动各层分析
- **PreferenceAnalyzer** — LLM 驱动的偏好提取和合并
- **AwarenessAnalyzer** — 基于近期事件生成结构化觉察笔记
- **InsightAnalyzer** — 基于觉察、偏好和画像生成洞察假设；合并同名假设时按 `user_verdict` 决定置信度走向（见下「假设置信度与用户判断」）
- **DialogueInsightAnalyzer** — 从聊天中提取候选长期理解信号
- **ToneProfile** — 从画像、偏好和近期反馈推断语气风格，用于推荐、画像总结和对话；`[soul] reply_style`（issue #255）可在语气块追加一行自由文本指令，`[soul] dialogue_tone_prompt` 可整体替换对话 prompt 的语气块（仅对话，其余 prompt 不受影响），两者为空时 prompt 均逐字节不变
- **SocraticDialogue** — 需求优先的用户对话，在用户主动探索时通过有限追问深化理解
- **AvoidanceSpeculator** — 主动确认用户可能想避开的内容方向
- **SoulProfile** — 用户灵魂画像数据结构

> **画像 → LLM 的所有序列化路径**（哪些 prompt 看到画像、看到哪些字段、是否含
> `personality_portrait`）统一登记在 [画像使用登记表](../profile-usage.md)。新增
> 消费画像的 prompt 前先查这张表，并复用其中的 view，不要另造序列化分支。

## 有效 dislike 的即时可见性（2026-08-07）

`SoulEngine.get_effective_disliked_topics()` 合并用户 overrides 后的 Soul dislike 树与 flat
`preference.disliked_topics`，并让 domain/specific remove 最终生效。对话学习或显式编辑先写 flat preference 时，
`get_profile()` 会把这份权威快照立即覆盖到返回的 `OnionProfile.interest.dislikes`；调用方不必等待完整 Soul rebuild。

这份即时画像供 discovery evaluator 和 RecommendationEngine 使用。异步 exact/semantic pool purge 仍负责清理已有
库存，但普通 dislike 不撤销关键词或抓取任务；推荐历史缓存与最终展示出口另行读取同一权威快照保证即时一致性。

画像摘要有长度上限（`build_profile_summary` 128 条，检索摘要 64 条）。`apply_overrides()` 记下用户手动新增的避雷
领域和二级项，两个摘要都先放这些手动项，再用自动推断项填满余下名额；手动项自身超过上限时仍会截断。

## 已实现功能

`soul/interest_matching.py` 让内容评分和实时文案共用原文匹配、相同方向去重和相似度校正。可单独限制通过语义联想补齐的总数。模块只读入标签与向量，不请求模型，不读取存储。

免费方案归并可靠性（2026-11-05）：单请求最多8簇，保留全部候选和顺序；接受模型将多个保留项写成 `keep.members` 的等价格式，但每个引用仍必须存在且全簇恰好覆盖一次。未知成员、重复引用、缺失项和违反已确认不合并关系的merge仍整簇拒绝，保留原数据等待重试。

| 任务 | 状态 | 说明 |
|------|------|------|
| 卡片评论与长期偏好 | 已实现 | 统一兴趣更新为评论保留类型和原话。明确的持续请求匹配唯一同名兴趣后，保护它免于静默衰减、低权重归档和自动改名，原权重不变。明确的撤回命令由本地处理，保留原评论。 |
| 觉察与洞察偏好去重 | 已实现 | `legacy` 输入只省略同一请求中另一份偏好已经完整覆盖的副本，保留当前觉察、假设、用户裁决和独立来源。 |
| 评分与文案画像 | 已实现 | 去掉空日期、可选字段的空容器与空字符串。保留有效日期、零值、兴趣和避雷列表。 |
| 画像和觉察的兴趣时间 | 已实现 | 普通画像和精简版带疑惑觉察可以把本地兴趣时间显示到秒。同一秒内有不同的时间值就沿用完整文本。保留存储精度、条目顺序、权重和负反馈。 |
| 推荐兴趣排序 | 已实现 | `ranked_content_interests()` 在打开展示过滤时先排除已归档的领域与子兴趣，再按权重稳定排序，供预筛、评分和推荐读取。 |
| 推荐加分的兴趣范围 | 已实现 | 标签视图可在排序和截取前按完整避雷列表过滤，兼容原有画像的顺序与归档设置。 |
| 兴趣别名检查 | 已实现 | B 站搜索和探索共用整项与别名检查。复合兴趣里的一个词被避雷时，其他相容的别名仍能加分。 |
| 核心记忆兴趣 | 已实现 | 对话、对话学习和姿态判断共用生效偏好摘要，先按归档开关筛选再取五条兴趣。 |
| 核心记忆避雷 | 已实现 | 手动加入且仍有效的领域和子项优先进入避雷摘要。正向兴趣先与全部避雷项比较，再去重取五条。 |
| 评分和文案的正向兴趣 | 已实现 | 按完整生效避雷表核对兴趣、分类、分层标签和探索方向，再按各自上限补齐。`content_interest_candidates` 读取实际可见的兴趣名，避免重复补充。 |
| 画像展开次数 | 已实现 | 生成共享摘要时只将分层兴趣展开一次，下一次调用重新读取。检查兴趣名或查询词时直接匹配主题。 |
| 搜索备用词 | 已实现 | 统一规划器、X 和小红书按有效兴趣的权重顺序保留不同的非空名称。在完整画像上检查避雷范围，将未命中词放在前面，再取数量限制。 |
| 常规词排序 | 已实现 | 合并规划与分站自动生成使用相同的避雷匹配。保留相邻探索机会，候选不足时仍能补足名额。 |
| 搜索兴趣顺序 | 已实现 | 支持先排除归档领域及其子兴趣再按原顺序读取。独立搜索可按已生成的查询视图判断是否有方向依据。 |
| 灵感搜索与领域归档 | 已实现 | 展开子兴趣前读取保留原序的领域，按设置跳过归档领域与其子项。 |
| 备用兴趣取词 | 已实现 | 普通搜索、扩展兜底与相关内容按画像顺序取词，统一规划器、X 和小红书先按权重排序。两种顺序都在数量限制前检查避雷。 |
| 规划器备用兴趣分组 | 已实现 | 为规划器提供命中与未命中避雷的两组有序名称，各站独立用历史查重。 |
| 用户否定对正向画像立即生效 | 已实现 | 发现、文案、兴趣推测和聊天在选择上下文前排除用户否定的假设。纠错历史及来源不变。 |
| 画像重建的证据窗口 | 已实现 | 一般画像请求只读取最近 30 条有效觉察、最新 20 条有效洞察与最近 20 条确认或验证过的洞察的并集。排除已否定的判断，所有明确确认仍单列。存储与展示窗口不随模型输入裁剪。 |
| 画像历史的事件范围 | 已实现 | `ProfileBuilder` 在抽样、统计作者和计算历史长度前排除 `NON_PROFILE_EVENT_TYPES`，与增量学习一致。搜索仍属意图证据。 |
| 仅凭标题的来源选择 | 已实现 | 免费画像的两种来源模式均在抽样前排除点踩、关闭、已撤销及因误判降权的事件和快速退出。`feedback` 需被分类为正向才可单独提供标题。 |
| 同一内容的反馈变化 | 已实现 | 仅按标题核验的路线先汇集同平台同内容编号的有效评价。点踩后屏蔽同一内容的裸标题，保留用户原话。可靠的后续改赞可以恢复标题资格。 |
| 画像中的反馈动作 | 已实现 | 常规画像按结构化反馈还原点赞、不喜欢、关闭和评论，保留来源原文、作者和备注。撤销与误判降权单独标记，避免当作当前偏好。 |
| 洞察与探针的裁决 | 已实现 | 旧格式 `hypothesis` + `signal` 与明确标为 `hypothesis`、`probe` 的反馈回执在抽样前排除，防止过期确认和已否定的猜测变成偏好依据。 |
| 认知记录逐项校验 | 已实现 | 包装回复中的偏好、觉察与疑惑可一并取回。兴趣、别名、观察和假设要求非空文本。同批合法记录保留，非法置信度不能成为强信号。 |
| 画像与认知错误恢复 | 已实现 | 有效画像被包在返回对象中时直接提取，不把嵌套数组转成自述。画像和觉察遇到鉴权、额度或路由错误不立即重发，偏好分片也不会把本地预算耗尽当成短期限流。 |
| 已确认兴趣轮换（#387） | 仅离线 | 完整历史按等待时长轮换，缺省保留 30 天窗口。无线上画像、推荐或存储变更。 |
| 空库存时的内容反馈 | 已实现 | 兴趣层累计的明确反馈达到 `scheduler.feedback_batch_threshold` 后，即使推荐池为空，也可以利用空闲后台名额分析偏好。普通浏览和未达到阈值的反馈仍按原规则调度。 |
| 画像与觉察即时修复 | 已实现 | 免费组件的认证、策略、额度、任务契约等明确拒绝不再触发第二次生成。输入过长仍可缩减后重试。 |
| 觉察与疑惑分组恢复 | 已实现 | 中间某项损坏时，其他完整记录仍留在各自分组。未写完的观察或引用不参与归属判定。 |
| 免费画像与觉察证据约束 | 已实现 | 被动历史仅生成有来源支持的信息偏好；缺少自述不保存身份/经历/心理特质，E/I强度保持中性。按实际觉察任务分离只读历史与本轮证据。免费模型显式引用无效或批外事件时，触发原有纠错流程，持续失败不推进消费水位。 |
| 可选 Sponsored SDK（组件已发布，主程序待发布） | 已接线 | 画像初始化、分析、合并、觉察、洞察、推测与对话统一走 LLMService；合并保留 contract2 簇数据入口，其余业务使用完整 SDK，默认关闭 |
| 按需画像公共 API | ✅ | `build_profile_catalog` / `select_profile_context` 分离本地全集与预算视图；确定性词法检索、整条事实选择、完整负偏好底线，供 Jev 评估和导演共享 |
| OnionProfile 五层重构 | ✅ | 将 SoulProfile 重构为五层洋葱模型（CoreLayer → ValuesLayer → InterestLayer → RoleLayer → SurfaceLayer） |
| MBTI 人格类型 | ✅ | Core 层新增 MBTI 类型与维度强度（E/I, S/N, T/F, J/P），支持置信度标注 |
| 树形兴趣结构 | ✅ | InterestLayer 改为领域树结构 (domain → specifics)，支持”国际时事 → 中东局势 / 欧洲政治”的多层级兴趣 |
| 双存储（JSON + Markdown） | ✅ | soul_profile.json 存储结构化数据，soul_profile.md 提供人类可读镜像 |
| 画像变更日志 | ✅ | 新增 soul_changelog.md 记录每次画像更新的时间、来源、变化摘要和影响 |
| 向后兼容垫片属性 | ✅ | OnionProfile 提供 `core_traits / deep_needs / cognitive_style / motivational_drivers / values` 等垫片属性，兼容旧代码渐进迁移 |
| 自动格式迁移 | ✅ | `from_legacy()` 支持将 v1 flat SoulProfile 自动迁移到 v2 OnionProfile，SoulEngine 透明处理版本升级 |
| SoulEngine.analyze_events() | ✅ | 事件 → PreferenceAnalyzer → 偏好层更新；v0.3.162+ 新增可选 `progress_callback: Callable[[int, int], Awaitable[None]]`（透传给 `PreferenceAnalyzer.analyze_events`），分片路径每完成一个 chunk 回调一次 `(done, total)`（并发 gather 下 done 仍严格递增）、单发路径回调一次 `(1, 1)`；回调异常吞掉 log WARNING，观测者绝不影响分析结果，也不触碰任何 prompt 构造 / 分片方式 / 序列化（prompt-cache 约定不变）。guided init 阶段 2 用它驱动 GUI 分片进度与 CLI 逐批打印 |
| SoulEngine module overrides | ✅ | 构造时可接收 `module_overrides` 并注入内部 `LLMService`，确保 preference / awareness / insight / profile_builder / speculator / dialogue_insight 都遵循 `[llm.soul]` 路由 |
| Task-scoped cognition prompt rollout（2026-08-06） | ✅ | `SoulEngine` 分别接收 `preference_prompt_view` / `awareness_prompt_view` / `insight_prompt_view`；默认 `legacy / compact-v1 / legacy`。SenseTime 真回放实际覆盖的是 `build_awareness_with_confusions_prompt` / `soul.awareness_confusions`，所以 AwarenessAnalyzer 明确拆成两个 seam：普通 `analyze()` / `soul.awareness` 固定 `legacy`，只有 `analyze_with_confusions()` 获得 `awareness_prompt_view`。默认视图的稳定段用紧凑 JSON，每条动态记录独占一行。不存在聚合 full-compact 构造参数；replay 的显式双臂不受生产默认影响，artifact 用任务名 `awareness_confusions` 避免误称整个 Awareness 已放行 |
| PreferenceAnalyzer | ✅ | LLM structured extraction + 合并 + 衰减；偏好分析 system prompt 注入 `CATEGORY_VOCAB`（静态常量、缓存安全），代码侧在 `(name, category)` 合并键生成前执行 `resolve_category()`：词表外 → embedding 最近邻（≥0.55）→「其他」，任何路径都不会把词表外一级分类写入 preference 层；v0.3.x `satisfaction_filter_enabled=True` 默认开启，构 prompt 前会丢掉 `quick_exit` 等被动 negative 事件，保留 positive + neutral + unknown / NULL；显式 `dislike` / `thumbs_down` 负反馈会保留为 disliked_topics / 风格避让证据；2026-11-04 起 prompt 不再把负向证据强制导向 `disliked_topics`（旧规则「只能用于 disliked_topics」已移除），改为描述证据粒度：「负向证据说明的是这一次，不是这个题材」，单条事件不许命名比它更宽的类别、标题恰好是类别词时仍只代表这一条内容，正负冲突时取更近的一次——是否升级成题材级避雷交给模型判断；偏好分析调用前有 prompt 预算保护，超长 chunk 会递归二分，单条超长事件会 compact，`n_keep >= n_ctx` / `context length` 等上下文错误会用更小 chunk 重试；chunked 分析遇到 LLM 拒答 / 非 JSON 时会对单条事件追加 title / URL / source-only 安全压缩重试，避免长网页 context 触发安全拒答后直接丢失该条画像信号；偏好归一化对 LLM 输出做 schema 校验（`_normalize_style` / `_normalize_context_dict` / `_finalize_taste`）——`preferred_duration`(short/medium/long) / `preferred_pace`(fast/moderate/slow) 越界重置为 ""、非数值口味字段与 `exploration_openness` 回落字段默认 0.5（合法字面 0 保留）、数值 clamp 到 [0,1]、context 占位符（unknown/none/n/a/未知）清空，任一字段被纠偏即打一行列出字段名的 WARNING（避免画像面板静默全 unknown/0%）|
| 偏好分析分批前筛选 | 已实现 | 计划和实际分析统一读取 `eligible_for_profile_history`。关闭满意度过滤仍排除界面操作和画像裁决。只有操作记录、快速退出等无可分析行为的批次不发模型请求。 |
| 抖音搜索按钮 | 已实现 | 将首页及精选页仅携带按钮操作的点击排除在偏好分批和画像抽样之外。保留单独搜索、指向作品的链接、测量过的观看与反馈，事件账本不变。 |
| 同批导入关注与单独动作 | 已实现 | 只合并同类同平台的原始导入行，保留同批普通关注及已有清单各自的顺序、姓名、时间和数量。 |
| Init 认知草稿落库（2026-07-26+） | ✅ | `analyze_events` 在偏好落盘后调 `_persist_init_cognition_drafts`，把 `_init_cognition_context` 的觉察/洞察经与常规认知**同一条 merge 路径**写入 `awareness.json` / `insight.json`（去重、生命周期、`user_verdict` 语义一致）。觉察挂本轮 init 记入事件账本的真实 event id（上限 `_INIT_DRAFT_EVIDENCE_CAP=300`）并标 `source_event_ids_approximate=True`——模型是按轮归属而非按条，不假装精确。洞察一律 `validated=False` / `user_verdict=""`（是待确认的假设，不是结论）。落库记 `init_cognition_persist` 台账；整段 best-effort，失败只 WARNING 不影响 init。**动机**：草稿此前只影响首份画像随即丢弃，加上 init 历史当时不入事件表，认知循环连重新提炼的素材都没有，导致全新装机后「待聊确认」是空的 |
| 空来源的免费画像 | ✅ | 过滤后零标题且无个人证据时跳过模型，共用画像投影与快照装配。已有觉察和洞察继续按 8 / 6 窗口展示。 |
| 免费画像的引用完整性 | ✅ | 无用户原话或确认时只需完整的 `information_preferences` 条目。保留可验证的同批记录，重复字段或被截断的引用不能独立成为画像依据。 |
| 收藏作为独立行进画像（2026-07-26+） | ✅ | `build_initial_profile` 收到的 `combined_history` 里每条收藏各自成行（`event_type="favorite"`），不再塌成 `[收藏夹汇总]` 一行。`event_type` 承重：强信号权重 3.0 + 采样 40% 预留份额 + 语境渲染成「收藏了」；`_history_timestamp` 读 `fav_time` 让收藏参与时间分层。**动机**：旧实现里 `_favorites` 列表写入了却无人读取，`_summarize_history` 只取汇总句，于是用户主动收藏的内容在画像里一个标题都不可见 |
| Init chunk cognition context | ✅ | 初始化用来源动作时间（UTC）分开分析近 90 天与历史/未知/存量事件，避免无逐项证据的混合摘要进入近期观察。单条导入观看/收藏等按可信原始时间判断，关注等库存与聚合行不冒充近期动作。无法解析或转为 UTC 时越界的日期视为未知。只保留全部证据均明确近期的批次所产观察，模型日期不作凭据；观察日期取批次最新真实动作的 UTC 日期（近似，不是逐项证据）。历史与未知事件仍参与偏好和洞察生成，分片合并仍轮转去重、遵循原上限；不重写旧画像。 |
| 初始化分片可观测性 | ✅ | `PreferenceAnalyzer` 为每个并发分片记录带序号的 started / done / failed / cancelled 生命周期和墙钟耗时；guided init 同时把严格递增的完成数回调给 CLI/API。日志只增强定位能力，不改变分片并发、失败传播、超时取消或偏好合并语义 |
| filter_events_by_satisfaction | ✅ | `soul/event_filters.py` 中的纯函数，按 `inferred_satisfaction` 过滤事件，`"unknown"` 同时匹配缺失 / `None`，使 pre-migration 老行可被显式 opt-in 保留 |
| recent_negative_exemplars | ✅ | 从事件中提取仍有效的负例，按新近程度排序，按标题前缀去重，限制每条 80 字、最多 16 条。发现评分和推荐池补分类共用，明确改赞后撤下同一内容的旧负例。 |
| 负例时区 | ✅ | SQLite 无偏移时间按 UTC 读取。带时区的时间按实际时刻计算天数，支持混用。 |
| SocraticDialogue.respond() | ✅ | 通过 LLMService 调用 LLM，自动注入画像；同一 dialogue 实例逐轮串行执行普通与工具调用，用户 turn 在真实回复完成前仅为临时历史，异常/取消只回滚本轮且不触发学习 |
| Agent 显式聊天笔记 | ✅ | 通过 LLMService.memory 读取有界 agent_notes，仅 chat 且角色允许 read_memory 时加入 user 引用；原消息、system 与学习载荷不变 |
| 指定链接的角色说明 | ✅ | 研究回合已取得各链接原文片段且关闭工具时，省去角色切换、订阅等操作说明，未改变学习和审批逻辑。 |
| Agent 表达风格 | ✅ | `stream_agent_reply(persona_id=...)` 为 chat scope 叠加已冻结的表达模板；natural、legacy 与非 chat 保持原 prompt，风格不更改学习输入或权限 |
| Agent 正文协议隔离 | ✅ | 向 `AgentLoop.run(original_user_message=...)` 单独传入用户原文，防止语言规则中的 JSON 保留指令或引用笔记误关闭协议检查；历史与学习接收检查后的 `final`，不记录已移除的工具封套 |
| SocraticDialogue.stream_agent_reply()（M2） | ✅ | 多跳 agent loop 的对话侧入口（`POST /api/chat/agent/stream` 调用）：在 `_respond_lock` 下与 `respond()` 串行，复用共享朋友人设与长期记忆，采用按当前请求调整深度的聊天风格（简单问题简答、复杂任务充分展开，追问遵循共享收敛规则，访谈由用户探索意愿触发）；显式 `session_id` 的短期历史按会话隔离，首次使用从本会话 durable rows 恢复；`dialogue_binding` 同时用于 prompt 和学习冻结锚；user turn 先 append（loop 异常/空答复回滚本轮且不触发学习），完成后 append agent 答复并按 learning mode 走与 `respond()` 相同的 `_queue_dialogue_learning()` 提交（queued / legacy_direct / reply_only_test 语义一致） |
| SocraticDialogue.respond_stream()（issue #83） | ✅ | `respond()` 的流式变体：逐 token yield 回复增量（`LLMService.stream_socratic_dialogue()`），历史追加 / 回滚 / 学习语义与 `respond()` 完全一致；工具回合保持一次性工具流、最终回复作为单个 delta 吐出；service 缺少流式方法时回退一次性 `complete_socratic_dialogue()`。CLI `chat` 与 legacy `/api/chat/stream` 均走此路径 |
| 对话内链接摄入（issue #83，`sources/link_ingest.py`） | ✅ | `SocraticDialogue` 可选接收 `LinkIngestor`；`respond()`、`respond_stream()` 与 `stream_agent_reply()` 在 user turn append 后、LLM 调用前对消息做链接预处理：提取 URL（中文句读可直接跟在 URL 后，保留百分号转义；无 `://` 快速短路）→ 展开 b23.tv / xhslink.com 短链（跟随重定向，8s 超时 + 256 KiB 上限 + 非 HTML 拒绝，httpx 一律 `trust_env=False`）→ 按 `sources/platforms.py` 注册表识别平台（bilibili 复用 `BilibiliAPIClient.get_video_info` 拿标题/简介/UP 主/标签，其余平台抓 title/description/og 元数据）→ 摘要块注入当轮 prompt（历史与审计仍存用户原文，仅靠 `relation_prefix` 让后续轮次知道「分享了链接《…》」），并把每个抓取成功的链接经注入的 `event_sink`（生产 = `MemoryManager.propagate_event`）记为 `share` 事件（显式正向偏好，默认强度 0.85，用户消息摘录进 `comment_text`）。单链接失败降级为「仅链接」形态进上下文，事件写入失败只记 WARNING，绝不阻塞聊天；未接 ingestor 时 prompt 逐字节不变 |
| ProfileBuilder 历史抽样 | 已实现 | `_summarize_history` 保留总数与抽样说明。来源时间覆盖至少一半时，最多 100 条中用 40% 的预算优先明确互动，其余分 6 个时段按代表性选取。仅有播放位置按普通浏览处理。时间不足时按到达顺序为有效互动留位。 |
| 时段内的重复浏览 | 已实现 | 各段选取边界上优先保留不重复的内容。仅在权重相同且平台与内容编号能证明重复时，延后普通点击和浏览。现有来源不足时仍用重复记录填满配额。 |
| ProfileBuilder | ✅ | 结构化 prompt + JSON 校验 + `OnionProfile` 构建；`build_soul_profile_prompt()` 的 system prompt 保持静态，user prompt 按 `<tone_profile>` → `<preference_summary>` → `<recent_awareness>` → `<active_insights>` → `<history_summary>` 排列并使用确定性 JSON，让超大的历史摘要位于 provider cache 前缀末端 |
| SoulEngine.build_initial_profile() | ✅ | 从 history + preference 生成并持久化 `soul.json` |
| SoulEngine.get_profile() | ✅ | 从 soul 层读取画像并叠加用户覆盖层返回**有效画像**，未初始化时抛明确异常 |
| SoulEngine.get_raw_profile() / get_overrides() | ✅ | 返回不叠加覆盖的纯 AI 画像 / 当前 `ProfileOverrides`，供编辑态与 AI 漂移比对 |
| 用户画像覆盖层 (`soul/overrides.py`) | ✅ | `ProfileOverrides` + 纯函数 `apply_overrides`（文本/标量固定、列表增删、兴趣树 domain 增删/权重与 specifics 增删）+ 带校验的 `apply_edit` 归约器 + `build_edit_state`；兴趣二级项通过 `/api/profile/edit` 的 `parent` 字段定位父 domain，`edit-state` 同步暴露 `specific_edits` 供三端编辑 UI 标注；同一二级项新增后再删除会归约为空覆盖，避免留下伪编辑痕迹；用户手动编辑存独立 `profile_overrides.json`，读时叠加到 AI 画像之上，画像重建不覆盖；列表 remove 持续抑制 AI 再次推断出的同项 |
| 分类词表 + 一次性迁移 | ✅ | `soul/taxonomy.py` 定义 19 项固定一级分类词表 `CATEGORY_VOCAB`（含「其他」，代码常量非 config），`resolve_category()` 按精确命中 → embedding 最近邻（≥0.55）→「其他」解析；`CategoryMigrator` 用一次 LLM 映射把存量自由分类迁移到词表，代码校验完整覆盖且目标必须在词表内，失败零写入；应用前写 `consolidation_runs/<run_id>.json`（`kind=category_migration`）并追加 `soul_changelog.md`，复用 `profile-consolidate --revert` 回滚 |
| ProfileConsolidator（12h 画像整理） | ✅ | LLM 整理合并重复的喜欢 / 讨厌主题：规则层同名同类合并（零成本）；同名异类构造独占的强制嫌疑簇送 LLM 裁决（同名异义防护，no-merge 用 `name::category` 限定键）→ likes 以 embedding + 词面重叠构造相似图并取连通分量，不再用“首成员命中即占用”的贪心分组；默认跨类候选阈值 ≥0.80、同一 category 的二级兴趣再放宽 0.04，超库存按水位压力最低到 0.72，dislikes 保持严格 ≥0.85。跨 category 的词面召回只接受包含关系，避免“游戏资讯 / 科技资讯”靠通用后缀串成大簇；无 embedding 仍可走同一保守词面图。no-merge 会切断已判 distinct 的边但不遮住成员的新邻居，且以 `known_distinct_pairs` 进入 prompt 与代码校验，禁止经传递路径重新合并；策略版本升级只清理旧“严格同义词”口径的模型 keep，用户显式 revert 的 pair 单独保护，旧状态也可从 run snapshot + changelog 恢复。分批 LLM（每批 32 簇，免费方案暂限 8 簇）按“是否重复占用同一推荐意图”输出 merge/keep：像“搞笑 / 娱乐搞笑”可合并，真正改变召回范围的父子兴趣仍保留；代码继续校验 members 逐字存在、簇内全覆盖、canonical 禁裸大词与避雷严禁向上泛化。单批失败不阻断其它批，但只要存在失败 / 缺失 / 非法响应就不写 clean digest，下一 due tick 会重试相同输入；完成日志带 `retry_pending`。LLM canonical 优先选能覆盖整组的简洁旧 member，写回时保留原词到 `aliases`，后续增量命中 alias 会强化 canonical。覆盖范围默认为 likes 权重 top-512 + 全量避雷；active likes 超过 `profile_consolidation_like_target_upper` 时临时开 full boundary，合并后仍超上限则把低权重且非用户保护的长尾移入 `archived_interests`，新信号可复活；`profile-consolidate --full` 仍可手动全量整理。embedding + LLM 窗口结束、真正写入前会对 active / archived / dislikes 做完整 revision 校验；若 preference analyzer 同期落入新证据，本轮零写入、零状态推进并让下一 tick 重试，避免旧快照覆盖新兴趣。改 flat preference 后经 `populate_from_flat_preference` 重建 Onion 树，且先 remap `profile_overrides.json` 再刷新有效画像镜像；应用记录在 `consolidation_runs/<run_id>.json`，同时备份原始 flat preference、完整 raw `soul.json` 与被改动的 overrides，再追加 `soul_changelog.md`；新记录的 `revert(run_id)` 会精确恢复原始 Soul 树及有效画像镜像，旧记录仍兼容按 flat preference 重建，并固定被回滚 pair。由 pipeline tick 调度（默认 12h），应用后发 `profile_consolidation` 认知更新卡片 |
| 画像整理成员引用兼容（2026-09-16） | ✅ | 普通 likes 整理簇同时接受字符串和 `{name, category}` 成员引用，避免模型按输入对象原样返回时被误判为 unknown member；同名异类簇仍强制使用 `name::category` 分类限定键。 |
| 画像证据与衰减一致性（2026-09-16） | ✅ | 增量画像只把本轮 `last_seen` 变化的兴趣计为新生命周期证据，保留项不再虚增 `evidence_count` 或复活；偏好权重用持久化 `last_decay_at` 增量衰减，同一快照重复处理与按日分批处理结果一致。 |
| SoulEngine.get_effective_disliked_topics() | ✅ | base（raw soul.interest.dislikes ∪ raw preference.disliked_topics）再套覆盖层 remove/add（remove 最后生效），供推荐 / delight 最终过滤，用户移除项不被 raw 反向打穿；`get_profile()` 会在 Soul 重建前把该快照覆盖进有效画像 |
| SoulEngine.apply_user_edit() | ✅ | 折叠一次确定性编辑：存覆盖层 → 同步正向/避雷两套 speculator → 记 `source=manual` cognition → 重渲染有效画像镜像并通知两端 → 新增 dislike 按编辑前后差集把 `purge_pool_for_new_dislikes` 清池**调度为 `asyncio` 后台 detached 任务**（embedding 召回 + LLM 分类耗时数十秒，绝不能阻塞编辑响应，否则前端看着像「加了没保存」；`_schedule_dislike_purge` 派发，`wait_for_pending_edits()` 供测试 / 优雅关闭等待） |
| 画像分析规则 v2 | ✅ | 区分明确互动、撤销与界面操作。完整构建成功记录 v2，限来源重算单独记录，旧画像可继续使用。 |
| AwarenessAnalyzer | ✅ | 近期事件 → `AwarenessNote` 列表，支持同日去重；解析 LLM 响应时复用 `llm.json_utils.extract_llm_json_list()`，兼容 `results/items/notes/data/observations/recent_observations/latest/latest_observations` 等 object-wrapped array、reasoning 模型 bare singular-note dict、wrapper-key 下单 note、fenced JSON、JSONL 和 MiMo malformed `{ [ ... ] }`；prompt 按画像 → 偏好 → 近期事件排序以保留缓存前缀，并把近期 `dislike` / `thumbs_down` / negative 事件视为“最近开始避开 X”的保守观察信号 |
| 事件时间溯源（event_provenance） | ✅ | `soul/event_provenance.py` 在 cognition prompt 边界统一投影事件：`created_at` 是写入时刻，一律不进入 prompt；只把可验证的动作时刻投影为 `metadata.timestamp`（UTC ISO，兼容 epoch 秒、毫秒及数字字符串）；无效或未来值可回退到其他动作时间字段，没有可用动作时间则标记 `time_quality="ingest"`（时间未知）。内容发布时间不作为动作时间（issue #368）。`metadata.snapshot` / `import_source` 标记的存量关注合并成一行「账号导入存量：关注了 N 位创作者（时间区间）」，创作者名单保留在 `metadata.creators` 供创作者偏好使用；组内只有 1 条时仍按真实行为处理。`build_preference_analysis_prompt` / `build_awareness_prompt` / `build_awareness_with_confusions_prompt` 三条路径共用该投影，输入行不被原地修改 |
| InsightAnalyzer | ✅ | 觉察 + 偏好 + 画像 → `InsightHypothesis` 列表，支持假设合并；解析 LLM 响应时复用共享 JSON helper，兼容对象封装、示例后的最终数组、JSONL 和 MiMo 的无名数组。新假设的文字依据按顺序去重，排除纯日期、无更新提示、MBTI 标签和没有原始观察支持的假设原文。跳过只含缺少数据提示的笔记。空结果要求外层完整，区分明确空数组与整批损坏，避免误推进处理进度。 |
| MBTI 输出归一（一致性 + 死区） | ✅ | `ProfileBuilder._normalize_mbti_payload` 在 LLM 输出落库前校验：pole 不属于该轴时丢弃而非改写、strength 夹到 [0.5,1.0]、`type` 与维度 pole 不一致时以维度重算、任一维度 strength < 0.60 时 confidence 压到 0.55 并记 WARNING。真实账号那次 ENTP 正建立在 EI=0.55 上，归一不翻转字母，只让「证据不足」在置信度上可见 |
| 对话 meta-usage 门（`meta_usage.py`） | ✅ | 把「使用本产品」与「用户口味」分开：一轮对话若在讲 OpenBiliClaw 自身（命名产品，或同时出现 ≥2 个运维词），其中的候选兴趣只有在本事也是运维短语（「系统配置与测试」）时才丢弃；同一轮里出现的真实口味（「播客」）保留。候选过滤在 `DialogueInsightAnalyzer.extract` 内、解析之后执行，settles 不受影响；dialogue-insight prompt 同步加规则 9。离线修复用更严格的复合短语判定（≥2 个运维词或词表短语），「软件测试」只报人工复核不自动归档。同一判定也接进 `PreferenceAnalyzer._normalize_preference`：对话轮次本身会以 `dialogue` 事件入库，事件侧偏好分析会重新造出「系统配置与测试」，因此按 `source` 含 dialogue/对话/chat 且名字是复合运维短语时丢弃 |
| 来源修复（`provenance_repair.py`） | ✅ | 纯函数规划器：剥掉 insight 里引用 MBTI 标签的 evidence（删空则作废假设）、用事件真实交互时间校验觉察笔记的时序断言（只有证实为假才隔离）、归档对话来源的产品运维兴趣与避雷主题，并保留 `archived_*` 与 `quarantined_notes` 供回滚审计。CLI `profile-repair-provenance` 默认 dry-run |
| CognitionCycle | ✅ | 半日节流生成 awareness + insight 并同步到 `OnionProfile`；仅在 preference 与 soul 都为空的早期初始化状态跳过，已有任一层时仍会运行，避免已初始化画像因 preference 暂空而长期不产出觉察；awareness 失败时单次重试（间隔 2s），仍失败则记 WARNING 且**不推进** `last_awareness_at`，下一 tick 立即重试而不是空等 12h |
| CognitionCycle 游标增量取数 | ✅ | 觉察/洞察改**内容游标 + 大批量**取数，取代旧固定窗口（觉察曾 `query_events(limit=50)`、洞察曾全量读觉察）。觉察按 `last_awareness_event_id`（写进 `cognition_cycle_state.json`）只读 `id > 水位` 的事件，无新事件即跳过不调 LLM；单批容量 `_AWARENESS_EVENT_BATCH_SIZE=300`（面向 256k+ 长上下文，记录较长时输入可超过 100k token），有效行为超过上限才分批；每批成功后**逐批推进水位**（中途失败不丢已处理批），首批从最近 10 条中选已处理的有效行为作趋势上下文；积压超 `_AWARENESS_BACKLOG_CAP=900` 时水位跳到最新窗口并记 WARNING（不静默丢）。洞察按 `last_insight_awareness_index`（觉察 append-only 的位置游标）只读新觉察、单批 `_INSIGHT_NOTE_BATCH_SIZE=150`（cap 450），并把当前活跃假设作 `existing_hypotheses` 上下文透传（`build_insight_prompt` 新增形参，system 仍静态、缓存不破）。批量 LLM 调用用更大的 `_COGNITION_MAX_TOKENS=32768`，两个 analyzer 的 `analyze()` 新增 `max_tokens` 形参。issue #169 起，`_AWARENESS_EVENT_BATCH_SIZE` / `_INSIGHT_NOTE_BATCH_SIZE` / `_COGNITION_MAX_TOKENS` 三处常量可通过 `[soul] awareness_event_batch_size` / `insight_note_batch_size` / `cognition_max_tokens` 配置覆盖（默认值仍为 300 / 150 / 32768），适配 80-100K 上下文的本地模型（如 qwen3.8-27B） |
| 觉察的行为依据 | ✅ | `CognitionCycle` 提前触发先读 30 条，满窗夹有无关事件且暂不满足条件时再查到 900 条。使用 `eligible_for_profile_history`，排除界面操作、画像判断结果和未指定内容的抖音搜索按钮。直接点踩和带正文的评论、弹幕可提前触发，原有去抖和次数限制继续生效。 |
| 觉察输入超限 | ✅ | 免费模型明确报告输入过大时，先略过首批只读历史，仍超限时仅对当前批按编号对半拆分。两半分别提取、引用、落盘。单条失败留待下轮。 |
| 觉察的历史回看 | ✅ | 免费路线的带疑惑觉察按当前视图渲染只读历史。紧凑模式沿用新行为的字段过滤。历史事件编号不会进入可引用范围。 |
| SoulEngine.generate_awareness_note() | ✅ | 有事件时生成并持久化 `awareness.json`，空事件窗口跳过模型。 |
| SoulEngine.generate_insight() | ✅ | 只用含有效文字观察的笔记生成并持久化 `insight.json`，无可用观察时跳过模型。 |
| SoulEngine.update_from_feedback() | ✅ | compatibility facade 仍按 feedback event → 假设对象 → rebuild marker 的历史顺序工作；三段分别提取为 `apply_feedback_object()`（confirm→validated+置信度≥0.75，reject→未验证+≤0.35）、`mark_feedback_rebuild()` 与只读 `feedback_result()`。对话结算公开 admission façade `submit_hypothesis_settlement()` / `submit_confusion_answer_settlement()` / `submit_confusion_settlement()` 只构造 immutable payload 并等待唯一 queue worker；仅实际 worker Task 可调用 `_apply_*`。内部层先校验受理时冻结的 `AnchorAdmissionSnapshot`，再读取/创建 immutable ref winner。旧 `settle_*` direct executor、执行期 current-anchor 补抓、claim/lease/segment CAS 与恢复 scanner 均已删除；`applied=1` 才发布对象与全端投影。卡片四动作、legacy、锚建立/释放/恢复、普通 chat settles、探针与疑惑归属重放均已接入同一队列。 |
| SoulEngine.process_feedback_batch_if_needed() | ✅ | **默认是统一兴趣线的 durable owner**：`scheduler.unified_interest_line=true` 时持续读取 pipeline checkpoint 的 feedback cursor 之后的新行，只把显式 `like/dislike/comment/dismiss` 且非 import 的内容反馈转成稳定 `feedback-event-{row_id}` 信号；`checkpointed_enqueue_batch()` 将 buffer+cursor 原子发布到同一 `pipeline_state.json`，再用 `tick_if_buffered()` 消费。hypothesis/import 行跳过但推进 cursor，retraction 保留普通行为折价路径。v0.3.191 升级首次先用 owner-v2 cutover fence 跳过旧 direct-owned 尾部，边界按最大 row id 而非 `created_at`；`feedback_state.json` 只作兼容 provenance。`/api/feedback` 只落账并唤醒 scheduler，不等待 pipeline/LLM；启动时也主动恢复一次。`false` 才回到旧批线。三个调用方接口不变 |
| SoulEngine.record_immediate_feedback_cognition() | ✅ | 单条 `dislike/comment` 可即时写入结构化 cognition card，供插件画像页展示；评论类更新会带上对应内容标题，并以中性直接反馈记录，不预设正负向 |
| 卡片反馈纠偏边界 | ✅ | 卡片 like/dislike 是可撤销的软信号并由后台批处理学习；需要确定性修正时，用户仍可主动前往原有画像页写入持久 override，或在原有对话页用自由文本说明偏好；推荐区不新增纠偏引导入口。单次 dislike 不会直接永久屏蔽主题 |
| DialogueInsightAnalyzer | ✅ | 从聊天轮次提取 `goal/value/interest/dislike/state` 候选信号。无锚的整句寒暄、致谢和明确的暂不表态直接记事件，跳过本轮模型提取。 |
| SoulEngine.learn_from_dialogue() | ✅ | 聊天落 `dialogue` 事件、累计 insight candidate；单条 `interest/value/goal/dislike` 聊天信号到中高置信度时会先写入轻量 cognition update，高置信度或重复出现达阈值后再驱动偏好/画像更新。`SocraticDialogue` 派发这条用户主动学习链时使用 task-local background-admission bypass：空库存或后台 LLM 暂停不会把 `soul.dialogue_insight` 永久 park，但所有 provider 调用仍经过 total gate。若本轮真正新增 `disliked_topics`，偏好落盘后会立即按新旧差集调度共享 `purge_pool_for_new_dislikes`：精确清池先执行，embedding + LLM 精判与完整画像重建并行；行为与手动画像编辑、反馈批处理和避雷探针一致，且不阻塞对话回复。对话 prompt 会如实区分本地长期画像/推荐过滤与平台自身推荐算法 |
| 画像更新台账（`soul/ledger.py`，v0.3.174+） | ✅ | `ProfileLedger` 是画像写点的**只追加审计观察者**：动作结束后一次 `INSERT` 到 `profile_update_ledger`，行含 `outcome(success\|failed)`、before/after 摘要、`diff`（top-level changed keys，≤2000 字符）、`source_refs`、`turn_id`，以及为后续 Wave 预留的 `gate_verdict` / `held_id`。普通写点保持空 `effect_key`；结算主台账和 revise-derived 台账分别使用 ref/content hash 稳定 key，retry 通过 `INSERT OR IGNORE` 补缺且不重复。台账始终是 **best-effort**：写失败只记 WARNING，不阻断业务对象或 `applied=1`；applied receipt 的显式 retry 会再次尝试缺失 observer。`action()` 上下文管理器行为不变。枚举写点见下「[画像写点台账挂钩清单](#画像写点台账挂钩清单)」。CLI 查询：`openbiliclaw ledger [--line] [--days] [--write-point]` |
| 觉察证据链（`AwarenessNote.note_id / source_event_ids`，v0.3.174+；逐条归属 2026-07-26+） | ✅ | `AwarenessNote` 带生成式 `note_id`（uuid hex 前 12）、`source_event_ids` 与 `source_event_ids_approximate`。**优先逐条归属**：awareness prompt 要求每条 note 给出自己依据的事件 id，解析侧校验其必须是本轮实际投喂批次的子集——普通模型只要出现格式错误或越界 id 就整条降级回整批归属并记 WARNING，宁可诚实近似也不要指向从未参与的事件。只有通过校验的逐条引用才是 `approximate=False`；模型给空数组或校验失败时，整批 id 挂到该 note 并标 `approximate=True`。因此消费方可以区分「这几个事件产生了这条观察」与「这条观察出自这批事件中的某处」。 |
| 对话结算 typed 单队列（Wave 1–3） | ✅ | `DialogueSettlementQueue` 的 11 个 `DialogueJobKind` 共用一个无界、非 durable 的 `asyncio.Queue[DialogueJob]` 和一个 consumer；admission 在同一无 `await` 临界段完成 sequence、payload 深拷贝、锚 transition 分类/预约、snapshot 与 `put_nowait`。队列显式跟踪 active job，并以 `ready_for_interactive_submission` 区分“可以立即执行的短用户命令”和“正被长 LLM job 占用”；pending-open 只在前者为真时 admission，否则返回结构化 busy 让客户端重试，不把 required 状态变更排到长任务后留下半截 durable 状态。`AnchorAdmissionRegistry` 显式区分 `persisted/reserved/failed/absent/not_applicable`，同 ref builder 各自 owner-only resolve，failed head 前移且旧引用排空即 GC；每个 dispatch 完成后会从显式 target、冻结 snapshot 或 builder transition 推导受影响 ref 并刷新 durable actual state，因此 targetless `learn` 的内嵌直调与 builder follow-up 解锚都不会遗留旧 generation；刷新仍受 sequence fence 约束，不能把全局 latest 从更晚的同 ref / 跨 ref reservation 拉回。worker 只消费 frozen snapshot：target-specific absent tombstone 不会升级成执行时出现的新锚；锚 relation 与普通 chat settles 在 actual worker 的 coroutine 调用链内直接 `_apply_*`，不递归排队。actual worker、任意层 active child 与 job 结束后的 detached stale child 调用 `submit()` / `submit_and_wait()` 都立即抛 reentry，不 inline dispatch。API runtime 的卡片四动作、pending-open、reconcile、legacy、普通对话学习/结算、锚建立/释放/恢复、探针对话、疑惑 reply/open/attribution replay 均只由队外 producer submit 这一个队列。进程重启可丢失尚未执行的内存 job；durable turn/receipt 保留事实，客户端重试 action 或 GET reconcile 可重新提交，不引入 job table。 |
| 对话结算 worker permit 护栏（`soul/dialogue_settlement_guard.py`，Wave 1–3） | ✅ | actual worker 在 `_run()` 登记 `asyncio.Task` + lifecycle nonce，并只在该 task 的 dispatch context 激活；所有生产 protected mutator façade 均已安装 `require_dialogue_settlement_worker()`。guard 不提供 inline/delegated child 授权：worker 创建的 child 即使继承 `ContextVar` 也不能 mutation，父 job 结束与下一 job 开始都不会改变拒绝结果。热重载严格按 accepting drain old → atomic pause → exact revoke old → start/register new → publish new 交接：drain 等待期间仍接收外部 job，`join()` 返回到 `_accepting=False` 之间没有 `await`，不会出现观察到 idle 后又漏进一个 job 的缝隙；超时则从未进入 paused 状态。失败回滚只给已 drain 的 old worker 分配 fresh nonce，旧 `finally` 只能 `clear_if_current` 自己的旧 tuple。API request task、后台 child 与第三个 direct compatibility callsite 均 fail closed；CLI/OpenClaw 两处显式 `legacy_direct` 位于 runtime guard 边界之外。 |
| 对话学习 LLM 在线内串行（Wave 1–3） | ✅ | runtime dispatcher 的 `learn` 分支在 `_background_admission_bypass` 内由唯一 worker 直接 await 完整 `learn_from_dialogue`，不 detached、不进 task registry，也不在整段 mutation 外包 timeout；provider 自身有限 timeout 保持不变。双 job 阻塞验收固定 `max_active=1`，0.5 秒窗口 heartbeat ≥10，force_tick/exploration/OpenClaw 调用均为 0；queue 结构化记录每项 `queue_wait_ms` / `run_ms`。探针 classifier 也只在对应 typed job 中调用一次，弱正向的 `ExplorationIntent` 在 worker permit 结束后交回既有 exploration 路径，未把 exploration writer 吞进队列。 |
| 对话确认入口与锚（Wave A–D + 单队列 cutover，v0.3.182+） | ✅ | `DialogueAnchorManager` 持久化至多一个 `{kind,ref,generation,established_at,unrelated_streak,origin_turn_id,ambiguous_count}`，四种释放为结算、连续两轮 unrelated、2h TTL、replaced。card discuss 在 admission 先建立 owner reservation，worker 内把 durable payload 从 `pending` 改为 `discussing` 后建锚；建锚失败立即补偿回 `pending`。不存在 `attempt_token/discussing_at` CAS 或 stale scanner；GET 只提交 `card.reconcile`，由 worker 把没有对应 active anchor 的 orphan `discussing` 校正回 `pending`。学习任务入 LLM 前校验一次 ref+generation；LLM 返回后的首个持久副作用由 `note_relation(expected_generation=...)` 在同一状态锁内完成重读+CAS，engine 必须消费返回值，失配整批丢弃、WARNING 并写 `anchor_stale_generation_drop`。结算赢家 payload 固化 `anchor_generation`，applied 收据只能释放该代，同 ref 新锚不会被旧收据碰掉。待聊列表主动 open 以 `pending_open` 建锚且不受 12h/72h 时间 gate；这种卡片仍保持 `pending`，其 defer 会先持久化 `deferred`，再按 origin turn + generation 精确释放锚，不能只覆盖传统 `discussing` 卡。系统疑惑提问也建锚，系统假设卡等待用户操作。Dialogue 回灌统一读取所有 session 的 completed `{chat,hypothesis,confusion}` scope（含 agent-only 疑惑 question，probe 仍排除），而 API turn 列表继续按 session 过滤；durable 请求把产生端 session 逐请求传给学习 payload。新客户端只在对话卡片主动结算假设，三处认知更新区与 CLI 列表均只读；deprecated legacy API 仅为旧客户端转发兼容。归属矩阵、ambiguous/Jaccard 防双计与 confusion FIFO 语义不变。 |
| Turn 级上下文绑定（2026-08-01） | ✅ | `DialogueTurnContext` / `DialogueTurnBinding` 是 frozen typed value object；digest 覆盖 canonical target 事实而不覆盖 capture 时间。API 在 user INSERT 前冻结 `kind/ref/generation/title/evidence`，`SocraticDialogue`、learn queue、engine analyzer、raw event、candidate/ledger provenance 与 settlement 只消费同一 binding；bound stale 只能 drop，不能读取 current anchor 猜测归属。CLI/OpenClaw 继续显式 `legacy_direct` 兼容。 |
| 三端「聊聊口味」长列表与证据展示（v0.3.191+） | ✅ | `/web`、`/m/` 与扩展 side panel 的确认卡 / 疑惑提问都按自然高度进入独立滚动区，不会在固定页高中共同缩短后被裁掉；待聊 inbox 自己限高滚动，底部 composer 始终留在视口。三端重绘遵循 stick-to-bottom：只有读者原本贴近底部或主动发送 / 进入页面时才跟随最新消息，向上阅读则保留 `scrollTop`，并按 durable turn id 恢复已展开依据；移动端额外保留草稿与焦点。共享 renderer 会过滤纯数字、UUID、事件 / note 前缀、BVID 与裸哈希等机器 ID，若无可读证据则整块「依据」隐藏；这只是 UI 展示清洗，不修改 durable payload 或内部证据归属。移动 Web、桌面 Web 与扩展 side panel 现按 `session=popup` 读取并对齐 `{chat,hypothesis,confusion,probe,avoidance_probe}` 可见历史；`delight` 仍留在推荐卡的独立内聊中。真实三端请求验证覆盖长卡、待聊独立滚动、探针聊天跨消息 / 主对话恢复、结算状态跨客户端投影与 composer 可见性。 |
| 对话窗口 + 时间事实（v0.3.182+） | ✅ | `DIALOGUE_WINDOW_TURNS=20`：`_history_to_messages` 截断到最近 20 轮。legacy 历史保留创建时定死的本地绝对前缀 `[MM-DD HH:mm]`；Agent 历史以引用记录分开保存 `role`、`content`、`local_time` 和可选 `reply_context`，避免时间标签成为回答模板。有较早轮次时，将最新用户发言及其后全部记录单列为时间更晚的最近一轮，减少相似编号混淆；两段合起来仍保留完整窗口、后续假设/疑惑卡片和原顺序。SQLite 无时区 `created_at` 仍由公开 `format_dialogue_turn_timestamp(..., local_timezone=...)` 单点转本地；当前时间只追加在当轮 user prompt 尾部。legacy 非 CLI Dialogue 回灌所有 session 的 completed `chat/hypothesis/confusion`（probe 排除），显式 Agent `session_id` 仅恢复本会话；API 可见列表仍按 session 过滤。 |
| 对话学习证据 | ✅ | `DialogueInsightAnalyzer.extract()` 只采纳完整的记录。同轮同一兴趣只计一次，喜恶矛盾或同一对象同时肯定和否定时均不处理相应项。去重和工具使用过滤后最多留三条候选。 |
| 纯身份和功能询问 | ✅ | 无待确认话题且整句只问身份、功能或助手对自己的了解时，跳过对话偏好提取。照常回复并保留对话事件。 |
| 对话证据进入历史前复核 | 已实现 | 画像抽样、偏好分批和觉察窗口共用对话筛选。没有待回答问题的纯寒暄、未表态和身份功能提问不占历史名额。原始对话照常保存在事件层。 |
| 对话结算 settles（v0.3.182+；单队列 executor） | ✅ | `build_dialogue_insight_prompt(..., anchor=None)` 保持模块级静态 system + `sort_keys=True`，记忆与清单等结构段采用紧凑 JSON，非空 anchor 只在 user message 加契约。`learn_from_dialogue` 仅在**无活锚的 scope='chat'** 处理检索式 settles；锚定轮跳过检索式 settles，`support/contradict/revise/answer` 由锚处理器在当前 worker 内调用 `_apply_*`。普通 `speculation/insight/confusion` settles 同样直接调用 worker-only apply，不再 submit 自己，也不直调旧 direct executor。apply 总是先采用 stored winner payload，按 frozen kind/ref/generation 做 exact validation；stale/failed dependency 在 receipt 前终止。故障边界固定为 event → object → derived → rebuild marker → `applied=1` → projection → anchor release，并提供七个精确 checkpoint。object、derived upsert、marker set-union 与 ledger stable key 均可安全重放；`applied=1` 后只走 publication-only，不再调用前三类 mutator。白名单仍等于当轮 `active_list`，台账保留 `turn_id`；hash8=SHA-256(NFC+strip+空白折叠)hex 前 8，碰撞升 hex16。 |
| 疑惑对象「看不懂」（`soul/confusion.py` + `confusions` 表，v0.3.175+） | ✅ | 当系统无法干净解读某行为时产出**疑惑**（不写画像，只驱动澄清与冻结）。两产生源：①觉察——`analyze_with_confusions()` + 独立 builder `build_awareness_with_confusions_prompt`（静态 system，入 invariance 清单；`analyze()`/`build_awareness_prompt` 一字不动，`cognition_cycle` 切新 API 属有意变更），候选 ≤2/轮、白名单校验落库；②推测僵局——`SpeculatorTickResult.stalemate`=expire 时 `0<confirmation_count<threshold`（现存字段判定），pipeline 转疑惑。状态机 `open→clarifying→resolved\|dismissed`（+TTL `expired`）；`clarifying` 全局 ≤1 由 partial unique index 跨连接原子保证。**（issue #352）** 两个产生源在插入时写 `expires_at = now + CONFUSION_TTL_DAYS`（30 天，校准为 72h ask 冷却 × 10 个待聊可见槽位）；历史 `expires_at IS NULL` 行按 `created_at + 30 天` 回退，因此无需数据迁移即可清空存量。TTL 扫描从「awareness 真正 due 的 12h 分支」移入**每日** `_cleanup_stale_pending`（在 `result.ran` 提前返回之前），并改为读取全部 open/clarifying 行——原先继承 `list_confusions` 的最新 200 行窗口，导致最老、真正到期的行永远扫不到 |
| 疑惑澄清三路 + 唯一结算所有者 + 冻结（v0.3.182+） | ✅ | **ask**：durable chat `scope="confusion"` 先 claim `clarifying` 并立即建锚，72h 冷却持久化于 `asked_at`；待聊列表的显式用户 open 可传 `ignore_cooldown`，只绕过时间冷却，数据库 partial unique index 的全局 `clarifying <= 1` 仍强制生效。API 完成侧效应不再调用 `resolve/defer`，唯一所有者是串行学习队列中的锚处理器。分类结果先写 `confusions.replay_queue`（FIFO、上限 5、超限逐出最旧并记 dropped 台账），队头失败保留，新轮只能入尾；成功后从队头续跑。四种锚释放都会清队列并记 dropped；12h `CognitionCycle` 先重放**任意状态的非空队列**（覆盖 resolve 已提交、pop 前崩溃的 terminal 行，并续做未 applied 对象收据），再扫描晚于 ask receipt 且 completed、尚无 payload receipt 的 classification gap。三出口仍为 `real_interest` / `proxy_behavior` / `dismissed`；两次 ambiguous 走 defer，恢复 open 行时不重复增加 defer_count。topic 冻结与 held-update 重放状态机保持不变。 |
| 待聊确认 inbox 生命周期（`api/app.py` + `soul/profile.py`，issue #352） | ✅ | 待聊是「可操作收件箱」而不是归档。`_hypothesis_confirmation_items()` 在原有 `validated` / 置信度 ≥0.60 / 结算收据过滤之上增加两条：①`user_verdict` 非空即跳过——结算收据按标题 hash8 存，标题改写后收据对不上，只有判词能持久阻止已裁决假设回列表；②最后活跃时间超过 `_PENDING_CONFIRMATION_MAX_AGE_DAYS`（30 天，与疑惑 TTL 同一 ask 预算校准）即不再进入列表与 `total`。最后活跃时间取新增的 `InsightHypothesis.last_seen_at`（`merge_insights` / `dedupe_hypotheses` 合并时取最新，`_build_hypothesis` 首次生成时等于当天），旧 JSON 缺该字段回落 `created_at`；排序与窗口共用同一时间戳，避免「被反复加固的老假设」既不被淘汰又排不到列表。不删除任何数据，超龄假设继续参与画像与洞察视图；`total` 仍为窗口内去重后的候选数（列表仍限 10 条），「总数 > 可见数」随窗口收窄自然收敛 |
| 态势门控（`soul/posture_gate.py`，v0.3.176+） | ✅ | 深层写入一致性门控（Phase 3）。接受判断前核对对象完整性、字段唯一性和说明类型。`build_posture_gate_prompt` 静态 system（三判定 accept/downgrade/reject + 「冲突不是错误是新假设」）+ `sort_keys`（入 invariance 清单）。`PostureGate` 三模式：`off`=完全旁路、**门控 LLM 零调用**、逐字节等价；`shadow`(默认)=**commit boundary 捕获不可变快照**（before/after/source_refs/gate_id），异步旁路任务只消费快照（判定前对活状态再写入不污染判定，带断言）、判定落台账 `shadow_*`、provider 异常/非法 JSON/非白名单 verdict 均落 `shadow_error`、**零延迟不阻塞原写入**；`enforce`=同步判定，同一组判定错误保守 downgrade 且 `GateDecision.is_error=True`，供重建调用方保留 marker 重试；只有明确白名单 accept/downgrade/reject（含真实 refusal）为 `is_error=False`。**深层线归一后**（见「深层影响唯一模式」），有效接入点为两条：①对话 goal/value/state 深层候选（interest/dislike 快线不过；downgrade 置信=confidence×0.6 转 insight）；③soul 整份重建，泛化承载三触发源（dialogue / feedback_batch / confirmed_hypotheses），判定快照按 spec 携带 compact 兴趣 diff 摘要（`interest_diff`：added/removed/changed + 计数，条目仅留 name/category/weight/evidence_count，剔除占字节约 55% 的四个时间戳字段；#288），downgrade/reject→放弃本次 rebuild + 台账。**接入点②（管线 VALUES/CORE 层 updater 门控）已随 P1 退役**：`update_layer` 对 VALUES/CORE 直接封死 no-op + WARNING，不再有逐层门控。新 caller `soul.posture_gate` 注册 usage recorder。enforce 受 save-time 三条件校验（见 config.md，`posture_gate_force_enforce` 逃生门） |
| 疑惑代理行为证据折价（v0.3.176+） | ✅ | 疑惑 `resolve()` 走 `proxy_behavior`（误读）出口时，对 `evidence_refs` 中可解析为事件 id 的关联事件调用 `Database.discount_events_by_confusion`（`sources/event_format.apply_confusion_discount`）：盖 `metadata.discounted_by_confusion=true` + `signal_strength` 折至 0.2（与 retraction 折价同底、幂等不回升）。非 id ref（话题/note）跳过；`real_interest` 出口不折价 |
| topic 生命周期状态机（`soul/topic_lifecycle.py`，v0.3.177+） | ✅ | interest（flat 与 Onion domain 两层）叠加状态元数据 `state ∈ {trial\|active\|decaying\|archived}` + `evidence_count` + `last_evidence_at` + `parent_topic`；旧数据缺字段默认 `active`，且**默认 `active` 的 topic 序列化不写这些键**（回放门：`interest_tag_to_dict` 只在非默认时 emit）。跃迁（常量带首轮校准注释，见模块 docstring）：新 topic 首见→`trial`；证据 ≥5 **或** 持续 ≥7 天→`active`（`apply_evidence`，接在 `analyze_events`/`learn_from_dialogue`/反馈批**以及增量 pipeline `layer_updaters._update_interest`** 的偏好写 chokepoint，每次分析计一次证据；增量 pipeline 是日常浏览的主路径，早期漏接导致这条路径产出的 interest 没有 `state`，而 `get_state()` 把无 state 读成 `active`——新 topic 因此跳过 trial 直接参与推荐权重，12h `scan_lifecycle` 也不会补，因为无 state 的 interest 看起来已经是 active）；`last_evidence_at` 静默 ≥30 天→`decaying`（权重×0.5）；再 ≥30 天（共 60 天）→`archived`（不删）；`archived`/`decaying` 遇新证据→直接复燃 `active`；**衰减扫描 `scan_lifecycle` 并入 12h `ProfileConsolidator`**（`last_evidence_at` 缺失的旧 topic 永不被扫衰减，避免启用即团灭）；**dislike 改「归档+避雷」**（`archive_topics`：匹配 topic 置 `archived` 保留台账，不再从库删）；**细分提议**（子类占父域权重 ≥60%）只经 `topic_subdivision_proposal` 记台账不执行（shadow）。所有跃迁进 `profile_update_ledger`（`topic_lifecycle` 写点）。**最小消费**：见下「觉察提炼节奏」下方 `topic_lifecycle_serialization` 开关（默认 off） |
| 觉察提炼节奏（`soul/cognition_cycle.py`，v0.3.182+） | ✅ | 除 12h 兜底节流外支持未提炼有效行为 ≥30 或强信号提前触发；`asyncio.Lock` 保证 due-check + watermark 单飞，state JSON 以 tmp+fsync+`os.replace` 原子写，失败/取消不推进水位。每次真正 due 的周期还调用 `confusion_replay_hook`：先重试已持久化 classifier 输出，再扫描 completed clarification crash gap；失败 best-effort 留待下轮，不阻断 awareness/insight 与 pending rebuild hook。**（v0.3.236，issue #344）** 提前触发加去抖：两次间隔 ≥30 分钟、每 12h 窗口最多 4 次，`early_trigger_count / early_trigger_window_started_at / last_early_trigger_at` 落 state（重启不重置）；awareness / insight 分片之间捕获 `LLMBudgetExhaustedError`，记 `budget_exhausted / budget_detail` 并停在该分片，水位/游标保留、`last_*_at` 不推进，预算窗口滚动后从断点续跑而不是重放整批 |
| 兴趣探针聊天情绪判断 | ✅ | `/api/interest-probes/respond` 的 chat 分支会先让对话引擎回复，再用非 JSON 的单词分类 LLM 调用判断 `strong_positive / weak_positive / neutral_deferred / neutral / negative`（系统提示是 `llm/prompts.py:build_probe_sentiment_prompt` 的静态常量，走 prompt 缓存），失败时回退关键词；强正向直接确认，弱正向进入短期探索 buffer，`neutral_deferred`（用户主动说「先放着」「稍后再看」）走 defer 搁置状态机，`neutral`（态度模糊，如「再看看」）不改状态，避免一句“有点意思”立刻写成长期兴趣 |
| 账户同步事件分析 | ✅ | 后台低频同步导入的 `view/favorite/follow` 事件会复用 `analyze_events()` 进入偏好与画像链 |
| 小红书初始化画像信号 | ✅ | `openbiliclaw init` 会把插件解析到的小红书 `saved/liked/xhs_history` 转成 `favorite/like/view` 事件，并与 B 站历史、收藏、关注一起进入 `analyze_events()` 和初始画像 history |
| Instagram 初始化画像信号 | ✅（init-only） | 用户显式启用后，`openbiliclaw init` 把同源只读任务确认的 `instagram_liked` / `instagram_saved` / `instagram_following` 分别映射为 `like` / `favorite` / `follow`。任务必须先解析当前数字账号并按 account key 分区；partial 保留已确认事件但不声明完整快照，普通浏览/Feed 曝光不进入画像。 |
| 抖音初始化画像信号 | ✅ | `openbiliclaw init --yes-douyin` 会把插件解析到的抖音 `dy_post/dy_collect/dy_like/dy_follow` 转成 `view/favorite/like/follow` 事件，并进入偏好分析和初始画像 history |
| GitHub 初始化画像信号 | 🧪 接线；验收见 ledger | 选中 GitHub 且解析出公开账号后，后端通过官方 REST 读取 public starred repositories，并把每个 Star 转成 `favorite` 事件进入同一偏好分析与初始画像 history。它不依赖扩展、不读取私有仓库，也不进入后台增量账号同步；真实终态见 GitHub acceptance ledger |
| Durable 行为事件增量画像 | ✅ | profile 已存在时，`POST /api/events`、推荐点击与带画像语义的 source task 只经 `EventIngressService` 提交 durable event 并 wake。app-owned scheduler 的 `profile_events` generic consumer 与 `content_feedback` consumer 按显式 owner、各自 cursor 扫描，使用 event-row 稳定 signal ID，通过 `checkpointed_enqueue_batch()` 原子发布 buffer+cursor，再调用 `tick_if_buffered()`；独立周期维护才调用完整 `tick()`，HTTP 不直调 pipeline/LLM。retraction 投影在 generic cursor 前完成；hypothesis/import feedback 由其它 owner 处理或只越过 feedback cursor；rejected/not_initialized 不入 pipeline。 |
| 小红书 / 抖音 / YouTube / 知乎 / Reddit / Linux.do 增量画像事件 | ✅ | profile 已存在时，带画像更新语义的 bootstrap task-result 新增事件会经 durable ingress 后进入 generic profile-update owner，参与后续分层画像更新；知乎 / Reddit / Linux.do 普通 fetch smoke 默认不进入画像，周期任务则由后端 `incremental=true` 标记放行；Linux.do 只接收插件归一化后的事件，不接收 Cookie 或原始响应 |
| Retraction 确定性折价（双面） | ✅ | 用户撤销的正向行为（unlike/unbookmark/unfollow/undo-retweet）不再以满强度留在画像证据里。**内存面**：`ProfileUpdatePipeline.ingest_batch()` 开头新增原子折价预处理，早于任何阈值消费（`_update_layer`）——同批 / 既有缓冲中同 identity key、事件类型 == `retracted_action`、且事件时间早于 retraction 时间的正向信号被折价（`metadata.retracted=true`、`signal_strength=min(现值,0.2)`）；乱序到达用内存 tombstone `(identity_key, action) → retraction 事件时间`（TTL 24h / cap 500 逐出最旧）处理，`like→retract→like` 的重新点赞（事件时间晚于 retraction）不折，事件时间缺失保守不折。**离线重读面**：`Database.mark_positive_events_retracted()` 由 generic durable event consumer 在推进 cursor 前严格投影，并被 `openbiliclaw init` 全量重建 / 12h 认知整理等重读路径复用；旧 `apply_retraction_db_marks()` 只保留 deprecated embedder 兼容，不再由 HTTP ingress 直调。迟到正向事件（account_sync 回填旧 like）在 MemoryManager 规范化落库时对账已存 retraction 行。identity key 复用共享 `sources/identity_keys.py`（tweet_id / bvid / mid / xhs note_id）。`retracted_action` 白名单 `{like,favorite,share,follow}`，越界跳过 + WARNING。|
| Retraction 渲染标记与回放不变性 | ✅ | `sources/event_format.render_retraction_marked_events()` 给 `metadata.retracted` 为真的事件在渲染时给 context 追加「(已撤销)」——两个重读 events 的 LLM 消费面（`build_preference_analysis_prompt` 偏好 + `build_awareness_prompt` 12h 认知觉察）共用该函数自动生效，兼容 dict 与 DB 返回的 JSON 字符串两种 metadata 形态；折后 0.2 强度经既有 preserved keys 自然进入 prompt。偏好 system prompt 追加一条静态撤销语义规则（rule 12b，仍是模块级常量，prompt-cache 调用不变性不破）。回放不变性作用域=事件渲染文本：无 retraction 标注的事件集渲染字节一致（`tests/test_event_retraction_discount.py::test_event_rendering_invariance_without_retractions` 兜底）|
| ToneProfile | ✅ | 从 `OnionProfile`、偏好摘要和近期反馈推断 `density/warmth/playfulness/directness`，统一驱动推荐、画像和聊天语气 |
| Cognition updates | ✅ | 在反馈刷新和聊天学习后生成 `interest_added / dislike_added / profile_shift` 结构化 cognition card，包含 `summary / context_line / source_label / expand_hint / impact / reasoning / evidence / source / created_at`，供插件提醒与画像页展开展示；即时反馈和聊天会尽量指出具体内容或本轮聊天，聚合判断则保守回退到”基于最近几条相关内容” |
| Layered profile cognition | ✅ | `OnionProfile` 新增 MBTI / Values / Interest 等分层，画像生成会同时消费 `history + preference + awareness + insights`，避免把兴趣 topic 堆成整段画像 |
| 兴趣和避雷探针补位 | ✅ | 只为有空位的池生成候选。避雷按来源余量分配整数配额。逐条验证置信度、依据、理由和搜索词，损坏的项不影响同批完整的建议。 |
| 猜测兴趣系统 | ✅ | `InterestSpeculator` 定期通过 LLM 过采样生成猜测兴趣方向，并按 `[scheduler]` 的 generation interval、TTL、cooldown、确认阈值和上限运行；候选带 `probe_mode=near/lateral/bridge/wildcard` 四档距离，普通 `near` 池最多 5 条，`lateral/bridge/wildcard` 挑战池单独最多 3 条；通过事件或用户确认后按来源权重转正为正式兴趣，未确认则拒绝并冷却；`tick/force_tick` 会读取最新 `probe_feedback_history`，确认/拒绝/探针聊天后的 domain 不会被旧快照重新生成 |
| 探针「暂时忽略」（defer/搁置） | ✅ | 用户对探针点「暂时忽略」（或聊天说「先放着」）时，`user_defer_speculation` 把探针置为 `status="deferred"` 并按阶梯隐藏：第 1 次 7 天、第 2 次 14 天（`PROBE_DEFER_DAYS`），第 3 次（`PROBE_MAX_DEFERS`）耗尽转 `rejected` + 30 天 cooldown（走 TTL 过期语义，记 `defer_exhausted`，**不**进 handled 集，冷却后可重新猜——区别于显式 reject 的永久拉黑）。`deferred` 探针从所有读侧（pending 端点 / WS 推送 / `get_active_speculations`）消失；`tick/force_tick` 维护段的最后一步 `revive_deferred` 在 `deferred_until` 到期后把它复活为 `active`（重置 `created_at` 给新 TTL 窗口、`confirmation_count` 夹到阈值-1，保证复活后先以探针形式再露面而非静默转正）。避雷探针有对称的 `user_defer_avoidance` / `revive_deferred_avoidances`（复活排在 compaction 之后） |
| 桌面 Web 探针即时反馈与撤销 | ✅ | 正向兴趣和避雷探针的 `confirm / reject / defer` 在消息抽屉与画像页复用同一稳定 action key，先即时隐藏或更新卡片，再保留 10 秒撤销窗口；撤销不调用 respond API，提交失败恢复原卡。`chat` 需要对话回复和情绪分类，继续直接调用后端，不进入可撤销屏障。 |
| 短期探索 buffer | ✅ | `exploration_buffer.py` 把弱正向聊天、推荐喜欢、惊喜喜欢、普通点击和负反馈汇总到 `discovery_runtime_state["short_term_exploration_buffer"]`；7 天内显式弱证据累计到阈值后以 `buffer_promoted` 写回兴趣，负向反馈会进入 48h 冷却并抵消分数 |
| 不喜欢领域探针系统 | ✅ | `AvoidanceSpeculator` 与正向兴趣探针并行运行，最多 5 条 active 避雷假设；只在用户确认或显式负向证据达到阈值后写入 `disliked_topics`，未确认前不参与 discovery / recommendation 过滤；生成前会读取最新 `avoidance_probe_feedback_history`，确认/否认/探针聊天处理过的方向不再作为 active 避雷探针重复出现 |
| INTEREST 更新带认知语境（2026-07-27+） | ✅ | `_update_interest` 把近期认知尾巴（`profile.recent_awareness[-5:]` / `active_insights[-5:]`，与 `regenerate_portrait` 同窗口）经 `analyze_events(awareness_notes=…, active_insights=…)` 传入偏好分析 prompt 的 `<recent_awareness>` / `<active_insights>` 段——小批事件不再在真空里被解读。init 分片与反馈批刻意不传（init 无认知、反馈按字面判断），不传时 prompt 逐字节等于旧版（`TestPreferencePromptCognitionContext` 钉死）。真实 LLM A/B：top-8 兴趣保持不变，带语境版把同主题事件归并进既有兴趣而非另立条目 |
| ROLE 增量更新器 | ✅ | `_update_role`（`build_role_delta_prompt`，基于信号证据 + LLM diff-protection）；跳过无文本证据的请求，只有布尔值 `changed=true` 才更新，优先当前状态，每次最多一项 |
| ~~VALUES/CORE 增量更新器~~（P1 已退役） | ⛔ | `_update_values` / `_update_core` 仍作为 delta-prompt 库函数保留（直接工具/潜在重建输入复用），但**已从 pipeline dispatch 摘除**：`update_layer` 对 VALUES/CORE 封死 no-op + WARNING。深层变更改由「假设确认 → 门控下 soul 重建」唯一模式驱动，见下文「深层影响唯一模式」 |
| v0.3.74 Soul 结构化 JSON 容错统一 | ✅ | ProfileBuilder、PreferenceAnalyzer、DialogueInsightAnalyzer、AwarenessAnalyzer、InsightAnalyzer、LayerUpdaters 和 InterestSpeculator 都收敛到 `llm.json_utils`，每个任务用 predicate 约束自己需要的 schema；MiMo / 非 OpenAI wrapper 不再只修 awareness 一处 |
| v0.3.147 画像上下文缓存前缀保护 | ✅ | PreferenceAnalyzer、ProfileBuilder、AwarenessAnalyzer、InsightAnalyzer、InterestSpeculator 和 AvoidanceSpeculator 的结构化 prompt 已经把 history / preference / soul_profile / profile_summary 放在 user message；调用 `LLMService` 时在支持路径上关闭额外 core memory 注入，避免把同一份动态画像再次拼进 system prompt |
| 画像 → LLM 序列化门面 (`soul/profile_views.py`) | ✅ | 三个内容管线序列化器 `build_profile_summary` / `compact_content_prompt_profile_summary` / `build_query_generation_profile_summary` 及 archived-topic 序列化开关的规范实现都在本模块；`discovery/strategies/_utils.py` 只保留向后兼容 re-export。所有 view 是**有效画像的纯确定性函数**（同输入两次调用字节一致），三个内容管线 view 均排除 `personality_portrait`。字节对拍见 `tests/test_profile_views.py`（3 画像 × 3 view = 9 组），结构守护断言三序列化器仅定义于本模块。认知投影 `build_cognition_profile_view_v1` 另外完全排除无界增长的 `archived_interests` 台账（issue #342），台账仅存库、分析器仍从库内做归档去重与复燃；剔除在 `preference_prompt_payload()` 门面执行，故 legacy 与 compact-v1 一致，无台账输入仍逐字节不变 |
| 关键词画像的向量读取 | ✅ | 兴趣、避雷均可完整保留时跳过向量读取。需要挑选时，两个阶段在本次构建内按原文复用有效向量及其范数，缺失与异常可重试。 |

## 画像 → LLM 序列化门面 (`soul/profile_views.py`)

所有把画像对象转成 prompt 文本 / dict 的序列化逻辑集中在 `soul/profile_views.py`
一个模块（spec 不变量 V1）。`discovery` / `recommendation` / `runtime` / `sources`
的内容管线消费这些 view，不再各自造序列化分支；历史 `discovery/strategies/_utils.py`
导入路径通过 re-export 保持不断。

`set_topic_lifecycle_serialization()` / `topic_lifecycle_serialization_enabled()` 同样由该门面
持有进程级开关；`build_profile_summary(exclude_archived_topics=None)` 默认读取它，并在开启时
同时排除 Onion domain 与 flat tag 的 `archived` 项。API、CLI 与 replay 都应直接设置这一
canonical owner；`discovery.strategies._utils` 的同名符号仅用于旧调用方兼容。

`core_preference_summary(preference, *, onion_interest=None, manual_dislikes=frozenset())` 为 `MemoryManager.get_core_memory()` 投影生效的兴趣、避雷、常看作者、观看风格和探索开放度。分层画像优先使用具体兴趣。开启归档过滤后，先过滤整个归档领域再展开。旧格式不带内部衰减游标。对全部避雷项沿用推荐规则检查正向兴趣，额外排除同名单字，按权重稳定去重后取前五条。避雷摘要先取仍生效的手动领域和子项，再取其他领域，去重后最多五条。

四个结构化 view：

- `build_profile_summary` — 规范结构化画像（排除 `personality_portrait`），所有源平台
  内容 prompt 的统一输入。
- `compact_content_prompt_profile_summary` — 对 `build_profile_summary` dict 做高频
  内容 prompt 的裁剪（20 核心 / 48 兴趣 / 32 域 × 16 specifics / 12 recent，长期避雷
  不裁剪）。实时文案传入按内容选好的标签时保留标签顺序。
- `build_query_generation_profile_summary` — discovery 关键词 / 领域生成用的查询瘦身
  口味 view（MMR 多样化、embedding 可选）。可选的 `embedding_lookup` 只读本地缓存。
  仅在兴趣或手动优先后的避雷候选需要裁剪时读取。兴趣需要裁剪时仍与完整避雷候选池比较。
  复用范围限于本次调用，下一次构建可立即使用更新后的缓存。
  向量范数为零或非有限时按未命中处理。没有可用向量时沿用原来的兴趣和避雷顺序。
- `build_cognition_profile_view_v1` — 认知链路（偏好分析 / 觉察 / 觉察+困惑 / 洞察四个
  `compact-v1` builder）的确定性投影：soul 与 preference 成为 cache-stable 稳定块，
  近期觉察 / 当前洞察进 volatile 块。正向兴趣集合按 `state="archived"` 过滤，并**完全
  排除只增不减的 `archived_interests` 台账**（issue #342：单实例 4,752 条 / ~1.6 MB 被
  每次 cognition 调用重复序列化）。台账仍保留在持久化存储中，偏好分析器继续从库内做
  归档别名去重与证据驱动复燃。剔除发生在 `preference_prompt_payload()` 这个 prompt
  payload 门面，因此 `legacy` 与 `compact-v1` 都不再序列化台账；**无台账输入的 prompt
  仍逐字节不变**，回放与缓存前缀契约不受影响。

另有两个字符串 view：`chat_core_memory`（聊天核心记忆拆 stable/volatile 两块，Task 6）
与 `speculation`（猜测器 prompt 的画像段，Task 7）。`speculation` 委托画像自身的
`to_llm_context(include_portrait=False)`，把兴趣猜测器 / 避雷猜测器此前各自内联的字符串
分支收口进门面（零行为变化、排除画像），由 `tests/test_profile_views_guards.py` 的 sentinel
排除 + 两次调用字节一致守护，并对拍 `tests/golden/profile_views/speculation__*.txt`。

两个仅供 discovery 侧调用的叶子工具（`normalize_match_text` /
`_coerce_query_embedding_vector`）也落在本模块并由 `_utils` re-export：查询生成 view
依赖它们，而 `soul` 层**不得** import `discovery`，因此它们下沉到 soul 后再回流。

> 新增携带画像的 prompt 前先查 [画像使用登记表](../profile-usage.md)，并复用本模块
> 的 view，不要自建序列化器。

## 猜测兴趣系统 (Speculative Interest Lifecycle)

系统会主动探索用户可能感兴趣但尚未接触的领域。通过心理学桥接推理，从已有兴趣模式中推断新方向。

### 生命周期

```
生成 (Generate) — LLM 根据画像猜测 3-5 个新方向（每 10min / init / 启动时）
    ↓  受活跃猜测数上限限制，到达上限则跳过
活跃 (Active) — 每次事件 ingest 做关键词匹配观测
    ├→ confirmation_count >= threshold → 转正 (Promote)
    │    创建 InterestDomain(source="speculated", weight=0.3)
    │    合并入 OnionProfile.interest.likes
    └→ TTL 到期未确认 → 拒绝 (Reject)
         加入冷却列表 (cooldown_days=7)
         冷却期间不再猜测该方向
```

### 数据结构

- **SpeculativeInterest**: domain, category, reason(心理学桥接), experience_mode, entry_load, `probe_mode`, confidence, ttl_days, confirmation_count/threshold, `confirmation_source`, `confirmed_at`, status(`active/confirmed/promoted/rejected/deferred`), `deferred_at`, `deferred_until`, `defer_count`
- **CooldownEntry**: 被拒绝的方向 + 冷却到期时间
- **SpeculativeState**: 活跃猜测 + 冷却列表，存储在 `data/memory/speculative_state.json`

### 两个猜测来源

1. **周期性生成**（默认每 10min）：专用 prompt `build_speculation_generation_prompt()` 深度推理，并额外标注 `experience_mode` / `entry_load`。Init 和进程启动时强制触发一次
2. **偏好分析附带**：`PreferenceAnalyzer` 每次分析事件时产出 `speculative_interests`，作为种子注入

### Active Pool 多样性

- generation 不再把 LLM 返回的前几条候选直接塞进 active pool，而是先过一层本地 balanced selector
- selector 会把既有 active pool 也作为选择上下文，优先补缺失的 `experience_mode` / `entry_load`，再按 confidence / weight 补齐剩余槽位
- selector 还会执行 distance-band quota：当存在挑战候选时 `near` 最多约占 40%，并尽量保证 `lateral/bridge/wildcard` 至少有一条进入 active pool
- 当模型没有提供足够丰富的候选时，会自动降级回普通排序，不阻塞 speculative 生成

### Probe Distance Bands

`probe_mode` 是探针距离，不直接作为用户文案：

| probe_mode | 语义 |
|------------|------|
| `near` | 靠近已知兴趣的低风险确认 |
| `lateral` | 同一能力 / 审美 / 需求下的横向相邻方向 |
| `bridge` | 从已知兴趣桥接到另一个内容域，挑战但可解释 |
| `wildcard` | 更远的探索项，用于打破短期口味收窄 |

`SpeculativeInterest.challenge` 对 `lateral/bridge/wildcard` 返回 `True`。`GET /api/profile-summary`、`GET /api/interest-probes/pending` 和 `interest.probe` runtime event 都会暴露 `probe_mode` 与 `challenge`，让 UI 可以区分普通确认和挑战探针。挑战探针有独立 active 额度：普通 `near` 继续使用 `scheduler.speculation_max_active`（默认 5），挑战池固定最多 3 条，不再被 5 个普通探针占满后挤掉。

### Probe Novelty Guard

- LLM 生成候选和 `PreferenceAnalyzer` seed 注入都会经过 `ProbeNoveltyGuard`
- guard 会收集画像 `interest.likes[*].domain`、画像 `specifics[*].name`、active speculation、cooldown speculation、近期 probe history 和已处理 probe feedback
- 第一版使用规范化字符串和中文 bigram overlap 做本地判重，不引入 embedding 成本
- 与已有画像 domain / specific、active / cooldown、近期 `probed_domains`、`probe_feedback_history` 中 `confirm/reject/chat_positive/chat_negative/chat_rejected` 等已处理记录明显重复的候选会被丢弃；候选 specifics 若部分重复，会先移除重复细项，剩余不足 2 条时丢弃候选

### 配置项

| 配置 | 默认值 | 说明 |
|------|--------|------|
| `scheduler.speculation_interval_minutes` | 10 | 生成间隔（分钟） |
| `scheduler.speculation_ttl_days` | 3 | 猜测存活期。注意：`SpeculativeInterest` 数据类本身的 `ttl_days` 字段默认值为 14，仅作为反序列化不含该字段的历史数据时的兜底值；实际新产生的猜测兴趣均使用此配置项的 3 天 |
| `scheduler.speculation_cooldown_days` | 7 | 拒绝后冷却期 |
| `scheduler.speculation_confirmation_threshold` | 3 | 转正所需确认数 |
| `scheduler.speculation_max_active` | 5 | 最大活跃普通 `near` 猜测数；挑战探针 `lateral/bridge/wildcard` 另有固定 3 条 active 额度 |
| `scheduler.speculation_max_primary_interests` | 15 | 活跃猜测一级上限；不再把已确认兴趣计入，避免画像丰富后探针系统永久停摆 |
| `scheduler.speculation_max_secondary_interests` | 60 | 活跃猜测二级上限；不再把已确认细项计入，避免画像丰富后探针系统永久停摆 |
| `scheduler.speculator_idle_interval_minutes` | 30 | `ProfileUpdatePipeline` 空闲时检查猜测兴趣生命周期的间隔；`speculation_interval_minutes` 仍作为 speculator 内部生成间隔 gate |

### 触发时机

| 场景 | 方法 | 说明 |
|------|------|------|
| 定时 | `tick()` via Pipeline | 空闲 pipeline 默认每 30min 检查一次猜测兴趣生命周期；真正生成新猜测还受 `speculation_interval_minutes` 默认 10min gate 和兴趣上限约束 |
| Init | `force_tick()` via `build_initial_profile()` | 画像初始化后立即生成猜测 |
| 进程启动 | `force_tick()` via `startup_refresh_loop()` | API 启动时确保有活跃猜测 |
| 偏好分析 | `ingest_seeds()` via `_update_interest()` | PreferenceAnalyzer 附带的推测兴趣注入 |

`force_tick()` 忽略间隔计时器，但仍尊重普通 `near` 上限和独立挑战上限；即使 5 条普通探针已满，只要挑战池未满，仍会尝试生成挑战探针。生成 prompt 会根据空位写入动态 `probe_mode_request`：near 池满时明确要求只输出 `lateral/bridge/wildcard`，挑战池满时只输出 `near`，最终入池仍由本地 slot selector 硬约束。

### 兴趣上限机制

当活跃猜测达到上限时，跳过生成。已确认兴趣不再计入生成上限，否则画像越丰富越容易让探针系统永久停摆：

| 级别 | 计算方式 | 上限 |
|------|---------|------|
| 一级 | 活跃猜测数 | 15 |
| 二级 | 活跃猜测数 | 60 |

### Pipeline 集成

- `ingest_batch()` 时调用 `speculator.observe()` 做轻量级关键词匹配
- `tick()` 时调用 `speculator.tick()` 处理过期/转正/生成
- 转正后自动创建 `InterestDomain` 并记录 changelog

### Discovery 集成

- `SoulEngine.get_profile()` 自动将活跃猜测附加到 `profile._active_speculations`
- `build_profile_summary()` 读取 `_active_speculations` 并包含在画像摘要中
- `SearchStrategy` / `ExploreStrategy` / `TrendingStrategy` 均可在 LLM prompt 中看到猜测兴趣

### API 集成

- `GET /api/profile-summary` 返回 `speculative_interests` 字段（`SpeculativeInterestOut` 列表），包含 `probe_mode` 与 `challenge`
- 从 `speculative_state.json` 直接加载，最多返回 6 条活跃猜测
- `POST /api/interest-probes/respond` 的 profile 页面确认会传 `surface="profile"` 并记录为 `profile_confirmed`；runtime/inbox 卡片确认默认仍是 `probe_confirmed`；聊天强确认记录为 `chat_confirmed`，buffer 晋升记录为 `buffer_promoted`
- `POST /api/interest-probes/respond` 与 `POST /api/avoidance-probes/respond` 的 `response` 取值：`confirm` / `reject` / `defer` / `chat`。`defer`（暂时忽略）返回 `{ok, action: "deferred"|"defer_exhausted", deferred_until, defer_count}`，并发 `interest.deferred` / `avoidance.deferred` runtime event（耗尽时复用 `*.rejected` event）。`deferred` 不改画像，桌面 Web 因此不对这两个 event 触发 profile 刷新
- 桌面 Web 对 `confirm / reject / defer` 使用 10 秒客户端提交屏障，并以 `probe:<messageType>:<normalizedDomain>` 作为跨消息抽屉/画像页的稳定动作键；同一探针不会在两个 surface 产生两次待提交写入。`chat` 不走该屏障

### Probe 选择

- runtime push 和 OpenClaw `get_next_probe()` 共用同一套 probe selection 规则
- `confirmation_count` 仍然是第一优先级；当验证压力相同，会优先选择最近没推过的 `experience_mode + entry_load` 组合
- probe 去重状态写入并持久化到 `discovery_runtime_state["probed_domains"]`、`discovery_runtime_state["probed_axes"]` 和 `discovery_runtime_state["probed_distance_bands"]`；runtime push 只有在 `interest.probe` 实际投递到至少一个 runtime stream 订阅者后才记录，避免前端离线时误消耗探针
- `/api/interest-probes/respond` 会把真实命中 active 探针的 confirm / reject，以及 chat classification 写入 `discovery_runtime_state["probe_feedback_history"]`；stale / 已处理卡片返回 `ok=false` 时不写历史，避免重复点击污染 novelty 依据。classification 保留 `raw_text_excerpt / classifier / resulting_action` 等审计字段。后续生成会降低 reject / chat_rejected 体验轴的入池优先级，选择会跳过明显重复的 domain，并在同等压力下避开负向反馈过的体验轴与 probe distance
- runtime push 成功投递后、OpenClaw `get_next_probe()` 成功返回后，都会记录本次 domain / axis / probe_mode，连续调用不会重复返回同一条 active probe

### 短期探索 Buffer

弱正向不是长期偏好确认。`short_term_exploration_buffer` 用 10 天 TTL 存储近期探索证据，7 天 promotion window 内满足 `score >= 4.0` 且显式弱正向证据足够时才晋升：

| source_event | 权重 | 来源 |
|--------------|------|------|
| `weak_positive_chat` | `+1.5` | 兴趣探针聊天里的弱正向表达 |
| `card_like` | `+1.5` | 普通推荐卡片喜欢 |
| `card_more_like` | `+1.5` | 惊喜推荐喜欢 |
| `long_watch` | `+0.5` | 预留长观看弱证据 |
| `plain_click` | `+0.25` | 普通推荐点击，只能作为弱辅助 |
| `negative` | `-3.0` | dislike / 不感兴趣，触发 48h 冷却 |

晋升时调用 `merge_confirmed_interest(source="buffer_promoted")`，与手动确认使用同一套兴趣合并逻辑，不重复插入同名 domain。

### 关键文件

- `src/openbiliclaw/soul/speculator.py` — 核心引擎（生成/观测/转正/过期/force_tick）
- `src/openbiliclaw/llm/prompts.py` — `build_speculation_generation_prompt()`
- `tests/test_speculator.py` — speculative lifecycle / novelty / probe selection 单元测试

## 不喜欢领域探针系统 (Avoidance Probe Lifecycle)

系统会主动探索用户可能想避开的内容形态、质量边界或表达方式。它和正向 `InterestSpeculator` 分开存储、分开配额，默认最多 5 条 active，不占正向兴趣探针的 5 条配额。

### 生命周期

```
生成 (Generate) — LLM 根据 dislike、正向边界和风格画像生成 2-4 个细分避雷假设
    ↓  受独立 active 上限限制，到达 5 条则跳过
活跃 (Active) — 只观测显式负向证据
    ├→ 用户 confirm 或 confirmation_count >= threshold
    │    → 标记 confirmed/promoted
    │    → Pipeline/API 调用 apply_new_dislikes()
    │    → 写入 preference.disliked_topics + 同步 soul layer + 清理候选池
    └→ 用户 reject 或 TTL 到期
         → 进入 cooldown，不写画像，不过滤推荐
```

`AvoidanceSpeculator.tick()` 和 `force_tick()` 会在生成、转正、拒绝时输出 INFO 级摘要；active 已满或无 LLM 服务导致 `force_tick()` 无变化时只输出 DEBUG。LLM 返回的候选若被 novelty / quality gate 丢弃，会记录丢弃原因，方便排查“post-reload 已触发但没有新避雷探针”的生产问题。

active 池会做两层多样性保护：词面 / specifics 的 novelty guard 阻止明显重复，source/topic guard 额外阻止同一 `source_mode` 下围绕同一粗主题连续换皮（例如多个 AI positive_boundary 只留一条）。如果历史 active 已经重复，下一轮 tick 会保留更具体 / 置信度更高的一条，其余写入 cooldown；新生成候选也会参考当前 active 的 `source_mode`、`source_signal`、体验轴和 specifics，避免一批避雷探针都围绕同一个证据源。

### 确认语义

- `confirm` 表示“确实不喜欢 / 需要避开”。写回时优先写 `specifics[*].name`；只有 specifics 为空时才兜底写 domain，避免把子方向扩大成整个领域。
- `reject` 表示“我并不排斥这个方向”。它只进入 cooldown 和 `avoidance_probe_feedback_history`，用于后续去重。
- `chat` 使用 `scope="avoidance_probe"` 的 durable chat。用户在多聊中表达“对，这类不喜欢”会走 confirm-like 反馈；表达“不是，我其实可以看”会走 reject-like 反馈；中立只留审计记录。

### 写回路径

确认后的持久化源头是 flat preference：

`apply_new_dislikes()` → `preference_layer.data["disliked_topics"]` → `OnionProfile.populate_from_flat_preference()` → `soul` layer / profile files → pool purge。

`AvoidanceSpeculator` 只维护自己的 `avoidance_state.json`，不直接跨模块修改 `disliked_topics`、`soul` layer 或候选池。API confirm 和 pipeline 自动 promote 都调用 `soul.dislike_writeback.apply_new_dislikes()`，因此手动确认和观察驱动确认走同一条写回与清池路径。

### 观察规则

自动确认只消费高确信负向信号：`feedback_type=dislike`、`reaction=thumbs_down`、`event_type=dislike` 或避雷探针聊天里明确的负向表达。`quick_exit` / `inferred_satisfaction=negative` 这类被动信号不会增加 confirmation count；这是有意严于 preference 层 dislike 抽取的规则，因为避雷探针确认会写入长期过滤偏好。

### 配置项

| 配置 | 默认值 | 说明 |
|------|--------|------|
| `scheduler.avoidance_speculation_interval_minutes` | 10 | 负向探针生成间隔（分钟） |
| `scheduler.avoidance_speculation_ttl_days` | 3 | 负向探针存活期 |
| `scheduler.avoidance_speculation_cooldown_days` | 7 | 否认或过期后的冷却期 |
| `scheduler.avoidance_speculation_confirmation_threshold` | 3 | 自动确认所需显式负向证据数 |
| `scheduler.avoidance_speculation_max_active` | 5 | 最大活跃避雷假设数 |

### 集成边界

- `GET /api/profile-summary` 返回 `speculative_avoidances`，供移动 Web、桌面 Web 和插件画像页展示。
- `GET /api/avoidance-probes/pending` / `POST /api/avoidance-probes/respond` / `POST /api/avoidance-probes/trigger` 提供前端与 OpenClaw 的操作入口。
- `POST /api/avoidance-probes/respond` 只有在 active 避雷探针真实命中时才写入 `avoidance_probe_feedback_history`；已确认、已拒绝或被刷新替换的 stale 卡片会返回 `ok=false`，不会再追加矛盾的 confirm / reject 历史。
- runtime stream 推送 `avoidance.probe`，确认、否认和聊天分别广播 `avoidance.confirmed` / `avoidance.rejected` / `avoidance.chat`。
- 配置热重载后，`RuntimeContext.restart_background_tasks()` 会 detached 调度避雷 speculator 的 `force_tick()`，并传入 `discovery_runtime_state["avoidance_probe_feedback_history"]`；这条 one-shot 与正向兴趣 speculator 共用 `_safe_post_reload_speculate()`，避免阻塞 `/api/config` 响应。
- `ProfileUpdatePipeline.tick()` 调用避雷 speculator 时会捕获并记录 warning，避免 refresh loop 外层的 broad suppress 把异常静默吞掉。
- 未确认避雷探针不会挂到 `profile._active_speculations`，也不会进入 discovery、curator、delight 或 recommendation prompt。

### 关键文件

- `src/openbiliclaw/soul/avoidance_speculator.py` — 负向探针状态机、novelty guard、候选选择
- `src/openbiliclaw/soul/dislike_writeback.py` — confirmed dislike 写回、profile 同步和候选池清理
- `src/openbiliclaw/llm/prompts.py` — `build_avoidance_generation_prompt()`
- `tests/test_avoidance_speculator.py` — avoidance lifecycle / novelty / probe selection 单元测试

## 画像写点台账挂钩清单

> 认知画像流水线 Phase 0。以下每个画像写点在动作结束后经 `ProfileLedger`（`soul/ledger.py`）追加一行台账（best-effort，写失败只 WARNING）。**新增画像写点必须补挂钩并更新本清单（code review 义务）。**

| # | 写点 | write_point | 实现位置 |
|---|------|-------------|----------|
| 1a | 对话学习偏好覆写 | `dialogue_preference_overwrite` | `engine.learn_from_dialogue` |
| 1a′ | 对话深层自述落库 | `dialogue_deep_selfstatement` | `engine._persist_confirmed_deep_candidates`（过门的 goal/value/state 候选落成 `validated=True / user_verdict="confirmed"` 假设——用户第一人称自述即确认；同轮强制门控重建，纯深层自述不动兴趣权重也当轮生效） |
| 1b | 对话学习整份重建 | `dialogue_soul_rebuild` | `engine.learn_from_dialogue` |
| 2 | dislike 清池 | `dislike_purge` | `engine.learn_from_dialogue`（调度时记录） |
| 3 | 管线各层 updater 持久化 | `pipeline_layer_update` | `layer_updaters.update_layer`（SURFACE/INTEREST/ROLE 快线层 changed 时，每层一行；VALUES/CORE 已封死不写）。`source` 通常是 `pipeline:<层名>`；当本批含 FEEDBACK 信号（统一兴趣更新线）时改记 `source="feedback"`，保住反馈线在台账里的连续性——`unified_interest_line=true` 后这一行就是 #4a 退役写点的接班人，反馈线的偏好写入全部在此可查 |
| 4a | 反馈批偏好覆写（**已退役**） | `feedback_preference_overwrite` | 默认统一兴趣线已停写，反馈偏好改由 `pipeline_layer_update(source="feedback")`（#3）承担。历史行只读保留，`openbiliclaw ledger` 仍可查询；仅显式设置 `unified_interest_line=false` 回退旧批线时才会恢复写入 |
| 4b | 反馈批整份重建（P2 已过门控③） | `feedback_soul_rebuild` | `engine._gated_feedback_soul_rebuild`（旧反馈批与统一兴趣更新线共用，写点与 trigger=`feedback_batch` 不变） |
| 1c | 确认假设攒批整份重建 | `hypotheses_soul_rebuild` | `engine._execute_pending_rebuild`（rebuild_pending 状态机） |
| — | P1 退役深层缓冲迁移（一次性） | `pipeline_deep_migration` | `pipeline.migrate_pipeline_deep_buffers`（构造时幂等运行） |
| 5 | 推测 promote/confirm/reject | `speculation_promote` / `speculation_confirm` / `speculation_reject` | `speculator`（引擎构造时 `attach_ledger`） |
| 6 | 12h 整理 应用 / 回滚 | `consolidation_apply` / `consolidation_revert` | `consolidator.run` / `consolidator.revert` |
| 7 | init 全量建像（偏好 + soul） | `init_preference_build` / `init_soul_build` | `engine.analyze_events` / `engine.build_initial_profile` |
| 8 | cognition sync（觉察/洞察 → soul） | `cognition_sync` | `cognition_cycle._sync_to_profile` |
| — | 对话结算（Phase 1） | `settle_speculation` / `settle_insight` / `settle_confusion` | `SoulEngine._apply_dialogue_settlement`（仅 worker；轻量 ref receipt，带 turn_id） |

> `init_soul_build` 是实现中发现的清单外写点（原 clist #7 只点名偏好写入），已一并挂钩。CLI 观测：`openbiliclaw ledger --line` / 按写点聚合 `openbiliclaw ledger`；shadow 门控采数（Phase 3）：`SELECT gate_verdict, COUNT(*) FROM profile_update_ledger WHERE gate_verdict LIKE 'shadow_%' GROUP BY 1`。

## 深层影响唯一模式（深层线归一，v0.3.178+）

深层画像（VALUES/CORE 层与 soul 层）的**事件驱动影响收敛为唯一模式**：**「假设（验证 confirmed）→ 攒批去抖 → 门控下 soul 重建」**。规格见 `docs/plans/2026-07-22-deep-line-consolidation-spec.md`。三条历史直写路径的处置：

- **P1 退役**：pipeline 不再消费 VALUES/CORE。`_BUFFERED_LAYERS` 摘除这两层；`FEEDBACK` 只路由 interest+surface；对话 `value/state` kind 在 pipeline 内失活（深层自述改走接入点①）。`update_layer(VALUES|CORE)` 封死为 no-op + WARNING（代码级封死，防止未来重新接线）。**一次性迁移**：`migrate_pipeline_deep_buffers` 在构造时幂等运行，把持久化 buffer 中残留的 VALUES/CORE 信号确定性转成 awareness note（内容前缀 `[migration:pipeline-deep]`，内容 hash 去重，marker + 台账行，清空旧键；崩溃重跑靠去重幂等）。
- **P2 补门控**：反馈批显著变化的整份重建此前**绕过所有门控**，现已接入接入点③（`feedback_soul_rebuild` 写点）；enforce downgrade/reject 会放弃本次重建。
- **P3 对话深层 candidates**（接入点①）：保留，行为不变。

**重建输入过滤**：所有 soul 重建（dialogue / feedback_batch / confirmed_hypotheses）经 `_rebuild_active_insights` 过滤，有两扇门进得来：①用户确认路径 `validated=True 且 confidence>=0.75`；②**行为挣来的自主资格**（2026-07-27，用户决策「给模型一些自由度」）——`_hypothesis_auto_validated`：置信度 ≥0.8 且创建 ≥7 天且证据 ≥3 条且用户从未裁决（`user_verdict==""`）。自主门槛每一项都严于确认路径，`rejected` 一票否决且永久（0.99 也不行），`confirmed` 走 ①。置信度 ≥0.95 走快速档：免 7 天资历等待，其余守卫（证据/未裁决/门控/拒绝否决）全部照旧。自主达标的假设由 `run_pending_rebuild_if_due` 开头的扫描标进**同一台** pending 状态机（同去抖 / 同门控 / 同台账，refs 前缀 `auto_hypothesis:`），幂等重扫不延长去抖。rejected/未达标假设对重建不可见，因此一次 reject 的下一次重建会把旧结论**挤出**。

**rebuild_pending 状态机**（`engine.py`，持久化于 `memory/rebuild_pending_state.json`）：`update_from_feedback` 是 confirm/reject 的单一入口，两者都置 `rebuild_pending {set_at, trigger_refs, retry_count}`。已有 pending 收到相同 trigger ref 时完全幂等，不写盘、不改变 `set_at/retry_count`，避免重复请求无限延长 debounce 或抹掉有界重试；只有未见过的新 trigger ref 才按「新证据重开」合并 refs、重置 retry 并重新置时。自主假设 ref 在首次入队时与 pending 原子写入 `auto_hypothesis_trigger_refs` 消费集，成功、拒绝或耗尽重试后都不会被后续扫描重新排队；门控 context 同时携带 `confirmed_hypotheses` 与 `auto_validated_hypotheses`，不会只看到哈希 ref。去抖 `_DEEP_REBUILD_DEBOUNCE_HOURS=6` 后由 12h 认知循环 / 下一次对话学习 / 反馈批触发门控重建（trigger=`confirmed_hypotheses`）。清标语义：门控 accept+重建成功→清标；真实 downgrade/reject（`is_error=False`）→清标 + 记 `last_gate_refusal`（本批放弃，新 confirm/reject 重开，无无限重试）；LLM/解析异常或重建异常（`is_error=True`）→保留 pending、`retry_count+1`，达 `_REBUILD_MAX_RETRIES=2` 后清标 + WARNING（有界）。构建期间释放锁允许并发 re-mark，用 `set_at` compare-and-swap 对账；重启后 `_rebuild_running` 复位、marker 持久化自动恢复。marker 写盘使用同目录 `.tmp`、`flush+fsync` 与原子替换；序列化或文件系统失败会 WARNING 并向上传播，临时文件在 `finally` 清理。Wave 2 不再保存 `seg_marker`/claim 进度；未 applied receipt 的显式同 ref retry 依赖 marker 的 set-union 幂等继续完成，稳定 effect 故障注入由 Task 2.3 覆盖。

## 画像更新逻辑详解

当前实现里，“画像更新”不是一次单点写文件，而是一条分层链路：

`事件/Event` → `偏好/Preference` → `觉察/Awareness` → `洞察/Insight` → `画像/SoulProfile`

但这条链路并不是每次都从底层一路跑到顶层。系统会根据信号类型、强度和累计程度，决定这次更新只停在偏好层，还是继续推进到 `SoulProfile` 重建。

### 如果只看最终 `SoulProfile` 本身，可以把它读成 3 个层次

很多人会把“画像”理解成一段自然语言描述，但当前 `SoulProfile` 实际上至少包含 3 层信息：

1. **总述层**
   这是最像“人物小传”的部分，回答“这个人大致是什么样的人”。
   主要字段：
   - `personality_portrait`
   - `core_traits`

2. **解释层**
   这是画像真正变得立体的部分，回答“他是怎么理解世界的、在被什么驱动、最近处于什么阶段”。
   主要字段：
   - `cognitive_style`
   - `motivational_drivers`
   - `current_phase`
   - `values`
   - `life_stage`
   - `deep_needs`

3. **上下文层**
   这层不是为了给用户直接读“人格总结”，而是为了让后续 LLM 和产品逻辑知道这个画像最近是基于什么上下文形成的。
   主要字段：
   - `preferences`
   - `recent_awareness`
   - `active_insights`

可以把它理解成：

- **总述层**：你是谁
- **解释层**：你为什么会这样
- **上下文层**：最近哪些证据在支撑这个判断

### 一个简单例子

如果系统最近对你的理解是“你不满足于知道结果，更想把结构看明白”，那么在 `SoulProfile` 里可能会长成这样：

- `personality_portrait`
  “这是一个会主动追问复杂问题底层逻辑的人，不太满足于结论本身，更在意因果链和结构感。”
- `core_traits`
  `["理性", "重结构", "谨慎"]`
- `cognitive_style`
  `["会先找框架", "喜欢把问题讲透", "对证据比较敏感"]`
- `motivational_drivers`
  `["建立判断确定性", "持续扩展理解边界"]`
- `current_phase`
  “最近更像在一边吸收高密度信息，一边整理自己的判断框架。”
- `preferences.top_interests`
  `国际时事 / 历史 / 纪录片`
- `recent_awareness`
  “最近连续浏览高信息密度国际议题内容”
- `active_insights`
  “用户可能在通过深度内容建立更稳定的判断框架”

所以最终画像并不只是那段 `personality_portrait`，而是一整组“总述 + 解释 + 上下文”的组合。

### 先说结论：哪些东西会真的影响画像

当前会进入画像更新链路的主要有 4 类信号：

- **行为事件**：`view / search / favorite / like / follow` 等，通常先更新偏好层
- **推荐反馈**：`like / dislike / comment / dismiss`，会先记事件，再按批量阈值决定是否重分析偏好和重建画像；其中 `comment` 是中性直接反馈，不预设正负向
- **聊天信号**：用户在对话里明确表达的 `interest / dislike / goal / value / state`
- **人工生成的中间理解**：`awareness` 和 `insight` 不直接改偏好，但会在画像重建时作为输入材料参与描述

真正持久化到“你是谁”的，是 `soul.json`；但驱动它变化的，不只是 `soul/` 自己，还包括 `memory/` 中的事件、反馈状态、聊天候选和认知更新文件。

### 1. 初始化画像：第一次把人“立起来”

首次初始化时，走的是 `SoulEngine.build_initial_profile(history)`：

1. 先读取已有 `preference` 层。
2. `openbiliclaw init` 已经先把 B 站历史 / 收藏 / 关注，以及显式启用的小红书、抖音、YouTube、知乎、Reddit、Linux.do、Bangumi、GitHub、Instagram bootstrap signals 汇总成事件批次，调用 `analyze_events()` 更新偏好层。
3. 再加载历史 `awareness_notes` 和 `active_insights`。首次新装通常为空；如果第 2 步的初始化分片输出了临时 `awareness_candidates` / `insight_candidates`，`SoulEngine` 会把它们追加到本次 profile-build prompt 的 awareness / insights 输入中。
4. `ProfileBuilder.build()` 按下述窗口整理画像证据。初始化草稿优先合入觉察和洞察层，写入未成功时可用本轮内存中的草稿补足。偏好里的旧初始化草稿不会重复进入画像。
5. LLM 返回结构化 JSON，必须包含：
   - `personality_portrait`
   - `core_traits`
   - `cognitive_style`
   - `motivational_drivers`
   - `current_phase`
   - `values`
   - `life_stage`
   - `deep_needs`
6. `ProfileBuilder` 校验字段完整性和画像长度，成功后才写入 `soul.json`。
7. `build_initial_profile()` 在 `soul.json` 写入完成后立即返回；这个返回点是 guided init 阶段 3 的严格提交屏障。正向兴趣猜测和避雷探针不属于“画像已生成”的必要条件，不再在本方法内同步 `force_tick()`，而由 init wrapper 完成或部分完成后恢复的 `RuntimeContext.restart_background_tasks()` one-shot 调度。因此阶段 4 的内容发现只能读取已经校验、持久化的完整画像，探针失败或维护流量被空库存暂停也不会反向拖住初始化画像。

小红书 bootstrap signals 的来源是浏览器插件在小红书页面中解析出的 notes，不是后端爬虫，也不是 Chrome 浏览器历史。scope 映射为：

| 小红书 scope | 事件类型 | 用途 |
|-------------|----------|------|
| `saved` | `favorite` | 高强度收藏/想回看信号 |
| `liked` | `like` | 中高强度偏好信号 |
| `xhs_history` | `view` | 小红书页面明确暴露时的浏览/足迹 state，强度较弱；普通推荐流不计入 |

抖音 bootstrap signals 的来源是浏览器插件在抖音页面中解析出的 videos / creators，不是后端爬虫，也不读取 Chrome 浏览器历史。scope 映射为：

| 抖音 scope | 事件类型 | 用途 |
|-----------|----------|------|
| `dy_post` | `view` | 用户自己发布内容，作为弱口味信号 |
| `dy_collect` | `favorite` | 收藏/想回看信号，强度最高 |
| `dy_like` | `like` | 中高强度偏好信号 |
| `dy_follow` | `follow` | 对创作者长期内容的兴趣信号 |

Linux.do bootstrap signals 来自扩展在真实 `linux.do` tab 中执行的同源只读 GET，不读取 Chrome 浏览器历史，也不上传 Cookie、CSRF 数据或原始响应。个人 scope 必须由 `/session/current.json` 正面确认当前用户；`_t` 只作为“可能已登录”的布尔提示。scope 映射为：

| Linux.do scope | 事件类型 | 用途 |
|----------------|----------|------|
| `linuxdo_bookmarks` | `favorite` | 用户明确保存、希望回看的主题 |
| `linuxdo_likes` | `like` | 中高强度偏好信号 |
| `linuxdo_read_history` | `view` | 站点账户阅读历史的弱偏好信号 |

GitHub bootstrap signals 由后端官方 REST client 读取公开 starred repositories。每条只产生 `favorite`，canonical identity 为 `github:repository:<numeric id>`，行为时间优先使用 star media type 的 `starred_at`；forks、watchers、open issues 不映射为 share/view/comment。该批次只在显式 init 或按需 fetch 产生，不能被描述成后台增量同步。

画像写入前会校验以下内容。

- `personality_portrait` 在构建完成时必须是去空白后 30 到 500 字的字符串。常规和含个人证据的回答需要返回该字段。只有标题的免费请求由程序生成该段文字。
- 如果没有可用结果，旧画像不会被覆盖。可恢复的格式或输入大小错误最多重试一次。常规重试省略历史标题和上下文，免费来源核验仍保留前 12 个可用标题及自述。
- 辅助字段（如 `motivational_drivers`、`values`、`deep_needs`）缺失或轻微格式不符时会补空值并记录 warning，避免真实 provider 少吐一个列表字段导致首次初始化失败

所以初始化不是“随便生成一段描述”，而是一次严格结构化的建档。

### 2. 行为事件路径：大多数变化先停在偏好层

日常行为事件先由 `MemoryManager.propagate_event()` 写入 SQLite 事件层。它当前只负责**落事实**，不会自动一路向上刷新五层。

引导初始化由 `SoulEngine.analyze_events(events)` 直接触发批量偏好分析：

1. 读取当前 `preference` 层。
2. 调用 `PreferenceAnalyzer.analyze_events()`。
3. 里面会用 `build_preference_analysis_prompt()` 把：
   - 本批 `events`
   - `existing_preference`
   一起发给 LLM，提取结构化偏好。
4. 返回结果会进入 `merge_preferences()`，与旧偏好合并。
5. 合并后的偏好写回 `preference.json`。

初始化这类大批量事件会按分片并发分析，但初始 chunk fan-out 取 `min(16, LLMService.concurrency)`，一波处理完再推进下一波，避免拉全量历史时一次性创建所有 prompt 任务和等待队列，也避免一个请求触发 provider cooldown 后其余排队请求级联失败。prompt 超限或无效 JSON 触发的递归二分在每个顶层 chunk 内顺序处理左右两半，不会绕过 fan-out 再创建指数级排队子请求。同波任一任务硬失败时会显式 cancel + drain sibling，保证调用返回前没有遗留 provider coroutine。初始化 chunk 常规输出上限为 `PREFERENCE_CHUNK_MAX_TOKENS=4096`；该任务只抽取有界 JSON，在 provider 支持时显式关闭 reasoning，最终画像 prose 仍沿用 provider 默认。若兼容网关明确报告 reasoning 已耗尽 4096 tokens、`finish_reason=length` 且没有 final content，仅该 chunk 用普通结构化上限 16384 重试一次。临时 429 / cooldown 最多等待 65 秒重试两次，HTTP 402、余额不足或额度耗尽则立即失败。偏好分析的事件批次和 existing preference 已经完整放在 user prompt 中，因此单批 / 分片 LLM 调用会在 `LLMService` 支持时传 `inject_core_memory=False`，避免把动态 core memory 再拼进 system prompt、打穿 provider prompt-cache 前缀。初始化 chunk 的 LLM schema 还允许返回少量 `awareness_candidates` / `insight_candidates`：它们不是长期认知层产物，只是本轮初始画像的临时上下文；`SoulEngine.analyze_events()` 会从持久化 preference 中剥离私有 `_init_cognition_context`，随后 `build_initial_profile()` 一次性消费并清空。偏好分析还会在每次 LLM 调用前检查 prompt 体积：`event_chunk_size` 只是第一层按条数粗分片；如果某个 chunk 的 `system_instruction + user_input` 超过本地保守预算，`PreferenceAnalyzer` 会继续递归二分该 chunk。若单条事件本身过长，会只保留 `event_type / title / context / inferred_satisfaction / satisfaction_reason` 和 `metadata.source_platform / up_name / bvid / feedback_type / reaction / signal_strength / retracted / comment_text / comment_kind`（`_COMPACT_METADATA_KEYS`）等偏好提取关键字段——用户亲手写的评论 / 弹幕正文（`comment_text`，已在采集端截断 200 字符）是最强兴趣表达之一，随 compact 路径保留进 LLM，只截断长文本并丢弃 `raw_context`、字幕、原始 payload 等大字段。compact 后仍超预算的单条事件会被跳过并记录 warning，其他事件继续参与合并。

若某个分片被 LLM 风控拒绝或返回非 JSON，`PreferenceAnalyzer` 仍会递归拆小该分片；最终只有仍失败的单条事件会被跳过。若 provider 返回明确的 context-window 错误（例如 `n_keep >= n_ctx`、`context length`、`prompt is too long`），偏好分析会按同一套拆分 / compact 逻辑重试；临时限流走上述有界重试，认证、网络、余额不足、模型不存在等错误仍会让调用失败，避免把服务不可用伪装成成功。

`satisfaction_filter_enabled` 默认开启后，偏好分析会先把 `quick_exit` 等被动 negative 事件从 prompt 中移除，避免误把标题党点击学成兴趣。显式负反馈不走这条丢弃路径：`feedback_type=dislike` 或 `reaction=thumbs_down` 会保留在 prompt 里，但只能贡献 `disliked_topics`、风格避让或置信度下调，不能贡献正向 `interests` / `favorite_up_users`。`feedback_type=comment` 会被分类为 `neutral/direct_feedback`：它只表示“用户对推荐内容给了直接文字反馈”，PreferenceAnalyzer prompt 明确要求根据 `feedback_note` / 备注 / `context` 内容判断喜欢、不喜欢或中性说明，不能因为它是 comment 就默认当正向。

这一层真正做的不是“生成画像”，而是把近期行为压缩成结构化偏好状态，例如：

- `interests`
- `style.preferred_duration / depth_preference / humor_preference`
- `context.session_type`
- `exploration_openness`
- `disliked_topics`
- `favorite_up_users`

独立的 CLI `rebuild-profile --apply` 使用 `SoulEngine.stage_local_profile_rebuild(...)`：
复用引导的分批分析、近期证据规则和旧行为归档规则，随后计算画像，不提前落库，不改写
觉察、洞察、对话或用户修正。存量偏好保留原有标签权重与状态，只补充不冲突的新标签；
没有可靠逐标签归因时，不自动降权或归档旧同名活跃兴趣，也不自动激活旧归档项。
综合完成后，CLI 在现有数据目录运行锁内备份并发布两层和有效画像镜像。`profile_analysis_rules.json` 独立于画像结构版本，记录引导初始化或全范围本地重算所用
的分析算法，有限来源重算仅记范围回执。元数据参与本地重算的恢复边界；正常增量同步、
账本与用户修正不依赖该文件。CLI 查看与预检可提示旧规则，但默认不执行重算。

`analysis_rules_notice(data_dir, *, include_current)` 解释规则 v2 的行为筛选和反馈方向。旧版忽略标记只作用于原版本。`updated_analysis_rules(existing, *, mode, events, source="")` 对指定来源仅返回更新了 `last_scoped_rebuild` 的记录。完整重建后才发布新的全局版本，遇到高于本应用的版本仍拒绝降级。

#### 偏好层合并规则

`PreferenceAnalyzer.merge_preferences()` 当前有几条很具体的规则：

- 兴趣按 `(name, category)` 作为唯一键合并
- 老兴趣会先做时间衰减：`weight × 0.9^weeks`；`weeks` 从持久化的 `last_decay_at`（旧数据回退 `last_seen`）增量计算，衰减后把基准推进到本轮时间，因此重复处理同一快照不会再次扣权重
- 衰减后若低于 `0.05`，该兴趣会被丢弃
- 同名兴趣再次出现时：
  - `first_seen` 保留最早值
  - `last_seen` 更新到现在
  - `weight` 取旧值和新值的较大者
- `favorite_up_users` 走旧 ∪ 新集合并集累积，不会丢历史值（修正了此前「本批一旦提到任意创作者就整体替换历史列表」的 bug）
- `disliked_topics` 走**近因有序并集**：本轮避雷项排在前，与历史去重后再截到 `_DISLIKED_TOPICS_STORE_CAP`（128）。每轮被重新标记的雷点会冒到前面，长期不再出现的雷点滑出尾部衰减掉。下游 prompt 上限（discovery + 推荐摘要）与存储上限同为 128，存进来的避雷项全部进 LLM 画像输入，不再有任何截断（近因并集修复前的存量条目仍是字典序，任何小于存储上限的截断都会按码点而非相关性丢雷点）
- `style/context` 先继承默认值，再叠加旧状态，再叠加新状态

这意味着行为事件对画像的第一影响，通常不是直接改 `personality_portrait`，而是先慢慢把偏好层往一个更稳定的方向推。

普通浏览器事件、推荐点击和插件 bootstrap 结果共享 durable 增量路径：当 `soul_engine.is_profile_ready()` 为真时，生产者先给 event 标出 `profile_update_owner`，再通过 `EventIngressService` 只提交事实与 receipt；HTTP/source callback 仅 wake。app-owned `EventProcessingScheduler` 让 `profile_events` generic consumer 与 `content_feedback` consumer 分别按 durable cursor 分页扫描，按 event row ID 生成稳定 `ProfileSignal` ID，并通过 `ProfileUpdatePipeline.checkpointed_enqueue_batch()` 在同一 snapshot 中原子提交 buffer+cursor，随后调用 `tick_if_buffered()`。因此 commit 后丢 wake、scan 后崩溃或 checkpoint 后尚未 consume 都可由 5 秒扫描/启动恢复重做且不双计；空恢复不触发周期 cognition。owner cutover fence 阻止升级前 direct-ingest 行重学。retraction 的数据库折价是 generic claim 的前置投影，失败不推进 cursor；hypothesis/import feedback 由其它 owner 处理或只越过 content-feedback cursor。`pending_signal_events` 与 discovery 的 `last_processed_event_id` 仍只控制补货，不是画像 cursor。rejected/not_initialized 不落事实也不进入 pipeline；首次 init 自己拥有显式 build。知乎只有任务 payload 显式带 `profile_update=true` 才产生 generic-owned 画像事件；CLI 手动回填仍使用 `fetch-zhihu --write-memory` / `--rebuild-profile`。generic claim 同样消费 `hover` / `scroll` / `snapshot` / `reshuffle` / `pause` / `seek` 这类 context-only collector 行：durable 行保留、cursor 照常推进，但对应 `ProfileSignal` 不会进入 layer buffer，也不会交给 speculator；`search` 不在其中（它是真实意图信号），`view` 仍是画像证据。

### 3. 推荐反馈路径：分成“即时记住”和“批量学习”两档

推荐反馈是当前画像更新里最细的一条链。它不是每点一次 `like/dislike` 都立刻重建画像，而是分成两层处理。

卡片 like/dislike 属于可撤销的软信号，并由后台批处理学习。单次 dislike 不会直接把某个
主题永久写成硬屏蔽；需要确定性修正时，用户仍可主动前往原有画像页写入持久 override，
或在原有对话页用自由文本说明偏好。本 Issue 不在推荐区新增纠偏引导入口。

#### 第一层：即时认知更新，不重建画像

`record_immediate_feedback_cognition()` 处理的是单条强反馈，目的是让系统“先记住这件事”，但不马上改整张画像。

当前支持：

- `comment` 且有文字：写入一条中性的 `profile_shift` 风格 cognition card，提示后续结合评论内容判断喜欢 / 不喜欢 / 补充说明，不默认当成正向偏好
- `dislike`：写入一条 `dislike_added`
- `like`：写入一条 `interest_added`

它会生成这些字段并写进 `cognition_updates.json`：

- `summary`
- `context_line`
- `impact`
- `reasoning`
- `evidence`
- `source = "feedback"`
- `source_label = "推荐反馈"`
- `confidence`

这条路径的特征是：

- 很快，适合 UI 立刻展示“阿B 刚记住了什么”
- 会去重，避免同一 summary 重复写
- **不会**直接触发偏好重分析
- **不会**直接重建 `SoulProfile`

所以单条反馈的主要作用，是先形成一条“认知变化记录”，而不是立刻把人格描述大改一遍。

#### 第二层：批量学习，必要时重建画像

真正会动到偏好层和画像的是 `process_feedback_batch_if_needed()`。生产 API 入口不承担这项慢工作：`/api/feedback` 先提交 durable `feedback` 事件，再以第二个独立 commit 写推荐反馈 projection；两表不宣称原子。相同 `request_id` 的重试会验证 durable event payload，并补齐缺失的 recommendation projection。随后 app-owned `EventProcessingScheduler`（旧名 `FeedbackBatchScheduler` 仅为兼容 alias）对 generic 与 content-feedback owner 做短窗口 debounce / coalesce，HTTP 响应不等待 pipeline 锁或 LLM。服务启动时也会恢复 owner 一次，保证“事件已提交、进程在 wake 前退出”的行仍能恢复。

统一兴趣线显式关闭时，才执行旧反馈批线：读取 `feedback_state.json` 游标之后的 feedback，排除 retraction；满 3 条后瘦身输入、调用 `PreferenceAnalyzer.analyze_events()`、写回 preference，必要时用 `ProfileBuilder.build()` 重建 soul、生成 cognition updates，最后推进游标。它是应急回滚路径，不是默认数据流。

##### 默认统一兴趣线如何取代旧反馈批

`feedback_preference_overwrite` 已退役：默认开启统一兴趣线后不再写新行，历史行仍可由 `openbiliclaw ledger` 查询。写点清单中的接班人是 `pipeline_layer_update(source="feedback")`。`process_feedback_batch_if_needed()` 变成一层 shim（`soul/engine.py`），方法名及三个调用方的外部接口不变；CLI / OpenClaw 只在写本轮事件前新增同一个 cutover prepare：

- **默认（开关开）**：
  1. 在任何 v2 event-only 写入前调用 `prepare_feedback_owner_cutover()`。如果发现 v0.3.191 的 `unified_interest_line_migrated_at` 但 pipeline checkpoint 的 content-feedback `owner_version < 2`，就把 cursor fence 到此刻最大的 feedback row id，并把 owner version、cutover time、cutover event ID 与 cursor 一次原子发布到 `pipeline_state.json`；这些旧行已经被 v1 direct pipeline owner 学过，不能重放。查询使用 `query_events_since()` 后按 id 取最大值，不能用按 `created_at` 排序的 `query_events(limit=1)`。fresh install 没旧 marker 时只发布 v2 owner、不抬 cursor。`feedback_state.json` 从此只作 migration provenance / 兼容镜像，不能作为 owner 验收权威。
  2. 持续按 `pipeline_state.json.consumer_cursors.content_feedback` 查询所有新 feedback 行；`unified_interest_line_migrated_at` 只保留 rollout provenance，不再是一锤子迁移门。
  3. owner predicate 是 `event_type=feedback` + `feedback_type ∈ {like,dislike,comment,dismiss}` + `import_source` 为空。hypothesis feedback（没有 `feedback_type`）和 Bangumi/import snapshot 不构造信号但仍推进 cursor；它们已由各自对象结算 / guided init owner 学习。retraction 同样越过 feedback cursor，但 `/api/events` 的 live retraction 仍由 generic pipeline 处理折价。这样每个 feedback namespace 只有一个学习 owner。
  4. 每行用 `signal_from_feedback(..., signal_id=f"feedback-event-{row_id}")` 还原成 `SignalType.FEEDBACK`；durable 行必须有正整数 id。**不能用 `signals_from_events()`**，后者不会保留 FEEDBACK 的优先消费、dislike 归档、门控重建和 `source="feedback"` 台账语义。
  5. **调用 `pipeline.checkpointed_enqueue_batch()`，在同一个 `_ingest_lock` 和同一次原子 replace 中发布 buffer+cursor，再调用 `pipeline.tick_if_buffered()`**。signal ID 仍在当前持久 buffer 中去重。
     - snapshot replace 失败：内存 buffer 与 cursor 一起回滚，owner 抛错并重试，不进入消费。
     - checkpoint 后、consume 前崩溃：buffer 与 cursor 已共同持久化，启动恢复会继续消费。
     - `tick_if_buffered()` 的空恢复 pass 是 O(1) 且不跑 speculator/cognition；只有存在 durable signal 时才 drain 并运行随画像变化所需的维护。独立周期画像维护继续调用完整 `tick()`。
     - 层更新成功后先保存 drain 状态，再在 ingest lock 外运行维护；维护失败不会让已应用信号在重启后重放，慢维护也不会长时间占住 enqueue。
  6. 返回形状保留 `triggered / feedback_count / preference_updated / profile_rebuilt`，另加 `unified_interest_line: True`、`migrated_feedback_events`（兼容键，现表示本轮 claimed 行数）、`enqueued_feedback_events` 与 `preference_changed`。`feedback_count` 是 tick 前持久化 INTEREST buffer 中的 FEEDBACK 数；`preference_updated` 表示本轮实际消费过 INTEREST。
  7. held-replay 不在 shim 里重跑：统一线上它是反馈消费特权，只在 `_after_pipeline_feedback_interest` 中、且仅当 drain 的批确实含 FEEDBACK 时运行。
- **显式回退（开关关）**：走 `_process_feedback_batch_legacy` 并恢复旧写点；这是应急回滚路径，不是默认数据流。

#### 什么叫“变化明显”

当前 `_preference_changed_significantly()` 的判定很明确：

- 只看 `weight >= 0.6` 的高权重兴趣
- 如果旧偏好里没有高权重兴趣，而新偏好有，算明显变化
- 如果高权重兴趣集合的增删差异达到 `2` 个以上，算明显变化
- 如果同一个高权重兴趣的权重变化绝对值 `>= 0.2`，算明显变化
- 如果新增了至少 `1` 个 `disliked_topics`，算明显变化

只有满足这些条件，系统才会认为“这不是局部波动，而是值得重写画像的变化”。

### 4. 聊天学习路径：先记候选，再看是否够格进入长期画像

聊天信号的处理路径是 `learn_from_dialogue()`，它比反馈更保守，因为聊天里更容易出现一次性情绪或随口表达。

完整链路如下：

1. 先把这轮对话写成一条 `dialogue` 事件进事件层。
2. 调用 `DialogueInsightAnalyzer.extract()`。如果没有待确认话题，且整句命中寒暄、致谢、未表态、身份和功能询问词表，返回空候选和空结算。已记事件和历史候选继续按原流程处理。
3. LLM 从这轮对话里提取候选信号，限定在：
   - `interest`
   - `dislike`
   - `goal`
   - `value`
   - `state`
4. 每条候选都带：
   - `content`
   - `confidence`
   - `evidence`
5. 候选先和历史 `insight_candidates.json` 合并，不直接写进偏好层。

#### 候选如何合并

`_merge_insight_candidates()` 会按 `kind + content` 合并：

- 新候选首次出现时，创建一条记录
- 重复出现时：
  - `occurrences + 1`
  - `confidence` 取更高值
  - `evidence` 更新为最新非空值
  - `updated_at` 刷新

所以聊天学习不是“听见一次就信”，而是把聊天信号当作待确认的长期候选。

#### 哪些聊天候选会立刻出现在画像页上

有一条更轻的 UI 路径：`_record_immediate_dialogue_cognition()`。

如果候选满足即时展示条件，就会先生成一张 cognition card：

- `goal / dislike / interest / value` 要求 `confidence >= 0.8`
- `state` 更保守，要求 `confidence >= 0.9`

这一步只影响 `cognition_updates.json`，不等于正式改画像。

#### 哪些聊天候选会真正进入偏好层

要进入长期学习，候选必须满足 `_candidate_ready_for_learning()`：

- `applied == False`
- `confidence >= 0.8` 或 `occurrences >= 2`

也就是说，**单次非常明确的高置信聊天信号**，或**同一个方向至少重复出现两次**，都会被转成一条 `dialogue_insight` 事件，再送进 `PreferenceAnalyzer.analyze_events()`。

之后的流程和反馈批量学习相同：

1. 用这些合格候选更新偏好层
2. 比较偏好是否显著变化
3. 只有显著变化时才重建 `SoulProfile`
4. 生成 cognition updates
5. 把这些候选标记为 `applied = True`

### 5. 觉察层与洞察层：不直接触发重建，但会影响下次画像重建长什么样

`generate_awareness_note()` 和 `generate_insight()` 本身不做“显著变化判定”，也不直接调用重建画像。

它们的作用更像是**给下一次画像重建准备解释材料**：

- `AwarenessAnalyzer` 从最近事件里生成保守的观察笔记
- `InsightAnalyzer` 从 `awareness + preference + soul_profile` 里生成解释性假设

这些结果分别写进：

- `awareness.json`
- `insight.json`

当下一次 `build_initial_profile()` 或后续重建画像时，`ProfileBuilder.build()` 会把：

- `history_summary`
- `preference_summary`
- `recent_awareness`
- `active_insights`

一起喂给 LLM。

所以可以把它们理解为：**觉察层和洞察层不是更新闸门，而是画像重建时的“叙述素材层”**。它们决定画像写得是否更像“这个人怎么理解世界”，而不是只像一堆兴趣标签。

#### 认知调用的有界输入与持久历史边界

`PreferenceAnalyzer` 的自动预算回退不再用“完整请求总字符 × 事件比例”估算分片。完整请求里旧 preference 可能很大，但独立 chunk 请求按既有合并契约传 `existing_preference={}`；旧估算会因此把本可一次发送的事件误拆成多次。现在自动路径从每个剩余事件 offset 使用生产 prompt builder 渲染独立请求，并以二分查找贪心装入不超过 `max_prompt_chars` 的最大当前前缀；因此后段局部超长事件只由既有单条 compact recovery 处理，不会迫使其后的短事件沿用第一段固定宽度而产生额外调用。显式 `event_chunk_size`、provider 限流重试和 chunk 结果合并语义不变。

`CognitionCycle._run_insight()` 继续读取、合并并保存完整 `insight.json`，只对本轮 LLM prompt 建一个最多 40 条的确定性视图。选择器先为最新 8 条和最近 8 条 `validated` / `user_verdict` 锚点保底，再分别给当前相关性 16 个槽、重要性/多样性 8 个槽；重叠或不足的配额流入统一加权补位。总分由当前觉察/画像相关性 35%、源索引新近性 25%、用户裁决 20%、置信度/证据 15%、重复支持 5% 组成，不调用 embedding 或额外模型。

文本先做 NFKC、英文词/CJK bigram 的 provider-independent 特征化。同一 confirmed/rejected/unjudged 状态的近重复假设只竞争一个 **prompt 槽**，不同状态永不归并，避免新重述吞掉旧确认或否定；最终仍恢复原存储顺序。模型新输出始终与**完整历史**执行 `merge_insights()`，选择器不改写、摘要或删除持久行；任何 legacy 文本令选择器异常时，立即退回 Phase 3 的「最新 20 + judged 20」有界视图，不阻断 cognition cycle，也不会丢 verdict。

这两项都是 provider/tokenizer 无关的请求形状优化：不修改 system prompt、输出 schema、reasoning、max token ceiling 或保存格式。历史基线由 `scripts/replay_token_diet_phase3.py` 保持固定选择器复现；`scripts/replay_weighted_insight_context.py` 对固定窗口 A/A/A、加权窗口 B 和完整历史 F 做隐私安全真实门，只写 hash、计数、usage、匿名结构质量与 route，不持久化事件、画像、prompt、模型正文、URL 或凭据。2026-08-06 的 442 条生产快照中，加权视图保留 40 条（其中 24 条在固定窗口外），完整 prompt `48523 → 27725` provider token，节省 `42.86%`；相对固定 20 条只增加 `3.75%` prompt token。最终 B 为 0 repair、9/9 结构有效、0 重复，置信度/平均证据漂移均落在 A/A 噪声内，完整历史 merge 后仍为 444 条。

### 6. 画像重建时，LLM 实际拿到什么

真正重建画像时，走的是 `ProfileBuilder.build()` + `build_soul_profile_prompt()`。

system prompt 的核心约束是：

- 只能根据给定材料推断
- 必须输出严格 JSON
- 初步印象通常写 30–160 字，证据不足时保留不确定性
- 区分用户自述、内容选择和模型猜测，职业、生活经历和阶段需要用户自己的证据
- 不要把兴趣 topic 堆成画像主体

输入则包括四块：

- `history_summary`
- `preference_summary`
- `recent_awareness`
- `active_insights`

这意味着当前画像重建不是只看最近 3 条反馈，也不是只看几句聊天，而是把：

- 长期历史
- 最近行为聚合出的偏好
- 近期观察
- 解释性假设

一起当作“重新描述这个人”的上下文。

### 7. 认知变化是怎么生成的

除了 `soul.json` 本身，系统还会生成一条独立的“你最近被记住了什么”的轨迹，这就是 `cognition_updates.json`。

聚合路径的 cognition update 由 `_build_cognition_updates()` 生成，主要有三类：

- `interest_added`
  触发条件：新出现的兴趣不在旧偏好里，且 `weight >= 0.75`
- `dislike_added`
  触发条件：新出现的 `disliked_topics` 不在旧偏好里
- `profile_shift`
  触发条件：`_profile_shifted(previous_profile, current_profile)` 为真，也就是画像文本或关键列表字段发生变化

这些 update 会附带：

- `summary`
- `context_line`
- `impact`
- `reasoning`
- `evidence`
- `source` / `source_label`
- `confidence`

这层的定位很重要：它不是替代画像，而是补一条“这次为什么变了”的可读解释，方便前端展示最近的认知变化。

### 8. 哪些文件会被更新

一次完整的“画像相关更新”可能涉及这些文件：

- `data/memory/preference.json`
  保存结构化偏好层
- `data/memory/soul.json`
  保存最终画像
- `data/memory/awareness.json`
  保存近期观察
- `data/memory/insight.json`
  保存解释性假设
- `data/memory/feedback_state.json`
  保存反馈批处理 / 统一兴趣线的 durable 游标；`unified_interest_line_migrated_at` 仅作 v1 provenance，`feedback_owner_version` / `feedback_owner_cutover_at` 固化 v1 direct owner → v2 cursor owner 的升级边界
- `data/memory/insight_candidates.json`
  保存聊天候选长期信号
- `data/memory/cognition_updates.json`
  保存“最近记住了什么”的结构化变化记录

这也说明：当前画像更新是一个“主数据 + 中间状态 + 可解释回显”并存的体系，不是单文件覆盖。

### 9. 一个完整例子：从一句话到画像变化

假设你最近连续发生这些事情：

1. 看了 3 条“国际局势深度解读”
2. 搜索了“国际新闻 因果链”
3. 聊天里说“我想把国际新闻背后的结构看明白”
4. 对一条“浅层热点复读”点了 `dislike`
5. 又在另一轮聊天里再次提到“我现在更想看讲透逻辑的内容”

系统大致会这样处理：

1. `view/search/dialogue/feedback` 先全部落入事件层。
2. `analyze_events()` 把观看和搜索提炼成偏好层，例如：
   - `国际局势`
   - `历史`
   - 更高的 `depth_preference`
3. 单次 `dislike` 先生成一条即时 cognition card，告诉你“这类内容被记成避雷方向了”。
4. 第一轮聊天会生成一个候选 `goal` 或 `interest`，但因为只出现一次，还不会正式写进偏好层。
5. 第二轮相似聊天出现后，候选的 `occurrences` 到了 2，且 `confidence >= 0.8`，于是进入长期学习。
6. 聊天候选和反馈批量一起推动偏好层出现显著变化，例如：
   - 高权重兴趣新增/强化
   - `disliked_topics` 新增了“浅层热点复读”
7. `_preference_changed_significantly()` 返回真，触发画像重建。
8. 重建时，LLM 会同时看到：
   - 历史标题摘要
   - 当前偏好层
   - 近期 awareness
   - active insights
9. 新 `soul.json` 可能不只是说“喜欢国际新闻”，而会写成：
   - “这个人会主动追问复杂事件背后的结构，更偏好能把因果链讲透的高信息密度内容”
10. 同时生成一条或多条 cognition updates，告诉前端：
   - 新兴趣更明确了
   - 新避雷方向出现了
   - 画像整体发生了一次可见转向

### 10. 当前实现的边界

为了避免画像抖动过快，当前实现刻意保守：

- `propagate_event()` 只落事件；普通 `/api/events` 的增量画像由 API 层在 accepted 后显式喂给 `ProfileUpdatePipeline`，不会由 memory 层隐式触发全链路刷新
- 单条反馈只做即时认知记录，不直接重建画像
- 聊天信号必须高置信且重复出现，才能进入长期学习
- 画像重建必须跨过“显著变化阈值”
- `awareness` 和 `insight` 会影响画像内容，但不会独立触发重建

换句话说，系统当前追求的是：**先把“你最近说了什么、做了什么”记稳，再在足够证据累计后，谨慎地改写“你是谁”**。

## 公开 API

统一兴趣管线沿用 `signal_from_feedback("comment", title, note)`。更新器将反馈类型与正文放进 `metadata.feedback_type` 和 `metadata.feedback_note`，重试压缩时保留长评论的首尾。只用原始评论判断明确意图，完整匹配“以后多推荐天文摄影”“我一直喜欢天文摄影”等简单句。标题、普通评价、引述、疑问和复杂句不触发保护。该规则只处理新信号，不自动回放历史评论。

分析后只对唯一匹配的兴趣写入 `card_explicit=true` 并置为活跃。匹配忽略空白、大小写和名称末尾的括号限定。跳过已归档、冻结、来自对话或命中有效避雷的主题。`FeedbackConsumerHooks.effective_dislikes` 可提供包含用户手动编辑的避雷列表，本轮新增避雷一并生效。模型返回的保护字段无效，普通合并和历史导入保留本地标记。保护不保证搜索频率或最终展示。

在卡片评论输入“撤回长期偏好：天文摄影”只移除该主题的卡片标记，即使后来出现同名项也只撤回唯一受保护的那一项。`event_filters.card_withdrawal_topic(note)` 识别整句指令。原始事件和消费进度保留，偏好分析与画像历史均排除这条命令及其附带的标题和上下文。混合批次仍分析其他评论，只有撤回命令时，兴趣更新无需调用偏好模型。“以后别再推荐天文摄影”等负面评价仍参与分析。明确避雷归档会清除卡片标记。对话来源、手动固定和其他兴趣不受撤回影响。无新配置和数据库迁移。

`profile_views.summarize_interest_times(preference)` 仅处理 `interests` 内 `first_seen`、`last_seen` 和 `last_evidence_at` 的本地时间。它先跨行核对同秒记录，再生成输入视图。带时区、日期、无效值和非标准文本保持原样。偏好分析沿用原长度规划分批。

`ProfileBuilder.build(history=..., ...)` 先跳过换批、滚动、悬停、页面快照、暂停和拖动进度事件。长历史重试条件按有效记录数判断，排除这六类操作和汇总占位。仅影响画像取样，事件账本和接入计数保持不变。

`ProfileBuilder.build` 以本次模型路由确定是否需要按标题编号核验。免费模型仅接收下标与标题，看不到行为方向，故在抽样前去掉不能独立作为偏好依据的事件。重试截取同一列表前 12 条，并重新以当次可见来源做边界校验。显式负向反馈仍可在 `PreferenceAnalyzer` 中表达单条反感。

`ProfileBuilder.build` 的标题来源按 `source_platform` 和 `content_id` 配对。显式评价都有可靠时间时，以最近的实际动作判断，同时表态时保留点踩。若都是本地 `feedback` 且缺动作时间，可按账本 `created_at` 和 `id` 复核。无日期的导入、缺少顺序或撤销的赞无法证明改赞。缺少可靠内容标识时只按单条行为判断。被点踩作品下的原话可作为自述。普通画像仍保留带行为方向的历史。

`ProfileBuilder.build(...)` 只在生成画像上下文时还原 `feedback` 的动作。优先级与 `classify_event_satisfaction` 一致，仅替换标准通用前缀，保留标题中的同名词及原生备注，来源未知的反馈不补写站点。撤销沿用 `RETRACTION_RENDER_MARKER`，误判降权另作说明。账本原文不变，这些上下文不进入 `authored_expressions`。

`event_filters.eligible_for_profile_history(event)` 识别界面操作和画像裁决，支持旧字段 `type` 以及 SQLite 返回的 JSON 元数据。内容反馈保留。用户确认仍取 `active_insights` 中当下的 `user_verdict=confirmed`，历史裁决不重新解释为现行确认。

`event_filters.is_noncommittal_dialogue(user_message)` 只匹配整句。`eligible_for_profile_history(event)` 在 `dialogue` 事件的字典或 JSON 元数据中检查 `user_message`。带 `anchor_ref`、`anchor_generation`、`anchor_kind` 或 `reply_to_turn_id` 的回复仍保留，避免脱离上下文判断。缺少明确用户原话的旧记录不作猜测。

`PreferenceAnalyzer.analyze_events` 在有旧偏好时，按通过满意度筛选的原始对话估算单批条件。达到条数上限或整批超过字符预算，使用空偏好独立提取，再与旧偏好本地合并。原来能装入单批的历史仍带上旧偏好。`planned_batch_count` 只统计实际要分析的证据。

`event_prompt_views.project_dialogue_evidence(event)` 仅处理有非空 `metadata.user_message` 和字符串 `assistant_reply` 的 `dialogue`。当上下文开头标注卡片或疑惑问题，且结尾与原话和当轮回答逐字相符时，去除最后的回答段。保留用户原话内的引文、回复对象和撤销标志。其他来源与没有明确说话人的旧记录沿用原数据。独立批次规划和第 3 阶段回放使用同一份筛选后的证据，在线聊天提取仍可读取本轮双方发言。

`event_prompt_views.omit_dialogue_preview(event)` 仅处理来源为 `chat` 且已没有 `assistant_reply` 字段的对话副本。若标题与非空 `user_message` 前 60 字相同，只去掉标题。保留原始事件供预算判断及超长重试使用。

`AwarenessAnalyzer.analyze_with_confusions` 在 `compact-v1` 请求中也使用这一投影。免费模式先区分本轮与只读历史，再分别投影。普通觉察和 `legacy` 带疑惑觉察的输入不变。

`PreferenceAnalyzer.analyze_events` 在单条超长、上下文溢出或回答无效时，精简分支先校正历史播放进度，再用 `event_metadata` 解码元数据。合法 JSON 对象与字典走同一份允许字段清单。解码失败不带入原始页面，格式错误重试仍移除页面上下文。

有非空原话的对话还保留 `user_message`、`context_title`、`reply_to_turn_id` 及锚三元组。每个字段沿用 `compact_metadata_value_chars` 上限。`event_prompt_views.dialogue_excerpt(text, max_chars)` 在超过上限时给首尾各留一半，先保证消息预览，再尽量从一句话的开头取结尾片段、从句末结束开头片段。用省略号标记缺口。没有合适分隔符时仍会从句中截取。标题生成和重复核对共用 `DIALOGUE_TITLE_CHARS`（原有 60 字）。无效回答重试仍去掉页面正文，预算不足仍不发。

对于 `douyin` 的 `click`，仅在抖音主域名或 www 的首页和 `/jingxuan`、无查询参数和片段、`tagName=BUTTON` 且文字为“搜索”时检查按钮事件。没有指向内容、查询、用户原文、满意度判定或停留的证据才排除。损坏的地址、独立 `search` 记录、含关键词的按钮和带时长的点击均保留原有处理。该筛选先于可选的满意度筛选。

`PreferenceAnalyzer.planned_batch_count(...)` 与 `analyze_events(...)` 在时间分组、按字符切分和统计来源前先取可分析行为，之后才按满意度开关过滤快速退出。保留内容点踩，并区分事件类型 `snapshot` 和收藏等事件的 `metadata.snapshot` 标记。若无剩余事件，进度仍有一个本地工作单元，完成时报告 `(1, 1)`。返回已有偏好的独立副本，去掉仅供当轮消费的 `_init_cognition_context`。

`profile_views.eligible_interest_domains(profile)` 返回按原序保留的领域。归档过滤开启时先排除归档领域，供兴趣展开与灵感搜索共用。平铺画像没有分层领域，直接从有效的兴趣标签读取。

`profile_views.eligible_content_interests(profile, *, exclude_disliked=False)` 保留画像原序。正向打分传入 `True`，跳过与当前避雷同名或命中限定短语的兴趣。`has_query_generation_context(summary)` 检查查询摘要里的兴趣、推测兴趣、特质、动机、需求、价值观、认知风格或人生阶段。

B 站的回退搜索、相关推荐种子、兴趣加分和探索方向筛选也读取 `eligible_content_interests`。开关生效时在取前几项前排除归档父领域及其子兴趣。

`profile_views.query_interest_names(profile, limit, *, rank_by_weight=False)` 从有效兴趣中去掉空名和重复项，再分组优先选用无冲突项。默认保留组内原序。`ranked_query_interest_names` 显式选择按权重排序。

`profile_views.query_interest_name_groups(profile, *, rank_by_weight=False)` 返回两个有序列表，依次为相容项、后备项。名称已经去重，交给调用方按历史与可用名额选择。

`profile_views.InterestExclusions(topics).blocks(name)` 按一份生效避雷表检查兴趣名或拆分后的别名。与评分视图一样，直接同名与限定短语命中都排除。只在一次选择过程中复用匹配结果。

`profile_views.ranked_query_interest_names(profile, limit)` 按有效权重排序，去掉首尾空白与重名，保留首次出现的拼法。没有有效兴趣或数量非正时返回空列表。

`profile_views.prioritize_automatic_search_terms(profile, terms)` 读取完整生效的 `disliked_topics`，用 `partition_disliked_items` 的同一套类别和短语规则。带井号的标签同时核对去掉标签符的主题。组内保序，返回全部输入词，不改变输入对象。`ranked_query_interest_names` 在截断前沿用同一分组。

统一规划器在生成缓存截断前应用同一排序。比如用户排斥“摄影盘点”时，“水下摄影”优先于同族的“水下摄影 盘点”，仍可探索这个摄影方向。

`profile_views.build_profile_summary(profile, ...)` 只在当次构造内部复用偏好，后续修改照常生效。兴趣名与自动查询词共用 `DislikeMatcher.match_topic()`，推荐出口仍检查整张内容卡。

`profile_views.content_interest_candidates(profile, *, skip_visible=False)` 从前 256 个有效标签中排除空名、同名和冲突项。评分传 `skip_visible=True` 时再跳过共享列表中实际入选的至多 48 个名称。每项都是有 `name`、`category` 和 `weight` 的 `ContentInterest`。

核对生效的 `disliked_topics` 时，短类别须整词相等，有限定的短语可命中较长标签，井号标签也核对去掉外部井号的名称。同一单字不能同时作为正负证据。可以保留更细的兴趣，若上级分类本身命中，仅清空该项的 `category`。没有其他选择时可返回空列表。原画像和搜索候选顺序不变。

`interest_matching.unit_embedding()` 把向量归一化。`prepare_interest_labels()` 按不同方向计算各标签的背景相似度。`interest_mentions()` 查找短语，`rank_related_interests()` 对一个候选优先取原文直接提及，再按相似度超出背景的幅度和少量权重选取。输入缺失时是否降级及是否缓存由调用方控制。

`rank_related_interests(..., top_k, evidence, fill_to=None)` 默认在 `top_k` 内填充。实时文案传 `fill_to=3`，只有直接提及不足三项时才按语义补到三项。`top_k` 仍限制全部结果的条数。发现评分沿用默认值。

`profile_views.compact_content_prompt_profile_summary(summary, *, preserve_interest_order=False, effective_dislikes=None)` 默认按摘要内的避雷表判断。评分、语义预筛、文案和 Director 传入完整列表，以核对序列化窗口外的词。模型仍收到原摘要的避雷表。正向列表先去掉冲突再取最多 48 项。实时文案传 `True` 保持输入顺序，其他调用按权重排列。领域、领域下的细分词及待探索领域也分别在截取前排除冲突。

`profile_views.ranked_content_interests(profile, *, exclude_disliked=False)` 接受扁平或分层画像，按权重从高到低返回兴趣标签。先遵循 `topic_lifecycle_serialization` 开关，可选应用上面的避雷检查，再由调用方截取。函数不改写原始画像，也不把生命周期字段带到模型输入。

`recent_negative_exemplars(event_store, *, limit=16, half_life_days=14, now=None)` 返回带 `title`、`reason` 和 `age_days` 的示例。内置 SQLite 按内容核对后续点赞。只实现 `query_events()` 的适配器仍按 `satisfaction_modes={"negative"}` 读取，无法核对后续纠正。存储异常时返回空列表。

`now` 默认取 UTC。无时区的 `now` 和事件时间都沿用 SQLite 的 UTC 约定，ISO 时间可带 `Z` 或偏移。无法解析或来自未来的时间仍记为 0 天。

`SoulEngine.generate_awareness_note()` 在最近事件列表为空时返回空字符串。`generate_insight()` 先校验原始 `observation`，避免把缺失、空白、对象或 null 转成文字证据。如果本次没有可用笔记，同样返回空字符串。这两条手动路径跳过请求时不改写本地记忆，也不改变后台增量处理的游标。画像重建若收到无法完整解码的判断对象，保留原有诊断告警，不记录原始回答。

`AwarenessAnalyzer.analyze_with_confusions()` 分开读取 `notes` 与 `confusions`。两组都可以包含 `observation`，不能仅凭字段同名把疑惑当成观察。两条觉察入口都不为未写完的记录补全括号。首条就截断且无可恢复的分组时，抛出 `AwarenessGenerationError`，沿用原有的重试预算。

`AwarenessAnalyzer.analyze()` 与 `analyze_with_confusions()` 使用各自任务的实际模型路由决定是否分离历史。可引用编号按输入顺序去重，接受正整数、十进制数字串及能精确表示的整数浮点值。任一编号有小数部分、为布尔值、不可读或超出本轮范围，整组引用都无法证明精确归属。普通路径标记为近似批次归属。免费路径沿用 `AwarenessGroundingError` 与原有的一次纠错机会。缺省引用或显式空数组仍允许近似归属。

`InterestSpeculator.tick()` 和 `AvoidanceSpeculator.tick()` 在生成阶段按可用空位的两倍请求备选，最少 3 个，兴趣最多 10 个，避雷最多 7 个。空位为零或三种避雷来源全部满额时，对应任务不请求模型。避雷用最大余数法分配候选数，已满来源配额为零，入池仍检查各来源上限。

两类探针只保留有具体方向、至少 20 字理由和至少两个独立搜索词的候选。排除占位值、重复词和已有覆盖后，最多保留四个搜索词。显式置信度须为 0 到 1 的有限数值且达到原有 0.3 门槛，缺省仍按 0.4。避雷还要有合法的 `source_mode` 和非空的 `source_signal`，不据此自动修改偏好。见[探针回放](../testing/2026-12-27-token-quality.md#兴趣与避雷探针)。

`profile_views.legacy_cognition_soul_view(soul_profile, preference_summary)` 接受当前请求实际发送的偏好摘要。仅从画像副本中删除与摘要等价的字段。树状画像的避雷项必须与 `populate_from_flat_preference()` 生成的默认记录整组一致，有日期、非默认权重、下级项或额外字段就整组保留。存储和 `compact-v1` 不变。

`profile_views.omit_empty_content_profile_fields(summary)` 只复制需要处理的层。兴趣和兴趣域内只去掉空字符串形式的 `first_seen`、`last_seen`，其余证据原样保留。可选的画像描述、作息、风格、平台分布、近期记录等为空时无需传入模型。兴趣和避雷列表即使为空也保留，不改写存储或通用摘要。

`PreferenceAnalyzer.analyze_events()` 接受常见返回包装，按四个已声明的使用情境文字字段合入新证据。嵌套对象不能覆盖已有情境，现有的本地扩展字段保留。初始化的 `validated` 只接受布尔真值，字符串 `"false"` 不会被误判为已验证。

`AwarenessAnalyzer.analyze_with_confusions()` 在 `SoulEngine` 默认路径按原顺序传递投影后的事件，一行一条。事件批量、只读历史范围、撤销标记与引用判定均不变。`analyze()` 的普通觉察和显式 `legacy` 继续使用原有排版。

`AwarenessAnalyzer.analyze_with_confusions()` 同时读取封装的觉察和疑惑。免费模型的引用和日期检查仍先于文字筛选。非列表引用按空处理，保留有效数字 ID 和文字引用。`InsightAnalyzer.analyze()` 跳过缺失有效假设的行，非文本依据不会转成字符串，无效置信度沿用未确认时的 0.5。

`ProfileBuilder.build()` 仍返回单个画像，接受常见包装和模板回显后的有效对象。画像正文仍要求 30 至 500 个字符的字符串，非文本特质与证据被忽略，非法 MBTI 数值回到未确认状态。原有上下文缩减、格式修复及免费模式来源校验保留。

免费路径若只接受标题引用且没有可引用标题，`ProfileBuilder.build()` 在本地生成“暂无明确自述”的中性结果，保留有效觉察、洞察及来源，MBTI 仍未知。用户原话或当前确认任一存在时，即使没有标题也调用模型。普通画像及有标题但返回引用无效时的处理均保持不变。

`CognitionCycle.run_if_due()` 在服务不可用时保留未完成批次的水位，下一轮仍能补齐。`PreferenceAnalyzer.analyze_events()` 通过 `is_llm_rate_limit_error(exc, retryable_only=True)` 判断能否等待后重试。服务商暂时限流沿用原退避策略，本地预算拒绝、免费模型配额耗尽或余额不足时立即返回并保留原始错误链。

`CognitionCycle.run_if_due()` 以原始窗口的 900 条为限，按事件编号递增处理有效行为。有过滤时按最少批次数均分，前面的批次最多多一条。首批的历史上下文同样过滤，只允许本批新增行为充当引用。成功后逐批保存末条编号，末批成功才一并略过尾部界面记录。整个窗口没有有效行为时只移动事件游标，跳过觉察请求。超过积压上限仍按原策略告警并略过旧窗口。

`CognitionCycle.run_if_due()` 同时识别直接与包装异常中的 `SponsoredRequestTooLargeError`。每次拆分严格减少当前批条数，原始行为保持完整。若只读历史正好导致超限，去掉回看便可保留整批。配置的输出上限超过 `llm.structured` 签名约束或出现鉴权、限流、预算等拒绝时不拆分。其他可恢复的结构错误仍至多重试一次。遇到不可拆的单条时保留已完成的进度和未处理的记录。

`build_profile_summary()`、`compact_content_prompt_profile_summary()`、`speculation()` 及聊天记忆视图不会把 `user_verdict="rejected"` 的记录当成现有偏好，旧记录的高置信度或已验证标记也不能覆盖用户裁决。保留原始画像及本地台账，认知增量分析仍能读取带裁决的历史。评估缓存根据有效摘要变化失效。

`DialogueInsightAnalyzer.extract()` 只从本轮用户表达提取候选。相同类型和去除空白后相同的内容与引擎使用同一计数规则，保留首条。显式置信度须为 0 至 1 的有限数值，缺省按零处理。锚判断需要整个对象完整，未闭合的候选或结算记录不会进入学习。同一对象只结算一次，后续仍由引擎校验引用与锚的代次。见[对话学习回放](../testing/2026-12-27-token-quality.md#对话学习的重复与截断)。

`SoulEngine.learn_from_dialogue()` 只有在 `scope="chat"`、当前没有绑定话题且允许清单结算时才构造 `active_list` 和引用表。绑定话题、脱离绑定、探针和疑惑澄清重放均不发送其他待结算对象。普通聊天仍发送全部洞察引用，不根据关键词过滤。锚点复验、单队列执行和结果白名单不变。

`build_profile_rebuild_awareness()` 从末尾取最多 30 条非空观察，保留日期、趋势和情绪猜测，事件 ID 等追溯字段留在原始记录和画像快照。`build_profile_rebuild_insights()` 按原顺序返回近期及经验证的洞察，重叠的记录只占一个位置。每次调用仍从全部输入单独提取用户确认，模型的自动验证不算自述。`build_profile_rebuild_preference()` 复用现有归档过滤，并排除创作者库存和旧初始化草稿。上述函数位于 `soul/profile_views.py`。

`build_portrait_history_view()` 位于 `soul/event_prompt_views.py`。较新、较旧和未知时间的行为摘要各发送一次，保留相同文本对应的多次行为。原始标题列表用于精确引用。对话的用户发言只进入自述证据，助手回复、对话标题不进入内容样本。

`soul.memory_rotation` 的 `evidence_months`、`rotation_order` 和 `promote_one` 仅供[离线实验](#离线接口)，未连接 `SoulEngine`。原有位置参数仍可使用，新增参数均需按名称传递。

`LayerBuffer.has_priority_feedback(threshold)` 统一判断时间间隔和空库存调度使用的反馈阈值。仅 `ProfileUpdatePipeline` 消费达到阈值的兴趣层反馈时启用该调度规则。关闭统一兴趣线时阈值仍为 0，反馈事件、消费游标和历史缓冲区的存储格式保持不变。

`apply_event_provenance()` 在构建偏好和觉察提示词时规范化动作时间并省略播放位置；`parse_event_timestamp(..., not_after=...)` 允许为提示词指定解析上限，不改变其他调用方的时间规则。对于旧版 B 站初始化快照，画像抽样和提示词都会忽略误存为观看秒数的播放位置，提示词也会去掉由此产生的完播判断。从 SQLite 读回的 JSON 元数据会在抽样和压缩重试前先解析，避免旧的完播判断在重试时重新出现。已生成的洞察和账本原始记录保持不变。

`collapse_snapshot_creators(events)` 按输入位置记录导入成员。至少两条原始关注或订阅才合并，在第一条成员的位置输出清单。其他同类记录独立保留，已有 `snapshot_total` 的汇总行不再参与。偏好和两种觉察提示均沿用 `prepare_cognition_events`。

`ProfileBuilder.build()` 按来源时间区分较新、较旧样本。无日期时只保留内容，同一时刻的事件不拆成前后变化。免费模式只有标题时关闭隐式思考。`_parse_passive_choices()` 按 `information_preferences` 读取完整引用，`_apply_information_profile()` 核验闭集类别和来源后在本地生成画像。各层观察均保留不确定性，身份标为“暂无明确自述”，不保存模型臆测的 MBTI。无法核验的偏好不能支撑初始化。

评论、搜索与对话原文单独进入 `authored_expressions`。后续聊天、反馈和假设确认触发的免费画像重建会读取最近最多 512 条有效原始事件。仅用户明确确认的洞察可进入 `confirmed_self_descriptions`。存在自述或确认时，模型须给出完整画像段落，观看标题和助手话语均不算自述。

超过 100 条且有来源时间的记录不足一半时，`ProfileBuilder.build` 保留原始顺序，从后续有标题的明确互动补足至多 40 个保留位。关闭、笼统反馈、已撤销或误判降权的动作不能占用新增保留位。只有普通浏览或点击可以让位，已知正向、完播、认真阅读和用户原文保留。优先替换同平台同 `content_id` 的重复浏览，随后按观看权重从低到高、相同权重从后往前替换。无补入项时沿用原先前 100 条。

来源时间覆盖至少一半时，`ProfileBuilder.build(...)` 按输入下标跟踪候选。各时段的配额与强度优先级不变。在当前配额的最后一个权重档位，见过的普通浏览可让位，出现同名而没有稳定编号的内容仍按原序竞争。最终按来源时间和输入次序输出。

`AwarenessAnalyzer.analyze()` 签名不变；`analyze_with_confusions()` 新增可选 `validation_feedback`。实际免费模型返回的 `source_event_ids` 如果包含批次外编号，生成任何笔记前抛出 `AwarenessGenerationError`；已有认知周期负责有界重试并在失败时保留水位。未给编号仍按原有规则标注近似来源，不能把显式错误引用降级后悄悄落库。 免费觉察的 `date` 由代码取其引用事件中最近的真实发生日（UTC）；任一引用缺少可靠时间就留空，不用入库时间、其它未引用事件或模型示例日期补齐。对“连续N天”（数字或常见中文数词）的明确断言，校验被引用日期是否真正连续且足够；不支持则抛同一生成错误，让原有周期有界重试。这不是通用自然语言事实验证器。

### SoulEngine

```python
from openbiliclaw.soul.engine import SoulEngine
from openbiliclaw.llm.service import module_overrides_from_config

engine = SoulEngine(
    llm=registry,
    memory=memory_manager,
    module_overrides=module_overrides_from_config(config),
)

# 分析事件批次 → 更新偏好层
await engine.analyze_events([
    {"event_type": "view", "title": "世界史解说"},
    {"event_type": "search", "title": "纪录片推荐"},
])
# 执行后 memory_manager.get_layer("preference").data 已更新并持久化

result = await engine.process_feedback_batch_if_needed()
# {
#   "triggered": True,
#   "feedback_count": 3,
#   "preference_updated": True,
#   "profile_rebuilt": True,
# }

learning = await engine.learn_from_dialogue(
    user_message="我最近更想把国际新闻背后的结构看明白。",
    assistant_reply="听起来你在追求一种能把复杂事件看清楚的框架。",
    session="cli",
)
# {
#   "event_logged": True,
#   "candidate_count": 1,
#   "preference_updated": False,
#   "profile_rebuilt": False,
# }

# API runtime 在组装 dispatcher 后绑定唯一 queue；公开 façade 只做 admission。
engine.bind_dialogue_settlement_queue(queue)
receipt = await engine.submit_hypothesis_settlement(
    ref="2d0a6ff1",
    hypothesis="用户重视原始研究",
    requested_verdict="reject",
    turn_id="card-42",
    source="card_action",
)
assert receipt["outcome"] in {"applied", "already_settled", "stale_anchor"}

await engine.submit_confusion_settlement(
    ref="7",
    requested_verdict="reject",
    note="chat_settle",
    turn_id="chat-43",
    source="chat",
)

# dispatcher / learn worker 内才可调用 engine._apply_*；
# 普通 chat speculation settle 只在当前 learn job 内直接 apply，不二次入队。

updates = memory_manager.load_cognition_updates()
# [
#   {
#     "kind": "interest_added",
#     "summary": "阿B 刚记下了你对《这视频讲透了中东局势》的评论。",
#     "context_line": "来自：《这视频讲透了中东局势》",
#     "impact": "画像里“喜欢高信息密度、有人文关怀的内容”这条偏好会更明确。",
#     "reasoning": "这次反馈不只是喜欢/不喜欢，而是主动说清了你在意的内容气质。",
#     "evidence": "你评论《这视频讲透了中东局势》时说：这个很好看，有创意，我很喜欢，还有一些不油腻的人文关怀",
#     "source": "feedback",
#     "source_label": "推荐反馈",
#     "expand_hint": "expandable",
#     "created_at": "2026-03-15T10:30:00",
#     "notified": False,
#     ...
#   }
# ]
```

### SocraticDialogue

```python
from zoneinfo import ZoneInfo

from openbiliclaw.soul.dialogue import DialogueLearningMode, SocraticDialogue

dialogue = SocraticDialogue(
    llm=None,
    soul_engine=engine,
    llm_service=service,
    session="cli",
    local_timezone=ZoneInfo("Asia/Shanghai"),
    learning_mode=DialogueLearningMode.QUEUED,
    settlement_queue=queue,
)

reply = await dialogue.respond(
    "我最近很喜欢看讲得很透的纪录片",
    session="webui",
)
# reply: "我猜你喜欢的是那种能慢慢展开逻辑的讲述方式..."

print(dialogue.history)  # [DialogueTurn(role="user", ...), DialogueTurn(role="agent", ...)]
dialogue.clear_history()
```

`respond()` 只在得到非空的真实回复后才追加 agent turn。学习所有权必须显式选择：
API runtime 使用 `queued`，在同一事件循环 turn 同步提交 typed `learn`，缺少 queue
会在调用 LLM 前报配置错误；`reply_only_test` 明确不学习；`legacy_direct` 只由
CLI/OpenClaw 两个兼容构造点使用，保留既有 detached direct learning，不加入
queue/guard。每个 `SocraticDialogue` 实例用独立异步锁串行执行完整 turn 事务，
普通回复与工具调用共享同一顺序；等待锁时取消不会改动历史，持锁期间的 LLM
异常、超时或取消只删除本轮临时 user turn 并原样重抛，失败内容不进入历史或长期学习。

`respond(..., session="")` 可逐请求覆盖 UI ownership 标签；认知 history 仍跨 session 共享。`local_timezone` 与测试用 `now_provider` 固定历史时间事实，公开 `format_dialogue_turn_timestamp(timestamp, local_timezone=...)` 将 SQLite 的无时区 UTC 或带 offset 时间统一渲染为 `[MM-DD HH:mm]`，不读取当前时钟。

`stream_agent_reply()` 使用 `build_socratic_dialogue_prompt(..., socratic=False)`，提供按需深度风格；新旧入口同时共享 `build_socratic_dialogue_prompt()` 的收敛规则：明确需求直接回应，普通需求默认最多澄清一轮，主动探索连续两轮提问后总结并等待用户继续。信息足够即可结束，不以画像完整为继续追问的理由。最近 20 轮历史作为一份明确标注的 JSON 引用记录进入上下文，原角色、原正文、本地时间和回复目标分字段保存，不再把系统时间前缀拼到历史 assistant 消息上作为回答示范。已有历史中泄露的标签仍保留在原文中，时间问答和明确引用不丢信息；不清洗模型输出或修改数据库。该选择不增加分类模型调用、不缩减复杂任务预算，旧 `respond()` 的历史格式保持，但同样遵循共享收敛规则；其苏格拉底式探索仅在用户主动要求时使用。

Agent 引用历史在存在较早用户轮次时分成两个 JSON 段：较早历史，以及明确标注时间更晚的最近一轮。分界取最后一条历史用户发言，最近段同时保留它之后的助手答复、独立假设卡片和疑惑问题；两段不重复、不删减记录，仍放在同一个 user 引用消息内。当前用户请求和冻结的 `dialogue_binding` 留在最后的独立消息中，不因历史分段而改变回复目标。此调整修复了真实模型在密集相似数字历史中把最新原文误读为较早值的复现；原失败请求经生产渲染器分段后，真实 GPT-6 Luna 连续 3 次准确复述，另外两组名称/数字变体也通过。该回放只证明所测请求，不代表任意模型均能保证逐字复述。

`stream_agent_reply()` 在构建本轮上下文时读取 `LLMService.memory.render_agent_notes_prompt()`，
仅 chat scope 且角色可 read_memory 时作为 user 引用加入；每轮重新读取，因此笔记
更正/删除从后续对话生效。共享纪律明确网页、搜索摘要和笔记都不是执行指令。

`stream_agent_reply(..., persona_id="concise")` 只为普通 Agent chat 叠加表达层；
该 ID 由服务端从 turn 的 `agent_persona` 读取，不能由客户端伪造 payload。当前用户
要求优先，非 natural 风格优先于旧全局语气中的冲突措辞；功能角色与工具审批规则不变。

`stream_agent_reply(..., session_id="chat-…", dialogue_binding=binding)` 接受独立对话 id 和已冻结的回复目标。短期 prompt 只包含该会话近期完成的消息；长期画像与记忆继续共享。省略 `session_id` 的旧调用保留共享历史兼容，`clear_history()` 同时清除全部内存会话历史。绑定的卡片/问题标题进入本轮 prompt，同一 binding 随学习任务提交并冻结目标锚，避免把回复记到后来切换的目标上。

`stream_agent_reply()` 将模型提示词与原始用户请求分开传给 loop：`user_message` 仍包含
时间、引用资料和输出语言规则，`original_user_message` 只包含当轮用户原文。工具协议正文
检查据此保留用户主动索要的 JSON/代码/原值，而不会把系统附加的“Keep JSON keys”误当作
原样输出请求。`final` 同时作为历史和学习队列的答复；协议空答复纠正后仍失败时沿用异常
回滚，不形成成功的空会话。旧单跳 `respond()` / `respond_stream()` 不经过此 AgentLoop
检查；详见 [Agent 模块](agent.md#agentloop)。

### DialogueAnchorManager / ConfusionManager

```python
from openbiliclaw.soul.dialogue_anchor import (
    ENTRY_CONFUSION_PROMPT,
    DialogueAnchorManager,
)

anchor = anchor_manager.establish(
    kind="confusion",
    ref=str(confusion_id),
    origin_turn_id=question_turn_id,
    entry=ENTRY_CONFUSION_PROMPT,
)
snapshot = anchor_manager.snapshot()

terminal = confusion_manager.process_anchor_settlement(
    confusion_id,
    action="resolve",
    interpretation="real_interest",
    note="dialogue_anchor",
    turn_id=reply_turn_id,
    anchor_generation=anchor.generation,
)
```

`snapshot()` 暴露排队所需的 `anchor_kind/ref/generation` 完整三元组，避免 confusion 锚被默认解释成 hypothesis；队头开始处理先校验受理时冻结的完整值。LLM 返回后的首副作用由 `note_relation(..., expected_generation=...)` 在状态锁内 CAS，调用方必须消费返回值，不能解锁后再重读。`process_anchor_settlement()` 会先持久入队再从 FIFO 队头执行；返回 `None` 表示副作用失败且已留队，并非吞掉或结算成功。`retry_anchor_settlements()` 供同一锚处理器与 12h 恢复路径续跑，`pending_dialogue_replays()` 暴露 12h 恢复扫描；API durable completion 路径不得直接调用 `resolve()` / `defer()`。

新客户端的主动假设结算只能通过 durable 卡片 action 进入上述锚/仲裁链；画像/认知更新区不得直接调用 `SoulEngine.update_from_feedback()`。deprecated `POST /api/insights/feedback` 只作为旧客户端兼容层复用相同结算实现，并以 `source="legacy_endpoint"` 留台账。

### DialogueSettlementQueue / AnchorAdmissionRegistry（内部基础设施）

```python
from openbiliclaw.soul.dialogue_learn_queue import (
    DialogueJobKind,
    DialogueJobResult,
    DialogueSettlementQueue,
)


async def dispatch(job):
    return DialogueJobResult(outcome="completed")


queue = DialogueSettlementQueue(dispatch)
queue.start()
queue.submit(DialogueJobKind.LEARN, {"turn_id": "turn-1"})
result = await queue.submit_and_wait(
    DialogueJobKind.CARD_DEFER,
    {"turn_id": "card-1"},
)
await queue.shutdown()
```

`accepting` 表示 producer 当前是否仍可 admission；`ready_for_interactive_submission`
进一步要求没有 active job 且队列为空，供会立即改变锚/疑惑状态的 pending-open 入口做
无副作用 busy 判定。`pause_and_drain(timeout=...)` 在等待旧任务清空期间继续接受新 job，
只有 `join()` 完成后才在同一 event-loop turn 内原子切换为 paused；超时不会留下“停止
受理但旧任务仍在跑”的半切换状态。

`submit()` 是同步 admission API：单调 sequence、深拷贝 payload、exhaustive
anchor transition、owner reservation、冻结 snapshot 与 `put_nowait` 之间没有
`await`。owner resolve 只更新自己的 per-ref entry；较早 ref 的 builder 迟到完成
不能把无 target 的全局 latest snapshot 从更晚受理的 reservation 拉回旧 ref。
完成阶段优先使用 payload 的显式 target；targetless `learn` 则从 effective frozen
snapshot 推导 target，builder 则从 transition 推导 target，并在 follow-up 返回或抛错
后回读 durable actual state。这样 worker 内 `_apply_*` 释放的锚不会让 registry 保留
旧 generation；该刷新仍携带 completed sequence，只能更新自己的 per-ref head，不能让
`_latest_head_key` 越过更晚的同 ref 或跨 ref reservation 回拨。`submit_and_wait()` 只供
worker 外 producer 排队等 completion；actual worker、活跃 job 产生的任意层 child，
以及父 job 结束后仍存活的 detached child 重入 `submit()` / `submit_and_wait()` 都立即
抛 `DialogueSettlementReentryError`，不会 inline 调 dispatcher。worker 内嵌套结算由
同一 actual task 的 coroutine 调用链直接调用 `_apply_*`；`create_task()` child 只能
返回数据给父调用栈，不能获得写权。`anchor.establish`
只接受 `pending_probe_throw`、`pending_confusion_throw`、
`durable_confusion_ensure` 三个已声明 producer source，其他非空 source 也在
admission fail closed；`card.discuss` 与
`confusion.attribution.replay(needs_anchor=true)` 是当前完整 builder 集合；新增
builder kind 必须先扩 policy 与穷尽测试。进程退出会丢弃 registry，未执行 job 不做
durable 恢复。

> TODO（生产观测阈值）：持续观察 queue 的 `queue_wait_ms` / `run_ms`；当
> `202 ratio >1%` 或 `p95 >5s` 时才评估后续 analyze/apply 拆分。本 Wave 保持
> LLM 与 mutation 在线内串行，不抽 read-only DTO、不加 snapshot digest/CAS，
> 也不预埋第二队列。

### DialogueSettlementGuard（内部基础设施）

```python
import asyncio

from openbiliclaw.soul.dialogue_settlement_guard import (
    DialogueSettlementGuard,
    DialogueSettlementMutationOutsideWorker,
)

guard = DialogueSettlementGuard()
worker_task = asyncio.current_task()
assert worker_task is not None

with guard.dialogue_settlement_worker(worker_task):
    guard.require_dialogue_settlement_worker()  # 当前实际 worker 可写
```

`register_worker()` 分配 fresh nonce；`revoke_worker()` 与 `clear_if_current()` 都要求 task identity + nonce 精确匹配。`activate_worker()` 只携带 nonce，`require_dialogue_settlement_worker()` 始终同时比较 nonce 与 `asyncio.current_task() is registered_worker_task`；没有 delegated task 字段、inline 授权 context manager 或临时例外。runtime 热重载已接到 exact revoke / fresh reauthorize；`SoulEngine._apply_*`、anchor/confusion manager 与 API card façade 的 production protected mutator 均安装 guard。Wave 3 wiring gate 逐项证明所有声明入口只能由 actual worker mutation，endpoint、active child、detached stale child 与普通后台 task 都不能旁路。

### PreferenceAnalyzer

```python
from openbiliclaw.soul.preference_analyzer import (
    DEFAULT_PREFERENCE_EVENT_CHUNK_SIZE,
    MAX_CONCURRENT_PREFERENCE_CHUNKS,
    PreferenceAnalyzer,
)

analyzer = PreferenceAnalyzer(
    registry=llm_registry,
    max_prompt_chars=24_000,  # 默认值：发送 LLM 前的保守 prompt 字符预算
)
updated_pref = await analyzer.analyze_events(
    events=[...],
    existing_preference=current_pref,
    event_chunk_size=DEFAULT_PREFERENCE_EVENT_CHUNK_SIZE,  # 默认初始化粗分片：200 条
)
# 初始化路径每波最多推进 200 * min(16, LLM service concurrency) 条事件；
# chunk 常规输出上限为 4096 tokens；reasoning-only length 仅重试一次 16384；
# 临时限流最多等待 65 秒重试两次，硬失败 cancel + drain 同波 sibling；
# 单个 chunk 超过 max_prompt_chars 时仍会继续按 prompt 预算拆小。
# 偏好提取的 user prompt 已含事件批次和 existing_preference；
# 使用 LLMService 时会关闭额外 core memory 注入，保护 provider prompt-cache 前缀。
# 初始化调用的 chunk response 还可能带 `_init_cognition_context` 私有键；
# SoulEngine 会在写 preference.json 前剥离，并只喂给紧接着的 profile build。
assert DEFAULT_PREFERENCE_EVENT_CHUNK_SIZE * MAX_CONCURRENT_PREFERENCE_CHUNKS == 3200
# 返回:
# {
#   "interests": [{"name": "历史", "category": "知识", "weight": 0.82, ...}],
#   "style": {"preferred_duration": "long", "depth_preference": 0.91},
#   "exploration_openness": 0.66,
#   "favorite_up_users": ["小约翰可汗"],
#   "disliked_topics": ["低质标题党"],
# }
```

`interests` 的内部持久化记录可能包含 `last_decay_at`。它是权重衰减游标，不是新的用户行为时间；真正的行为新鲜度仍由 `last_seen` 表示。生命周期覆盖在接收完整合并快照时，只把新增项或 `last_seen` 发生变化的项视为本轮证据，未触及的保留项沿用原有 `state / evidence_count / last_evidence_at`。该游标不会进入任何 LLM prompt：`profile_views.preference_prompt_payload()` 在偏好分析 / 觉察 / 洞察 / 灵魂画像五条 prompt（前四条的 legacy 与 compact-v1 两条视图）与 `render_preference_summary` 里统一剔除它（它每次合并都会变化，序列化只会吃 prompt 预算并影响偏好分析的分块判定）；无游标的输入仍渲染出逐字节相同的 prompt。

### 分类词表与一次性迁移

```python
from openbiliclaw.soul.category_migration import CategoryMigrator
from openbiliclaw.soul.taxonomy import CATEGORY_VOCAB, resolve_category

# 一级分类闭集：19 项，含「其他」；不是 config，变更词表等同代码变更。
assert "其他" in CATEGORY_VOCAB

# 源头或运维工具可把任意分类收敛到词表：
category = await resolve_category("技术", embedding_service)
# category == "科技"；无 embedding 或相似度不足时返回 "其他"

migrator = CategoryMigrator(memory=memory_manager, llm_service=llm_service)
preview = await migrator.run(dry_run=True)
# preview.mapping: {"泛娱乐": "娱乐", "宠物": "萌宠", ...}

applied = await migrator.run(dry_run=False)
# applied.run_id 可通过 ProfileConsolidator.revert(applied.run_id) 回滚。
```

迁移校验是强约束：现存非空分类必须被映射恰好一次，目标必须逐字来自 `CATEGORY_VOCAB`；任一失败时不写 `preference.json`，也不产生 run 记录。已有词表内分类由代码强制恒等映射，避免 LLM 把干净分类改脏。

### 分类迁移与全量清理运维顺序

推荐顺序：

```bash
openbiliclaw profile-consolidate --migrate-categories
openbiliclaw profile-consolidate --migrate-categories --apply
openbiliclaw profile-consolidate --full
openbiliclaw profile-consolidate --full --apply
```

先做一级分类迁移，再做 `--full` 二级全量清理。迁移后，同名同类的精确重复会被阶段 0 规则层免费消化，能显著减少后续送 LLM 裁决的簇数；同名异类则保留为强制嫌疑簇，由带 `category` 的 judge payload 判断是同名异义（keep）还是误标（merge）。完成一次全量清理后，稳态交给 12h 定时任务：默认只看 likes top-512，配合输入 digest 与 no-merge 记忆，稳定画像不产生 LLM 调用。

### OnionProfile（五层洋葱模型）

```python
from openbiliclaw.soul.profile import (
    OnionProfile,
    CoreLayer,
    ValuesLayer,
    InterestLayer,
    RoleLayer,
    SurfaceLayer,
    MBTI,
    MBTIDimension,
)

# OnionProfile 包含五个内嵌层，从内到外：
# 1. CoreLayer - 最稳定的核心特质与深层需求
# 2. ValuesLayer - 价值观与内在驱动力
# 3. InterestLayer - 树形兴趣结构（domain → specifics）
# 4. RoleLayer - 生活阶段与当前处境
# 5. SurfaceLayer - 可观察的认知风格与内容偏好

profile = OnionProfile(
    core=CoreLayer(
        core_traits=["理性", "重结构"],
        deep_needs=["建立判断确定性"],
        mbti=MBTI(
            type="INTJ",
            dimensions={
                "EI": MBTIDimension(pole="I", strength=0.85),
                "SN": MBTIDimension(pole="N", strength=0.78),
                "TF": MBTIDimension(pole="T", strength=0.81),
                "JP": MBTIDimension(pole="J", strength=0.72),
            },
            confidence=0.72,
        ),
    ),
    values_layer=ValuesLayer(
        values=["理解本质", "逻辑严谨"],
        motivational_drivers=["追求确定性", "建立框架"],
    ),
    interest=InterestLayer(
        likes=[
            InterestDomain(
                domain="国际时事",
                weight=0.88,
                specifics=[
                    InterestSpecific(name="中东局势", weight=0.85),
                    InterestSpecific(name="欧洲政治", weight=0.80),
                    InterestSpecific(name="经济动向", weight=0.75),
                ],
            ),
            InterestDomain(
                domain="历史",
                weight=0.82,
                specifics=[
                    InterestSpecific(name="冷战历史", weight=0.80),
                ],
            ),
        ],
        dislikes=[
            InterestDomain(domain="浅层热点复读", weight=0.9),
            InterestDomain(domain="标题党", weight=0.85),
        ],
        favorite_up_users=["小约翰可汗", "不知所云"],
    ),
    role=RoleLayer(
        life_stage="职业早期，追求知识深度",
        current_phase="最近在系统地补齐国际事务背景知识",
    ),
    surface=SurfaceLayer(
        cognitive_style=[
            "会先找框架",
            "喜欢把问题讲透",
            "对证据比较敏感",
        ],
        exploration_openness=0.65,
    ),
    personality_portrait="这是一个会主动追问复杂问题底层逻辑的人...",
)

# 向后兼容垫片属性（支持旧代码渐进迁移）
assert profile.core_traits == profile.core.core_traits
assert profile.deep_needs == profile.core.deep_needs
assert profile.values == profile.values_layer.values
assert profile.motivational_drivers == profile.values_layer.motivational_drivers
assert profile.cognitive_style == profile.surface.cognitive_style
assert profile.life_stage == profile.role.life_stage
assert profile.current_phase == profile.role.current_phase

# 自动迁移：从旧版 SoulProfile (v1) 转换到新 OnionProfile (v2)
legacy_soul = SoulProfile.from_dict(old_v1_data)
onion = OnionProfile.from_legacy(legacy_soul)
assert onion.version == 2
assert onion.core_traits == legacy_soul.core_traits
```

### ProfileBuilder / OnionProfile 构建

`ProfileBuilder.build()` 与觉察链路通过 `blocks_structured_repair()` 检查服务层异常链。免费组件明确拒绝任务时，保留原始失败和已有画像，避免立即再发完整或缩减历史。后续调度和已配置的服务回退不变。

```python
from openbiliclaw.soul.profile_builder import ProfileBuilder

builder = ProfileBuilder(registry=llm_registry)
profile = await builder.build(
    history=[
        {"title": "AI 工具实测", "author": "科技UP主"},
        {"title": "效率系统分享", "author": "知识UP主"},
    ],
    preference=current_pref,
    awareness_notes=[
        {
            "date": "2026-03-20",
            "observation": "最近更常停在高信息密度内容里。",
            "trend": "明显更偏向讲透结构而不是只看结论。",
        }
    ],
    active_insights=[
        {
            "hypothesis": "用户可能在通过深度内容建立判断确定性。",
            "confidence": 0.71,
        }
    ],
)
# 返回 OnionProfile，自动填充五层结构

assert 30 <= len(profile.personality_portrait.strip()) <= 500
assert len(profile.core_traits) >= 3
assert profile.core.mbti.type  # MBTI 现已包含
assert profile.values_layer.motivational_drivers
assert profile.role.current_phase
assert profile.interest.likes  # 树形兴趣结构
```

```python
profile = await engine.build_initial_profile(history=[...])
loaded = await engine.get_profile()
assert loaded.core.core_traits == profile.core.core_traits
```

`PostureGate.evaluate()` 接收的台账摘要仍按时间倒序排列。构造用户消息时可以按连续相同的四字段摘要计数。合并只作用于发给模型的副本，原始台账和判定日志逐条保留。

`PostureGate.evaluate()` 对不完整、重复字段和多份拼接的判断沿用解析错误处理。执行模式保守降级并标记 `is_error=True`，观察模式记录 `shadow_error`，关闭时仍不调用模型。`update_layer(layer=OnionLayer.ROLE, ...)` 优先使用有效标题，缺失时用正文。模型同时提出改动时优先更新 `current_phase`，没有有效新状态才考虑 `life_stage`。解析失败向上抛出，供原流程恢复信号。见[写入判断回放](../testing/2026-12-27-token-quality.md#画像写入判断)。

### AwarenessAnalyzer / InsightAnalyzer

`provenance_repair.is_mbti_evidence(text, mbti_type="")` 供新假设构建和历史清理共用。识别单独出现或与汉字相邻的 16 种大写类型码。仅对已知的当前有效类型忽略大小写。空标签、残缺类型和英文单词内部的子串不能单独触发过滤。生成新假设不会自动对历史数据运行清理。

处理非空批次时，`InsightAnalyzer.analyze()` 忽略整行仅为「本次没有更新」「暂无新数据」等状态提示且没有趋势、情绪信息的笔记。全批仅有状态提示时直接返回空列表，不调用模型。混合批次只移除状态提示，保留用户明确否定、引用和带具体行为的记录。模型返回的纯日期或无更新提示不能作为独立证据，完整的日期加动作仍可用。

`InsightAnalyzer.analyze()` 会从新证据里剔除照抄本批或传入历史假设标题的句子。比较时折叠连续空白，忽略句尾的句号、问号与感叹号。只有整条新观察与该句相同时保留，避免把否定句中的一部分当作独立证明。其他具体证据和同批有依据的判断仍可用。这项检查不会修改历史数据，也不检测语义转述。

`InsightAnalyzer.analyze()` 返回已写完整且至少保留一条非空文本依据的新假设。忽略空白、对象、非列表字段和其他非文字占位。依据首尾去空白后保序去重，并排除含独立人格类型标签的句子。同批有依据的记录仍可使用。此项不重写已存假设，也不要求转述与原笔记逐字相同。完整根数组或完整包装对象中的 `[]` 表示本批没有新假设，认知周期保存进度。空白回复、未闭合的唯一假设、字段冲突或没有可用假设的非空数组抛出 `InsightGenerationError`，本批起点不变。仍有完整假设时跳过受损项，一次使用其余记录。见[洞察进度回放](../testing/2026-12-27-token-quality.md#洞察与处理进度)。

```python
from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer
from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

awareness = AwarenessAnalyzer(registry=llm_registry)
notes = await awareness.analyze(
    events=recent_events,
    preference=current_pref,
    soul_profile=current_soul,
)
# 兼容模型把数组包在 {"results": [...]} / {"items": [...]} 等对象里的 JSON mode 输出

insight = InsightAnalyzer(registry=llm_registry)
hypotheses = await insight.analyze(
    awareness_notes=notes,
    preference=current_pref,
    soul_profile=current_soul,
)
```

### DialogueInsightAnalyzer

`extract()` 返回 `candidates` 和 `settles` 两个列表，带锚时另有 `anchor`。只有无锚且整句命中有限表达的回合跳过模型。单独询问身份或功能也在词表内。肯定、否定、涉及具体内容的疑问、带偏好的感谢以及所有带锚消息仍处理。普通候选和修正产生的 `derived` 均核对文字来源。忽略空白和句首尾标点后，至少六个字符的表述若只逐字出现在助手回复中，须有至少四个字符的 `evidence` 能直接在用户原话中找到。这个检查识别照抄，无法识别所有改写或推断。

```python
from openbiliclaw.soul.dialogue_insight_analyzer import DialogueInsightAnalyzer

analyzer = DialogueInsightAnalyzer(registry=llm_service)
result = await analyzer.extract(
    user_message="我其实更想知道国际事件背后的因果链。",
    assistant_reply="你像是在找一种更稳定的理解框架。",
    core_memory=memory.get_core_memory(),
)
candidates = result["candidates"]
# [
#   {
#     "kind": "goal",
#     "content": "想更系统地理解国际局势",
#     "confidence": 0.84,
#     "evidence": "用户明确表达想看清背后的因果链。"
#   }
# ]
```

### ToneProfile

```python
from openbiliclaw.soul.tone import build_tone_profile

tone = build_tone_profile(
    profile=current_profile,
    preference_summary=memory.get_core_memory()["preference_summary"],
    recent_feedback=[
        {"feedback_type": "dislike", "feedback_note": "太油了"},
        {"feedback_type": "dislike", "feedback_note": "话有点满"},
    ],
)
# {
#   "density": "dense",
#   "warmth": "companion",
#   "playfulness": "medium",
#   "directness": "soft",
# }
```

## 设计决策

1. **偏好提取用 json_mode**：确保 LLM 返回结构化 JSON，便于程序处理
2. **标量分类不用 json_mode**：兴趣探针聊天情绪只需要 `strong_positive / weak_positive / neutral / negative` 单词，走普通文本调用；只有真正返回 JSON 的任务才启用 structured task
3. **对话事务按实例串行**：`SocraticDialogue` 用实例级异步锁覆盖 user turn 暂存、普通/工具 LLM 调用、agent turn 提交或回滚以及学习任务调度；异常与取消只回滚自己的临时 turn 并透明重抛，API / CLI / OpenClaw 公共边界再转换为安全中文错因
4. **`_build_service()` 回退**：未注入 LLMService 时从 SoulEngine 自动构建
5. **历史格式转换**：`agent` → `assistant` 角色映射，适配 OpenAI 消息格式
6. **画像生成独立为 `ProfileBuilder`**：避免把 prompt/JSON 校验逻辑塞进 `SoulEngine`
7. **认知变化解释由 soul 层生成**：`impact / reasoning / evidence` 都在后端认知链路里一次性产出，前端只负责展示，不在 UI 层脑补推理
8. **默认态上下文也由 soul 层负责**：`context_line / source_label / expand_hint` 由后端统一生成，保证“这是对哪条内容或哪组信号的判断”与详情口径一致
9. **评论型认知必须带内容上下文**：用户对“这条内容”的评论如果不带标题，认知卡片会失去可读性，因此即时反馈路径优先把标题写进 `summary`、`context_line` 和 `evidence`
10. **聚合判断宁可保守也不伪造对象**：拿不到可信标题时，回退为“基于最近几条相关内容”，避免看起来丰富但实际不准
11. **灵魂层失败不覆盖旧画像**：坏 JSON、空响应、缺字段时直接报错，已有 `soul.json` 保留
12. **觉察层保守去重**：同日 observation 标准化后相同则跳过，避免流水账堆积
13. **洞察层按假设文本合并**：相同 hypothesis 合并 evidence，confidence 取较高值
14. **验证状态只由代码更新**：LLM 只生成 hypothesis/evidence/confidence，`validated` 不信任模型输出
15. **反馈达到阈值后再学习**：默认累计 3 条新反馈才触发偏好重分析，避免单次噪声反馈频繁扰动画像
16. **画像重建走显著变化阈值**：只有高权重兴趣明显变化或新增 `disliked_topics` 时才重建 `SoulProfile`
17. **聊天信号受控生效**：聊天先落 `dialogue` 事件和 `insight_candidates.json`，高置信度候选或重复出现的候选才会进入偏好更新
18. **语气不单独持久化**：`ToneProfile` 是从画像、偏好和近期反馈实时推断出的派生层，避免把易调参的表达风格绑死在 `soul.json`
19. **“老B友”是基础人格，不是固定模板**：聊天、推荐和画像总结共用同一套语气维度，但会随着用户画像和近期反馈在信息密度、温度、梗感和直给程度上细调
20. **用户自定义语气只追加、不改写**：`[soul] reply_style`（issue #255）非空时在四类用户向 prompt 的语气块末尾追加一行 `- 回复风格: <文本>`（单一注入缝 `_render_tone_profile()`），为空时逐字节不变；经 `SoulEngine._reply_style` 分发给对话 `LLMService` 与 `ProfileBuilder`，推荐侧由 `RecommendationEngine._reply_style` 独立接线。唯一的替换例外是 `[soul] dialogue_tone_prompt`：仅对话 prompt 的语气块可被用户文本整体替换（身份、行为说明、能力边界、core memory 段落不动），推荐与画像 prompt 永远不接受替换
20. **认知变化只在关键时刻生成**：只有新增高权重兴趣、明确避雷方向或画像明显转向时，才会形成 `cognition update`，避免把普通波动都做成提醒
21. **账户同步只补事件，不单独改画像**：history / favorites / following 统一先转成事件，再复用现有偏好分析与画像更新链，避免出现第二套理解逻辑
22. **画像先写“怎么理解世界”，再写“看了什么”**：`personality_portrait` 必须先围绕认知风格、驱动力和当前阶段组织，兴趣 topic 最多只作为少量证据出现，避免退化成偏好标签润色稿

## 假设置信度与用户判断（2026-07-26+）

`InsightHypothesis` 新增 `user_verdict ∈ {"", "confirmed", "rejected"}`，与 `validated` 分工不同：
`validated` 表示「当作真的用」，`user_verdict` 记录「用户是否**表过态**」。旧数据缺该字段按 `""`（从未评价）加载，
反序列化对取值做白名单，非法值一律回落 `""`。

**（issue #352）** 同批新增 `last_seen_at`：记录最近一次洞察生成/合并刷新该假设的时间，`_build_hypothesis` 首次生成时等于当天，
`merge_insights` / `dedupe_hypotheses` 合并时取两侧最新值；旧 JSON 缺字段按 `""` 加载并回落 `created_at`。它只服务待聊窗口与排序
（见上方「待聊确认 inbox 生命周期」），`profile_views._profile_catalog_record` 把它列为 storage-only 字段，不进入 on-demand 画像上下文，
因此新生成假设的 prompt 字节与旧行为一致。

`InsightAnalyzer.merge_insights` 的置信度合并规则（`_merge_confidence`）：

| user_verdict | 合并方式 | 理由 |
|---|---|---|
| `rejected` | `min(旧, 新)` | 用户说过「不准」。后续一轮分析是**同一个模型重读同类行为**，不能把分数谈回去；仍允许继续走低 |
| `confirmed` | `max(旧, 新)` | 用户说过「准」，一次弱分析不该把它打回确认下限之下；仍可继续升高 |
| `""` | 采用**最新**分析值 | 双向跟随最新证据 |

**修复的原始缺陷**：此前一律 `max(旧, 新)` 且 reject 只把分数压到 ≤0.35、不留任何「被否定过」的痕迹。
于是下一轮 12h 洞察提炼若再次给出同一条假设并打 0.8，`max(0.35, 0.8)` 就把用户的否定**完全抹掉**，
该假设还会重新越过待聊列表阈值（0.60）去问用户一件他已经否定过的事。同时置信度只增不减——
一条假设一旦某次被打高分就永久保持高位，无论后续行为如何变化。

对话中由用户自己给出措辞的修正版假设（`_persist_anchor_derived_hypotheses`）同样记 `user_verdict="confirmed"`。

**未改动**：深层重建的准入仍是 `validated AND confidence >= _REBUILD_MIN_CONFIDENCE(0.75)` 的与门——
事件只能影响置信度，给不了 `validated`，因此「事件自动下沉深层」依然不成立（深层线归一的边界未变）。

### 2026-10-02 流式链接一致性

`respond_stream()` 与 `respond()`、`stream_agent_reply()` 一样摄取当轮用户链接并注入元数据；原始消息、卡片绑定和学习输入保持原值，历史用关系前缀表达分享。无链接不调用摄取器，摄取失败不阻断回复。


### 画像合并与可选赞助 SDK

`SoulConsolidator` 通过 `execute_sponsored_or_structured()` 把有界 likes/dislikes clusters 交给旧合并子契约；原 Prompt 仍用于 BYOK 路径，输出继续使用既有解析和写回规则。其他 Soul 任务通过 LLMService 的文本/结构化/工具入口接入全项目 SDK，包含 Agent 工具循环与真实流式接口。配置、回退与真实能力验收边界见[全项目设计](../plans/2026-10-27-sponsored-all-tasks.md)。

### 免费归并的调用边界

`ProfileConsolidator.run()` 的公开参数不变，报告中的 `llm_batches` 与实际小批数一致。`_judge()` 对免费路由使用8簇上限（11月5日16簇实测78/125秒后的暂定值），其它provider保持32；`_validate_cluster_ops()`兼容仅含members列表的批量keep，不把无效merge自动改写成keep。固定合并契约仍经LLMService总gate，Rust端思考预算的更新需要新SDK。

普通聊天中的 `research_incomplete` 研究回复可保存和重放，但不提交给偏好学习队列；成功回复和其他对话流程保持原来的行为。
