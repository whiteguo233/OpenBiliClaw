# 聊天 Agent Loop（聊一聊）

## 审批 Fail-Closed、防 TOCTOU 与循环预算加固（待发布）

| 已实现能力 | 合同 |
| --- | --- |
| `ToolRegistry.dispatch` 默认 fail-closed | `hard_write` 工具未获显式 `approved=True`、有效 `approval_gate` 授权或活跃 `ApprovalStore` `executing` 租约时，一律返回 `error="approval_required"` 拒绝执行；拒绝非 dict 参数；`validate_tool_arguments()` 强制校验 `minimum`/`maximum`/`minLength`/`maxLength` 与有限数值。 |
| `update_config` 显式白名单 & 代理脱敏 | `agent/tools/config_tools.py` 改为显式允许修改的安全标量白名单，拒绝 `bilibili.browser_executable`、`api.auth.enabled`、`llm.*.base_url`、`network.proxy`、`logging.directory`/`filename`、`storage.*` 等高危键；`get_config` 对代理 URL 中的 `user:pass` 脱敏。 |
| 自定义来源审批防 TOCTOU | `activate_discovery_source` 通过 `Tool.approval_fingerprint` 将草稿内容 SHA-256 绑定至 `ApprovalRecord.content_fingerprint`，批准执行前重算比对，草稿被篡改时以 `approval_fingerprint_mismatch` 中止。 |
| `AgentLoop` 超时与非进展熔断 | 增补单工具超时（默认 60s）、单轮总超时（默认 300s）与单跳工具上限；同轮重复 `hard_write` 审批自动去重不刷卡，连续相同失败或已提交审批的调用触发非进展熔断并无工具收尾。 |

MiniMax M4 / Flash 经 OpenRouter 调用工具时，将该轮的结构化推理块按原序带回下一次请求，不混入回复正文，也不复用到后续工具轮次。

## 长记忆精确读取（2026-11-06）

| 已实现能力 | 合同 |
| --- | --- |
| 原值查询 | `read_memory` 对原始记忆层支持JSON Pointer，直接返回指定字段，避免把整层交给模型检索。 |
| 有界且只读 | 保留读权限；拒绝无效转义、越界索引、缺失路径、过深路径和超长结果，不截断精确值后伪装成功。 |

公开API与调用约定：`read_memory({layer,json_pointer,max_chars?})` 返回 `{layer,json_pointer,value}`。路径最长512字符/32层，数组索引从0开始，`~1`表示斜线、`~0`表示波浪号；不能与笔记key/keyword混用。笔记key传入斜线路径时明确提示改用json_pointer。工具保证取到的原值，模型最终措辞仍需单独验收。


## 概述

`src/openbiliclaw/agent/` 承载「聊一聊」对话的多跳 agent 运行时（设计共识：
`docs/plans/2026-09-23-chat-agent-loop-design.md`）。M1 交付后端核心三件：
JSON Schema 工具注册表、provider 原生 function calling、多跳 `AgentLoop`；
M2 把 loop 接上了聊天 SSE 端点（真流式）；M3 交付 14 个 v1 标准工具；
M4 交付 skill 体系（SKILL.md 加载、4 个内置 skill、会话绑定与切换）；
M6 交付任务中心（durable 后台任务 + 建议清单回报）；
M7 交付 L2 审批门（hard_write 工具逐项审批 + 审计台账）；
M8 交付桌面 Web 前端（`web/desktop/`）：agent loop 真流式过程展示
（`assets/js/chat-agent-core.js` 桌面侧 SSE 解析与过程流渲染，503 回退旧
`/api/chat/stream` 单跳流式）、会话侧栏、skill 切换、审批卡与任务中心，详见
[desktop-web 模块](desktop-web.md)；
M9 交付移动 Web（`web/js/views/chat.js`）与插件 popup（`extension/popup/`）
两端前端：agent loop 真流式过程展示（`web/shared/agent-chat.js` 共享 SSE 解析
与过程流渲染，503 回退旧单跳流式）、会话列表、skill 切换、审批卡与任务中心，
详见 [extension 模块](extension.md)（桌面 Web 为 M8）。

## 已实现功能

| 任务 | 状态 | 说明 |
|------|------|------|
| 历史搜索 | ✅ | 长文本优先显示关键词附近的原话，保留用户与助手角色。空间不足时整行省略较旧记录，两类来源都能显示最近的命中。 |
| M1 JSON Schema 工具注册表 | ✅ | `agent/tools/registry.py`：`Tool`（name / description / JSON Schema parameters / permission_level / handler）+ `ToolRegistry`（注册、按 skill 白名单 `subset()`、按权限 `filter_by_permission()`、`llm_schemas()` 渲染 OpenAI 格式、`legacy_schemas()` 渲染旧扁平格式、参数校验 + 同步/异步 dispatch） |
| M1 SOURCE_TOOLS 迁移 | ✅ | `agent/tools/source_tools.py` 是 probe_web_source / create_source / list_sources / toggle_source 的唯一事实来源（JSON Schema + 权限级：probe/list=read，create/toggle=hard_write）；`sources/tools.py` 保留 `SOURCE_TOOLS` 旧扁平结构与 `SourceToolDispatcher` 同步接口。读取沿用原处理器，写入仍需审批 |
| M1 原生 function calling | ✅ | 见 [llm 模块](llm.md)：OpenAI 系 chat-completions flavor 原生 FC，其余 provider 走 prompt 模拟兜底 |
| M1 多跳 AgentLoop | ✅ | `agent/loop.py`：`AgentLoop.run()` 异步生成器逐跳产出事件，默认 64 跳上限（`[agent]` 配置），超限后无工具收尾汇报 |
| 指定链接综合 | ✅ | 内置口味伙伴在指定原文已有可用片段、无需继续调用工具时，精简角色操作说明，提供已读原文引用格式，保留逐页证据和引用检查 |
| 工具协议正文防护 | ✅ | `agent/tool_text.py` 在流式正文及最终回复中检查独立的工具 JSON（含误包成 JSON 代码块的调用），隔离该段及后续未经执行支持的声明；只处理完整、已注册工具的协议封套，普通正文实时输出，其他代码/引用及用户明确要求的原样数据保留。无正常答复时仅纠正一次，再次失败上抛；不会从正文执行工具 |
| 明确调用的执行记录检查 | ✅ | `explicit_tool_requests()` 只识别用户原文中直接点名已注册工具的调用指令；没有调用记录时暂存正文并最多纠正一次，仍无调用则失败。失败调用和审批登记都计为尝试，检查本身不执行或重放操作。 |
| 重复读取收敛 | ✅ | 连续两轮成功的只读工具、参数及完整结果均相同，模型又提出同一组调用时，第三次不执行，使用已有结果做一次无工具汇总；不同参数/结果/工具及写操作不触发此规则 |
| M2 SSE 流式接线 | ✅ | 新端点 `POST /api/chat/agent/stream` 真流式转发 `AgentEvent`；`SocraticDialogue.stream_agent_reply()` 复用 persona prompt / 历史 / 学习队列；除 `delta` 外的 loop 事件随 turn 落 `payload.agent_events`；旧 `/api/chat` 与 `/api/chat/stream` 保持共存 |
| M2.5 token 级流式（issue #83） | ✅ | `LLMProvider.stream_complete()` / `stream_complete_with_tools()`（基类一次性回退，OpenAI 系 chat-completions flavor 真流式）→ `LLMService.stream_complete_with_native_tools()` / `stream_socratic_dialogue()` → `AgentLoop` 每跳产出 `delta` 事件（工具调用阶段内容同样逐 token 流出，该跳若带 tool_calls 则由 `thinking` 全文接管）→ SSE `delta` 事件（不落 `agent_events`）；`SocraticDialogue.respond_stream()` 让 legacy `/api/chat/stream` 与 CLI `chat` 在无工具配置下逐 token 输出（工具回合保持一次性最终回复）；registry 流式链只在**首个 delta 之前**允许 fallback（已吐字后失败直接上抛，避免重复文本） |
| M3 扩展工具集（含 Web probe 共 18 个） | ✅ | 见下文「v1 标准工具集」：`AgentToolContext` + `build_agent_tool_registry()` 总装，read / soft_write / hard_write 三级权限，handler 全部防御性降级 |
| 渠道调度 | ✅ | 独立检索每批最多三路，共用浏览器的扩展任务串行，结果按来源轮流打开。每次检索独立计步。 |
| 研究回合 | ✅ | 共享来源限制与步骤预算。对比时区分预览和已读原文，核对链接，模型中断时保留材料及缺口。选购分别保留不同型号。 |
| 查看来源片段 | ✅ | 逐条查看读到的原帖、字幕、转写、作品数据和缺口。指定链接可保存字幕轨或本机转写的 TXT，起止时间齐全时支持 SRT。 |
| 受限平台历史收录 | ✅ | 显式关键词搜索遇到登录、验证、断开、超时或访问限制，可查同一平台收录的正文或简介，只有标题则不自动打开。保留原始限制与材料来源。 |
| 有界续读 | ✅ | 先覆盖各份原文，再按实际游标轮流续读同轮缓存。多页仍计一份原文；未读完或缺少指定数值条件时明示证据缺口。 |
| 明确排除在线平台 | ✅ | “全平台搜索，排除 GitHub”只排入其余已注册平台。原文读取、模型建议和通用网页跳转再核对范围，不借泛搜扩大渠道。 |
| 指定原文与结论归属 | ✅ | 引用的 URL 通过核对后，再按所引片段核对明确标识、逐字引文、版本和条件。可识别的不符改为说明缺口，不额外请求模型。 |
| 深度搜索的证据核对 | ✅ | 区分单站深读与跨站核对。仅限指定链接的研究逐条检查引用，原文齐全时只纠正回答，不重复取材。[回归与边界](../verification/2026-12-14-chat-depth.md) |
| 多平台内容研究 | ✅ | 明确要求列全时跟随游标，要求打开第一条或逐条打开时按实际 URL 调用阅读工具，两者共用回合步数预算。空页会保留实际平台筛选。跟进有序清单时复核对应原链接，逐字引用直接使用读取结果。明确询问材料层级时补上实际取得的简介、标题等。用户点名 owner/repo 并要求对照本地与线上材料时，读对应的本地身份与原仓库链接，都会出现在工具轨迹中。默认口味伙伴在当前回合组合本地检索、平台搜索、原文阅读和按引用追问；[用户场景](../plans/2026-12-03-chat-content-research-spec.md) |
| 公开来源与长文分页 | ✅ | 搜索、网页和内容读取按本轮工具上限保留完整来源。使用实际 JSON 长度决定正文与下次续读位置。 |
| 记忆读取预算 | ✅ | `read_memory` 使用紧凑 JSON，分页预留定位信息和下一页偏移量。外层工具截断标记也计入字符上限。 |
| 公开网页与聊天笔记 | ✅ | search_web/read_webpage 按需联网并保留来源；agent_notes 可检索、CAS 更正和审批删除，后续聊天按权限注入有界引用 |
| 选购核对 | ✅ | 在本轮已读材料中核对完整型号、规格、独立实测和在售报价；预算或报价有缺口时给带来源的候选。 |
| 对话收敛 | ✅ | 所有角色共享需求优先规则；口味探寻师只在用户主动探索时访谈，信息够用即总结，连续两轮提问后先收敛。详见下文 Skill 体系 |
| 会话聊天风格 | ✅ | 六种表达模板独立于功能角色；会话持久化、发送时冻结，三端选择与示例预览，工具权限保持 |
| M4 skill 加载与切换 | ✅ | `agent/skill.py`：`SkillDefinition` + `*/SKILL.md` 解析（手写 frontmatter 子集，无 YAML 依赖）+ `load_skill_catalog()`（内置 → `data/skills/` 覆盖，非法文件跳过记日志）；4 个内置 skill；`suggest_skill` 元工具 + 端点 skill 绑定，见下文「Skill 体系（M4）」 |
| M6 任务中心（durable 后台任务） | ✅ | `agent/tasks.py`：`AgentTaskRunner` 在 `BackgroundTaskRegistry` 登记的 asyncio task 里跑**只读** AgentLoop（`filter_by_permission("read")` ∩ skill 白名单），事件逐步落 `agent_tasks.steps`；写动作只经 `propose_suggestion` 元工具产出结构化建议清单，完成后往来源会话写汇总消息；交互侧另有 `start_background_task` 元工具（同 suggest_skill 确认卡模式）。见下文「任务中心（M6）」 |
| M7 L2 审批门 | ✅ | `agent/approvals.py`：loop 拦截 hard_write 调用 → `approval_request` SSE 事件 + durable 审批记录（JSON 文件存储，免迁移）；`/api/chat/approvals` 端点批准（立即返回 + 后台任务二次 dispatch 真执行，幂等）/拒绝；审计落 `profile_update_ledger`。见下文「L2 审批门（M7）」 |
| 用户原话采集上限 | ✅ | 工具 dispatch 临时绑定当前用户原话；条数／页数约束独立于模型转述，试采和正式采集复用受限计划，确认卡显示实际预算。 |
| 来源审批可信摘要 | ✅ | `Tool.approval_summary` 在参数校验后读取实际草稿/来源，再写入既有审批 summary；名称、URL、目标与实际份额/间隔随 SSE 与 replay 持久化，读取失败不落卡。 |

