# LLM 多模型支持

偏好分析把有可信原始时间的单条导入观看/收藏与关注库存、聚合记录分开解释，不把整批导入当作近期突发行为。

## 自建 OpenAI 兼容服务（#386）

| 已实现功能 | 公开接口与行为 |
| --- | --- |
| 兼容端点注册 | `build_llm_registry()` 为显式设置 `base_url` 的 `openai_compatible` 聊天端点注册客户端。自建服务允许留空密钥，适配器使用 `not-needed` 占位。其他提供商的密钥条件不变。 |

## 免费模型账户诊断（待发布）

| 已实现功能 | 公开接口与行为 |
| --- | --- |
| 共享账户与安装额度 | `error_from_payload()` 仍返回 `SponsoredBalanceLowError`。仅用已知的三种 Rust 提示区分上游拒绝、组件暂停和仅限核心任务。旧组件缺少原因时使用通用文案，不回显上游正文，也不从普通请求推断 HTTP 状态。 |
| 错误分类与冷却 | `sponsored_budget_failure()` 沿异常链识别 `BALANCE_LOW` 和 `QUOTA_EXCEEDED`。保留原有 `LLMRateLimitError`、冷却和禁止自动重试的行为。冷却期间只记错误码，复用时不再显示 HTTP 429。正常上游限流逻辑不变。 |
| 连接检查 | `LLMProvider.health_check()` 和 `EmbeddingService.probe()` 默认仍返回布尔值。内置免费服务检查可传 `raise_on_error=True` 取得当前失败原因，向量检查仍计入熔断器。 |

## 并发相同文本向量

两个文本接口按规范化后的实际模型输入合并同键的进行中请求（普通文本前 200 字，长文保留全文）。不同配置或文本不共享。空向量、错误或取消不写缓存，等待者可以单独取消。熔断仅在首次准入时检查，已入队的请求仍可尝试；图像和 readiness probe 不走这个锁。

## 蓝鱼实验室（待发布）

| 已实现功能 | 接口与行为 |
|---|---|
| 交互预览 | `fish.preview_reply`、`fish.preview_notice` 不再等待后台补货，保留总并发和日预算限制。非预览的 `fish.comment_reply`、`fish.owner_notice` 仍是维护流量。 |
| 结构化决定 | `build_blue_fish_*_prompt` 将评论与视频标签转义成 JSON 数据；不注入主账号记忆。调用失败或返回非单一有效对象时本轮停止。 |

详见[蓝鱼实验室](fish.md)。

## 稳定性与生命周期加固（2026-12-24，待发布）

| 已实现功能 | 公共接口与行为 |
| --- | --- |
| Sponsored 中继会话与配额 | `SponsoredRelayProvider` 采用 `min(monotonic_exp, wall_exp)` 休眠安全过期判定，同进程按 `(relay_url, device_path)` 共享会话，未产出 delta 前遇 401 清空 token 并加锁重握 `/v1/session` 重试一次；`sponsored_relay.py` 按校验后的 `min(request.max_tokens, contract.max_output_tokens)`（embedding 为 1）预扣配额，并在认证/存储路径将 `sqlite3.Error` 映射为 HTTP 503。 |
| Sponsored 故障与边界收敛 | `sponsored_provider.py` 将超限 `OperationLimitError` 映射为允许回退的 `SponsoredRequestTooLargeError`；`sponsored_tools.py` 容错畸形 JSON 工具参数；`sponsored_adapter.py` 将 `QUOTA_EXCEEDED`/`BALANCE_LOW` 映射为 `LLMRateLimitError` 触发冷却；`sponsored_status.py` 通过 `validate_relay_url` 规范化 URL 哈希；`RelayDeniedError` 同时继承 `LLMProviderError` 与 `ValueError`；`LLMService.aclose()` 默认不关闭跨服务共享池（需显式 `close_shared=True`）。 |
| Provider / 并发 / 解析 / 回收 | `OllamaProvider` 强制 `trust_env=False`、单层重试并将 `httpx.TransportError` 包装为 `LLMProviderError`/`LLMTimeoutError`；`GeminiProvider` 保存并透传 `base_url`、安全解析 `status_code`、计入 `thoughts_token_count`；`OpenAIProvider` 检查 `choices` 非空并统一异步流确定性关闭；`LLMProvider`/`LLMRegistry`/`EmbeddingService` 补齐 `aclose()` 回收契约；多模态路由由 Provider 声明能力并在 `responses`/`CodexChatGPTProvider`/`GeminiProvider` 安全处理列表内容，`complete_multimodal_structured_task` 透传 `bypass_background`；`json_utils._salvage_container` 字符串感知截断并补拼 `_remaining_closers`、围栏忽略大小写；`RefillAdmissionSemaphore.update_inventory(EMPTY)` 对已排队维护任务立即武装防饥饿定时器。 |
| Embedding 并发与校验 | `EmbeddingCache` 将 `_bump_access`、`_meta_set` 与 `_active_models` 全部收拢进 `self._lock` 并限制 `_access_bump` 容量；`EmbeddingService` 对 L2 回填执行 L1 LRU 淘汰，入 L1/L2 前强制校验 `math.isfinite`；`cosine_similarity` 校验维度一致与有限性；`build_sponsored_embedding_service` 透传 `cache_max_bytes` 且 `prepare_for_runtime` 保留已有字节上限。 |

## 免费画像返回处理（2026-11-11，待发布）

| 已实现功能 | 公共接口与行为 |
| --- | --- |
| 三种静态画像 system | `build_soul_profile_prompt(...)` 签名不变；普通、免费被动、免费自述 system 分别使用模块级常量，动态来源/自述放 user JSON，统一确定性序列化。 |
| 标题引用的解析 | 只有标题的免费画像可按 `information_preferences` 分组恢复完整记录，拒绝猜测来源编号。普通与自述使用既有的整份画像校验。 |
| 自述与信息偏好并存 | 免费自述 user 输入同时包含用户原话、明确确认与内容来源；模型仍不能把视频标题当成职业或经历自述。有效闭集信息偏好由后端生成待确认的内容侧画像。 |
| 当前 Provider 名称兼容 | 普通固定实例返回 `siliconflow_free` 时，与旧 `sponsored` 路径一样经过画像来源校验和初步字段生成。 |

