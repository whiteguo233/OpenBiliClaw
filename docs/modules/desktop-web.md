# 桌面 Web（Desktop Web UI）

## 自建 OpenAI 兼容服务（#386）

| 已实现功能 | 公开接口与行为 |
| --- | --- |
| 自建模型设置 | 桌面设置和首次设置向导允许 `openai_compatible` 实例留空密钥，仍需填写服务地址与模型。 |

## 免费模型账户诊断（待发布）

| 已实现功能 | 公开接口与行为 |
| --- | --- |
| 桌面端与设置向导 | 初始化检查表、发起请求和失败提示读取 `/api/init-status` 与 `/api/init` 的分类详情。聊天和向量分别匹配，旧响应缺少详情时保留原有引导。 |

## 首次打开消息（待发布）

| 已实现功能 | 接口与行为 |
| --- | --- |
| 首次画像加载 | 启动请求和消息页刷新共用 `applyProfileSnapshot()`。用户在 `GET /api/profile-summary` 首次返回前打开消息时，空列表会补入兴趣与避雷确认。已有消息或正在处理反馈时保持当前列表，避免覆盖撤销操作。 |

## 预算账本不可用提示（待发布）

运行状态返回 `llm_daily_budget_state=unavailable` 时显示账本故障及当前模式的约束，不误报真实零花费。

## 外链安全、鉴权头与实时流退避（2026-12-24）

| 已实现能力 | 行为 |
| --- | --- |
| 共享外链协议过滤 | 新增 `/shared/url-sanitizer.js`（纳入 `DesktopAssets.DESKTOP_SCRIPTS` 与桌面/移动/Setup 入口），桌面 `app.js` 推荐/收藏/惊喜/通知与 `window.open` 统一经 `sanitizeExternalUrl()` 仅放行 `http:`/`https:`，拒绝 `javascript:`/`data:`，所有 `window.open` 附带 `noopener,noreferrer`。 |
| `source-login.html` 与 `fish-settings.js` | 统一携带 `X-OBC-Auth: 1` 与 `Authorization: Bearer`（存在 `sessionStorage` token 时），`fish-settings.js` 适配反代路径前缀；遇 `401`/`403` 立即停止轮询并在 `pagehide` 清理定时器。 |
| WebSocket 指数退避与 401 停流 | Desktop `/api/runtime-stream` 改为指数退避+抖动重连（1.5s–30s），收到 `4401` 或 `handleAuthRequired` 时停止 WS 重连与后台 `setInterval` 轮询。 |

## B 站主账号扫码登录（待发布）

| 已实现功能 | 接口与行为 |
| --- | --- |
| 重新登录提醒 | 点击扫码时通过 `GET /api/bilibili/auth/status` 检查登录状态。已登录时显示当前账号，选择「继续扫码」才会生成二维码。首次登录直接出码，登录过期或状态不明时随二维码提示已有数据会保留，换号可能影响推荐。 |
| 显示二维码 | 在「设置 → 平台源 → Bilibili」选择「二维码」，点击「扫码登录 B 站」后才请求 `POST /api/bilibili/auth/qrcode`。浏览器在本地生成二维码，无需安装 agent-browser。 |
| 确认登录 | 区分未保存、已保存待验证和已验证，刷新凭据摘要、接入状态和初始化条件。登录凭据单独保存到当前后端，不提交其他设置或覆盖手动 Cookie 草稿。 |
| 停止扫码 | 点击停止、切换认证方式、收起卡片或离开平台源设置时立即隐藏二维码，不再发起轮询。若已发出轮询，会等待最后一个回执再展示结果；请求失败或超时时提示先核对接入状态。停止轮询不能撤销已经保存的登录。 |

## 蓝鱼实验室（待发布）

| 已实现功能 | 接口与行为 |
|---|---|
| 预览与运行 | `/api/fish/run` 将只读预览和已保存配置下的确认发送分开；刷新状态保留草稿和运行结果，提示异常账本与未确认投递。 |

详见[蓝鱼实验室](fish.md)。

## 聊天渠道状态

| 已实现功能 | 公开接口与行为 |
| --- | --- |
| 查看已读片段 | `researchProgress(steps)` 汇总同一 URL 的实际阅读记录。点击展开可核对原文、时间点、语言、出处与缺口，每个来源最多显示八个不同片段。单链接请求带 `caption_track` 时显示整轨条数和全文，可保存含原链接的 TXT。每条起止有效时另可存 SRT。区分完整字幕、整集转写与片段。旧回合只保存已有片段。桌面、移动网页和扩展使用同一渲染器，内容按纯文本转义。 |
| 渠道明细 | `OpenBiliClawAgentChat.researchProgress(steps)` 按搜索结果的 `summary` 汇总不同来源，分列展示可用范围和访问限制。窄屏自动换列。原文清单仍按实际读取去重。旧记录缺少摘要时沿用成功检索次数。 |

「聊一聊」的研究步骤显示检索范围、词或原文站点，以及本批命中数。桌面引用可悬停查看 URL，带箭头的链接在新标签页打开。

## 初始化画像空块（2026-11-11，待发布）

| 已实现功能 | 公共接口与行为 |
| --- | --- |
| 初步画像展示 | 沿用 `GET /api/profile-summary` 字段，显示后端统一生成并保存的内容侧推测及「待确认」标记。 |
| 未知 MBTI | 缺少 MBTI 或 `type` 为空的对象均显示「仅凭观看和收藏无法可靠判断 MBTI，可在聊一聊中补充自述或测试结果。」，不再渲染只有横杠的空块。 |

接口/导航不变，现实身份、无依据的负偏好和未调度的主动试探不强行生成。浏览器与初始化验收见[记录](../testing/2026-11-11-profile-completeness.md)。

## 初始化平台选项（2026-11-09，待发布）