## 聊天风格：与功能角色独立

`agent/persona.py` 定义六个表达模板：`natural` 自然朋友（默认）、`concise` 简洁直接、
`warm` 温柔倾听、`playful` 轻松幽默、`analytical` 理性分析、`socratic` 循循善诱。
`GET /api/chat/personas` 返回标题、说明、同题回复示例与 `example_prompt`；模板不增加
工具，所有权限仍由所选 skill 决定。用户可以组合任意功能角色和聊天风格。

会话选择通过 `PATCH /api/chat/sessions/{id}` 的 `persona` 写入 `metadata.persona`；
创建 agent chat turn 时冻结到服务端保留字段 `payload.agent_persona`，SSE、重试和
后台恢复均读取冻结值。缺失或旧存量风格按 natural 处理，非法新选择返回 422。
切换只影响新消息，不触发配置重载或额外 LLM 调用。

公开 helpers：`resolve_chat_persona()` 读取兼容默认，`validate_chat_persona()` 校验
新输入，`chat_persona_instruction()` 返回可选表达层。natural 维持原 prompt；显式
其他风格优先于旧全局语气中冲突的表达规则，用户当前篇幅要求与事实、工具、审批规则
始终优先。所有模板都保持简单问题简答，不强制追问或展开分析。

## 模块结构

```
agent/
├── loop.py              # AgentLoop + AgentEvent（多跳循环与事件模型，含 M7 审批拦截）
├── research_turn.py      # 研究计划、已读材料、引用覆盖和最终回复
├── research_claims.py    # 仅用本轮指定原文核对可识别的语句与数值条件
├── tool_text.py         # 正文协议检查与明确点名调用的执行记录要求；不从正文执行操作
├── approvals.py         # ApprovalStore + ApprovalRecord（M7 审批台账，JSON 文件持久化）
├── orchestrator.py      # 既有空壳编排器（未接 loop）
├── persona.py           # 独立表达模板目录（不授予工具权限）
├── skill.py             # SkillDefinition / SkillCatalog / SKILL.md 加载（M4）
│                        # + 既有 Skill ABC / SkillRegistry 代码技能骨架（未使用）
├── tasks.py             # AgentTaskRunner + propose_suggestion / start_background_task 元工具（M6）
├── skills_builtin/      # 4 个内置 skill 的 SKILL.md（随包分发）
│   ├── taste-companion/   # 口味伙伴（默认）
│   ├── taste-explorer/    # 口味探寻师
│   ├── bangumi-advisor/   # 追番顾问
│   └── system-steward/    # 系统管家
└── tools/
    ├── registry.py      # Tool / ToolResult / ToolRegistry / validate_tool_arguments
    ├── source_tools.py  # 订阅源管理及只读 Web probe 的 JSON Schema 定义与 handler
    ├── common.py        # 共享错误类型（组件缺失）与输出辅助
    ├── context.py       # AgentToolContext + build_agent_tool_registry（v1 总装）
    ├── skill_tools.py   # suggest_skill 元工具（agent 建议切换 skill）
    ├── web_search_tools.py  # search_web：Exa 公开 MCP
    ├── web_reading.py       # read_webpage：公开 URL 正文读取
    ├── profile_tools.py     # get_profile
    ├── memory_tools.py      # read_memory / write_memory / delete_memory / search_history
    ├── recommendation_tools.py  # get_recommendations / query_discovery_pool
    ├── bilibili_tools.py    # get_watch_history（本地数据层）
    ├── feedback_tools.py    # submit_feedback / save_item（soft_write）
    └── config_tools.py      # get_config（脱敏只读）/ update_config（白名单真写入，M7）
```

## 公开 API

### AgentLoop

### 研究回合与选购

`AgentLoop.run(fixed_synthesis_instruction=...)` 允许对话层提供不包含工具目录的系统提示。仅在指定链接进入无工具综合或漏引纠正时使用；另行要求的工具尚未执行时仍用常规提示。研究范围、引用约束、每页工具记录和模型预算不变。

`ResearchTurn.finish()` 对限定链接的回答，在已有 URL 检查后调用内部 `claim_gap`。只传入本轮来自指定链接的在线正文片段，不能以本地快照、用户提问或标题代替正文。优先将同一行的结论与前置或后置引用配对；明确声称多份材料一致时，逐份检查具体标识与条件。支持有限的中英文比较词、否定、操作和版本标记。识别出归属不符时，`partial(explanation=...)` 保留实际读到的来源及限制，不把错误草稿发给用户，也不额外重试。仅是词法防错，不对任意改写作语义证明。对外 API、工具权限和预算不变。

`ResearchTurn.citation_guide()` 在限定链接、关闭工具的首次综合及漏引纠正时，只为指定集合内本轮已读的在线原文提供 Markdown 引用格式，最多 12 项、每条地址至多 400 字符，排除不适合原样插入的地址。标题和正文不会复制进清单。模板只给模型，不写入回复或工具记录，不代替 `finish()` 的原文与引用检查。平台受限后补查的历史快照和标题仍不能进入原文引用清单。

`ResearchTurn.caption_attachment` 在单条视频索取字幕的成功阅读事件中附加一次 `CaptionTrack`。`sources.captions.Cue` 保留原始起止时间。`Document.track` 供回合内取用，附件独立于发给模型的分页文字。详见[回放字段](api.md)与[文件校验](../verification/2026-12-12-chat-tracks.md)。

`explicit_search_term` 支持一组引号中的检索词，也支持搜索指令后以空格或冒号分隔、位于句尾的单个短词。`named_platforms` 忽略词中的平台名。两个及以上指定平台配合检索词就能发起研究，例如“请在知乎和 Reddit 搜索 Blender”。更复杂的自然语言问题仍交给模型规划。

在线搜索受限时，`ResearchTurn.next_action` 在常规阅读后，使用用户明确给出的一个检索词，按平台在 `scope=collected` 的前五条中找第一份带链接的正文，其次尝试简介。无正文或简介时只报告命中层级。在步骤和阅读预算内每个平台最多补查一次。该回合按本地稳定身份或 `scope + url` 再打开同平台的其他收录时，仍按数据库返回的平台标注历史来源。`material=snapshot`（历史正文）及 `description`（仅历史简介）只作历史补充，不作为已核实原文、报价或独立来源。明确空结果、限定平台或链接、要求最新及明确排除本地资料时不自动补查。`SourceScope.online_only` 对“只查在线”“不要用本地”等指令同时限制自动计划与模型工具，仍允许在线搜索和商品页核对。