重试保留小批标题，避免免费画像必须引用标题而重试却删除全部标题的矛盾。无配置字段、依赖或 SDK 安全策略变化。细节见 [Soul](soul.md#免费模型初始画像完整性2026-11-11待发布)。

## 请求时间预算（2026-11-08，待发布）

| 能力 / 接口 | 行为 |
| --- | --- |
| 原生免费 LLM 实例 | 和其他 Provider 一样继承 `[llm].timeout`，默认 1200 秒；旧 sponsored 180 秒配置不再覆盖原生 LLM。 |
| `LLMRegistry.request_timeout_seconds` | 暴露本次构建的全局请求预算，供初始化计算阶段等待上限。 |
| Rust IPC `timeout_ms` | hello 声明 `request_timeouts=true` 后发送，1..3600000 毫秒；普通与流式均生效，HTTP 重试共用剩余预算。未声明能力的旧 SDK 不发送该字段。 |
| Embedding / 交互首字 | Embedding 最多 180 秒；无显式思考的交互流式首个有效输出最多 300 秒，且不超过请求预算。 |

旧 Rust 二进制仍有 180 秒硬上限，必须随下次安装包更新 SDK 才能完整生效。当前分支未发布。时间预算不改变模型上下文上限、签名输入、可用模型或额度。详见[验证记录](../testing/2026-11-08-model-timeout-alignment.md)。


## 免费初始化请求预算（2026-11-08，待发布）

偏好提取的 `soul.preference` / `soul.preference.chunk` 调用在实际路由包含免费实例时，显式关闭未指定的思考强度，并把输出预算限制到 4096 token。公共 LLM/SDK API、签名任务和 Rust 二进制不变；其他业务调用的思考策略不随本修复全局修改。

`SponsoredProvider._check_context()` 继续在普通与流式请求入口保留各模型上下文校验；当前仓库配置为 Qwen3-8B 131072、Qwen3.5-4B 262144，采用保守输入字节估计并预留输出，数值来源为代码中 2026-10-27 的模型目录核验。本次没有重新核验官网或上调上下文上限。偏好层补齐包裹后的 `REQUEST_TOO_LARGE` 拆批，以及有类型的免费超时／明确传输断连的一层恢复。上下文保护并不保证上游响应速度，详见[复现与实测](../testing/2026-11-08-free-model-init-timeouts.md)。

## 固定免费实例（2026-11-07）

| 已实现能力 / 公开接口 | 行为 |
| --- | --- |
| `siliconflow_free` 目录 | 两个固定 LLM 实例参与原有默认 / 模块链；`LLMRegistry.configure_chain()` 只切换顺序，不修改 adapter 模型或共享凭据。 |
| 动态来源流程编制 | `SourceWorkflowService._json_task()` 经 `LLMService.complete_structured_task()` 使用现有实例调用链；免费实例沿用 SDK structured 操作。交互与后台 caller 分别参与原并发准入，已纳入模型调用清单；不绕过工具审批或另建 Provider。 |
| BGE-M3 Embedding | 独立固定文本模型与 1024 维；可切换 Provider，模型、地址、凭据与图片能力不可改。相似度阈值、缓存和备用选择属于业务策略，不是模型配置。当前备选只用于构建服务时选择，不是请求失败后逐项切换的实例调用链。 |
| 工具示例与执行分离 | `complete_with_tools()` / `stream_complete_with_tools()` 使用 Qwen 的 `<tool_call>` / `<tool_response>` 提示词格式；说明文字后、代码围栏外的完整标记帧解析为操作，普通文字、JSON 和代码直接作为正文。 |
| 工具结果续接 | `sponsored_tools.tool_messages()` 保留工具名、调用 ID 和结果；结果后不再重复原始“先调用”指令，空画像作为有效已完成结果；JSON 对象/数组直接呈现字段，避免对内容二次转义。 |

`sponsored_tools.py` 封装签名文本 SDK 上的工具桥接，不宣称使用上游 HTTP 原生 function
calling。`parse_tool_calls(content, names)` 接受正文前缀之后、行首且位于代码围栏外的完整 `<tool_call>` 后缀，
每帧只能包含已提供工具的 `name` 和对象类型 `arguments`；重复键、未知工具及歧义字段
直接拒绝。语法错误最多纠正一次，仍须通过原注册表的参数校验与审批。无工具收尾时
也拒绝返回操作帧。说明前缀交回 AgentLoop 作为中间进展；普通 JSON、行内引用和代码块不解析为动作，也不再使用或解封 `reply` 字段。

`ToolStreamPrefix` 按行追踪代码围栏，只暂存可能的工具标记；此前正文、代码和 JSON 继续增量输出。`split_tool_content()` 使流式与终态解析共享相同的围栏边界。
`tool_messages()` 将实际结果编码在 `<tool_response>` 中并转义结果内的标记字符，保持
SDK 允许的 system/user/assistant 角色与末尾 user 约束。结果内容若为完整 JSON 对象/数组，
保留结构和原始字符串字段；普通文本、标量、重复键或不完整 JSON 保留原文。实际工具结果、
数据库内容及 CAS/审批参数校验均不改变。该改动不修改 Rust 签名任务、
凭据或配额。后续 [Agent 正文及执行记录检查](agent.md#agentloop) 处理旧协议泄漏和
明确点名工具却未调用的问题。A/B 证据、真实请求及尚存限制见
[Qwen 工具协议验收](../testing/2026-11-07-qwen-tool-protocol.md)。

`sponsored_errors.find_sponsored_error(error)` 沿 `__cause__` / `__context__` 找回有类型的
运行时错误，循环链安全结束，无对应原因时返回 `None`。普通实例 adapter 的错误翻译
不改变 SDK 原因；API 用该接口识别恢复和终止条件，避免通用包装使有限重试失效或变成
后台无限重试。不通过错误文本猜测类型。


## 评估输入字段（2026-11-06）

| 已实现能力 | 契约 |
| --- | --- |
| 批量评分提示 | 稀疏输入使用独立的静态规则，保留 13 类观看方式、批内系列归一、低分空理由、封面与负反馈判断、8 项时效校验。 |
| `build_batch_content_evaluation_prompt()` | 默认稀疏评估保留固定的 `mode=normal` 与 `mode=explore` 指令。混合批次的例外只写在对应候选上。 |
| sparse 评估元信息 | 保留原生回复/转发/书签数、缺少绝对日期时的原始时间标签、GitHub 有界语义元信息。静态提示说明同义计数不能相加、缺失不等于零、仓库推送不等于发布时间。 |
| 免费评估上下文保护 | `SponsoredRequestTooLargeError` 保留类型和 cause；Discovery 对多条候选有界拆分，未修改模型窗口、签名合同或正文。单条超限仍报错。 |
| 免费觉察上下文保护 | 觉察检查上游返回的超限类型及既有结构化输出约束。移除可选回看后按需拆批，使用原路由、预算和证据校验。 |

公开纯函数 `evaluation_wire.project_evaluation_source_metadata(source_platform, metadata)` 只返回白名单副本，当前支持 GitHub。canonical 校验拒绝未规范化扩展字段；返回值深拷贝嵌套许可证。row-wire-v1 保持旧列，对无法表示的新字段明确失败。常规批次沿用 v9 用户消息摘要，混合来源下的探索项有 v10 独立摘要校验。系统提示固定样本为 `tests/golden/evaluation/sparse-system-v9.txt`。

## 免费结构化输出约束（2026-11-06）

| 已实现能力 | 合同 |
| --- | --- |
| 觉察示例来源 | 示例source_event_ids为空，避免小模型复制并不存在的示例编号；实际允许的来源在user输入中提供。 |

公开API与调用约定：觉察prompt builder的公开签名不变。免费觉察的当前批次/回看/纠错输入由Soul调用者组织；推荐导演仅对免费路线请求扁平的有序引用列表。二者继续经过正常用量记录和输出验证。

`SponsoredRequestTooLargeError` 也可能表示输出配额超出签名限制。`CognitionCycle` 通过现有 `DEFAULT_SPONSORED_REGISTRY` 核对输出上限，避免在缩短输入无效时重复请求。


> 运行时并发由单一 `LLMConcurrencyGate` 管理：所有 provider 请求受总 gate（默认 3）约束，后台还受 `max(1, total-1)`（默认 2）约束。后台 admission 依据 canonical durable inventory 把工作分为 `refill.expression > refill.evaluation > refill.supply > maintenance`；有 refill waiter 时保证下一批新准入至少两个 refill 槽并可借满三个，库存为零时仅允许达到阈值的反馈偏好分析使用空闲后台名额，其他新 maintenance 仍会等待（**park 有 5 分钟上限** `MAINTENANCE_STARVATION_GRACE_SECONDS`：库存持续为零且补货始终不来时——所有 source 关闭、凭据失效或网络不通——到点强制放行并打 WARNING 指出补货可能失败。画像流水线归 `soul.*` = maintenance，无上限的 park 会让日常浏览静默停止更新画像，而 maintenance 本身不可能把池子补上；库存恢复非 EMPTY 时该豁免立即撤销并为下次重新武装）。对话、`api.sentiment`、用户主动发起的 `api.config_probe` 与「聊一聊」agent loop 两条车道（`agent.chat` 交互对话、`agent.task` 用户显式发起的后台任务）是交互流量——后台任务不是 daemon maintenance，不会被空库存的 refill 保留位 park；用户准备/重试自定义来源使用精确 `sources.web.workflow.interactive` caller，同为 interactive，避免空池时建源等待补池形成阻塞；后台流程修复仍使用 `sources.web.workflow` maintenance，不借用用户优先级；未知 caller 只告警一次并按 maintenance 处理。旧 `bypass_semaphore=True` 只绕过后台 gate，`PrioritySemaphore` 仍从 `llm.service` 兼容导出。

热重载不会替换 gate 对象，而是原地 `reconfigure()`：升容立即按优先级唤醒等待者；降容不撤销已进入 provider 的工作，并在 active 降到新容量以下前停止新准入。配置探测使用 `api.config_probe` 交互分类，只经过 total gate：即使 canonical inventory 为空，用户仍能测试并修复阻塞初始化的模型配置，但探测不会绕过总 provider 并发上限。

> 统一的多 LLM Provider 接口，支持为同一 Provider 类型建立多个独立端点实例，并通过全局或分模块的有序实例链完成故障切换、retry 和健康检查。

## 概述

`llm/` 包提供了一套抽象的 LLM 调用接口，上层模块（Soul Engine、Discovery Engine 等）通过 `LLMService` 或 `LLMRegistry` 发起调用，不需要关心底层用的是哪个模型。

核心设计：
- **Provider 抽象** — `LLMProvider` ABC 定义统一接口
- **Registry 管理** — 以实例 ID 注册端点；同一种 adapter 可出现多次，并按配置的任意长度实例链依次调用
- **Service 门面** — `LLMService` 封装 prompt 组装 + 调用 + 校验
- **统一异常** — 所有 provider 错误归一化为标准异常类型

## 已实现功能

| 任务 | 状态 | 说明 |
|------|------|------|
| 查询画像向量相似度 | 已实现 | `PreparedEmbedding` 固定分量快照和范数，供同一批次的多次比较使用，累加顺序与 `cosine_similarity` 一致。 |
| 向量分量核对 | 已实现 | 可以从预计算向量读取不可变分量，区分完全相同的表示与仅余弦接近的表示。 |
| 推荐向量入口审计 | 已实现 | `scripts/audit_sponsored_coverage.py` 记录发现兴趣匹配、异步候选排序、实时文案三处复用后的实际调用点。生成[调用清单](../testing/sponsored-task-inventory.json)后按模块核对，向量仍使用独立配置的 `EmbeddingService`。 |
| 分站取词输入 | 已实现 | `render_platform_query_json` 将独立搜索和标签请求的画像或数量对象写成键名有序的紧凑 JSON，保留每个字段、字符串和数组位置。 |
| 分站搜索词解析 | 已实现 | 只接受指定数组内已闭合的非空字符串。按需使用本次摘要将笼统分类细化为尚未返回的具体兴趣，保留探索词与短回复。标签先按平台规则规范化。 |
| 混合搜索回答的分类消歧 | 已实现 | 同时阅读查询的平铺与分层兴趣。多个大类各自有唯一候选时允许细化，只有一个大类夹在其他兴趣中时还须有分层依据。 |
| 认知偏好复用 | 已实现 | 旧版输入保留完整偏好块，只从画像快照删除可验证的重复列表。两份记录不一致时保留原字段。 |
| 搜索词生成 | 已实现 | 搜索、探索和多平台规划统一使用排序稳定的紧凑 JSON，保留完整历史词及偏好。搜索与探索的数量放在用户消息中，各次请求共享静态系统提示。输出结构只说明字段和类型，不预填可被照搬的示例词。 |
| B 站自动搜索词 | 已实现 | 已生成的词先去重再核对偏好。模型输入、词数和搜索额度保持不变。 |
| 灵感检索提示 | 已实现 | 灵感规划的用户区块采用稳定排序的紧凑 JSON，同一平台只发送一次相同的历史词，省略重复的平台名和已知的空列表。材料不足时只可使用同兴趣已有方向的具体例子，不能把提示里的专名当成证据。 |
| 已有搜索方向编号 | 已实现 | 运行时将长存储摘要替换为请求内的短编号。静态提示、关键词的引用格式及持久化编号保持原样。 |
| 损坏的批量 JSON | 已实现 | 评分、文案等逐项校验的任务先尝试完整解析，再按字符串和括号边界隔离坏项。保留前后完整记录，未结束的对象不补全。 |
| 批量评分故障回放 | 已实现 | 离线检查数组和编号映射的各个位置，核对每次补发范围与最终写回。 |
| 离线用量报告 | 已实现 | 基准命令标准输出只保留一份 JSON。回放期间打印的诊断信息转到标准错误，方便脚本直接读取。 |
| 整组输入与模拟回复 | 已实现 | 统计逐次请求和原始回复，覆盖解析失败、截断、重试与向量输入。分词器仍为可选。 |
| 连续推荐用量回放 | 已实现 | 每组从候选入队到首页与换批，统计原始输入和逆序模拟回复。日期范围、避雷、分数及文案归属单独检查。 |
| 批量重试队列 | 已实现 | 发现评分、补分类和推荐文案按层调度更小的子批。每个队列独立限制请求次数和深度，调用方决定哪些失败可以拆批。 |
| 补评预算预览 | 已实现 | 各发现评分任务独立查询还能否补缺或拆半。预览不会占用配额，也不会调整排队顺序。 |
| 结构化生成的失败分流 | 已实现 | 画像、觉察与实时文案遇到不可用路由、认证、限流、预算或明确的免费组件策略拒绝时停止即时重发。请求过长和格式错误仍按各任务规则恢复。 |
| 结构化标量校验 | 已实现 | 认知和评分共用有限数值校验，自动排除布尔值、无穷值和数值溢出。可选文本和依据列表不再接纳嵌套结构。 |
| 批量返回值逐项解析 | 已实现 | 数组与逐行 JSON 可选保留异常行的空位。评分映射按编号保留完整成员，忽略重复键。说明文字后的截断回复仍从外层数组或对象恢复，避开内嵌的示例。通用截断恢复按需构造前缀。多组数组及指定的同级对象分别恢复完整条目，不把缺失的尾部解释成空组。可同时返回恢复状态和丢弃计数。 |
| 推荐语字段校验 | 已实现 | 推荐和存储共用完整响应检测，区分被转成字符串的模型回答和普通代码示例。 |
| 逐条关联兴趣 | 已实现 | 实时推荐仅在同批兴趣排序不同时给候选附加各自的关联兴趣，避免混用其它候选的兴趣和事实。 |
| 推荐文案输入 | 已实现 | 单条和批量文案的画像层使用排序稳定的紧凑 JSON，沿用各层字段与边界。混合平台批次按条指定平台。 |
| 文案短编号 | 已实现 | 批量文案的 `bvid` 为调用方分配的短字符串，原样返回。系统消息、候选正文、平台、时钟及三项输出字段保持不变。 |
| 文案事实约束 | 已实现 | 单条与批量共用事实、语气和避雷要求。批量逐条只请求 ID、主题和文案，数字与限制条件应出现在展示文案中。只有标题或重复标题时只谈标题线索。 |
| 画像重建输入 | 已实现 | 一般画像请求采用有界认知窗口与分时段历史，创作者库存和旧初始化草稿不进入偏好块。免费画像继续按本次标题下标校验，不更换模型或输出协议。 |
| 免费画像输入 | 已实现 | 每条来源的编号和标题同行，保留重复条目。自述模式另含明确确认和原话数组，继续使用原有两份静态指令。 |
| 常规画像输入格式 | 已实现 | 偏好用有序紧凑 JSON，觉察和洞察每条一行，历史保留换行并移除缩进。免费来源核对格式独立。 |
| 兴趣时间精度 | 已实现 | 普通画像和 `compact-v1` 带疑惑觉察对无同秒冲突的本地兴趣时间省略六位小数秒。现有偏好、事件、回看和引用编号保持各自的输入约定。 |
| 偏好分析输入格式 | 已实现 | 两种视图的已有偏好用排序稳定的紧凑 JSON，觉察、洞察和事件一条一行。按实际发送长度计划分批。 |
| 事件回放校验 | 已实现 | 偏好消息和标准觉察消息分别核对固定输入的字节摘要及完整事件列表。偏好事件还核对每条一行，缺少事件时间时保留时间来源标记。 |
| 空库存时的反馈分析 | 已实现 | 补货等待者优先。统一兴趣线达到反馈阈值后，偏好分析可以使用一个空闲后台名额，仍计入后台请求次数、每日预算和总并发。 |
| 已报告的重试用量 | 已实现 | OpenAI 兼容非流式请求在替换或放弃响应前按调用来源独立记账。只传模型、供应商与 token 计数。并发任务和回退链各自归属，最终成功响应仍由服务记录一次。 |
| 价格目录 / 每日预算 / 峰谷 / 同模型选价（issue #353） | ✅ | 16 providers / 2,007 models 的 bundled catalog（provider + model 作用域、峰谷窗口、长上下文档位、置信度、USD/CNY）；直连 DeepSeek V4 Pro 使用官方峰谷价；`openbiliclaw price --sync` 原子刷新 data 目录快照；`scheduler.daily_budget_cny` 用本地日历日 + 共享 SQLite 预留做 per-call 准入，`llm.cost_multiplier` 校准；`peak_policy off/defer/prefer` 只暂停后台维护；`llm.cost_aware_routing` 仅重排相同 model 的实例。恶意/损坏 catalog 降级为空目录 + 静态价目表，不阻断启动。 |
| 免费凭据与独立向量 | 已实现 | IPC授权失败写入无凭据状态供设置/消息中心读取；本地Ollama向量不经过Rust免费凭据，云端仍默认BGE-M3。 |
| 免费输出证据边界 | 已实现 | 被动画像限定来源支持的信息偏好；日期只纠错一次且继续严格验证；觉察拒绝批次外引用并从源事件确定日期，详见[补测](../testing/2026-11-05-sponsored-followup.md) |
| 免费请求并发隔离 | 已实现 | SponsoredProviderPool：1个交互与2个后台子进程，共用签名策略/额度账本；关闭流释放工作进程 |
| 免费服务故障恢复 | 已实现 | 交互首段30秒预算分给候选模型；瞬时错误同模型最多重试一次，已有输出不重放；共享凭据/策略/额度失败不做免费互备 |
| 免费工作池真实并发验收 | 支持有界并发，稳定性有限 | 单池1前台＋2后台/向量，真实峰值3；两应用进程共用账本达6。6/12项提交会排队，首段超时与长向量等待保留，见[并发实测](../testing/2026-11-05-sponsored-concurrency.md)。 |
| 免费双模型方案（SDK已发布，主程序待发布） | 主要链路实测通过，稳定性未全过 | 8B/4B 可选、Agent 真 SSE、通用操作有界思考、免费互备、文本 BGE-M3；覆盖统一 LLM/评测/向量入口。默认无付费回退、无图片向量；可选图片理解走4B。后台长批次/切换等待及内容质量限制见[系统验收](../testing/2026-11-04-sponsored-system-acceptance.md)，入口设计见[用户流程](../plans/2026-11-04-sponsored-user-flow.md) |
| 授权模型签名实测配置（2026-10-28） | 已实现，非默认配置 | `granted_test_registry()` 将 Qwen3-8B / Qwen3.5-4B 和 BGE-M3 绑定到临时签名策略；BGE仅文本，8B不开放视觉；不允许请求覆盖模型。真实结果见[验收](../testing/2026-10-28-sponsored-granted-models.md) |
| 本地 Ollama GPU → CPU 自动回退 | ✅ | 正式向量请求与诊断共享 endpoint/model 模式；CPU 实际返回有效向量后才确认恢复。 |
| 2.1 Provider 实现 | ✅ | OpenAI / Claude / Gemini / DeepSeek / Ollama / OpenRouter / OrcaRouter / Requesty / API Route / Cheaper Inference / OpenCode Go / OpenAI-compatible，带 retry + 超时 |
| OpenAI SDK 首次资源加载 | ✅ | Chat Completions / Responses 的惰性资源属性在工作线程解析，避免首次就绪探测同步导入 SDK 时阻塞封面、推荐及其它 HTTP 请求；实际异步请求与流仍运行在原事件循环。 |
| 首次加载期间取消 | 已验证 | 两条接口均在资源解析期间取消。工作线程返回后，不会再迟发模型请求。另以已加载 SDK 的 CLI 回环用例检查发送后取消。 |
| MiniMax-M4 | ✅ | Discovery on direct MiniMax endpoints, adaptive effort validation and reasoning replay for tool calls |
| MiniMax-M3.1-Flash 预设 | ✅ | CLI 与 `--llm-preset minimax` 默认 Flash；直连与 OpenRouter 模型发现优先当前文本模型、隐藏历史别名；Flash 自适应推理校验、`reasoning_content` 回放、$0.15 / $0.60（缓存 0.10）计价 |
| Responses JSON 输入契约（issue #265） | ✅ | 拆分 system 后检查 `input`，缺少 JSON 标记时追加最小 user 指令，避免偏好分析 HTTP 400。 |
| v0.3.x OrcaRouter Provider 支持 | ✅ | 新增 `OrcaRouterProvider`（OpenAI 兼容协议）：一个 Key 跑 150+ 模型，默认 `openai/gpt-4o`，默认端点 `https://api.orcarouter.ai/v1`；沿用统一超时 / 重试 / 错误归一化 / JSON mode 与 per-call model 覆盖。网关把 `reasoning_effort` 与嵌套 `reasoning` 对象都原样转发给上游路由，非推理模型会以 HTTP 400 拒绝（已对 `openai/gpt-4o` 实测），因此适配器**不发送任何推理参数**，推理模型使用自身默认档位 |
| v0.3.x Requesty Provider 支持 | ✅ | 新增 `RequestyProvider`（OpenAI 兼容协议）：一个 Key 跑多家模型，默认 `openai/gpt-4o-mini`，默认端点 `https://router.requesty.ai/v1`（欧盟区可改 `https://router.eu.requesty.ai/v1`）；沿用统一超时 / 重试 / 错误归一化 / JSON mode 与 per-call model 覆盖；适配器不发送任何推理参数；`list_models()` 先列出 `GET /models/managed` 的托管策略（失败时只记 WARNING），再合并 `GET /models` 目录。不参与自动排序，只有用户显式配置实例或调用链时才会使用 |
| API Route Provider 支持 | ✅ | `ApiRouteProvider` 使用 OpenAI 兼容协议，默认模型 `gpt-5.5`，默认端点 `https://global.api-route.com/v1`；沿用统一超时、重试、错误归一化、JSON mode、模型发现与 per-call model 覆盖。多模型网关不发送 `reasoning_effort`；embedding 需另配。仅在显式配置 API Key 和调用链时使用。 |
| Cheaper Inference Provider 支持 | ✅ | `CheaperInferenceProvider` 使用 OpenAI 兼容协议，默认模型 `gpt-5.4-mini`，默认端点 `https://api.cheaperinference.com/v1`，模型名不带厂商前缀；沿用统一超时、重试、错误归一化、JSON mode、模型发现与 per-call model 覆盖。多模型网关不发送 `reasoning_effort`；`list_models()` 丢弃 `type` 不是 `text` 的图像 / 视频模型；embedding 需另配。仅在显式配置 API Key 和调用链时使用。 |
| OpenCode Go Provider 支持（issue #366） | ✅ | `OpenCodeGoProvider` 在 OpenAI 兼容客户端上补 Go 强制的两条协议外要求：稳定 `x-opencode-session`（由 endpoint + model 确定性派生，重启不变，作为上游路由 / prompt cache 的会话身份）与自有 `User-Agent`（`OpenBiliClaw/<version>`，不用 SDK 默认值）；缺 session 头时 Go 直接 HTTP 400。默认端点 `https://opencode.ai/inference/go/openai/v1`、默认模型 `kimi-k3`，`base_url` 仍可覆盖。不发送 `reasoning_effort`（同一端点同时路由推理 / 非推理模型）；`supports_embedding=False`（Go 的 decision / embedding 端点不需要该头，向量化走独立 `[llm.embedding]`）；模型发现不接线——`/inference/go/v1/models` 不在 OpenAI base_url 下，`list_models()` 直接给出 console 链接。 |
| 限流重试 | ✅ | `LLMRegistry` 按实例记录冷却截止时间、连续次数和 `LLMRateLimitError.retry_after_backoff`，不保存请求或异常原文。成功会清除该实例的状态。`is_llm_rate_limit_error(exc, retryable_only=True)` 会检查包装后的原始异常，排除已耗尽的配额、余额和本地预算，以及传输层已等待过的本地限流。默认调用仍识别全部限流，供其他批量任务暂停派发。 |
| 2.2 Provider Registry | ✅ | 多端点实例注册 + 全局 / 模块有序链 + 实例级 cooldown + health check |
| v0.3.x 原生 function calling（M1） | ✅ | `OpenAIProvider.complete_with_tools()` 走 OpenAI `tools=[{"type":"function",...}]` 原生 FC，支持单次响应多个 `tool_calls` 并行解析；`api_flavor="responses"` 实例与 Ollama 显式标 `supports_tool_calling=False`，由 service 层 prompt 模拟兜底；DeepSeek 继承原生 FC 并保留 thinking max_tokens 下限；`LLMRegistry.complete_with_tools*()` 复用 fallback 链 cooldown / 限流语义，链内跳过无 FC 能力的实例 |
| token 级流式（issue #83） | ✅ | `LLMProvider.stream_complete()` / `stream_complete_with_tools()` 产出 `LLMStreamChunk`（`delta` 增量 + 终止块聚合 `LLMResponse`）；基类默认实现 = 调 `complete()` / `complete_with_tools()` 后一次性吐全文，所有现存 provider 零改动兼容。真流式只在 `OpenAIProvider`（chat-completions flavor，`stream=True` + `stream_options.include_usage`，tool_calls 增量静默聚合到终止块）实现，DeepSeek / Ollama / OpenRouter / OrcaRouter / Requesty / ApiRoute / openai_compatible 子类自动继承；responses flavor 与 `json_mode` 保持一次性回退（结构化调用依赖格式拒绝重试梯），Claude / Gemini / CodexChatGPT 走基类回退。`LLMRegistry.stream_*()` 镜像 six 个非流式入口（fallback 链 / 显式链 / 精确路由 × 普通 / FC），流式专属语义：**只在首个 delta 之前允许 fallback**，已吐字后失败直接上抛避免重复文本。`LLMStreamChunk` 现在携带实际 `provider/model/instance_id`（fallback 链与精确路由都 stamp），提前关闭的流按实际路由结算，不再依赖配置链猜测；`LLMService.stream_complete_with_core_memory()` / `stream_socratic_dialogue()` / `stream_complete_with_native_tools()` 复用同一套路由 / provider slot / 记账；prompt 模拟工具路由保持一次性（回复是否为 tool_call JSON 要等全文才知道） |
| 2.3 Prompt 管理与 Service | ✅ | Prompt 构建器 + LLMService 门面 |
| OpenAI-compatible 成功兼容参数复用 | ✅ | 通用兼容端点初次用标准参数。明确要求关闭推理但上限用完且只有推理时，优先保留 JSON 并关闭思考。其他空正文仍先尝试移除格式。只有成功的回退才在实例内记忆（JSON 模式须为 object/list）。按模型、effort、是否显式传 effort、JSON 模式隔离，最多 32 组，不落盘。实例重建即清空。默认链、模型、token 上限、429 冷却和准入不变。 |
| Agent 聊天按需深度 | ✅ | `build_socratic_dialogue_prompt(..., socratic=False)` 让简单问题简答、复杂任务充分展开，新旧入口共享对话收敛规则，角色与语气不能要求无限追问；不新增分类调用，不覆盖实例 reasoning 或压低输出预算。默认 `True` 仅在用户主动探索时使用苏格拉底风格 |
| 画像整理裁决 prompt | ✅ | `build_profile_consolidation_prompt()` 保持静态 system + 确定性 user JSON；likes 从“仅严格同义”调整为“是否重复占用同一推荐意图”，允许合并“搞笑 / 娱乐搞笑”这类无新增选择价值的同粒度标签，同时明确保留“篮球 / NBA”“AI技术 / AI视频技术”等会改变召回范围的父子兴趣。每个簇携带 `known_distinct_pairs`，模型不得重判或合并用户回滚 / 当前策略已确认分开的 pair；代码侧仍作相同约束的强校验。dislikes 继续只合并近乎同义项并严禁向上泛化 |
| 画像单项判断 | ✅ | 深层写入门控和角色更新只接收一个完整、无重复字段的对象，禁止截断补全。画像与当前状态用键排序的紧凑 JSON，台账按连续重复次数合并摘要，角色证据逐条分行。 |
| 洞察输入与回答格式 | ✅ | 只给字段结构和空结果，移除可以直接照抄的判断和证据。 `legacy` 和 `compact-v1` 各自保留原有字段，稳定画像和偏好在前，已有假设及本批觉察逐行写入。见[回放](../testing/2026-12-27-token-quality.md#洞察输入与公共前缀)。 |
| 多平台取词输入回放 | 已实现 | `--platform-queries` 以同一组 60 个虚构兴趣，测试独立生成 1 个和 4 个词的输入长度、画像摘要和最终搜索词。 |
| 分站搜索效果回放 | 已实现 | `--search-quality` 以 7 种固定回复覆盖 6 路自动取词。记录请求规模、最终搜索词顺序、不同兴趣数、避雷冲突与新方向数。 |
| 候选向量输入回放 | 已实现 | `--content-embeddings` 在三种初始缓存上跟踪两次预热与只读选卡。以虚构线索校验每张卡的向量，不连接模型。 |
| 检索词格式占位 | 已实现 | 搜索、独立取词和合并取词共用同一检查，分配名额前跳过仅含省略号的词条。 |
| 觉察与疑惑的输入格式 | ✅ | 仅 `compact-v1` 的带疑惑觉察使用紧凑的画像及偏好段。动态记录一行一条，保留已有顺序、时间与撤销标记。 |
| 觉察引用中的发言人 | 已实现 | `compact-v1` 带疑惑觉察对本批与只读回看统一移除明确归属助手的本轮回答。保留用户原话和问题。普通觉察和 `legacy` 渲染不变。 |
| 对话预览 | 已实现 | 两种偏好输入及带疑惑的紧凑觉察只去掉与原话开头完全相同的聊天预览。普通觉察和旧版觉察保持原样。 |
| 只读历史的输入格式 | ✅ | `render_awareness_lookback` 先应用行为时间与撤销规则，去掉历史事件编号。`compact-v1` 按本轮事件的同一视图逐行渲染。 |
| Phase 2 provider-independent cognition views | ✅ | Preference、plain Awareness、Awareness-with-confusions 与 Insight builder 都有显式 `input_view="legacy"|"compact-v1"` seam；compact 使用 `CognitionEventViewV1` 与 `CognitionProfileViewV1` 删除 transport/storage 重复字段并按 stable soul → stable preference → volatile cognition → current batch 排序，system message、输出 schema、reasoning 和 token ceiling 不变。生产 rollout 逐 task 控制：只默认开启已通过 SenseTime 门的 `soul.awareness_confusions`，plain `soul.awareness` 固定 legacy，Preference/Insight 默认 legacy。该投影不依赖 tokenizer、模型或 provider cache。 |
| 对话洞察与结算清单 | ✅ | `build_dialogue_insight_prompt(..., active_list=None, anchor=None)` 保持静态 system。普通聊天带齐可结算对象。各结构段使用稳定排序的紧凑 JSON，固定指令仅给出空字段结构和证据规则。绑定话题的回合只追加当前锚和判定规则，清单为空。 |
| v0.3.182+ 对话结算在线内所有权 | ✅ | API runtime 的 `SocraticDialogue(mode=queued)` 在唯一 `DialogueSettlementQueue` worker 内 await 回复后的完整 `learn_from_dialogue`，普通 chat settles 与锚 relation 在同一 worker 直接 apply；不 detached、不进 task registry，也不为整项套 300 秒队列 timeout，provider 自身有限 timeout 与 total gate 不变。探针对话的 sentiment classifier 也只在 `probe.reply.apply` job 内调用一次；弱正向只把 typed `ExplorationIntent` 交回 dispatcher，真实 exploration 写入在 permit 外沿用既有路径。CLI/OpenClaw 两处 `legacy_direct` 继续既有 detached learning，不进入此所有权域。 |
| v0.3.164+ OpenAI-compatible JSON-object 合约 | ✅ | `LLMService.complete_structured_task()` 与 `complete_multimodal_structured_task()` 共享最小兼容层：已有大写 `JSON` 仅归一为小写 `json`；完全没有该 token 时只追加 `json`。这满足部分 OpenAI-compatible 端点对 `response_format=json_object` 的字面消息约束，不改变业务规则、画像、阈值、user 内容或 core-memory 排序；非结构化 `complete_with_core_memory()` 完全不改写 prompt。 |
| v0.3.233+ Codex JSON-object 输入标记（#334） | ✅ | `CodexChatGPTProvider._build_request_body()` 在 `json_mode=True` 且 `input` items 里没有任何大小写不敏感 `json` token 时，于末尾追加一条 `Return valid json.` user 指令。Codex `/responses` 只按 `input`（不含 `instructions`）校验 `text.format=json_object`，缺失时返回 HTTP 200 + SSE error，偏好分析这类「JSON 规则写在 system」的结构化任务因此整块失败。追加点在最尾部，system/instructions 与既有 items 的缓存前缀保持字节一致；已有 JSON 输入和非 `json_mode` 调用不受影响。 |
| v0.3.185+ 401 终态化与归属可见 | ✅ | `llm.base.LLMAuthError` 携带 `provider_name` / `endpoint`；OpenAI 系（openai / deepseek / ollama / openrouter / openai_compatible）、Claude、Gemini 的 `_map_error()` 在 401 时统一抛出它并记 WARNING（含 base_url + 上游 body 摘要），三家 `_is_retryable()` 一致视其为终态、**零重试**（此前 401 被当作可重试的通用 `LLMProviderError`，每分片白跑 3 次，在 provider 后台留下大量被拒请求）。`describe_llm_failure()` 的鉴权文案改为指名「{provider}（{host}）拒绝了当前 API key」并提示临时 token 过期这一成因；host 经 `urlsplit().hostname` 提取，base_url 内联凭据不外泄。裸子串 `"401"` 判定收紧为 `_LLM_AUTH_STATUS_RE` 限定形式（`HTTP 401` / `Error code: 401` / `"code":401` / `status_code=401`，排除 4010/4011），避免 request id 或 402 余额不足回包里的 `401` 让 auth 桶盖掉 rate-limited 桶 |
| OpenAI-compatible 非瞬态 4xx 快速失败 | ✅ | OpenAI 系把 400/403/404/405/422 映射为 provider 内部不可重试请求错误，仍保留原 HTTP 状态与响应体供 registry fallback 和用户诊断，但不再对同一个错误请求立即重发三次；`404 model route not found` 因而在一次请求后快速暴露，等待用户改模型名或路由。401 继续使用带 provider/endpoint 的专用鉴权错误，402/429 继续走 backoff；HTTP 5xx、timeout 与传输错误仍保留有界重试。`response_format` 400 的既有 json_schema 兼容重试发生在 flavor 层，不受 provider 传输重试终态化影响。 |
| Claude 非瞬态 4xx 终态化（2026-11-23） | ✅ | Claude 适配器此前只把 401 终态化，其余 4xx 仍按通用错误重试三次。现把 OpenAI 系私有的 `_NonRetryableRequestError` 提升为共享的 `llm.base.LLMInvalidRequestError`：Claude 的 400/403/404/413/422 等映射到它并**零重试**，错误文案保留原 HTTP 状态与响应体；408/409/429 保持可重试，5xx / timeout / 传输错误仍有界重试。采样参数降级重试发生在 `_create_message()` 内、`_map_error()` 之前，因此 `temperature` 类 400 仍会先剥参数重试一次，不会被终态化吞掉 |
| 模型缺失提示归属 | ✅ | 未知/远程模型缺失默认提示检查服务端模型、API 地址和权限；仅异常链明确指出 Ollama 模型缺失时提示在服务所在机器拉取，不再默认归因本地 Ollama或断言所有模型缺失均为 HTTP 404 |
| v0.3.162+ LLM 失败可操作说明 | ✅ | `llm.base.describe_llm_failure()` 沿异常 cause/context 链翻译上层错误；新增 authentication / unauthorized / unauthenticated / invalid API key / api key not valid 与限定形式 401 鉴权桶，并将 insufficient quota / quota / exhausted / 429 归入「额度用尽或被限流」桶，API 与 CLI 继续消费同一函数，不新增 init reason code |
| v0.3.164 LLM 失败安全边界 | ✅ | `describe_llm_failure()` 识别 moderation、鉴权、额度/限流、provider/service 超时与空响应；`safe_llm_failure_message()` 为 API / CLI / OpenClaw 的公共边界提供固定安全兜底，未知异常不回传上游文本 |
| 异常报警钩子（未发布） | ✅ | `LLMRegistry` 的 fallback 链与精确路由在每个 provider 失败点调用 `record_diagnostics_alert()`：429 → `rate_limited`、鉴权 → `auth_failed`、超时 → `timeout`、空/坏响应 → `bad_response`、其它 provider 异常 → `provider_error`，全部实例失败追加 error 级 `all_providers_failed`；告警进入进程内环形缓冲并由 `/api/diagnostics/alerts` 与 runtime-stream `diagnostics.alert` 事件暴露（见 [api 模块](api.md)），记录本身永不抛错、不影响 fallback 行为 |
| v0.3.160+ Discovery 统一评估契约 | ✅ | 单条与 batch 内容评估 prompt 仅允许 `explore` 保留主题距离例外；`search` / `trending` / `hot` / `feed` / `related_chain` / `channel` / `creator` 及所有平台不得获得基础分、自动加分、较低门槛或事后画像关联，明显不匹配内容允许低于 admission 门槛 |
| 混合来源的探索标记 | ✅ | 原策略为 `explore` 的候选在混合队列也能按探索标准评分，不额外加分，不影响同批普通项。 |
| 时间中性相关性 + 语义时效分型 | ✅ | `content_evaluation_clock()` 同时生成精确 UTC 评估时间和独立小时缓存桶；单条 / batch prompt 只把精确值放在 user message 的 `<evaluation_context>.evaluated_at`。`score` 不因内容新旧或缺时间变化，模型另行输出 `breaking/current/versioned/evergreen/historical/unknown`、置信度和简短理由；缺失或非法三元组整体降级为 `unknown/0/''`，不会废弃有效 relevance。system prompt 仍是模块级静态常量，推荐池补分类复用相同契约，eval cache namespace 升至 v4 隔离旧评分语义。 |
| 4.5 核心记忆加载 | ✅ | 统一 core memory 注入入口，覆盖 Soul 全链路 |
| 多平台补词输入 | ✅ | 固定的供给表说明各平台的检索语言和内容形式，不提供可照抄的示例词。相同平台内只发送一次完全相同的历史词，保留首次出现顺序与所有不同写法。 |
| v0.3.149+ 关键词合并 prompt 探索 block | ✅ | `build_merged_keywords_prompt()` 支持可选 `explore_domains_block`，只在 runtime 判断 B 站 explore refresh 到期 / 即将到期且有补货空间时追加；system prompt 明确这些 query 是探索性 B 站搜索方向，不应把常规兴趣关键词换皮成 explore。`parse_merged_keywords_with_presence_and_explore_domains()` 在保留平台关键词 decline / omission 语义的同时清洗 `explore_domains` |
| v0.3.147+ Prompt layer cache | ✅ | `profile_prompt_layers()` 把结构化画像拆为 `profile_core` / `profile_life_context` / `profile_interests` / `profile_style_context` / `profile_recent_context`，从稳定到易变排序；`PromptLayerRenderCache` 按层 digest 复用已渲染 JSON prompt block，供 discovery eval、推荐分类 / 文案 / delight 和统一关键词 planner 共享，画像核心不变时 provider 看到的前缀保持 byte-stable |
| v0.3.144+ 缓存前缀保护 | ✅ | `LLMService.complete_with_core_memory()` / `complete_structured_task()` / `complete_multimodal_structured_task()` 支持 `inject_core_memory=False`，供候选 eval、推荐分类 / delight、跨平台关键词生成、awareness / insight / speculation / profile build、初始化偏好分析这类已自带完整结构化上下文的路径跳过重复 memory 注入；`build_soul_profile_prompt()` 也保持静态 system，并把 tone / preference / awareness / insight 放在巨大 history 前，稳定 provider prompt-cache 前缀 |
| 时间与存量契约（2026-10-27） | ✅ | 偏好 / 觉察 prompt 追加静态规则：没有 `metadata.timestamp` 的行时间未知（`time_quality="ingest"`），不得写「同一天 / 连续 / 快速切换」；`metadata.snapshot=true` 是账号导入存量，不能推断频率、活跃度、社交性或外向。灵魂画像 prompt 追加 12b / 12c：EI 只能由用户自己的表达支撑（关注数 / 收藏数 / 平台数量 / 自建工具链都是库存与配置），维度 strength 落在 0.50~0.58 视为证据不足。insight prompt 追加规则 7：MBTI 类型不得当 evidence。四条 system 仍为模块级静态常量，缓存前缀不变 |
| v0.3.150+ DeepSeek thinking 显式关闭 | ✅ | `DeepSeekProvider.complete(..., reasoning_effort="")` 会向 DeepSeek 请求体写入 `thinking={"type":"disabled"}`。DeepSeek v4 默认开启 thinking，单纯省略字段并不会关闭 reasoning；配置页 LLM 探测和短结构化任务因此能真正避免 thinking 先耗尽输出预算后返回空 `content` |
| 统一 reasoning effort 默认与映射 | ✅ | 支持原生档位的 provider 默认统一为 `medium`：OpenAI 官方 GPT-5/o-series 分别写入 Chat `reasoning_effort` 或 Responses `reasoning.effort`；Claude 4.6+ 写入 `output_config.effort`；Gemini 3 写入 `thinking_level`，Gemini 2.5 按当前输出上限用 50% thinking budget 近似中档；DeepSeek 将 portable `medium` 按官方规则归一为 native `high`；OpenRouter 用 `reasoning.effort` 跨厂商映射。OrcaRouter 网关把推理参数原样转发给上游路由、非推理模型以 HTTP 400 拒绝，因此**不发送** `reasoning_effort` / `reasoning`（推理模型用自身默认档位）。泛 OpenAI-compatible 无法可靠推断能力：空值不发送，只有新版实例中用户明确填写的非空值才按 OpenAI 字段透传；Ollama 不发送伪参数 |
| Claude 5.5 采样参数门控（issue #355） | ✅ | 5.5 世代（`claude-haiku/sonnet/opus-5-5`）明确拒收 `temperature`，而此前 `complete()` 与 `_request_with_retry()` 各自重建请求体、两处都无条件带上，导致设置页测试实例、对话、发现与推荐解释在新模型上固定 HTTP 400。新增 `_supports_sampling()` 能力表与 `_build_request_kwargs()` 单一请求体构造；能力表未覆盖的新模型首次被该 400 拒绝后，自动剥掉采样参数重试一次并记住该模型，后续调用直接跳过。`top_p` / `top_k` 本就不发送 |
| 渠道 caller 默认跟随模型 effort | ✅ | `LLMService` 将 `discovery.*` / `recommendation.*` / `sources.*` / `yt_search.*` / `runtime.bilibili_extension_search.*` 以及三类轻量 eval caller 的未指定 effort 解析为 `None`，即跟随各实例配置的 `reasoning_effort`（可手动设为 `low` / `medium` / `high` 或留空跟随模型）；显式 caller 参数始终优先。这样既避免强制空值导致部分 reasoning-first OpenAI-compatible 模型返回 `code 1210`，也让用户能按模型能力自行选择 effort。Soul / 画像与长场景继续使用 provider 的 `medium`（或用户配置值） |
| v0.3.150+ reasoning-only 诊断与兼容端点自愈 | ✅ | OpenAI-compatible / DeepSeek / OpenRouter / Ollama native 返回 HTTP 200 且含 `reasoning_content` / `reasoning` / `thinking`、但最终 `content` 为空时，错误会明确提示 `returned reasoning but no final content` 并带 `finish_reason`，避免和完全空响应混淆。泛 OpenAI-compatible 首请求仍保持标准兼容：空 effort 不发送非标准字段；调用方明确传 `reasoning_effort=""` 时，若只收到推理且触及输出上限，先尝试显式关闭思考并保留格式。未触及上限时仍先移除 `response_format`，再次只收到推理才尝试关闭思考。Responses flavor（`api_flavor="responses"`）同样输出该标识：`output` 含 `type="reasoning"` 条目但无最终 message 时抛出同一 `returned reasoning but no final content (finish_reason=...)` 形态，`status="incomplete"` + `incomplete_details.reason="max_output_tokens"` 映射为 `finish_reason=length`，其余终态映射为自身状态名——`is_reasoning_budget_exhausted()` 与评估批减半自愈因此对 responses 实例同样生效；无 reasoning 条目的空响应仍报 `returned empty content` |
| 输出上限处的完整代码块 | 已实现 | Chat Completions 与 Responses 的非流式 JSON 请求在达到输出上限时识别单个闭合的 Markdown 代码块。只对通过完整 JSON 校验的正文省去加倍重发，保留原始响应与用量。 |
| 推理预算下限与评估分批自愈（未发布） | ✅ | 结构化调用统一以 `MIN_STRUCTURED_MAX_TOKENS=4096` 兜底 `max_tokens`（`complete_structured_task()` 与 `complete_multimodal_structured_task()`；上限语义，正常答完不产生额外成本，只在模型把预算全花在 thinking 时生效），`api.sentiment` 16→512；`llm.base.is_reasoning_budget_exhausted()` 沿 cause/context 链识别 `returned reasoning but no final content` + `finish_reason=length`，discovery `_evaluate_batch`、recommendation `_classify_batch_with_split_retry` / `_precompute_batch_with_split_retry` 在该签名下把批减半递归重试（深度 3、额外请求 6，直到 JSON 放得下），限流 / 鉴权 / 超时 / 传输错误仍原样上抛；`soul.posture_gate` 与 `soul.preference_analyzer` 改用同一 helper，行为不变。`recommendation.evaluate_batch` 8192→16384、统一关键词 planner 合并生成下限 4096→8192 |
| finish_reason=length 预算放大重试（未发布） | ✅ | 当输出上限信号与正文均表明回复可能不完整时，`OpenAIProvider.complete()` 的两条路径都会放大预算重试：chat-completions 路径（含 DeepSeek / OpenRouter / OrcaRouter / Requesty / API Route / Cheaper Inference / 泛 openai_compatible 子类）识别 `finish_reason=length`（或 `max_tokens`），Responses 路径（`api_flavor="responses"`）识别 `status="incomplete"` + `incomplete_details.reason="max_output_tokens"`。reasoning-only 空 `content`（走完既有「去 response_format / text.format」「显式禁 thinking」重试后仍为空且截断）或 json_mode 下 JSON 被截断但有正文，都会以翻倍预算（chat 写 `max_tokens`、Responses 写 `max_output_tokens`，均封顶 `_LENGTH_RETRY_MAX_TOKENS_CAP=32768`，已达上限则不重试直接按原错误失败）重发一次，其余请求参数原样保留；共享同一 `_retry_with_larger_budget()` helper。`complete_with_tools()`（chat 原生函数调用）复用同一 helper：空 `content` 且无 `tool_calls` 且 length 截断时翻倍重试一次，tools / tool_choice 载荷原样保留，携带 tool_calls 的响应永不进入重试；responses-flavor 无原生 FC，其 prompt 模拟工具调用走 `complete()` 已被同一机制覆盖。修复 reasoning 模型把统一关键词 planner 合并生成等路由的 token 预算全部耗在 thinking 上导致持续回退的问题（生产日志 `keyword planner merged generation failed` 21+ 次）；重试仍失败时抛出与此前一致的 reasoning-budget / empty-content 错误，下游回退行为不变 |
| v0.3.117+ reasoning-first 探活 | ✅ | `LLMProvider.health_check()` 与配置页 LLM 测试探针统一使用 `max_tokens=4096`，避免 SenseNova 等 OpenAI-compatible reasoning-first 模型先产出 `message.reasoning`、尚未到 `message.content` 就被截断，从而误报空响应；通用 health check 同时显式传 `reasoning_effort=""`，所以 DeepSeek 不会让一次连通性探针继承 `medium/high/max`、扩成 16K/32K thinking 请求后在 init 门禁内假超时 |
| LLM Provider 实例路由 v2 | ✅ | `[llm.instances.<id>]` 把 adapter 类型与渠道端点解耦，同类型可配置多个 Base URL / token / model；`default_chain` 是任意长度全局故障切换链，`[llm.routes.<module>]` 默认继承，也可拥有自己的有序链。模块自定义链耗尽后不会越界 spill 到全局链；路由引用了未注册 / 已停用实例时按 bucket 打 WARNING（含实例 ID 与修复提示，issue #213：此前只是 INFO 级，用户看不到「聊聊口味」永久卡死的真实原因） |
| 实例模型发现与可编辑选择 | ✅ | PC Web、插件与 setup 把当前未保存实例交给 `POST /api/config/discover-models`，后端精确调用该端点的 OpenAI-compatible `GET /models`，不保存配置；模型和 Effort 都是可手填的 combobox，发现失败保留原输入。该草稿端点在 active registry 无法构建的 degraded 恢复态仍精确放行，不会被旧配置造成的 503 阻断。协议只标准化模型列表，没有 effort capability 枚举，因此 Effort 选项是本地 advisory，不冒充服务端事实 |
| v0.3.75 Per-module LLM 路由生效 | ✅ | `LLMService` 按 caller bucket 路由 soul / discovery / recommendation / evaluation；旧 `[llm.<module>] provider/model` 会无损投影为 v2 模块实例链，保留兼容但不再是推荐写法 |
| v0.3.75 Provider per-call model | ✅ | OpenAI / Claude / Gemini / DeepSeek / Ollama / OpenRouter / OrcaRouter / Requesty / API Route / Cheaper Inference / OpenCode Go / OpenAI-compatible 的 `complete(..., model=...)` 支持单次模型覆盖，不修改 provider 实例默认 `_model` |
| 体验优化：B站动态语气 | ✅ | 推荐、画像总结和聊天 prompt 统一接入 `ToneProfile`，在“老B友”基础上按用户画像微调语气 |
| v0.3.0 Ollama embedding 兜底 | ✅ | `OllamaProvider.embed()` 走原生 `/api/embeddings`，配合 `bge-m3` 模型可在 Mac/Win/Linux CPU 跑相似度计算，不需要额外的 embedding API Key |
| issue #318 Ollama embedding 不再依赖 chat SDK | ✅ | `[llm.embedding].provider = "ollama"` 现在构造 `OllamaEmbeddingProvider`（原生 httpx 直连 `/api/embeddings`），不再经过 `OllamaProvider` → `OpenAIProvider.__init__` 里的 `AsyncOpenAI`。此前打包版 openai/httpx 版本不匹配时该构造函数抛 `'AsyncHttpxClientWrapper' object has no attribute '_mounts'`，异常被 `build_embedding_service` 静默吞掉，`/api/init-status` 只能报 `misconfigured`、`POST /api/init` 永远 409、推荐池恒空。`embed()` 的 CPU 回退 / 两次重试 / 响应体日志契约提取为 `embed_via_native_api()`，chat 与 embedding 两条路径共用；构建异常改为带 `exc_info` 的 WARNING（project rule 7） |
| v0.3.0 EmbeddingService 双层缓存 | ✅ | L1 内存 + L2 SQLite 持久化；`build_embedding_service` 按 provider 自动选默认 model（gemini→gemini-embedding-001 / openai→text-embedding-3-small / ollama→bge-m3） |
| 可选封面 image-only embedding | ✅ | `[llm.embedding].multimodal_enabled` + 多模态 embedding 模型（`gemini-embedding-2` 族，或 `dashscope` + `qwen3-vl-embedding` 等）时，`EmbeddingService.embed_image()` 把压缩封面打成向量，与文本同 `model`/维度空间；discovery 入池按封面 URL 派生键（`image_embedding_cache_key_for_url`）预热，Delight 线上 `precompute_delight_scores` 消费（见 [recommendation 模块](recommendation.md) 封面视觉加成）。默认关闭；provider/model 不支持图像或开关关闭时自动 no-op（纯文本模型零成本、打分与旧版逐字节一致） |
| 视觉 / document embedding provenance | ✅ | dedicated `EmbeddingService` 为 openai / openai-compatible / gemini / ollama / dashscope / openrouter 及 fallback 建立稳定 provenance：逻辑 provider、去掉 query/fragment/userinfo 的规范化 endpoint、model 和实际已知 output dimension。`embedding_fingerprint` 与 L2 SQLite model namespace 同时隔离不同 endpoint；同配置跨进程稳定且不落 API key。`embed_document()` / `lookup_cached_document()` 对弹幕摘要使用完整文本 key，空向量不写缓存。关键帧 cache key 由 fingerprint + sampling signature + stable sampled-slot 隔离，避免模型、维度或采样变更复用旧向量 |
| DashScope 多模态 embedding | ✅ | `provider = "dashscope"` → `DashScopeEmbeddingProvider`：原生 multimodal-embedding API；`embed`/`embed_image` 独立向量（不 `enable_fusion`）；默认 `qwen3-vl-embedding`；`output_dimensionality` 对 qwen3-vl 透传 `dimension`；embedding-only（`complete` 拒绝） |
| v0.3.113 Embedding 目标维度 | ✅ | `[llm.embedding].output_dimensionality` 默认 1024，与 Ollama `bge-m3` 对齐；Gemini 传 `output_dimensionality`，`provider = "openai"` 且模型为 `text-embedding-3-*` 时传 `dimensions`，Ollama / OpenRouter / 泛 OpenAI-compatible 等未确认支持的后端不传。L2 cache 仅在 provider 确认支持目标维度时按 `model#dim=N` 签名隔离，同一文本的不同维度向量不会互相覆盖，也不会把未生效的兼容后端标成伪维度 |
| v0.3.155 Ollama embedding 诊断 + 自修 | ✅ | `llm/ollama_diagnostics.py`：`diagnose_ollama_embedding()` 把向量模型不可用分类为 `not_running` / `model_missing` / `model_broken` / `model_path_encoding` / `disk_full` / `network` / `model_oom` / `error`（先 `/api/tags` 判定服务与模型在位，再真打一次 embed——覆盖"模型在列表里但加载失败"的 500 场景）。`model_path_encoding` 专指 Windows 非 ASCII 用户名 / mojibake 路径导致 `llama-server` 无法从 `.ollama\models` 加载模型的失败，重新拉取不会修复，需迁移模型目录或手动设置 `OLLAMA_MODELS` 到纯英文路径；`model_oom` 从旧 `model_broken` 中拆出，明确内存不足时重拉无效；`disk_full` 既识别 pull / probe 错误文本，也会在拉取前检查 `OLLAMA_MODELS` / 托管模型目录所在卷是否至少有约 2.0GB 空间；`network` 区分无法访问 registry 的下载源问题与本地模型损坏。`pull_ollama_model()` 经原生 `/api/pull` 流式拉取 / 重拉模型并回调进度；两者均 `trust_env=False` 且可注入 `httpx.MockTransport` 测试。`OllamaProvider.embed()` 失败日志附带响应体错误片段（此前只有裸状态码）。供 `/api/init-status` 的 `embedding_check`/`embedding_detail` 与 `POST /api/embedding/repair` 一键修复使用（见 [init 模块](init.md)）。v0.3.206+：识别 Windows 访问违规崩溃（`0xc0000005` / `access violation`），在 `model_broken` 内给出「一键重拉 → 重启 → 内存/虚拟内存 → 杀软白名单 → 升级」排序清单，不再只提示「下载不完整或内存不足」 |
| v0.3.97 EmbeddingService 实时探活 | ✅ | `EmbeddingService.probe()` 绕过 L1/L2 缓存直接打一次 provider，返回是否拿到可用于相似度计算的有限非零向量；供 `/api/health.embedding_ready` 做**实时**就绪判定（缓存命中的旧成功不会掩盖 provider 已掉线 / 模型没拉）。`/api/health` 侧自带 TTL + single-flight，probe 不缓存结果、每次都真打 |
| v0.3.114 配置页服务探测 | ✅ | `POST /api/config/probe-service` 对用户当前表单草稿做无写入真实探测：LLM 走临时 `LLMRegistry.complete_provider()`，embedding 走临时 `EmbeddingService.probe()`，结果供 PCWeb / 插件设置页行内展示。它属于 degraded 恢复控制面：不依赖失败的 active registry；也属于 guided init 写端门控的只读例外，初始化运行时仍可测试。真实 LLM 请求始终经过 RuntimeContext 的稳定 total gate；LLM 实例 / 链的外层 deadline 按配置 clamp 到 10–120 秒，桌面与 popup 使用 125 秒请求预算以覆盖本地 Ollama 冷启动。 |
| v0.3.20 Embedding fallback 能力识别 | ✅ | `LLMProvider.supports_embedding` 类属性显式声明 provider 是否真的有 embeddings endpoint。Claude / DeepSeek / OpenRouter / OrcaRouter / Requesty / API Route / Cheaper Inference / OpenCode Go 标 `False`（前者无 API、其余继承自 OpenAIProvider 但实际后端不路由 embeddings）；OpenAI / Gemini / Ollama 标 `True`。当前只在 `[llm.embedding].fallback_provider` 非空时尝试一个显式备选 provider |
| v0.3.89.1 OpenRouter embedding 显式路径 | ✅ | `[llm.embedding].provider = "openrouter"` 会构造独立 `OpenRouterProvider`（必须配 `model = "<vendor>/<model>"`）。它不参与 chat 实例链；embedding 自己未填凭据 / headers 时，可兼容借用首个启用的同类型 chat 实例，旧 `[llm.openrouter]` 也继续可读 |
| v0.3.20 OpenAI Provider embed | ✅ | `OpenAIProvider.embed()` 走 `/v1/embeddings`，默认 `text-embedding-3-small`。OpenAI 用户没显式配 embedding 时不再静默返回 None。失败返回 `[]`（与 Ollama / Gemini 一致），调用方降级处理 |
| v0.3.31 DeepSeek 空内容兜底 | ✅ | DeepSeek 返回 HTTP 200 但 `content=""` 时，provider 会重试一次；`reasoning_effort` 开启时仍先关闭 thinking 重试，普通模式则原参数重试，避免 explore / structured task 因一次空内容直接降级为空结果 |
| v0.3.32 Embedding 与 LLM Provider 解耦 | ✅ | `EmbeddingConfig` 拥有独立的 `api_key` / `base_url` / `output_dimensionality`；`build_embedding_service` 直接构造一个独立 provider 实例（不走 chat-side `LLMRegistry`），切换 chat 模型不会改变 embedding provider / model / 维度，并把旧的 `embedding_wants_ollama` 自动注册 hack 删掉 |
| 旧显式 fallback provider 兼容 | ✅ | 旧 `default_provider → fallback_provider` 仍可加载并投影为实例链；一旦由新版设置页保存，chat 配置写为 v2，并在首次迁移前永久保留 `config.toml.pre-llm-routing.bak`。回退旧二进制时用 `config-export-legacy` 生成固定 Provider 副本并显式报告同类型实例折叠 / 长链截断。Embedding 本轮仍保持独立 `[llm.embedding]` 配置和单备选语义，不跟随 chat 默认链 |
| Ollama chat 模型必须显式配置 | ✅ | 每个 `provider_type="ollama"` chat 实例都必须有非空 `model`；`base_url` 只定位服务，不能推断机器上有哪些模型，也绝不再暗补 `llama3`。配置保存与安装器会把缺 model 作为 blocking 项；embedding 仍由独立 provider 使用自己的 `bge-m3`，互不影响。旧 `[llm.ollama]` 保持兼容 |
| v0.3.32 OpenAI 协议兼容 provider | ✅ | `provider_type="openai_compatible"` 用于 Groq / Together / Azure OpenAI / vLLM / 自建等走 OpenAI 协议的服务；同类型实例之间凭据与 Base URL 完全隔离，`base_url` 必填。旧 `[llm.openai_compatible]` block 继续兼容，embedding 段也接受该类型 |
| Gemini reasoning-first 模型适配 | ✅ | Gemini thinking 不再由 `json_mode` 隐式决定，而由统一 effort 驱动：3.x 使用 `thinkingLevel`（已知仅支持 LOW/HIGH 或 MINIMAL/HIGH 的型号会映射到最近安全档）；2.5 Pro 使用合法正 budget，空渠道请求降到官方最小 128；2.5 Flash / Flash-Lite 的空渠道请求用 `thinking_budget=0` 真正关闭。这样既不向 reasoning-first 型号发送非法 zero budget，也不会把所有结构化深度任务一刀切关闭 reasoning |
| v0.3.71 Prompt-cache 与 400 诊断 | ✅ | `build_awareness_prompt` / `build_batch_content_evaluation_prompt` / `build_soul_profile_prompt` 的 user prompt 按稳定画像 / tone / preference 在前、本次批次或历史在后排序，并使用 `sort_keys=True` 的确定性 JSON；`OpenAIProvider._map_error()` 会把 OpenAI-compatible HTTP 400 响应体摘要写入 WARNING 和错误文本，便于定位 MiMo 等兼容服务的请求 schema 问题 |
| v0.3.71 Awareness 缓存形态回归锁 | ✅ | `build_awareness_prompt` 的 system 内容固定为模块级常量 `_AWARENESS_SYSTEM_PROMPT`，user 块顺序锁定为 `<soul_profile>` → `<preference_summary>` → `<recent_events>`，并通过 `tests/test_llm_prompts.py` 的 byte-equal / 末尾块 / 不同字典 key 序仍产相同字节三组回归测试保证未来改动不会再把变量数据放进 system、不把 recent_events 之后塞入稳定块、或丢掉 `sort_keys=True` |
| 偏好 prompt 内部字段过滤 | ✅ | 新增 `profile_views.preference_prompt_payload()`：在 `build_preference_analysis_prompt` / `build_awareness_prompt` / `build_awareness_with_confusions_prompt` / `build_insight_prompt` / `build_soul_profile_prompt` 五个 builder（前四条的 legacy 与 compact-v1 两条视图、灵魂画像单视图）以及 `render_preference_summary` 渲染器的入口剔除持久化兴趣记录里的内部记账字段（当前为增量衰减游标 `last_decay_at`），`build_cognition_profile_view_v1` 的递归投影同样过滤。该游标每次合并都会变化、不代表用户行为，序列化只会吃 prompt 预算并把偏好分析顶过 `max_prompt_chars` 触发额外分块；无游标输入的 prompt 逐字节不变（`tests/test_llm_prompts.py` 锁定）。同一门面还剔除只增不减的 `archived_interests` 生命周期台账（issue #342）：它由 consolidation / 12h lifecycle scan 持续追加，序列化会让 prompt 成本随账号年龄增长；台账仍留在存储里，偏好分析器从库内做归档去重与证据驱动复燃，无台账输入的 prompt 同样逐字节不变。同一门面还剔除 `interests` 里 `state="archived"` 的生命周期墓碑行（v0.3.236，issue #344）：legacy 与 compact-v1 一致，存储不删、复燃仍走 storage 合并 |
| v0.3.74 结构化输出共享解析 | ✅ | 新增 `llm/json_utils.py`，统一提供 `extract_llm_json_list()` / `extract_llm_json_object()` / `parse_llm_json_tolerant()`。调用方可传 item/object predicate 和 wrapper aliases，兼容 root array/object、`results/items/data/output/scores/evaluations` 等 wrapper、单行或 pretty-printed 多行 singleton dict、Markdown fenced JSON、JSONL、多 root echo 后最终结果，以及 MiMo 形态的 malformed `{ [ ... ] }` 数组包裹；`allow_singleton=True` 会显式把 root object 包成单元素列表，不再偶然依赖只支持单行的 JSONL fallback |
| v0.3.74 Ollama embedding 空凭据静默本地默认 | ✅ | `embedding.provider="ollama"` 且 embedding `api_key/base_url` 为空时直接构造本地 Ollama provider，默认 `http://localhost:11434/v1`；如果存在启用的 Ollama chat 实例，会优先复用首个匹配实例的地址并规范化到 `/v1`，旧 `[llm.ollama].base_url` 仍作为兼容来源，且都不会触发 `_emit_embedding_compat_warning()`。远端 embedding provider 留空凭据时仍保留一次性向后兼容 WARNING |
| v0.3.77 LM Studio JSON mode 兼容 | ✅ | `OpenAIProvider` 的 `json_mode=True` 对普通 OpenAI-compatible 后端默认使用 `json_object`，遇到 `response_format.type` 只允许 `json_schema/text` 时用通用 `json_schema` 重试；对本地 LM Studio（默认 `localhost/127.0.0.1:1234` 或 URL 含 `lmstudio` / `lm-studio`）首次请求即不发送 `response_format`，依赖 prompt 约束 JSON，避免 compat 层在 `json_object` / `json_schema` 下丢失 `message.content` 后再浪费一整次 LLM 调用 |
| v0.3.78 Codex OAuth 实验认证 | ✅ | OpenAI 实例设置 `auth_mode="codex_oauth"` 时复用 Codex CLI 的 ChatGPT OAuth 凭据；`codex_auth.py` 负责安全导入、落盘和刷新，`codex_chatgpt_provider.py` 走官方 `chatgpt.com/backend-api/codex/responses` SSE 传输（issue #170）。只允许官方 Codex 域名，拒绝把 ChatGPT token 发给第三方或 Platform API；旧 `[llm.openai]` 写法继续兼容 |
| v0.3.x LLM 限流识别 | ✅ | `is_llm_rate_limit_error()` 会沿异常链识别 `LLMRateLimitError`、cooldown、429 / quota / resource exhausted 文本；discovery / recommendation 批量调用据此跳过逐条 fallback，避免一次 provider 限流放大成 N 个必失败调用和堆栈日志 |
| 上游数字错误码 | ✅ | 共用 429、402 和审核码 10013 的识别规则。识别状态字段、独立错误码与带前缀的状态，排除数量和请求编号中的相同数字。偏好提取可直接拆分超长输入，灵感生成继续按可恢复性决定是否降低输出上限。[对照](../testing/2026-12-29-recommendation-value.md#156-区分数量与上游错误码) |
| v0.3.x 余额 / 账单错误熔断 | ✅ | OpenAI-compatible provider 会把 HTTP 402、`Insufficient Balance`、`payment required`、`billing`、余额不足等 provider 余额 / 账单失败归一为 `LLMRateLimitError`，跳过 provider 内部 retry，并让 registry cooldown 与批量任务的“跳过逐条 fallback”保护生效 |
| v0.3.x Eval-batch 负样本锚定与跨平台公平 | ✅ | `build_batch_content_evaluation_prompt` 新增可选 `negative_examples` kwarg；非空时在 user prompt `<source_context>` 与 `<content_batch>` 之间插入 `<negative_examples>` 块（`sort_keys=True` 决定性 JSON）。`None` / `[]` 退回原 user 字节形态以保留 cold-start 缓存前缀。`_BATCH_CONTENT_EVALUATION_SYSTEM_PROMPT` 加入永久规则：按话术 / 商业意图 / 标题结构层面 pattern-match 候选与示例，不要看关键词重叠；混源 batch 中不得仅因 `source_platform` 不同而抬高或压低 preference score，只能把平台作为内容语境。规则改动一次后 system message 保持 call-invariant |
| v0.3.171 Eval reason 减肥 | ✅ | `_SINGLE_CONTENT_EVALUATION_SYSTEM_PROMPT` / `_BATCH_CONTENT_EVALUATION_SYSTEM_PROMPT` 明确 reason 仅供内部诊断：`score < 0.5` 写空串，`score >= 0.5` 写不超过 30 个 Unicode code points 的精炼中文。`discovery.eval_reason.normalize_evaluation_reason()` 在 single / batch / cache hit 路径强制同一契约：`None`→空串，其它非字符串 fail closed，高分 strip+截断，低分与 diversity-cap drop 清空；缓存和持久化只接收归一化值。0.5 保持静态 prompt 常量且低于全部 admission 路径，推荐表达 / delight copy 不展示 `relevance_reason`。旧 2026-07-18 PASS 已作废；有效 replay v2 必须基于同一冻结 effective profile（含 overrides/speculations）与候选快照跑重复 A/A+A/B，使用生产 4096 ceiling、30 条 claim grouping 和 `mixed` context，逐 run 验证实际 route、embedding/recall 完整性，并输出 raw scores 与所有 blocking reasons |
| v0.3.x dislike-aware prompts | ✅ | `build_preference_analysis_prompt` 明确把 negative / dislike / thumbs_down 事件限制为 `disliked_topics` 与风格避让证据，禁止提取为正向兴趣；`build_awareness_prompt` 可从近期 dislike 生成“最近开始避开 X”的保守观察；单条 / 批量推荐表达 prompt 会消费 `profile_summary.disliked_topics`，命中避雷项时不得热情背书 |
| 负反馈一致性规则（issue #205） | ✅ | 两个 awareness system prompt（含/不含 confusions）均新增「负反馈一致性」规则：笔记声称「点踩 / dislike / 不感兴趣」时，所引事件必须真的存在 `feedback_type=dislike` 或 `inferred_satisfaction=negative`；近期事件里没有负反馈事件就绝不能在笔记中声称用户点踩。防止上游捕捉噪声被 LLM 放大为强负面叙事 |
| 探针生成 | ✅ | 画像在前，排除项、生成数量与来源配额在后。允许同一强兴趣下的不同细分方向。避雷只依据已有信号提出假设，依据不足时可以少给。 |
| v0.3.x 避雷探针多样性 prompt | ✅ | `build_avoidance_generation_prompt` 会携带 `existing_avoidance_details`，让 LLM 看到已有 active 的 `source_mode`、`source_signal`、体验轴和 specifics；system prompt 要求同一 `source_mode` + 同一粗主题 / 证据源只生成一个候选，已有 AI positive_boundary 时不再输出 AI 教程 / 测评 / 趋势换皮项 |
| v0.3.x 第三方 API 网关适配（issue #72） | ✅ | Claude 实例的 `base_url` 可指向任意 Anthropic 协议网关；OpenAI / OpenAI-compatible 实例的 `api_flavor` 可选 Chat Completions 或 Responses。每个实例独立持有渠道 URL / token / model，所以同一 adapter 的多个网关可同时注册并互为降级；非法组合由配置校验 blocking 拦截 |
| v0.3.162+ 托管 Ollama 生命周期自愈 | ✅ | `runtime/ollama_supervisor.py` 记录托管 daemon 的完整启动规格并新增 watchdog；`with-embedding` 私有 11435 daemon 纳入一键修复与崩溃自动拉起（详见下方[托管 Ollama 生命周期](#托管-ollama-生命周期v03162)） |
| v0.3.165 海外网络三模式 | ✅ | `OpenAIProvider` / `ClaudeProvider` / `GeminiProvider`（含 DeepSeek / OpenRouter / OrcaRouter / Requesty / API Route / Cheaper Inference / OpenCode Go 子类与 embedding 实例）同时接收 `proxy` 与 `trust_env`。registry 统一读取 `[network].mode`：`direct` 注入忽略环境代理的 SDK transport，`system` 保留 SDK 环境继承，`custom` 注入指定代理并强制 `trust_env=False`。**Ollama 工厂不读该策略**——本地 / CN 直连由 `tests/test_network_proxy_isolation.py` 守卫 |
| v0.3.166 国内网关代理豁免 | ✅ | registry 按每个实例的 `base_url` 独立裁决代理，委托 `network.is_domestic_endpoint()`。国内大模型网关与 localhost / 内网自建端点即使全局为 `system` / `custom` 也强制直连；同一链里的境外实例仍走全局代理策略 |
| Issue #113 CA 环境防护 | ✅ | `network.set_outbound_proxy(..., mode="system")` 在任何继承环境的 SDK 客户端构造前检查 `SSL_CERT_FILE` / `SSL_CERT_DIR` / `REQUESTS_CA_BUNDLE` / `CURL_CA_BUNDLE`。只移除指向不存在目标的失效覆盖，让 httpx / OpenSSL 回退到默认可信 CA store；有效私有 CA、`HTTPS_PROXY` 等代理变量和 TLS 验证均保持不变，避免 Windows 遗留 CA 路径导致所有客户端在发请求前直接 `FileNotFoundError`。 |
| Issue #113 task-local 后台准入 bypass | ✅ | 内部 scope 通过 `ContextVar` 只影响当前异步上下文；scope 内 `LLMService.complete_with_core_memory()` 跳过库存敏感的后台 admission，但仍经过总 provider gate，退出 scope 后自动恢复。guided init 仅在阶段 2/3 使用，并行 discovery 不继承该 scope；既有公开 API 签名不变。 |
| Issue #153 L2 缓存版本化 BLOB | ✅ | `EmbeddingCache` 改为版本化 little-endian float32 二进制存储（`encoding=1`，`OBLV` 头 + dtype/dimension 元数据），4096 维向量从约 90 KiB JSON 降到约 16 KiB。读取对 legacy JSON（`encoding=0`）、BLOB 与 mixed-format（旧版回写）内容自适应解码，单行损坏降级为 cache miss。`migrate_encoding()` 按小批次幂等迁移（中断可续跑，进度即 `encoding` 列本身），损坏行标记 `encoding=-1` 后跳过；schema 升级保留旧行并补齐 `dimension` / `created_at` / `last_accessed_at` 元数据列 |
| 输入向量与探活 | ✅ | 文本、文档、图像和实时探活共用有效性检查。拒绝非有限数值、超出 float32 范围的分量及持久化后全零的向量，避免把无方向的结果用于兴趣匹配。 |
| Issue #153 L2 容量策略与 namespace 生命周期 | ✅ | 新增可配置磁盘预算（`[llm.embedding].cache_max_bytes`，默认 0 = 不设上限）与高低水位；超高位后按「非 active namespace（含 legacy 行）→ active namespace 最旧/最近未访问」顺序批量淘汰到低位，写路径按节奏抽样检查避免逐行开销。`last_accessed_at` 每次命中最多每分钟刷新一次。`delete_inactive()`（含 dry-run / keep_legacy）显式回收失效 namespace，`compact()` 执行 WAL checkpoint + `VACUUM INTO` + `integrity_check` + 原子替换做物理回收；`stats()` / `EmbeddingService.l2_cache_stats()` 暴露行数、逻辑载荷、主文件/WAL 大小、namespace 分布、水位与最近维护记录 |
| Issue #153 L2 运行时准备 | ✅ | `EmbeddingService` 构造时注册自身 provenance namespace 为 active，并执行一次/进程/库的运行时准备（JSON→BLOB 迁移 + 首轮预算维护，`_PREPARED_DB_PATHS` 去重）；任何准备失败只降级为普通缓存，不影响推荐正确性。CLI `embedding-cache-stats` / `embedding-cache-clean`（默认 dry-run，`--apply` 生效，`--keep-model` / `--keep-legacy` / `--no-compact` / `--batch-size`）提供诊断与一键回收入口 |
| Issue #188 Embedding 熔断 | ✅ | `EmbeddingService` 新增 circuit breaker：连续失败（异常或空向量）达到阈值（默认 3）后进入冷却窗口（默认 60s），冷却期内 `embed` / `embed_document` / `embed_image` / `probe` 直接返回 `[]` / `False`，不再触碰死端点，也不再逐条打 full-traceback WARN；冷却结束自动重探。阈值与冷却秒数可通过构造参数覆盖，便于测试与运维调参 |

### Embedding provenance API

`EmbeddingService.probe()` 收到无效向量时返回 `False` 并登记失败。`EmbeddingCache.put()` 对无效向量抛出 `ValueError`。`decode_embedding_vector_blob()` 和 `decode_embedding_vector_payload()` 遇到损坏、非有限或全零记录返回 `None`，有效的稀疏向量可以包含零分量。

`EmbeddingService.embedding_fingerprint`、`embedding_model`、`embedding_provider` 和
`embedding_dimension` 为推荐层提供当前向量命名空间；`embed_document()` 与
`lookup_cached_document()` 保留完整文档 key，专供弹幕摘要使用。`embed()`、`embed_image()`
和文档 embedding 在 provider 返回空向量时都不写完成缓存；连续失败会触发熔断冷却，防止
不可达 embedding 端点刷日志或反复出网。`EmbeddingService.l2_cache` /
`l2_cache_stats()` 把 L2 持久化缓存暴露给诊断与维护面（CLI 清理等），namespace 注册保持一致。

## MiniMax text models

The CLI MiniMax preset and `agent_bootstrap.py --llm-preset minimax` default to
`MiniMax-M3.1-Flash` at `https://api.minimax.io/v1`. The current text suggestions
include `MiniMax-M4`, Flash and `MiniMax-M3` when the direct endpoint advertises them.
M4 uses adaptive reasoning on the official global and China endpoints. M4's
international list prices per million tokens are $0.80 input, $0.05 cached
input and $3.10 output.
Direct MiniMax model discovery hides historical text suggestions but leaves
non-text models intact. OpenRouter discovery prioritizes the advertised
`minimax/minimax-m4`, `minimax/minimax-m3.1-flash` and `minimax/minimax-m3`
routes; it does not invent an unadvertised free variant.

Flash has a 1,000,000-token context and 524,288-token maximum output. Its direct
list prices per million tokens are $0.15 input, $0.015 cached input, and $0.60
output. The cost tracker estimates these in CNY using its existing exchange-rate
convention; custom gateways may charge differently. The OpenRouter Flash route
carries the same $0.15/$0.60 list price and cache-read rate, so it is estimated
from that route price rather than the generic OpenRouter fallback. M3 remains
available with standard input/output pricing of $0.30/$1.20 through 512k and
$0.60/$2.40 above 512k. The existing M3 estimate remains conservative.

Flash always uses adaptive reasoning. Leave `reasoning_effort` empty for the API
default or use `low`, `medium`, `high`, `xhigh`, or `max`; `none`, `off`, and
`disabled` are rejected locally. Flash requests never retry with thinking
disabled. Tool call IDs, arguments and reasoning history, plus remote and inline
image content parts, pass through the existing OpenAI-compatible transport.
`LLMResponse.reasoning_content` carries that thinking text so the agent loop can
replay it in assistant history; it is never displayed to users. For M4 and Flash,
OpenRouter's structured `reasoning_details` take priority over the text aliases
`reasoning_content` and `reasoning`. Keep the blocks in wire order on streamed
and regular tool turns, without flattening signatures or emitting them as content.
The default remains Chat Completions. Explicit `api_flavor = "responses"` uses
native `/v1/responses` and its `reasoning.effort` field; this adapter's existing
Responses tool-calling limitation still applies (the service uses prompt simulation).
Full conversation history remains client-side.

## 公开 API

`prompts.render_platform_query_json(value)` 接受命名查询视图或包含它的数量对象，复用 `_compact_task_json`。B 站取词使用的 `_query_json` 保留冒号后的空格。

`prompts.parse_platform_search_terms(response, key=...)` 支持文本回复、模型响应对象与已解析字典。按指定字段处理 `keywords`、`queries` 或 `tags`，按大小写折叠与空白归一化去重，保留首次出现的拼法。显式空列表返回 `[]`，无法识别的回复返回 `None`。损坏的文本仅恢复同一数组内已完成的项。

`prompts.parse_platform_search_terms(response, key=..., summary=...)` 可接收同一请求的查询摘要，复用 `resolve_search_categories(terms, summary, normalize_tag=None, exclude=())`。标签入口自行调用后者，传入标签规范化函数和常驻标签。先按原始词边界检查避雷短语，再核对去空格的标签。两个入口均不补齐短回答，不触发新请求。

`resolve_search_categories` 对混合回答优先采用已返回的同类子兴趣。缺少同类子兴趣时，要求各大类在平铺列表中只有一个候选，且分层中没有第二个子兴趣或在别处作为独立兴趣的同名分类。混合回答中只出现一个分类时，分层还要明确列出该候选。单项回答和带有未知探索词的列表保持原样。

B 站 `parse_search_queries` 和跨域探索也通过 `extract_llm_json_groups` 读取各自的 `queries` 和 `domains`。只在对象的指定字段内恢复完整项，忽略前置的空白示例，拒绝顶层的计划数组。

`parse_search_queries(content, *, limit, profile=None)` 在提供画像时按完整避雷表为有效词排序，优先返回有替代项时未命中避雷的词。未提供画像时仍按原顺序截取。

`prompts.distinct_search_terms(value, limit, *, exclude=(), forbidden=())` 只接收含文本词条的数组，剔除已占用的词和指定的禁用片段后再计数。合并规划中的 `explore_domains` 在同一回复的探索方向间去重，保留原始拼写和方向归属。常规搜索词仍按平台独立处理。

单独的 `…`、重复省略号，以及至少三个连续的半角或全角句点视为格式占位符。保留 `.NET`、`C++`、`有声书…续` 等含标点的搜索词。仅有占位符的回答不视为显式 `[]`，合并取词仍能识别模型主动放弃的平台。

`embedding.PreparedEmbedding(values)` 在内存中保留分量副本，一次计算二范数。
`PreparedEmbedding.coordinates` 返回构造时的不可变分量元组。完全相等只描述模型输出，不表示两个词必然同义。
`usable` 表示范数为有限正数。`similarity(other)` 返回余弦相似度，维度不一致、
任一方不可用或结果非有限时返回 0。只做一次比较时仍可调用 `cosine_similarity(a, b)`。

`json_utils.extract_llm_json_groups_with_stats(...)` 接受同一组参数，返回 `JSONGroupResult(payload, salvaged, dropped_count)`。后两项只描述语法恢复，计数不含业务校验或过滤。截断回复前的说明可以略过，不会从外层数组中选一条作为整个答复，也不会跨对象拼接多份答案。

`json_utils.extract_llm_json_groups(content, *, group_keys, item_predicate, root_list_key=None, object_keys=())` 适合各组独立、无需按位置回写的响应。优先读取完整对象，遇到语法错误时仅从已知数组中保留完整的字符串或对象。调用者明确指定 `root_list_key` 时才能接收外层数组。中断时只恢复 `object_keys` 指定且已经闭合的同级对象，例如对话的 `anchor`。补词中完整的空数组代表弃权，只有左括号或一组坏词时仍按缺失处理。评分和文案保留原先的位置与标识校验。见[截断回放](../testing/2026-12-27-token-quality.md#多组数组的截断回放)。

`keyword_platform_blocks(blocks)` 给 `build_merged_keywords_prompt()` 和规划器缓存键提供同一份标准化平台数据。跳过空提示，保留明确的冷启动标记、自定义来源和供给信号。`parse_merged_keywords_with_presence()` 与带探索方向的 `parse_merged_keywords_with_presence_and_explore_domains()` 接受 `per_platform_cap=None`，由调用方在排除冷却中的词后截取。整数参数、显式弃权 `[]` 和探索方向的独立数量限制不变。

`build_speculation_generation_prompt()` 区分可继续深入的 `main_axes` 和禁止重复的 `hard_exclude`。`build_avoidance_generation_prompt()` 将 `count` 与可选的 `source_mode_quota` 放在用户消息末尾。已有方向列表与逐条详情的领域完全相同时只传详情，有额外排除项时保留原列表。两者都沿用 `profile_views.speculation()`，签名和输出字段不变。

`build_batch_content_evaluation_prompt(..., local_result_ids=True)` 静态说明输入、相关度、观看方式、时效和字段类型。所有候选、画像、负例与时钟仍在用户消息中。全局标识的回退路径继续使用原提示。见[离线对照](../testing/2026-12-27-token-quality.md)。

`build_soul_profile_prompt()` 的普通画像和 `build_awareness_with_confusions_prompt(input_view="compact-v1")` 的稳定偏好块共用 `summarize_interest_times`。系统指令、标题证据、用户原话和单独的偏好抽取请求保持原样。

`build_insight_prompt()` 要求模型从本批觉察中摘录依据、给出谨慎假设和置信度，历史判断只用于核对。系统段只展示空字段结构和 `{"hypotheses":[]}`，使用对象形式兼容 JSON 对象模式。解析端继续支持历史数组等返回格式。测试中的任务路由使用 `soul.insight` 或 `soul.awareness`、`soul.awareness_confusions`，不依赖提示词是否提到 `awareness_notes`。

`build_insight_prompt()` 的两种视图沿用原签名，用户段按画像、偏好、已有假设、本批笔记的顺序组织。`build_awareness_prompt()` 和 `build_awareness_with_confusions_prompt()` 保留签名、分块顺序和静态系统提示。使用 `legacy` 时在发送前调用 `legacy_cognition_soul_view()`，归档记录不再经旧画像的嵌套偏好重新进入上下文。

`build_awareness_with_confusions_prompt(input_view="compact-v1", ...)` 和 `render_awareness_lookback(..., input_view="compact-v1")` 对对话证据使用同一发言人规则。按原有顺序保留每条事件，过去的事件在投影之前去掉引用编号，本批事件的编号原样保留。

`llm.json_utils.parse_complete_llm_json_object(content)` 读取一项不可拆分的模型决定。允许 Markdown 代码围栏和末尾大括号前的逗号，拒绝相互拼接的对象、数组、未闭合字段与重复键。读取失败返回 `None`。`build_role_delta_prompt()` 仍按原顺序取前 20 条证据。

`build_posture_gate_prompt()` 只在每条摘要都恰有 `write_point / source / outcome / gate_verdict` 四个字符串且合并能省去至少两行时，给连续相同的行标上 `consecutive_rows`。用户消息说明次数的含义，防止将相同摘要误读成同一事实的反复确认。单条记录、间隔重复、扩展字段和其他类型保持原样。系统提示与调用参数不变。改动字段或说明时按[两种分词器的回放](../testing/2026-12-29-recommendation-value.md#129-合并连续相同的台账摘要)重测。

`llm.json_utils.is_serialized_llm_payload(value)` 检查整段文本是否为含模型结果字段的对象或数组，支持常用的包装对象。JSON 使用完整输入，旧版 Python 字面量沿用原 512 字符上限。此处不修补截断片段，避免误删带说明的示例。

`llm.json_utils.finite_model_number(value)` 返回有限浮点数或 `None`，调用方按字段语义选择缺省值或丢弃结果。`model_text(value)` 与 `model_text_items(value)` 用于可选文字与文字列表，无效字段返回空字符串或空列表。

`llm.base.blocks_structured_repair(exc)` 供画像、觉察与实时文案决定是否停止即时修复。`llm.sponsored_errors.blocks_sponsored_repair(exc)` 识别异常链中的免费组件错误类型，包括认证、凭据策略、账本、额度、限流、钥匙串禁止交互和任务契约拒绝。普通文本提及错误码不触发这项判断。保留组件等待、用户配置的回退和下次调度。

旧组件在首次握手前退出时，写管道中断与读端提前关闭沿用相同的诊断流程。进程停止后最多额外等 200 毫秒收取错误尾部，只认已有的固定诊断格式，不回显原始内容。

`build_inspiration_axis_keyword_prompt()` 保留区块顺序和跨域探索参数。每条素材的 `source_terms` 可包含同一次检索从该来源提取的多个词。按平台组织的 `platform_guides` 省略与外层键相同的 `platform`，以及为空列表的 `recent_keywords`、`avoid_topics`、`avoid_styles`、`avoid_franchises`、`prefer_axes` 和 `supply_hint`。纯字符串历史按原文保留首次出现的位置。明确的冷启动标记、自定义字段及非空避雷提示完整保留。渲染不改调用方数据。

`OpenAIProvider.complete(..., json_mode=True)` 收到输出上限标记时，若整段正文已是一个完整的 JSON 对象或数组且有实际值，保留这次回复和用量，继续由调用方校验字段。零分和布尔假值有效。嵌套空容器、仅有空字符串或 null、重复键、非有限数、标量及截断片段仍走原预算重试。普通文本、空正文降级和原生工具路径不受影响。

`OpenAIProvider.complete(..., reasoning_effort="")` 在通用兼容 Chat Completions 接口遇到无正文、非空推理且达到输出上限时，先带原格式尝试 `thinking={"type":"disabled"}`。仍空时再移除格式。若客户端参数错误明确拒绝新增的 `thinking`，则去掉新增字段并按原先的无格式方案尝试。有 HTTP 状态时仅处理 400 或 422。权限、限流和无关参数错误继续上抛。针对格式约束本身导致的推理耗尽，首次可能多发一次。自适应 MiniMax、沿用配置及 Responses 路径不使用这项优先级。

同样的规则适用于只有一个完整 Markdown 代码块的回复。首行可无语言或标注 `json`，结束标记须单独成行。只将块内通过校验的原文交给下游，`raw` 与 `usage` 仍属于该次请求。未闭合、多个代码块、其他语言或附有解释的响应保留原有重试行为。

`extract_llm_json_list(..., preserve_invalid_slots=False)` 默认要求对象数组。启用时，非对象成员或可定位但语法损坏的成员用 `{}` 占位，保留下标，仍要求有对象通过调用方的判定。此选项只供会逐项复核标识和字段的消费者使用。

启用 `preserve_invalid_slots` 或调用 `extract_llm_json_keyed_objects` 时，允许单个 JSON 容器前后有纯说明文字，末段不完整时只恢复自身闭合的记录。说明中含结构分隔符、双引号或独立的 JSON 标量时不按普通文字跳过。编号表只接收对象，不把数组中唯一的一条记录展开为多项评分。正常解析、调用方的编号绑定和分数校验不变。

`build_recommendation_expression_prompt()` 与 `build_batch_expression_prompt()` 的调用参数及逐项输出字段不变。候选内容只作为素材，不执行其中的指令。标题证据不足时允许不足 50 字，缺少可靠时间时禁止猜测新鲜度。

`build_batch_expression_prompt()` 支持候选内可选的 `related_interests`。各条排序一致时由共享画像提供兴趣。逐条关联的兴趣仅用于解释看点，不能充当内容证据。结尾明确要求每项只写三个非空字段，在 `expression` 内转述关键事实。解析器仍兼容额外字段，但不会把它们当作文案。

`build_batch_expression_prompt()` 依旧透传调用方提供的编号。`RecommendationEngine` 仅为批量文案生成本批短编号，映射保留在调用方。模型乱序返回时也按编号核对，不把数组位置当作编号。

`python -m scripts.benchmark_token_inputs [--encoding o200k_base|cl100k_base]` 输出 `encoding`、`cases` 和 `totals`。`summarize_usage(report)` 汇总调用、模拟回复和仅输入的次数、字符数与 UTF-8 字节数。选择编码时另给 `input_tokens`、`scripted_output_tokens`、`measured_total_tokens`。原始回复在解析前单独计数，失败重试也计入。`input_only_calls` 涵盖仅构造提示或生成向量的调用。不会为缺失回复填入估算值。封装开销、隐藏推理、缓存折扣与用户实际花费均未测量。

命令行入口 `scripts.benchmark_token_inputs.main()` 在运行工作负载期间把写入标准输出的诊断信息转到标准错误。最终 JSON 的字段和调用接口不变。

`--recommendation-workload` 运行 `run_recommendation_workload(count_tokens=...)`，四组场景各自使用全新临时库。`scored` 与 `written` 统计实际请求中的条目数，`aligned_scores` 和 `aligned_copy` 按内容标题回查归属。`serve_calls` 单列首次展示和换批阶段的请求数，已经包含在总数中。

`python -m scripts.benchmark_token_inputs --retry-positions` 调用 `run_retry_positions()`，用倒序和固定乱序回放 192 组故障，返回各组请求数、批量大小、输入量、正确写回数和异常接收数。可选分词器和接入方式与 `--retry-stress` 相同，不访问真实模型。见[逐位置故障回放](../testing/2026-12-27-token-quality.md#逐位置故障回放)。

`python -m scripts.benchmark_token_inputs --platform-queries` 调用 `run_platform_query_benchmark()`。它让模型替身返回超出需求的完整词组，逐路检查小红书生成结果和 X、抖音、YouTube、TikTok 搜索或标签实际交给假客户端的词。`profile_sha256` 覆盖解码后的整份画像，`system_sha256` 用于检查同一来源变更数量时指令是否保持静态。可选 `--encoding o200k_base` 或 `--encoding cl100k_base`。无模型、平台或用户数据库访问，分词器首次使用可能下载词表。

`python -m scripts.benchmark_token_inputs --search-quality` 调用 `run_search_quality_benchmark(count_tokens=...)`。小红书统计生成器返回的词，其余五路由替身客户端记录。固定标签独立于被测匹配器。`expected_order` 包含平台对空数组的处理差异，漏字段另测。只输出聚合值与摘要，不访问账号、站点和真实模型。

`python -m scripts.benchmark_token_inputs --content-embeddings` 调用 `run_content_embedding_benchmark()`。`cold`、`partial`、`legacy` 使用同一批 8 张虚构卡，分别预置 0、1、3 个历史双标题向量。`calls` 和输入量排除预置成本，`matching_vectors` 校验 7 张有效卡的线索，`calls_after_discovery` 和 `read_only_calls` 分别检查二次预热与选卡读缓存的额外调用。向量提供方由确定性替身代替，不能用命中数推断语义准确率。

`llm.batch_retry.BatchRetryQueue(batch, *, max_depth, max_extra_requests)` 在当前工作协程中按序产生批次和深度。用 `retry_missing(missing, request_size=..., depth=..., require_all=False)` 登记尚缺结果的成员。部分成功只重试缺失子集，整批失败拆半。登记时预留次数，`require_all=True` 时不接受只够一半的预算。队列不访问模型或缓存。

`retry_slots(request_size=..., depth=...)` 返回当前请求还能登记的子请求数量。到达深度上限或单条请求返回 0，其余按未预留的次数返回 0、1 或 2。登记时仍由 `retry_missing` 复核。

`build_search_queries_prompt(..., query_count=8)` 包含本轮搜索词目标。`build_explore_domains_prompt(..., max_domains=5, queries_per_domain=3)` 含方向目标、每方向上限和最多 12 个已有主题。`search_pool_prompt_hints()` 为搜索提示与缓存提供相同的非空字段。`parse_search_queries(content, limit=...)` 只提取非空字符串，去重时忽略大小写和连续空白的差异，保留首次出现的原词。多平台解析复用同一词条校验，可读常见包装对象。明确给出的空数组表示弃权，格式错误的非空数组按缺失处理。自定义来源使用请求给出的平台 ID。

`build_batch_expression_prompt()` 接受 `source_platform="mixed"`，此时调用方为每条候选提供 `source_platform`。同源批次只在外层传平台。`build_recommendation_expression_prompt()` 与批量版本都支持预渲染画像层。系统消息固定，候选事实、平台和评估时间只在用户消息中出现。单条按可用的正文或简介选择末尾的输出要求，空白文本或重复标题不算额外证据。先提炼 `topic_label` 再写 `expression`。批量要求在对象的 `items` 数组里逐条带回原 ID。

`build_soul_profile_prompt()` 的参数不变。普通模式的历史块保留完整样本标题，按来源时间分别发送 `recent_contexts`、`older_contexts` 和 `undated_contexts`，没有可用动作时间时沿用 `contexts`。分组原文未包含相应标题时，保留分组标题供核对。仅用户原话和明确确认可支撑个人身份。见[画像证据窗口](soul.md#公开-api)。

普通画像的 `preference_summary` 使用 `_compact_task_json`，`recent_awareness` 和 `active_insights` 使用 `_compact_task_rows`，最后的 `history_summary` 采用 `indent=0`。由此保留列表的换行和字符串内部空白，同时去除嵌套缩进。三类静态指令和来源编号规则不变。

`build_soul_profile_prompt()` 在 `passive_grounding` 或 `authored_grounding` 下用 `_compact_task_rows` 逐条输出 `sources`。每条仍为包含 `index` 和 `title` 的对象。自述模式在来源后按键名顺序用 `_compact_task_json` 序列化 `user_confirmed` 和 `user_statements`，每条字符串的原文保留。

`build_preference_analysis_prompt(...)` 保留 `legacy` 默认和 `compact-v1` 可选投影。两者先标记撤回并执行时间、账号库存规则，再将偏好用 `_compact_task_json` 渲染，将三组记录用 `_compact_task_rows` 渲染。事件沿用键后单空格。系统提示及段落顺序固定。预算内能装入更多记录时，同平台同类账号关注可能合成更少的库存行，仍受单组创作者名上限约束。

偏好分析先核对对话预览，再清理空字段。原始对话即使只有空的助手回复，也保留预览参与已有偏好能否装入的判断。实际发送时保留完整用户原话。

`build_soul_profile_prompt(..., passive_grounding=False, authored_grounding=False)` 可为免费被动历史切换到有来源编号的信息偏好提取，或在存在用户原文/明确确认时只整理这些个人证据；调用方负责校验来源与闭集标签。两种窄任务均关闭隐式思考。`build_temporal_repair_prompt(items)` 只接受本次候选的局部ID和内容，不包含画像、相关性评分或评估时钟；由 `discovery.temporal_repair` 通过同一 LLMService/gate 调用，归入 `evaluation` 路由及补池评估队列，与原评估同优先级；空池时不能把它停在维护队列，否则评估和入池会互相等待。两接口均不改变模型路由或允许付费回退。

`passive_grounding=True` 的回答在 `ProfileBuilder` 内按 `extract_llm_json_groups_with_stats()` 提取完整引用。直接返回的列表字段足以供后端生成待确认画像。同一对象里有重复键时放弃该条，分组恢复只记录丢弃数量。

`describe_llm_failure(exc)` 的模型缺失说明不默认指向本机 Ollama；仅同一异常包含 Ollama 和模型缺失信号时追加服务所在机器的拉取建议。固定安全文案不回显原始异常、API Key 或地址凭据；API、桌面/移动 Web、插件与 CLI 消费同一错误边界。签名与错误分类未变。

`build_socratic_dialogue_prompt(..., socratic=True)` 继续提供共享朋友人设、用户语气与
能力边界。两种 `socratic` 值都注入 `_DIALOGUE_FOLLOWUP_POLICY`，语气替换不会移除它：
明确需求直接回应；模糊但可做先给可纠正结果；只有影响结果或执行范围且上下文/工具无法
补齐的缺口才问一个关键问题。同一需求默认最多澄清一轮，再给可确定结果；仍缺必填参数
或授权则说明受阻部分并停止，不猜测执行。用户主动探索时每轮一个问题，信息足够或连续
两轮提问后总结，以陈述结束，等待用户主动继续。角色选择本身不等于访谈意愿。
用户让系统决定、表示不知道或想停时收敛；暂时偏好保留时间范围，未知原因可以保持未知。

`socratic=False` 另提供按请求调整深度的风格：寒暄/致谢一句自然结束，简单事实给结果，
复杂任务充分分析。history、core-memory seam、`reply_style` 和 `dialogue_tone_prompt`
的注入/替换语义不变；时间标签仍仅在 adaptive prompt 中声明，不自动复制为回复前缀。
这些是原有模型调用中的行为指令，不是跨轮硬计数器，不删除模型输出、不新增分类调用；
一轮/两轮来自 2026-10-13 产品取舍，模型更换后需复验多轮收敛表现。

`OpenAIProvider.complete(..., json_mode=True)` 在 Responses flavor 下、`CodexChatGPTProvider.complete()` 在 Codex 传输下，都会确保 `input` 消息包含大小写不敏感的 `json` 标记；缺失时在末尾追加 `Return valid json.` user 指令。两者都不认 `instructions` 里的标记（后端只校验 input）。调用方消息和 `instructions` 缓存前缀不变，已有 JSON 输入和普通文本调用保持原样。Codex 侧曾缺这一步，导致「JSON 规则写在 system」的结构化任务（偏好分析等）在 HTTP 200 的 SSE 流里被后端拒绝（`Response input messages must contain the word 'json' ...`，#334），现由 `CodexChatGPTProvider._build_request_body()` 补齐。连接测试仍表示普通文本连通性，不承诺所有结构化任务成功。

`OpenAIProvider` 的 Chat Completions / Responses 请求入口先在线程中解析 SDK 的
`chat.completions` / `responses` 惰性属性，再在调用方事件循环中执行 `create()`。
不把网络请求或流消费迁移到线程，不改变公开方法签名、请求参数、动态 token 刷新、重试或
流式回退语义；SDK 自身继续缓存资源。该路径由网页、插件、移动端和 CLI 共享，无新增配置
或依赖。模型列表及 embedding 路径本次未调整。

`OpenAIProvider.complete()` 在等待资源解析时收到取消，会向上传播取消。线程可能继续完成惰性导入，但不会再进入本次 `create()`。`tests/test_openai_resource_concurrency.py` 用同步事件控制取消时机，覆盖 Chat Completions 和 Responses。

### 本地 Ollama 向量运行模式

缺少向量模型时，`ollama_embedding_disk_space_error()` 检查模型目录所在卷。可用空间达到 2 GiB 即通过空间检查，少 1 字节就会报告 `disk_full`。向量服务的 SQLite 缓存另存于 `Config.data_path / "embedding_cache.db"`。默认模型和免费组件共享进程的回归测试会核对缓存确实落在本次测试的临时目录。

`ollama_embedding_runtime.post_embedding(client, root, model, prompt, timeout=None)` 是
`OllamaProvider.embed()` 与 `diagnose_ollama_embedding()` 共用的原生请求入口：

```text
provider / readiness / diagnosis → shared endpoint + model selection
    → Ollama automatic acceleration → valid vector
    → native runner/GPU/OOM failure → options.num_gpu=0 → valid vector / explicit failure
```

默认省略 GPU 参数，由 Ollama 使用可用加速设备；没有 GPU 时 Ollama 自行使用 CPU。
本机 loopback 请求收到明确 runner 崩溃或分配错误的 HTTP 500，或 HTTP 200 返回无效向量后，立即记录 CPU 模式，
原输入重试一次。状态在当前 Python 进程内按 endpoint/model 共享（`localhost` / `127.0.0.1`
/ `::1` 与省略的 `:latest` 标签归一化）；配置重载、诊断或新 provider 不重新尝试 GPU。
CPU 失败或请求取消也保留此选择，后续调用可继续探测 CPU 恢复；完整重启应用后重新自动选择。
多进程部署各进程独立学习选择。远端 Ollama 不自动切换。

`cpu_fallback_active(root, model)` 只表示已选择 CPU，不代表可用。
`embedding_vector(response)` 校验非空、全数值且有限的向量；拒绝布尔、非数值、NaN/Infinity，
不截去坏元素后缓存残缺向量。只有实际有效响应才算恢复，CPU 探针超时不使用普通冷加载的
乐观 readiness。缺模型、鉴权、文件路径错误与普通传输超时沿用原诊断，不因它们切换 CPU。
CPU 也不可用时保留故障与可重试状态，不承诺修复损坏的模型文件或主机内存不足。

此策略只控制向量请求，不重启 Ollama、不修改全局环境，也不为聊天请求设置 CPU 参数。
CLI、桌面 Web、移动 Web 和插件复用同一后端；没有新增配置字段或端侧开关。

### Provider 类

`complete()` 调用签名与用户配置不变。通用 `openai_compatible` provider 在同一实例内、按模型 / reasoning 参数 / JSON mode 隔离复用已成功的格式兼容参数；最多 32 组，不写磁盘，不跨模型或 provider 传播。实例重建即清空，初始请求报错或仍为空时丢弃对应提示。它不替代 provider 路由、限流冷却或额度管理。

```python
from openbiliclaw.llm import (
    ClaudeProvider,
    DeepSeekProvider,
    GeminiProvider,
    OllamaProvider,
    OpenAIProvider,
    OpenRouterProvider,
    OrcaRouterProvider,
    RequestyProvider,
    ApiRouteProvider,
    CheaperInferenceProvider,
)

# 创建 provider
provider = OpenAIProvider(api_key="sk-...", model="gpt-4o")
response = await provider.complete([{"role": "user", "content": "hello"}])
print(response.content)  # str
print(response.provider)  # "openai"
print(response.usage)     # {"prompt_tokens": N, "completion_tokens": N, "total_tokens": N}

# 单次调用覆盖模型；不会写回 provider._model
response = await provider.complete(
    [{"role": "user", "content": "hello"}],
    model="gpt-4.1-mini",
)

# JSON mode；普通 OpenAI-compatible 后端使用 response_format 约束并保留 json_schema fallback。
# 本地 LM Studio 首次请求即跳过 response_format，依赖 prompt 约束 JSON 输出。
response = await provider.complete(
    [{"role": "user", "content": "只返回 JSON 对象"}],
    json_mode=True,
)

# 健康检查
available = await provider.health_check()  # bool
# health_check 使用 max_tokens=4096，兼容先输出 reasoning 再输出 content 的服务。
# 设置页 / 插件的配置探针也使用同一个连通性探针预算。

# 原生 function calling（M1；OpenAI 系 chat-completions flavor）
# tools 为 OpenAI 格式 [{"type": "function", "function": {...}}]；
# 响应 tool_calls 归一化为 [{"id", "name", "arguments", "arguments_raw"}]，
# 单次响应可携带多个并行调用；带 tool_calls 的空 content 是合法结果。
response = await provider.complete_with_tools(
    [{"role": "user", "content": "帮我看看订阅"}],
    tools=[{"type": "function", "function": {"name": "list_sources", ...}}],
)
print(response.tool_calls)
print(provider.supports_tool_calling)  # False 时由 LLMService 走 prompt 模拟兜底

# token 级流式（issue #83）：delta 增量实时吐出，终止块携带聚合 LLMResponse
# （权威全文 / usage / tool_calls）。未覆写的 provider 走基类一次性回退。
async for chunk in provider.stream_complete([{"role": "user", "content": "hello"}]):
    if chunk.delta:
        print(chunk.delta, end="")
    if chunk.response is not None:
        full_text = chunk.response.content

# 原生 FC 流式：content delta 实时流出，tool_calls 增量在内部聚合、
# 只随终止块出现（agent loop 据此判断该跳是答复还是工具调用）。
async for chunk in provider.stream_complete_with_tools(messages, tools):
    ...

# 每个 chunk 带 provider/model/instance_id；提前 aclose 时 service 用这些字段结算。
# registry 流式入口与非流式一一对应，fallback 只在首个 delta 之前发生：
# registry.stream_complete / stream_chain / stream_provider /
# stream_complete_with_tools / stream_with_tools_chain / stream_provider_with_tools

provider = OpenRouterProvider(
    api_key="or-...",
    model="openai/gpt-4o-mini",
    http_referer="https://example.com",
    x_title="OpenBiliClaw",
)

provider = OrcaRouterProvider(
    api_key="sk-orca-...",
    model="openai/gpt-4o",
    base_url="https://api.orcarouter.ai/v1",
)

provider = RequestyProvider(
    api_key="rqsty-...",
    model="openai/gpt-4o-mini",
    base_url="https://router.requesty.ai/v1",
)

provider = CheaperInferenceProvider(
    api_key="ci_live_...",
    model="gpt-5.4-mini",
    base_url="https://api.cheaperinference.com/v1",
)

provider = GeminiProvider(
    api_key="gemini-key",
    model="gemini-2.5-flash",
)
```

### Codex OAuth 凭据辅助

```python
from openbiliclaw.llm.codex_auth import (
    get_valid_codex_token,
    import_codex_credentials,
    load_codex_credentials,
)
from openbiliclaw.llm.codex_chatgpt_provider import probe_codex_llm

# 导入官方 Codex CLI 登录态，默认读取 ~/.codex/auth.json，
# 写入 ~/.openbiliclaw/codex_auth.json。
credentials = import_codex_credentials()
print(credentials.account_id)

# Provider 运行时会调用它；临期时自动刷新。
token = await get_valid_codex_token()

# 真实能力探测：验证 ChatGPT token 能否调用官方 Codex LLM 通道。
# 结果会持久化到凭据文件，供 CLI --status 与 /api/health 区分
# "已导入" 与 "可调用"。
probe = await probe_codex_llm()  # model 留空 → 自动发现账号可用的 Codex 后端模型
print(probe.ok, probe.message)
```

Codex OAuth 是实验路径：OpenAI 官方 API 认证仍以 Platform API key 为稳定入口；该模块只复用本机 Codex CLI 凭据，不自建 OAuth PKCE 浏览器流程，也不会把 token 打印到 CLI 输出。`auth_mode="codex_oauth"` 使用独立的 `CodexChatGPTProvider`，把请求发往 `https://chatgpt.com/backend-api/codex/responses`（官方 Codex CLI 同款通道），不再把 ChatGPT token 当作 Platform API Key 发给 `api.openai.com`。

### Registry

```python
from openbiliclaw.llm import build_llm_registry
from openbiliclaw.config import load_config

registry = build_llm_registry(load_config())
print(registry.available_providers)  # 实例 ID，例如 ["deepseek-cn", "relay-hk"]
print(registry.default_provider)     # default_chain 的第一项，例如 "deepseek-cn"
print(registry.provider_type("relay-hk"))  # adapter 类型，例如 "openai_compatible"

# 按 [llm].default_chain 依次尝试；响应标记最终命中的实例 ID
response = await registry.complete([{"role": "user", "content": "hi"}])
print(response.instance_id)

# 也可执行一条显式实例链；用于模块自定义链和配置探测
response = await registry.complete_chain(
    ["relay-hk", "deepseek-cn"],
    [{"role": "user", "content": "hi"}],
)

# 精确调用单个实例，不走 fallback
response = await registry.complete_provider(
    "deepseek-cn",
    [{"role": "user", "content": "hi"}],
)
assert registry.is_chat_capable("deepseek-cn")

# 原生 function calling 链（M1）：与 complete_chain 同一套 fallback / cooldown /
# 限流语义，但跳过不支持 FC 的实例；整条链都没有 FC 能力时抛
# LLMToolCallUnsupportedError，由 LLMService 回落到 prompt 模拟。
response = await registry.complete_with_tools(messages, tools)
response = await registry.complete_with_tools_chain(["relay-hk", "deepseek-cn"], messages, tools)
response = await registry.complete_provider_with_tools("deepseek-cn", messages, tools)
assert registry.provider_supports_tool_calling("deepseek-cn")

# 所有 chat-capable 实例的健康检查（embedding-only 项不会收到 chat 请求）
results = await registry.health_check_all()
# {"deepseek-cn": HealthCheckResult(available=True, is_default=True), ...}
```

### 配置草稿探测 API

```http
POST /api/config/probe-service
```

该接口面向设置页，不写配置文件。后端会把请求中的 `config.llm` 合并到当前配置的内存副本，然后按 `kind` 真实打一次目标服务：

- `kind="llm_instance"`：要求 `instance_id`，只探测一个实例，不触发其他实例。
- `kind="llm_chain"`：按草稿中的 `default_chain` 真实执行故障切换，返回最终命中的 `instance_id`。
- `kind="llm"` / `kind="llm_fallback"`：旧客户端兼容入口，分别映射旧默认项和旧备选项。
- `kind="embedding"`：构建临时 `EmbeddingService`，调用 `probe()` 绕过 L1/L2 cache 获取一次真实向量。

chat 探针使用 `max_tokens=4096`，避免 reasoning-first 服务尚未输出最终内容就被误判。LLM 实例 / 链的 outer timeout 使用 `[llm].timeout`，但固定夹在 10–120 秒之间：120 秒是有限控制面预算，同时覆盖 Ollama 约 31 秒的冷加载重试窗口；桌面 Web 与 popup 的 fetch timeout 为 125 秒，确保客户端不会先取消仍由后端合法持有的请求。deadline 到期返回结构化 `ok=false` 与 `LLM connectivity probe timed out after Ns.`，不抛裸 500。其它失败同样以 `ok=false` 的正常响应返回，前端可直接显示实例 / provider 类型 / model / latency / error。active registry 因旧配置构建失败时，该端点仍从提交草稿临时建 registry，并继续通过 RuntimeContext 的 total gate；guided init 运行时也精确放行这个无写入端点，LLM / 整链 / embedding 测试不会再被 POST 写端守卫误判为 `409 init_running`。它不会把 degraded 业务流量或配置保存一并放开。详见 [配置参考](config.md)。

### 配置草稿模型发现 API

```http
POST /api/config/discover-models
```

该接口同样不写配置。请求携带 `instance_id` 与当前页面的 `config.llm` 草稿；后端在内存副本中应用草稿，精确使用该实例自己的 Base URL、API Key、网络策略与认证方式调用 OpenAI-compatible `GET /models`。保存过的 masked key 会按配置更新的既有规则保留真实密钥，响应只返回排序去重后的模型 ID、耗时和安全错误，不回传凭据。它与草稿探测一起列入 degraded 精确 allow-list，因此旧 active registry 坏掉时仍可用 replacement draft 找模型。

- 支持 `openai` / `deepseek` / `openrouter` / `orcarouter` / `requesty` / `api_route` / `cheaperinference` / `ollama` / `openai_compatible`；其他原生协议返回 `ok=false` 与继续手填的说明。`opencode_go` 也在 `ok=false` 一侧：Go 的 `/v1/models` 位于 `/inference/go/v1/models`，不在 OpenAI 兼容 base_url 下，响应提示去 Go 控制台复制模型 ID。
- 拉取失败、端点没有实现 `/models` 或列表为空都不会覆盖页面里已经输入的模型。
- OpenAI Models API 只提供 ID 等基础元数据，没有标准字段声明某模型支持哪些 reasoning effort。响应里的 `reasoning_efforts` 因此标记为 `local_advisory`，用于方便选择而不是服务端能力承诺，输入框始终允许手填。

### LLMService

```python
from openbiliclaw.llm import LLMService
from openbiliclaw.llm.service import module_overrides_from_config

service = LLMService(
    registry=registry,
    memory=memory_manager,
    module_overrides=module_overrides_from_config(config),
)
response = await service.complete_socratic_dialogue(
    user_message="我最近喜欢看纪录片",
    history=[...],
)
# prompt 自动包含用户画像（core memory）和动态 tone profile，空响应自动拦截

response = await service.complete_structured_task(
    system_instruction="你要从用户行为中提取结构化偏好。",
    user_input='{"events": [...]}',
)
# 自动注入 core memory，并以 json_mode 调用 provider

response = await service.complete_structured_task(
    system_instruction="你要批量评估候选内容。",
    user_input="<profile_core>...<profile_recent_context>...<content_batch>...",
    caller="discovery.evaluate_batch",
    inject_core_memory=False,
)
# 已在 user_input 携带完整结构化上下文的高频结构化任务
# (如候选 eval / 推荐分类与 delight / 关键词生成 / 画像分析) 可关闭额外 core memory 注入，
# 让 provider-side prompt cache 前缀更稳定。

# Agent loop 单跳调用（M1）：接收完整 canonical 消息列表
# （system / history / assistant.tool_calls / role=tool 结果）与 OpenAI 格式
# 工具 schema；路由到的 provider 支持原生 FC 时走 native 链，否则把消息展平
# 进 prompt 模拟（解析 {"tool_call": ...} / {"tool_calls": [...]} JSON）。
# 两条路径都不注入 core memory——agent loop 调用方自己拥有 system prompt。
response = await service.complete_with_native_tools(
    messages=[{"role": "system", "content": "..."}, {"role": "user", "content": "..."}],
    tools=tool_registry.llm_schemas(),
    caller="agent.loop",
)

# 流式变体（issue #83）：同路由、同 provider slot、同记账；
# delta 增量实时吐出，终止块为聚合 LLMResponse。agent loop 用它产出 SSE
# delta 事件；prompt 模拟路由保持一次性（单 delta + 终止块）。
async for chunk in service.stream_complete_with_native_tools(
    messages=messages, tools=tool_registry.llm_schemas(), caller="agent.loop",
):
    ...
async for chunk in service.stream_socratic_dialogue(user_message="...", history=[...]):
    ...

from openbiliclaw.llm import is_llm_rate_limit_error

try:
    await service.complete_structured_task(system_instruction="...", user_input="...")
except Exception as exc:
    if is_llm_rate_limit_error(exc):
        # 批量调用方可跳过逐条 fallback，等待下一轮调度重试。
        ...
```

### Dialogue insight prompt

`build_dialogue_insight_prompt()` 和 `build_posture_gate_prompt()` 通过 `structured_core_memory()` 从觉察副本中去除本地追溯编号。日期、观察、趋势和假设证据仍按原义传入。前者的 `<active_list>` 保留每个对象的原文、引用和顺序，同一请求的记忆、清单、话题与对话段都省去 JSON 分隔空白，原话内部的换行与空格不变。无权结算清单的回合传入 `{}`。

```python
from openbiliclaw.llm.prompts import build_dialogue_insight_prompt

messages = build_dialogue_insight_prompt(
    user_message="我支持这个判断，但想把表述改得更准确。",
    assistant_reply="你是在修正范围，而不是否定方向。",
    core_memory=memory.get_core_memory(),
    active_list={
        "speculations": [{"domain": "桌游"}],
        "insights": [{"hash": "2d0a6ff1", "hypothesis": "用户重视原始研究"}],
        "confusions": [{"id": "7", "topic": "桌游"}],
    },
    anchor={
        "kind": "hypothesis",
        "ref": "2d0a6ff1",
        "generation": 3,
        "hypothesis": "用户重视原始研究",
    },
)
```

`anchor` 是可选公开参数。未传或传 `None` 时，builder 不增加任何锚段，继续输出普通 `{candidates, settles}` 契约；传入时只在 user message 增加当前锚和 `anchor.relation` 契约，允许 hypothesis 的 `support/contradict/revise/ambiguous/unrelated` 或 confusion 的 `answer/ambiguous/unrelated`。调用方仍必须用持久化 ref+generation 做 CAS，prompt 中的 generation 不是授权凭证。

### Core-memory 注入默认表（维护/画像类调用点）

`complete_structured_task()` / `complete_with_core_memory()` 默认 `inject_core_memory=True`。
下表记录 Soul 维护类调用点经 Task 8 审计后的最终注入策略；完整逐点理由见
[`docs/profile-usage.md`](../profile-usage.md) 的「Maintenance-caller injection audit」。

| 调用点 | 注入 | 依据 |
| --- | --- | --- |
| `soul/consolidator.py` 簇裁决 | ❌ opt-out | 只按 user prompt 的簇成员列表裁决合并/保留，画像无关 |
| `soul/category_migration.py` 分类映射 | ❌ opt-out | 纯分类名规范化，无用户特定判断 |
| `soul/pool_purge.py` 厌恶精判 | ❌ opt-out | 判定材料（新厌恶 + 全部厌恶 + 候选）已全在 user prompt |
| `soul/dialogue_insight_analyzer.py` 洞察抽取 | ❌ opt-out | prompt 已显式 `json.dumps(core_memory)` 进 user 消息，注入是重复 |
| `soul/layer_updaters.py` role / values / core 更新 ×3 | ✅ 保留 | 更新画像层自身，注入上下文帮 LLM 把证据 connect 到用户情境 |
| `api/app.py` 探针情感判定 | ✅ 保留 | 聊天邻接，在用户自身语境里读语气/意图 |

维护类调用点关闭注入统一用 `llm.task_options.without_core_memory_kwargs(fn)`，它在旧 stub
不支持该参数时安全降级为空 kwargs。

### 结构化 JSON 解析 helper

```python
from openbiliclaw.llm.json_utils import extract_llm_json_list, extract_llm_json_object

scores = extract_llm_json_list(
    response.content,
    wrapper_keys=("scores", "evaluations"),
    preserve_invalid_slots=True,
    item_predicate=lambda item: isinstance(item, dict) and "score" in item,
)

profile_delta = extract_llm_json_object(
    response.content,
    wrapper_keys=("result", "data"),
    item_predicate=lambda obj: isinstance(obj, dict) and "summary" in obj,
)
```

这些 helper 是 MiMo / OpenAI-compatible / reasoning 模型结构化输出的统一容错边界。`allow_singleton=True` 接受格式化为多行的合法 root object，并把它视为一个列表成员；调用方仍应用 predicate 限定自己真正接受的 shape，避免 schema echo 或 prompt 示例被误当作结果。

启用 `preserve_invalid_slots` 时，数组或逐行 JSON 中的坏记录保留空位。已知数组包装可以有前导元数据或再嵌套一层。有效根对象中的无关数组不作为答案。截断时仅接纳自身完整的成员，重复字段和截断的单个对象不能靠补括号变成有效结果。普通 `parse_llm_json_tolerant` 保留前缀恢复行为，按需从长到短尝试前缀，成功即停止。

`extract_llm_json_keyed_objects(content, *, wrapper_keys=())` 返回按唯一键分组的完整对象。支持两层指定包装及被说明文字包围的一份完整映射。识别嵌套、转义与引号内标点，不在不明确的边界猜测下一条记录。由调用方核对业务标识与字段。

### Merged keyword prompt

```python
from openbiliclaw.llm.prompts import (
    build_merged_keywords_prompt,
    parse_merged_keywords_with_presence_and_explore_domains,
)

messages = build_merged_keywords_prompt(
    profile_summary=profile_summary,
    profile_blocks=profile_blocks,
    platform_blocks=[{"platform": "bilibili", "need": 8, "recent_keywords": []}],
    explore_domains_block={
        "need_domains": 5,
        "queries_per_domain": 3,
        "covered_topic_groups": ["人工智能", "认知科学"],
    },
)
keywords, present, explore_domains = parse_merged_keywords_with_presence_and_explore_domains(
    response.content,
    ["bilibili"],
    per_platform_cap=8,
)
```

`explore_domains_block` 是可选项；未传时 prompt 与解析仍按普通多平台关键词生成运行。合法普通平台 key 包含 `weibo` 与 `github`：微博供给说明要求面向中文实时公开讨论，优先具体人物、事件、作品和话题实体，并可搭配“热议 / 回应 / 进展”等微博语境词；GitHub 供给说明要求面向公开代码仓库、开源工具、框架、SDK、模板和工程实践，优先可直接命中 repository name / description / README 的英文技术实体短查询。微博 producer 的 hot 分支仍独立把热搜词当 query seed，GitHub 的 ranked/latest 分支也不消费 planner 关键词。传入 explore block 时，模型可在平台 key 之外额外返回 `explore_domains`，每个 domain 包含 `domain / novelty_level / queries`。这些 queries 会被 runtime 写入 B 站 `discovery_keywords` query cache，因此 prompt 规则要求它们保持探索性、跨域和 B 站可直接搜索，而不是普通兴趣关键词的换皮。

### Inspiration axis-keyword prompt

`build_inspiration_axis_keyword_prompt()` 是 regular / shared inspiration stage 唯一的 LLM 调用（caller `discovery.keyword_inspiration`），一次返回 `{axes[], keywords[]}`。system prompt 是模块级静态常量 `_INSPIRATION_AXIS_KEYWORD_SYSTEM_PROMPT`，其平台枚举包含 `weibo` 与 `github`；所有 per-call 数据（platform guides、已选兴趣、既有轴、fresh evidence、allocation targets）都在 user message 里按稳定→易变排序、`ensure_ascii=False, indent=2, sort_keys=True` 序列化。微博 / GitHub 的 guide 与 evidence 只帮助生成各自 search 关键词，不把 inspiration preview 直接写入候选池；GitHub 的最终查询还必须经过服务端 public-only sanitizer。

`existing_axes[].axis_id` 可为运行时分配的短编号。模型仍在 `axis_id_or_label` 中回传编号或方向名。提示生成函数不修改输入对象，编号和还原由 `InspirationKeywordPipeline` 在单次生成内负责。

Phase 2.1（多平台丰富度修复 F1）在该静态 Rules 里新增一条**产出具体性规则**：`core_concept` 必须锚定 `fresh_evidence` 里的具体实体 / 事件 / 作品 / 人物 / 机制（专名、作品名、具名争议、具体机制），**不得直接复述 interest 或 axis_label**；prompt 内置正反例（反：`新游推荐` 只是话题名 → 不合格；正：`士官长 登陆PS5` / `腾讯网易 新游发布`），并保留出口——某槽位 evidence 确实没有具体锚点时**允许**退回话题级、不硬造专名。该规则是纯静态文本（无 f-string、无 per-call 变量），因此仍满足 byte-identical prompt-cache 契约，`test_prompt_builder_system_messages_are_call_invariant` 覆盖 `build_inspiration_axis_keyword_prompt` 并逐字校验跨两次不同输入的 system message 相同。装配端还有确定性 `is_specific` 排序把"产出具体候选"真正落到"选中具体候选"（见 [discovery.md](./discovery.md) 的 `materialize_platform_keywords`）。

### Prompt layer render cache

```python
from openbiliclaw.llm.prompt_cache import PromptLayerRenderCache, profile_prompt_layers

cache = PromptLayerRenderCache()
blocks = cache.render_json_layers(profile_prompt_layers(profile_summary))
stats = cache.stats()
```

`profile_prompt_layers()` 只负责确定层次和顺序：core / life / interests / style / recent，未知扩展字段进入末尾 `profile_extra`。`PromptLayerRenderCache` 不缓存业务画像本身，只缓存当前层 digest 对应的 JSON prompt block。调用方仍每次从最新 profile 构造 layer payload；digest 不变时复用完全相同的字符串，digest 变化时只替换该层。

### Cognition prompt input views

```python
from openbiliclaw.llm.prompts import build_awareness_with_confusions_prompt

messages = build_awareness_with_confusions_prompt(
    events=events,
    preference_summary=preference_summary,
    soul_profile=soul_profile,
    input_view="compact-v1",
)
```

`build_preference_analysis_prompt()`、`build_awareness_prompt()`、
`build_awareness_with_confusions_prompt()` 与 `build_insight_prompt()` 均公开同一可选
`input_view` 参数，默认值都是 `legacy`，所以直接调用者不会因升级隐式切臂。`compact-v1`
只改变 user message 的确定性投影和区块顺序；模块级 system message 与结构化输出契约不变。
生产 `SoulEngine` 的三个 task-scoped 配置值决定 Preference、Awareness-with-confusions 与
Insight，plain Awareness 则固定传 `legacy`；replay 显式传入两臂，不读取生产默认值。

`build_awareness_with_confusions_prompt(input_view="compact-v1", ...)` 的画像和偏好使用 `_compact_task_json`，近期觉察、活跃洞察、已有疑惑、本批事件使用 `_compact_task_rows` 分行。各段仍为标准 JSON。`scripts/benchmark_token_inputs.py --awareness` 比对系统指令、六段数据和当前事件引用。见[三种批量的输入回放](../testing/2026-12-27-token-quality.md#带疑惑的觉察输入)。此前的真实服务测试覆盖视图选择，本次排版仅做离线验证。

`render_awareness_lookback(historical, *, input_view="legacy")` 仅返回只读历史的 JSON 数组。紧凑视图使用 `build_cognition_event_view_v1` 和 `_compact_task_rows`，保留可读反馈、时间与撤销标记。`current_evidence_ids` 由调用者单独投影。

Phase 3 在 builder 之外收紧**请求集合**，不新增模型专用格式：Preference 自动预算回退从
每个剩余 offset 对实际独立 chunk prompt 做精确最大前缀搜索，避免把只存在于完整请求的旧
preference 体积按事件比例重复计算，也避免后段事件尺寸偏斜造成不必要的递归拆分；Insight prompt 只携带最新 20 条 + 最新 20 条 judged/validated 假设（去重后
最多 40），持久层仍合并完整 hypothesis ledger。两条路径保持 system message、JSON schema、
reasoning、输出上限和 provider 路由不变，因此不依赖具体 tokenizer 或 prompt-cache 实现。
`scripts/replay_token_diet_phase3.py` 支持只渲染与固定 SenseTime 单实例 A/A+B；真实模式强制
temperature=0、单并发、可配置请求间隔、禁用 fallback，并对 provider usage、route、结构质量、
完整历史 merge 和隐私泄漏 fail closed。可选 `--keyword-e2e` 另在 disposable SQLite 中验证
digest 宽限的规划、领取、真实 B 站搜索、模型评估、准入缓存和 yield 回填，绝不写生产库。
2026-08-06 的固定 `openai_compatible/deepseek-v4-flash` 重放中，Preference / Insight 的
provider prompt token 分别减少 `44.72% / 45.96%`，total token 分别减少 `41.46% / 41.35%`；
偏好兴趣重合、creator、格式修复与洞察结构/重复门均通过。关键词 planning 从
`1 call / 9098 tokens` 降为零调用，并继续通过真实 B 站搜索、评估、入池与 yield 回填。

生产 Insight 在 Phase 3 固定窗口之上继续使用 provider-independent 的加权选择器：最近 8 条与
最近 8 条 judged/validated 为锚，当前 awareness/profile 相关性最多取 16 条，置信度、证据、
裁决、重复支持和多样性再取 8 条并补满最多 40 条。同状态近重复只竞争 prompt 槽，不修改持久
对象；confirmed/rejected/unjudged 冲突分别保留，模型输出仍与完整 ledger merge。固定窗口 helper
继续作为异常回退与历史 replay control。

`scripts/replay_weighted_insight_context.py` 先做只读 render，再固定 SenseTime 单实例执行
fixed A1/A2/A、weighted B，并用同一 input digest 的完整历史 F 作为 provider usage 基线；F 可从
已经逐项通过 route/schema/usage 校验的隐私安全 artifact 复用。442 条快照的 weighted prompt
为 `27725` token，较完整历史 `48523` 少 `42.86%`，较固定窗口 `26724` 多 `3.75%`；最终 B 的
严格 schema、repair、重复、完整历史 merge 与 A/A 结构噪声门全部通过。passing artifact SHA-256
为 `932c5d955b7449b88065e8a5aec408966e40e0c02c2fd8ee506ff11b68e75932`。

#### Runtime 全局补货优先 admission

`LLMConcurrencyGate.update_inventory(available=..., target=...)` 只消费 canonical durable snapshot，产生 `healthy / refill / empty` 三态。后台先取得 cancellation-safe `RefillAdmissionSemaphore`，再取得 total priority permit；退出时逆序释放，因此后台 holder 不会在等待 total 时占住交互保留槽。

`feedback_preference_admission()` 只在统一兴趣线处理达到阈值的兴趣层反馈时生效。`LLMConcurrencyGate.slot()` 仅对该作用域内的 `soul.preference` 和 `soul.preference.chunk` 标记请求，排队后由其他任务唤醒时仍使用入队时的标记。空库存保护期间，只有没有补货请求排队、没有其他维护请求执行且后台有空位时才提前放行。普通维护请求仍使用原来的 300 秒等待保护。

#### 后台 LLM 预算：请求级准入 + 跨进程共享（issue #344）

`scheduler.llm_budget_max_calls / llm_budget_window_seconds` 由 `LLMConcurrencyGate` 在**每次后台请求**上执行：`slot()` 取得并发槽后、yield 之前调用 `_admit_background_call()`，额度用尽抛 `LLMBudgetExhaustedError`（`llm/base.py`，继承 `LLMRateLimitError`，消息带 `N/M` 与配置项名），请求根本不会发到 provider；被拒绝的请求不记账，取消/排队中的请求也不消耗额度。`pause` / `warn` 模式下交互 caller（`soul.dialogue`、`api.config_probe` 等）不受次数预算影响；只有 `budget_on_exceed="stop"` 会连交互调用一起拒绝（见下节）。

计数落在 `background_llm_budget` 表（单行，`BackgroundBudgetLedger`，`llm/budget.py`）：`try_acquire()` 是一个 `BEGIN IMMEDIATE` 事务，窗口过期先重置、额度已满返回 False、否则 +1 放行，因此同一数据库上的 daemon / API / 桌面 worker / CLI 进程共享同一份额度。ledger 不可用时降级为进程内计数并打 WARNING（预算保护不因数据库抖动阻塞出网）。`apply_background_budget_config(gate, config)` 由 CLI、API app、runtime context 与 OpenClaw bootstrap 在构造 gate 后调用，把配置与 ledger 一起装上；`status_payload()` 新增 `llm_background_budget_{max_calls,window_seconds,calls,shared}`。

`LLMService` 在 provider 错误包装处显式放行该异常（`except LLMBudgetExhaustedError: raise`），避免被折成 `LLMProviderExecutionError` 丢失类型；`AwarenessAnalyzer` / `InsightAnalyzer` 同样放行，供 `CognitionCycle` 在分片之间停下。

| 流量类 | total priority | 说明 |
|---|---|---|
| interactive | 0 | `soul.dialogue*`、`api.sentiment`、`api.config_probe`、`agent.chat`、`agent.task`、`recommendation.director.plan`，仅经过 total gate |
| refill.expression | 1 | 推荐文案回填，补货最高优先 |
| refill.evaluation | 2 | 候选 batch / single 评估 |
| refill.supply | 3 | durable inventory 低于目标时动态升级的关键词 / 原料生成；包含 `discovery.explore.queries` 与 `sources.*.extract`，防止 supply 等库存、库存又等 supply 的循环 |
| maintenance | 4 | Soul、评测、purge、`recommendation.director.preplan` 与健康库存下的 discovery；未知 caller 也落此类 |

#### 每日花费上限（issue #353）

次数预算管不住金额：120 次短评估和 120 次长生成的账单可以差十倍。`scheduler.daily_budget_cny` 以**本地日历日**为窗口，在每次 LLM 请求前读取 `llm_usage.estimated_cost_cny` 的当日累计；`scheduler.budget_on_exceed` 决定超限行为：

- `pause`（默认）：只拒绝后台自动调用，聊天 / 设置 / 手动命令继续可用；
- `stop`：交互调用也拒绝（`LLMDailyBudgetExceededError`，`budget_exceeded` 诊断码，不会被误报成 provider 限流）；
- `warn`：全部放行，只记日志与事件。

执行点仍是 `LLMConcurrencyGate.slot()`：后台分支在 `_admit_background_call()` **之前**调用 `_reserve_daily_budget()`，因此被金额拒绝的请求不会顺带烧掉一次次数额度；交互分支只在 `stop` 模式下检查。预留写入共享 SQLite `background_llm_budget_reservations`（30 分钟 TTL），跨进程/热重载可见；`0` 或负数关闭 cap，`daily_budget_reserve_cny=0` 关闭预留但仍按已花金额拦截。

`UsageRecorder.record_discarded(response, *, caller="")` 接收本次请求中没有交付的响应，沿用模型、缓存计价、费率档位和校准系数。调用方用 `LLMService` 时，OpenAI 兼容适配器在非流式加大输出额度、去掉格式限制、补发禁用推理参数、候选为空或最终无有效输出时传入服务商返回的用量。没有输入和输出计数时跳过。普通 `record()` 对成功但没有用量的响应仍按原规则估算。旧记录器没有新方法时只接收最终响应。

`DailySpendLedger`（`llm/budget.py`）用 `local_day_window()`（`local_day.py`）把本地零点换算成 UTC 文本区间，查询落在 `idx_llm_usage_timestamp` 上，而不是无法走索引的 `date(timestamp,'localtime')`。读失败时仅展示未知估算；准入执行严格读与原子共享预留，pause/stop 所约束的可能收费/未知成本调用 fail-closed，不回退独立进程计数。明确全链仅内置签名免费实例或直接 sponsored 执行可在账本故障时继续（正常账本仍遵守预算策略）；含 BYOK fallback 的链视作可能收费；免费豁免在实际 registry dispatch 上再次 fence，避免在途请求遇到热切换后进入付费 adapter。warn 仅提醒。在途预留保持原 ledger 句柄，关闭预算/切换配置后仍能释放原预留。超限事件 `event_type='budget_exceeded'` 每天最多一条，`BEGIN IMMEDIATE` 内先查后插，跨进程不会重复。`ContinuousRefreshController._llm_budget_allowed()` 同时叠加 `_call_budget_allowed()` 与 `_daily_budget_allowed()`，在环路入口友好暂停并打 WARNING。

金额来自静态价目表，因此有两个配套：

1. 未命中 `PRICING` 的 provider/model 会打一次 WARNING（`_warn_unpriced_once`），不再静默按占位价记账；`openai_compatible` 现在有显式 `default` 行；
2. `llm.cost_multiplier`（`0.1..20`，默认 `1.0`）在 `UsageRecorder` 写库时整体缩放估算。实测账单是估算的 N 倍时设成 N，`llm_usage`、`openbiliclaw cost` 和每日上限就统一到“账单口径”。校准系数只影响新写入的行，历史行不改写。

**2026-11-21 价目校准**：按 models.dev / OpenRouter 的实测价，`deepseek-v4-flash` 为 `$0.15/$0.60` 每百万 token（¥1.08/¥4.32），旧表输出价 ¥2/M 低估 **2.16 倍**，正是 issue #353 里“自估 0.85 / 实际 1.91”的来源；`deepseek-v4-pro` 同步改为 `$0.66/$1.98`。这仍是静态表的止血，长期方案（models.dev + OpenRouter 峰谷窗口 + 用户覆盖 + 余额校准）见 [LLM 价格目录与峰谷调度设计](../plans/2026-11-21-llm-price-catalog-and-peak-scheduling.md)。

超调说明：准入检查的是**已发生花费 + 在途预留**；`scheduler.daily_budget_reserve_cny` 的 per-call 预留放在共享 SQLite `background_llm_budget_reservations`（30 分钟 TTL），并发/跨进程请求不再同时读到同一份余额。但预留是固定 worst-case，不是按本次 prompt 估算：并发 N 个请求各自可能超出自己的预留，极端情况下总超调可超过一个单次调用成本（长推理单次可达 ¥0.1–0.5 量级）。要做精确预扣需要预估 prompt token，收益不足以抵消误判，仍不实现。Embedding 请求不经过该 gate、也不写 `llm_usage`，因此每日上限目前只覆盖聊天 / 评估 / 生成类调用；embedding 费用仍在 `openbiliclaw cost` 之外。

`status_payload()` / `/api/runtime-status` 暴露 `llm_daily_budget_cny`、`llm_daily_budget_on_exceed`、`llm_today_cost_cny`、`llm_daily_budget_state`（`disabled|ok|exceeded|unavailable`）与 `llm_daily_budget_day`；桌面设置页与插件设置页各有一行“今日已花 / 上限”。

#### 价格目录：按 provider / 模型 / 时刻解析（issue #353 后续）

`llm/rate_card.py` 把“当前价格是多少”从静态表拆成可解析的 `RateCatalog`：

- 随包 `pricing_catalog.json` 由 `scripts/build_llm_price_catalog.py` 从 models.dev（324 providers / 10,018 models 的 input/output/cache 价）与 OpenRouter（476 models 的 UTC 峰谷窗口、长上下文档位）生成；当前快照 16 providers / 2,007 models / 5 个峰谷模型 / 54 个档位模型（其中直连 DeepSeek V4 Pro 来自官方价表）。
- 解析优先级：用户 `[llm.pricing.overrides]` > provider+model 精确卡 > 同模型跨 provider 的**最高价**（未知中转站的保守上界）> 静态 `pricing.py` 回退。`0` / 缺失价不会当免费；`ollama` / `sponsored` 这类显式免费 provider 单独处理。
- `RateCard.effective(now, prompt_tokens)` 同时应用长上下文档位与 UTC 峰谷窗口；无窗口的 provider 不会被假装有谷时。直连 `deepseek-v4-pro` 用 [DeepSeek 官方美元价表](https://api-docs.deepseek.com/quick_start/pricing/)：北京时间周一至周五 09:00–12:00、14:00–18:00（左含右不含），缓存命中、未命中及输出均为谷价的 2 倍；周末及内置的 2026–2027 年中国放假日期不进入峰时（之后的假期数据需随版本更新）。生成器保留这条直连规则，带相同谷价但缺该窗口的旧目录也可读出峰价。Flash 仍使用原有路由窗口。
- tariff 与长上下文档位都按 **provider + model** 绑定：同模型的其他 provider / 中转不会继承直连 Pro 官方峰谷价（OpenRouter 仍可使用其自己发布的路由窗口），用户 `[llm.pricing.overrides]` 也不会被 catalog 的窗口或档位改写。未知中转报价用同模型跨 provider 的最高价，`0`/缺失价视为 unknown。
- `UsageRecorder.catalog` 暴露本次结算使用的 `RateCatalog`（只读）；有 catalog 时走 catalog 计费，并把 `exact` / `derived_relay` / `user` / `fallback` 写入 `llm_usage.cost_confidence`；`openbiliclaw cost` 会提示低置信花费占比。`openbiliclaw price --provider … --model …` 可查看当前档位、下一次切换与 CNY 换算。
- 静态表仍保留为兜底，DeepSeek 现价（`$0.15/$0.60` 每百万）已同步。
- 目录可用 `openbiliclaw price --sync` 刷新到 `data/pricing_catalog.json`（原子写，失败保留旧文件）；`catalog_for_runtime` 在 `catalog_path` 为空时优先读该文件，否则用随包快照。
- `llm.cost_aware_routing`（默认关）会在同模型多实例之间按当前价格重排调用链；已知免费 provider（ollama/sponsored/siliconflow_free）按 0 计，不同模型永不互换，未知价格排最后，排序器异常回退配置顺序。
- Claude 的 cache read / cache write 分开计费（write 默认按输入价 1.25x）；流式响应缺失 usage 时按保守 prompt/completion 估算并标 `fallback`，不再记 ¥0。
- 每日预算准入带 per-call 预留（`scheduler.daily_budget_reserve_cny`）：并发请求各自预留 worst-case 金额，避免同时读到同一份已花余额；实际费用仍在响应后按 `EffectiveRate` 落账。
- 峰谷调度已接线（PR #191 的调度骨架）：`scheduler.peak_policy=defer|prefer` 时，`ContinuousRefreshController` 用 catalog 的 `is_peak()`（或手动 `peak_hours`）判断当前是否高峰，再交给 `background_llm_work_allowed()` 的补货水位/交互豁免逻辑；默认 `off`。

导演前台补齐草稿与后台预排共用 `complete_structured_task`，有独立规划截止时间，不注入 core memory；Jev 是另一个 typed decision provider，不进入本 LLM fallback 链或共享它的配额统计。内容摘要与实际反馈不等于 Soul 全画像，详见[导演](director.md)。

当 refill waiter 存在时，新 maintenance 最多一个；没有 runnable refill 时 maintenance 可借用所有空闲后台槽，保持 work-conserving。`empty` 只 park 新 maintenance，绝不会取消或抢占已经进入 provider 的 maintenance。状态输出同时包含 refill/maintenance active、waiting、priority-active 与 inventory state。

用户对话的首个 `soul.dialogue*` 回复本身属于 interactive。回复成功后派发的 `dialogue_insight → preference → profile/pool_purge` 仍保留各自 caller、maintenance 分类和用量归属，但继承 task-local `_background_admission_bypass`：它们跳过 background admission，避免用户明确纠偏在 `inventory=empty` 或后台暂停时反过来等待库存；total gate 与 total priority 仍然生效，不会绕过 provider 总并发或挤掉新的交互请求。

#### 分模块路由

`LLMService` 的 `module_overrides` 来自 `module_overrides_from_config(config)`，每项是“继承全局链”或一条独立的实例 ID 链。
路由不使用 caller 第一段朴素判断，而是内置 bucket。匹配规则支持精确匹配、`.` 子调用和 `_` 后缀调用，因此 `discovery.keyword` 可以覆盖当前的 `discovery.keyword_planner`，也能覆盖后续 `discovery.keyword_*` 形态：

| caller 前缀 | module bucket | 说明 |
|---|---|---|
| `recommendation.evaluate_batch` | `evaluation` | 推荐侧复用 evaluator 做候选评分 / 分类的质量模型 |
| `discovery.evaluate` | `evaluation` | discovery 单条 / 批量内容评估家族 |
| `discovery.eval` | `evaluation` | discovery eval 简写家族 |
| `eval` | `evaluation` | 通用 eval 调用 |
| `discovery.search` | `discovery` | B 站 search query 生成等发现查询任务 |
| `discovery.keyword` | `discovery` | 统一关键词 planner：覆盖 `discovery.keyword_planner` 与 `discovery.keyword_*` |
| `discovery.explore` | `discovery` | B 站 explore domain / query 生成 |
| `discovery.trending` | `discovery` | trending 相关发现生成任务 |
| `discovery.related` | `discovery` | related-chain 相关发现生成任务 |
| `discovery.x` | `discovery` | X / Twitter discovery keyword generation |
| `discovery.douyin` | `discovery` | 抖音 discovery keyword generation |
| `runtime.bilibili_extension_search` | `discovery` | 浏览器插件 B 站扩展搜索 query 生成 |
| `yt_search` | `discovery` | YouTube search query 生成 |
| `sources.xhs` | `discovery` | 小红书关键词 / 抽取等来源发现任务 |
| `recommendation` | `recommendation` | 其他推荐表达、批量文案等调用 |
| `pool_purge` | `soul` | 候选池清理会删除内容，走画像 / 判断质量模型 |
| `api.sentiment` | `soul` | API 情绪 / 语义判断，用户可见且质量敏感 |
| `soul` | `soul` | 偏好、画像、觉察、洞察、聊天等 Soul 调用 |

路由规则：

- `inherit = true`：直接执行 `[llm].default_chain`，全局调整顺序后模块自动跟随。
- `inherit = false`：只执行该模块的 `chain`；第一个实例失败后按链内顺序降级，整条链耗尽就返回错误，绝不再 spill 到全局链。
- 保存时会拦截不存在、被禁用、重复或空的自定义链引用；运行时仍防御性过滤非 chat-capable 实例。
- 旧 `[llm.<module>] provider/model` 会投影成等价实例链；若模块模型不同于端点默认模型，迁移会创建派生实例以保留原意。

### 异常体系

```
LLMProviderError          # 基类
├── LLMRateLimitError     # 429 / rate limit
├── LLMAuthError          # 401 凭据被拒（终态，不重试）；带 provider_name / endpoint
├── LLMTimeoutError       # 请求超时
└── LLMResponseError      # 响应无效（空内容）

LLMFallbackError          # 所有 provider 都失败
RegistryBuildError        # 无法构建 registry（无可用 provider）

LLMServiceError           # Service 层基类
├── LLMResponseContentError  # Service 层空响应
└── LLMProviderExecutionError  # Provider 调用失败
```

`openbiliclaw.llm.base.describe_llm_failure(exc)` 返回面向用户的中文错因，未识别时返回 `None`。特异性顺序为 moderation → auth → quota/rate-limit → timeout / provider / empty response，避免 401 或配额耗尽被降级成泛化不可用。

`classify_llm_failure_kind(exc)` 将明确的 HTTP 402 归入 `rate_limited` 以停止即时修复。`describe_llm_failure(exc)` 对 402 单独提示付款。`is_llm_rate_limit_error(exc, retryable_only=True)` 遇到付款要求返回假，保留真实 429 的退避资格。`is_llm_moderation_error(exc)` 继续识别审核文案和网关码 10013。各函数仍沿异常链检查。

- `describe_llm_failure(exc) -> str | None`：识别 moderation、鉴权、额度/限流、超时、provider 全部不可用、provider/service 空响应。链上存在 `LLMAuthError` 时，鉴权文案会指名被拒的 provider 与 endpoint 主机名（凭据经 `urlsplit().hostname` 剥离）。
- 401 判定不接受裸 `"401"` 子串：auth 桶优先级高于 rate-limit 桶，若 request id（`req-1401ab`）或 402 余额回包里的数字也算，配额问题会被误报成 API key 填错。
- `safe_llm_failure_message(exc) -> str`：公共边界使用；未知异常退化为固定安全提示，不回传上游异常文本。

### `json_utils.validated_text_field`

```python
validated_text_field(value: object, *, field: str, content_key: str) -> str | None
```

校验结构化响应里的单个文本字段：返回去空白后的字符串，遇到非字符串返回 `None` 并记 WARNING。

调用方**必须**把 `None` 当作"该字段不可用"处理(重试或丢弃),不能退回 `str()`。模型偶尔会把整批结果嵌进标量字段(`{"reason": [{...}, {...}]}`),`str()` 会把它转成 Python repr —— 非空、能过校验、最终作为推荐文案展示给用户。

## 配置项

```toml
[llm]
routing_version = 2
default_chain = ["deepseek-official", "deepseek-relay"]
concurrency = 3
timeout = 60

[llm.instances.deepseek-official]
name = "DeepSeek 官方"
provider_type = "deepseek"
enabled = true
api_key = "sk-..."
model = "deepseek-v4-flash"
base_url = "https://api.deepseek.com/v1"
reasoning_effort = "medium"

# 同一个 provider_type 的第二个渠道；实例 ID、凭据、地址和模型相互独立。
[llm.instances.deepseek-relay]
name = "DeepSeek 中转"
provider_type = "openai_compatible"
enabled = true
api_key = "relay-..."
model = "deepseek-v4-flash"
base_url = "https://relay.example.com/v1"

[llm.routes.soul]
inherit = true

[llm.routes.discovery]
inherit = false
chain = ["deepseek-relay", "deepseek-official"]
```

其余 `soul` / `recommendation` / `evaluation` 路由未写时默认继承全局链。Embedding 暂时继续使用独立的 `[llm.embedding]` 配置，其模型、维度和凭据不会被 chat 实例链切换；完整字段、校验与旧格式迁移规则见 [配置参考](config.md)。

## 托管 Ollama 生命周期（v0.3.162+）

`runtime/ollama_supervisor.py` 负责本进程"拥有"的 Ollama daemon 的完整生命周期。

**记录的 daemon 规格**：模块级 `_ManagedDaemon(proc, base_url, models_dir)` 取代了旧的裸
`_managed_proc` 句柄。`proc` 为我们 spawn 的 `Popen`（可发信号），或 `None` 表示"收养"——
仅限专用私有端口（`with-embedding` 的 `127.0.0.1:11435`）在启动时已有 daemon 应答的
force-quit 残留场景；收养只做记录、绝不发信号，但让 watchdog 能在它死后按记录的
`(host, models_dir)` 拉起新 daemon。任何 restart 都复用记录规格：私有 daemon 永远不会
回到 11434、也不会丢私有模型目录。`stop_managed_ollama` 清整条记录。

**端点判定**：`is_managed_endpoint(endpoint)` 做 host:port 归一化比较（`localhost` ≡
`127.0.0.1` ≡ `::1`，scheme / `/v1` path 不敏感）；`may_manage_ollama_endpoint(endpoint)` =
默认 loopback 11434 **或** 已记录的托管 daemon，是 `api/app.py` 两个修复 gate
（not_running / provider_error）唯一使用的谓词。`ensure_managed_ollama(endpoint)` 按记录
路由 not_running 修复的启动动作（私有 → `start_managed_ollama_at(记录目录, 记录端口)`，
否则默认路径）。

**Watchdog**：`start_ollama_watchdog(interval_seconds=30)` 幂等地启动单个 daemon 线程
（`obc-ollama-watchdog`），两条成功启动路径（默认 + 私有，含收养分支）都会自动布防。
每周期探测记录端点：健康即清零失败计数；探测失败且（自有进程已退出，或收养记录不再应答）
才经 spec-aware `restart_managed_ollama()` 重启——探测失败但自有进程仍存活时不动它
（绝不因单次探测失败杀活 daemon）。连续重启失败按 5s 起步、翻倍、300s 封顶退避，
连续 5 次失败后放弃（上报 phase `down` + ERROR 日志），直到 `reset_watchdog_backoff()`
（任何一次成功启动 / 手动修复成功都会调用）或进程重启。重启用 restart-in-progress 标志
与手动修复互斥。

**修复覆盖**（`POST /api/embedding/repair` 的 `may_manage` 判定，其余条件：
`manage_ollama=true` + `ollama_required` + loopback）：

| Endpoint | 记录状态 | not_running 动作 | provider_error 动作 |
| --- | --- | --- | --- |
| `localhost:11434`（默认） | 有/无记录 | 默认路径启动（同旧行为） | spec-aware restart |
| `127.0.0.1:11435`（with-embedding 私有） | 有记录（spawn 或收养） | `start_managed_ollama_at(记录目录, 记录端口)` | spec-aware restart（私有路径） |
| 自定义端口 / 远端 | 无记录 | 409（不越权，同旧行为） | 409 |
| 任意 | `manage_ollama=false` | 409 | 409 |

拒绝原因：`external_ollama`（记录外的 daemon 在应答）、`adopted_alive`（收养 daemon 仍
活着——不能停我们不拥有的进程）、`private_daemon`（`restart_managed_ollama_with_models_dir`
是默认 daemon 的路径迁移工具，对私有记录拒绝）、`restart_in_progress`。

**`OLLAMA_KEEP_ALIVE` 归属**：私有 daemon 完全由我们拥有，`OLLAMA_KEEP_ALIVE=24h` 与
`OLLAMA_HOST` / `OLLAMA_MODELS` 一律**硬设**（用户环境里的 `OLLAMA_KEEP_ALIVE=0` 不会
渗入导致 5 分钟卸载 + 冷启动 502 被误诊为 `model_broken`）；默认 daemon 路径保持
`setdefault`，尊重用户的全局设置。

## 设计决策

1. **retry 与 thinking 策略**：传输 / provider 临时错误走 3 次重试 + 线性退避（0.25s × attempt）；通用 OpenAI-compatible 的 `LLMResponseError` 默认不重试。支持 portable effort 的官方 adapter 默认 `medium`，按各家原生 schema 映射；渠道型 caller 由 service 层默认传 `None`，即跟随实例配置的 `reasoning_effort`，用户可在模型设置里选择 `low` / `medium` / `high` 或留空跟随模型。显式传参仍优先。旧格式即使曾被保存器物化出默认 `medium`，升级后也继续按空值处理以保持原有 wire behavior。Ollama 仍不发送 effort。DeepSeek 例外：显式空值仍发送 `thinking={"type":"disabled"}`；portable `low/medium` 按官方兼容规则归一为 native `high`，`xhigh/max` 归一为 `max`；HTTP 200 但 `content=""` 时额外关闭 thinking 重试一次。per-call effort 直接生成本次请求参数，不修改共享 provider 状态，因此并发探针、短任务和显式 reasoning 不会串档。每个 `provider_type="deepseek"` 实例的 `base_url` 原样传入 SDK，并按 endpoint 决定直连或代理；HTTP 400 记录 provider response body 摘要，避免只看到 `Error code: 400`
2. **fallback 是显式实例链**：chat 按 `[llm].default_chain` 从左到右尝试任意数量的实例；链里可以同时出现多个相同 `provider_type`，因为实例 ID 才是路由与 cooldown 的身份。Embedding 仍使用独立的 `[llm.embedding] provider → fallback_provider`，留空表示禁用，不跟随 chat 链。
   - **何时切到下一实例**：链上遇到 `LLMProviderError` / `LLMTimeoutError` / `LLMRateLimitError`（限流只冷却当前实例 60 秒）或 `LLMResponseError`（HTTP 200 但空 / 坏 content）时继续。链耗尽后统一抛 `LLMFallbackError`，原始错误保留在 `__cause__`。
   - **边界**：`complete_provider()` 是精确单实例调用，不跨实例；模块 `inherit=false` 时执行自己的完整链，但链耗尽也不会 spill 到全局链。不存在、禁用、重复或非 chat-capable 的引用由配置校验拦截，运行时仍做防御性过滤。
   - **兼容**：旧 `default_provider` / `fallback_provider` 和模块 `provider/model` 读取时无损投影为实例链，不自动改盘；新版 UI 保存后才写 `routing_version=2`，首次迁移先保留逐字节旧文件备份。旧二进制不认识 v2，需用 `config-export-legacy` 导出并接受旧 schema 的显式折叠告警。旧 `fallback_enabled` 仍不参与 chat 路由。
   - **init 前置探测**：`InitPrereqs.chat_ready()` 按完整全局实例链依次真实探测；任一实例健康即 ready，因此主渠道故障但后续渠道可用时不会阻塞初始化。非 chat-capable 项永远不会收到 chat health check。
3. **Protocol DI**：`SupportsComplete` Protocol 解耦了调用方和具体实现，测试时可注入 Fake
4. **Prompt 集中管理**：所有 prompt 在 `prompts.py` 中定义，不散落在各模块
5. **统一上下文注入**：`complete_with_core_memory()` / `complete_structured_task()` 默认负责把核心记忆注入到 Soul 相关任务里；已在 `user_input` 自带完整结构化上下文的高频任务可传 `inject_core_memory=False`，或通过 `llm.task_options.without_core_memory_kwargs()` 在兼容旧 stub 的前提下关闭注入，避免动态 core memory 破坏 provider prompt-cache 前缀
6. **OpenAI-compatible 复用**：DeepSeek、OpenRouter、OrcaRouter、Requesty、API Route、Cheaper Inference、OpenCode Go 这类兼容 OpenAI 协议的 provider 复用同一套重试、超时和错误归一化逻辑，只在子类中注入默认地址或额外请求头
7. **Gemini 独立适配**：Gemini 走官方 `google-genai` SDK，不强行复用 OpenAI-compatible 抽象；provider 内部负责把统一 `messages` 渲染成 quickstart 风格的单文本 prompt
8. **Gemini 可选依赖降级**：环境里缺少 `google-genai` 时，`llm` 包和 registry 仍可正常导入；只有真正实例化 Gemini provider 时才会给出明确缺依赖错误。守卫捕获的是 `ImportError` 而非仅 `ModuleNotFoundError`（issue #80）——SDK 装上了但其原生传递依赖加载失败（如 Termux/Android 下 `cryptography` 的 manylinux 轮子 dlopen 失败）同样降级而不是让 CLI 启动即崩，实例化报错会附带底层 import 失败详情
9. **Prompt 风格集中收口**：推荐、画像和聊天的“老B友”语气由共享 `ToneProfile` 驱动，不允许各模块各自发散成不同人格；用户自定义语气（`[soul] reply_style`，issue #255）只允许经 `_render_tone_profile()` 这一个缝以追加行形式进入语气块，默认空值保持 prompt 逐字节不变；`[soul] dialogue_tone_prompt` 是唯一例外，可整体替换对话 prompt 的语气块（仅 `build_socratic_dialogue_prompt`，其余 builder 无此参数）
10. **Prompt-cache 约定**：高频结构化 builder 的 system prompt 必须保持静态；user prompt 按“tone / 画像 / 长期偏好 / 来源上下文 / 本批内容或历史”从稳定到易变排序，并使用确定性 JSON。使用完整 `profile_summary` 的高频链路优先经 `profile_prompt_layers()` 分层渲染，稳定层放前、recent 层放后；调用方不得再把同一份动态画像通过 core memory 追加进 system prompt，便于 DeepSeek / Claude / OpenAI / Gemini 的 provider-side prompt cache 复用前缀
11. **结构化输出只在 helper 处放宽**：业务模块不再各自手写 JSON 截取逻辑；容错集中在 `json_utils.py`，模块侧用 predicate 收紧语义，避免一个 provider 的异常 shape 修复污染其他任务。
12. **分模块链不隐式改意图**：默认 `inherit=true`；显式自定义链只在链内降级，引用失效或整链失败都不会偷跑到全局链。旧模块 model override 在迁移时成为独立派生实例，避免修改共享实例或污染其他模块。
13. **Codex OAuth 使用独立官方传输**：`auth_mode="codex_oauth"` 不再给 `OpenAIProvider` 注入 Platform API token，而是构造 `CodexChatGPTProvider`，请求发往 `https://chatgpt.com/backend-api/codex/responses`（官方 Codex CLI 同款通道），401 时安全刷新并重试一次。该模式只允许官方 Codex 域名，防止 ChatGPT OAuth token 泄露给 OpenAI-compatible 代理或 `api.openai.com`。
14. **失败分类先于批响应解析**：共享 classifier 保持 rate-limit / no-provider / auth / invalid-response 的特定语义优先级，并额外识别连接失败与 HTTP 500/502/503/504；调用方只把 provider transient 交给协调器退避，不把 JSON shape 错误误判成网络失败。

15. **输出语言只进 user prompt**：`i18n/output_language.py` 生成按 locale 字节稳定的
    `<output_language>` 指令，由聊天与推荐理由 builder 追加到 user prompt 末尾；system prompt
    保持静态（跨 locale 字节一致），因此 provider prompt cache 不受影响。内部评估 / 抽取 /
    关键词规划不接该指令，避免行为在不同语言间漂移。`output_language=""` 是显式 no-op，
    保持既有 prompt golden 不变。`zh-Hant` 额外带「只用繁體字」字符约束（真实 provider 实测：
    只说 Traditional Chinese 时首轮仍可能回简体）；配置保存/应用提示同样按新语言返回。

### 固定画像合并子契约 API（兼容保留）

`execute_task(caller="soul.consolidation", user_payload={"likes_clusters": [...], "dislikes_clusters": [...]})` 是保留的 contract2 入口；完整 SDK 见下节；user_text/system_prompt 仅作本地旧 Prompt 漂移检查。未知类型或嵌套额外字段失败；Runtime 对同一结构独立复核，不信任 Python 的校验结果。模型、目标和温度不能通过请求覆盖。

`to_policy_task()` 输出 canonical system_prompt 与 hash，policy 生成仍无需任何 Key。新增请求类型必须补齐公共注册/结构、私有 renderer 与共享测试，不能只改签名 Policy 白名单。


### 普通实例中的受保护 SDK

| 已实现能力 | 公共 API / 边界 |
| --- | --- |
| 普通 LLM 适配 | `SponsoredChatAdapter(model, settings)` 实现 `LLMProvider`，类型为 `siliconflow_free`；`build_llm_registry()` 与其他类型一起构造。响应带普通 `instance_id`、实际模型及零费用 Provider 类型。 |
| 唯一路由 | `LLMService` / `LLMRegistry` 不再全局拦截免费方案；默认链、模块链、精确实例探测与流式备用规则一致。未列入链的自有实例不会被调用。 |
| 固定任务与工具 | `sponsored_call(caller, task=...)` 用请求级 ContextVar 传递签名任务，`stream_in_sponsored_call()` 仅在向上游取下一帧时绑定上下文、取消时关闭流，普通路由选中免费实例后才执行 SDK。工具仍使用项目模拟协议；文本和工具响应经过真实 Rust SSE。 |
| 独立向量 | `build_embedding_service()` 通过普通 dedicated provider 分支构造 `SponsoredEmbeddingAdapter(settings)`；固定 BGE-M3/1024，保留旧云端缓存 provenance，和本地空间隔离。无需启用免费 LLM。 |
| 本地分钟限流恢复 | `SponsoredProvider` 普通 / Embedding / 流式 IPC 识别 Rust 明确的 `RATE_LIMITED: local rate limit reached`，等待 60 秒后只重试一次；共用原请求截止时间，传递剩余预算。已输出帧、上游 429、鉴权、日/月配额不进入此等待。持续本地限流不切另一个共用账本的免费模型。 |
| 实际路由预算 | `uses_sponsored_route(service, caller)` 按模块有效链判断小模型批量/证据约束；自有模块链不受全局免费状态影响。 |

`shared_sponsored_provider(model=..., settings=...)` 固定每个实例一个获批模型，并关闭内部跨模型互备；备用模型须显式作为另一个实例加入普通链。池仍按事件循环、命令、模型和设置隔离，1前台＋2后台工作位共享安装账本。相同模型配置复用池，不同实例的模型选择不会串用。

SDK 保留原同模型有界重试、输入预算、签名/额度/凭据校验。可用性错误保留 cause 并映射到普通 Provider 异常，上游 429 进入现有 cooldown；本地分钟限流先作表中有界等待，仍失败才上抛；契约错误不被付费备用吞掉。已经输出的流不跨实例重放，取消时关闭 upstream iterator。上下文 8B/4B 分别为128K/256K，UTF-8 字节护栏是保守估计，不静默截断；BGE 输入上界8192字节。

`approved_registry()`、固定 task ID 与签名 Prompt 字节不变；本次不发布新 SDK。无显式思考的文本/工具调用默认关闭思考；8B 结构化请求输出预算至少2048时沿用 low。模型的事实忠实性和工具选择能力仍需业务校验，路由统一不等于能力全面提升。

旧 `build_sponsored_embedding_service()`、显式注入 SDK 的 harness 入口保留兼容；生产工厂使用普通实例和独立 Embedding。状态由 `sponsored_status()` 按实际启用的聊天/向量能力聚合，单次聊天成功不会清除向量故障。真实请求与回归见 [本次验收](../testing/2026-11-06-unified-providers.md)。

### 已申请模型的独立实测配置

`llm.sponsored_live_profile.granted_test_registry(chat_model)` 只接受 `Qwen/Qwen3-8B` 或 `Qwen/Qwen3.5-4B`，用于配套签名测试包，不改默认注册表。文本向量绑定 `BAAI/bge-m3`、1024维，不注册图片向量任务；仅4B配置注册视觉任务。`SponsoredProvider.embedding()` 根据当前注册表校验响应模型和维度，不再固定假定所有签名包都使用Qwen-VL向量空间；未注册的能力在子进程启动前失败。

### 2026-11-05 可靠性边界

工具结果后继续携带原始用户任务，提醒完成尚缺的工具步骤；工具执行及写入授权仍由Core控制。画像提示将职业、年龄和经历限制为明确自述，示例不再示范心理和生活经历断言；推荐单条与批量提示禁止补写内容细节、用户经历或串用候选。提示约束不能保证语言模型无事实错误，必须结合真实业务输出验收。

交互流式请求在任何原始delta或终帧之前遇到上游/可用性错误时，同一所选模型最多重试一次；已输出内容（包括尚未交给工具执行器的JSON）后不重放，配额/契约错误不走该重试。无显式思考的交互请求共享一个最多300秒的首个非空delta时限（11月8日长任务修复，取代原30秒），覆盖同模型重试、退避、免费互备和长输入；若用户完整请求超时更短则取更短值。首段输出后沿用正常请求时限，显式思考沿用正常时限。这是11月8日结合27–85秒冷响应调整后的暂定值，不是供应商SLA；模型变更后需要重新测量。

明确以 `tool_call` / `tool_calls` 开头但JSON语法损坏的完整回复，在工具尚未执行、未向用户输出正文时最多请求一次格式纠正；再经原有严格JSON解析、工具白名单和Core参数/授权校验。纠正失败明确报协议错误，不能把坏JSON当作成功答案；不从损坏内容猜测或直接执行工具。普通JSON答案和已显示的回复不进入此纠正，成功时usage合计两次调用。

结构化 `complete(json_mode=True)` 允许根对象或数组；若返回值整体是Markdown JSON围栏且围栏内可严格解析为对象/数组，则移除外层围栏后交给业务校验。不改正文数据、不提取夹在自然语言中的JSON、不修补不完整JSON，普通文本请求保留代码围栏原文。真实4B搜索查询复测定位了此格式差异，防止正确查询因围栏触发本地兜底。


## 免费中继与元信息交付（v0.3.234）

`RelayStore.reserve(device, tokens, attempts=1)` 按最多3次上游尝试原子预留请求数和Token，失败不退款；服务端非流式调用使用3次，流式使用1次，防止不确定的重试消耗漏算。

| 已实现能力 | 公共接口与边界 |
| --- | --- |
| llm | `SponsoredRelayProvider` 继承现有完整任务、工具模拟、模型互备、embedding 校验，以 HTTPS 发送固定任务。公开构造 `SponsoredRelayProvider(url, device_path, **kwargs)`；短期 Token 仅在内存，设备签名绑定方法/路径/正文/时间/nonce/Token。`SponsoredProviderPool` 新增 `worker_count=3`、`shared_queue=False`；本地仍为 1+2，服务端默认 12 个共享 worker，单设备最多 3 路。中继失败不退回本机共享 Key；使用自有渠道仍需显式开启。 |

提前关闭原生工具调用流时，注册器和路由层级向下关闭生产者及 HTTP 响应，结算已取得的用量，再释放提供方并发槽。停止等待不保证第三方立即停止其服务端算力。