| 已实现功能 | 行为 |
| --- | --- |
| 额外账号信息按需展开 | PC 初始化来源列表仅在勾选 Bangumi / GitHub 时展示对应用户名、令牌和帮助；取消勾选收起，重新勾选保留输入。 |

公开接口：`POST /api/init` 契约不变，未选来源不提交 `source_options`；不改变常规配置页的账号编辑功能。

## 远程访问设置引导（2026-11-06）

| 已实现能力 | 契约 |
| --- | --- |
| 默认关闭 | 首装和初始化默认免密进入本机 Web。要从其他设备访问，在本机 Web「设置 → 通用」勾选「局域网访问密码」、填写密码并保存。保存前，远程页面只显示设置指引。 |
| 状态入口 | `GET /api/auth/status` 的 `setup_required` 显示设置引导；开启后 Web 使用密码登录，扩展使用设备密钥配对。 |
| 登录触发 | 桌面和手机 Web 只在主 API 返回 `authenticated=false` 时锁定页面。业务 401 或主 API 确认仍已认证时保留界面；桌面只在登录响应确为 `bearer_requires_ttl` 时提示跨源有效期。 |

公开接口与错误码见 [API Auth](api-auth.md)。关闭开关的说明改为仅允许本机访问，不能继续显示局域网免密。


## 硅基流动固定实例（2026-11-07，待随应用发布）

| 已实现能力 | 行为 |
| --- | --- |
| 普通 LLM 实例 | Qwen3-8B 与 Qwen3.5-4B 各是一个固定实例，与自有渠道共用实例列表、默认链和模块链；卡片标注只读，只有测试入口，不能编辑、删除、停用或复制。 |
| 独立 Embedding | 在原 Embedding Provider 下拉选择硅基流动 BGE-M3（1024维）或本地 Ollama；与聊天实例独立，不覆盖另一份隐藏配置。“默认 / 备选”仍是单端点加构建期备选，不是 LLM 式多实例运行时调用链。 |
| 手机配置并存 | 固定免费 LLM / Embedding 选择与 Jev 原生探测共用现有设置页；Jev 表单通过 `probeJevConfig` 测试当前草稿，保存 Jev 时不改未变更的聊天 / 向量配置。 |
| 初始化与切换 | 初始化保存普通实例和向量配置；PC / 插件可把另一免费实例加入备用链，手机可选择主实例，Provider 选择框纵向排列、约束宽度并保持 44px 点击高度，避免长模型名溢出窄屏；完整链编辑通过 PC 设置。选择免费服务不隐式添加付费备用。 |
| 安装、探测与通知 | 内置实例测试自动准备签名组件，普通实例探测只测该实例，Embedding 单独探测。凭据通知按实际启用能力保留，状态刷新保留恢复按钮和未保存草稿。 |

公开接口：内置实例的 `read_only=true` 由后端计算；`PUT /api/config` 拒绝其任意字段修改及新建副本，整体替换实例列表时保留被省略的内置项；仅改变调用链可生效。`GET/PUT /api/config` 使用 `llm.instances`、`default_chain`、`routes` 与 `embedding`；`POST /api/config/probe-service` 使用 `kind=llm_instance`（带 `instance_id`）或 `kind=embedding`；模型发现返回获批的两个 ID。组件就绪和凭据通知仍通过兼容的 `llm.sponsored` 元信息输出，组件安装沿用 `POST /api/config/sponsored/prepare`，不向页面暴露共享 Key、路径或任意运行命令。 手机端只提交用户实际改动的 LLM/Embedding 字段，保存 Jev、语言或同步选项不会强制迁移未改动的旧 LLM 配置。

共享前端 `syncInstance()` / `syncEmbedding()` 只控制普通字段；`renderNotice()` / `updateStatus()` 渲染无凭据通知。原 `mount()` 独立方案表单已移除。已有免费开关配置在后端迁移为实例和链。免费实例仅启用文本 / JSON / 工具能力，BGE 不支持图片向量；图片能力是可选能力，不影响初始化。

## 手机扫码连接（2026-10-26）

| 已实现能力 | 行为 |
| --- | --- |
| 三种网络 | 「手机版」可选择局域网、系统 / 应用内 Tailscale、公网或自定义地址。 |
| 可访问地址 | 已保存的回环地址不再覆盖局域网探测；仅监听本机时隐藏 LAN / 系统 Tailscale 二维码；没有地址时禁用复制。 |
| 统一链接 | 相机扫码打开 `/m/`，新版原生 App「扫码连接」解析同一链接并保存后端；仅应用内节点带 `obc_connection=tailscale`。 |

公开前端接口：`/shared/mobile-connection.js` 的 `OBCMobileConnection.connectionChoices()` 生成地址选项，`createPanel()` 管理选择、输入、加载与复制状态；插件随包复制同一源码。每次打开重新请求 `GET /api/qr-info`，失败或空响应不复用旧 Wi-Fi 地址。二维码本机编码，短链接用 QR v5，长链接用 v10（最多 271 UTF-8 字节），不调用第三方二维码服务。配置字段不变。使用与协议见[手机扫码连接](../mobile-connection.md)。

## 首屏静态脚本交付（2026-10-23）

```text
包内桌面/共享脚本 → DesktopAssets（固定依赖顺序；最近两个内容版本；预压缩 gzip）
                 → /web/assets/desktop-bundle.js?v=… → /web 一次 defer 请求
共享源码/原资源入口 → 移动端/插件；无需 Node 构建，无安装或配置变化
```

源码 `index.html` 保留独立脚本标签，真实 API 响应将 16 个脚本（含 `/shared/url-sanitizer.js`）按原顺序合并成一次 defer 请求；主题恢复等内联代码保持原位。模块 `api/desktop_assets.py` 只读取固定包内资源，按全部脚本、5 个样式表和 HTML 输入生成内容版本，并缓存最近两个构建及 gzip 表示。来源管理的 `custom-sources.js` 在主应用初始化前加载，其脚本与样式修改都会更新版本。输入不变时复用构建；不改变 JavaScript 的解析、初始化和业务请求内容。静态文件仍公开，推荐等业务接口继续受密码门禁保护。