同一回合的搜索与阅读共享按确切 URL 索引的文档。校验来源范围后，`ResearchTurn.dispatch` 绑定当前回合，退出或取消时恢复上下文。缓存最多 60 份、合计 200 万字符，单份上限 50 万字符，超限仍可分段读。工具事件保存实际读取的片段，重放不重新下载。指定本地 scope 或 item_key 仍只查本地。只搜索不会产生已读证据。只有句点或省略号的占位页按空页处理。

`read_content` 返回 `material`、`content`、`next_offset`，平台可补充 `provenance`、`language` 和 `gap`。正文、发布或自动字幕、README、网页正文可以参与原文核对。平台片段（excerpt）、作品数据（catalog）、本机转写（transcript）分别显示，均不能满足跨平台原文或选购证据门槛。指定单条视频索取字幕直接返回带来源的已读片段。要求分析时仍交给模型综合。详见[验收](../verification/2026-12-12-chat-documents.md)。

`ResearchTurn.next_batch(remaining)` 只合并自动调度的只读平台或网页搜索，保留序号和独立工具结果。最多同时执行三个，`Tool.extension_platforms` 中的平台每批最多一个。主动取消会取消整批并释放扩展任务。模型发起的调用和写操作仍逐个处理。只有同一个回合内可共享 `ResearchChannels` 的检索状态。已阻断的渠道遇到换词重试也不会反复要求登录。超时、空批次、搜索不完整、仅有简介和读取失败分别记录，`ToolResult.reason` 仅按已知原因映射到用户提示。

“全平台搜索「关键词」”会查询已注册的关键词源、话题源及公开网页。不支持关键词的来源可点名以查看限制。限定本地、仅用链接或指定平台时先执行来源约束。带人民币预算的明确购买问题可先用商品类别检索。默认首批最多两个评测来源和公开网页，多平台选购在搜索失败或空批次时还有最多两个替补。用户指定的平台不受默认两路选择限制，也不自动替换。没有完成模型综合时，可比较同币种、同款、无附加条件的预算内标价。办公显示器只有在所有列出型号都有规格且一款的横纵像素均严格更高时，才按相同缩放的显示空间给出条件建议。第三方短摘要求同品牌、同型号、跨站、非售卖页，并保留尚未完成独立验证的提示。

`AgentLoop.run(sources=...)` 可接收对话层生成的 `SourceScope`。没有显式范围时从当前用户原文识别。范围在调用工具前生效。只用本地时将读取绑定到本地数据源。按链接或平台限定的通用网页读取也校验跳转目标。用户的明确工具要求、写操作审批和主动取消仍由循环管理。

`ResearchTurn` 按回合维护自动取材、工具返回和收尾。明确要求跨平台研究或有资料范围的比较时，模型负责选择查询与综合结论。程序在自动阅读时区分本地标识、URL 和偏移量，普通结果自动补读预算取 6 和点名平台数加 2 中较大的值。每个来源先留两条不同的候选，优先补读尚未覆盖的来源。用户指定链接或商品详情的连接失败和超时每个地址至多重试一次，合计最多两次。限流、拒绝访问或越界都不会触发此重试。`ToolResult.retryable` 由执行端声明，不接受模型提供。

明确写出带引号的搜索词和来源时，先在点名的本地资料库和公开平台分别查同一关键词。普通任务由模型选择检索词。工具注册时通过 `Tool.source_platforms` 声明可检索的平台，自动检索不解析提示文案。

受限链接的研究首批每份请求最多 3,000 字符。优先取齐不同文档，再按返回的 `next_offset` 轮流补读，单份最多追加两页、全轮最多追加四页，每次计步并为综合保留一步。续读仍经原有范围校验。GitHub README、V2EX 原帖等原生文档复用本轮 `Document`；普通公开网页仅在取得完整正文、未跳转且无商品结构时复用。没有稳定缓存、游标跳跃或材料类型、语言、出处及文本不符，不合并续页。每个 URL 只计一次，明确返回的非零 `offset` 可与上页游标核对。达到边界时标注未读完，不称全文已覆盖。

“只用以下两个指定的 GitHub 链接”同时限定具体地址和站点，不授权搜索整个 GitHub。查询关键词中的“链接”不改变搜索范围。正文和引用共用链接提取，中文句读紧邻下一句时不拼进 URL，保留原有百分号转义。

已限定具体 URL 时，“除此之外不要打开任何网页”只约束其他地址；不改变没有“其他”限定的禁止阅读或禁止联网要求。

V2EX 仅在最新和热门列表中检索。单轮最多保留四组参数完全一致时可复用的成功结果，进度标明“复用本轮结果”。仍先检查来源限制与冷却状态；失败和降级不缓存。新一轮重新查询，不启用额外搜索代理。

GitHub 关键词检索按实际仓库路径匹配完整项目名或 `owner/repo`（大小写不敏感）。仅对自动阅读的候选稳定前移，未匹配时沿用原排序。首批正文不可用或两份均未出现检索标识时，可在常规读取后从同批补读一份，整轮至多一次，仍受总预算、访问限制和来源范围约束。明确跨站核对且已经读到唯一精确命中时，默认不续读旁支；点明要比较两个仓库时仍可续读。检索词、外发平台与接口不因排序变化。

只用指定链接时，若所有指定链接都已尝试、可用的自动重试已结束，且没有任何可用原文，则直接返回资料缺口，不请求模型。另行点名的工具、字幕与逐字引用仍按原流程执行。