| 公开入口 | 行为 |
| --- | --- |
| `GET /web`、`/web/`、`/web/index.html` | 同一份 `no-store` 页面，引用带内容版本的脚本包。 |
| `GET /web/assets/desktop-bundle.js?v=<version>` | 返回对应保留版本，按 gzip/identity 协商编码，支持 ETag/304；未知或已淘汰版本返回 404，不替换成新内容。 |
| 原 `/web/assets/js/*`、`/shared/*` | 继续提供独立源文件，兼容移动端、插件共享代码与开发工具。 |

完整 HTTP 缓存与编码约定见 [API 模块](api.md#桌面首屏静态脚本2026-10-23)。`tests/test_desktop_asset_bundle.py` 覆盖依赖顺序、拼接语法、版本失效与淘汰、编码协商、缓存复用及鉴权边界。

## 性能采样后的启动优化（2026-10-23）

| 已实现能力 | 行为 |
| --- | --- |
| 默认简体快速启动 | 共用 i18n 运行时不下载恒等词库、不扫描原始中文 DOM；语言切换仍恢复源文本。 |
| 滚动控件合并测量 | 回到顶部控件把启动、滚动、窗口变化的布局读取合并到下一帧，避免在首屏构建中强制布局。 |

公开 API 与配置不变。真实页面、冷热缓存、语言切换及网络安全回归见[性能采样验收](../verification/2026-10-23-profiled-startup.md)。

## 启动关键路径（2026-10-23）

已实现：defer 脚本保持依赖顺序并移到 head，提前发现资源；恢复连接地址和前端偏好后立即开始鉴权，与首屏渲染重叠。隐藏的局域网鉴权／开机自启动设置不再启动即查询，首次禁用控件，打开设置后读取服务器状态。登录门禁、公开 API、配置与依赖不变。真实交替测试仅证实小幅热启动收益，冷启动未改善，详见[启动验收](../verification/2026-10-23-startup-latency.md)。

## 首屏请求调度（2026-10-23）

推荐卡片的收藏／稍后再看状态查询不再在建卡过程中同步扇出：统一在后续任务中发送，最多两个在途请求，失败也会释放名额。实际保存／取消操作保持直接调用，沿用 mutation registry 的版本保护。辅助首屏水合任务以两个 worker 独立处理，推荐、运行状态和待确认提示仍立即启动，单项失败不终止其余任务；运行状态首读结束即建立实时连接，不等待辅助面板完成。公开 API、配置、依赖和安装流程不变。性能数据与回归范围见 [整页排队优化记录](../verification/2026-10-23-web-cover-queue.md)，追加八轮真实请求对照见 [A/B 验收](../verification/2026-10-23-cover-live-ab.md)。

## 完整候选评估器选项

设置主说明收敛为一句：“选择 Jev 后，只有候选内容评估改用 Jev；聊天、画像等仍沿用原来的 LLM 配置。”
服务连接开关直接标注“不切换评估器”；评估模式和地址 / Token 技术说明默认折叠，数据发送与测试计费提醒仍可见。
桌面、移动 Web 和插件保持一致；仅调整文案与信息层级，公开 API、配置字段、调用路由及 CLI 均不变。
回归入口：`tests/test_jev_connection_form.py` 检查只启用连接仍保留原评估器、技术说明默认折叠且可键盘展开；
`test_desktop_web_settings_save_e2e.py`、`test_jev_settings_popup.py`、`test_jev_settings_mobile.py`
检查三端一句话说明及配置保存。手工复核路径为“设置 → 高级功能 → 候选评分模式”，展开两类说明后仍可查看完整限制。
测试修正、间歇性通用刷新失败及原分支对照见[本轮验证记录](../verification/2026-11-07-jev-settings-copy.md)。
该提交的真实 OpenRouter 复验已覆盖桌面 / 实际插件保存和候选评估、默认 LLM 路由保持及容量缩小；移动 Web 后续草稿探测出现 `invalid_response`，整体未全通过，调大恢复 / 重启本轮未执行，见同一记录的真实请求章节。

三端共用 Jev 表单增加“测试连接与评估”，以当前草稿调用 `POST /api/config/probe-service`
的 `kind="jev"`。1 条合成内容完整 8 题、单次 HTTP 尝试；不加载真实画像、不写配置，
费用提示在按钮旁。请求中禁用重复点击，编辑后旧结果失效；具体合同见 [API](api.md#jev-草稿完整评估探测2026-11-06)。

高级设置新增 `eval_scorer=jev`（纯文本 / 受控分类实验模式），显示独立 provider readiness
及与封面评估不兼容的说明；保存由后端统一校验。
未知主题 / IP 不由 LLM 补全。插件高级设置和移动设置提供相同模式入口，CLI 展示同一配置。
Jev 连接区可配置服务开关、Base URL / 完整 API URL、Token、固定模型、双上下文上限、每批候选数、
超时及传输重试。与评估模式可一次保存；Token 密码输入、留空保留、明确清除，保存后清空，
只在后端本机 TOML 保存，不进入浏览器存储/读取响应。共享
`web/shared/jev-settings.js` 的 `mount(root, evaluator, {probe}).load(provider, evaluation)` / `collect()`
也供插件与移动 Web 使用。更换 URL 必须重填 Token，换模型不继承旧容量；同样支持原有 env。
readiness 与配置后台应用状态均不等于联网/质量验收；显式探测只认证本次合成评估，不认证推荐质量。
地址类型明确区分 SDK Base URL 与完整原生接口。Base 自动补 `/v1/systemone`，已有 `/v1`
不重复；例如 OpenRouter Base 为 `https://openrouter.ai/api`。保存后从 canonical endpoint
恢复表示；旧自定义路径仍显示完整地址，不改写为官方服务。三端均由后端发送 Bearer Token。

## 概述

来源故障沿用「设置 → 日志 → 异常报警」：连续 3 次普通采集失败、立即登录／验证暂停和成功恢复
均可查看；恢复使用独立“已恢复”样式并保留原故障。`renderDiagnosticsAlerts()` 消费同一
`GET /api/diagnostics/alerts`，事件流收到 `diagnostics.alert` 后刷新。历史读取失败保留已显示记录。
消息铃铛的 `source_settings` 动作直接定位对应来源卡，普通故障不会打开登录接管。
来源卡也显示前两次短暂失败的安全原因与既有重试时间；登录按钮仅出现在人工处理问题上。

聊天布局修复（2026-10-23）仅调整桌面 Web `/web` 的 `.chat-page`，包括安装版内打开的网页与其窄屏模式；移动 `/m`、插件 popup 和 CLI 没有该容器，不改布局。无新接口、配置、依赖或安装流程。

`src/openbiliclaw/web/desktop/` 是桌面 Web 单页应用（`/web`，入口
`index.html`，主逻辑 `assets/js/app.js` 单文件 IIFE，样式
`assets/css/app.css`）。本文档当前聚焦「聊聊口味」tab 的 agent loop
前端（M8，设计共识见
[聊一聊 Agent Loop 设计](../plans/2026-09-23-chat-agent-loop-design.md)，
后端协议见 [agent 模块](agent.md) 与 [api 模块](api.md)）。

## 推荐导演批次协议（桌面 / 移动 Web）

桌面 `/web` 与移动 `/m/` 推荐页复用
`web/shared/director-client.js`，与插件 side panel 使用同一份生成幂等、
批次归因和可见曝光策略。现有布局不变；编排策略由后端配置决定，前端不
把 `jev_recurrent`、`agent_jev`、`agent_only` 实现成三套请求逻辑。

- **读取与生成分开**：`GET /api/recommendations` 在导演启用时只恢复已提交
  批次。响应 `director.requires_generation=true` 且页面可见、没有现有卡片时，
  前端显式 `POST /api/recommendations/director/generate`，意图为 `NEXT`。
  加载更多仍调用 append（`NEXT`）；换一批仍调用 reshuffle（`STAY`）。
  只有后端明确返回 `409 stay_without_batch`，首次换一批才转成新的 `NEXT`
  请求；其余 STAY 不会被静默改成推进。
- **失败不重复消费**：生成请求 ID 按动作和来源保存在 localStorage，网络失败、
  页面重载后重试沿用同一 ID；请求在途禁用相应按钮。换批失败保留旧卡片，
  不因空响应或异常提前清空。平台 scope 由后端追加到基础 `stream_ref`，
  客户端不会把已经带平台的返回 stream 再追加一次。
- **真实可见才曝光**：卡片保留 `batch_ref`、`stream_ref`、`item_key` 与原始
  recommendation `id`，并绑定相同含义的 DOM data 属性。共享模块使用
  `IntersectionObserver`，只在卡片已挂载、与视口相交且 `document.hidden=false`
  时发送 `/api/recommendations/director/present`。获取数据、预加载、后台标签页
  和未滚到的卡片不算曝光；缺少观察器时也不伪造曝光。
- **归因和有限重试**：可见 ACK 使用稳定的 batch/推荐行 ID，失败最多重试
  两次；点赞、点踩、评论和推荐点击都携带原始推荐行 ID 与 `batch_ref`。
  恢复历史批次不重新生成推荐行。旧后端、缺少 director 元信息或 mode=off
  时保留原 API body 与推荐行为。

协议单测为 `tests/js/director-client.test.mjs`，Python 包装入口为
`tests/test_director_frontend_protocol.py`；
`tests/test_director_frontend_e2e.py` 使用真实浏览器和本地合成接口覆盖桌面、
移动首屏生成、屏外/后台不曝光、恢复不生成及反馈批次归因。插件打包通过既有
shared 资源复制流程分发同一文件。

## 已实现功能

LLM 实例设置页可选择 `api_route`（API Route），新实例预填 `gpt-5.5` 与 `https://global.api-route.com/v1`；模型发现、探测及保存沿用既有 OpenAI 兼容实例流程。首次运行 `/setup/` 向导也提供该选项与 API Key 入口。

LLM 实例设置页可选择 `cheaperinference`（Cheaper Inference），新实例预填 `gpt-5.4-mini` 与 `https://api.cheaperinference.com/v1`；模型发现、探测及保存沿用既有 OpenAI 兼容实例流程。首次运行 `/setup/` 向导也提供该选项与 API Key 入口。

LLM 实例设置页同样可选择 `opencode_go`（OpenCode Go 订阅网关），新实例预填 `kimi-k3` 与 `https://opencode.ai/inference/go/openai/v1`；`x-opencode-session` 与 User-Agent 由后端适配器补齐，前端不需要额外字段。该类型的「获取模型」不可用（Go 的模型目录不在 OpenAI 兼容 base_url 下），页面按后端 `ok=false` 的说明提示去控制台复制模型 ID；首次运行 `/setup/` 向导与保存 / 探测流程沿用既有实例流程。

| 任务 | 状态 | 说明 |
|------|------|------|
| 惊喜推荐首次反馈 | ✅ | 初始卡不显示示例标题和虚构的推荐理由。拿到真实条目后才可切换、反馈、保存和发起讨论，避免提前点击没有提交。 |
| 聊天来源引导 | ✅ | PC 聊天输入框上方是默认收起的「添加网站 / RSS 来源 · 说明与示例」单行折叠条，展开后含网站和 RSS 两个自然语言示例、试跑确认及管理／异常位置。默认折叠，已有历史也保持折叠，不改草稿或提交请求；会话头压成一行、待聊确认条与记录区间距同步收紧，把高度留给聊天记录 |
| 猜测卡紧凑化 | ✅ | 聊天记录中的 hypothesis 猜测卡宽度上限 680px、标题 16px、内边距 14/16/12px、动作按钮 32px；依据展开/收起与四动作不变，卡片仍按标题/依据/结算态/主次动作分层 |
| 来源待处理提醒 | ✅ | 消息铃铛及来源设置显示验证／登录暂停，按钮进入对应来源或草稿接管。前台每 30 秒、打开消息及来源变更后同步持久提醒，同来源合并；临时断线保留提醒，恢复成功后消除 |
| 验证域授权 | ✅ | 接管页显示当前登录／验证域选项，逐域点击确认；刷新观察可发现延迟出现的验证框，空列表清除旧按钮；普通广告不提示授权 |
| 动态网站来源管理 | ✅ | 来源设置独立列出每个自定义网站，复用 `shared/custom-sources.js`；可保存名称、候选池占比、发现间隔，启停、归档、查看最近运行与重新登录。每个网站在占比总览中与内置平台平级；推荐/惊喜卡展示 `source_name`，内容平台仍为 `web`。旧版公开 Feed/Sitemap/listing 编辑器继续保留 |
| 来源刷新响应校验 | ✅ | `GET /api/custom-sources` 必须同时含 `items`、`executors` 数组才替换页面状态；不完整响应保留来源卡、编辑、份额总览和 Ego 状态。写入成功但刷新失败分别提示，不误报来源被清空 |

| 首屏静态脚本合并 | ✅ | 固定顺序的包内脚本经 `DesktopAssets` 变为一次 defer 请求；最多保留两个内容版本和预压缩 gzip，独立资源入口继续可用 |
| 配置应用状态恢复 | ✅ | 保存进入队列后每 2 秒查询应用状态，实时通知漏收或单次查询失败后继续恢复；终态停止查询，配置状态显示后台等待步骤/错误，保留新草稿 |
| 聊天工作区自适应 | ✅ | legacy 与带会话侧栏模式均占满主区域可用宽度，不继承内容页 1120px 上限；消息气泡仍限宽，窄屏沿用侧栏浮层和输入框定位 |
| 聊天首轮路由 | ✅ | 打开页面后立即提交主聊天时，先等本次能力探测确定模式。连续点击共用一次探测，恢复会话和角色后再创建消息。 |
| M8 流式过程展示 | ✅ | `POST /api/chat/agent/stream` 真流式：thinking 过程文本 + 每步一行折叠工具摘要（可展开参数/结果）+ 审批卡内嵌；完成后整体折叠为「过程（N 步）」；`final` 落成答复气泡；历史回放从 `payload.agent_events` 重建同一视图 |
| M8 会话列表 | ✅ | 侧栏（新建/切换/内联改名/归档/显示已归档），默认会话徽标，`active_turns>0` 活跃圆点，标题与预览轮询刷新（复用 2.5s 共享聊天轮询），当前会话持久化到 localStorage |
| M8 skill 切换 | ✅ | 会话条 skill chip（图标+名称）弹出角色选择浮层（`GET /api/chat/skills`），按会话记忆选择、下一回合生效；`suggest_skill` 工具调用渲染为切换卡（一键切换/忽略） |
| M8 审批卡 | ✅ | `approval_request` 渲染审批卡（summary+参数+impact，批准并执行/拒绝可填理由）；侧栏「待审批」入口带未读 badge（轮询 `?status=pending`，抽屉并列展示 executing 记录）；approve 端点异步执行：批准只入队，卡片就地转「执行中…」（按钮移除防重复点击），终态由 2.5s 轮询 `GET /api/chat/approvals`（executing 列表 + 全量快照）落到「已批准并执行」（含 result 摘要）或「已批准，但执行失败」（含 error 详情）；刷新/回放时 executing 记录覆盖归约出的 pending 卡恢复中间态；旧协议（响应无 `queued` 字段、同步返回 ok/result）按 `normalizeApproveResponse` 兜底直接显示结果；回放里 `approval_result` 显示审批结局与执行结果 |
| M8 任务中心 | ✅ | 侧栏入口 + 右侧抽屉：任务列表（状态/进度/取消）、详情复用过程流组件渲染 `steps`、完成后 report + 建议清单（逐项确认：soft_write「确认执行」/ hard_write「去对话确认」，v1 统一落成来源会话里的结构化指令消息）；`start_background_task` 确认卡；`agent_task_summary` turn 渲染系统汇总卡 |
| M8 回退与兼容 | ✅ | 探测 `GET /api/chat/skills` 失败 → legacy 模式（布局与行为与 M8 前完全一致）；agent 流 503（`loop_enabled=false`）时当轮回退旧 `/api/chat/stream` 单跳流式；delight/探针内嵌聊天、假设卡片、待聊确认、对话上下文引用等旧功能不动 |
| token 级流式渲染（issue #83） | ✅ | agent 流的 `delta` 事件逐 token 追加进实时回复气泡（`handleAgentStreamEvent` 直接累加 `live.replyText`；中间跳的 `thinking` 事件清空它、文本移入过程流，`final` / `done` 全文接管）；legacy 单跳流式沿用 `content` 增量渲染，后端换成真 delta 后自动受益 |
| 会话与流结束隔离 | ✅ | SSE 必须收到 `done` 才确认完成，提前 EOF 走历史恢复；历史快照按来源会话与请求代次校验；live 回复只在来源会话展示，旧回合 `done.skill` 不覆盖用户中途切换的角色 |
| 未发送草稿按会话隔离 | ✅ | 切换前保存当前输入，切回恢复对应草稿；新会话为空，发送或清空后不复活旧文字。草稿仅保存在本页面内存，不跨刷新或设备同步 |
| 聊天风格选择 | ✅ | 顶部独立风格入口，六种单选模板、说明和同题预览；保存到当前会话，刷新/跨端同步，从新消息生效。保存期间阻止本会话抢先发送；晚到请求不覆盖新会话或已保存选择 |
| 蓝鱼实验室设置 | 🧪 | 设置页新增「养蓝色大肥鱼」Tab（`assets/js/fish-settings.js`，数据按 Tab 懒加载）：总开关 / 只预览 / 独立小号 Cookie 保存与校验 / 可编辑人设、说话规矩与可选受众（只回哪类人） / 配额 / 预览一轮 / 发一轮 / 最近账本。全部走 `/api/fish/*`，不进全局 `PUT /api/config` 保存流程，鱼的 Cookie 与实验室字段也不混进主配置表单 |
| 审批拒绝草稿 | ✅ | 与移动 Web / popup 共用 `agent-chat.js` 的拒绝编辑保留助手，轮询和过程重绘保留原因输入与焦点；终态更新不会复活旧操作按钮 |
| 聊天提示条避让 | ✅ | 聊天页提示条固定在输入区上方且不接收指针事件，避免遮挡卡片或输入区、悬停导致提示长期不消失；其他页面仍可点击关闭与悬停暂停。`scripts/browser/chat-toast-hit-test.js` 验证真实 CSS 下的点击穿透 |
| 峰谷策略 | ✅ | 「设置 → 调度」新增“峰谷策略”（关闭 / 谷时才跑 / 优先谷时）、“峰值补货水位”、手动峰谷窗口（`peak_hours`）与窗口时区偏移，随 `PUT /api/config` 保存。窗口优先用价格目录的 tariff；目录没有窗口的 provider（如自建中转）可手填窗口 |
| 每日 LLM 花费上限 | ✅ | 「设置 → 调度」新增“每日 LLM 花费上限（¥）”数字输入与“超限时”下拉（暂停后台 / 仅提醒 / 全部停止），随 `PUT /api/config` 保存；下方状态行读 `/api/runtime-status` 的 `llm_today_cost_cny` / `llm_daily_budget_cny` / `llm_daily_budget_state`，超限标红并说明当前模式。`normalizeRuntimeStatus()` 与 popup 一样是显式白名单，新增字段必须同时登记，否则状态行恒为 0 |

配置状态接口：`GET /api/config/apply-status` 的 `state/requested_revision/applied_revision/message/error` 为权威快照。仅当前保存待应用时轮询，同一时间最多一个请求；终态和旧修订过滤沿用现有规则。此修复只涉及桌面 Web（含安装版打开的网页），移动 Web、插件 popup 与 CLI 不使用这个保存栏；不改后端应用流程、配置或安装器。

接口：`GET /api/chat/personas` 获取目录，`PATCH /api/chat/sessions/{id}` 保存 persona，
会话列表/详情中的 `metadata.persona` 是唯一持久来源。目录不可用时仅风格入口降级，
不影响已有角色和聊天；目录独立加载，不阻塞会话历史。切入 agent 模式即清除 legacy
共享历史，迟到的 bootstrap/legacy 快照不再覆盖当前会话。保存回执不确定时提示刷新或重试，
不宣称服务器未写入。

草稿隔离不新增 HTTP 接口：`selectChatSession()` 在更换会话 ID 前保存输入框的实时值，
随后同步恢复目标会话草稿，再请求历史。历史恢复和旧会话流完成不会把草稿带到其他会话。

提示条不新增接口；`body.chat-page-open` 与设置页共用输入区上方的避让位置。
三端补充实测、失败记录与修复见[三端逐项复验](../testing/2026-09-30-chat-three-surfaces-e2e.md)。

## 模块结构

`api/desktop_assets.py` 负责上述静态资源交付；前端业务源码仍按下列结构维护：

```
web/desktop/
├── index.html                       # SPA 骨架；chatPage = 会话侧栏 + 对话区 + 三个浮层
└── assets/
    ├── css/app.css                  # 末尾「聊一聊 Agent Loop（M8）」段：侧栏/过程流/卡片/抽屉样式
    └── js/
        ├── app.js                   # 主逻辑；M8 集中在「agent loop（M8）」注释段
        └── chat-agent-core.js       # M8 纯逻辑层（无 DOM）：SSE 增量解析、
                                     # agent 事件 → 过程视图模型、全部卡片/列表 markup
```

`chat-agent-core.js` 是 classic script，暴露 `globalThis.OpenBiliClawChatAgentCore`
（同时 `module.exports`，供 `tests/js/` 的 node:test 直接引用）。有意不碰 DOM、
不发请求：SSE 解析与过程模型归约可单测，DOM 胶水全部留在 `app.js`。

> 注：移动 Web / 插件 popup（M9）另有共享模块 `web/shared/agent-chat.js`
> 承载同类能力；桌面端的 markup 与桌面布局/样式深度耦合（宽屏侧栏 +
> 抽屉形态），v1 保持独立实现。后续可考虑把 SSE 解析与事件归约两层收敛到
> 共享模块，桌面只保留 markup。

桌面也加载 `/shared/agent-chat.js` 的 `captureApprovalDrafts` /
`restoreApprovalDrafts`，用于在 DOM 重绘前后保留用户正在编辑的拒绝原因。

## 关键交互接线（app.js）

- **惊喜推荐**。`index.html` 初始计数为 `0/0`，按钮禁用。`GET /api/delight/pending-batch` 或已有的实时更新提供条目后，由 `setActiveDelight()` 绑定当前卡片并启用可用操作。空队列保持禁用，空封面不作为键盘可操作目标。首个点赞仍经 `POST /api/delight/respond` 提交当前卡片的 `bvid`，没有卡片时不排队补发点击。首次读取失败时仍等待后续刷新。

- **来源说明**：`index.html` 的 `.chat-source-guide` 是默认收起的 `<details>` 折叠条，`<summary>` 直接承载说明标题与展开语义；展开后网站 / RSS 两个示例在 PC 并排展示、窄屏换行，内容区限高滚动。默认折叠让聊天记录获得更多可视高度，不新增公开 API、请求或自动建源行为。
  视口高度不超过 620px 时，聊天页允许纵向滚动，并为记录区保留至少 160px；说明仍可从单行折叠条展开，输入框保留；正常高度仍采用固定视口布局。

- **模式探测**：首次进入聊天 tab 时 `initDesktopAgentChat()` 拉
  `GET /api/chat/skills`；成功进入 agent 模式（`chatPage.has-agent-side`
  两栏布局），失败保持 legacy 单栏布局。同一个进行中的请求由连续进入和首次发送共享，
  已确定为 agent 的页面不重复探测。失败后再次进入仍可重新探测。
- `sendChat()` 提交主聊天时先记住用户选中的回复目标。若能力探测尚未完成，
  等待该请求和会话、角色恢复，沿用 8 秒请求上限。侧栏与历史加载不阻塞发送。
  探针和带有独立上下文的聊天继续走原路径。agent 模式下的主聊天转
  `sendAgentChat()`：先 `POST /api/chat/turns`（`streaming=true`，带
  `session_id` 与 `skill`）创建 pending turn，再消费
  `POST /api/chat/agent/stream` 的 SSE；每个事件经
  `OpenBiliClawChatAgentCore.createSseParser` 解析后 apply 进 live 过程模型并
  重渲染。503 时 `legacyStreamForTurn()` 复用旧单跳流式端点完成同一 turn。
  `streamAgentChatTurn()` 在缺少 `done`/明确 `error` 的 EOF 上抛出断连错误，
  不把仅有 `final` 的答复当作持久完成确认；live 对象保存发送时的会话和角色。
- **历史**：agent 模式下 `refreshDialogueTurns()` 改拉
  `GET /api/chat/sessions/{id}?limit=100`（默认会话收编 legacy turn），
  `selectDialogueTurns` 过滤口径不变；带 `agent_events` 的 turn 由
  `desktopAgentTurnMarkup()` 渲染为「用户气泡 + 折叠过程 + 答复气泡」。
  轮询重渲染时保留过程折叠组件与证据的展开状态（`agentDetailKey`）。
  异步返回必须匹配当前会话和最新请求代次，避免切换会话后的旧请求覆盖新历史。
- **事件委托**：`#chatLog` / `#chatApprovalsBody` / `#chatTaskCenterBody`
  统一走 `handleAgentSurfaceClick()`（审批 approve/reject/confirm-reject、
  skill 建议 accept/dismiss、后台任务确认卡、建议清单确认、任务详情打开）；
  拒绝就地更新卡片；批准按 approve 响应归类（`normalizeApproveResponse`）：
  新协议 `queued` → 卡片转「执行中…」并登记 `executingApprovalIds`，终态由
  `refreshChatApprovals()` 的 2.5s 轮询（pending + executing + 跟踪全量快照）
  落到卡片与 toast；旧协议同步 ok/result → 直接显示结果。服务端随后把
  `approval_result` 追加进 turn 回放数据，下一次轮询自动对齐。
- **建议清单执行（v1）**：确认一条建议 = 切到来源会话并发送一条结构化指令
  消息（动作 + 参数 JSON），soft_write 由 agent 当回合直接执行，hard_write
  自然触发审批卡；不在前端直接调写接口。

## 测试

`tests/test_desktop_web_issue_98_e2e.py` 用延迟返回的本地队列验证首屏操作保持禁用，返回后第一次点赞提交实际卡片 ID。另测空结果、已点赞和请求失败后重试。

`tests/js/desktop-chat-agent-core.test.mjs`（node:test，29 条）：SSE 分片/
CRLF/多行 data/坏帧容错、过程模型归约（thinking/tool_call/tool_result 配对、
approval_request → approval_result 结局、step_limit、error）、折叠组件 markup
（完成后默认折叠、live 展开、HTML 转义）、特殊工具卡（suggest_skill /
start_background_task）、会话/任务/审批/skill 列表 markup、异步审批协议
（`normalizeApproveResponse` queued/幂等终态/旧协议兜底、executing 卡无按钮、
`applyApprovalRecordToProcess` 中间态恢复与终态不降级）。

运行：`node --test tests/js/*.test.mjs`

`tests/js/chat-session-isolation.test.mjs` 同时验证桌面、移动和 popup 的真实切换函数：
新会话不继承输入、切回恢复各自草稿、清空/发送后的文字不复活。
[9 月 30 日完整复查](../testing/2026-09-30-chat-comprehensive-e2e.md)包含真实浏览器、
真实模型请求、后台任务失败与恢复，以及仍待优化的耗时问题。

### 网页工具和聊天笔记

当前 Agent 角色提供 search_web/read_webpage 时，继续用已有执行过程与 Markdown 链接
展示网页资料；共享渲染器也将正文中的裸 http(s) 来源转为可点击链接，跳过代码和已有
链接，保留 HTML 转义。口味伙伴/探寻师可定位、更正聊天笔记；delete_memory 走现有审批卡，
待批准不表示已删除，执行时原值冲突则失败并保留新笔记。本次无需额外页面入口。


### 自定义网站设置与登录接管

接管画面优先显示服务端 `suggested_login_origins`：明确安全验证页的 iframe 域也可通过
“允许此登录或验证页面”逐域确认。普通广告内嵌页不提示授权。刷新画面会重新读取当前
观察与授权选项；服务端返回空列表即移除旧按钮，旧后端仅在缺少该字段时兼容顶层跳转列表。

首次设置完成页介绍自定义网站并提供 `/web/?chat=1` 入口，桌面加载后直接进入聊一聊；
不把动态网站当作账号画像初始化来源，也不会在点击入口时自动保存来源。

桌面设置的「自定义网站」使用 `OpenBiliClawCustomSources.createManager()`；宿主传入
已有 `requestJsonStrict` 鉴权请求、后端 base URL 和进入聊一聊的回调。组件只调用
`/api/custom-sources`，不把来源编辑混入全局配置保存：名称、1–20 份占比和
5–10080 分钟间隔按站点 `PATCH`，启停也是独立补丁，归档为 `DELETE`。
失败保留输入与可重试按钮，保存成功但列表刷新失败时分别报告。

这些设置按钮是用户显式操作，直接调用来源 API；聊天中的
`prepare_discovery_source/trial_discovery_source` 是 `soft_write`，
`activate_discovery_source/manage_discovery_source` 则必须通过 `hard_write` 确认卡。
创建流程仍从聊一聊开始，不因设置页可以直接保存而绕过聊天启用审批。
确认卡使用服务端从草稿或来源生成的持久摘要，展示网站与将执行的配置；工具进度标签
复用共享聊天映射，刷新与回放不退化成只有草稿 ID 的说明。

组件以服务端报告的 Ego 状态为准。支持托管但尚未准备完成时显示「准备 Ego Lite」，
点击调用 `POST /api/custom-sources/executors/ego/prepare`；准备中只在页面及来源设置区域
可见时每 3 秒刷新状态，来源表单不重绘，未保存的编辑保留。`setup_state`、
`connection_state` 和 `detail` 决定完成或失败提示，不把接受请求当作已可采集。
托管环境通常在安装或部署时自动准备，此按钮供补救重试；已准备且空闲退出时显示
「已准备，按需启动」。外部宿主及不支持的平台按其真实能力提示，不替换网页执行器。

重新登录先向 `POST /api/custom-sources/{source_id}/login` 创建接管请求，然后打开
后端返回的 `/web/source-login.html?draft_id=…`。组件只接受同后端 origin 的接管页面，
不在设置或聊天中收集网站密码、Cookie；浏览器拦截新窗口时仍显示可点击链接。
用户在接管页继续后，回到设置刷新健康状态。该页面实现和执行环境契约见 [API](api.md)。

接管页同时适配桌面与窄屏：长登录 origin 按行换行，网站输入框选择器不撑宽页面。
`blocked_navigation_origins` 仅显示为逐项授权按钮；点击后才提交所选 `login_origin`。
手动填入前立即清空本页输入值，失败也不回填；继续试跑失败时重新打开接管窗口并保留
错误提示，避免画面永久停止刷新。试跑成功后停止截图轮询，新来源仍须返回聊天确认启用。

自定义网站以各自 `source_id` 加入候选池占比图例，使用数据库保存的 `target_share`；
旧版 Web 总额只对应兼容订阅，不用于二次分摊自定义网站。推荐与惊喜规范化保留
`source_id/source_name`，只替换可见来源名称，Web 内容类型、打开链接与收藏身份保持。
### 多语言（v0.3.230+）

设置 → 通用 → **默认语言（所有端共用）** 提供 `简体中文` / `繁體中文` / `English`。切换后会立即预览并随保存写入
`[general].language`；桌面页在 `applyConfig()` 时读取 `GET /api/config` 的规范化 `language`，
再调用 `/shared/i18n.js` 的 `OpenBiliClawI18n.setLocale()`。界面文案按渲染后的 DOM 文本精确
匹配 `/i18n/ui/<locale>.json` 翻译，模型输出、内容标题与用户输入不翻译；`#language` 选择器
自身标记 `data-i18n-skip`，避免把「简体中文」翻成「簡體中文」。英文 tab 文案更宽，设置页
tab 栏改为按内容宽度排布并允许横向滚动。完整契约见 [多语言模块](i18n.md)。

2026-11-08 真实页面复测补充：窄于 900px 的会话抽屉内提供「收起」按钮，关闭后焦点回到会话列表开关，避免抽屉遮住外部开关而无法关闭；不清空聊天输入。高度不超过 620px 时允许页面纵向滚动，聊天记录保留至少 160px，说明和示例可滚动查看。

托管 Ego 的 `setup_state=ready`、`installed=true`、`connection_state=offline` 表示已准备且空闲退出。共享来源管理组件显示「Ego Lite 已准备，按需启动」及后台自动启动说明，不再要求安装或手动开启；失败、未验证、外部宿主与不支持的平台仍分别显示实际状态。

首次设置 `/setup/` 的语言菜单在桌面和手机均可见，先选语言再填模型。语言写请求串行，
保存失败可见且可重试，配置预填不能覆盖用户刚选的语言。共享 i18n 运行时也监听动态提示属性，
并保证快速切换以最新选择为准；翻译目录下载失败后可重新请求。接口仍为 `PUT /api/config {language}`。
初始化仅在后端提供免费方案元数据且没有现存Key时推荐免费入口；已保存的兼容服务和未列入向导的渠道继续保留预填或提示，兼容旧配置。


### 免费方案完成状态与错误提示（2026-11-05）

| 已实现修复 | 行为 |
|---|---|
| 初始化完成页 | 按实际选择显示云端 BGE-M3 或本地 Ollama，避免云端模式声称本地模型已安装。 |
| 初始化写入阻断 | 保留服务端扁平 `detail` 文本，提示初始化进行中；发送草稿继续保留。 |

共享接口 `OpenBiliClawDialogueConfirmation.contextErrorCode/contextErrorMessage` 同时识别嵌套 `detail.code/message` 与写入守卫的 `error/detail`；没有改变请求或重试策略。完成页继续使用同一份 Sponsored 表单配置。

## B 站清单

「内容库 → B 站清单」是与本地收藏和稍后再看分开的来源面板。首次进入不请求 B 站；点击「读取 B 站收藏夹」，勾选后手动更新。与移动 Web 共用渲染和状态提示；页面离开后清除 DOM 中的快照。错误和不完整状态不显示为清单已清空。