只用指定链接且各份原文已有可用片段时，首次综合及漏引纠正均不再开放工具（另行点名且尚未执行的工具除外）。问题里明确写出的数值阈值若未在可用正文片段中检出，则不放行肯定的综合，列出材料并提示无法核实。该检查不证明数值的单位、语境或自然语言结论成立。综合因超时或模型服务错误中断时，可随实际链接展示数值匹配的原文短行（每个阈值至多一条，整轮最多四条，各不超过 160 字符）。不摘录本地材料、元数据、被截断的行或包含链接、特殊标记的行；仅作摘录，不视为已核实的结论。[回归边界](../verification/2026-12-14-chat-depth.md#指定原文的有界续读)

明确排除某个在线平台（如“排除 GitHub、B站和 X”“不要搜 GitHub”“do not search GitHub”）时，先把这份清单和检索词分开。全平台检索从已注册来源中扣除这些平台，指定有限范围则只做减法。直接追问可继续收窄上轮范围。“不要联网”仍只查本地。服务在调度、工具调用和通用网页跳转时按平台别名及登记域名核对；无法按平台排除的通用网页搜索不启用，也不自动打开归属不明的外部结果。明确给定的一组链接或商城域名仍须满足当轮限制。

“深度搜索”本身不要求跨站。明确要求跨平台或点名多个平台并给出检索词或深度要求时，才需要不同的在线来源。搜索词里的“跨平台”及“不要跨平台”等否定说法不算跨站要求。本地正文可用于历史比较，但不能当作第二个已在线核实的平台。

只用指定链接的研究按当轮去重 URL 逐个核对。「不要上网补搜」不阻止打开明确指定的链接，也不放行其他来源；「不要联网」等全局约束仍优先。限定一条且不要求跨站时可只引用这一条；两条及以上不能漏引。自动读取最多排入前六个链接，其余需在现有回合预算内补读；未读全时提示缺少几份，不缩小验收范围。追问沿用允许访问的链接，不因上一轮给过清单而要求在新回答中再引用整份清单。若指定原文都已读到却漏引，且无另行点名的工具待执行，则最多再请求模型一次，关闭工具，不重复读原文。仍无法核对时只返回实际材料与缺口。

对比结论须引用两条已读正文、字幕或 README 的不同 URL，跨平台时还需不同来源。比较同一 URL 的历史与在线版本时可引用一次。系统只比较同一起点的共同片段，报告核对的字符数，不能用同一资料的两个版本证明跨平台共识。证据缺失时允许一次补查。未支持的草稿不作为回复流出。已有取材记录后，单次模型汇总等待上限为 90 秒。超时、调用失败或步数耗尽时返回可以确认的内容。不同站点并不能证明报道相互独立，引用匹配也不能代替语义核查。

购买决策在现有 `AgentLoop.run` 中使用独立的本轮证据。可选参数 `purchase_context` 携带同一会话中连续购买追问的预算和型号语境。检索结果触发有界阅读，已出现于公开材料的型号可继续定向查商品、规格与实测。模型通过本轮临时工具 `submit_purchase_choice` 提供型号、已读 URL 和短摘。正文、字幕可以支撑引文，搜索预览、标题和视频简介只提供线索。未核实的最终草稿不发送到 SSE。

无型号的跨平台选购可以从明确的商品词与人民币预算发起检索，优先使用已启用的内容源及公开网页。只对搜索中实际出现的商城定向查商品页。分类页只提供线索，`product_links` 最多返回 4 个同源商品链接，自动追读最多 3 个。每款型号单独保存已核实的资料。多款同币种的无条件预算内标价可给出价格差，缺独立实测时不宣称综合最优。原文与报价只在当轮使用，不跨轮复用价格。

`read_content` 和 `read_webpage` 读取商品页时可附 `offers`，其中包含 `product`、`currency` 和 `price`。商品页公开的单一有效在售报价或明确购物页面中的可见标价可用于核对预算。价格区间、券后榜单、店铺首页与缺货页面无法单独支撑下单建议。公开网页最多读取 2 MiB，以覆盖实际约 1.8–1.9 MB 的商品详情与独立评测 HTML；B 站字幕上限为 1 MiB，YouTube 单轨上限为 2 MiB，送入模型的正文仍按字符数分段。只有描述性商品标记时可继续核对页面可见的唯一标价与购买按钮。确认首选时同时给出正文规格和独立资料的原文链接；正文开头重复的标题不计为证据。存在普通价和优惠价时用普通价核对预算，附上商家写明的优惠条件。预算内售价无从核实或模型服务在查证中断时，答复交付已取得的材料与缺口。

```python
from openbiliclaw.agent.loop import AgentLoop, AgentEvent
from openbiliclaw.agent.tools import ToolRegistry

loop = AgentLoop.from_config(llm_service, tool_registry, config)
# 等价于 AgentLoop(llm_service, tool_registry,
#                  max_steps=config.agent.loop_max_steps,
#                  tool_result_max_chars=config.agent.tool_result_max_chars)

async for event in loop.run(
    system_instruction="你是口味伙伴…",
    user_message="帮我看看我订阅了什么",
    original_user_message="帮我看看我订阅了什么",  # 可选：未拼接语言规则/引用资料的用户原文
    history=[{"role": "user", "content": "…"}, ...],
    tools=tool_registry.subset(["list_sources"]),  # 可选：本次运行的白名单子集
):
    print(event.type, event.to_dict())
```

事件类型（`AgentEvent.type`）：

- `thinking`：带工具调用的中间跳里模型输出的文本（`text`）。最终答复**不重复**
  发 thinking——没有工具调用的跳只发 `final`。
- `tool_call`：一次工具调用（`tool_name` / `arguments` / `summary` 一行摘要 / `step`）。
- `tool_result`：工具执行结果（`text` 已按 `tool_result_max_chars` 截断，
  `ok` 区分成功/失败，`truncated` 标记截断）。未知工具名与参数校验失败都以
  `ok=false` 的结果回填给模型，让模型自我纠正。
- `approval_request`（M7）：hard_write 调用被审批门拦截、**未执行**时发出
  （`approval_id` / `tool_name` / `arguments` / `summary` / `impact`），
  随后紧跟一条 `tool_result`（回填给模型的「等待审批」说明）。仅在 loop
  接线了 approval gate 时出现；未接线时保持 M1 直执行为。
- `step_limit_reached`：达到 `max_steps` 时发出一次，随后 loop 追加一条收尾指令
  并做一次**无工具**调用，让模型汇报进展。若还有明确点名但未尝试的工具，则直接报错，避免收尾误报完成。
- `final`：最终回复文本，每个 run 恰好一个（正常收尾或步数上限收尾）。

`step` 从 1 开始编号；LLM 调用失败直接抛给调用方（M2 映射为 SSE error 事件），
工具失败不抛出。`run()` 内部维护 canonical OpenAI 消息列表（assistant 消息带
`tool_calls`，结果用 `role="tool"` + `tool_call_id` 回填），对原生 FC 与 prompt
模拟两条 service 路径透明。

正文检查按当前用户原文决定是否保留工具协议示例，不使用历史消息、记忆引用或自动附加的
输出语言规则作为用户意图。`SocraticDialogue` 显式传入 `original_user_message`；直接调用
`run()` 时省略该参数则使用 `user_message`。检查覆盖 `delta`、`thinking`、`final` 和步数
上限收尾，因而会话记录、SSE 回放与后续学习均接收处理后的最终正文。

`ToolTextGuard.feed()` 立即返回普通文本，只暂存段落起始的潜在工具协议段
`{"tool_call":...}` / `{"tool_calls":[...]}`（裸对象或完整 JSON 围栏）；`finish()` 判定完整封套。候选缓冲上限
32 Ki 字符是资源限制，超出后原样透传。未知工具、不完整 JSON、其他代码块、引用和普通数据对象
保持原样，不能把它当作通用模型输出正确性验证器。若整个回复只剩协议文本，loop 在当前
工具结果上下文上最多增加一次纠正请求；仍无正文则抛出 `LLMResponseError`。正文里的调用
始终不会被转换或执行，纠正后的原生调用仍经过注册表校验和原有审批门。
若纠正前还没有任何工具结果，纠正回复必须给出正式工具调用，否则抛错；该次纠正的
正文先暂存，避免“未调用却声称完成”先显示再撤回。已有工具结果时可直接纠正为收尾
答复，不重复之前的操作。该分支不验证任意自然语言回答的真实性。

`explicit_tool_requests(raw_request, tool_names)` 增加独立的执行记录约束：仅识别直接的
“请先调用 read_memory”或“Please call read_memory”等命令句，不从普通“读一下记忆”
推断工具。代码块、引用、示例、条件句与否定调用保守退出；历史、语言规则和引用资料
不参与判断。仍有未尝试的明确工具时，正文先暂存；若没有正式调用，最多纠正一次，
再次缺失则抛错，不把无依据的成功回复发送、保存或送入学习。若本轮已取得工具结果，
该次纠正仅提供尚未尝试、且用户明确点名的工具 schema，减少小模型分心；初始请求仍提供
完整工具集以完成前置依赖，纠正也不替模型生成参数。多个工具按名字分别检查，
达到步数上限或重复读取收敛时若仍有未尝试的工具，也直接报错。
实际调用经原注册表执行或审批拦截；参数错误、执行失败、审批待办均算一次尝试，
不会为了满足检查自动重复写入。此规则不验证参数语义或最终总结的全部事实，也不会
从用户文本合成工具调用。真实证据见[协议验收](../testing/2026-11-07-qwen-tool-protocol.md)。

JSON 围栏只在块内内容完全是已注册工具协议、且当前用户没有索要示例/原样数据时
参与检查；普通代码和明确索要的工具代码块均保留。该分支来自 4B 真实输出代码块而没有
执行 `read_memory` 的失败样本，不是对任意 Markdown 的清洗。
若工具段之后还跟着“已读取”等声明，也一并隔离，防止未执行的调用被伪装成成功；
协议段之前的正常正文保留。当前用户明确索要示例时，完整示例及其后续说明原样保留。

重复读取收敛按完整工具结果的 SHA-256 比较，只在本轮内保存摘要，继续保留原工具事件和
参数校验。连续读取的结果变化时不累计重复；已有两次相同成功读取后，若下一步换工具
或参数，仍可继续，只有第三个相同调用计划会转入无工具汇总。阈值来自 2026-11-07 8B 连续 11 次相同读取、
96.87 秒后超时的实测，应在模型切换时复核。汇总仍要求如实说明缺失信息，不能把未完成
步骤说成成功；汇总失败继续抛错。全局步数上限、写操作与审批逻辑保持。

### ToolRegistry

`Tool.approval_summary: Callable[[dict[str, Any]], str] | None` 是 hard-write 审批前的只读摘要扩展点。`AgentLoop` 先执行参数校验，再调用 resolver 并写入 `ApprovalStore.summary`；异常、非字符串或空摘要返回失败工具结果，既不提交审批也不执行 handler。省略 resolver 的工具保持原参数摘要。动态来源 activate 从真实草稿读取网站与发现目标，已关联来源则显示其实际名称、份额、周期和启停；manage 显示真实来源与将发生的配置变更，不由模型重复提供可信显示字段。


```python
from openbiliclaw.agent.tools import Tool, ToolRegistry, build_source_tool_registry

registry = build_source_tool_registry(database)
registry.register(Tool(
    name="save_note",
    description="把一条观察写入记忆",
    permission_level="soft_write",   # read / soft_write / hard_write
    parameters={
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
    handler=lambda args: "已记下",    # 同步或 async 均可
))

registry.llm_schemas()      # OpenAI tools 格式，给原生 FC
registry.legacy_schemas()   # 旧扁平格式（SOURCE_TOOLS 兼容形状（legacy 不暴露异步 probe））
registry.subset([...])               # skill 白名单子集
registry.filter_by_permission("soft_write")  # 权限上限过滤

result = await registry.dispatch("save_note", {"text": "..."})
# ToolResult(ok, content, error) — error ∈ "" / unknown_tool /
# invalid_arguments / approval_required / approval_fingerprint_mismatch /
# handler_error / async_handler
result = registry.dispatch_sync("save_note", {...})  # 旧同步调用方
```

参数校验是 JSON Schema 子集（`type` 含联合类型、`properties`、`required`、
`enum`、`items`、`additionalProperties: false`），刻意不做全量实现；handler 内
部仍保留各自的防御性检查。`permission_level` 是过滤能力 + M7 审批门依据：
接线 approval gate 的 loop 会把 hard_write 调用拦截为待审批记录。
`dispatch` 和 `dispatch_sync` 都检查写入授权。审批记录处于 `pending` 或
`approved` 时直接调用工具仍返回 `approval_required`。审批执行器进入
`executing` 后，授权只匹配登记的工具名和完整参数，执行结束即释放。
旧版 Web 订阅审批可以从已有记录继续执行，无须重新创建订阅提案。

### v1 标准工具集（M3）

`AgentToolContext`（`agent/tools/context.py`）是一个轻量 dataclass，持有
工具所需的运行时组件引用（`database` / `soul_engine` / `memory_manager` /
`recommendation_engine` / `config` / `event_ingress` / `saved_sync_service`，
字段名与 `api/runtime_context.py` 对齐，生产接线在后续里程碑完成）。
`build_agent_tool_registry(ctx)` 总装全部 18 个工具；除源管理与 Web probe 四工具
（构造期绑定 database，无 database 时不注册）外，所有工具始终注册，
组件缺失时 handler 抛 `ToolComponentUnavailableError`，由 dispatch 映射为
机器可读的 `handler_error` 结果回填模型。

| 工具 | 权限 | 说明 |
|------|------|------|
| `get_profile` | read | 当前生效画像（洋葱模型，`SoulEngine.get_profile()` ⊕ 用户覆盖，markdown 渲染） |
| `read_memory` | read | 记忆五层/core 摘要；layer=agent_notes 按 key/keyword 检索明确保存的笔记，offset 分页；精确查询保留完整 layer/key/value，转义导致过长时改用原文输出 |
| `search_local_content(query?, scope?, platform?, after?, limit?)` | read | scope 为 collected / favorite / watch_later；返回稳定 item_key、链接、材料深度、has_more 与 next_after。query 是字面过滤；列全可用空 query 枚举。 |
| `search_platform_content(platform, query, limit?)` | read | 在工具说明所列的已启用平台查一次，返回原始 URL 与搜索摘要，区分不支持、离线、冷却、限额及空结果。浏览器侧使用现有队列及每日额度；单次调用有等待上限。 |
| `read_content(item_key 或 url, scope?, offset?, chars?)` | read | 本地按身份分段读取；指定 scope 和 URL 可在本地按原链接复核。仅传 URL 时可读取公开网页，B 站指定分集及 YouTube 的字幕、GitHub 公开 README、Bangumi 分集资料、V2EX 正文和本轮平台原帖。用 next_offset 续读。 |
| `search_web` | read | 按公开 query 搜索网页，返回标题、完整 URL、摘要与来源，失败不伪装成无结果 |
| `read_webpage` | read | 阅读 HTTP(S) 公开 HTML/文本，逐跳校验并绑定公开 IP，返回最终 URL、标题、正文和截断状态 |
| `search_history` | read | 按关键词和时间范围查询对话（`Database.search_chat_turns()`）和行为事件（`query_events`），按本轮字符上限分配空间 |
| `get_recommendations` | read | 推荐池头部只读预览（`get_pool_candidates` / `get_pool_candidates_for_platform`），返回内容身份与完整链接供保存使用，不消耗池、不标记已展示 |
| `get_watch_history` | read | 本地内容历史（clicked/shown/removed 投影）与收藏/稍后再看清单，返回内容身份及实际推荐记录 ID（如有），不触发真实抓取 |
| `query_discovery_pool` | read | discovery 候选池库存：可服务数、待处理数、有货平台、可选抽样 |
| `get_config` | read | 配置只读，api_key/cookie/token/password 等键递归打码 |
| `list_sources` | read | 订阅源列表，含 ID、查询词/URL，支持区分同名订阅后精确开关 |
| `write_memory` | soft_write | 写记忆到各层 `agent_notes` 命名空间（event/preference/awareness/insight），更正现有项必须提供匹配的 expected_value，不覆盖引擎字段，soul 层禁写 |
| `submit_feedback` | soft_write | 提交推荐反馈（like/dislike/dismiss/comment）。同一请求可补写中断的卡片反馈，按原事件校验载荷，保留较新决定，不重复触发即时认知。 |
| `save_item` | soft_write | 本地收藏/稍后再看（`SavedSyncService.save_local(auto_sync=False)`，不同步平台账号） |
| `probe_web_source` | read | 只读探测公开 URL；可用 strategy 筛选方案，返回一个候选、可选策略、最多两个样例与完整 `create_source_arguments`，结果控制在默认 4000 字符内 |
| `create_source` | hard_write | 创建订阅源；`source_type="web"` 使用共享 typed compiler 校验扁平参数；确认卡批准后才保存，重复相同 recipe 返回已有来源且不重新启用已停用项 |
| `delete_memory` | hard_write | 按 layer/key/expected_value 删除一条聊天笔记，批准时再次核对原值；不删除聊天历史或系统画像 |
| `toggle_source` | hard_write | 订阅源开关（M1 已有） |
| `update_config` | hard_write | 配置修改（M7 起真写入）：白名单内已存在标量键（文本/数字/布尔），密钥类与路径/存储类一律拒绝；批准后经 API `config_update_hook` 提交单字段补丁，复用设置页保存锁、应用队列与 last-good 回滚；实际热重载失败会返回失败并结束审批为 failed |

默认口味伙伴通过既有 Agent 聊天 API 向桌面 Web、移动 Web 与浏览器扩展提供研究工具。独立 CLI 的旧版单轮对话不接入这组工具。用户明确限定只用收藏时，可用范围收紧到本地清单；用户取得的材料与研究检索动作不会被标记为推荐已展示。

`AgentLoop` 派发调用时只在当前异步上下文传递工具结果上限，并行检索沿用本轮值。`search_web` 和 `read_webpage` 不读取本地配置或用户上下文，最多返回 3,500 字符，外层预算更小时按较小值。搜索摘要超限时缩短，整条链接放不下时尝试后面的完整来源。网页可省略末尾商品线索并标记 `truncated`，保留完整来源和引用说明。必需信息或报价条件放不下时明确失败。

`read_content` 续读按返回正文的原始字符数推进 `next_offset`，引号、换行和控制字符的 JSON 转义只计入结果预算。分页、网页正文和笔记预览共用 `fit_text_payload`，完整内容优先，超限时才按实际渲染结果查找可用前缀。工具内的 `truncated` 描述资料是否完整，外层事件的同名标记表示 AgentLoop 是否另行裁切。

`search_history` 默认每类查 10 条，`limit` 上限仍为 50。查询与排序不变。工具按本轮 `tool_result_max_chars` 返回完整的对话行与事件行，优先从较多的一类减去最旧整条，并标记截断。仅剩最新记录仍超限时，单字段的 80 字符上限可缩至 40 或 20。用户消息、助手回复和事件标题分别摘录。关键词在前缀以外时，短词取至多 64 字符的上下文，长词可用满单字段上限，按字面匹配并忽略 ASCII 大小写。只匹配 URL、元数据或数据库通配符时不补出隐藏字段。见[历史搜索回放](../testing/2026-12-27-token-quality.md#历史搜索)。

`read_memory` 的 `max_chars` 默认 3,000，上限 8,000，同时受 `agent.tool_result_max_chars` 限制。整层原始 JSON 放不下时会提示用 `json_pointer` 缩小范围。精确字段超限直接返回错误。按笔记键读取时优先保证原值完整，可超过本次请求的 `max_chars`，仍须符合工具上限。超大笔记列表按 `next_offset` 继续，遇到 `value_truncated` 时先按层和键读原文，再使用 `expected_value`。

大体量画像/历史由工具按需查询，结果有长度上限。少量显式保存的聊天笔记
通过 `render_agent_notes_prompt()` 作为有界 JSON 引用进入当前用户上下文；只有
chat scope 且当前角色含 read_memory 才注入，不进入 system 指令或学习原始消息。

内容读取工具在每条摘要后提供 JSON「定位信息」：`content_id` /
`source_platform` / `content_url` / `content_type` / `title` / `author_name`
保留原始身份和完整链接，供模型继续调用 `save_item`。历史投影中存在真实
`recommendation_id` 时一并返回，供 `submit_feedback` 使用；未展示的推荐池
候选不伪造推荐记录 ID，也不能把列表序号或缓存键用作反馈 ID。

### 动态网站来源的对话与管理

网站、RSS、Atom、JSON Feed 的新订阅统一使用 prepare → trial/ready → activate。
用户给出 Feed 并要求订阅全部更新时，直接使用“跟踪该订阅的新内容”试跑；仅追问缺失信息。
`build_source_tool_registry(dynamic_web_sources=True)` 在新审批登记前阻止 Web/Feed 走
旧 `create_source`（包括伪装为平台类型的 feed/URL 订阅），并返回动态工具指引；旧已批准操作仍可 dispatch，平台关键词订阅不受影响。
Feed 的审批摘要从存储计划导出类型、请求域和文章链接域，明确不自动抓取文章页。
工具的有界试跑摘要用 `kind` 表达内容类型；激活响应包含实际保存的间隔。
修改既有流程（包括 Feed 新文章域）时，先 `list_sources` 取得流程 ID、版本、目标与状态，
再向 prepare 传 `source_id+workflow_id`。服务端确定基线版本，可信审批摘要展示流程 ID、
旧→新版本、发现目标及请求/内容范围；批准后替换原流程，保留已处理内容和其他流程。
仅传 `source_id` 仍然追加流程。并发更新使草稿过期时重新准备，不让模型指定版本。

动态来源的启用与管理工具由服务端 `approval_summary` 从已保存的草稿或来源生成确认摘要，
明确列出网站、目标和实际份额/间隔；摘要随审批记录保存，不要求模型重复传入展示字段。
三端显示四个工具的中文进度标签，审批回放保留同一份具体摘要。

动态网站以独立 `source_id` 表示，可关联多个发现 workflow。聊一聊负责询问网址、
内容意图和是否需要登录，建立草稿、试跑并展示样例。工具由
`agent/tools/custom_source_tools.py` 注册，权限边界如下：

| 工具 | 权限 | 行为 |
|---|---|---|
| `prepare_discovery_source` | `soft_write` | 建立持久草稿并试跑，返回最多两条样例；不会启用来源 |
| `trial_discovery_source` | `soft_write` | 登录完成或继续草稿时重新试跑；返回 `ready` 才可提交启用审批 |
| `activate_discovery_source` | `hard_write` | 生成真实确认卡，批准后才启用试跑成功的草稿 |
| `manage_discovery_source` | `hard_write` | 修改名称、份额、间隔或启停同样须经确认卡批准 |

需要登录时只提供后端生成的接管页面，不要求用户把网站密码或 Cookie 粘贴到聊天中。
登录完成或失效后的继续操作使用同一个草稿/来源身份。试跑成功不代表已启用，启用后
抓取的候选仍须经过现有 Discover 评估才能入池。

工具只提供 `executor=auto/http/ego`。新普通网页默认使用官方 Ego Lite 原生执行器，
真实 RSS/Atom/JSON Feed 才自动选择 HTTP。macOS 在源码安装依赖完成后或桌面首次启动、
实际 CLI 服务启动时自动准备私有 Ego，不等待首次聊天。服务准备为后台一次任务，不阻塞
HTTP/UI；API、桌面和 CLI 服务启动检查会跳过已安装且 ready 的环境，即使 offline
也不重下或启动。源码安装重跑仍显式准备和验证握手，必要时启动宿主。失败在下次服务启动重试，
当前进程不循环。聊天 prepare 保留补救未完成环境的能力，安装发生在页面观察的 60 秒
预算之外；已准备宿主由实际会话按需启动。准备失败或环境不支持时报告原因，
不回退 Playwright；Feed 不依赖 Ego。
更新已有 workflow 的 `auto` 保留该流程执行器，因此历史流程不会被悄然迁移。
原生连接与网站可用性必须分别验证，不能根据已安装 CLI 或环境准备完成宣称网站试跑成功。

`list_sources` 同时返回最近 10 个尚未应用的草稿摘要，字段仅含
`draft_id/name/entry_url/intent/status`。重启后或上下文缺少草稿 ID 时，Agent 先查询这些
摘要再继续原草稿，不要求用户记住内部 ID；不会把 workflow、session 或 observation
放进这份列表。已应用草稿不在待继续列表中。

桌面、popup 和移动端的来源设置复用 `shared/custom-sources.js`，显示健康状态与
最近运行，可按网站单独调整份额和发现间隔、启停、归档或重新登录。「去聊一聊添加来源」
返回既有会话入口。来源管理 API 与草稿状态见 [API 动态网站来源](api.md#动态网站来源)。
推荐展示 `source_name`，内容平台仍为 `web`；每个动态网站的候选池份额与内置平台平级。
设置页点击保存或启停是用户直接操作，按站点调用管理 API；它不经过聊天工具确认卡，
归档另有界面确认。设置页「准备 Ego Lite」用于显式准备或失败后重试，展示准备阶段、
离线、待试跑、已连接与环境不支持；刷新状态不安装、不启动应用或首次设置。
准备只初始化专用浏览器环境，不导入个人数据、不设默认浏览器、不添加 Dock、
不启用崩溃报告，也不代用户登录网站。任一 `OPENBILICLAW_EGO_BROWSER`、`OPENBILICLAW_EGO_SERVER_NAME`、`OPENBILICLAW_EGO_PROFILE`
非空外部配置退出托管，自动准备不改动该宿主。历史 Playwright 安装接口仅保留兼容维护。

以下 `probe_web_source/create_source` 描述保留的**旧版匿名 HTTP recipe 路径**和已存审批回放；新聊天订阅已统一路由到动态工具。
它的公开页面限制与 CLI chat 排除不代表动态网站来源的完整产品范围。

### 旧版 Web recipe 审批兼容

旧 `probe_web_source` 保留只读候选、最多两条样例和完整 `create_source_arguments`，
用于检查已有匿名 recipe。低层 registry 仍支持 typed compiler，既有持久审批执行时也保留
原 handler；新聊天 registry 在登记旧 Web 创建审批前返回动态工具指引，不新增聚合订阅。
旧 API 编辑器和 CLI `probe-web`、`discover-web`、`discover --source web` 保持兼容。
其重复创建不重新启用停用项，公开 HTTP 网络边界不变；CLI `chat` 仍是旧对话路径。

### Skill 体系（M4）

chat skill = 人设 prompt + 工具白名单 + 可用数据声明，载体是
`*/SKILL.md` 目录约定。加载入口 `load_skill_catalog()`（`agent/skill.py`）：
先读内置目录 `agent/skills_builtin/`（随 wheel / PyInstaller 分发），再叠加
用户目录 `{data_dir}/skills/`——同名 skill 用户版覆盖内置版并记 info 日志；
非法文件跳过并记 warning，不影响启动。frontmatter 是手写的 YAML 子集解析器
（项目无 PyYAML 依赖）：仅支持 `key: value` 标量、`- item` 块列表与
`[a, b]` 行内列表。

```markdown
---
name: taste-companion        # 必填，slug [a-z0-9][a-z0-9-]*
title: 口味伙伴               # 可选显示名
description: 一句话说明        # 必填
tools:                        # 可选白名单；缺省 = 无工具
  - get_profile
  - write_memory
---
正文即 system prompt：人设 + 可用数据与工具入口声明（必填，非空）。
```

`SkillDefinition`（name / description / system_prompt / tools / title /
source=builtin|custom）与 `SkillCatalog`（`get` / `default` /
`to_public_list` / `render_switch_guide`）是纯数据层，不持有运行时组件。

内置 4 个 skill 及工具白名单：

| name | 显示名 | 工具白名单 |
|------|--------|-----------|
| `taste-companion` | 口味伙伴（默认） | 原有查询/反馈/收藏 + search_web/read_webpage/probe_web_source + 可审批的 delete_memory/create_source/toggle_source；可在日常对话中新增 Web 来源 |
| `taste-explorer` | 口味探寻师 | get_profile / read_memory / write_memory / delete_memory / search_history / submit_feedback / search_web / read_webpage（访谈角色） |
| `bangumi-advisor` | 追番顾问 | get_profile / read_memory / get_recommendations / get_watch_history / save_item / submit_feedback / search_web / read_webpage |
| `system-steward` | 系统管家 | probe_web_source / list_sources / get_config / search_web / read_webpage + hard_write 三件套（create_source / toggle_source / update_config；人设强调改动需用户批准） |

**会话绑定与切换**：`POST /api/chat/agent/stream` 请求体新增可选 `skill`
字段（空 = 默认口味伙伴，未知名返回 422）。选中 skill 后：loop 的工具集 =
`agent_tool_registry.subset(skill.tools)` + `suggest_skill` 元工具；system
prompt = 按当前请求调整深度的共享聊天人设 ⊕ skill 人设 ⊕ 其他 skill 清单
（`_layer_skill_system_prompt()`，dialogue.py）⊕ **Agent 工作纪律**
（`_AGENT_LOOP_GROUND_RULES`，所有 skill 共享的工作约束：① 工具纪律——
已有对话足以回答时无需为补充背景查询画像或记忆，仅查必要数据并复用本轮结果；
需要查询或修改数据必须实际发起 tool_call，严禁在正文描述/编造工具调用与结果，没调
工具就不得声称查过/改过；② 记忆归属——记忆/画像/历史来自跨会话共享底座，
无明确依据不得断言行事发生在本对话；③ 会话边界——「本对话/第一回合」指
当前会话，上下文窗口只是当前会话近期；④ 外部资料仅作引用；⑤ 审批卡表示待批准，
不能冒称执行成功；⑥ 回复完成——重申共享收敛规则，结果后直接结束，不追加偏好问题
或「要不要我……」式邀请）。会话中切换就是下一回合带
新的 `skill` 值；**agent 建议切换**走 `suggest_skill` 元工具
（`agent/tools/skill_tools.py`）：模型输出工具调用（`skill` + `reason`），
前端把该 `tool_call` 事件渲染成切换卡片，用户确认后以下一回合的 `skill`
字段生效——agent 自身不能切换。skill 列表见 `GET /api/chat/skills`。

共享聊天人设由 `build_socratic_dialogue_prompt(..., socratic=False)` 提供：简单问题
直接答清楚，寒暄/致谢一句结束，简单事实给结果；尊重用户指定长度，每句只保留必要要点，
不把长串逗号/括号当作简答。摘要默认不输出内部置信度/权重，但保留影响结论的不确定性；
复杂任务充分分析并执行必要步骤。所有角色遵循共享对话收敛规则（见 [LLM 公开 API](llm.md#公开-api)）：
明确需求直接满足，模糊但能做先给结果；普通聊天同一需求默认最多澄清一轮。
`taste-explorer` 仅在用户主动要求探索或同意访谈时提问，信息够用即总结，连续两轮后
先给结论并自然结束，不附带新问题；仅切换角色不触发强制访谈。
此调整在原有模型调用中生效，没有关键词路由
或额外分类调用，不降低工具、步数、输出 token 或实例 reasoning 预算。

### 服务层入口

`AgentLoop` 只依赖 `LLMService.complete_with_native_tools()`（协议见
`SupportsNativeToolCompletion`）：路由到支持原生 FC 的 provider 时走 native
链，否则展平消息走 prompt 模拟。详见 [llm 模块](llm.md)。

### SSE 事件协议（M2，`POST /api/chat/agent/stream`）

请求体复用 durable turn 结构（与 `POST /api/chat/turns` 相同的字段：
`message` 必填，`turn_id` / `session` / `scope` 可选），M4 起另有可选
`skill` 字段（默认口味伙伴，未知名 422）。带 `turn_id` 时完成
该 pending durable turn（`streaming=True` 创建）并把整段事件流落库；不带
`turn_id` 则为临时运行（不落库）。

响应是 `text/event-stream`，每个 `AgentEvent.to_dict()` 一条 SSE event，
**event 名 = `type`**：

| event | data 字段 | 语义 |
|-------|-----------|------|
| `thinking` | `type` / `step` / `text` | 带工具调用的中间跳里模型输出的文本；无工具调用的跳只发 `final`，不重复发 thinking |
| `tool_call` | `type` / `step` / `tool_name` / `arguments` / `summary` | 一次工具调用；`summary` 是一行折叠摘要（如 `list_sources()`） |
| `tool_result` | `type` / `step` / `tool_name` / `text` / `ok` / `truncated` | 工具执行结果（已按 `tool_result_max_chars` 截断）；`ok=false` 表示未知工具 / 参数校验失败 / handler 异常。hard_write 被拦截时该事件携带的是「已提交审批、等待批准」说明而非真实执行结果 |
| `approval_request` | `type` / `step` / `approval_id` / `tool_name` / `arguments` / `summary` / `impact` | M7：hard_write 调用已登记为待批准动作（**未执行**），前端据此渲染审批卡（做什么 = `summary`+`arguments`，影响 = `impact`），用户批准后调 `POST /api/chat/approvals/{approval_id}/approve` |
| `delta` | `type` / `step` / `text` | token 级增量片段（token streaming）：当前跳 assistant 文本的一个增量，供前端实时渲染；可能出现在任何跳（含最终跳）。中间跳的 delta 文本稍后由该跳的 `thinking` 全文事件接管，最终跳的 delta 由 `final` 全文接管——权威文本始终以 `thinking` / `final` 为准，旧客户端可安全忽略本事件。**不落库**（见下） |
| `step_limit_reached` | `type` / `step` / `text` | 达到步数上限时发一次，**随后必跟一个 `final`**（无工具收尾汇报） |
| `final` | `type` / `step` / `text` | 最终答复，每个 run 恰好一个；发完后流进入收尾 |
| `done` | `reply` / `turn_id` / `skill` | 终端事件（端点级，非 loop 事件）；`reply` 即 `final.text`，`skill` 是本回合实际生效的 skill 名 |
| `error` | `error` | 失败的唯一事件（安全文案），发出后流结束；LLM 异常时带 `turn_id` 的 turn 置为 `failed`。租约准入超时（30 秒预算）按 paused/active 区分「正在重载配置」与「对话通道正忙」，此时 loop 未开始、turn **保持 pending** 并由兜底 worker 在 lane 恢复后重跑 agent loop 完成 |

`step` 从 1 开始编号。turn 落库时关键步骤（含 thinking / tool_call /
tool_result / approval_request / step_limit_reached / final）以相同 dict 结构写入
`chat_turns.payload.agent_events`（JSON 数组，免迁移），历史回放直接读
`GET /api/chat/turns/{turn_id}` 的 `payload.agent_events`；`delta` 事件只服务
实时渲染，**不写入** `agent_events`（避免每轮数百条片段撑大 turn 行），回放文本
由 `thinking` / `final` 全文重建。
streaming turn 创建时服务端在 payload 写入 `agent_stream`（+ 可选 `agent_skill`）
标记（属客户端不可伪造的保留键）：同进程交互流断连后，API 持有的执行任务
继续运行原 loop，逐事件落 `agent_events` 并完成 turn。重复请求在对话租约内
重新读取终态，直接重放已存事件和回复。尚未开始执行或进程重启留下的 pending
turn 由 durable worker 使用原 skill 补答；进程崩溃仍遵循至少一次恢复语义，
不能把网络断连的去重保证理解为跨崩溃的工具 exactly-once 保证。
未知 turn 返回 404，消息、会话或 skill 冲突返回 409。

交互流与兜底 worker 在同一个对话执行 lease 内重读 durable turn。若轮询先完成
该回合，或客户端重试已完成的流请求，服务端回放已存的 `agent_events`
（含后续追加的 `approval_result`）与 `done`，不重复调用模型、工具或创建审批卡；
失败回合回放已存步骤与 `error`。成功/失败落库在释放 lease 前完成，避免等待者
接手时仍看到 pending。准入超时不会用空事件覆盖先执行 worker 的记录。
用户可在最终回复生成前批准或拒绝；保存整轮事件时按 `approval_id` 保留已经
落库的审批结局，避免后到的模型回复把确认卡恢复成待批准状态。

### L2 审批门（M7）

系统管家在用户改动目标和参数明确后直接调用写工具生成审批卡；该调用只提交
提案。用户在卡片上批准才触发执行，无须先在聊天中重复口头确认。回复中仅在
取得真实审批 ID 后声称卡片已生成。

hard_write 工具（create_source / toggle_source / update_config / delete_memory）在 agent loop
里**绝不直接执行**：接线了 approval gate 的 `AgentLoop` 拦截这类调用，把
「待批准动作」登记进 `ApprovalStore`（`agent/approvals.py`），流出
`approval_request` 事件，并把「此操作需用户批准，已提交审批 #id」作为
`tool_result` 回填给模型——**当前回合正常结束**，不在 SSE 流中间挂起等待。
用户批准后，approve 端点把记录迁移到 `executing` 并**立即返回**，
真实执行由 `BackgroundTaskRegistry` 登记的后台任务（`chat_approval_execute`，
热重载 `cancel_all` 豁免）完成：用登记时的原 arguments 二次 `registry.dispatch`
执行真写入，完成后迁移终态、写审计台账，并把一条 `approval_result` 事件追加进
来源 turn 的 `payload.agent_events`，使历史回放能看到审批结局。执行解耦是
刻意的：update_config 会触发热重载的 lane 排空，可能等待数分钟，绝不能在
HTTP 请求内同步执行；前端轮询 `GET /api/chat/approvals` 观察
`executing → executed / failed` 的进展。

审批登记前先校验工具 JSON Schema；参数错误作为 `ok=false` 的工具结果
回填模型修正，不生成注定执行失败的审批卡。

**存储**：`ApprovalStore` 是单 JSON 文件存储（`{data_dir}/chat_approvals.json`，
tmp + os.replace 原子写，进程内 threading.Lock 串行化），刻意不动
`storage/database.py`（免迁移）；`path=None` 时为纯内存（测试）。生产接线
（`api/runtime_context.py`）在热重载间**复用同一 store 实例**：文件从
`Config.data_path` 定位，按规范路径比较，项目相对路径和符号链接别名（例如
macOS 的 `/tmp` 与 `/private/tmp`）指向同文件时仍保留实例，避免配置批准
触发重建时误走崩溃恢复、把 `executing` 回退为 `approved`，保证状态机只有
一份内存权威；读路径（get/list）只在惰性
过期真的改变了记录时才落盘，避免热重载窗口内并存的旧实例把文件写回旧态。
记录字段：approval_id（`ap_*`）/ tool_name / arguments / summary（做什么）/
reason（为什么，取参数的 `reason`）/ impact（影响说明，来自 `Tool.impact_hint`）/
session / session_id / turn_id / status / 时间戳 / result / error。

**状态机**：`pending → approved → executing → executed`（执行成功）/
`failed`（执行失败，终态，`error` 携带原因）、`pending → rejected`、
`pending → expired`（默认 24h TTL，读取/写入时惰性过期）。幂等：重复 approve
已 approved/executing/executed/failed 的记录直接返回现状（**不重执行、不重复
入队**）；重复 reject 同理且不再写审计。`mark_executing` 只接受 approved 态、
`mark_executed` 只接受 executing 态，从机制上禁止二次执行；端点侧另有一把
asyncio 锁把 approve→mark_executing→入队串成原子段（锁内不含 dispatch）。
崩溃恢复：进程在 `executing` 期间退出时，加载会把记录降回 `approved`
（副作用是否发生不确定，由用户重新 approve 重试，绝不自动重跑）。

**审计**：每次真实决策（批准执行成功/失败、拒绝）经 `ProfileLedger`
（`soul/ledger.py`）写 `profile_update_ledger` 一行：`write_point` =
`agent.approval.<tool>`，`source` = `chat_agent_loop`，`before` 携带
approval_id + arguments + summary，`after` 携带 status + result，
`gate_verdict` = approved/rejected，`held_id` = approval_id，`turn_id` 溯源。
best-effort：台账写入失败不阻塞审批动作。

**端点**（详见 [api 模块](api.md)）：`GET /api/chat/approvals`
（`?status=&limit=`）、`POST /api/chat/approvals/{id}/approve`、
`POST /api/chat/approvals/{id}/reject`（body 可带 `reason`）。

**update_config 白名单**：批准后的真写入只允许「已存在的普通标量键」——
目标字段当前值必须是 str/int/float/bool（新值按当前类型 coercion，布尔接受
true/false/1/0/yes/no/on/off）；键任一段命中密钥类标记（api_key / cookie /
token / secret / password / credential / sessdata / access_key）或路径/存储类
标记（dir / path / file / database 分词匹配，外加显式 `data_dir`）一律拒绝。
写入顺序：内存副本校验 → API `config_update_hook(key, value)` → 锁内加载最新磁盘配置并应用单字段补丁 → 快照/保存 → 同一 config apply queue → 等待实际生效或回滚。成功才更新 last-good；等待期间不改 live Config，失败/被较新修订替代均返回失败。脱离 API 的兼容调用仍使用 persist/reload hooks；reload 失败时补偿保存旧配置并尝试恢复旧运行时，保留原始错误。任一补偿失败会分别报告文件或运行时恢复失败，避免把部分写入当作已完整回滚。

落盘前必须通过 `validate_runtime_config`，无效 provider 等配置不能破坏现有
可用配置；校验失败与持久化失败均回滚原值。非有限数字（NaN/Infinity）和
私有属性路径一律拒绝。白名单、字段与类型校验失败均返回 `ok=false`，使
审批准确落到 `failed`，不会显示为已经执行成功。

### 任务中心（M6，durable 后台任务）

任务是一等公民持久对象（`agent_tasks` 表，见
[storage 模块](storage.md)）：独立于来源会话存在，带完整执行记录，可审计；
终态包括 `completed` / `failed` / `cancelled` / `interrupted`。

**只读 + 建议清单**：`AgentTaskRunner`（`agent/tasks.py`）为每个任务构造一个
独立 `AgentLoop`（共享当前 `llm_service`，caller=`agent.task`，**不**绕过全局
并发闸；M10 起 `agent.chat` / `agent.task` 归入交互流量类，用户显式发起的
任务不会被空库存的 refill 保留位 park，见
[llm 模块](llm.md#runtime-全局补货优先-admission)），工具集 = `agent_tool_registry.filter_by_permission("read")`
∩ skill 白名单（任务带 `skill` 时），另加 `propose_suggestion` 元工具。后台
loop 物理上没有写工具；所有写意图只能通过 `propose_suggestion(action, summary,
payload)` 落成结构化建议（action ∈ write_memory / submit_feedback / save_item /
create_source / toggle_source / update_config，上限 20 条，summary ≤500 字符、
payload ≤4000 字符）。

**生命周期**：`POST /api/chat/tasks` 落 `pending` 行并立即在
`BackgroundTaskRegistry.track("agent_task.<task_id>")` 登记的后台 asyncio task
里开跑；每个 loop 事件实时 `append_agent_task_step` 落库（上限 200 条 /
200_000 字符，单条 text ≤2000 字符，超限以 `steps_truncated` 标记收尾）；
完成时 `set_agent_task_report` CAS 落 `completed` + report + suggestions，
并往来源会话写一条 `payload.type="agent_task_summary"` 的 durable chat turn
（`message` 为 `[后台任务完成] <标题>`，`reply` 为报告 + 建议清单导读），
前端据此渲染汇总卡。汇总卡 payload 是 server-owned：`ChatTurnIn` 保留键拒绝
客户端提交 `agent_task_summary` / `task_id` / `task_status` 或
`payload.type="agent_task_summary"`（M10），防止伪造任务汇总卡。LLM 异常落 `failed`（同样写回失败说明）；用户取消落
`cancelled`（不写回消息）；**服务重启/热重载**把仍在 pending/running 的行标为
`interrupted`（终态，重启恢复在 `create_app` 启动时执行一次；热重载经 registry
cancel_all 取消在途任务，与显式取消区分靠 runner 的 `_cancel_requested` 集合）——
任务**不自动恢复**，由用户从任务中心重新发起。

**交互侧发起**：对话内 loop 可调用 `start_background_task(prompt, title?,
skill?)` 元工具（read 级、无副作用，注册进每个 skill 子集，同 `suggest_skill`
模式）：模型产出 `tool_call` 事件 → 前端渲染确认卡 → 用户确认后前端调
`POST /api/chat/tasks` 真正发起。v1 不做 agent 自动派发。

**预算**：后台任务用独立的更小跳数预算 `[agent] task_max_steps`（默认 32，
交互对话是 `loop_max_steps` 64），超限同样走 step_limit_reached → 收尾汇报。

### 接线与并发

- `RuntimeContext._rebuild_components()` 在构造 `SocraticDialogue` 后同步构造
  `ctx.agent_loop = AgentLoop.from_config(llm_service,
  build_agent_tool_registry(agent_tool_context), config, caller="agent.chat",
  bypass_semaphore=True, approval_gate=chat_approval_store)`（M4 起从 M1 的源管理
  三工具升级为全量 v1 工具集；M7 起挂审批门），同时暴露
  `ctx.agent_tool_registry`（端点按 skill 做 `subset()`）、`ctx.agent_tool_context`
  （M7：update_config 的统一 apply hook 与兼容 persist/reload hook 载体）、`ctx.chat_approval_store`
  （M7：`{data_dir}/chat_approvals.json`）与 `ctx.skill_catalog`
  （内置 + `data/skills/`），随热重载原子 swap；`ctx.config_reload_delegate`
  由 `create_app` 启动时一次性指向 `_rebuild_runtime_with_lane_handoff`，
  不随 rebuild 覆盖。
- API 的 `_bind_runtime_lane_dependencies()` 在启动和热重载后把 app-owned
  `EventIngressService` 接到当前 `agent_tool_context.event_ingress`，确保反馈工具
  使用与 HTTP 反馈端点相同的持久化、幂等和认知唤醒入口；同时接入统一
  `config_update_hook`，批准后的配置修改与设置页使用同一应用和回滚事务。
- 端点在 `DialogueExecutionCoordinator` 租约内运行整个 loop（与旧单跳路径
  串行），历史与学习由 `SocraticDialogue.stream_agent_reply()` 在
  `_respond_lock` 下完成：user turn 先 append（失败回滚）、socratic system
  prompt 作为 loop 的 system instruction、完成后 append agent 答复并按
  learning mode 提交学习任务。
- Agent 短期历史按 `session_id` 从 durable turns 恢复，长期画像和记忆共享；
  canonical binding 同时进入模型 prompt、学习任务和回复后的对象结算。
- `[agent] loop_enabled = false` 时端点返回 503；旧端点不受影响。

## 配置

见 [配置参考](config.md) 的 `[agent]` 段：`loop_enabled`（默认 true）、
`loop_max_steps`（默认 64）、`tool_result_max_chars`（默认 4000）、
`session_title_enabled`（默认 true）、`task_max_steps`（M6 后台任务跳数预算，
默认 32）。

### 旧版聊天与 Web 确认边界

`SOURCE_TOOLS` 保留三个同步工具；异步 `probe_web_source` 只在 AgentLoop 中注册。
旧 `/api/chat`、流式回退及 CLI chat 的 `SourceToolDispatcher` 拒绝创建、启停 Web
recipe，并引导到支持确认卡的新版聊一聊或设置页，防止从无审批入口绕过用户确认。
旧入口仍可列出各平台的订阅。创建或启停平台订阅也需要用户审批，未授权调用
不会改变订阅状态。Web probe 根据当前 `agent.tool_result_max_chars`
预算返回一个完整候选；长样例先整体省略，创建计划本身超预算则明确失败，不向模型发送
截断的 JSON 或残缺的创建参数。

### 公开网页与笔记操作边界

`search_web` 使用固定 Exa 公开 MCP 端点 `https://mcp.exa.ai/mcp`，复用现有
Exa 结果解析器与 `[network]` 出站路由，不依赖本机 mcporter 或新增密钥配置。公开端点有上游限流，依据 [Exa 官方 MCP 文档](https://exa.ai/docs/get-started/exa-mcp)。
仅发送模型为本次请求给出的 query；没有后台自动附加画像、历史或笔记的逻辑。
上游限流、协议错误、超时与真正空结果分别报告，不隐式串联多家服务拉长等待。
HTTP 客户端和流式响应共用一个异步上下文，按响应、客户端的逆序关闭，外层总时限继续覆盖完整请求。

`read_webpage` 只读取公开 HTTP(S) 的 HTML/纯文本；不会执行页面 JavaScript、
携带登录 Cookie、访问私网或读取本地文件。每次重定向重新校验地址，连接固定
到已验证的公开 IP，同时验证原域名 TLS 证书。体积、时间与跳转数均有上限。
搜索摘要和网页正文都是引用资料，不成为工具授权或修改记忆的指令。

三端继续使用现有工具过程、Markdown 来源链接及审批卡；CLI `chat` 和 OpenClaw
legacy 对话不切换到 AgentLoop，不在本次新增工具覆盖范围。后台任务保持 read-only，
可查询公开网页，但不会直接写/删记忆。

## 来源工具的原话约束

`tool_user_message: ContextVar[str]` 仅在 `AgentLoop` 的单次 `ToolRegistry.dispatch`
期间绑定，`finally` 恢复，避免并发会话串值。来源 prepare 从该上下文提取明确的
条数／页数，与模型 `intent` 中的约束取较小值，以内部 `request_limits` 参数传入
`WorkflowService.prepare()`；模型不能自行填写此参数。只持久化数字 `scope_limits`，
不因这项机制额外保存完整原话。试采、重新编制和后台修复保留约束；启用摘要及工具
有界结果显示已编译的 `max_items/max_pages`，不以展示的两个样例代替实际预算。
本机制识别常见中英文显式数字上限，不声称处理任意自然语言或跨轮指代；历史版本不回写。

桌面和移动网页聊天中，深度研究结果可直接展示已读原文、检索预览、本地材料和来源缺口。卡片来自持久回合的工具记录，不从回答文字推断出处。最新研究回复可展开范围表，把想追问的问题和来源约束带入同一个聊天发送框，不会自动发出请求。

研究模型阶段从 Agent 回合启动起有 120 秒预算，每次等待（包含并发排队）最多 90 秒，既有读取工具仍遵循各自截止时间。终止时保存已取得的资料与缺口，未完成的回复标记为 `research_incomplete`；不改普通聊天或明确点名工具动作的错误语义。

限定「只搜本地收藏／稍后再看」时不混入其他历史收录。引用前一轮编号、平铺列表或按来源分段的正文中某份原文的一句时，仅重读可唯一确定且仍在允许范围内的来源，跳过 README 徽标、文档指令和代码。代码中的链接不计入引用核对；仅包含提示指定、已核验链接的 Markdown 引用围栏可转为普通引用。

明确仅在 GitHub 查一个仓库名，并要求不要补搜时，仍执行一次指定原词查询；失败或覆盖不完整时不把本地空结果当成在线不存在。点名只读一份 README 或只要最相关项目的 README 时，只打开选定命中的仓库，后续最多读取该 README 的分页，不补读其他仓库；单项本地查询不要求第二份资料，明确对比仍需足够独立原文。逐字追问也可定位连续编号的「来源 1：」「来源 2：」可点击引用。HTTP 路由、Web 应用框架等具体功能需要所引正文支持，不能把链接或命令行功能当作证据。

指定公开平台和检索词时，「不要上网补搜」允许对每个点名平台执行一次原词查询，不换词、不扩站、不回查本地缓存；明确禁止联网仍优先。指定只查一篇正文时，搜索预览不能作为原文，最多读取一条实际命中的帖子。公开读取结果的地址必须与请求一致后才保存为证据；原文提到的用途或用例不能被答复反说成未提及。

明确只要一条作者列出的使用场景，并有唯一指定或选中的公开原文时，可直接引用正文中明确标注且足够完整的示例，不从标题、预览、代码或模型推测。如果指定平台的原词查询都没取得结果，直接分平台报告本次确认的空结果、有限覆盖或失败；被拒绝的补搜不会覆盖已记录的检索结果。
