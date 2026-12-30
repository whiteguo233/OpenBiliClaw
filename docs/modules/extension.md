# 浏览器插件模块

## 弹窗启动与内容历史（待发布）

| 已实现功能 | 公开接口与行为 |
| --- | --- |
| 首次切换页签 | 弹窗启动时立即绑定按钮并应用初始页签。语言包异步加载，加载完成后保留用户选择。URL 的 `tab`、`section` 和 `library` 参数用法不变。 |

手动验证时先在 `extension/` 运行 `npm run build` 和 `npm run verify:assets`，重新加载解压后的扩展。打开弹窗后立即点击「内容库 → 历史记录」。检查语言切换完成后仍能看到历史，给已点击的推荐点赞，刷新后应显示「已点赞」且按钮不可重复点击。自动化场景使用测试数据库。

## 来源任务回执（待发布）

| 已实现功能 | 公开接口与行为 |
| --- | --- |
| 领取校验 | `mutate_unstaged_result()` 在同一写锁内复核领取状态。旧发现任务和普通任务分别标注 SQLite 行类型，领取令牌、时限和终态保护规则保持不变。 |

## 自建 OpenAI 兼容服务（#386）

| 已实现功能 | 公开接口与行为 |
| --- | --- |
| 自建模型设置 | 弹窗配置 `openai_compatible` 实例时允许留空密钥。手动验收时填写本地服务地址和模型，验证免密服务可用，再清空地址确认无法保存。 |

## 免费模型账户诊断（待发布）

| 已实现功能 | 公开接口与行为 |
| --- | --- |
| 初始化面板 | `describeInitStatusReason()`、`describeInitFailure()`、`describeInitStartError()` 和 `buildInitChecklist()` 优先显示对应服务的有效详情。旧后端缺少详情时仍使用本地文案，无新增权限。 |

手动验证时，在干净的 Chrome 配置中加载构建后的扩展，连接隔离后端，仅启用硅基流动聊天与 BGE-M3，关闭两项回退。选择公开 GitHub 数据源并点击开始初始化。共享账户拒绝请求时，聊天、向量和启动提示应分别显示后端给出的原因，不能提示填写本人的 Key。恢复后重新检测，成功项不再显示旧提示。

## B 站任务回调与费用账本（待发布）

任务领取 ID 是 opaque 字符串，包含 lease 时也原样传递，旧扩展无新增字段或权限要求。迟到的结果不得清理更新任务的 tab。费用状态 `unavailable` 显示账本故障而非零花费，保留原模式语义。

## 2026 全面审计稳定性、跨端与契约修复（待发布）

| 修复域 | 关键行为与约束 |
|---|---|
| Native-Save 与消息通道 | 统一 `postXhsNativeSaveResult` / `postDyNativeSaveResult` / `postTiktokNativeSaveResult`（及 X / Reddit 回调）为 `(result, signal?, transport?)` 并校验 `response.ok`、透传 `AbortSignal` 与对齐 2 参接口；`native-save/runtime.ts` 改为同步 `onMessage` 监听器，满足 Chrome MV3 与 Firefox/Safari 通道契约；`native-save-task-runner.ts` 延迟释放跨源互斥锁直至执行与重载校验全部结束。 |
| 真实浏览器 SPA 路由与 MAIN-World Tap | `content/kernel.ts` 接入 `window.navigation` `navigate` 事件并配合 `service-worker.ts` 顶层 `tabs.onUpdated` 推送 `OBC_TAB_URL_CHANGED`，驱动 `handleUrlChange` 及时 flush `dwellTracker` 与重绑 `<video>`；`main/dy-fetch-tap.ts` 使用 `originalFetch.call(target, ...)` 修复严格模式 `Illegal invocation`、改为异步克隆不阻塞原站 `fetch`、避免主动采集自拦截、支持 XHR `responseType === "json"` 并校验 `scope` 白名单；`main/x-graphql-tap.ts` 校验 HTTP 2xx 与 GraphQL `errors`；`main/bgm-identity-bridge.ts` 与 `main/xhs-state-bridge.ts` 补齐 replay 握手；`content/xiaohongshu.ts` 循环排空全部 `xsec_token` 批次。 |
| MV3 调度器与后台保活 | 12 平台调度器统一复用 `dispatcher-mutex.ts`（36m 租约）并采用 `pollInFlight` + 先抢锁再 `GET /next-task`；新增 `background/alarms.ts` 幂等创建周期 Alarm；`service-worker.ts` 顶层同步注册 `cookies.onChanged` 与 `tabs.onUpdated`、按平台隔离启动恢复链、WS `onclose` 比对实例引用并在鉴权失败时强制刷新会话、4xx 毒丸批次清出 `INFLIGHT_KEY`；`cookie-sync.ts` 全平台采用前导点安全域名匹配与 Safari 多 Store 探测；修复 `linuxdo` 有界恢复等待与 `finally` 哨兵清理、`v2ex` 恢复屏障、`instagram` `createTaskTab` 与 `TASK_TAB_MARKERS`、`xhs`/`dy` 空值防护及 `auth.ts` 5xx 会话保护。 |
| Safari 完整性与构建门禁 | `manifest.safari.json` 与 `safari-page-injector.ts` 补齐 Instagram 注册；`build.mjs` 清理 `popup/shared` 后拷贝，且仅向扩展上下文（`background/`、`content/`、`popup/safari-compat.js`）注入 `safariCompatBanner` 而不再污染宿主 `main/*.js`；`verify-build-assets.mjs` 新增三端 manifest 平台一致性与 `popup.html` 静态引用校验；`tests/audit26-extension-fixes.test.ts` 新增静态守护禁止 `onMessage.addListener(async ...)`、未绑定 `originalFetch(` 与内联互斥锁。 |
| Popup 契约与安全 | `popup-api.js` 透传 `reset_cognition`、`streamChatTurn` 鉴权并处理 `event: error`/提前 EOF、`normalizeSavedItemInput` 提供非空平台默认 `content_type`；`popup-helpers.js` `buildContentUrl` 强制 `http(s):` 白名单；`popup.js` 离线画像编辑补 `finally` 恢复控件并对任务摘要 `task_status` 防御转义；`popup-saved-sync.js` 4xx 停止轮询不伪造 `syncing`；`popup-stream.js` `connect()` 并发保护与全量异常兜底；`popup-device-auth.js` 共享刷新解耦单调用方 `signal` 并监听 `storage.onChanged`。 |

## B 站网页推荐入口（待发布）

| 已实现功能 | 行为 |
| --- | --- |
| 浏览器本地设置 | 扩展「设置 → 通用 → 在 B 站网页显示 OpenBiliClaw 推荐入口」默认关闭，切换立即保存，不依赖后端在线。 |
| 进入现有推荐页 | 开启后，`https://www.bilibili.com/` （包括 `/zh-Hans` 首页）和普通 `/video/BV…` / `/video/av…` 页面左下角显示一个带品牌名的独立按钮。地址栏导航、刷新和支持 Navigation API 的站内换页都会反映此状态；任务页、其它页面、内嵌框架、全屏不显示。仅真实鼠标或键盘操作可打开新标签页，复用已配置后端的 `/web/`。 |

桥接只接收内部 `OPEN_BILI_PAGE_ENTRY` 消息。后台核对扩展、顶层页、已开启设置、页地址和任务状态，并自行解析既有后端设置；页面不提供目标 URL，不获取本地地址、凭据或推荐内容。点击不记为 B 站行为，不替换原有推荐、不影响侧栏/弹窗，不新增扩展权限、后端 API 或 TOML 配置。

Safari 也可以从「Safari 设置 → 扩展 → OpenBiliClaw → 设置」直接打开这个本地开关，不依赖工具栏弹窗或后端。

手动验证：用独立浏览器配置安装候选扩展；确认默认无按钮，在「设置 → 通用」开启后检查首页和视频页，点击应新开正确端口的 Web；搜索页、空间页和任务标签不显示；在扩展关闭选项后，已开的 B 站标签不再显示入口。若后端没启动，仍按浏览器原有方式显示连接失败。


知乎、Reddit 先预占共享浏览器执行槽，再领取任务；锁竞争会有限退避重查，执行中的新唤醒会合并补查。带 claim token 的只读终态结果在浏览器会话存储中短期保留，可在 MV3 service worker 重启后重放，直到 ACK、明确拒绝或到期；不通过这条路径重试收藏写入。知乎、Reddit、XHS 使用同一个共享锁。

## 蓝鱼实验室（待发布）

| 已实现功能 | 接口与行为 |
|---|---|
| 预览与运行 | `/api/fish/run` 将只读预览和已保存配置下的确认发送分开；刷新状态保留草稿和运行结果，提示异常账本与未确认投递。 |

详见[蓝鱼实验室](fish.md)。

聊天弹窗在后端断连时显示离线说明和重连入口，发送按钮随实际连接及会话发送状态启用。引用显示目标站点，研究工具步骤会展示实际取得的材料类型。

## 研究资料与过程（PR #150）

| 已实现功能 | 公开接口与行为 |
| --- | --- |
| 搜索失败分类 | `executeZhihuTask` / `executeRedditTask` 搜索只回传分类和有限调试字段，区分登录、验证、403 限制、429 限流、超时和损坏响应。合法空列表才属于空批次。后端分开限制领取与执行时间。 |
| 查看已读片段 | `researchProgress(steps)` 汇总同一 URL 的实际阅读记录。点击展开可核对原文、时间点、语言、出处与缺口，每个来源最多显示八个不同片段。单链接请求带 `caption_track` 时显示整轨条数和全文，可保存含原链接的 TXT。每条起止有效时另可存 SRT。区分完整字幕、整集转写与片段。旧回合只保存已有片段。桌面、移动网页和扩展使用同一渲染器，内容按纯文本转义。 |
| 渠道明细 | `OpenBiliClawAgentChat.researchProgress(steps)` 按搜索结果的 `summary` 汇总不同来源，分列展示可用范围和访问限制。窄屏自动换列。原文清单仍按实际读取去重。旧记录缺少摘要时沿用成功检索次数。 |
| 资料摘要 | `OpenBiliClawAgentChat.researchProgress(steps)` 从工具事件重建来源数、已读原文、仅概要和失败次数。多段阅读按 URL 和本地或在线身份去重。 |
| 资料链接 | 展开后显示来源域名、材料类型和标题。只为可解析的 HTTP(S) 地址生成链接，保留逐步过程供复核。历史回放沿用同一逻辑，无需新增接口或迁移历史会话。 |

## 初始化画像完整性（2026-11-11，待发布）

| 已实现功能 | 公共接口与行为 |
| --- | --- |
| 内容侧初步画像 | 仍读取 `GET /api/profile-summary`，和 Web / CLI 一样展示后端保存的推测层及「待确认」标记。 |
| MBTI 空态说明 | 缺少类型时说明观看/收藏无法可靠判断，建议在聊一聊中补充自述或测试结果。 |

手动验证：更新后端和插件，在隔离数据目录分别选择两个免费模型初始化；打开「个人画像」，检查核心特质、需求、价值偏好、驱动力、认知风格和当前内容关注；确认未知 MBTI 显示完整说明，并检查用户已有编辑仍有效。无扩展权限、构建依赖或 API 变更。自动检查与真实请求限制见[验收记录](../testing/2026-11-11-profile-completeness.md)。

合入收尾（2026-11-12）：同步两条既有 `getPopupState` 测试组的三个空态文案预期，已初始化 / 已有库存时继续显示后台补货说明。运行时逻辑沿用现状；同时保留 main 的设置状态行布局回归。

## 初始化平台选项（v0.3.236，v0.3.237 已继承）

| 已实现功能 | 行为 |
| --- | --- |
| 额外账号信息按需展开 | 插件初始化只在勾选 Bangumi / GitHub 时展示该平台的用户名、令牌与说明；取消勾选收起，再次勾选保留输入。 |

公开接口：`POST /api/init` 请求不变，未勾选来源不提交 `source_options`，不清除已保存账号。

向量连接测试等待 190 秒，覆盖后端 180 秒预算内的限流恢复。独立插件发版使用 `extension-v*`，只在版本号与后端相同时更新聚合下载页。[插件发行](https://github.com/whiteguo233/OpenBiliClaw/releases/tag/extension-v0.3.236)

本版以主干 `8b760446` 为基线，插件类型检查、1,900 项 Node 测试和 28 项发布检查通过。公开 Chrome / Firefox ZIP 的 194 / 80 个文件分别与本地构建一致。2026-11-09 提审时，Chrome Web Store 已受理 `0.3.236` 并标为 `PENDING_REVIEW`，Firefox AMO 已受理 listed `0.3.236` 并标为 `unreviewed`。[Chrome 回执](https://github.com/whiteguo233/OpenBiliClaw/actions/runs/42521629175) · [Firefox 回执](https://github.com/whiteguo233/OpenBiliClaw/actions/runs/42521629101)

发布工作流收尾（2026-11-11，待下次发版）：创建或更新插件组件发行页时显式传 `--latest=false`，Latest 继续由 `openbiliclaw-v*` 聚合发行管理。独立插件版本与 `pyproject.toml` 的后端版本不同时，跳过聚合同步；相同时继续执行原聚合脚本。[合并与清理记录](../testing/2026-11-11-release-branch-cleanup.md)。

Safari发行环境（2026-11-06）：`release-extension.yml` 使用macOS15 runner。macOS14曾在调度阶段返回不支持的配置，未执行编译；可使用 `workflow_dispatch.release_tag` 指向已有版本标签，从修复后的工作流补齐资产，不移动已有标签或改动插件功能。最终构建/公证结果以对应发行工作流为准。

小红书元信息修复（2026-11-06）：搜索响应仅转交当前 note_card 的公开正文与标签名；`POST /api/sources/xhs/observed-urls` 将有界正文同时保存为 body_text、标签保存为 tags，使评估不再只收到标题/短简介。缺失内容不猜测；[验收范围](../testing/2026-11-06-security-metadata.md)。


## 远程访问设置引导（2026-11-06）

| 已实现能力 | 契约 |
| --- | --- |
| 未启用密码时 | 远程私有 API 被拒，页面提示先在后端电脑设置密码；本机默认仍免登录。 |
| 状态入口 | `GET /api/auth/status` 的 `setup_required` 显示设置引导；开启后 Web 使用密码登录，扩展使用设备密钥配对。 |

公开接口与错误码见 [API Auth](api-auth.md)。关闭开关的说明改为仅允许本机访问，不能继续显示局域网免密。


## 硅基流动固定实例（2026-11-07，待随应用发布）

| 已实现能力 | 行为 |
| --- | --- |
| 普通 LLM 实例 | Qwen3-8B 与 Qwen3.5-4B 各是一个固定实例，与自有渠道共用实例列表、默认链和模块链；卡片标注只读，只有测试入口，不能编辑、删除、停用或复制。 |
| 独立 Embedding | 在原 Embedding Provider 下拉选择硅基流动 BGE-M3（1024维）或本地 Ollama；与聊天实例独立，不覆盖另一份隐藏配置。 |
| 初始化与切换 | 初始化保存普通实例和向量配置；PC / 插件可把另一免费实例加入备用链，手机可选择主实例，完整链编辑通过 PC 设置。选择免费服务不隐式添加付费备用。 |
| 安装、探测与通知 | 内置实例测试自动准备签名组件，普通实例探测只测该实例，Embedding 单独探测。凭据通知按实际启用能力保留，状态刷新保留恢复按钮和未保存草稿。 |

公开接口：内置实例的 `read_only=true` 由后端计算；`PUT /api/config` 拒绝其任意字段修改及新建副本，整体替换实例列表时保留被省略的内置项；仅改变调用链可生效。`GET/PUT /api/config` 使用 `llm.instances`、`default_chain`、`routes` 与 `embedding`；`POST /api/config/probe-service` 使用 `kind=llm_instance`（带 `instance_id`）或 `kind=embedding`；模型发现返回获批的两个 ID。组件就绪和凭据通知仍通过兼容的 `llm.sponsored` 元信息输出，组件安装沿用 `POST /api/config/sponsored/prepare`，不向页面暴露共享 Key、路径或任意运行命令。

共享前端 `syncInstance()` / `syncEmbedding()` 只控制普通字段；`renderNotice()` / `updateStatus()` 渲染无凭据通知。原 `mount()` 独立方案表单已移除。已有免费开关配置在后端迁移为实例和链。免费实例仅启用文本 / JSON / 工具能力，BGE 不支持图片向量；图片能力是可选能力，不影响初始化。

## 手机扫码入口（2026-10-26）

| 已实现能力 | 行为 |
| --- | --- |
| 局域网 / Tailscale / 公网 | 顶部「手机版」在每次打开时读取轻量 `GET /api/qr-info`，可切换网络；公网地址可从当前 HTTPS endpoint 保留或在浮层输入。 |
| 浏览器与原生 App | 同一 HTTP(S) 二维码可打开 Mobile Web，也可由新版 App「扫码连接」导入；应用内节点携带连接方式，系统节点保留直接连接。 |

公开 helper `OBCMobileConnection.connectionChoices()` / `createPanel()` 来自 `web/shared/mobile-connection.js`，构建时复制到插件 `popup/shared/`，由 popup 和 side panel 共用。无新插件权限或远程脚本。获取 Tailscale 地址用于手机扫码，不改变插件自身远程 HTTP endpoint 的权限限制。无可用地址时不画回环二维码，复制 / 打开按钮禁用。详见[手机扫码连接](../mobile-connection.md)。

## 小鱼设置请求（2026-10-23）

实际 MV3 验收发现小鱼面板把 `/api` 重复拼进 URL。面板现在统一向 `requestJson` 传 `/fish/*` 相对路径，由公共 helper 添加一次 `/api`；配置、状态、账号保存/清除、扫码生成/轮询与运行入口共用此约定。新增公共 helper 与面板事件组合回归，覆盖 HTTP 方法与最终路径。后端公开 API 不变。

## 设置页状态行高度修复（2026-11-11）

设置页的 `.settings-probe-status` 不再把 `flex: 1 1 180px` 作为基础样式：基础状态行按内容高度渲染，只有横向 `.settings-probe-row` 内的状态行继续占满剩余宽度。修复前「模型」tab 默认链下方和「通用」tab 的 Tailnet / 保存同步 / 重新初始化状态下方各出现 180px 空白段；修复后模型 panel 2628→2448px、通用 2718→2228px。真实后端与真实数据下的 Chrome 400×700 七个 tab 验收、窄屏换行和静态回归见[验收记录](../testing/2026-11-11-extension-settings-layout.md)。


逐 tab 审计（2026-11-11）同时修正两处窄屏问题：调度 tab 的「自动更新后端」开关 / 间隔归入「版本与更新」区，不再夹在猜测兴趣字段中间；模型卡片在 ≤380px 下允许标题完整显示，「内置 · 只读」徽标保持单行。400×700 与 360×700 七个 tab 均无横向溢出，回归 64 passed。


深度交互审计（2026-11-12）：≤380px 时默认调用链的操作按钮移到第二行，chain 文案不再被三个按钮挤断；新建实例弹窗改为表单内部滚动、底部操作固定；展开来源卡和全部 details 后无溢出。320 / 360 / 400px 复测，回归 66 passed。

## 弹窗设置布局（2026-10-23）

设置分类改为随弹窗宽度采用四列（极窄屏三列）换行，七个分类不再套用六列固定网格或窄屏 92px 最小列宽。320–600px 的真实 Chromium 布局回归检查所有分类可见、可点击；不改变设置字段与保存 API。验收详见 [布局与封面延迟报告](../verification/2026-10-23-popup-cover-latency.md)。

Popup 的 LLM 实例、默认链与模块选择支持 `api_route`（API Route），新实例预填 `gpt-5.5` 与 `https://global.api-route.com/v1`；API Key 经后端配置接口保存，模型发现与探测复用既有入口。

Popup 的 LLM 实例、默认链与模块选择支持 `cheaperinference`（Cheaper Inference），新实例预填 `gpt-5.4-mini` 与 `https://api.cheaperinference.com/v1`；API Key 经后端配置接口保存，模型发现与探测复用既有入口。

Popup 的 LLM 实例、默认链与模块选择同样支持 `opencode_go`（OpenCode Go），新实例预填 `kimi-k3` 与 `https://opencode.ai/inference/go/openai/v1`；`x-opencode-session` 头由后端适配器生成，插件侧无额外配置项。模型发现对该类型不可用，界面按后端 `ok=false` 提示去 OpenCode 控制台取模型 ID。

## 完整候选评估器选项

与 Web 统一用一句话说明 Jev 仅替换候选内容评估、聊天和画像等仍沿用原有 LLM 配置。
连接开关直接注明“不切换评估器”，长篇模式与协议说明按需展开；保持数据发送、测试费用与失败状态可见。
此为文案 / 折叠展示调整，不改变配置接口、默认 provider、评估路由或 CLI 行为。
当前提交的实际 MV3 真实请求复验通过配置探测、保存、24K 容量候选评估及 Token 不落浏览器存储；同轮移动 Web 探测有协议校验失败，不能概括为三端全部通过，见[本轮记录](../verification/2026-11-07-jev-settings-copy.md#当前提交真实请求复验部分通过保留失败)。

高级设置的候选评分下拉新增 canonical `jev`：纯文本完整评估、受控主题 / IP，未知
不偷偷交给 LLM。插件与桌面显示 provider readiness 和多模态不兼容提示，后端验证
缺少凭据或冲突配置；不把 Jev 塞进聊天模型列表。移动 Web 设置与 CLI 使用同一配置。

Jev 连接配置区与 Web 共用 `web/shared/jev-settings.js/.css`，构建时按现有机制复制到
`popup/shared/`：服务开关、Base URL / 完整原生 URL、密码 Token、固定模型、双 token 上限、候选合批数、
超时/重试。`collectForm()` 合并公共表单的严格部分更新到 `decision.providers.jev`，
后端原子校验/持久化/排队应用，可同次切换完整评估器。空 Token 保留，清除需明确勾选，
更换 URL 必须重填，保存后输入框清空，缓存配置只有安全状态不含 Token。没有新 host permission
或后台直连 Jev：请求仍从后端发出。Chrome API stub 的 Chromium 测试不是实际 MV3 安装验收。
共用表单现提供“测试连接与评估”：经 `POST /api/config/probe-service` 测试当前草稿，
仅一次 native HTTP 尝试、1 条合成内容完整 8 题。提示少量费用，不自动保存；测试期间禁用按钮，
编辑配置使旧结果失效。实际 MV3 安装验收与手机实机范围见[复验记录](../verification/2026-11-06-jev-all-surfaces-real-e2e.md)。
Base 模式允许任何兼容原生协议的可信网关，自动补 `/v1/systemone`（已有 `/v1` 不重复）；
完整模式保留自定义路径。后端返回 `base_url_supported` 才开放 Base 编辑；其它凭据、安全
和模型容量规则不变。桌面 Web 与移动 Web 使用同一表单，不单独维护服务商白名单。

> popup 的 LLM 总并发 placeholder/读取/保存 fallback 同步为 4；候选评估并发可设 `1..3`（默认 3、每批 30 条、最多 90 条 raw 在途），后台容量仍由后端派生。DeepSeek Reasoning 在插件与桌面 Web 都以 `medium` 为默认选项，空值明确显示为「关闭」并原样保存。

## 模块范围

| 能力 | 公开接口与行为 |
| --- | --- |
| 聊天来源引导 | 输入行上方「添加来源 · 说明与示例」是可展开的 32px 单行折叠条，展开后含网站／RSS 示例、试跑确认、来源管理与异常历史位置。纯 HTML 折叠说明，无新增 API，不修改草稿或自动发送；说明区有高度上限并可滚动 |
| 对话紧凑布局 | 对话 tab 把发送按钮并入输入行、隐藏可见输入标签（保留读屏名称），并收紧来源说明，活动页脚在对话 tab 隐藏（推荐/内容库/画像仍保留）；品牌头压成约 40px 的单行工具条（logo + 连接状态 + 图标，隐藏标题/副标题），主 tab 收到 38px；对话/会话/任务、角色/风格与待聊确认整组收进默认收起的 36px 摘要条「对话 · 口味伙伴 · 自然朋友 · 待聊 99+」，点开才展开原三行控件，切换会话/任务时隐藏仅对话控件。400×700 视口下聊天记录可视高度从约 41px 提升到约 373px；来源、待聊、任务、角色、发送与历史入口保留，活动页脚仅在非对话 tab 显示；不新增 API 或配置 |
| 来源异常历史 | 设置 → 日志的异常报警复用 `GET /api/diagnostics/alerts` 与 `diagnostics.alert`。显示来源名称、失败分类和“已恢复”记录；暂时读不到持久历史时保留当前列表并提示。普通失败来源卡展示安全摘要，登录按钮仅适用于人工处理问题 |

`extension/` 是浏览器插件子项目（Chrome / Edge / Brave 主构建，Firefox 与 Safari 独立构建），负责：

- 在 B 站 / 小红书 / 抖音 / YouTube / X / 知乎 / Reddit / Linux.do / V2EX 等支持站点采集行为事件或执行来源任务（平台无关内核 + 平台适配器）
- 通过 background service worker 缓冲并上报到本地后端
- 在 side panel 中展示连接状态、推荐结果、画像和聊天入口

### 推荐导演三模式接线

side panel 的推荐页支持后端 `jev_recurrent`、`agent_jev`、`agent_only` 三种
编排策略；模式配置仍由后端 TOML / CLI 管理，不增加另一套插件侧模式开关。
`popup-api.js`、`popup-helpers.js` 和 `popup.js` 接入
`src/openbiliclaw/web/shared/director-client.js`，构建时通过已有 shared 资源
复制流程分发，与桌面 / 移动 Web 共用协议实现。

普通 GET 只恢复已提交卡片；后端标记需要首屏、面板实际可见且没有旧卡片时才
显式提交 NEXT。追加推荐为 NEXT，换一批为 STAY；首次没有批次的 STAY 仅在
收到明确 `stay_without_batch` 后转换一次 NEXT。生成 ID 在本地持久化，失败
重试复用，不因网络超时额外消费一屏；加载时禁用操作，错误保留已有卡片。

卡片归一化保留 `batch_ref`、`stream_ref`、canonical `item_key` 和精确推荐行
`id`。只有 IntersectionObserver 确认卡片真实进入视口、面板不在后台时才
发送可见 ACK；预取、返回数据、屏外和后台卡片不算曝光。ACK 保持稳定 ID，
最多重试两次，重挂载不重复记账。点赞、点踩、评论和点击都附带原始批次归因。
旧后端和导演 off 继续使用原协议，不添加空的批次字段。

完整接口与桌面 / 移动验证见
[推荐导演批次协议](desktop-web.md#推荐导演批次协议桌面--移动-web)。共享行为
由 `tests/js/director-client.test.mjs` 覆盖；插件还需运行既有 popup API、
归一化测试、`npm run typecheck` 与 `npm run build:bundle`。

### 配置页 HTML 结构约束

插件与桌面 Web 的设置面板都依赖浏览器原生 HTML 解析后再由脚本切换 `hidden` 状态。桌面 Web 平台源列表中的每个来源卡（尤其 Linux.do / V2EX）必须保持同级 `<article>` 节点，并在来源列表结束前闭合；来源卡不能包住后续的来源总览或其它 `data-settings-panel`。修改来源卡片时同步运行 `tests/test_desktop_web_linuxdo_settings.py`，防止标签嵌套导致配置页只剩 tab 栏。

当前里程碑进度：

| 子模块 | 状态 | 说明 |
|------|------|------|
| 抖音热榜种子与等待预算 | ✅ | 有热词时复用原生搜索采集；仅无词兼容分支在未成功点击时使用 board seed、跳过首页 DOM，并按实际经过时间结束 route wait。流式解析修复后，本机真实双词任务返回 12 条并 completed；失败仍保留 partial 和诊断。 |
| TikTok / Instagram 默认站点权限 | ✅ | Chrome、Firefox、Safari 清单默认声明 `*://*.tiktok.com/*` 与 `https://*.instagram.com/*`；保存 Instagram 设置不再请求/撤销站点权限。来源启用与账号登录仍独立控制；此项不提升各浏览器的来源功能验收结论。 |
| Instagram 有界采集与竞争恢复 | ✅ | 非空 Likes 连续 3 次无新增返回 `progress_stalled` partial；限速等待后才启动 20 秒请求超时，bootstrap idle 根据间隔有界调整为 90–185 秒，12 分钟绝对期限不变。跨源锁竞争另建 30 秒 durable alarm，领取前仍须持锁与站点权限。 |
| 聊一聊会话隔离与流结束校验 | ✅ | popup / 移动 Web 仅在 `done` 后确认流完成；迟到历史与消息按会话隔离，恢复沿用原 turn 的角色；popup 网络断连保持 agent 轮询，仅明确 503 降级旧聊天 |
| 审批拒绝输入保留 | ✅ | popup / 移动 Web / 桌面共用审批草稿保留助手，周期刷新和流式重绘保留已展开拒绝表单、原因与焦点，终态更新立即移除操作；原因只读取对应 input，避免同名说明元素遮蔽 |
| 移动/插件聊天风格 | ✅ | 六种独立于角色的风格模板，含说明与回复示例；通过会话 PATCH 保存，详情轮询恢复跨设备选择；保存等待/失败、切会话与旧 GET/PATCH 竞态有独立处理 |
| 移动/插件会话草稿隔离 | ✅ | 未发送输入按会话保存在本页面内存；切到新会话输入为空，切回恢复自己的草稿，发送/清空后不复活旧文字；不跨刷新、设备或客户端同步 |
| 聊天连接恢复与会话编辑保护 | ✅ | popup 在对话页从离线恢复可达时重取角色、风格与会话目录，避免启动过早导致空列表/错误默认标签；移动端抽屉重绘按会话保留未保存名称、焦点和选区，改名切到另一会话不串草稿 |
| 移动聊天即时反馈与键盘布局 | ✅ | 发送立即显示用户气泡和等待态，完成即显示回复而不等待历史刷新；重绘保留输入节点、选区和多行高度，完成回复不打断阅读旧消息；键盘可视区收缩时折叠外层导航，保留对话、输入和待审批入口；320px 窄屏顶部连接状态保持单行 |
| 统一品牌图标 | ✅ | Chrome / Edge / Brave / Firefox manifest 使用 16 / 32 / 48 / 128px 精确尺寸图标，side panel 顶部品牌标记、普通透明 PWA 图标、专用不透明 `maskable` / Apple 主屏幕图标、32px 根 favicon、首次设置页、桌面 Web、移动 Web 和 GitHub Pages 官网统一从 `assets/brand/openbiliclaw-icon.png` 派生。源图的半透明边缘已去除旧白底消光色；扩展图标、favicon 与 maskable 图标使用满幅品牌粉底，页面头图容器也用品牌粉承接透明圆角。旧字母 `B`、CSS 圆环和官网重复的内联 SVG favicon 已移除；社交分享图、Chrome Web Store 素材与 README / 官网截图通过 `build_social_preview_assets.py`、`capture_chrome_webstore_ui.py --refresh-docs` 和既有构建脚本确定性重建。 |
| 8.1 行为采集 | ✅ | `content/kernel.ts` + `shared/platforms/*` + `service-worker.ts` 已接通统一事件链；B 站 / 小红书 / 抖音 / YouTube / X / 知乎 / Linux.do / V2EX 都通过 `PlatformAdapter` 产出同一 `BehaviorEvent` 形态，平台差异只保留在 selector、内容 ID 和 action 识别中；Reddit 插件任务接入 saved/upvoted/subscribed 初始化与 discovery fallback，Linux.do 另有只读同源任务，V2EX 普通页面采集被动阅读行为、任务页由独立 dispatcher 执行四个只读 bootstrap scope；click 监听在 capture 阶段执行，scroll 同时覆盖页面和内部滚动容器 |
| 8.2 后端 API | ✅ | Python 侧 `/api/events`、`/api/health`、`/api/recommendations` 已可联调；`/api/events` 在 soul 画像明确未初始化时只返回 `not_initialized` 拒收结果，不写 memory，首轮画像信号由 guided init 的来源任务拉取 |
| 初始化拒绝原因 | ✅ | popup 的首次 / 重新初始化通过 `describeInitStartError` 优先展示后端 `detail`；只接受非空字符串并截到 2000 字符，以纯文本呈现。无详情的 `no_profile_signal_sources` 使用平台中性提示，不把 Instagram / Linux.do / 微博误说成 Bangumi；账号准入仍由后端决定。 |
| 8.3 Side Panel | ✅ | 已切到 side panel 主入口，继续复用 `popup/` 页面承载推荐 / 内容库 / 画像 / 对话四个一级 tab；内容库内用「稍后再看 / 收藏 / 历史记录」三个语义子 tab，兼容旧 `?tab=watchLater|favorites|history` 入口。历史按点开、出现未点和最近移除三组分页读取 30 天本地事实，使用 opaque cursor 续页；同一内容的多个移除 context 同卡显示，收藏和稍后再看可独立恢复，封面 lazy + low-priority 走既有代理缓存。历史读取有 12 秒截止时间；续页失败保留已有卡片并显示可访问的重试提示，坏封面显示 SVG fallback。顶部功能区提供「手机版」入口（v0.3.154 起为手机图形 + 「手机版」文字标签，与相邻图标同款白底样式），按当前插件后端地址和 HTTP/HTTPS scheme 生成 `/m/` 扫码链接；460px 以下窄宽度会把 Web、二维码、消息、设置按钮换到品牌区下一行靠右排列，避免和标题 / 状态徽标重叠；如果当前后端地址仍是 `127.0.0.1` / `localhost`，会以同一 scheme 调用轻量端点 `GET /api/qr-info`（不触发 embedding readiness probe）并读取响应中的 `lan_ip` 字段，用局域网 IP 生成二维码，提示为 info 状态；后端优先返回 RFC1918 IPv4 并排除 `198.18.x.x` 等 VPN/TUN 地址，没有可用 IPv4 时回退 ULA / global IPv6，二维码生成器会把 IPv6 literal 包进 `[]`；移动 Web 推荐页首屏先渲染 `/api/recommendations`，再异步补 runtime status / activity / delight，慢请求不会让页面无限停在 loading；聊天改走后端 durable turn，Chrome 丢弃或切 tab 后可恢复；惊喜推荐、兴趣猜测和避雷探针的内联聊天也会按 `scope=delight/probe/avoidance_probe` 恢复 pending/completed/failed turn；主聊天与移动/桌面 Web 共用 `session=popup&scope=chat`，聊天 Tab 可见且在线时约每 2.5 秒增量刷新历史，内容未变化不重绘，阅读旧消息时保留滚动位置；底部「最近发生的事」活动栏在推荐 / 内容库 / 画像 tab 可见，对话 tab 隐藏，聊天记录区在剩余空间内独立滚动，输入框固定在聊天区底部且会轮播想法、口味、自我描述、近期状态等多场景提示语 |
| Durable 对话失败展示 | ✅ | side panel 的主聊天在 `turn.status === "failed"` 时优先渲染后端持久化的安全 `turn.error`，不把历史遗留 `turn.reply` 误当成功；惊喜/探针内联 turn 只有 `completed` 才显示成功并移除已处理探针，`failed` 显示 `turn.error`、恢复 handled/按钮状态并保留卡片供重试。 |
| Issue #147 聊聊口味 Markdown 渲染 | ✅ | 主聊天、惊喜推荐和兴趣/避雷探针内嵌聊天复用 `web/shared/dialogue-confirmation.js` 的安全 Markdown renderer；popup、桌面 Web、移动 Web 的 AI 回复支持加粗、斜体、标题、列表、代码块、引用和 `http(s)` 链接，原始 HTML / `javascript:` 等不安全内容不会进入 DOM，用户消息仍按纯文本展示。 |
| Issue #184 AI 文案换行保留 | ✅ | 除聊天 Markdown 外，推荐理由、惊喜理由、探针理由等 AI 生成文案在三端统一保留换行（`white-space: pre-wrap`），不再把多行输出显示成一整段。 |
| 对话确认入口（Wave C/D + 单队列 cutover） | ✅ | popup、移动 Web 与桌面 Web 共用 `web/shared/dialogue-confirmation.js` 渲染 `hypothesis` 卡片、纯提问气泡和普通文字 turn：卡片提供「准 / 不准 / 聊聊 / 稍后」四动作、可展开依据与原地结算态；纯数字、UUID、事件 / note 前缀、BVID 或裸哈希等只有机器 ID 的依据会整项过滤，过滤后为空则不渲染「依据」区。桌面「待聊确认」与插件保持同一套紧凑视觉：柔和品牌色折叠条、数字徽标、轻量箭头和单列小卡片，不再额外加入说明文案或桌面仪表盘式重容器；猜测卡片仍按标题、依据、结算状态、主次动作分层，430px 以下动作改两列，深浅主题、可见 focus 与 reduced-motion 继续沿用全局设计令牌。action 先乐观更新；同步 `200` 直接采用服务端状态，`already_settled`（包括相反 verdict）覆盖本地乐观结果。收到 `202 processing` 才复用各端既有 `fetchChatTurn` 按 `1s/2s/5s`（随后 5s）读取 durable turn，30 秒总截止；终态立即停，连续读取失败、截止或页面 abort 只把本地卡片标为 `retryable_error`，允许刷新/重试，不伪造 durable 失败。三端各自持有 action AbortController，页面卸载会终止轮询。popup 与移动 Web 的「待聊确认」列表调用 `GET /api/chat/pending-confirmations`，主动打开用 `session="popup"`；桌面端镜像相同语义并用 `session="popup"`，侧栏「聊聊口味」显示待聊计数。三端对话记录和待聊列表都使用有界独立滚动，重绘保留读者位置与已展开依据；聊天可见且在线时约每 2.5 秒增量刷新历史，快照未变化不重绘；移动端动作保持两列 44px 触控目标。待聊数字只在三端对话入口显示；service worker 不请求 `?count_only=1`，也不把待聊数写入工具栏，工具栏角标只表达后端不可达或未初始化。三端的画像/认知更新区均只读，主动确认只存在于 durable 对话卡片。后端 deprecated legacy 端点继续保留，新客户端不调用。 |
| 自定义网站来源（三端） | ✅ | popup 与移动 Web 设置复用 `shared/custom-sources.js/.css`，独立保存来源名称/占比/发现间隔、启停、归档、运行记录和登录接管。网站份额与内置平台平级；推荐与惊喜卡保留 `source_id/source_name` 并显示网站名称 |
| 峰谷策略（issue #353 后续） | ✅ | 插件设置「调度」区新增峰谷策略（关闭 / 谷时才跑 / 优先谷时）、峰值补货水位、手动峰谷窗口与窗口时区偏移，存入对应 `scheduler.*` 字段；手动窗口优先；未填手动窗口时才用后端价格目录窗口，目录覆盖不到的中转可用手动窗口兜底 |
| 每日 LLM 花费上限（issue #353） | ✅ | 插件设置「调度」区新增每日花费上限输入与超限模式下拉（暂停后台 / 仅提醒 / 全部停止），存入 `scheduler.daily_budget_cny` / `budget_on_exceed`；状态行读 `/api/runtime-status` 的 `llm_today_cost_cny` 等字段。`normalizeRuntimeStatus()` 是显式白名单，SSE 事件重建 state 时若缺这些键，状态行会回落到 0，因此白名单与设置绑定必须一起改 |
| 聊一聊 Agent Loop 前端（M9，2026-09-23） | ✅ | popup 与移动 Web 的「聊一聊」主聊天切到 `POST /api/chat/agent/stream` 多跳真流式：thinking / tool_call / tool_result 过程逐跳流式铺开（每步一行折叠摘要、可展开参数与结果，完成后整体折叠），`final` 为答复气泡，`error` 给中文友好提示，历史经 `payload.agent_events` 回放；`loop_enabled=false`（503）两端都回退旧 `/api/chat/stream` 单跳流式。token streaming（issue #83）新增的 `delta` 事件对 popup 透明：`applyAgentEvent` 忽略未知事件，答复仍在 `final` 到达时落成气泡；移动 Web（`web/js/views/chat.js`）会把 `delta` 逐 token 渲染进实时气泡。两端共用新的 `web/shared/agent-chat.js`（SSE 增量解析 + 过程流 run 归约 + 卡片 markup，popup 由 build.mjs 复制进 `popup/shared/`）。popup 在对话 tab 内以「对话 / 会话 / 任务」子 tab 适配小窗：紧凑过程流（11px 单行摘要）、skill 下拉选择（按会话持久化）、`suggest_skill` 建议卡一键切换、L2 审批卡（批准/拒绝可填理由，「待审批」折叠列表轮询；2026-09-25 起适配 approve 异步执行协议：批准只入队，卡片转「执行中…」防重复点击，终态由 2.5s 轮询 executing 列表 + 全量快照恢复，旧协议同步 ok/result 经 `normalizeApproveResponse` 兜底，刷新/回放用 `applyApprovalRecordToRun` 恢复 executing 中间态）、会话新建/切换/归档、精简任务中心（进行中徽标、取消、内联详情、建议「带入对话」）；移动 Web 为抽屉式会话列表（含改名）、skill chip + 选择浮层、待审批面板（复用待聊确认折叠习惯，并列展示 executing 记录）与完整任务中心浮层。两端都渲染 `start_background_task` 确认卡与 `agent_task_summary` 汇总卡；delight / 探针内嵌聊天保持旧单跳路径不变。 |
| 猜测卡紧凑化 | ✅ | 桌面与插件的 hypothesis 猜测卡同步收小：桌面宽度上限 680px、标题 16px、内边距 14/16/12px、动作 32px；插件内边距 10px、标题 12px、动作间距收紧。依据展开、四动作、结算态和共享 renderer 不变 |
| Turn binding 与三端对话 surface（2026-08-01） | ✅ | 本行 supersede 上一行 Wave C/D 的历史移动端只读描述：popup、mobile web、desktop web 共用 `web/shared/dialogue-confirmation.js` 的 context preview、context bar、reply quote、opaque-evidence 过滤与 stick-to-bottom 规则。`聊聊` 只 POST `reply_to_turn_id`，服务端 canonicalize；context GET 只读，失败保留 draft/target。三端都为历史与待聊列表提供独立有界滚动，重绘恢复已展开依据；移动端额外恢复草稿与焦点，并保留卡片 action/processing poll。卡片进入 terminal state 后，各端在下一次历史同步中静默清除已完成 context，避免把预期结算误报成英文错误；已知 context error 统一优先显示中文。移动端聊天页的回顶按钮对 360px 窄屏保留额外垂直间距，不与发送按钮相交。 |
| Runtime stream 合并刷新 | ✅ | 插件 side panel、桌面 Web 和移动 Web 对 `activity.added` / `profile_updated` 等运行时事件做 debounce 与 single-flight；`refresh.pool_updated` 只合并池子状态并刷新 header / pool chips / 底部可换提示 / 空态文案，不再重拉推荐列表，避免覆盖用户已经 append 出来的历史卡片。`dy_task_available` 是扩展 dispatcher 的 transport wake-up，桌面 Web 不把它投影成用户可见活动。插件 side panel 从离线转在线时（包括首次 `/api/ping` 瞬时失败但 `/api/runtime-stream` 随后连上的竞态）会立即调度推荐刷新；popup 离线期间会每 1 秒轻量重探测 `/api/ping`，runtime-stream 自身也固定每 1 秒重连，成功后停止轮询并切回在线刷新流程，避免后端已启动但插件仍停在“后端还没开张”的旧空态。 |
| 兴趣挑战探针 UI | ✅ | `interest.probe` 和 `speculative_interests` 会保留后端的 `probe_mode` / `challenge` metadata；profile 页确认会向 `/api/interest-probes/respond` 传 `surface="profile"`，写回为 `profile_confirmed`，而 inbox / runtime probe 卡片确认保持默认 `probe_confirmed`。插件 side panel、移动 Web 和桌面 Web 会把普通 `near` 兴趣探针与 `lateral/bridge/wildcard` 挑战探针拆成不同样式和提示：普通兴趣强调继续探索，挑战探针提示“把口味往侧边推一点”，区别于避雷探针。四个可见动作固定为「确认喜欢 / 暂时搁置 / 确认不喜欢 / 多聊聊」，分别提交 `confirm / defer / reject / chat`；用户处理同一 domain 后，三端会用 handled probe key 立即从 inbox、画像页和 runtime hydration 里隐藏该探针，避免后端旧快照/缓存再次把它展示出来。 |
| 避雷探针 UI | ✅ | popup inbox 支持 `avoidance.probe`，四个可见动作固定为「确认避雷 / 搁置避雷 / 不是雷点 / 多聊聊」，分别提交 `confirm / defer / reject / chat`；画像页显示 `speculative_avoidances` 的待确认避雷方向，确认后通过 `/api/avoidance-probes/respond` 写回后端。插件 side panel、移动 Web 和桌面 Web 会用避雷专属样式和“少看这类 / 猜错点不是”提示，区别于正向兴趣试探。移动 Web 在任一探针按钮点击后会锁住同一卡片其它动作，避免一次 active 探针被连续提交；三端也会在本地记录 handled 避雷 key，使已处理 domain 不再从 profile summary、pending probes 或 runtime stream 重复水合；消息收件箱空态不会重建 header，X 关闭入口保持可用。 |
| 封面图代理加载 | ✅ | side panel 的推荐卡片、惊喜推荐和消息封面会用当前配置的后端 origin 拼接 `/api/image-proxy?url=...`，不再直连平台 CDN，也不再设置 `referrerPolicy`。B 站搜索采集侧会拒绝懒加载 `data:` 占位图（宁可留空由后端后续摄入补真图，v0.3.162+）。 |
| 惊喜推荐平台标识 | ✅ | 消息流惊喜卡和 delight banner 均显示来源平台 chip（`platformDisplayName`，popup-helpers.js），无封面时也可见；桌面 Web 的惊喜大卡平台徽章同步改为不依赖封面存在（v0.3.162+）。 |
| X 推荐卡来源与文字卡 | ✅ | 插件 side panel、移动 Web 与桌面 Web 会把 `x` / `twitter` / `x.com` / `twitter.com` 统一归一为 `source_platform="twitter"`，标签显示 `X (Twitter)`，不再退成 Web 或 B 站；X tweet / thread 或无有效封面的推荐使用 `body_text` / title 渲染文本卡，桌面 Web 点击上报同步携带 `content_id` / `content_url` / `source_platform`。 |
| 知乎候选链接保真 | ✅ | 知乎任务 executor 对站内 API 响应做 lossless JSON 解析，把超过 JS 安全整数范围的裸整数 token 先转成字符串；归一化 discovery / 收藏 / 动态条目时也会优先从 URL 字符串解析 question / answer / article ID，再退回 JSON 字段，避免 19 位 question id 被 `Number` 舍入后拼出不可打开链接。 |
| 惊喜推荐正向保留 | ✅ | 插件 side panel、桌面 Web 和移动 Web 对惊喜推荐采用同一反馈语义：`喜欢 / 收藏 / 稍后再看 / 聊一聊` 保留候选在队列中；`去看看` 当场保留卡片但会上报 `view` 标记已读（三端统一，下次队列重灌不再出现）；`不感兴趣 / 忽略 / 关闭` 才立即移出当前队列。`popup-helpers.getDelightUiState()` 显式输出 `show_status / show_actions / like_pressed / like_disabled`，side panel 分开渲染结果和动作；已喜欢候选无论来自本地成功、队列重灌还是 `delight.liked` 实时事件，都显示结果、保留完整动作组，并只将 like 设为 `aria-pressed="true"` 与 duplicate-disabled。服务端非 pending 状态在队列合并时优先于本地 pending，失败的 like 不写入选中态。三端默认加载数量统一读取 `[scheduler].delight_queue_limit`，桌面 Web 设置页保存后插件和移动端随下一次队列拉取同步生效。 |
| 推荐点击幂等身份 | ✅ | side panel、移动 Web 与桌面 Web 的 `/recommendation-click` pending request ID 都以 `recommendation_id + content_id/bvid` 为稳定身份；只有内容没有稳定 ID 时才使用去 fragment 的规范化 URL fallback。小红书等来源的签名 token 或跳转 URL 在重渲染/响应丢失重试时可以变化，但同一 concrete click 仍复用原 request ID，不会重复学习。 |
| 公开事件 ID 完整性 | ✅ | `/api/events` 每个 event 的 `event_id`、`/api/feedback` 与 `/api/recommendation-click` 的 `request_id` 均为必填 1–400 字符。MV3 buffer 在事件创建时补 ID 并随 `obc_event_buffer` 持久化，失败回填/`not_initialized` 停车场/worker 重启继续复用；popup、移动 Web、桌面 Web 的推荐反馈、点击和 saved-card 行为命令使用 pending ID store，只有 accepted/成功响应才删除。saved-card like/dislike/comment 的 retry identity 使用 item + action + note，同一动作重试稳定，新的独立动作重新生成。 |
| Firefox 140+ 支持 | ✅ | `manifest.firefox.json` 使用 `sidebar_action` 承载同一套 popup UI，`openExtensionUi()` 按 Chrome sidePanel -> Firefox sidebarAction -> tab 降级；Firefox manifest 在构建时注入主 manifest version，并声明 AMO 所需 `data_collection_permissions`。固定使用项目自有 Gecko ID `openbiliclaw-firefox@whiteguo233.github.io`，签名凭据必须来自拥有该 ID 的 AMO 账号。GitHub Release 链路继续通过 `web-ext sign --channel=unlisted` 生成可直接安装的 signed XPI；公开商店则由独立 `Submit Firefox AMO Listed Package` workflow 使用 `amo-metadata.json`、同步后的隐私政策和同 commit 可复现源码包提交 `listed` 审核，并在结束前通过 AMO API 核验版本 channel。AMO 版本号跨 listed / unlisted 全局唯一，因此公开提审必须使用尚未用于 unlisted 签名的新扩展版本。 |
| Firefox 本机实时连接 | ✅ | Firefox MV3 默认升级明文 WebSocket，导致 HTTP 探活通过但本机 runtime-stream 无法上线。仅 Firefox 清单显式允许 `127.0.0.1` / `localhost` 的可配置端口走 HTTP/WS；远端使用 HTTPS/WSS，脚本仍仅允许扩展自带资源且禁止对象。Chrome/Safari 清单、主机权限及后端鉴权均不变。 |
| Safari Web Extension 支持（issue #156） | ✅ | `manifest.safari.json` + `build:safari` 产出自包含 `dist-safari/`，`convert:safari` 调 Apple `safari-web-extension-converter` 生成 Xcode 工程（仅 macOS + Xcode 可用）。Safari 无 side panel / OS 通知 / `world:"MAIN"` 内容脚本，改用 `action.default_popup` 承载同一套 popup UI，去掉 `side_panel`/`sidePanel`/`notifications` 与 `world` 字段并保留 `alarms`/`scripting`/`cookies`/`storage`；service worker 对 `chrome.notifications`/`chrome.alarms` 注册加空值守卫，Safari 构建经 esbuild banner 注入 `browser → chrome` shim（Chrome/Firefox 构建不带 banner）。MAIN-world tap 改由 `content/safari-page-injector.js` 以 page-context `<script>` 桥接注入，Cookie 同步改为全量读取 + JS 域过滤以规避 Safari `cookies.getAll({domain})` 精确域差异；仅 Safari 构建会在 B 站默认 Cookie store 缺少登录三件套时逐 store 查找，只有唯一候选 store 内完整才上传，不跨 store 合并，也不静默选择多个完整候选之一；缺失诊断只记录 Cookie 名称（issue #304）。全链路 build → convert → xcodebuild 已验证，构建/签名/限制矩阵见 [safari-extension-build.md](../safari-extension-build.md) |
| 自动任务标签页默认静音（issue #163 / #332） | ✅ | 共享 `background/task-tab.ts` 的 `createTaskTab()` 先创建 `about:blank`、等待 `tabs.update({muted:true})` 成功，再导航到任务网址，消除先加载网站造成的自动播放竞态。静音或导航失败会关闭自建 tab 并拒绝任务，不再静音失败后继续播放。抖音恢复持久化任务时也会重新静音自建 tab，失败即关闭并回报 `task_tab_mute_failed`。保留调用者的前后台 / 窗口 / 索引选项，静音跨后续导航保持；复用用户自己标签页的分支不受影响。 |
| 抖音任务状态跨 event page 持久化（issue #140） | ✅ | Firefox MV3 的 background scripts 是 event page（空闲约 30 秒即被浏览器卸载），Chrome MV3 service worker 同样会被回收；`dy-task-dispatcher.ts` 此前把任务执行状态全放在模块级内存、超时靠模块级 `setTimeout`，worker 卸载后超时回调丢失、迟到的 `DY_SEARCH_RESULT` 被丢弃、任务标签页残留。现在进行中任务的快照（任务体、任务 tab id、deadline、search/hot/feed/bootstrap 进度）在每次状态迁移时串行写穿到 `chrome.storage.session`（key `openbiliclaw_dy_active_task`），超时改用一次性 `chrome.alarms`（`openbiliclaw-dy-task-timeout`）作为权威兜底，模块级 `setTimeout` 仅作同进程精确快速路径。新 worker 经 `ensureDyTaskRecovery()`（service worker 启动、poll alarm、超时 alarm 与 `DY_*_RESULT` 消息入口共用同一 barrier）恢复快照：迟到的结果继续回传 partial/final 并正常收尾，已过期的记录补报 `failed + task_timeout` 并关闭记录的任务 tab，任务 tab 已消失时立即以 `task_tab_closed` 结算；无记录时按 `openbiliclaw_dy_task=1` URL 标记清扫孤儿任务标签页（不动用户自己的抖音标签）。`cleanupTask()` 同步清除 session 记录与超时 alarm；manifest 的 `storage` / `alarms` 权限 Chrome 与 Firefox 均已声明，无需新增。回归：`tests/dy-task-recovery.test.ts` 8 条（快照持久化、迟到结果、过期兜底、alarm 入口、tab 丢失、孤儿清扫、提前 alarm 不误伤、异关键词忽略）。 |
| 来源周期回拉逐源开关 | ✅ | 插件 side panel 与桌面 Web 的平台源配置页为每个支持周期回拉的来源增加“允许扩展周期回拉”开关，默认关闭；调度页提供总开关 `source_incremental_enabled`，后端同时检查总开关与来源开关，只有两者都开启才入队周期 bootstrap 任务。关闭某来源时其 scheduler-owned 待执行任务会被取消。 |
| 收藏夹 / 稍后再看 | ✅ | 推荐卡和 delight banner 的「时钟=稍后再看」「星星=收藏」统一把 canonical identity 交给 `/api/saved/*`；optimistic 状态只代表本地保存，平台失败不取消按下态。独立「稍后 / 收藏」页采用后端状态驱动：七个平台都保留手动同步入口；`pending` 只有在带非空 task ID 时才视为执行中并禁用重复动作，空 task ID 仍是可手动同步的本地保存；`unsupported_content_type` 才是 local-only / 无按钮，`unsupported_adapter_missing` 仅作滚动升级重试兼容；`extension_required` 显示连接已安装登录态插件的指引和重试，成功态展示真实 `resolved_target`。页面级「同步未同步内容（N）」继续保留，任务轮询完成后按平台显示成功/总数。移除只删本地 membership。「全部稍后看」只移除本地保存成功项。设置页默认关闭「保存时自动同步到对应平台」，首次开启确认账号写入警告；手动同步不受开关影响。saved/config 的单个 Abort deadline 覆盖设备会话交换与 401 强制刷新；批量同步和重试加载会在重渲染前捕获列表级焦点并优先还原到同一动作。 |
| 原生保存验证边界 | ✅（7/7 executor 注册；前六平台有真实账号验证，TikTok 授权 E2E 已运行，持久化未确认） | 本地 / CI / 默认 smoke 只验证默认关闭、local-first membership、列表与任务状态。七平台真实 favorite / watch-later 只能在 `allow_state_changing=true` 且 exact platform/action/public content ID/expected target 的精确命名授权同时存在时，经 production durable broker 执行。Task 10 为 trusted-local `/api/extension/e2e/run` 增加 dedicated 模式：exact envelope 与 generic actions 互斥，扩展仅提交一个 canonical item 到 `/api/saved/{action}/sync`、严格关联同一 task/item/resolved target，再用 six-field callback 回传。通用捕捉 E2E runner 即使收到有效 envelope 也固定拒绝 favorite/bookmark。Reddit / X / YouTube / 小红书 / 抖音 / 知乎 / TikTok 七个 executor 均已接入并完成 fixture；登录态只存在于已安装扩展，job 不含账号 ID、Cookie 或账号凭据，小红书仅可携带 saved membership 已有的公开笔记导航 `xsec_token/xsec_source`，授权与结果仍只有安全字段。一般 runner 只在 tab 创建/加载阶段占用共享 mutex；XHS 手动 native-save 使用 exact route + identity/control fence，可越过后台 discovery mutex并由 single-flight poll 防重复领取。YouTube duplicate exact `OpenBiliClaw` rows 优先 checked proof，否则稳定复用一个且不删除列表；知乎按 current `收藏 / 已收藏` aria 状态同步到 `知乎收藏`，不支持命名收藏夹且永不点击初始“已收藏”；小红书支持 current `noteContainer/collect-wrapper`。完整矩阵以 runbook 为准。 |
| 原生保存不确定确认复核 | ✅ | 抖音 / 小红书 / YouTube / 知乎的 executor 在 mutation 后返回 `native_confirmation_not_observed` 时，runner 会先 abort 并 await 原 document sender，再重载 exact content URL；新 content document 必须通过 `NATIVE_SAVE_READY` 返回不同的 `document_instance_id`，随后才接收独立 `execution_id` 的 `verification_only`。平台 verifier 可只读打开必要弹窗并轮询 target 后置条件，但不创建容器、不点击目标项；知乎仅读取精确内容的全局 favorite 状态，任何复核路径都不点击“收藏”“已收藏”或“取消收藏”。明确命中后返回 `already_synced`，其它 verifier 终态或异常都保留原失败码。runner 在 `about:blank` 阶段先持久登记 task-tab owner，首次导航与 reload 都禁止普通 collector；callback 要求 2xx 并以同一 payload 有界重试，tab 删除不确定时保留 session 恢复记录。 |
| 持续补货与通知 | ✅ | 运行状态已接入 popup，service worker 会拉取高置信通知并回写发送状态 |
| 设置页源策略控制 | ✅ | side panel 设置页已按「模型 / 平台源 / 调度 / 高级功能 / 通用 / 日志」分 tab；模型 tab 直接维护 LLM v2 实例：同一 Provider 可新建多个渠道，编辑名称 / 模型 / Base URL / API Key / 协议选项，停用或删除前会检查默认链及模块链引用；实例编辑器可把当前未保存草稿发到无写入的 `/api/config/discover-models`，从该端点的 OpenAI-compatible `GET /models` 填充可编辑模型下拉，失败保留手填值；Effort 下拉是本地建议并允许任意手填。实例卡可按草稿执行 `kind="llm_instance"` 真实探测，默认链支持加入、移除、上移、下移及整链测试。首个已启用实例自动进入默认链；API Key 留空会保留已保存密钥，明确勾选才清除。模块自定义链在 side panel 只读展示并提供 PC Web 深链，保存会完整回传 `routes`，不会压扁桌面端配置。Embedding provider / 模型 / 凭据 / 探测继续留在模型 tab；新增高级功能 tab 固定包含「推荐增强 / 多模态处理 / 搜索词生成」三个 section。平台源 tab 按 Bilibili / 小红书 / 抖音 / YouTube / TikTok / X / 知乎 / Reddit / 通用网页 / 候选池配比独立分块，可开关各平台 discovery，编辑各源预算和候选池占比，并按已有事件向后端请求推荐比例；调度 tab 暴露后台暂停、断开宽限、真实 refresh / probe 频率和猜测兴趣参数；日志 tab 除用单个「完整日志路径」编辑后端日志文件位置外，还内置「异常报警」区：拉取 `GET /api/diagnostics/alerts` 展示 LLM / Embedding 请求异常及来源登录／验证暂停（限流、鉴权失败、超时、响应异常、全部实例失败、embedding 熔断），带错误/警告摘要徽标、中文错误码说明与合并计数，面板可见时每 15 秒轮询并消费 runtime-stream `diagnostics.alert` 实时刷新 |
| 海外网络模式设置 | ✅ | v0.3.165+ 通用 tab 与桌面 Web 对齐提供 `direct / system / custom` 三档和自定义代理地址；加载、保存及「测试网络」均提交同一 `network.mode + proxy` 草稿。默认直连明确忽略环境代理，只有 system 继承，custom 缺地址由后端 400 拒绝。 |
| 封面图评估设置 | ✅ | side panel 高级功能 tab 的「多模态处理」section 补齐 `[discovery]` 多模态评估控制：可开关候选封面参与 LLM 评估，并编辑图文 batch、封面最大边、JPEG 质量和图片准备超时；保存 payload 会保留已有 discovery 字段后覆盖 `multimodal_*` 参数，与桌面 Web 设置页保持同一配置面。图像 Embedding 能力是独立开关，P1/P3 依赖它而不依赖候选封面 LLM 评估。 |
| 搜索词生成模式选择器 | ✅ | popup 高级功能 tab 的「搜索词生成」section（与桌面 Web `/web` 设置页一致）新增「搜索词生成模式」下拉 `#cfgKeywordGenerationMode`，三档 经典 / 混合 / 灵感（option value `legacy` / `hybrid` / `inspiration`，两端 option 值 / 顺序 / 文案一致），并附「混合最贵」成本提示。加载从 `cfg.discovery.keyword_generation_mode` 回填（缺省 `legacy`），保存把该键写进 discovery payload（**在 `...(state.runtimeConfig?.discovery \|\| {})` 展开之后**，避免加载快照覆盖用户选值）。它由后端 `inspiration_search_enabled` / `inspiration_replace_merged_keywords` 两布尔派生（`config.toml` 仍只存两布尔），`PUT /api/config` 把 mode 翻译回两布尔并规范化，非法值 → 422。详见 [config 模块的 `keyword_generation_mode` 映射表](config.md)。 |
| 回复语气设置与测试 | ✅ | 桌面 Web（`/web` 设置页「回复语气」section）与插件 side panel（「画像理解」页签同区）均可编辑 `[soul] reply_style`（单行，≤200 字，追加式语气指令，影响对话 / 推荐文案 / 画像）与 `[soul] dialogue_tone_prompt`（多行 textarea，≤1000 字，整体替换聊天语气块，只影响聊天）；两端都有「测试语气」按钮：先经 `PUT /api/config` 局部保存这两个字段（字段级合并、空串可清空、即时热重载），再 POST `/api/chat` 发固定试句并把真实回复内联展示在按钮下方，无需切到聊天页。详见 [config 模块](config.md)。 |
| 桌面 Web 设置页对齐插件 | ✅ | 桌面 Web（`/web`）设置页 `src/openbiliclaw/web/desktop/` 的可配置面与插件 side panel 拉齐：模型 tab 补 `llm.concurrency`、DeepSeek `reasoning_effort`，并提供 LLM / embedding 测试按钮（当前表单草稿 → `/api/config/probe-service`，不保存配置；v0.3.155+ 备选子页另有「测试备选 Provider」按钮走 `kind="llm_fallback"` 精确探测备选，且备选下拉会禁用与主 Provider 同名的选项并对同名旧配置显示行内警告）；平台源 tab 补完整 X(Twitter) 源块（`enabled` / `cookie_env` / 三项预算 / `request_interval` / `min_interval`）+ `GET /api/sources/x/status` 源健康提示、YouTube `min_interval_minutes`、知乎源块（`enabled` / search-hot-feed-creator-related 五项预算 / `request_interval` / `min_interval`）和候选池 X / 知乎占比；调度 tab 补 9 个真实 runtime 参数（`extension_disconnect_grace_seconds` / `refresh_check_interval_seconds` / `signal_event_threshold` / `feedback_batch_threshold` / `trending_refresh_minutes` / `explore_refresh_minutes` / `discovery_limit` / `proactive_push_interval_seconds` / `speculator_idle_interval_minutes`）；通用 tab 补局域网访问密码（`/auth/status` + `/auth/admin`，同源 loopback 视为可信本机）与开机自启（`/autostart-status` + `/autostart/apply`）。桌面 Web 同时移除了运行时不消费的 `discovery_cron` 旧字段，与插件一致；推荐页平台过滤 tab 会先按 `config.sources` / `pool_source_shares` 中启用的平台展示，再合并当前推荐卡真实来源，点击后只过滤当前已加载列表，命中为空时保留空结果状态 |
| 平台源设置页卡片化 | ✅ | 桌面 Web（`/web`）和插件 side panel 的「平台源」tab 都改成**一个来源一张卡**：卡面常驻「图标 / 名称 / 来源与接入徽章 / 最近状态」，桌面端另在卡面直接编辑候选池占比并保留启用下拉，配置区默认折叠、按需展开。十四个平台来源展开区使用同一套分段骨架，另有公开 Web recipe 管理卡——`接入方式`（Cookie 粘贴 / 令牌 / 插件登录态 / 公开接口四种形态共用同一容器和脱敏预览）、`发现分支与每日预算`（分支开关与该分支预算并排成表；无 `source_modes` 的来源只渲染预算列，不伪造开关）、`节流`、`<平台> 专属`（B 站 agent-browser、Reddit 命令后端、Bangumi 条目类型与初始化上限、V2EX PAT / Node/Tab 配置、微博登录态 init 任务、GitHub 公开用户名与可选 PAT）、`验证`。停用的来源只留卡面、不可展开，配置项仍在 DOM 中参与保存 payload。桌面端把原先独立的「来源接入状态」列表与「Cookie / 登录凭据状态」折叠区并入各自卡片（`#sourceCredentialList` 已移除，状态与凭据渲染统一从 `#sourceStatusList` 取行），候选池占比另有一张带权重条形图的总览卡与卡面双向同步；两端新增吸底保存栏，显示「已修改 N 项」并就地保存（桌面端另有「放弃修改」按最近一次后端快照回滚）。插件保存栏固定在扩展视口底部，滚动区预留操作栏与安全区高度，长表单最后一项不会被遮挡。保存按钮在无修改和请求进行中禁用；输入、LLM 草稿及建议比例等程序化修改都会解锁，成功后重新禁用，失败时保留修改供重试。所有输入框 id 与保存 payload 未变，仅重排信息架构。 |
| 统一来源接入状态 | ✅ | `GET /api/sources/status`（`SourcesStatusResponse`）只读本地配置、Cookie 文件、登录心跳、任务历史和 X 健康表；它不访问平台，也不执行 Reddit 命令。B站三字段完整为 `ready`、不全为 `partial`；抖音本地 Cookie 存在仅为 `unverified`，不冒充实际登录成功；小红书 / 知乎以插件最近上报的布尔登录态为权威，区分从未同步 `unverified`、显式登出 `missing`、新鲜已登录 `ready`、过期已登录 `stale`，知乎仅在从未同步时回落任务历史；Reddit `rdt` 只检查本地 credential 文件，非 rdt 后端显示 `unverified`；X 沿用已持久化的真实健康结果，YouTube 为 `no_auth`；Bangumi、V2EX 与 GitHub 使用匿名 / 可选 PAT 的 auth contract；GitHub PAT 拒绝只降低凭据验证态，不阻断匿名公开 discovery。插件 side panel、桌面 Web 与 setup 引导页三端加载**同一个** `src/openbiliclaw/web/shared/source-status.js`（插件由 `scripts/build.mjs` 在 build 时复制进包，因为 MV3 CSP 禁止从后端拉脚本；复制产物 `popup/shared/` 已 gitignore，勿提交），页面可见时每 30 秒只轮询本地后端；`ready` 显示「凭据已就绪」而不是「接入可用」，仅 `ok` 表示已有真实健康验证。凭据表单改由 `GET /api/sources/credentials` 的 `form` 描述符驱动：`extension_only`（小红书 / 知乎）**不渲染可粘贴输入框**（后端不存它们的 cookie），V2EX 与 GitHub 都只显示 PAT 是否存在、不回读明文；GitHub 仅接受固定专用环境变量或配置写入。状态标签与色调现由 `item.auth` 派生（`auth_required=false` → `credential` → `verification`），legacy `state` 仅在 `auth` 缺失或畸形时兜底；`verify_method` 作为独立的证据强度维度渲染，用字形（◆ 联网证据 / ◇ 本地或间接证据 / — 无验证能力）与边框编码，不依赖颜色。 |
| 需要海外出网的来源提示 | ✅ | `SourceStatusItem` 增加 `requires_overseas_network`（平台是否在 GFW 外）与 `network_hint`（可直接渲染的文案，仅在 `[network].mode = direct` 时非空）。**清单与两份文案都只在 `sources/platforms.py` 一处**：海外桶 = bangumi / youtube / twitter / reddit / github，其中 bangumi / youtube / github 的后端 HTTP 出网由 `[network].mode` 掌管（GitHub 始终走后端 official REST client；X 走 `twitter_cli`+curl_cffi、Reddit 走 `rdt`/OpenCLI 子进程或插件，`direct` 从不清 `HTTP(S)_PROXY`，改设置修不好），因此两类给不同措辞。桌面 Web 与扩展 popup 都只做「`network_hint` 非空且该来源已启用就原样渲染」，不认识任何平台名，加新平台=改后端一行；`tests/test_source_network_hints.py` 钉死这一点 |
| 公开 Web 来源与对话添加 | ✅ | 桌面 Web 与插件设置页提供 URL probe / typed recipe 编辑器，通过 `/api/sources` 管理；「聊一聊」可先 `probe_web_source` 再确认 `create_source`。全局开关和传输上限仍随 `/api/config` 保存，recipe 不混入 config payload。Web 为匿名 discovery-only 来源，不进入画像初始化；移动端不新增独立来源设置页。 |
| 来源首页问题定位 | ✅ | 共享 `source-status.js` 新增 `describeSourceIssue()`，只把已启用来源的缺凭据、不完整、过期、失败、受阻、限流和未知契约判为问题，并保留后端 `detail` 原文；普通 `unverified` / `syncing` 不误报。桌面首页将这组「来源接入」问题与 B站/X/画像的「账号同步」问题分开命名后组合显示。微博公开 discovery 可匿名，个人 init 只在登录态 heartbeat + 任务桥 ready 时运行。 |
| 来源 Cookie 写入与秘密回读边界 | ✅ | 插件 side panel 与桌面 Web 的 B站 / 抖音 / X / Reddit 卡片仍可手动粘贴新 Cookie；`PUT /api/config` 把非空值路由到各自存储（secrets 不进来源普通配置段），X 有效 Cookie 同时解除 re-login 封锁，Reddit 缺 `reddit_session` 显式 400。读取方向改为只写秘密：两端只请求普通 `GET /api/config`，`reveal_keys=true` 即便由旧客户端传入也是 no-op，API Key/Cookie/令牌只回掩码；扩展缓存到 `chrome.storage` 的 config snapshot 因此也不含明文。`GET /api/sources/credentials` 不再宣告 copy capability，桌面端只展示脱敏状态；空字段与掩码回显仍不覆盖现有值。 |
| 开机自启动设置 | ✅ | 通用 tab 的「开机自启动」开关打开设置时读 `GET /api/autostart-status`，切换时调用 `POST /api/autostart/apply` 即时生效；`can_manage=false` 时按 `env_managed` / `shadowed` / `unsupported_*` 等 reason 禁用。若配置已关但 OS 项仍在（`enabled=false + registered=true`），桌面 Web 与插件都会按实际效果显示为开启、提示“系统自启动残留项”，用户直接关闭即可清理；该操作仍只影响后续登录，不启停当前进程。本机 Ollama 可能随启动预检一起拉起。 |
| B 站 Cookie 自动同步 | ✅ | service worker 会读取 `SESSDATA` / `bili_jct` / `DedeUserID` 三件套并推送到本地后端；后端暂未启动时切到 1 分钟重试，成功后恢复 60 分钟兜底刷新；后端 runtime-stream 也可发 `bilibili_cookie_sync_requested` 让扩展立刻回传 |
| B 站扩展搜索兜底任务 | ✅ | service worker 轮询 `/api/sources/bili/next-task` 并响应 `bili_task_available` 即时 kick；后台 tab 打开 `search.bilibili.com/all?keyword=...`，严格日期偏好还会携带 `pubtime_begin/pubtime_end`，B 站 content script 抓渲染后的搜索结果卡片，回传 `BILI_TASK_RESULT` 到 `/api/sources/bili/task-result`。该链路在后端 API search 冷却或短期 DOM fallback 降级信号存在且扩展在线时由 producer 入队，不取代 API 主路径；软偏好不向网页搜索下推硬边界。
| 抖音 Cookie 自动同步 | ✅ | service worker 会读取 douyin.com Cookie header 并推送到 `/api/sources/dy/cookie`；后端保存到 `data/douyin_cookie.json`，供 `discover --source douyin` / `discover-douyin` 在无环境变量覆盖时使用；冷启动、runtime-stream 请求和 alarm 兜底都会触发同步 |
| TikTok Cookie 自动同步 | ✅ | service worker 在检测到 tiktok.com 登录（sessionid / sessionid_ss / sid_tt 至少其一）后读取完整 Cookie jar 推送到统一凭据端点 `/api/sources/tiktok/credential`（结构校验 + passport 会话心跳 live probe，与设置页粘贴同一强度），落盘 `data/tiktok_cookie.json`；访客身份无 Cookie 是合法状态，未登录 / 登出时静默跳过不打扰；冷启动、`cookies.onChanged`（按平台防抖）、runtime-stream `tiktok_cookie_sync_requested` 和小时 alarm 都会触发 |
| 小红书 / 知乎 / Linux.do 登录态同步 | ✅ | service worker 分别判断 `xiaohongshu.com` 的 `web_session`、`zhihu.com` 的 `z_c0`、`linux.do` 的 `_t` 是否存在且非空，只把 `logged_in` 布尔值推送到各自 `/login-state`；Cookie 值不上传，后端也不保存或重放这三站 Cookie。冷启动、cookie 变化、runtime-stream 请求和每小时 alarm 都可刷新布尔心跳；这里只读取浏览器 Cookie store，不打开、刷新或请求平台页面。 |
| Bangumi 身份自动识别 | ✅ | 新增 `*://*.bgm.tv/*`、`*://*.bangumi.tv/*` host permission（商店披露需同步）与两段脚本：MAIN-world `bgm-identity-bridge` 读取页面公开 `CHOBITS_UID`（>0 即已登录，登出不上报），isolated `content/bangumi.js` 只从本人专属导航区（idBadgerNeue/dock）解析 `/user/<username>`（泛化 avatar 兜底因真机实证会命中时间线路人已删除，抓不到就报空），`POST /api/sources/bangumi/identity` 经后端 `GET /v0/users/{username}` 权威比对 `id == uid` 后持久化（不一致只存 uid 并 WARNING），供 guided init/CLI 零配置识别账号（优先级：令牌 /v0/me > 显式用户名 > 扩展上报）。Bangumi 不是行为采集平台：只上报公开的 uid+username，不读 Cookie，不采集浏览行为 |
| Cookie 同步重试按平台隔离 | ✅ | B站 / 抖音 / X / Reddit / 小红书登录态 / 知乎登录态 / Linux.do 登录态各用独立 retry alarm；一个平台同步成功不会重置另一个平台的快速重试，`cookies.onChanged` debounce 也按平台隔离。Linux.do alarm 为 `openbiliclaw-cookie-sync-linuxdo`，且 payload 永远只有布尔值。旧共享 alarm 仍兼容触发一轮全量同步后清除。 |
| V2EX 推荐与设置卡 | ✅ | 桌面 Web 与 popup 均提供 V2EX source card：启用开关、PAT 脱敏输入 / 清除、五个 discovery mode、分支预算、节流、Node/Tab 配置和 `v2ex` pool share；推荐卡显示 V2EX badge、Node / 作者 / 回复数和无封面文字卡 URL。扩展新增 `*.v2ex.com` host permission，仅在用户触发初始化 / 增量任务或浏览 V2EX 页面时读取渲染后的公开 DOM；任务桥不采集 Cookie 值、页面 HTML、私信或 CSRF，不执行站内写操作；guided init 已展示 V2EX 来源选项。 |
| GitHub 推荐、设置与扩展边界 | 🧪 接线；验收见 ledger | desktop Web、移动 Web、setup 与 popup 只负责 GitHub 的启用、公开用户名、可选 PAT、状态、初始化进度和 repository 文字卡展示；数据始终由后端调用官方 GitHub REST API。扩展不新增 `github.com` host permission、content script、Cookie/登录态同步、来源任务或原生保存 executor；本地收藏也不会调用 Star。真实浏览器 UI / E2E 状态以 [GitHub acceptance ledger](../platform-source-acceptance.github.md) 为准。 |
| Cookie 同步重试按平台隔离 | ✅ | B站 / 抖音 / X / Reddit / 小红书登录态 / 知乎登录态的同步重试 alarm 拆分为 `openbiliclaw-cookie-sync-bili` / `-dy` / `-x` / `-reddit` / `-xhs` / `-zhihu` 六个独立 alarm：一个平台同步成功不再把另一平台刚排的 1/5 分钟快速重试重置回 60 分钟兜底；`cookies.onChanged` 的 debounce 也按平台独立，登录某平台只触发该平台的同步。旧共享 alarm 名（`openbiliclaw-cookie-sync`，chrome alarm 跨扩展升级持久化）兼容触发一轮全量同步后由下次 worker 启动清除 |
| 认知变化提醒 | ✅ | service worker 会提示关键认知变化，画像 tab 会显示“阿B 最近新记住了什么” |
| 认知变化历史分页 | ✅ | 画像 tab 的认知卡片支持展开详情；「阿B 最近新记住了什么」默认只展示最近 3 条，需点击「加载更多」按钮分页查看更早的变化记录（不再随页面滚动自动续页，避免该区块无限变长） |
| 认知卡片上下文澄清 | ✅ | 画像 tab 的认知卡片默认态现在固定展示“结论 + 上下文 + 状态提示”，用户可直接看出这是对哪条内容/哪轮聊天/哪组聚合信号形成的判断，以及这张卡片是否还能展开 |
| 画像多层认知展示 | ✅ | 画像 tab 现已把“你怎么处理信息 / 你在内容里长期在找什么 / 这阵子更像在经历什么”单独拆开，不再只显示一段画像 prose 加兴趣 chips |
| 画像可编辑（编辑模式） | ✅ | 画像页新增「编辑画像」开关：进入后由未截断的 `GET /api/profile/edit-state` 驱动，可增删核心特质 / 深层需求 / 价值观 / 内在驱动 / 认知风格 / 常看 UP 等 chip、增删喜欢 / 不喜欢一级领域及其二级 specifics、改写人格素描 / 人生阶段 / 当前阶段等长文、拖动滑杆调探索开放度 / 质量敏感度 / 幽默偏好 / 深度偏好等标量；文本与标量固定项显示「AI 想更新此项」漂移建议，每个改过的字段可「恢复 AI 建议」。每个控件 POST 一次 `/api/profile/edit`（确定性、抗画像重建；一级 domain 增删直接传 `target=likes/dislikes`，二级 specific 增删会额外带 `parent=<domain>`；chip 增删即时生效，长文与滑杆点「保存」生效）。插件 side panel 进入编辑时会切到 `is-profile-editing` 页面态，强制只读画像卡片退出布局、编辑面板占据原位置；移动 Web（`/m`）与桌面 Web（`/web`）同样是替换式编辑态，三端行为一致 |
| 多源行为采集（MVP） | ✅ | content script 拆成「平台无关 kernel + 平台适配器」，新增小红书适配器。manifest 覆盖 `*.xiaohongshu.com`，事件携带 `source_platform` 字段；MVP 仅采 snapshot / click / scroll / search，like/collect 延后 |
| 小红书三路由 note 兼容 | ✅ | `content/xhs/selectors.ts` 是 task、bootstrap 与被动采集的 note anchor 单一来源，同时识别 `/explore/{id}`、旧 `/discovery/item/{id}` 和搜索卡新形态 `/search_result/{id}`；搜索列表页 `/search_result?keyword=...` 因没有尾随 `/` 不会误判为笔记。URL parser、页面类型、observed-urls 与原生保存相关身份校验保持同一集合，避免通用适配器能看见卡片、任务采集器却整页返回 0 条 |
| 小红书 discover 后台执行 | ✅ | search / creator 都以 inactive tab 执行，不再抢占用户当前页面。XHS 在隐藏页不挂载笔记虚拟列表时，`xhs-token-sniffer` 从页面自己的 search API 响应中只归一化公开卡片字段，经 MAIN → isolated world replay 缓存交给 task executor；DOM 卡片继续作为 schema 漂移兜底。只有需要点击本人 profile 入口和受控滚动的 `bootstrap_profile` 保持前台；20 分钟目标间隔、每日 20 次预算和风控退避不变 |
| 小红书失效登录识别 | ✅ | `web_session` 存在不再被当作永远有效：search / creator / bootstrap 看到可见登录弹层、登录手机输入框或侧栏本人登录按钮会立即返回 `xhs_login_required` 与 content-free 路径诊断；检测遵守完整祖先可见性，隐藏控件和普通内容里的“登录”文字不命中。后端把该真实页面证据写回登录态为 false，设置页不再继续显示“凭据已就绪”，且不会把登录失效误报成空结果或平台风控 |
| 小红书封面抓取时采集 | ✅ | 修复 2026-07「没头图」：后台标签页懒加载图片永不升级，任务路径 DOM 提取只拿到 `data:` 占位符。`content/xhs/cover-harvest.ts` 先从 `__INITIAL_STATE__` 形状无关深扫按 note_id 回填真实封面 URL（DOM 两路提取一律拒收 `data:`/`blob:` 占位符），再于页面上下文抓封面字节（token 最新鲜、走用户浏览器会话），转 base64 挂 `cover_data`/`cover_content_type` 随 observed-urls 与任务结果上报，后端校验后写入 `data/image-cache/`。每批最多 12 张、单张 1MB、4s 超时，全程 best-effort——封面失败绝不阻断笔记上报 |
| 视频页停留时长采集（真实播放时长） | ✅ | `src/content/video-dwell-tracker.ts` 改为**分段累计**模型：`watch_seconds` 只累计视频真正在播放的时长（kernel 的 `play`→`beginSegment`、`pause`/`ended`→`endSegment` 驱动，绑定时已在播放则开段），暂停/闲置时间不再计入；额外报 `page_dwell_seconds`（墙钟停留，诊断用）。有时长时 clamp 到 `duration×1.5`，无时长时 ≤600s。晚渲染 `<video>`（SPA 路由后才插入播放器）有界重试挂载（500ms×20，导航取消）。kernel 在 `pushState`/`replaceState`/`popstate`/`pagehide` flush click 事件，metadata 带 `watch_seconds`/`video_duration_seconds`/`dwell_source="video_page_exit"` |
| 内容页 view + 停留采集（xhs/知乎/reddit/X） | ✅ | 此前这些平台内容页零 view/dwell。adapter 新增 `dwellPageTypes`（xhs=`["note"]`、知乎=`["answer","article","question"]`、reddit=`["post"]`、X=`["status"]`），进入内容页即发一条带 `content_id` 的 `view`（会话内同 URL 去重），并按**可见性门控**测停留（`visibilitychange` 驱动分段，隐藏标签页不计；playback 模式的视频页不受可见性影响）；flush 用 `dwell_source="content_page_exit"`、无 `video_duration_seconds`，后端 `classify_event_satisfaction` 对无时长的内容页停留按 ≥30s→positive「engaged_reading」/<5s→quick_exit/其间 neutral 分类 |
| 搜索采集（Enter + 结果页 URL） | ✅ | 除 Enter 键外，导航到搜索结果页时由 `adapter.extractSearchQuery(url)` 从结果 URL 提取关键词（覆盖点搜索按钮、点联想词），各平台按自身 `detectPageType` 模式解析（bilibili/xhs `keyword`、抖音路径段 `/search/<词>` 与 `/jingxuan/search/<词>`、youtube `search_query`、知乎/reddit/X `q`；X `/explore` 等无词搜索页返回 null 不发事件）。Enter 与 URL 两路共用 10s 归一化去重窗口，同一搜索只发一次 |
| X 取消操作采集 | ✅ | X GraphQL tap 新增 `UnfavoriteTweet`/`DeleteBookmark`/`DeleteRetweet` 三个 op → 归一为 `feedback` 事件（`feedback_type="retraction"`、`retracted_action=<like/favorite/share>`、`signal_strength=0.2`）。DOM 强信号侧：点击 `aria-pressed="true"` 的赞/收藏/关注按钮识别为撤销——tap 权威平台（X）只压制正向事件不重复发，其余平台改发 retraction。撤销事件满意度恒为 neutral，不进反馈批学习、不走强信号旁路（撤销=中和，非负偏好） |
| xhs token / 搜索响应桥（MAIN world） | ✅ | `src/main/xhs-token-sniffer.ts` 以 `world: "MAIN"`、`run_at: "document_start"` 注入 xhs 页面，观察 `window.fetch` / `XMLHttpRequest`：所有自家 API 仍只扫描 `(note_id, xsec_token)` 并经 isolated world 回填；仅 search notes 接口额外归一化最多 20 条公开卡片字段（标题、作者、封面、互动数、发布时间、tokenized URL），不转发 raw response。页面内有界 replay 缓存覆盖 content listener 晚于首个请求挂载的竞态，让后台 search 不依赖虚拟 DOM |
| 评论 / 弹幕正文采集（网络层） | ✅ | 用户亲手写的评论 / 弹幕正文首次进入画像证据链，**均在提交成功后经网络层采集**。X：GraphQL tap 的 reply `CreateTweet` 提取 `variables.tweet_text`，仅当响应无 GraphQL `errors`（业务码校验）才附带正文（既有 comment 事件发射时序不变）。B 站：MAIN-world `src/main/bili-interact-tap.ts`（`world:"MAIN"`、`document_start`、匹配 bilibili.com）观察 `POST …/x/v2/reply/add`（评论）与 `POST …/x/v2/dm/post`（弹幕），仅当 HTTP 2xx 且响应 `code===0` 才发，`postMessage`（`obc-bili-interact`）桥接到 `content/bilibili.ts` 构造 `comment` 事件（评论 `comment_kind="comment"`、弹幕 `comment_kind="danmaku"`+`signal_strength=0.6`）。正文经**双端净化**（扩展 `shared/text-sanitize.ts` 与后端 `sources/event_format.py` 各自截断 200 字符 + 剥离 Unicode category-C）。事件 URL 取当前视频页 href，后端据此提取 bvid |
| B 站强信号 interact tap（MAIN world） | ✅ | 既有 `src/main/bili-interact-tap.ts` 扩展观察 `POST …/x/web-interface/archive/like`（`like=1`→like、`like=2`→retraction）、`POST …/x/v3/fav/resource/deal`（非空 `add_media_ids`→favorite、非空 `del_media_ids`→retraction）和 `POST …/x/web-interface/coin/add`→coin；仅 HTTP 2xx 且响应 `code===0` 才经既有 `obc-bili-interact` 桥发送，解析异常、业务失败与动作字段歧义均静默丢弃，请求保持原样。`content/bilibili.ts` 继续使用当前视频页 href，retraction 对齐 kernel 形状：`feedback_type="retraction"`、`retracted_action=<like/favorite>`、`signal_strength=0.2`。端点 fixture 按 bilibili-API-collect 公开记录构造，待真机验证 |
| tap 权威按动作粒度 DOM 抑制 | ✅ | `PlatformAdapter.tapAuthoritativeActions`（动作集合）取代旧 `strongSignalSource` 粗粒度标记：kernel 在 DOM 动作发射前（正向路径与 `aria-pressed` 撤销路径统一）检查该集合，命中动作 DOM 零发射，消除「网络提交 + DOM 点击」双计与「仅打开评论区 / 转发菜单即记事件」的假动作。X 声明 `{like,favorite,share,comment,retraction}`，B 站声明 `{comment,like,favorite,coin,retraction}`（interact tap 权威；覆盖 B 站 class `on` 无 `aria-pressed` 的撤销缺口），xhs 声明 `{like,favorite,retraction}`，未声明动作与非 tap 平台不变 |
| xhs 强信号 action tap（MAIN world） | ✅ | 小红书赞 / 收藏从「按钮文案匹配、图标按钮漏采」升级为网络层确定性认定。新 MAIN-world `src/main/xhs-action-tap.ts`（`world:"MAIN"`、`document_start`、匹配 xiaohongshu.com）观察写端点 `POST …/v1/note/like`→like、`/note/dislike`→retraction(取消赞)、`/note/collect`→favorite、`/note/uncollect`→retraction(取消收藏)，仅当响应业务成功（`success===true` 或 `code===0`，不变量 7b）才发，`postMessage`（`obc-xhs-action`，与 token sniffer 的 `obc-xhs-sniffer` 隔离）桥接到 `content/xhs/action-event.ts` 构造 like/favorite/retraction 事件，事件 URL 由 note_id 拼 `…/explore/<note_id>`，与后端 `sources/identity_keys.py` 的 note 键型互通（赞与其后的撤销折价同一批事件）。retraction 归一为 `feedback`（`retracted_action=<like/favorite>`、`signal_strength=0.2`）。端点形状按公开社区文档构造，待真实端到端验证 |
| 引导初始化 CTA | ✅ | v0.3.68：推荐 tab 未初始化时不再叫用户去命令行，而是给「开始初始化」面板：① 数据来源勾选（v0.3.118+ B 站默认勾选但可取消，与小红书 / 抖音 / YouTube / X / 知乎一样可选，至少保留一个；静态渲染秒开）+ 文案提示「使用某平台前先在当前浏览器登录该平台账号，勾选会同时开启该来源」；② 「开始初始化」按钮（点击驱动校验，不在加载时空等慢预检）。点击后置「检查中…」加载态并实时拉 `GET /api/init-status` 校验前置（LLM / embedding / 所选平台登录）：一个来源都没勾 → 提示「至少勾选一个数据来源」；勾选的小红书 / 抖音 / YouTube / X / 知乎会随 `POST /api/init` 作为本轮 opt-in 生效并 best-effort 写回 `sources.<platform>.enabled=true`；勾了 B 站但未登录 → 提示登录或取消勾选（未勾 B 站时不再要求 B 站登录）；前置未通过 → 展示前置清单 + 原因、按钮复位、**不**启动；全通过才调 `POST /api/init`（带所选 `sources`），订阅 `runtime-stream` 的 `init_progress/failed/completed`（+ 3s 轮询兜底）实时更新进度，完成后自动加载推荐 / 画像。其中 LLM / embedding 为严格真实探测（各发一次真实最小请求，超时 / 失败判未就绪）。v0.3.162+：向量模型行直接消费既有 `embedding_repair_running/completed/total`、`ollama_phase`、`embedding_pull_status` 与 `embedding_check`；拉取中渲染 1–99% 进度条和 phase 文案，可修复诊断渲染对应按钮，点击调用既有 `startEmbeddingRepair()` 并轮询 init-status 刷新，不增加后端字段。v0.3.168+：面板明确说明四阶段严格串行——完整画像保存后才开始内容发现、评估和推荐文案，耗时取决于平台数与历史量、不做预估；阶段 4 的细分 note 直接来自后端。普通完成代表已有 canonical 推荐可直接浏览，部分完成则保留后台补池 warning，不再合成前端 95% 二次等待。DOM 无关逻辑在 `popup/popup-init-control.js`（单测 `tests/init-control.test.ts`）。画像 / 画像编辑空状态文案改为指向推荐页初始化。详见 [init 模块文档](init.md) |
| 重新初始化 / 重建画像入口 | ✅ | 入口收敛原则（gui-init §4）：**已初始化后重新初始化入口只在设置页**。popup 通用 tab 新增「重新初始化 / 重建画像」字段（`#cfgReinitBtn` + `#cfgReinitStatus` + `#cfgReinitResetCognition` 复选框）：打开设置时拉 `GET /api/init-status` 显示当前状态（未初始化 / 已初始化 / 进行中），进行中禁用按钮；点击先二次确认（`window.confirm`，说明现有事件 / 收藏 / 对话历史保留、旧推荐池会清空重建、会消耗较多 AI 调用；勾选「同时清空旧认知观察与洞察」时确认文案追加说明并随请求带 `reset_cognition:true`），确认后调 `POST /api/init {force:true}`（`popup-api.startInit` 既有 force 参数），成功后关闭设置覆盖层、切到「推荐」tab 并复用既有 init 进度面板（`renderInitProgress` + `_startInitProgressPoll`）展示四阶段进度。复选框带 `data-settings-ignore-dirty`，不污染配置保存栏。推荐 tab 的「开始初始化」CTA 保持首跑专属、不出现 force。 |
| 头部响应式 + Star 按钮 | ✅ | side panel 默认窄宽（<460px）下头部保持**单行**（品牌左、4 个操作图标右、垂直居中）：隐藏装饰 eyebrow、状态徽标空间不足时紧凑换到标题下、图标压 28px（`.hero-actions button` 提高优先级压过靠后的 `.webui-button{32px}`），不再把图标右浮成空一截的第二行；≥460px 维持原样。功能键图标列下一行有**常驻 GitHub Star 按钮**（`.hero-sub` 内右对齐），做成大项目常见的 GitHub-Buttons 双段样式 `[🐙 Star | 数量]`：Octocat + 「Star」+ 实时 star 数。popup 只请求同源 `/api/project-stats`，后端统一处理 GitHub 的 12 小时持久缓存、ETag 和限流退避，插件 `localStorage` 继续缓存 12 小时；完全无缓存时只显示 `[🐙 Star]`，不再从浏览器产生 GitHub 403。点击仍打开仓库（直接 star 需 GitHub 认证，官方组件亦只跳转）。响应式断点用 chrome-devtools 实测 360/400/560px，断言在 `tests/popup-layout.test.ts` |
| 桌面 Web Star 引导 | ✅ | PC Web `/web` 顶部状态区新增常驻 GitHub Star CTA，文案为「好用求 Star」，沿用插件的 GitHub-Buttons 双段视觉：Octocat + CTA 文案 + 实时 star 数。`src/openbiliclaw/web/desktop/assets/js/app.js` 直接打开项目仓库，数量只从同源 `/api/project-stats` 获取并写入 `localStorage` 缓存 12h；GitHub 403 / 429、离线或异常由后端返回旧缓存或无数量的本地 200，页面不再直接访问 `api.github.com`。`1180px` 以下收起品牌副标题、状态文案和 CTA 文案，只保留图标 + 数量，避免桌面窄宽顶栏重叠。静态回归见 `tests/test_desktop_web_pool_status.py::test_desktop_web_shows_github_star_cta` |
| xhs 初始化画像任务 | ✅ | 后端可派发 `bootstrap_profile` 任务；`/api/sources/xhs/next-task` 会先把任务原子标记为 `in_progress` 再返回给扩展，避免多个浏览器实例重复领取同一个前台拉取任务；插件先打开小红书 `/explore`，滚动任务会以前台 tab 点击页面“我”入口进入 profile，再从 profile 页 state / DOM 解析收藏、点赞和小红书页面内显式浏览记录信号；显式启用 `max_scroll_rounds` 时会有限滚动，并用 `status="partial"` 分批回传给 `/api/sources/xhs/task-result`。插件按批次裁剪，后端再按任务不可变 payload 对 partial + final 的累计 canonical 结果执行 scope 白名单与 `max_items_per_scope`，避免重试或分批结果扩大任务预算 |
| xhs 来源关闭与风控熔断 | ✅ | `/api/sources/xhs/next-task` 在领取自动发现任务前动态检查 `sources.xiaohongshu.enabled` 与全局 scheduler；关闭后，已经排队的 search / creator / bootstrap 仍保留为 pending，但扩展不会再因它们打开页面。`content/xhs/risk-control.ts` 识别可见的安全验证、操作频繁和 429 页面，executor 只回传结构化 `rate_limited` 原因、不上传页面原文；后端据此持久化 1 小时平台冷却，冷却期间包括原生保存任务在内都不再领取。用户显式触发、且未处于风控冷却的原生保存不受 discovery 开关影响。 |
| 抖音初始化画像任务 | ✅ | 后端可派发 `bootstrap_profile` 任务；插件依次访问抖音发布 / 收藏 / 喜欢 / 关注 scope，当前账号只接受 `profile/self` MAIN bridge 正面确认（或同一 tab 的已确认缓存）；`#RENDER_DATA` 仅在显式登录时作未确认候选，常驻 tap 不从被动请求 URL 提取身份。本人查询携带网页端参数，随后只接纳本人账号 API 条目，成功、正常空列表和降级都不混入 DOM / 被动推荐卡片，并用 `partial` 分 scope 回传给 `/api/sources/dy/task-result`；身份 / 分页不完整时终态为 `degraded`。动态 fetch-tap 注入兼容 release/unpacked 两种资源根布局，依次尝试 `dist/main/dy-fetch-tap.js` 与 `main/dy-fetch-tap.js` |
| 扩展任务并发领取保护 | ✅ | XHS / 抖音 / YouTube 的 `/next-task` claim 使用短生命周期 SQLite 连接执行 `BEGIN IMMEDIATE`，避免多个 FastAPI threadpool 请求共享同一 connection 时出现嵌套事务错误 |
| 抖音搜索任务 | ✅ | 后端可派发 `search` 任务；插件用后台 tab 先打开抖音首页，在已登录页面里模拟搜索框输入 / 点击搜索，并等待 URL 进入 `/jingxuan/search/<keyword>` 等真实搜索结果路由；任务 debug 用 `ui_triggered` 表示已提交、`search_navigation_ok` 表示已进入结果页，避免把搜索建议或登录弹窗误报成成功搜索；随后被动收集页面自身搜索响应和渲染 DOM，回传 `dy_search` 候选供 CLI smoke 和正式 `dy-plugin-search` discovery 使用；MAIN-world fetch tap 兼容 `/general/search/single/`、`/search/item/` 和新版 `/general/search/stream/` chunked JSON；runtime 会把候选写入统一待评估池。单任务默认等待 180 秒，但同一 discovery cycle 共享一份等待预算；后端超时 / 取消会把任务原子写成 `failed + wait_timeout/wait_cancelled`，不会留下 pending storm。 |
| 抖音热点任务 | ✅ | 后端可派发 `hot` 任务；有真实 hot-board word 时复用搜索采集器，按该热词触发页面搜索、接收原生响应和 DOM，再映射为带 `sentence_id / hot_word` 的 `dy_hot` 候选。缺少热词时才保留 seed-related 路径。真实页面的热点词点击同样进入搜索页；单有 `group_id` 不能证明 related API 视频与热词相关。策略名 `dy-plugin-hot-related` 为兼容保留，runtime 继续写统一待评估池。 |
| 抖音首页推荐流任务 | ✅ | 后端可派发 `feed` 任务；插件用后台 tab 打开已登录抖音首页，滚动推荐流触发页面加载，再被动收集 feed 响应和渲染 DOM，回传 `dy_feed` 候选供 `dy-plugin-feed` discovery 使用；runtime 会把候选写入统一待评估池 |
| YouTube 初始化画像任务 | ✅ | 后端可派发 `bootstrap_profile` 任务；插件依次访问 `/feed/history`、`/feed/channels`、`/playlist?list=LL`，从 DOM 读取观看历史 / 订阅 / 点赞并用 `partial` 分批回传给 `/api/sources/yt/task-result`。`yt/task-executor.ts` 兼容新旧卡片布局：支持 shadow-root 递归、`yt-lockup-view-model` light DOM 类名（`a.ytLockupMetadataViewModelTitle` 等）和旧 `#video-title` / `#channel-name` / `img#img` 选择器 |
| 知乎事件拉取任务 | ✅ | 后端可派发 `bootstrap_events` 任务；插件在已登录知乎页面内读取最近浏览记录、收藏夹条目和个人动态点赞 / 收藏，回传 `/api/sources/zhihu/task-result`。扩展会用 `/api/v4/me` 自动识别当前用户，收藏夹优先走 favlists API，旧 `/collections/mine` HTML 路径仅作 fallback。动态点赞和动态收藏各自独立使用单分支上限，不互相抢额度。`openbiliclaw fetch-zhihu` 默认只把该链路当事件爬取 smoke，不写 memory，也不触发画像初始化；加 `--write-memory` 可把本次抓取写入本地 memory，加 `--rebuild-profile` 会写入后触发真实画像重建。guided init 勾选知乎 / `init --yes-zhihu` 会显式收集同类任务结果并把统一事件喂给首轮画像；后端任务 payload 显式带 `profile_update=true` 时，`task-result` 新增事件会走 memory + `ProfileUpdatePipeline` 增量路径。任务 tab 使用 `openbiliclaw_zhihu_task` 标记进入静默模式，只安装 executor，不启动普通行为采集，避免 smoke / init 拉取污染 `/api/events` |
| 知乎 discovery 任务 | ✅ | 后端可派发 `search` / `hot` / `feed` / `creator` / `related` 任务；插件在同一个已登录知乎任务 tab 中调用搜索、热榜、首页推荐、作者页和问题相关接口并回传 `zhihu_search` / `zhihu_hot` / `zhihu_feed` / `zhihu_creator` / `zhihu_related` 候选。归一化器会映射 answer / article / question 的标题、作者、摘要、URL 与点赞 / 收藏 / 评论指标；runtime `ZhihuDiscoveryProducer` 把这些候选以 `zhihu-search` / `zhihu-hot` / `zhihu-feed` / `zhihu-creator` / `zhihu-related` 写入统一待评估池，`openbiliclaw discover --source zhihu` 使用正式 producer 流程，`openbiliclaw discover-zhihu*` 可用于真实端到端 smoke。插件 side panel 设置页和桌面 Web 设置页都能编辑 `[sources.zhihu].source_modes` 与各分支预算；creator / related 在没有历史种子时会使用同轮 search / hot / feed 产出的作者页和内容 URL 兜底。discovery 任务不写 `/api/events`，也不触发画像初始化 |
| 知乎来源关闭拦截 | ✅ | `/api/sources/zhihu/next-task` 在领取自动任务前动态检查 `sources.zhihu.enabled` 与全局 scheduler / 增量总开关；关闭后，已排队的自动 bootstrap / discovery 任务不会再被领取，扩展不会因此打开知乎任务页。scheduler-owned 增量任务会被清理避免卡住其它来源，手动任务保持 pending，重新开启后恢复 |
| 后端 endpoint 可配置 | ✅ | 设置页保存 `http/https`、裸 IPv4 / 主机名与 `1-65535` 端口；旧存储自动迁移为 HTTP。非 loopback endpoint 保存前请求 `scheme://host/*` 可选权限（WebExtension API 无法跨浏览器限定端口），拒绝则不改缓存或存储；实际请求固定配置端口，公网 host 强制 HTTPS，WebSocket 自动派生 WSS |
| 后台 LLM 暂停配置 | ✅ | 设置页调度区提供「停止后台 LLM 请求」「关闭浏览器后停止后台」和断开宽限秒数，推荐页不再放运行时开关；后端通过 `/api/runtime-stream` presence 判断插件是否在线，空闲连接每 20 秒收到 `runtime.heartbeat`，浏览器 idle disconnect 会被 receive-side detector 及时清掉；桌面 Web 对关闭与异常统一进入重连态，不再把正常可恢复断线显示成永久断开 |
| 配置恢复与降级模式 UI | ✅ | popup API 会缓存最近一次成功的 `/api/config` 快照；设置页打开时如果后端离线但有缓存，会用缓存填表并显示离线时间；如果后端以 `degraded=true` 返回配置，会展示 blocking issues。降级后端精确放行插件共用的 `/api/config/probe-service`、`/api/config/discover-models` 与来源比例建议，因此测试实例/整链和获取模型会使用当前表单草稿真实执行，不再被启动失败的 active registry 连带返回 503；LLM probe 的客户端 timeout 为 125 秒，对齐后端有限 120 秒冷启动窗口。业务 hydration 在修复前保持阻断。有效配置保存后后端原地重建 runtime，插件立即读取可用状态；旧后端或异常 bootstrap 返回 `restart_required=true` 时仍显示重启兜底。 |
| 配置页面板结构隔离 | ✅ | popup 设置页的模型、平台源、调度、高级功能、通用和日志面板必须是 `settingsOverlay` 的同级节点；Linux.do / V2EX 来源卡片闭合后，离线且无缓存时仍能切换到通用等静态表单，不会因隐藏的平台源面板而显示空白。`extension/tests/popup-settings.test.ts` 固定来源卡片的闭合结构。 |
| Side Panel 全局可见性与覆盖层焦点 | ✅ | 底部「最近发生的事」在推荐、内容库、画像三个一级 Tab 显示，对话 tab 隐藏；展开历史按 `dvh` 在 72–360px 内自适应并内部滚动。设置、消息和手机二维码使用 modal 语义；打开时背景 shell 子节点进入 `inert` 且对辅助技术隐藏，Tab 留在覆盖层内，Esc / 返回按钮关闭后恢复到原触发控件。停用来源卡面退出键盘顺序并标记 `aria-disabled=true`，其启用开关仍保留可操作。 |
| 配置后台应用回执 | ✅ | `PUT /api/config` 持久化成功后统一立即返回 `202 apply_state="queued"`；popup 显示 amber“已进入后台应用队列”，连续保存由后端合并为最新修订，不再等到 60 秒 AbortError 才给不确定提示。最终 `config_reloaded` 刷新数据，`config_reload_failed` 显示已恢复 last-good 的红色回执；`popup-api.requestJson()` 的 60s AbortController 仍作为旧后端或异常网络兼容兜底。后端安全 drain 上限仍为 25 分钟；待聊「打开」的 1/2/3/5 秒退避契约不变。 |
| OpenAI 认证方式配置 | ✅ | 设置页 OpenAI provider 区域可选择 `API Key` 或 `Codex OAuth`，保存时把 `[llm.openai].auth_mode` 纳入 `/api/config` payload；后端仍负责 Codex token 导入、域名限制和配置校验 |
| 版本与更新面板 | ✅ | 设置页调度 tab 的“版本与更新”读取 `/api/update-status` 展示后端当前 / 最新版本、状态、上次检查和错误；`github_rate_limited` / `github_unreachable` / `no_backend_tag_yet`、`dirty_worktree`、`untrusted_remote`、`branch_not_fast_forwardable` 等稳定 reason 会映射成本地化提示，避免把后端错误 key 直接露给用户。`install_mode="git"` 且发现 `backend-v*` 更新时才显示“立即应用”；`install_mode` 为空或未知时不会走自动应用分支，避免把安装方式不明的后端误当 AI / 源码安装处理。点击后若 `/api/update/apply` 被后端安全守卫以 409 拒绝，popup 会用响应体刷新状态卡并在 toast 里显示具体阻断原因，再重新读取 canonical update status，避免继续停留在旧的 `update_available` 视图。`install_mode="frozen"` 或最新 tag 为 `desktop-v*` 时只显示“前往下载新安装包”，让安装包用户去 GitHub Release 下载新安装包覆盖安装，不会误触源码快进。`popup-helpers.normalizeRuntimeStatus()` 同时保留 `/api/runtime-status` 中的 `current_version`、`latest_remote_version`、`backend_update_state` 等自动更新摘要字段，避免 runtime 状态归一化时丢失后端版本信息。 |
| 语义去重未启用提示 | ✅ | v0.3.54+ 推荐页启动时读 `/api/health.embedding_ready`，为 `false` 时在推荐列表上方显示可关闭横幅（`maybeShowEmbeddingBanner`）；「一键启用本地 Ollama」按钮 PUT `/api/config` 写入 `embedding.provider=ollama, model=bge-m3` 热加载，再复检 health，仅当 `embedding_ready` 翻 `true` 才收起横幅，否则提示去跑 `ollama serve` / `ollama pull bge-m3`。本会话内关闭后不再打扰（`sessionStorage`）。v0.3.97+ 横幅决策抽到 `popup-embedding-banner.js`（`shouldShowEmbeddingBanner`），并在面板重新可见 / 获焦时复检（`installEmbeddingBannerAutoRefresh`）——配合后端实时探活，embedding 修好后无需重开面板横幅即自动消失（此前 `maybeShowEmbeddingBanner` 仅面板打开时跑一次，常驻 side panel 会长期残留旧横幅）。v0.3.97+ 同时修复横幅**根本无法隐藏**的 CSS bug：`.embedding-banner { display: flex }` 盖过 UA `[hidden] { display: none }`（同优先级，author > UA），`banner.hidden = true` 形同虚设、横幅无视 `embedding_ready` 常驻——新增 `.embedding-banner[hidden] { display: none }` 守卫修复。v0.3.155+ 启用按钮升级为一键修复：配置写入后 health 仍未就绪时改调 `POST /api/embedding/repair`（后端分类原因并自动 `ollama pull` 缺失 / 损坏的 bge-m3），按钮轮询 `GET /api/embedding/repair` 实时显示「拉取中 N%」（关面板下载继续，横幅自动刷新兜底收尾）；`not_running` / `unsupported_provider` / 远程 403 / 旧后端 404 各有明确提示不再一律「请确认 ollama serve」。初始化清单向量模型行 hint 也改为展示 `embedding_check` / `embedding_detail` 的分类原因（`describeEmbeddingHint`，后端 detail 优先、按码文案兜底、旧后端回落原通用文案）；同批修复 popup 对硬性向量前置的矛盾展示——REASON_TEXT 补上 `embedding_not_ready`（此前独缺，被拦只显示通用「以下条件未满足」），清单向量模型行改为跟随 `embedding_required`（required → `hard:true`、标签「向量模型可用」、hint 不再说「也能初始化」），与 setup / 桌面 Web 行为对齐 |
| 跨平台行为动作采集 | ✅ | B 站、小红书、抖音、YouTube 和 X 均通过 `PlatformAdapter` 识别统一动作：`like/favorite/comment/share/follow` 等按平台能力映射；`dislike` 永远经 `normalizeActionSignal()` 规范为 `feedback` 事件，metadata 带 `feedback_type=dislike` 与 `reaction=thumbs_down`。真实 DOM 点击会从内部 `span/svg` 向上归因到最近的按钮 / 链接 / 带 `aria-label` 的动作元素，避免真实站点嵌套按钮漏识别分享、关注等强信号。后台 buffer 把 `feedback/follow/share/view` 和带 dwell metadata 的 `click` 视为即时 flush 信号，高频 `scroll/hover/snapshot` 仍缓冲去重 |
| 动作关键词守卫与点踩切换追踪（issue #205） | ✅ | 平台适配器只在「短控件标签」上匹配动作关键词：中文平台（bilibili/douyin/zhihu）对 textContent 与 aria-label/title 统一加 ≤8 字符上限（真实控件标签最长 6 字），className 按 token 匹配；英文平台（youtube/reddit）把动词锚定到真实控件——YouTube 控件 aria-label 是动词开头（"Like this video…"/“不喜欢此视频”），结果卡片则是「标题 by 作者」句式，故 aria 用动词前缀匹配、卡片文案长度封顶（12 字符，容纳 "Subscribe"）；Reddit 投票只认 aria/class 锚定的 downvote/upvote，标题里的独立词不再触发。修复前在真实 bilibili.com 与 youtube.com 上点击标题含敏感词的普通视频卡片都会被误记为点踩（#200 只限制了 textContent）。DOM 点踩无 pressed 态可读，kernel 按「同控件奇偶点击」区分点踩与取消点踩（偶数次记为 `retraction`），10 分钟无操作后重新计数，连点不再放大负信号。以上规则均在真实站点端到端 A/B 验证：bilibili 搜索页旧 3/新 0 误报，YouTube 结果页旧 3/新 0 误报，YouTube watch 页真实 dislike 控件（aria=不喜欢此视频）正向采集正常 |
| 扩展捕捉 E2E 自检 | ✅ | 本机后端可通过 `/api/extension/e2e/run` 向已安装插件投递 `extension_e2e_run`，插件打开 / 复用抖音、小红书、X 标签页并执行白名单 DOM 操作，再由后端按运行窗口校验真实 `/api/events` 入库结果。复用同域 tab 时会先归位到平台入口，避免旧 404 / modal / 图片预览页污染测试；content executor 不直接发送 `BEHAVIOR_EVENT`，确保测到的是真实捕捉链路；会改变状态的动作需要显式 `allow_state_changing=true` |
| 发现候选互动指标 | ✅ | 小红书被动采集、抖音 DOM 兜底与 MAIN-world fetch tap 会在候选 metadata 中尽量携带 `view_count` / `like_count` / `collect_count` / `comment_count` / `share_count`。指标解析使用共享 `metric-count.ts`，兼容 `1.2万`、`3k`、`1,234` 和带中文标签的文本；插件只读取页面已渲染或站内响应里已有的计数，不为补指标额外打开详情页。后端会把这些字段写入 `discovery_candidates`，进入统一 discovery evaluator。 |
| 对话历史自动定位 | ✅ | `popup/popup.js` 的 `scrollChatMessagesToBottom()` 统一处理聊天历史滚动：历史 hydrate、追加用户/助手消息、thinking 占位替换，以及从其他 tab 切回「对话」时都会把 `.chat-messages` 滚到最新 turn；切 tab 场景额外用下一帧滚动覆盖 hidden 容器恢复布局后的高度变化 |

### 公开 Web URL 探测边界

Popup 的公开 Web 探测只是本地后端 authoring UI：它通过已有的 authenticated API client 向
`POST /api/sources/web/probe` 发送 trim 后的 `{url}`，以 65 秒客户端 deadline 覆盖后端最高
60 秒预算。它不在目标网站运行 content script，不创建 Web browser task，不读取 Cookie，也不为
任意站点申请 host permission；exact-origin HTTP、robots、DNS pin 与 parser 都由本地后端负责。

候选标题、说明和样例一律以 `textContent` 渲染，只有无 userinfo 的安全 `http(s)` URL 才可成为
外链，并使用 `noopener`。serial/stale-input fencing 防止较早响应覆盖新输入。「采用此方案」只把
草稿写入既有 recipe 表单并提示仍未保存；只有用户另点「添加网站」才调用创建 API。移动 Web
没有来源设置面，因此不提供独立 probe 或 recipe CRUD 表单；移动「聊一聊」仍可通过共享 Agent 工具与审批卡新增 Web 来源，并展示其推荐卡。

### 初始化防假卡死反馈

初始化已结束但首轮 discovery 失败时，popup 消费 runtime-status 的 `discovery_failure_message`，显示「内容发现未完成」、画像已保存及检查来源连接后重试内容发现的下一步，不把初始化留下的行为信号计数当作「正在补货」。正常空池、真实运行中、失败、后续成功与已有推荐分别渲染；pool 进展与推荐空态保持同一语义，失败摘要标注「补货状态」而非「最近主题/现在在忙」。桌面和移动 Web 同样保留该字段，刷新流事件会立即切换运行/失败/恢复状态，而不是等待旧错误提示自然消失；未实际执行的刷新不得清除首轮失败。Instagram 手动恢复使用 `openbiliclaw discover --source instagram --force`；不承诺「换一批」会强制重跑 Instagram 任务。

popup 对 init-status / start / cancel 分别使用 45s / 60s / 15s deadline，并在 run 活跃时显示取消按钮。`popup-init-control.js` 分开跟踪 `last_heartbeat_at` 与 `progress_sequence/last_progress_at`：后台 owner 在线但当前步骤尚无结果时明确说明仍在等待，heartbeat 也停止才提示可能断开。`mode=indeterminate` 使用流动条 + 已用时，不显示虚假百分比；轮询失败保留最后进度并展示连接异常。`running` 优先于 `initialized`，阶段 3 画像已保存、阶段 4 尚未结束时不会提前跳完成页。

## 目录结构

```text
extension/
├── manifest.json
├── manifest.firefox.json
├── package.json
├── scripts/
│   ├── build.mjs
│   ├── package.mjs
│   ├── package-firefox.mjs
│   ├── sign-firefox.mjs
│   └── chrome-webstore-upload.mjs
├── popup/
│   ├── popup.html
│   ├── popup.js
│   ├── popup-autostart-control.js
│   ├── popup-connection-poller.js # popup HTTP / runtime-stream 三态协调与离线 /api/ping 重探测
│   ├── popup-saved-sync.js
│   ├── popup-helpers.js    # popup 纯函数：runtime 状态归一化、探针 key / stale 过滤等
│   └── shared/             # ⚠️ 构建产物，已 gitignore，勿提交
│       ├── dialogue-confirmation.js # 卡片 / 待聊 / durable turn 共享语义
│       └── source-status.js         # 来源状态共享语义；均由 build.mjs 从 web/shared/ 复制
├── src/
│   ├── background/
│   │   ├── buffer.ts
│   │   ├── cookie-sync.ts     # Cookie 同步 + 小红书 / 知乎 / Linux.do 布尔登录态（重试 alarm 按平台隔离）
│   │   ├── e2e-runner.ts      # 后端驱动的真实标签页 E2E 捕捉自检 runner
│   │   ├── bili-task-dispatcher.ts # B 站搜索兜底任务轮询 / 后台 tab / 结果回传
│   │   ├── zhihu-task-dispatcher.ts # 知乎 bootstrap_events/search/hot/feed/creator/related 任务轮询 / 前后台 tab / 结果回传
│   │   ├── reddit-task-dispatcher.ts # Reddit bootstrap/search/hot/subreddit/related 任务轮询 / 后台 tab / 结果回传
│   │   ├── linuxdo-task-dispatcher.ts # Linux.do bootstrap/search/hot/feed/creator/related 任务轮询 / 隔离 tab / 结果回传
│   │   └── service-worker.ts
│   ├── content/
│   │   ├── e2e-executor.ts    # 只执行白名单 DOM 操作，不直接伪造行为事件
│   │   ├── kernel.ts          # 平台无关的 DOM 观察 + 事件派发
│   │   ├── metric-count.ts    # 可见计数文本解析：1.2万 / 3k / 1,234 / 带标签文本
│   │   ├── bilibili.ts        # B 站 entry point，挂载 bilibiliAdapter
│   │   ├── bili/
│   │   │   └── task-executor.ts # B 站搜索页 DOM 结果解析与 BILI_TASK_RESULT 回传
│   │   ├── douyin.ts          # 抖音 entry point，挂载 douyinAdapter、fetch tap 与 task executor
│   │   ├── dy/
│   │   │   ├── bootstrap.ts   # 抖音 bootstrap scope 结果聚合与 partial payload
│   │   │   ├── dom-extractor.ts # 抖音页面 DOM 兜底解析
│   │   │   └── task-executor.ts # 抖音后台任务在页面内的执行入口
│   │   ├── xiaohongshu.ts     # 小红书 entry point，挂载 xiaohongshuAdapter
│   │   ├── youtube.ts         # YouTube entry point，挂载 youtubeAdapter 与任务 executor
│   │   ├── zhihu.ts           # 知乎 entry point，挂载 zhihuAdapter 与任务 executor
│   │   ├── reddit.ts          # Reddit entry point，挂载 redditAdapter 与任务 executor
│   │   ├── linuxdo.ts         # Linux.do entry point；普通页挂 adapter，task tab 只挂 executor
│   │   ├── yt/
│   │   │   └── task-executor.ts # YouTube bootstrap scope DOM 解析与回传
│   │   ├── zhihu/
│   │   │   └── task-executor.ts # 知乎浏览记录 / 收藏夹 / 动态条目 / discovery 候选读取与回传；长数字 ID 按字符串保真解析
│   │   ├── reddit/
│   │   │   ├── task-mode.ts      # Reddit 任务 tab 标记识别
│   │   │   └── task-executor.ts  # Reddit 同源 JSON bootstrap/search/hot/subreddit/related 读取与归一化
│   │   ├── linuxdo/
│   │   │   ├── task-mode.ts      # Linux.do 任务 tab 稳定 query marker 隔离（兼容旧 hash）
│   │   │   └── task-executor.ts  # Linux.do 同源只读 JSON、分页、归一化与结构化错误
│   │   └── xhs/
│   │       ├── action-event.ts # xhs-action-tap 消息 → like/favorite/retraction 事件（纯，可测）
│   │       ├── bootstrap.ts   # 初始化画像任务的 state / DOM 解析 helper
│   │       ├── passive.ts     # 小红书被动 URL / note metadata 采集
│   │       ├── selectors.ts   # note-card DOM selector 单一来源（passive + bootstrap + task 共用）
│   │       └── task-executor.ts # 后台任务在页面内的执行入口
│   ├── main/
│   │   ├── bili-interact-tap.ts  # MAIN-world B站弹幕/评论 + 赞/收藏/投币/撤销 tap
│   │   ├── dy-fetch-tap.ts       # MAIN-world 抖音 fetch tap + API harvester
│   │   ├── x-graphql-tap.ts      # MAIN-world X GraphQL tap（点赞/收藏/转发/回复/撤销）
│   │   ├── xhs-action-tap.ts     # MAIN-world xhs like/dislike/collect/uncollect tap（强信号）
│   │   └── xhs-token-sniffer.ts  # MAIN-world fetch/XHR sniffer，捞 xsec_token
│   └── shared/
│       ├── backend-endpoint.ts # 共用后端 origin / apiUrl() / wsUrl() + chrome.storage 持久化 endpoint
│       ├── behavior.ts        # createBehaviorEvent / DOM snapshot kernel / isTapAuthoritativeAction
│       ├── e2e.ts             # E2E request / result / action 类型与超时常量
│       ├── text-sanitize.ts   # sanitizeUserText：评论/弹幕正文截断 200 + 剥离 category-C
│       ├── types.ts           # BehaviorEvent + PlatformAdapter（含 tapAuthoritativeActions）接口
│       └── platforms/
│           ├── bilibili.ts    # bvid 提取、卡片选择器、动作关键字
│           ├── douyin.ts      # aweme_id 提取、卡片选择器、动作关键字
│           ├── twitter.ts     # tweet_id 提取、卡片选择器、动作关键字
│           ├── xiaohongshu.ts # note_id 提取、卡片选择器
│           ├── youtube.ts     # video_id 提取、卡片选择器、动作关键字
│           ├── zhihu.ts       # question / answer / article ID 提取与动作关键字
│           ├── reddit.ts      # Reddit post/comment URL、subreddit 与动作关键字
│           └── linuxdo.ts     # Linux.do topic ID / page type / content selector
└── tests/
    ├── collector-helpers.test.ts
    ├── dist-module-specifiers.test.ts
    ├── manifest-assets.test.ts
    ├── popup-helpers.test.ts
    ├── linuxdo-task-dispatcher.test.ts
    ├── linuxdo-task-executor.test.ts
    ├── linuxdo-task-mode.test.ts
    └── service-worker-buffer.test.ts
```

## 当前能力

### 聊天风格选择

移动 Web 在现有角色入口中显示当前角色与风格，选择面板分“聊天风格 / 功能角色”，
保留 320px 的可用空间，模板卡片自然行高并在面板内滚动；插件有独立风格按钮和
不透明背景的原生 dialog。两端读取
`GET /api/chat/personas` 的六个模板和同题示例，通过
`PATCH /api/chat/sessions/{id} {persona}` 写入 `metadata.persona`。不额外写 localStorage
或全局配置。选择成功从新消息生效；保存等待期间避免抢先发送，失联提示未确认保存，
切会话后的晚返回只更新来源会话。目录加载失败可重试，不影响原有聊天。

连接状态由离线转为可达且当前在对话页时，popup 补读现有
`GET /api/chat/skills`、`GET /api/chat/personas`、`GET /api/chat/sessions`；
不会等用户重新切 Tab，也不会在 online/degraded 之间反复读取目录。

### 蓝鱼实验室设置（popup）

设置浮层新增「养蓝色大肥鱼」Tab（`popup/popup-fish.js`，ES module，复用
`popup-api.js` 的 `requestJson` 以继承可配置后端地址 / 会话令牌 / 超时）。面板与桌面 Web
对接同一组 `/api/fish/*` 接口：开关、只预览、独立小号 Cookie、可编辑人设 / 规矩 / 可选受众
（只回哪类人）、配额、预览一轮 / 发一轮、最近账本。

该面板的输入都带 `data-settings-ignore-dirty`，不会把弹窗全局保存条标脏；保存走面板自己的
按钮，鱼的 Cookie 与实验室字段不经过 `PUT /api/config`。

### 聊一聊会话隔离与断线恢复

移动 Web 与 popup 的 `streamAgentChatTurn()` 只有收到终端 `done` 才成功返回；
仅收到 `final` 后 EOF 会作为连接中断处理，由 durable 历史恢复真实终态。
popup 仅在明确 503 时回退旧聊天端点，普通网络中断继续轮询原 agent turn，
恢复时使用该 turn 保存的 `session_id` / `payload.agent_skill`。

两端历史请求保存会话和请求代次，切换会话立即发起新快照，迟到的旧响应不覆盖
当前会话。popup 的迟到流事件和 turn 更新也按来源会话过滤；移动 Web 旧流结束
不会解锁另一个仍在回复的会话。角色选择仍按会话保存，当前回合完成不撤回下一回合的选择。

`switchSession()` / `switchPopupChatSession()` 更换会话 ID 前保存输入框实时值，
同步恢复目标会话的草稿后再加载历史；不新增 API 或本地持久存储。这样未发送文字不会
随切换混入另一段对话。草稿只属于当前客户端页面，刷新后的权威历史仍由服务端恢复。

移动端 `renderAgentOverlays()` 重绘会话抽屉前记录当前改名输入，仅在会话 ID 相同
时恢复草稿、焦点和选区；“改名”操作聚焦重建后的新节点。保存仍用现有会话 PATCH。
新增浏览器回归 `tests/test_mobile_chat_session_controls_e2e.py`，连接恢复回归位于
`extension/tests/popup-chat-personas.test.ts`。真实三端操作见
[三端逐项复验](../testing/2026-09-30-chat-three-surfaces-e2e.md)。

回归入口：`tests/js/chat-agent-stream-integrity.test.mjs` 和
`tests/js/chat-session-isolation.test.mjs`，通过实际 API 读流与三端交互函数验证
提前 EOF、会话切换竞态、迟到消息与角色隔离。
其中草稿用例覆盖新会话空输入、切回恢复和清空/发送后不复活；三端真实交互见
[9 月 30 日完整复查](../testing/2026-09-30-chat-comprehensive-e2e.md)。

共享 `captureApprovalDrafts(root)` / `restoreApprovalDrafts(root, drafts)` 在重绘前后
保留正在编辑的审批拒绝输入（DOM 节点、内容、焦点），适用于待审批列表与过程卡；
`tests/js/chat-approval-drafts.test.mjs` 覆盖草稿保留与终态优先。

移动 Web 的乐观消息带 `scope=chat` 和创建时间，使用同一历史选择器即可立即显示在
记录末尾；流完成直接填充 `reply`，随后历史刷新只校准持久化状态。`mountChatShell()`
保留已挂载的输入框，回复和卡片刷新不重建正在编辑的 textarea，也不重置选区。
历史刷新在实际渲染时读取当前滚动位置，不用请求前的旧位置覆盖期间的阅读或发送操作。
`syncChatViewport()` 同时响应 `visualViewport` resize/scroll、窗口 resize 和焦点变化；
键盘压缩可视区时按实际高度布局，收起品牌栏和底部导航，待确认/待审批仍可操作。
空审批面板遵循 `hidden`，不再占用一行。普通尺寸不改变布局，缩放手势不视为键盘。
360px 及以下缩小顶部状态区的内部间距，保留 44px 按钮，避免“在线”被挤成两行。
回归入口：`tests/js/mobile-chat-experience.test.mjs`；真实浏览器验收包含 390×844、
320×568 与 400px 可视高度，不等同于 iOS 实机键盘验收。

### `content/kernel.ts`

负责内容脚本侧采集：

- 点击与搜索
- 视频 `view` / `pause` / `seek`
- 页面快照 `snapshot`
- 滚动 `scroll`（页面滚动与内部 feed / modal 滚动容器都会捕捉）
- 卡片停留 `hover`
- 评论 / 点赞 / 投币 / 收藏 / 分享 / 关注 / 不感兴趣意图事件
- 动作点击会在 document capture 阶段先记录，再定位到最近的按钮 / 链接 / `aria-label` 节点，把外层文案交给平台 adapter 识别；真实站点里点中按钮内部图标或文字节点，或平台自己的 React handler 阻断冒泡，也能归因到外层动作

同时支持 SPA 导航感知，在 URL 变化时重新发送快照并重绑视频监听。B 站 / 抖音 / YouTube 会绑定 `<video>` 产生 `view/pause/seek` 与视频停留 click；小红书和 X 当前按页面能力跳过视频监听。

### `background/task-tab.ts`

`createTaskTab(createProperties: chrome.tabs.CreateProperties): Promise<chrome.tabs.Tab>`
供自动任务打开标签页使用。它始终先创建空白页并等待浏览器确认静音，再加载调用者指定的 URL；
返回目标导航后的 tab（原本就是空白页时返回静音后的 tab），保留 `active` 等创建选项。
无法取得 tab ID、静音失败或导航失败都会 reject；已知 ID 的失败 tab 会尽力关闭。
各 dispatcher 按既有创建失败协议回传终态，不为继续取数而退回有声播放。

Chrome 不支持在 `tabs.create` 传 `muted`，必须将静音放在目标导航之前。
静音仅抑制声音，不阻止站点内部播放或内容提取。抖音 `ensureDyTaskRecovery()`
会在恢复自建任务页时重申静音；失败先关页，再提交 `task_tab_mute_failed`，
即使后端暂时不可达也不继续保留有声页面。普通用户页不在此恢复范围。

### `service-worker.ts`

负责后台缓冲与上报：

- 接收内容脚本事件
- 高频事件去重
- 强信号行为优先 flush；`feedback/follow/share/view` 以及带 `watch_seconds` / `video_duration_seconds` / `dwell_source` 的 `click` 会尽快上报
- `chrome.alarms` 周期性批量发送
- 发送失败时把事件回填到缓冲区
- **缓冲持久化（MV3 SW 回收防丢）**：事件缓冲由 `buffer.ts` 持有并以 awaited 写穿方式镜像到 `chrome.storage.local`（key `obc_event_buffer`，无 debounce——挂起的 `setTimeout` 会随 SW 一起被杀）；强信号在网络 flush 开始前就已落盘。SW 冷启动经模块级 `bufferReady()` init gate 恢复镜像事件（所有触碰缓冲的入口先 await 它），内存与镜像合计仍受 `BUFFER_MAX_SIZE` 约束，超限丢最老并记日志
- **event ID 随 durable buffer 一起恢复**：buffer 在入队/恢复时 trim 既有 `event_id`，缺失时生成一次并写回事件对象；flush 失败、全量 `not_initialized` parking、MV3 worker 回收后的重放都保留同一值。后端不再接受缺 ID 的 `/api/events` item，因此任何新增 producer 都必须在进入 buffer 前或由 buffer normalization 补齐稳定 ID
- **事件来源归属随事件持久化**：平台适配器写入 `source_platform`，内容适配器把 `content_id` / `bvid` / `note_id` 等稳定身份放入 metadata；后端按“显式来源 → metadata → 规范 URL → B 站兼容默认”统一解析，把平台、内容 ID 和 `source_confidence` 提升到 `events` 顶层列，同时保留 metadata 兼容镜像。旧插件或省略来源的事件若带有 X / YouTube 等规范 URL 会被标记为 `inferred`；真正没有足够证据的兼容事件才是 `legacy_unknown`，不会被撤回逻辑当作精确平台证据
- **`not_initialized` 停车场**：后端未初始化时整批事件不再消费即弃，而是移入 `obc_parked_events`（上限 500 条 FIFO、48h TTL），后续任一次成功 flush 会按原顺序 drain 回缓冲队首补发——浏览行为类事件（dwell/click）不再在初始化前永久丢失
- flush 成功后检查一次待发通知
- 缓冲为空时也会周期轮询高置信通知
- 每次 service worker 冷启动都会启动 B 站 / 抖音 / X / Reddit Cookie 同步，并上报小红书 `web_session`、知乎 `z_c0` 与 Linux.do `_t` 的登录布尔态；Linux.do 不上传 Cookie 值。如果已配置后端暂时不可用，会通过各平台独立 `chrome.alarms` 快速重试，成功后恢复小时兜底刷新
- 会启动知乎任务轮询；收到 runtime stream 的 `zhihu_task_available` 后立即打开带 `openbiliclaw_zhihu_task` 标记的知乎任务 tab。`bootstrap_events` 初始化 / 事件 smoke 使用前台 tab，会把浏览记录、收藏夹和个人动态条目回传到 `/api/sources/zhihu/task-result`；只有后端任务 payload 显式带 `profile_update=true` 时，新增条目才会由 API 自动写入 memory 并进入增量画像 pipeline。`search` / `hot` / `feed` / `creator` / `related` discovery 使用后台 tab，并把知乎候选分别回传为 `zhihu_search` / `zhihu_hot` / `zhihu_feed` / `zhihu_creator` / `zhihu_related`。任务 tab 不启动普通 `startCollector`，因此 CLI smoke、guided init 和 discovery 任务不会额外写入 `/api/events`
- 会启动 Reddit 任务轮询；收到 runtime stream 的 `reddit_task_available` 后立即打开 / 复用带 `openbiliclaw_reddit_task` 标记的 Reddit 任务 tab。`bootstrap_events` 会先读 `/api/me.json`，再用当前浏览器的 `reddit.com` 登录态读取 saved、upvoted 和 subscribed subreddit，回传 `reddit_saved` / `reddit_upvoted` / `reddit_subscribed` 初始化信号；`search` / `hot` / `subreddit` / `related` discovery 则读取同源 `.json` endpoint，回传 `reddit_search` / `reddit_hot` / `reddit_subreddit` / `reddit_related` 候选到 `/api/sources/reddit/task-result`。dispatcher 在 tab load 后会对 content script listener 做短重试，吸收真实页面 complete 早于 isolated script 注册的时序抖动；service worker 冷启动和热 reload 后会在顶层启动 Reddit poll alarm，避免只靠 `onInstalled/onStartup` 导致新来源不轮询
- 会启动 Linux.do 任务轮询；收到 `linuxdo_task_available` 后打开带稳定 query marker 的 `https://linux.do/?openbiliclaw_linuxdo_task=1` task tab。`bootstrap_events` 使用前台 tab 并先 GET `/session/current.json` 正面确认当前 username，再读 bookmarks / likes / read history；五种 discovery 使用后台 tab。任务模式只安装 executor，不运行普通 collector；结果只包含归一化 topic rows 与结构化错误，经 authenticated `/api/sources/linuxdo/task-result` 回传
- 扩展账号周期回拉由 `source_incremental_enabled=false` 全局默认关闭，且每个来源的 `sources.<slug>.incremental_enabled` 也默认关闭；关闭时后端不会检查 presence、预排账号任务、打开或切换标签页。只有总开关改为 `true`、对应来源开关也改为 `true`，且画像就绪、guided init 空闲、runtime-stream presence 在线时，才会按配置周期复用现有 XHS / 抖音 / YouTube / 知乎 / Reddit / Linux.do / V2EX / TikTok bootstrap scope。八源全局串行并继续走现有 dispatcher、登录态和 task-result 协议，不新增权限或抓取范围。这是“已安装扩展在线周期回拉”，不是后端绕过浏览器登录态的账号同步。抖音仍以 `douyin_incremental_hours=0` 逐源关闭；手动初始化 / 拉取和后台 discovery 不受影响。微博不参加周期回拉；GitHub 不创建任何扩展任务，始终使用后端官方 REST
- 以 `client=background` 连接 `/api/runtime-stream` 后，后端先发送各浏览器登录态同步请求；Linux.do 的 `linuxdo_login_state_sync_requested` 只读取 `_t` 存在性并回传 bool。如果 `[sources.twitter].enabled=true`，还会收到 `x_cookie_sync_requested`，立即把当前 `x.com` 的 `auth_token` / `ct0` Cookie 回传到 `/api/sources/x/cookie`；B 站与抖音也保留各自 Cookie 请求。小红书 / 知乎 / Linux.do 由 startup、`cookies.onChanged` 和独立小时 alarm 兜底。同步请求只在用户配置的 OpenBiliClaw 后端与扩展间传递，不会为刷新配置页打开或请求平台页面。后端也把这条 WebSocket 作为 extension presence 信号
- 以 `client=background` 连接 `/api/runtime-stream` 后，后端先发送 `xhs_login_state_sync_requested` / `zhihu_login_state_sync_requested`，扩展只读取 Cookie store 并上报两个布尔心跳；如果 `[sources.twitter].enabled=true`，还会收到 `x_cookie_sync_requested`，立即把当前 `x.com` 的 `auth_token` / `ct0` Cookie 回传到 `/api/sources/x/cookie`，覆盖后端重启或 WebSocket 重连前已经发生的浏览器 Cookie 变化；如果本地缺少 B 站 Cookie，还会收到 `bilibili_cookie_sync_requested`；如果 `[sources.douyin].enabled=true` 且缺少抖音 Cookie，会收到 `douyin_cookie_sync_requested`；`[sources.tiktok].enabled=true` 且缺少 TikTok Cookie 时会收到 `tiktok_cookie_sync_requested`（访客身份合法，扩展未登录 tiktok.com 时静默跳过）。小红书 / 知乎另由 startup、`cookies.onChanged` 和独立小时 alarm 兜底，X 也保留 startup、变更监听和小时 alarm 兜底。所有同步请求只在本机后端与扩展间传递，不会为刷新配置页打开或请求平台页面。后端也把这条 WebSocket 作为 extension presence 信号：连接建立时允许后台 LLM 工作，最后一个连接断开后进入 `extension_disconnect_grace_seconds` 宽限；服务端 reader 会主动 `receive()` 检测 idle disconnect，避免浏览器断开后 presence 卡住
- 收到 `extension_e2e_run` 后会调用 `background/e2e-runner.ts`：按目标平台打开或复用标签页，复用时也会导航到平台稳定入口，等待页面 ready，再向 content script 发送 `OBC_E2E_EXECUTE`；runner 会先等待捕捉 buffer settle 并 flush，再把执行结果 POST 到 `/api/extension/e2e/result`，sendMessage / tab load / 整体运行都有独立超时，避免单个平台页面卡住整个后端请求
- generic event 若请求 `favorite` / `bookmark` mutation，runner 在打开 tab 前固定拒绝并且不发送 `OBC_E2E_EXECUTE`；即使同时塞入有效 envelope 也不放行。这是刻意的关联 fence：通用入口页 DOM runner 无法把授权的 `content_id` / target 绑定到将要点击的元素。只有 backend 发布的 dedicated event（空 generic platforms/actions + exact `native_save_authorization`）会调用单一 `/api/saved/{action}/sync`，轮询同一 durable task 并以 exact item/resolved action/target 关联后构造 six-field callback
- Firefox 的 `manifest.firefox.json` 单独声明扩展页 CSP，使已配置的本机明文 HTTP 与 `/api/runtime-stream` WebSocket 使用同一个回环后端。此策略不放行其它主机上的明文连接，不要求修改浏览器的全局偏好或添加证书例外；跨机器连接使用 HTTPS/WSS。
- 连接 `/api/runtime-stream` 之前会先 HTTP `GET /api/ping`（2 秒超时）做一次活性探针，仅在后端可达时再 `new WebSocket(...)`。这样 fresh-install 用户先装扩展、后启动后端时，`chrome://extensions` 不会被浏览器层 WebSocket 失败计入「错误」徽标；探针失败后按固定 1 秒间隔继续重试，直到后端可达。探活不再打 `/api/health`：health 会同步等一次 embedding 实探（冷缓存可达数秒），2 秒预算下会把健康但冷启动的后端误判为掉线；`/api/ping` 返回 404（旧后端）时回退 `/api/health`（12 秒预算）
- 工具栏 badge 是只表达后端健康的三态决策表（`background/badge.ts` 纯函数，`tests/badge.test.ts` 覆盖）：后端不可达 → 浅灰 `!` + 「先运行 openbiliclaw start」title；可达但 `runtime-status.initialized=false` → 橙色 `!` + 「点击图标开始引导初始化」title；可达且已初始化 → 清空。它不再轮询 `/chat/pending-confirmations?count_only=1`、保存 pending 数字或响应 runtime-stream 做 count debounce，30 秒 event flush alarm 也不附带 badge count 刷新；待聊计数仍在 popup / desktop 对话入口内部。WS 连上时用 `/api/runtime-status`（零探针）刷新 init 态，收到 `init_completed` / `refresh.pool_updated` 事件立即清除橙标；`/api/events` 返回 200 + 全量 `not_initialized` 拒收也会点亮橙标（`flushResponseReportsUninitialized` 纯函数判定）。popup 侧 `getPopupState` 在 runtime 快照缺失且推荐为空时渲染「后端状态暂时没读到」过渡态而非 uninitialized；popup 内仍会显示「后端还没开张，先运行 `openbiliclaw start`」
- Cookie 监听器幂等注册，避免 onInstalled / onStartup / 冷启动重复挂载导致同一次登录触发多次 POST
- 点击扩展图标时优先打开 Chrome side panel；Firefox 构建会改用 `sidebar_action` 打开同一套 `popup/popup.html`
- 通知和认知提醒也会优先把用户带回插件 side panel / sidebar 上下文
- 在推荐通知之外，认知变化通知会打开带 `?tab=profile` 的插件页面，直接落到画像视图
- 惊喜推荐通知现在会打开带 `?tab=recommend&delight=<bvid>` 的插件页面，落到对应的首屏惊喜卡，而不是只把人丢回通用推荐页
- `interest.probe` 和 `avoidance.probe` 都留在 side panel inbox 内处理，不走系统级 OS toast，避免探针在浏览器外打扰用户

### 扩展捕捉 E2E 自检

这条链路用于验证“捕捉层是否真的正常”，不是给后端灌假事件：

```text
POST /api/extension/e2e/run
  -> runtime-stream: extension_e2e_run
  -> service worker e2e-runner
  -> 打开或复用 tab，并归位到平台入口
  -> content script OBC_E2E_EXECUTE
  -> 真实 DOM click / scroll / snapshot
  -> content/kernel.ts + PlatformAdapter 自然捕捉（click capture + 内部滚动容器）
  -> service worker buffer
  -> POST /api/events
  -> runner flush buffer
  -> POST /api/extension/e2e/result
  -> 后端按 run window 匹配 events 表
```

请求示例：

```json
{
  "platforms": ["douyin"],
  "actions": {"douyin": ["share"]},
  "timeout_seconds": 45,
  "allow_state_changing": false
}
```

默认只允许不改变账号状态或副作用极低的动作：`snapshot`、`scroll`、普通 `click` 和安全分享入口点击。`like`、`favorite`、`follow`、`comment`、X 的 `repost` 等会改变平台状态的动作，必须显式传 `allow_state_changing=true`。为了避免误测，`share` 只匹配安全分享入口的 click / share 捕捉结果，不会把 X 的转推 / repost mutation 算作普通分享成功。

Native-save 的边界更严格：`allow_state_changing=true` 单独不构成授权。Task 10 dedicated
模式还必须校验 exact `native_save_authorization` 的平台、action、public `content_id` 和
`expected_target`，并拒绝任何 generic actions。通用 `extension_e2e_run` DOM 分支不执行
native-save mutation；dedicated 分支也不会开入口 tab 或发送 `OBC_E2E_EXECUTE`，只会提交
已存在且已由 canonical URL/content type/content ID 与 production route 共同验证的 exact saved
membership 到 production sync API。后端发送比总 run timeout 少 1 秒的绝对 execution deadline，
把最后 1 秒保留给 six-field callback，避免 registry cleanup 竞态；endpoint 解析、认证刷新、
每个请求与按剩余时间截断的 poll sleep 均在相应 deadline 内。membership URL 预检与七平台
executor 使用相同的 exact host/path/query/fragment/port 规则，并同时匹配 fallback 后的
`resolved_action`。真实 broker 数据流为
`extension_native_save_jobs -> /api/sources/<slug>/next-task -> installed extension`，扩展只用
当前浏览器现有登录态执行，并在 mutation 前绑定 task/platform/item/content URL/action/target；
结果通过 authenticated `task-result` 回到后端。状态语义固定为
`synced` / `already_synced` / `login_required` / `rate_limited` /
`unsupported_content_type` / `extension_required` / `failed`，详细矩阵和安全记录格式见
[授权 E2E runbook](../testing/six-platform-native-save-e2e.md)（文件名沿六平台时期命名，现覆盖 TikTok 在内的七个平台）。

content executor 的 selector 策略按平台收敛在 `src/content/e2e-executor.ts`：优先找当前页面可见的 action button / role button / aria-label，并排除“取消点赞”“已收藏”“Following”等反向或已激活状态；X / 小红书这类图标按钮会走平台专属 selector fallback，页面元素慢渲染时会在短窗口内重试。执行器只返回“是否点到了 DOM”，最终成功标准仍以后端是否在 `/api/events` 中看到对应平台、动作和时间窗口内的真实事件为准。

### B 站搜索兜底任务桥

`src/background/bili-task-dispatcher.ts` 会轮询后端 `/api/sources/bili/next-task`。这条链路不是 B 站 discovery 的常驻主路径：后端 `BilibiliExtensionSearchProducer` 只有在 API search 已进入冷却或 `search_dom_fallback_remaining()>0`、扩展 presence 在线、候选池低于配额且近期没有同类任务时才会入队。service worker 同时监听 runtime stream 的 `bili_task_available`，收到后立即 `pollBiliTaskNow()`，alarm 轮询作为兜底。

扩展领取到 search task 后，会打开后台 tab：

```json
{
  "task_id": "...",
  "type": "search",
  "query": "机械键盘 声音",
  "limit": 5,
  "page_size": 5,
  "order": "pubdate",
  "discovery_lane": "recent"
}
```

普通任务的 `order/discovery_lane` 省略；producer 每轮只把第一个兜底任务标为上述近期 lane，并限制为 5 条。dispatcher 对该任务导航到 `https://search.bilibili.com/all?keyword=...&order=pubdate`，普通任务仍使用原 URL；它只接受 `totalrank/pubdate` 和 `recent` 这组封闭枚举。等 tab ready 后 dispatcher 发送 `BILI_TASK_EXECUTE`；如果 Chrome 报 content script listener 暂未就绪，会在 8 秒窗口内短重试，吸收真实页面 `complete` 早于 isolated content script 注册的时序抖动。`src/content/bili/task-executor.ts` 不在 isolated world 里直连 B 站 API，也不伪造 WBI 签名；它只等待真实搜索页渲染出 `.bili-video-card` / `.video-list-item`，从 DOM 卡片里提取 `bvid`、标题、UP 主、播放数、封面、时长和简介，再用 `BILI_TASK_RESULT` 回给 service worker。service worker POST 到 `/api/sources/bili/task-result` 后，后端把结果写入 `discovery_candidates`，继续走共享 evaluator / admission，而不是由插件直接写推荐池。近期结果仍使用 `source_strategy="bili-extension-search"`，只在 `source_context` 和 raw payload 中留下 `recent` provenance。

真实联调可用两档验证：

- 手工任务：后端重启到包含该分支的代码，加载 `extension/dist/`，让 `/api/sources/bili/next-task` 返回 search task；扩展应打开后台 B 站搜索页，最终 task 状态变为 `completed`，对应候选带 `source_strategy="bili-extension-search"`。
- 自动触发 E2E：`BILI_EXTENSION_E2E=1 .venv/bin/pytest tests/test_bili_extension_browser_e2e.py -q -s`。该测试启动临时 FastAPI app + 临时 SQLite，使用 Playwright 持久上下文加载 unpacked extension，等待真实 runtime-stream presence，把进程内 `BilibiliAPIClient` 置入 search cooldown，再调用真实 `BilibiliExtensionSearchProducer` 入队；扩展必须领取任务、打开真实 B 站搜索页并回传 DOM 结果。测试不使用生产数据库，也不需要生产 debug endpoint。

### 小红书任务桥

`src/background/xhs-task-dispatcher.ts` 会轮询后端 `/api/sources/xhs/next-task`。后端返回任务前会动态检查小红书来源开关和全局 scheduler；任一关闭时，已有自动发现任务保持 `pending` 且返回 bodyless 204，扩展不会打开 search / creator / bootstrap 页面。用户主动发起的 native-save job 独立于 discovery 开关，但仍服从下述平台风控冷却。扩展先取得与抖音共享的后台任务互斥锁，再调用会原子 claim 的 `/next-task`；其它来源正在运行时不会提前把 XHS 任务领成无人执行的 `in_progress`。来源开启时，后端把 `xhs_tasks.status` 从 `pending` 原子切到 `in_progress` 并写入 `claimed_at`；claim 事务使用独立短连接执行，避免和 API 进程共享 SQLite connection 上的其他请求互相嵌套事务。partial 回写会保留 `in_progress`，最终 `ok / empty / failed` 才进入终态，15 分钟无回写的领取会重新变为可领取。这个领取态用于挡住多个扩展实例、service worker 重启或多次手动命令造成的同一 `bootstrap_profile` 前台 tab 重复打开。

search / creator 的领取节奏由后端按 `[sources.xiaohongshu].task_interval_seconds` 目标值施加 ±25% 稳定抖动后写入 SQLite 状态，不依赖 MV3 alarm 是否重启；默认目标 20 分钟，即实际窗口约 15–25 分钟。搜索预算默认每天 20 次，producer 每 20 分钟检查一次，并只把 pending + in-progress 搜索队列补到 5 条，积压满时不会 claim planner 关键词或调用 LLM。`src/content/xhs/risk-control.ts` 会在任务执行前后检查可见安全验证对话框，并仅在页面没有正常卡片时检查整页的“操作频繁 / Too Many Requests / HTTP 429”信号；普通笔记正文里的相同词不会直接触发。命中后 executor 回传 `status="rate_limited"` 与枚举原因，后端将平台级冷却和连续次数写入 `xhs_task_runtime_state`，按 `1h → 2h → 4h → 8h → 16h → 24h` 退避；同一活动冷却内重复上报不增加次数，冷却后成功完成普通 search / creator 才重置。冷却期 `/next-task` 返回 204 + `Retry-After`，正在执行的 planner 关键词回到 `pending` 且不增加 attempts，producer 也停止继续生成；扩展不会把验证页正文作为 debug 上传。20 分钟和每天 20 次都是工程安全默认值，不是小红书官方阈值；已有显式配置保持不变。

当收到 `bootstrap_profile` 时，它会先打开 `https://www.xiaohongshu.com/explore`；默认用非激活 tab，若任务显式启用了 `max_scroll_rounds > 0` 则打开前台 tab，方便页面自己处理 profile 点击和后续滚动。dispatcher 会向 content script 发送：

```json
{
  "task_id": "...",
  "type": "bootstrap_profile",
  "scopes": ["saved", "liked", "xhs_history"],
  "max_items_per_scope": 20,
  "max_scroll_rounds": 0,
  "scroll_wait_ms": 1200,
  "max_stagnant_scroll_rounds": 5
}
```

`src/content/xhs/task-executor.ts` 会调用 `bootstrap.ts` 解析小红书页面已经渲染出的 state。若当前页不是个人主页，executor 会只从可信入口找当前登录用户的 profile URL：优先使用小红书导航栏“我”的链接，其次使用 `__INITIAL_STATE__.user.loggedIn=true` 时的 `userInfo.userId`。滚动任务找到导航栏“我”时，会先把 `next_url_clicked=true` 的中间结果回传，然后在页面内触发 anchor click；background 收到后不会直接 `tabs.update(profileUrl)`，而是等待同一 tab 自己导航完成并再次执行任务，SPA 没有发出完整 load 事件时会短暂 fallback 到同 tab 重发。到达 profile 后，executor 会继续等待小红书 React 页面出现 profile state、收藏/赞过 tab 文案或 note 卡片，避免浏览器 load complete 早于页面内容渲染时误判为空。只有找不到可点击入口、但能从 state 推出 profile URL 时，background 才会在同一 tab 直接导航到 profile 页。

到 profile 页后，executor 读取 `__INITIAL_STATE__.user.notes` 分组：`[0]` 为发布，`[1]` 为收藏，`[2]` 为赞过；如果收藏 / 赞过分组尚未加载，会尝试点击对应 profile tab 等待页面自己补齐 state，再退回到已渲染 DOM 卡片解析。state 解析兼容小红书 profile noteCard 结构（`noteCard.displayTitle`、`noteCard.user.nickName`、`noteCard.cover.urlDefault`），滚动后每轮也会把 state 和 DOM 结果合并，避免只看当前可见 DOM 时漏掉已加载但被虚拟列表移出的卡片。默认任务不滚动；如果后端任务显式传入 `max_scroll_rounds > 0`，executor 会优先探测小红书实际 feed / waterfall / masonry 滚动容器，并排除 `clientHeight` 过小、`overflow-y` 不是 `auto/scroll/overlay`、以及 `channel-list` / sidebar 这类非内容侧栏；如果没有可用内容容器，会回退到窗口级小步 `wheel` / `scrollBy`，贴近用户手动前台滚动。任务会运行到达到 `max_items_per_scope`、达到滚动轮数上限，或连续五轮没有新增卡片。每个 scope 的首批和后续新增卡片会先以 `status="partial"` 回传，partial 批次也会按该 scope 剩余名额裁剪，background 等后端确认后再继续，最后用 `status="ok"` 完成任务。后端不把扩展侧裁剪当作信任边界：它会从已入队任务的不可变 payload 重读允许的 `scopes` 与 `max_items_per_scope`，只接纳声明 scope 的 note 和整数计数，再对当前结果与新批次按首次出现顺序做累计裁剪；canonical URL 只从已接纳 note 派生。已占额度的同 identity note 可补首个有效 `xsec_token` / tokenized URL 和发布时间，但不会新增条目或替换首写标题。缺失或空 scope 列表与扩展默认一致，回退为 saved / liked / xhs_history。因此 service worker 重启、partial/final 批次错位或终态重试都不能扩大任务预算。

后端可以按任务控制滚动节奏，不需要改插件常量：

| payload 字段 | 默认值 | 插件端裁剪 | 说明 |
|---|---:|---:|---|
| `scroll_wait_ms` | `1200` | `500..5000` | 每轮滚动后等待小红书瀑布流加载的时间 |
| `max_stagnant_scroll_rounds` | `5` | `1..10` | 连续多少轮没有新增卡片后停止 |

dispatcher 会把这两个字段透传给 content script；如果 `scroll_wait_ms` 拉长，background 也会同步放宽任务 timeout，最多 6 分钟。

滚动任务的 debug 会带 `scroll_candidates` 和 `tab_load_results[scope].scroll_metrics`：前者列出页面上排名靠前的滚动候选、`overflow-y`、note 数和评分；后者按每轮记录实际滚动目标、`scroll_top / scroll_height / client_height`、滚动前后位置、新增卡片数和累计卡片数。真实联调时可用它区分“页面到底了”“滚错容器了”和“页面没有暴露更深的滚动节点”。

这条链路仍不直接调用小红书 API、不读取 cookie、不接触 Chrome 浏览器历史。这里的 `xhs_history` 指“小红书网页自己明确暴露的浏览记录 / 足迹 state”，不会把普通 `/explore` 推荐流当成浏览记录；如果小红书网页没有暴露稳定入口，就返回 0 条并让初始化继续。

search / creator 任务的 note 路由与被动采集共用 `NOTE_ANCHOR_SELECTOR`，覆盖 `/explore/{id}`、`/discovery/item/{id}` 与 `/search_result/{id}`。search 与 creator 现在都以 inactive tab 打开；search 优先消费 MAIN-world bridge 从页面自身 search notes 响应归一化出的公开卡片 metadata，响应早于 isolated listener 时由同页 replay 缓存补发，因此隐藏页即使不挂载虚拟列表也能完成 discover。DOM 卡片保留为响应 schema 漂移兜底，creator 继续走既有 DOM 后台路径；需要点击本人入口和受控滚动的 `bootstrap_profile` 仍为前台。成功回执用 content-free `debug.xhs_discovery.source=search_api|rendered_dom` 标记实际数据路径。若页面出现可见登录弹层，executor 会优先返回 `xhs_login_required`，后端用这份直接页面证据覆盖仅由旧 `web_session` Cookie 推断的登录态。搜索响应 / 卡片最多等待 12 秒，仍不自动滚动且低于 dispatcher 的 30 秒 task timeout。若等待后仍为空，executor 返回 `status="empty"`、`error="xhs_empty_result"`，`debug.xhs_search_empty` 只包含 pathname（不含 query）、ready/visibility、viewport、body 子节点数和三类 anchor 计数；搜索词、页面标题/正文、href、Cookie、raw API response 与 state 内容一律不上报。后端对未带 error 的旧扩展空结果也补成同一稳定错误码，同时保持它是可重试失败而不是误判为平台风控。

小红书 discovery notes 不再由 API 直接写入 `content_cache`。被动 URL / note metadata、search / creator 任务结果和 bootstrap 中可作为内容候选的 notes 会先写入后端 `discovery_candidates` 待评估池；后端随后调用共享 discovery evaluator 混合评估各平台候选，达标后才 admission 到推荐池。这样 XHS 与 B 站、抖音、YouTube 的“用户会不会喜欢”判断处于同一环节。

`/api/sources/xhs/observed-urls` 的返回里，`accepted` 只表示本次接收的有效小红书 URL 数，`enqueued` 表示随请求携带的 note metadata 中有多少条进入 `discovery_candidates`。入池后的喜好评估和 admission 是异步完成的，插件端不应把 `accepted` 理解成“已经可推荐”。

真实浏览器联调可用 `XHS_BROWSER_E2E=1 .venv/bin/pytest tests/test_xhs_browser_e2e.py -q -s`。默认要求后端在 `http://127.0.0.1:8420`，Chrome CDP 在 `http://[::1]:9222`；如果 9222 已被其它 Chrome 占用，可启动另一个带扩展的 Chrome 并设置 `XHS_BROWSER_E2E_CDP=http://127.0.0.1:<port>`，后端地址也可用 `XHS_BROWSER_E2E_BACKEND=...` 覆盖。

请对独立的测试后端和浏览器资料目录运行。联调会向指定后端写入观测链接、增删测试订阅并验证未知任务 ID 被拒绝。验证合法回执时，测试在独立的临时队列里创建并领取搜索任务，传入浏览器提取的链接，再核对落库内容。匿名页面可能没有笔记链接，此时测试核对 `empty` 对应的 `xhs_empty_result`，不能据此推断已抓取笔记。

#### v0.3.10 self_info 全路径捕获

**任意** XHS 页面只要登录,`window.__INITIAL_STATE__.user.userInfo` 就带 self user_id + nickname。v0.3.10 起把抽取从只在 bootstrap_profile 任务里发生,扩到三条入池路径全覆盖:

| 路径 | 文件 | 行为 |
|------|------|------|
| 被动采集(任意 XHS 页) | `src/content/xiaohongshu.ts:runPassiveCollection` + `src/content/xhs/passive.ts` | 读 state,scrape-time `filterSelfAuthoredNotes` 把 `note.author === self.nickname` 的卡片直接 drop;observation 里塞 `self_info` 给后端 |
| search / creator 任务 | `src/content/xhs/task-executor.ts:executeTaskInPage` 非 bootstrap 分支 | 同上,`TaskResultPayload.self_info` 带回 |
| bootstrap_profile 任务 | `src/content/xhs/task-executor.ts:executeBootstrapTaskInPage` | 既有路径不变,debug 里仍嵌 `xhs_bootstrap.steps[*].self_info` 兼容老后端 |

后端 v0.3.57 的 `_extract_self_info_from_payload` 优先读顶层 `self_info`,fallback 到旧的 nested 位置,**新旧扩展+新旧后端的四种组合都不破**(老扩展配老后端不动;新扩展配老后端会 500——升级窗口期短暂)。这把"用户自己发的笔记进推荐池"问题(屎屎/自家165㎡大五房等)从 race condition 治成确定性过滤。

### 抖音流式发现与有界执行（#332 续修）

| 功能 | 状态 | 说明 |
|---|---|---|
| 原生流式响应不阻塞网页 | ✅ | `/general/search/stream/` 的原 `Response` 立即返回网页；只在 clone 上按完整 JSON 帧增量解析，支持跨 chunk 的 UTF-8、字符串转义与嵌套括号。观察副本最多 4 MiB / 60 秒，不等待 EOF、不取消网页原请求。 |
| 多热词导航与剩余额度 | ✅ | 初次 ready 和词间不再重复加载首页；真实 document navigation 发送 resume-only 消息，同文档 execution key 去重。下一词只请求总额度剩余量。 |
| 发现失败保持和停止 | ✅ | 已取得有效视频时不为填满 cap 再重放 API；搜索 UI / 路由失败不补 API。观察到 `验证码中间页` 即 `captcha_required`，明确限流优先于已有条数；新 partial 先取得后端 ACK，再 failed，不继续下一词。 |

`DY_HOT_EXECUTE` 新增可选布尔 `resume_after_navigation`，沿 `runHot()` 透传给原生搜索 collector；
新文档只采集当前结果，不再次提交热词。`isValidHotExecuteMessage()` 拒绝非布尔值。
搜索 / 热榜共用带 source、tab、当前词与 generation 校验的导航观察器，恢复 MV3 任务时重新安装；
结果一到达即使当前 generation 失效，先于 partial ACK 等待，过时注入回调不能重复提交当前词或推进下一词。
调试结果新增 `requested_max_items`，并保留 `search_navigation_resumes`。

主动搜索 API 兜底保持单一主端点，真实空、非零业务状态或 `hit_shark` 不再换接口试探。
后页失败回传前页 items 与明确 error；429 不再被正向条数掩盖。流式观察失败仅影响副本，
不向网页抛异常或修改其请求、响应和登录状态。旧无 word 的 seed-related 兼容入口保持。

### 抖音任务桥

`runHot()` 对有词的 hot-board 任务复用 `runSearch()` 的输入、导航确认、被动响应、DOM 和 API 兜底采集，输入必须是后端榜单提供的热词。返回条目转换为 `dy_hot` 并保留 `sentence_id / hot_word`，失败保持原错误，不再用无关 related 结果覆盖失败；debug `hot_collection_method=hot_word_search` 标识这一路径。没有 word 的旧任务仍调用原 seed-related collector。2026-10-25 真实原生热点点击观察到 `/root/search/<热词>` 和 `/aweme/v1/web/general/search/stream/`；同轮 related API 对新闻、体育两个种子返回重叠游戏视频，因此不把“related 返回 200”单独当作热词对应内容通过。默认 collector 可在入口回归中注入，两条回归覆盖正确来源与失败保持，另有无词兼容回归；生产调用仍使用真实页面采集器。

`src/background/dy-task-dispatcher.ts` 会轮询后端 `/api/sources/dy/next-task`。抖音 `bootstrap_profile` 属于显式账号信号导入，会打开前台抖音页面；`search` / `hot` / `feed` discovery 属于后台补池任务，统一用 `chrome.tabs.create({active:false})`，不抢用户焦点。当收到 `bootstrap_profile` 时，dispatcher 会按任务 payload 依次执行：

```json
{
  "task_id": "...",
  "type": "bootstrap_profile",
  "scopes": ["dy_post", "dy_collect", "dy_like", "dy_follow"],
  "max_items_per_scope": 300,
  "max_scroll_rounds": 15
}
```

`src/content/douyin.ts::runScope(message, collectors?)` 负责导航、本人身份解析与账号 API 结果回传；可注入的 `navigate / prepare / identity / api` 边界用于入口回归，生产默认仍走真实页面与 MAIN-world bridge。`src/main/dy-fetch-tap.ts` 负责已登录页面内的只读 API 分页。作品使用 `post` GET，喜欢使用 `favorite` GET，收藏使用 `listcollection` POST（URL `cursor` 与 JSON 数值 `cursor` 一致，`count=18`），关注使用 `following/list` GET（保留 `max_time / min_time / with_fstatus / source_type` 并带 `offset=0`）。作品 / 喜欢优先读取响应 `max_cursor`，收藏优先读取 `cursor`、兼容 `max_cursor`；关注依次接受 `min_time / max_time / cursor`，继续把下一页游标发在请求 `max_time`。数值型收藏游标必须为安全整数，避免 JSON 请求体损失精度。被动 URL 分类与主动接口一致：`favorite → dy_like`、`listcollection → dy_collect`，旧 `collection / like / follow/list` 被动分支继续兼容。分页前不再只等页面偶然发出带 `sec_user_id` 的请求：`#RENDER_DATA` 只有显式 `isLogin=true` 时才提供候选，随后仍必须由 MAIN-world `/aweme/v1/web/user/profile/self/` 正面确认，请求携带 `device_platform=webapp / aid=6383 / channel=channel_pc_web / cookie_enabled=true` 并保留 `credentials=include`；该端点只接受 `status_code=0` 且 `user.sec_uid` 非空，冲突时以它为准，也只有它确认的结果能在同一 tab 内缓存 / 合并并发探测。常驻 fetch / XHR wrapper 不从被动请求 URL 提取或记录 `sec_user_id`；身份消息只会由用户触发的 bootstrap 身份请求返回。该 bridge 使用页面自身已登录 fetch 上下文，不传 Cookie 值；身份响应传公开 `sec_uid`，分页响应传任务所需的解析后条目，不转发未裁剪的原始响应对象。MAIN / isolated 两侧的 `postMessage` listener 都要求 `event.source === window` 且 `event.origin === window.location.origin`；这只降低跨 frame / 页面噪声误接收，不是授权边界，同页脚本仍可发消息，因此 sentinel、request ID 与 payload 校验继续保留。

fetch tap 的安装状态保存在页面 Window 上，而不是单次 bundle closure：同一个 Douyin SPA 文档被 dispatcher、content script 或更新后的 bundle 重复注入时，仍然存活的 fetch / XHR wrapper 与 API listener 不会重复安装；如果页面 bundle 后来替换了 fetch 或 XHR，则下一次 SDK-ready 校验 / 动态重注入会只重包当前原语。API bridge 以 `type + requestId` 做 single-flight；完成后立即释放，悬挂请求以 120 秒 TTL 和 128 条上限清理，过期响应不再发回已经结束的 isolated listener。

账号 API 内按 scope 稳定 ID 去重并裁剪到任务额度，解析后条目通过 `postMessage` 回到 isolated world，再由 dispatcher 以 `status="partial"` 分 scope POST 到 `/api/sources/dy/task-result`。`runScope` 只返回 API 结果，成功、正常空列表和分页中途失败都不合并被动观察 / DOM 卡片，也不再额外滚页采集；`scope_count` 与 `debug.api_items_harvested` 均以最终 API 条目计数，旧 `aweme_messages_received / dom_items_harvested` 诊断字段保留为 0。全部 scope 在本次任务额度内正常完成时最终状态为 `ok`；身份仍不可得、API 首屏业务状态失败、后续 HTTP / cursor 页中断、游标缺失 / 非法 / 停滞 / 成环，或 50 页安全上限耗尽时，只保留已取得的有效 API 条目并以终态 `degraded` 完成；身份缺失或首屏失败时返回零条账号记录，最终 debug 同时保存各 scope 状态与稳定原因。后端将 DB 任务标记为已结束，同时把 `result_json.status="degraded"` 留给 CLI / init 展示；终态后的迟到 partial / 重试回调会被幂等忽略，不能清除降级状态或重复传播事件。CLI 最终摘要与 API init 都把它显示为“部分完成”，阶段 1 也以 `warning / douyin_degraded` 完成，但已采事件仍参与本次画像建模；近期任务去重不会复用这个降级终态，下一次会重新入队补齐分页。新增 videos 仍按既有映射转成统一事件：发布 → `view`，收藏 → `favorite`，点赞 → `like`，关注 → `follow`。扩展不再额外 POST 临时调试事件到后端；`task-result` 中已有的结构化 `debug` 字段仍随正常任务结果传递。

账号 API 的 item-list 容器缺失或类型错误返回 `api_items_invalid`，零页且无明确错误的 bridge 响应返回 `api_response_unobserved`；两者均不能被解释为正常空列表。默认每 scope 仍最多 300 条，50 页为安全上限；`ok` 只表示本次任务边界内成功，不承诺账号全部历史已导入。`max_scroll_rounds` 继续接受旧 payload，但不再用于账号 DOM 补采，搜索 / 热榜 / 推荐流仍使用各自的被动与 DOM collector。后端同时拒绝明确回报 DOM 回退或携带记录却回报零 API 的账号任务包（`untrusted_bootstrap_source`），避免并存旧扩展继续污染。更新不会自动删除历史误导入记录或用户手动反馈。回归与手动验收步骤见 [账号采集修复验证](../verification/2026-11-05-douyin-account-bootstrap.md)。

fetch tap 除 manifest 的 document-start 注入外，还会在 dispatcher 与 content script 的 SPA 重注入路径动态加载。Chrome/Edge 从仓库根或 release archive 加载时资源通常是 `dist/main/dy-fetch-tap.js`；部分既有 unpacked 构建把输出目录本身作为资源根，文件则是 `main/dy-fetch-tap.js`。`shared/asset-prefix.ts::runtimeAssetCandidates()` 统一生成候选，background 的 `chrome.scripting.executeScript` 与 content 的 `<script src=chrome.runtime.getURL(...)>` 都按同一顺序回退；Firefox 的空 prefix 只产生一个 `main/...`，不会重复注入。该回退只改变扩展自身文件定位，不扩大 host permission，也不触发额外平台请求。

Douyin dispatcher 会先确认当前 worker 具备 `chrome.tabs.create`，再在 `/next-task` claim 前获取跨来源 mutex，并让 alarm 与 runtime-stream kick 共用同一个 poll promise；残缺运行环境或锁忙时不 claim，并发唤醒也只认领一次。claim 后 executor 用 `accepted / declined` 握手，拒绝任务会先回传失败再释放锁。注入资源明确失败、tap 未就绪、API / UI / 导航失败且零候选时，search / hot / feed 会回传稳定 `failed` 终态；hot 不再把 `failed` 继续合并成 partial 后再写 `ok`。feed 若唯一问题是 `feed_no_observed_response`，dispatcher 会在原后台 tab 最多执行一次 `tabs.reload({bypassCache:true})` 并重试，任务预算相应为 120 秒；不会激活 tab，也不会对真实空、限流、风控、登录或注入错误重试。已获得 DOM / passive 候选时仍保留有效结果，只有链路正常且确实没有内容时才使用 `empty`。task-result 回传要求后端 2xx ACK，并对同一幂等 body 做最多 3 次有界退避重试；终态未确认时不清理本地 lifecycle，也不继续认领下一条任务。

扩展 mutex 只能覆盖同一 service worker。后端 `DyTaskQueue.next_pending()` 因此在 `BEGIN IMMEDIATE` 领取事务内额外检查全表未过期 `in_progress` lease：存在时返回 204，不把第二条任务交给另一个 unpacked 扩展 ID 或 Chrome profile；15 分钟过期 lease 仍按原协议优先重领并修复 staged result。

本地 `npm run build` 只更新磁盘上的 bundle，不会替正在运行的 Chrome service worker 热换代码；真实账号复测前需要在 `chrome://extensions` 对 unpacked OpenBiliClaw 点一次“重新加载”，或在扩展 runtime-stream 已连接时调用本地开发端点 `POST /api/extension/reload`。该端点重载浏览器当前注册的扩展目录，不会把 worktree 产物部署进商店包。Chrome 开发版须保持开发者模式开启：2026-10-25 在独立 Chrome for Testing 中实测，关闭时初次命令行加载可出现 worker，但 runtime reload 后浏览器会禁用该开发扩展；扩展页开启开发者模式后，同一端点返回 `delivered=true`，旧 worker 关闭、新 worker 出现并连接原测试 endpoint。不能仅用 HTTP 200 / delivered 判断更新成功，还应核对加载路径、实际脚本摘要及重连。后端 debug 若仍只出现 `Could not load file: 'dist/main/dy-fetch-tap.js'`，说明浏览器还在运行旧单路径 bundle，不能据此判断新 fallback 失败；新版本成功状态会携带实际命中的 `ok_file=<candidate>`。

CLI 侧分两层使用这条链路：

- `openbiliclaw init --yes-douyin` 会把任务结果加入初始化事件集合，进入 `analyze_events()` 和 `build_initial_profile()`。
- `openbiliclaw fetch-douyin` 只做单源 smoke / 补拉；事件由 daemon 在接收 partial 时写入 memory，CLI 自身不会再传播一次，也不会隐式触发画像重建。

### YouTube 任务桥

`src/background/yt-task-dispatcher.ts` 会轮询后端 `/api/sources/yt/next-task`。当收到 `bootstrap_profile` 时，dispatcher 会打开一个前台 YouTube tab，并按任务 payload 串行执行：

```json
{
  "task_id": "...",
  "type": "bootstrap_profile",
  "scopes": ["yt_history", "yt_subscriptions", "yt_likes"],
  "max_items_per_scope": 300,
  "max_scroll_rounds": 10
}
```

`src/content/yt/task-executor.ts` 负责在页面内滚动并读取 DOM。`yt_history` 对应 `/feed/history`，`yt_subscriptions` 对应 `/feed/channels`，`yt_likes` 对应 `/playlist?list=LL`。每个 scope 完成后，background 以 `partial` 回传新增 items 和 scope counts，最后以 `ok` 完成任务。后端会把新增 items 转成统一事件：观看历史 → `view`，订阅 → `follow`，点赞 → `like`。

卡片提取同时兼容 Polymer 旧组件（`ytd-video-renderer` / `ytd-channel-renderer` 等）与 Lit 新组件（`yt-video-card-renderer` / `ytd-video-card-renderer` / `yt-lockup-view-model` / `ytd-reel-item-renderer` / `yt-channel-card-renderer` / `ytd-channel-card-renderer`），并通过 `queryIncludingShadow()` 递归查询 open shadow root 内的标题 / 链接 / 频道 / 封面；卡片内任意 `/watch` / `/shorts` 链接与 `aria-label` / `title` 兜底避免新版布局整页 0 条（issue #173）。

任务超时（issue #178）使用 `chrome.alarms` 而非 `setTimeout`：claim 后 dispatcher 把 `{task_id, deadline_at, tab_id}` 写入 `chrome.storage.session`（不可用时回退 `chrome.storage.local`），并创建 `openbiliclaw-yt-task-timeout` 一次性 alarm（`when: deadline_at`）。MV3 service worker 休眠不会丢失 alarm；alarm 触发或 worker 重启后检测到持久化的活动任务记录时，dispatcher 会回传 `task_timeout` / `service_worker_restart` 终态、关闭孤儿任务 tab 并清理 alarm 与 session 记录。后端另有 stale `in_progress` 租约回收作为第二道防线。

CLI 侧分两层使用这条链路：

- `openbiliclaw init --yes-youtube` 会在抖音 collect 完成后才入队 YouTube，避免两个前台 tab 任务同时抢浏览器焦点，并把结果加入 `analyze_events()` 和 `build_initial_profile()`。
- `openbiliclaw fetch-youtube` 只做单源 smoke / 补拉，不隐式触发画像重建。

抖音 dispatcher 收到 `search` 时，会先在后台打开抖音首页，再为每个关键词打开抖音搜索页并发送 `DY_SEARCH_EXECUTE`：

```json
{
  "task_id": "...",
  "type": "search",
  "keywords": ["猫", "机械键盘"],
  "max_items_per_keyword": 20
}
```

dispatcher 等待首页 ready 时会同时处理两种情况：正常的 `chrome.tabs.onUpdated(status="complete")`，以及抖音 SPA 没有再发完整 `complete` 事件的 fallback timer，避免任务卡住直到 `task_timeout`。search 任务按关键词数计算超时窗口，单关键词至少 180 秒，覆盖首页打开、DOM 搜索触发、搜索结果页路由确认、页面自身响应和 DOM 解析的真实耗时；后端 `DouyinPluginSearchClient` 默认也等 180 秒，避免插件刚开始执行 DOM 操作就被后端清成 stale。`src/content/douyin.ts` 会尝试触发页面搜索 UI、热点入口点击或推荐流滚动；search 会区分 `ui_triggered`（已提交）和 `search_navigation_ok`（URL 已进入真实搜索结果路由），防止搜索建议或登录弹窗被误判为搜索结果页。`src/main/dy-fetch-tap.ts` 作为 manifest 声明的 MAIN-world `document_start` 被动 fetch / XHR tap，把页面自己发出的 search / related / feed 响应转成候选；如果这些消息早于任务 collector，isolated content script 会按 `scope:aweme_id` 去重，最多保留 256 条 / 120 秒，并在对应任务启动时一次性 drain。feed 兼容当前页面实际发出的 `/aweme/v2/web/module/feed/`，search 兼容 `/aweme/v1/web/general/search/stream/` chunked JSON；DOM fallback 同时识别 `a[href*="/video/"]`、`div[data-aweme-id]`、非 anchor `href` 与 `video_<id>` class，并从卡片语义文本中补标题 / 作者，因此页面不再发续请求时仍可读取当前已渲染推荐。合法空响应会增加 `passive_responses_observed`，只有响应和 DOM 都未提供内容时才是 `feed_no_observed_response`。search / hot / feed discovery 不主动访问 `/search/...`、`/hot/...` 快捷 URL；search 在被动 fetch tap 和 DOM 解析不足时会调用已登录页面的 search API bridge 兜底，hot 在有真实榜单 word 时复用原生搜索链路并映射为 `dy_hot`，没有 word 的兼容任务才使用 `seed_aweme_id` 和 related API bridge，feed 不主动调用 API bridge。搜索结果以 `scope="dy_search"`、热点结果以 `scope="dy_hot"`、首页推荐结果以 `scope="dy_feed"` 回写到 `dy_tasks.result_json`，不会转成初始化画像事件；content script 会在回传前按目标 scope 过滤候选，避免首页 feed 响应混入 search / hot 结果；`DouyinPluginSearchClient` 会把这些候选映射成 aweme-like JSON，分别以 `dy-plugin-search` / `dy-plugin-hot-related` / `dy-plugin-feed` 进入 `discovery_candidates` 待评估池，再由后端共享 evaluator 判定是否进入推荐池。插件任务会区分真实 `empty` 与 `timeout / failed`：无 partial 的基础设施失败返回空候选，已回传 partial 保留且失败诊断不变；direct-cookie fallback 需显式启用（runtime direct mode 启用，独立客户端默认关闭）。真实 search 响应带 `search_nil_info.search_nil_item="hit_shark"` 且无 `data/aweme_list` 时按反爬失败处理，让 runtime 使用故障退避而不是分钟级重试。

search 首次首页 ready 后直接注入并提交，不再对同一 URL 做冗余 `tabs.update`；多关键词任务会为下一关键词换用新的后台首页 tab，隔离上一关键词的迟到响应与虚拟列表 DOM。dispatcher 会在提交前监听目标搜索路由；若 UI 触发真实 document navigation，新文档 ready 后用 `resume_after_navigation` 只恢复采集，若只是 SPA 路由变化，同文档 execution key 会拒绝重复执行。search API bridge 的 isolated wait 收紧为 20 秒（MAIN request 自身仍有更短 abort），避免后台标签页计时延迟把单词任务推到总看门狗边缘。

无 word 的兼容热榜任务在 UI 点击失败时才采用 hot board 提供的 `seed_aweme_id` 调 related API，跳过首页的视频路由等待、
DOM 视频采集和滚动；首页当前视频不能冒充该热词的种子。点击成功后的 route wait 采用 monotonic 实际
经过时间，后台 tab 定时器延迟不会按固定 200ms 累加等待预算。内部测试入口
`resolveHotSeedAwemeId()` / `waitForCurrentVideoAwemeId()` 覆盖种子归属和延迟定时器；任务 payload、
权限和 API 均未增加。后端发现客户端保留已经回传的 partial 内容，后续超时仍保留失败诊断。

CLI 入口：

- `openbiliclaw search-douyin -k 猫 --max-items-per-keyword 10 -w 180`：真实 smoke 插件搜索召回。
- `discover-douyin --source hot --limit 3 --no-cache --no-evaluate`：真实 smoke 热榜 related 召回。
- `discover-douyin --source feed --limit 3 --no-cache --no-evaluate`：真实 smoke 首页推荐流召回。
- direct-cookie `discover-douyin --source search` 如果遇到空结果，可用 `search-douyin` 判断登录浏览器路径是否仍能拉到候选。

### Linux.do 任务桥

`src/background/linuxdo-task-dispatcher.ts` 使用 `authenticatedFetch` 轮询 `/api/sources/linuxdo/next-task`，响应 runtime-stream 的 `linuxdo_task_available`，并保留 alarm 兜底。dispatcher 在 claim 前取得共享 task mutex，避免先把任务租成 `in_progress`、随后又因其它来源正在使用任务 tab 而无人执行；mutex stale 驱逐窗口为 36 分钟。每个任务绑定唯一 task ID、tab ID 和绝对超时，只清理自己创建的 tab，并在执行前把无凭据的 `{task, tab_id, deadline_at}` 临时写入 `chrome.storage.local`，终态或超时后删除。content-script listener 若与 Discourse challenge / SPA 初始化竞态，dispatcher 会在 readiness 窗口内短间隔重试；窗口耗尽后最多重载一次原 task tab，再在同一 task ID 上重发，失败才回传 `sendMessage_failed`，不会因瞬时 listener 缺失释放租约并抢另一条任务。service worker 启动时先恢复 Linux.do runner，再建立后端 session / runtime stream 并开启 polling；恢复会向同一 task ID 重发执行消息。仅 MV3 worker 回收而 content context 仍存活时，executor 合并重复消息且只执行一次；开发热重载销毁旧 context 时会安全重放只读 GET，后端 first-final 不可变协议屏蔽迟到重复结果。

`src/content/linuxdo/task-mode.ts` 用稳定 query marker `?openbiliclaw_linuxdo_task=1` 识别任务 tab，并兼容已存在的旧 hash marker。普通 `linux.do` 页面运行 `linuxdoAdapter` 的通用 collector；任务 tab 只安装 `LINUXDO_TASK_EXECUTE` listener，不启动 collector，故 search/bootstrap 不会污染 `/api/events`。真实 Chrome E2E 发现 Discourse SPA 会在 `document_idle` 前清除旧 hash；改用 query marker 后复跑 feed，Linux.do 行为事件增量为 0。

`src/content/linuxdo/task-executor.ts` 的站点访问边界是：

- 只接受 `https://linux.do`，只用 `GET`、`credentials: "include"` 与 `Accept: application/json`；不存在站内写操作。
- discovery 五路 endpoint：`/search.json`、`/hot.json`（400/404 才回退 `/top.json?period=weekly`）、`/latest.json`、`/topics/created-by/<username>.json`；related 先读 `/t/<topic_id>.json` 的 seed 标题/首帖，再调用 `/topics/similar_to.json`，过滤 seed 自身。Discourse `suggested_topics` 是 new/unread/random 站点建议，不再冒充语义 related。
- bootstrap 三路 endpoint：先 `/session/current.json` 正面确认 `current_user.username`，再读 `/u/<me>/bookmarks.json`、`/user_actions.json?filter=1` 与 `/read.json`，分别回传 favorite / like / view。
- 生产任务的单请求默认且最多 30 秒；discovery 默认且最多 5 页，bootstrap 按 `max(5, ceil(limit / 20))` 自动扩页（300 条对应 15 页）且最多 15 页。每 scope / 输入最多 300 条、每任务输入列表最多 5 个、单响应最多 2 MiB；`request_interval_seconds` 限制在 `0..30`。content executor 另以 120 秒 / 50 页 / 20 输入作第二层绝对防御，但 dispatcher 不会执行触达这些值的后端任务。HTML challenge、错误 content type、坏 JSON 和过大响应只生成结构化错误，不回传正文。
- 默认端到端总等待为 32.5 分钟：pending 最多约 3 分钟等扩展领取；进入 `in_progress` 后按任务广度/页数/节流计算期限，最宽合法形状约 29 分钟，再留 30 秒结果余量；后端 claim lease 约 35 分钟。CLI/env 显式等待值从入队时起就是总硬上限，较小值可能截断已领取任务。
- bootstrap 有些 scope 成功、有些 scope 失败时终态是 `degraded`，保留已采 items/counts 并在 `debug.scope_errors` 报告有界错误；全部 scope 失败才是 `failed`。两者都不进入 Linux.do 默认 6 小时近期任务复用。
- discovery 某一页或多关键词 / 多 creator / 多 related 输入中途失败时同样保留此前 items，以 `degraded` + `debug.input_errors` 完成；只有零有效 item 才是 `failed`。后端 producer 仍接纳 degraded 分支的有效 topic，并显式报告本轮部分完成。
- dispatcher 在领取任务后发现非法 type / scope / 数值 payload 时会立即 POST `failed / invalid_task_payload`，不会让坏任务占满长 lease；合法任务仍按 task ID / tab ID 隔离并只关闭自己创建的 tab。
- topic row 固定为 `content_type="post"`、`content_id="topic:<positive id>"`，保留裁剪后的 title/url/author/author_url/summary/category/tags/views/like_count/reply_count/published_at；仅写上游实际提供的字段。搜索命中的 post 作者/点赞不冒充主题 OP/总赞，bootstrap 则会把同一任务、同一 topic 在 bookmarks/likes/read-history 任一路径已有的 engagement 真值补到其它 scope 的缺失字段，不额外请求详情页。

`cookie-sync.ts` 只判断 Linux.do `_t` 是否存在且非空，POST `/api/sources/linuxdo/login-state` 的 body 永远是 `{"logged_in": boolean}`。Cookie 值、其它 Cookie、CSRF 字段与原始 JSON/HTML 响应不会上传。`_t=true` 只供 optional-login source-auth 展示；个人任务仍必须通过 `/session/current.json`。

当前 Linux.do adapter/task-mode/executor/dispatcher/cookie-sync 已有专属单测，Chrome 与 Firefox bundle 均构建通过。2026-08-09 已用实际安装的 Chrome unpacked extension 和真实已登录账号完成热重载、67 条 bootstrap 事件、五种 discovery 任务、正式候选入池与无敏感字段回传 E2E；Firefox 尚未做同等真实账号安装版验收。完整后端 schema、CLI、实测数据与审核边界见 [Linux.do 来源文档](linuxdo.md)。

### Instagram 任务桥

匿名 creator 还接受已实际观察的 `ScheduledServerJS.handle → __bbox.require → RelayPrefetchedStreamCache.next → __bbox.result.data.xig_user_by_username` 原生 SSR。只读取这条白名单包装（不执行模块表达式），要求路径/username、数字账号/媒体作者一致、明确 `is_private=false`。身份优先用正整数 `pk`，仅缺失时回退 `id`；真实 Relay 的两字段可能是不同命名空间，不要求彼此相同。无效 `pk` 不得靠 `id` 放行；作者不匹配、未知/私密、viewer、建议账号或其他模块不能提供公开证明。已观察的同路径无效/未知/私密状态会撤销缓存证明。扫描有4层、256模块和16个profile上限，截断时拒绝复用旧证明；Cookie/原始SSR不跨桥。

profile 与 media author 共用严格用户主键校验，不接受复合媒体 ID、小数或不安全数字；只比较同字段身份。两侧都有 `pk` 时必须一致，不能靠相同备用 `id` 掩盖冲突；已证明的 `id→pk` 对应可归一 canonical author。一个 payload 的所有 matching profile 都必须明确公开且身份一致；同账号的弱证明仅合并，不丢失已知 `pk`。SSR 扫描禁止重入，最多初扫加一次补扫，兼容媒体先到而不会因强弱证明交替无限递归。

仅“本响应没有profile证明”允许复用同页缓存；新鲜匹配profile的未知/冲突/私密证据，以及扫描深度/模块/参数/profile超限截断，均撤销旧证明并以 `creator_not_public` 失败关闭。不能把截断前的公开记录或旧缓存覆盖后来的未知/私密状态；topic解析不继承creator专属的截断失败。

公开 discovery 的首屏 hydration 不消耗分页预算：首次常规等待后，最多再被动等待 20 秒有效 envelope/明确空态/风险终态，每 500ms 请求已有 MAIN replay，不主动重放上游、不滚动或续 idle。无响应仍 failed；达到最后允许页数后不再触发多余滚动。Chrome 单页任务约 3 秒过早退出、普通页稍后出现内容的实机反例及迟到响应/429/无响应红绿测试见验收台账。

2026-10-03：执行器导出 `INSTAGRAM_API_REQUEST_TIMEOUT_MS=20000` 供 dispatcher 共用。`pacedFetch.waitForTurn()` 在请求计时器启动前等待，正常 30 秒限速不再提前 abort；网络与响应体仍受原 20 秒上限保护。bootstrap idle 窗口为 `max(90s, 4*interval + 3*20s + 5s)`，只由接受的 durable progress 推进，绝对期限仍为 12 分钟。非空 Likes 连续 3 次无新增保留 rows/`complete=false` 并报 `progress_stalled`，出现新增则重置计数，不把停滞误报为空或完整末页。周期 poll 失去共享锁后另建 30 秒 alarm，以免所有来源的分钟 alarm 重合时反复饿死；重试仍经同一 recovery、权限、互斥与原子 claim。

2026-09-28：bootstrap tab 改为原生 Likes activity 页。身份由账户表单用户名与新鲜首页 `PolarisViewer` 双 ID 验证；Likes 被动观察三个只读 Bloks appid，saved/following 继续 GET。新增纯数据解析 `parseInstagramViewer` / `parseInstagramLikedBloks`，不执行 Bloks 动作、不重放其 POST。MAIN tap 补 `/graphql/query`，仅输出白名单媒体和标准错误。非空 Likes 快照缺可靠末页证据，始终 cap/page-cap partial；严格原生空状态才 complete。

Instagram 普通页面不启动通用 behavior collector。只有带稳定 task marker、由 dispatcher 创建并绑定的 tab 安装 executor；sender、tab ID 与 current task 任一不匹配时消息被拒绝。任务支持 `discover`（`topic` / `creator`）和 `bootstrap_events`（`instagram_liked` / `instagram_saved` / `instagram_following`）。

dispatcher 采用 durable 协议：service worker 启动先从 `chrome.storage.local` 恢复有界 task/tab/progress、deadline、accepted rows 与精确序列化的 pending result，兼容单向迁移旧 session 记录；确认 capability 后先取得跨来源 mutex，再 GET `next-task`。`task-result` 返回 2xx ACK 或明确终态拒绝才清 outbox 和关闭自建 tab。alarm、worker recycle、完整扩展/浏览器重启均复用同一 claim/payload；原任务页不存在时返回 `recovery_tab_gone`，有效已读内容保留为 partial，不等待后端 25 分钟 lease 才释放。存储中没有 Cookie、请求头或原始响应。

2026-09-30 收尾修复：bootstrap 首个已验证账号冻结到同一 durable task；恢复后的 identity/progress/final 出现不同数字 ID 时立即以 `instagram_account_changed` 收尾，不合并或投影跨账号 rows。saved/following 非空坏行不再变成 empty/complete；全部拒绝为 failed，部分拒绝保留有效 rows 为 partial。公开 creator HTTP 429/401/403 走标准错误桥并停止滚动；媒体隐私未知时必须等待当前 profile 的正向公开证据（数字 ID + username 双匹配），私密 profile 返回 `creator_not_public`。这些错误码与后端终态白名单及下一任务 lease 回归同步验证。

2026-10-01 账号连续性加固：executor 在 saved/following 每个可继续处理的私有页请求前后、原生 Likes 观察前后，以及未先命中终态风险时的正常结果提交前复核冻结账号。Likes 的早到 replay buffer 必须绑定到已加载任务页的 `PolarisViewer` 与新鲜初始身份；加载文档证据缺失、不可解析或不一致时，在接纳 progress 前以 0 items 失败。任一复核点观察到新数字账号时（即使 username 未变），返回 `instagram_account_changed` 和新账号 ID，由 dispatcher 终结并隔离本任务已持久 rows，不以混合 partial 收尾。

身份加固沿用原有停止与节流语义：已观察的 429 / challenge / 登录墙先于新增身份 GET 终止，当前页请求返回这些错误后也不做页后复核；身份与私有数据请求共用冻结的 `request_interval_ms`，没有新增无界重试，现有页/条上限和 absolute deadline 仍是总上限。这只防护检查点可观测的切号，不声称获得了原子上游快照；完全发生在两次复核之间的“切出再切回”仍不可见。

清理 tab 前重新读取当前 URL 并确认 HTTPS Instagram host 与 task marker；浏览器重启重用了 tab ID，或用户在等待 ACK 时导航离开任务页，均不得关闭普通页面。没有 ACK 的 pending result 与未收尾 claim 都受这一保护。

Instagram API 错误分类使用 `classifyInstagramApiEnvelope(status, contentType, payload, responseUrl?)`：`fetchApi` 传入最终响应 URL，真实 `/challenge/`、`/checkpoint/`、`/accounts/login/` 重定向仍立即失败；普通 HTML 的 bundle / metadata 关键字不得误报验证或登录。HTML 只采用剔除非可见代码后的明确诊断 / 表单证据，JSON 只读错误字段值而非字段名。2026-09-26 真站账户接口重定向为首页 HTML 的反例已锁入 bootstrap 回归；HTTP 429、真实验证和未知 HTML 仍不允许变成 empty。

需要读取页面自身 GraphQL/fetch 响应时，isolated receiver 在 MAIN-world tap 之前于 `document_start` 安装。tap 只允许 Instagram 同源白名单 endpoint，立即裁剪为有界 media/user rows、opaque cursor 与 terminal evidence；不会 `postMessage` raw body、Cookie、Authorization、CSRF 或请求头。有界 replay buffer 覆盖“响应早于 executor listener”，超限数据直接丢弃并让任务 degraded。

公开 creator 页的 SSR timeline 兼容 `edge_owner_to_timeline_media`、`xdt_api__v1__feed__user_timeline_graphql_connection` 与 2026-08-31 真站观察到的 `polaris_ordered_timeline_connection`，三者都必须同时具备合法 rows 才能成为 observed envelope。HTML 错误分类只把明确的 challenge/checkpoint/captcha/feedback-required 证据视为 challenge；登录表单中的普通 `required` 属性不是 challenge 证据，含 `/accounts/login/` 的页面按 `login_required` 终止，不能伪造成空结果。

公开页 HTTP 200 软 404 通过专用标题 + 损坏链接正文共同确认，返回 `public_page_unavailable`；普通页面的登录导航或 caption 文本不足以构成失败。已有 rows 遇到页面级失败仍为 partial、不宣称 complete。2026-09-30 授权后，直接 popular/hashtag 任务页可被动读取自然返回的 top-SERP MediaGrid；只接纳明确公开作者的媒体，持久化 `authenticated_topic_observed`，不冒充匿名 envelope、不构造搜索请求。未知单元拒绝，80 项截断撤销 terminal evidence。

popup 保存 Instagram 设置时同步发起原生权限请求，保留浏览器 user gesture；等待超过 30 秒则解除保存锁、保留未保存编辑并提示重试，迟到授权不续写配置。授权成功、拒绝和超时与后端配置保存是独立状态，不把超时当作保存成功。

`cookie-sync.ts` 只把 `sessionid` 是否存在上报为 `logged_in` 布尔值；startup、cookie change、runtime sync request 和小时 alarm 均复用同一路径。个人任务必须再从同源 current-account 响应确认数字账号 ID。首个 challenge/429/HTML/login wall 立即停止相应 lane，保留已接受 rows；任务不自动登录/2FA、不输入 Instagram Search、不调用 like/save/follow/comment/message 写端点。

2026-10-01：Instagram 自动心跳区分来源禁用/未授予权限与后端配置暂不可用。配置不可用时不读 Cookie，保留 1 分钟重试；后端恢复后重新检查启用状态，上传纯布尔登录提示，成功后恢复每小时刷新。明确禁用或权限缺失不延续快速重试。真实安装态已验证“后端停机→扩展重新加载→1 分钟 alarm→后端恢复→自动 credential 200→60 分钟 alarm”，未手动 verify 或改 Cookie。

2026-09-30 的真实非空 Likes 回归补齐 Bloks 网格兼容：复合媒体 ID 复用 `instagramMediaIdentity`，只跳过明确的全空末行占位，区分媒体定义与 visibility/template 对 ID 的引用；有未解析引用时仍不能声称空集合。解析器不执行动作、不恢复 Unlike/Select 能力。为测试而由用户逐对象授权的浏览器点赞/收藏/关注属于独立样本准备，不代表扩展新增任何站内写能力。

Chrome 与 Firefox manifest 只增加 `https://*.instagram.com/*`，不增加 `<all_urls>`。build/asset verifier 必须覆盖 isolated content script、可选 MAIN-world tap、service worker entry 和两套输出目录。真实验收必须记录加载的是本 worktree 新构建；单纯 reload 旧安装不能当 provenance。

### `popup/`

`popup/` 目录当前承载 side panel 页面，已具备：

- guided init 来源选择新增 Bangumi 与 V2EX：Bangumi 不要求浏览器登录，选中后显示公开用户名输入，并通过 `source_options.bangumi.username` 发送；V2EX 可填写公开用户名，也可留空由真实 V2EX 页面导航栏观察账号，并通过 `source_options.v2ex.username` 发送。Bangumi-only 空用户名不在客户端拦截，由后端按令牌、公开用户名和扩展观察身份决定准入；V2EX 任务页只读采集四个 scope。混合来源空用户名允许继续。popup 把输入草稿保存在页面 state，前置检查失败或 idle 面板重渲染不会丢失；显式清空会原样送到后端，不会回退旧配置用户名。
- guided init 来源选择包含 Bangumi、V2EX 与 GitHub：GitHub 显示公开用户名输入，可选 PAT 只通过固定专用环境变量 `OPENBILICLAW_GITHUB_TOKEN` 或 GitHub 配置保存；后端用公开 starred repositories 构建初始信号，只把 Star 映射为 `favorite`。GitHub 不触发扩展任务、Cookie 读取或 content script；单选 GitHub 且没有可用用户名时由后端权威拒绝，混合来源仍允许其它来源继续。popup 把输入草稿保存在页面 state，前置检查失败或 idle 面板重渲染不会丢失；显式清空会原样送到后端，不会回退旧配置用户名。

- 后端连接状态检查：离线判定以 `/api/ping` 为准，顶部徽标区分绿色「已连接」、琥珀色「重连中」和红色「未连接」。`runtime-stream` 断开时先进入「重连中」并立即复检 `/api/ping`：HTTP 仍通则保留 API 可用状态并等待 WebSocket 自行重连，只有 ping 返回失败或抛错才进入「未连接」并启动 `popup-connection-poller.js` 每 1 秒重探测；HTTP 恢复后先回到「重连中」，流重新打开后才显示「已连接」。协调器使用 revision guard 忽略连接恢复后才返回的旧失败探活，主动切换后端地址关闭旧流也不会触发故障断线提示
- 设置页的协议（HTTP / HTTPS）、后端地址（默认 `127.0.0.1`）和端口（默认 `8420`）由 `popup-backend-config.js` 一起写入 `chrome.storage.local`。局域网 / 远程地址保存前通过 `optional_host_permissions` 请求精确 origin；公网主机名和公网 IP 不允许 HTTP。官方 Docker 公网入口使用 `docker-compose.https.yml`：协议选 HTTPS、主机填公开 DNS 名称、端口填 443，并用默认关闭的 `ext-key` 设备密钥配对。popup、service worker、任务派发、cookie 同步和调试中继都在调用时解析当前 endpoint；变更后清除旧短会话并重连。远程认证使用 `obc_extension_device_key` 换取结构化 `obc_auth_session`，普通 HTTP 发 Bearer Header，只有 runtime WebSocket 和图片代理 URL 携带短会话 query。设置页的配对状态只以服务端 `/api/auth/status` 返回的 `authenticated` 为准；本地短会话的 `expires_at` 仅用于决定复用或换票，不得覆盖服务端的撤销或 epoch 失效判决。
- 顶部手机图标会打开移动端二维码面板，二维码完全在 popup 本地生成，指向当前插件后端地址的 `/m/`；scheme 只接受已规范化的 `https`，其他值安全回落 `http`，因此 TLS / Caddy 后端会生成 `https://…/m/` 而不会把明文请求发到 TLS 端口。打开后的 `/m/` 页面已带 PWA manifest 与 iOS Web Clip 元数据，可从手机浏览器保存到主屏幕；当前不提供离线缓存，仍需手机能访问运行中的本地后端。当前 host 仍是 `127.0.0.1` / `localhost` / IPv6 loopback `::1`（含 URL 的 `[::1]` 形态）时，插件会以相同 HTTP/HTTPS scheme 通过轻量 `/api/qr-info` 读取后端探测到的局域网 IP 并替换二维码 host；公网 DNS host 原样保留。端点失败或没有有效 LAN IP 才保留 loopback URL 与警告。在 460px 以下侧边栏宽度，顶部 Web / 二维码 / 消息 / 设置按钮会换到品牌区下一行靠右排列，避免和标题 / 状态徽标重叠
- 设置页调度区的「停止后台 LLM 请求」写入 `scheduler.enabled=false`；开启后会暂停 daemon-owned 定时发现、候选池预计算和画像更新里的 LLM / embedding 调用，推荐列表不会自动补充新内容，候选池为空时可能暂时没有推荐。「关闭浏览器后停止后台」写入 `scheduler.pause_on_extension_disconnect=true`，断开宽限秒数写入 `scheduler.extension_disconnect_grace_seconds`；所有扩展窗口断开并超过宽限期后，后台 LLM / embedding 工作暂停，重新打开浏览器后恢复。手动刷新和显式 CLI / API 操作仍按用户动作执行
- 从 `/api/recommendations` 拉取推荐列表
- 从 `/api/profile-summary` 同步 `speculative_interests` 与 `speculative_avoidances`，分别渲染待确认兴趣和待确认避雷方向；正向兴趣项会保留 `probe_mode` / `challenge`，profile 页面点击“喜欢”会带 `surface="profile"`，不和 runtime inbox 的默认 probe 确认混在一起
- `/api/profile-summary.active_insights` 在 popup、桌面 Web 和移动 Web 的画像/认知更新区只展示假设、置信度、证据与既有验证态，不再渲染「准 / 不准」按钮；需要处理的假设统一从对话 tab 的「待聊确认」进入 durable 卡片。兴趣/避雷 probe 仍是推荐流内独立探针，不属于洞察确认迁移范围
- 收到 `avoidance.probe` runtime 事件后在 inbox 渲染避雷确认卡；「确认避雷 / 搁置避雷 / 不是雷点 / 多聊聊」分别以 `confirm / defer / reject / chat` 调 `/api/avoidance-probes/respond`，其中 `chat` 进入 `scope=avoidance_probe` 的 durable turn
- 高级功能 Tab 在桌面 Web 与 side panel 保持同一信息架构：固定为「候选评分模式 / 推荐增强 / 多模态处理 / 搜索词生成 / 认知循环预算」五个 section。候选评分下拉把 canonical `llm / shadow / learned` 显示为 `Agent（默认） / Shadow（校准观察） / Learned（仅相关性，实验性）`，明确 Learned 只应在人工运行质量门禁并确认通过后启用、只影响后续候选且不会重算已有推荐，保存时仍写 `discovery.eval_scorer`，不新增不兼容的 `agent` wire 值。推荐增强的 P1/P2/P3 都是排序信号加权而非过滤，P1/P3 依赖图像 Embedding、P2 只需文本 Embedding，P1 每个极性反馈不足 8 条时安全 no-op；关闭开关会保留缓存和参数、回退原排序且不影响主流程，关键帧和弹幕目前仅作用于 B 站。多模态 section 明确区分图像 Embedding 能力与候选封面参与 LLM 评估，两者相互独立；模型 provider / 模型 / 凭据 / 探测仍在模型 Tab，调度 Tab 只保留调度项。两端都在 discovery 快照展开后显式覆盖用户可编辑字段，切换模式或关闭开关不会丢其它高级参数。
- 设置页会通过 `/api/config` 读取并保存后端配置，保存后请求后端热重载；当前覆盖 LLM/embedding、B 站与通用 source 浏览器、十三来源 source 开关与 discovery 预算、Bangumi 公开用户名/条目类型、V2EX PAT/Node/Tab、微博登录态 init 边界，以及 GitHub 公开用户名/可选 PAT/三种发现分支/节流/初始化上限；数据目录、SQLite、调度、更新、候选池平台配比、探针与日志参数仍由原配置面维护。通用 Tab 另有应用内 Tailnet 控制：开关、节点名、脱敏状态，以及 write-only Auth Key / OAuth Client Secret + tag 的一次性入网输入；凭据只在扩展真实连接本机后端时可写，绝不进入扩展存储或配置缓存。GitHub 凭据行明确显示“公开发现匿名，PAT 可选”，明文 PAT 不回读。
- 成功读取 `/api/config` 后，popup API 会把配置快照写入 `chrome.storage.local["openbiliclaw.config_cache"]`。后端离线时设置页会读取缓存填表，并显示缓存时间；没有缓存时显示错误横条且不伪造默认值
- 后端返回 `degraded=true` 时，设置页会在表单顶部展示降级原因和 blocking issues；模型实例/整链测试及模型发现属于无写入恢复控制面，在 degraded 状态仍使用当前草稿执行。保存响应正常为 `reloaded=true / restart_required=false`，同一进程立即解除降级；若旧后端或异常 bootstrap 返回 `restart_required=true`，插件仍用 warning tone 提示重启，并以重启后的权威 `/api/config` 为准，不把本地表单冒充已生效配置
- 设置页的“按已有信号建议比例”会把当前页面上尚未保存的平台开关和比例一并 POST 到 `/api/config/source-share-suggestion`，按本地事件库的平台分布填入 B 站 / 小红书 / 抖音 / YouTube 占比，用户仍需点击保存才写入 `config.toml`
- 设置页保存配置时会保留后端已有的高级字段：`save_config()` 会串行化 scheduler speculation / auto-update 和 logging unmanaged cleanup 字段，避免 UI 修改常用项时把隐藏高级项写回默认值
- 设置页“版本与更新”只展示后端更新状态并调用 `/api/update-status`、`/api/update/check`、`/api/update/apply` 的 backend target；插件版本行只读取本地 manifest 版本并链接 GitHub Releases。
- 推荐 tab 现已改成“换一批”，会调用 `/api/recommendations/reshuffle` 直接从 discovery pool 秒级换出一批新推荐
- `/api/recommendations` 的 `RecommendationOut` 携带 duration、互动、发布时间、Bangumi `rating_score / rating_count / source_rank`，并为 GitHub repository 保留 `source_metadata`。当前 popup、桌面和移动端 JS 尚未消费 `source_metadata`：GitHub 无封面文字卡只显示 owner/name、description 与由 stars 映射的收藏计数；forks / language / topics / license / issues / watchers 仍是后端元数据，不宣称已经渲染。推荐和惊喜卡继续遵循“真实值才显示”，也不把 forks / issues / watchers 冒充其它互动。
- 登录态来源只保留语义明确的发布时间：B 站 DOM 日期作为 `published_label`，小红书状态对象、抖音 `create_time`、知乎内容创建时间和 Reddit `created_utc` 作为 `published_at`；字段缺失时不写属性，不用任务执行/DOM 观察/互动时间猜测，也不额外请求详情页。回传后由后端统一规范化并进入候选池。
- 推荐 tab 滚到底时会调用 `/api/recommendations/append` 继续往下续 10 条，不会把当前这一屏直接替换掉；首次渲染、切回推荐 tab 和追加完成后也会再检查一次底部距离，避免停在底部时没有新 scroll 事件导致续页卡住
- 收到后台 `refresh.pool_updated` 时，推荐 tab 只更新池子数量、最近补货数量、方向提示和底部可换提示；移动 Web 空态也会用同一 runtime status 重新计算“还有多少可换 / 多少素材在整理”。不会调用 `/api/recommendations` 替换当前列表，用户已续页出来的历史内容会保留到下一次主动“换一批”或页面重新初始化。首次初始化推荐列表后会再读一次 `/api/runtime-status`，避免 `/api/recommendations` 从候选池 bootstrap 后仍显示 bootstrap 前库存
- popup API 现在会统一规范化推荐项，追加出来的 `cover_url` 也会被收敛成可直接加载的 `https://` 地址；推荐点击 payload 会保留 `content_id / content_url / source_platform`，因此 YouTube 等跨源卡片打开后也会被后端记成对应来源，而不是落回 B 站 BV 号语义
- 推荐、惊喜推荐和消息内封面图会通过 `popup-helpers.buildImageProxyPath()` 生成 `/api/image-proxy?url=...`，再用 `popup-backend-config.getBackendOrigin()` 拼成当前后端绝对地址；图片加载失败时保留已有 wrapper fallback，不让卡片布局塌缩
- 内容库的收藏 / 稍后再看封面同样走当前后端图片代理；真实 403、网络错误或已缓存的失败图片都会从 DOM 移除并替换为可见 SVG 占位，插件不会保留浏览器破图图标，卡片打开按钮的可访问名称保持不变
- 保存页刷新失败时保留最后一次成功的列表，错误行提供「重试加载」；全部 saved read/write/status/sync/task 请求都有 Abort timeout，且同一 deadline 从后端地址解析开始，覆盖初次设备会话交换、401 强制换票、受保护请求与响应解析，认证 fetch 接收同一 AbortSignal。每次成功加载会按 `sync_task_id` 去重恢复非终态 task，task→item ownership 把关联行显示为「同步中」并从单项 / 批量候选排除；side panel 重新可见时立即恢复查询，pagehide 清理 tracker。批量同步与重试加载会先捕获列表级焦点，重渲染后优先回到同一列表动作；卡片动作消失时再依次落到相邻卡片动作、列表动作、页面标题。「全部稍后看」按结果下标保留失败项，采用服务端 URL fallback `item_key` 更新状态，并把自动同步 task 纳入同一 ownership。coarse pointer 下推荐 / delight 保存按钮至少 44×44，sync 文案切换预留固定宽度。
- `/api/recommendations/refresh` 仍保留为后台补货入口，用于继续往候选池里持续进货
- popup 推荐卡片现在不会再把空 `expression / topic_label` 补成固定占位文案；后端预生成没完成时，这两块会直接隐藏
- popup 的收藏 / 稍后再看 toggle 统一走 `createSavedToggleRegistry()`：同一 bvid 可以被多个按钮注册，任一按钮增删成功后所有可见按钮同步 `aria-pressed` / title / 文本；旧的懒加载 `GET /api/watch-later/{bvid}` / `GET /api/favorites/{bvid}` 结果如果发生在用户点击或收藏列表加载 / 移除之后会被忽略，避免状态回跳。收藏列表中移除条目也会反向同步惊喜横幅里的收藏按钮，推荐卡稍后再看也会与惊喜横幅稍后再看同步。注册表会在每次状态同步时剪除已脱离 DOM（`isConnected === false`）的按钮，并在推荐列表 / 惊喜横幅 `replaceChildren` 后调用 `pruneDetached()`，避免按钮随重渲染在注册表里无限堆积。
- 亮色 side panel 视觉系统：顶部 hero + inline 状态徽标、胶囊 tab、统一卡片体系，整体更贴近 B 站内容产品气质
- 推荐 tab：展示内容封面、标题、作者 / UP 主、`topic_label`、朋友式推荐文案，并通过“打开内容”跳转到权威 `content_url`；Bangumi Subject 可按 numeric ID 构造 `bgm.tv/subject/<id>`，GitHub repository 必须使用 API 返回的 `html_url`，不得从仓库名或 numeric ID 猜测 URL。
- 如果某条内容暂时没有可用封面，卡片会回退到占位态，不影响换片和反馈
- 推荐封面不再依赖原生 `loading="lazy"`，避免内部滚动容器续页时新卡片封面偶发空白
- 底部提示区已升级为更明显的状态横条，会按成功 / 提示 / 错误切换对比度和状态点，减少“反馈发出去了但看不见”的感觉
- 修复卡片误跳转：`喜欢` / `不喜欢` / `写一句` / 输入框 / 发送按钮不再冒泡触发视频打开
- `喜欢` / `不喜欢` / `写一句` 都会调用 `/api/feedback`；桌面 Web 推荐卡片还提供「忽略」按钮（`feedback_type=dismiss`），走软移除语义：候选 `pool_status` 标 `feedbacked` 后不会再次进入发现池，但不会下调话题或作者权重。
- 上述 recommendation feedback、推荐点击和保存页内容反馈都会携带 durable pending request/event ID；响应丢失时复用，只有服务端确认 accepted/成功才清理。API 对缺失、空白或超过 400 字符的 ID 返回 422 且零写入，前端不得在 retry 时临时换一个新 ID 绕过。
- 推荐卡片里的 `写一句 -> 发出去` 现在会在按钮本地显示 `发送中... / 已发出 / 可重试` 三态，卡片底部也会同步写明这句是否真的发出去了
- 页面会读取 `/api/runtime-status`，区分“未初始化 / 正在补货 / 推荐可用”三种状态；初始化刚完成但 `initialized` 标记尚未同步时，如果已有补货中或候选池信号，不再误提示用户重新执行 init
- 桌面 Web 运行时看板的账号同步异常提示使用主题前景色与状态边界，深色主题下不再出现低对比度、难以辨认的错误文案
- 桌面 Web 惊喜推荐的知乎、Reddit 等文字卡使用主题表面色和主题前景色，classic / 深色主题不再把文字压在相近色渐变上；普通无封面文字卡也复用同一套可读性规则
- popup 打开期间现在会建立 `/api/runtime-stream` websocket 连接，底部提示条和池子状态会跟着后端事件实时变化
- popup 每次 runtime-stream 连上（含首次订阅）会补读一次 `/api/runtime-status`，弥合启动 HTTP 快照与 WS 订阅之间漏掉终态的窗口。补读只更新池子、空态或已有卡片的提示，不重拉或替换推荐列表；迟到快照受连接归属和状态 generation 保护，后续 refresh 生命周期事件、明确的故障字段、断连或切换后端会使旧快照失效。仅含数量的 pool 事件使用固定字段覆盖层保留更新的计数，同时让补读填上缺失的终态；不缓存或重放整条活动事件。普通心跳、活动通知和来源 task wake-up 不会误丢弃唯一补读。补读失败保持现有界面，实时流继续工作。
- popup 底部提示区已升级成可展开动态卡：默认两行显示“现在在忙什么 / 最近一次关键变化”，点 `更多` 可以展开最近历史
- 新增 `/api/activity-feed` 聚合接口，popup 会把认知更新、反馈记下了、换一批和补货结果收成同一块动态面板
- “换一批 / 继续追加”现在优先直接消费 discovery pool 里预生成好的 `expression / topic_label`；换批只有在后端返回非空新批次时才替换当前卡片，空批次会保留正在看的推荐、停止本轮自动续页并复读 runtime 库存，避免“明明有库存却被清成空页”
- 如果某条候选的预生成文案还没补好，卡片会先只展示标题、封面和 UP 信息，不会再显示统一占位话题或默认推荐理由
- 后台补货继续异步进行，不会阻塞 popup 立刻换片
- pool 状态摘要现在会区分“正在补货”“这轮找到了内容但可换库存没变”“刚补进 N 条”，不再把 refresh 进行中和上一轮净新增为 0 混成同一句
- 插件 side panel、移动 Web 和桌面 Web 统一把 `pool_available_count` 当作真实可换数量；只要 `pool_pending_count>0`，摘要都会在真实可换数之外显示“另有 N 条素材 / 素材已抓到，会按可换库存缺口整理”，不会把待评估 / 待分类 / 待文案 / 不可打开的素材数写成“可换”。`pool_pending_eval_count` 和 `pool_evaluated_pending_count` 只作为诊断与整理状态使用。插件首次 `/runtime-status` 失败后若先收到权威 `pool_status` stream 事件，会立即把库存状态提升为 initialized 并显示事件中的真实计数，不再把非零库存隐藏成未知/零。
- 推荐 tab 头部现已进一步压缩成双层内容型入口：第一层只保留 `For You`、标题和 `换一批`，第二层把池子状态收成三枚紧凑 chips，让第一张推荐卡更早进入首屏
- 推荐 tab 现在还会在头部下方展示独立的“惊喜推荐”首屏卡位：popup 启动时会主动读取 `/api/delight/pending`，runtime stream 收到新的 `delight.candidate` 也会立刻刷新这张卡
- 推荐 tab 会展示候选池摘要：
  - `当前可换`
  - `补货进展`
  - `现在在忙`
  - 三条状态仍然保留，但文案已收短成更适合 chips 的形式，例如 `还有 151 条可换 / 刚补进 6 条 / 这会儿先不补货`
  - `当前可换` 只显示真实可立即换出的数量；待整理素材会进入“素材整理 / 现在在忙”语义，不会混进可换数字
  - refresh 还在跑时，状态 chip 会优先显示 `正在补货`，不再先落成 `这轮还没补进`
  - 点击 `换一批` 时，进行中的文案会直接进入“现在在忙” chip，而不是再额外挤出一条独立状态行
- 推荐卡片现已进一步改成更偏编辑式的内容流：封面、标题、推荐理由和操作区的层级被重新拉开，头部信息不会再和首张内容卡抢视觉主角
- 惊喜推荐卡会直接展示封面、hook、标题和惊喜理由，并提供 `看看 / 喜欢 / 不感兴趣 / 聊一聊 / 稍后看` 动作
- `看看` 会打开对应内容并把这次点击保留成稳定的本地已处理态；`聊一聊` 会在卡内展开 composer，通过 durable `/api/chat/turns` 写入 `scope=delight` turn，不再强制把用户切去聊天 tab
- `聊一聊` composer 在输入框失焦（焦点离开 composer）后会自动收起回操作按钮，省得展开后没法还原；已输入的草稿保留在 `chat_draft`，下次展开自动还原，正在发送的那条由 `sendInitiated` 守卫，点「发出去」时输入框先失焦也不会被收起误伤。桌面 Web `/web` 推荐卡 / 惊喜卡、移动 Web `/m` 惊喜卡同样支持失焦自动收起
- 惊喜推荐内聊使用 per-delight `turns` 作为权威 UI 历史，提交后乐观追加用户气泡和 thinking 气泡，后端完成后就地替换为 AI 回复；`chat_reply` 仅保留为兼容 last reply 字段
- 画像 tab：调用 `/api/profile-summary` 展示轻量人格画像、核心特质、深层需求、更完整的近期兴趣关键词，以及单独的“最近明显会避开”分组
- 画像 tab 现在还会单独展示 `cognitive_style / motivational_drivers / current_phase` 三层认知摘要，让“这会儿的你”更像对用户的理解，而不是兴趣标签润色
- 画像 tab 会额外展示“阿B 最近新记住了什么”，让用户能看到最近几次高置信度认知变化
- 这块已经从单行列表升级为可展开认知卡片：默认只看一句总结，展开后可看“这对画像的影响 / 为什么这么判断 / 这次依据”
- 评论类认知卡片会带上对应内容标题，例如“阿B 刚记下了你对《某条视频》的评论”，不再缺少上下文
- 默认态现在固定显示：
  - 结论
  - `来自：《某条内容》` / `来自最近这轮聊天：…` / `基于最近主题：…` / `基于最近几条相关内容`
  - 以及 `展开 / 收起 / 仅结论` 这类显式状态提示，不再让用户猜能不能点开
- `/api/profile-summary` 现已支持 `limit / cursor` 分页参数，并返回 `has_more_cognition_updates / next_cognition_cursor`
- popup 首屏先展示 3 条认知卡片；滚动到画像列表底部时会自动续页，底部也保留“加载更多 / 重试加载”按钮作为兜底
- 推荐里提交 `dislike` 或 `说说原因` 后，这块会即时刷新，不再必须等到反馈批处理阈值满足
- 聊天或推荐反馈成功后，如果 side panel 已经看过画像摘要，popup 会强制重拉 `/api/profile-summary`，让“阿B 最近新记住了什么”尽快同步到当前视图
- 聊天 tab：调用 `/api/chat/turns` 创建 durable turn，后端先写入 `pending`，再后台生成回复；side panel reload 后会按 `session=popup` 读取完整 durable 对话流，再由共享 renderer 选出 `chat/hypothesis/confusion`，不能限定 `scope=chat`，否则确认卡会被隐藏
- 聊天输入框内置多场景 placeholder 轮播，提示用户可以描述自己怎么看内容、喜欢 / 讨厌什么、近期观看行为、自我状态或注意力变化；输入框 focus 时暂停轮播，blur 且内容为空时恢复。底部「最近发生的事」活动栏在聊天 tab 隐藏；聊天历史区域使用 flex 填满活动栏与输入框之间的剩余空间并独立滚动，输入框固定在聊天区底部，窄屏下仍保留可用的历史消息区域。历史记录会在 hydrate、追加新消息、替换 thinking 占位和切回聊天 tab 时自动滚到最新 turn，避免用户打开已有对话后还要手动拖到底部
- 惊喜推荐和兴趣猜测卡片内的 `聊一聊` 也会用 `scope=delight/probe` 写入 durable turn，回复完成后同步刷新对应卡片状态、画像摘要和最近动态；旧的 `/api/chat` 仍保留给兼容入口
- durable chat turn 写入 SQLite `chat_turns`，不再依赖 DOM、JS 内存或 `sessionStorage` 保留主聊天历史；惊喜推荐保留 `localStorage` UI 草稿、展开态和 per-delight `turns` 作为本地兜底，权威回复状态以后端为准
- 推荐、画像和聊天文案共享后端的 `ToneProfile`，基础风格是“老B友”，但会根据画像和近期反馈在信息密度、温度和梗感上动态调整
- 推荐、内容库、画像、对话四个一级 tab 已统一为同一套浅色卡片语言；内容库内的稍后再看、收藏、历史记录三个子 tab 按需加载并保留各自滚动位置，历史按 30 天三分类 cursor 分页

### 构建链路

- 运行时脚本不再直接把 `tsc` 的 ESM 产物交给 Chrome
- `scripts/build.mjs` 使用 `esbuild` 将各 content entry 和 `service-worker.ts` bundle 为可直接加载的单文件
- `tsc --emitDeclarationOnly` 继续负责类型声明产物
- Chrome 的 `npm run build` 只清理 / 重建 `dist/`，Firefox 的 `npm run build:firefox` 只清理 / 重建 `dist-firefox/`；Firefox 仅执行 `typecheck` 而不再把声明文件写入 Chrome 输出，因此按任意顺序连续构建都不会删除或污染另一目标的现有产物。显式 `npm run clean` 仍会同时清理两者
- 每个 target 的 bundle 完成后都会运行 manifest 资产预检，逐项确认后台脚本、content scripts 与 `web_accessible_resources` 文件真实存在；`dy-fetch-tap.js` 等动态注入资源缺失时构建立刻失败，不再留到浏览器任务执行时才报错。也可用 `npm run verify:assets` / `npm run verify:assets:firefox` 单独复查
- 新增构建回归测试，确保 content script 不会再次产出浏览器无法执行的 `import` 语句

## 本地开发

在 `extension/` 目录下：

```bash
npm install
npm test
npm run typecheck
npm run build
```

`npm test` 现在会覆盖：

- 页面识别 / BV 提取 / 动作识别
- 缓冲去重与强信号 flush
- B 站搜索兜底 dispatcher / DOM executor helper（URL、任务校验、BV 提取、播放量归一化、结果卡去重）
- B 站搜索兜底 opt-in 浏览器 E2E harness（默认 skip，`BILI_EXTENSION_E2E=1` 才启动真实 Chromium）
- B 站 / 抖音 Cookie 自动同步的重试闹钟和幂等监听器
- Linux.do adapter、task-tab 隔离、五路 discovery / 三路 bootstrap executor、dispatcher 校验和 `_t` 布尔登录态同步
- manifest 图标资源存在性
- Chrome / Firefox 构建目录隔离，以及两个 manifest 的后台脚本、content scripts、WAR bundle 资产预检
- Firefox manifest 的 version 注入、`sidebar_action` 降级路径、AMO 数据收集类别声明、Firefox zip 打包清理、AMO unlisted XPI 签名，以及 listed workflow 的元数据 / 隐私政策 / reviewer source / channel 核验
- popup 设置页字段与 `/api/config` schema 的基础对齐
- popup API durable chat turn：`startChatTurn()`、`fetchChatTurn()`、`fetchChatTurns()` 会分别调用 `/api/chat/turns`、`/api/chat/turns/{turn_id}` 和列表接口
- `renderDurableChatTurn(turn)`：`completed` 渲染 `turn.reply`，`failed` 渲染安全 `turn.error`，字段缺失时才使用本地固定兜底文案
- popup 连接状态稳定性：`popup-connection-poller.js` 覆盖 HTTP / runtime-stream 三态投影、失败探活才离线、旧探活 revision guard、`/api/ping` 失败后持续重探测与恢复回调；`popup-stream.js` 另覆盖主动关闭不会误触发断线通知，以及首次订阅补读、迟到快照 / 旧连接隔离、控制帧保留补读和补读失败后的流可用性。`popup-stream-status-wiring.test.ts` 执行真实 popup 连接回调与 stream client，在网络 / 渲染边界验证空态终态和已有推荐 list / card identity 保留；安装版 DOM 与启动竞态仍需真实浏览器验收。
- popup 聊天布局：历史 hydrate 与切回聊天 tab 都会触发滚到底部，避免 hidden view 恢复后停在旧消息
- `dist/` 运行时脚本可被 Chrome 直接加载

## Release 分发

普通用户下载入口是 GitHub Latest Release 的 `openbiliclaw-vX.Y.Z` 聚合页：该页会同时展示当前后端源码 tag、最新插件 zip 和可用桌面安装包。`extension-v*` 仍是插件自动化通道 tag，用于构建、商店提交和排查发布流水线，不再要求普通用户在 Releases 列表里手动筛选。

插件内部 release 通道：

已发布的 `0.3.233` 归档中，扩展源码与 `0.3.232` 逐字节一致（本次账号采集修复属于后续本地分支，尚未发布）：`v0.3.232` 之后合入主线的只有后端画像 / 模型链路与文档改动，因此本轮按统一四 tag 发布重建同源归档，并把同版本 `0.3.233` 提交 Chrome Web Store / Firefox AMO 复审（仅版本号同步）。构建、签名与商店状态见 [v0.3.233 发布记录](../testing/2026-10-30-release-v0.3.233.md) 与 [v0.3.232 发布记录](../testing/2026-10-26-release-v0.3.232.md)，上游商店审核完成前不视为已上架。

发版时也同步了旧静态回归的启动数组名和设置六列假设：当前徽标请求参与两个有界次级 worker 的 `allSettled`，设置页保持四列 / 窄屏三列；产品脚本和 CSS 无新增修改。

- 发布 tag：`extension-vX.Y.Z`
- Release 资产：
  - Chrome / Edge / Brave / 其他 Chromium 浏览器：`openbiliclaw-extension-vX.Y.Z.zip`
  - Firefox 140+ 临时调试 / AMO 输入：`openbiliclaw-extension-vX.Y.Z-firefox.zip`
  - Firefox 140+ 正式安装：`openbiliclaw-extension-vX.Y.Z-firefox.xpi`（仅 AMO signing 启用且凭据可用时生成）
  - Safari 18+（macOS）：`openbiliclaw-extension-vX.Y.Z-safari.dmg`（配置 Apple 凭据时为 Developer ID 签名 + notarized；未配置时自动回退为 ad-hoc 未签名实验包，需用户开启「允许未签名扩展」；`SAFARI_SIGNING_ENABLED=false` 强制 ad-hoc）
- 用户下载入口：`openbiliclaw-v*` 聚合 Latest Release；维护者需要核对构建日志时再看对应 `extension-v*` release
- Chrome / Edge / Brave 打包脚本会先删除同名旧 zip，再重新压缩 `manifest.json`、`dist/`、`icons/`、`popup/`，避免重复打包带入残留文件
- `extension-v*` GitHub Actions release workflow 会同时运行 Chrome / Firefox / Safari 打包脚本；仅当 `FIREFOX_SIGNING_ENABLED` 未关闭且 `AMO_JWT_ISSUER` / `AMO_JWT_SECRET` 可用时，才执行 `npm run sign:firefox:only` 生成 signed XPI。发布尾部调用 `.github/scripts/sync-aggregate-release.sh`，把实际存在的插件 zip / xpi / Safari dmg 同步到当前 `openbiliclaw-v*` 聚合 Latest Release，并把该聚合页重新标记为 GitHub Latest。Firefox 140+ 也可本地构建 / 临时加载：`npm run build:firefox` 生成 `dist-firefox/`，`npm run package:firefox` 生成未签名 `openbiliclaw-extension-vX.Y.Z-firefox.zip`；配置 AMO 凭据后，`npm run sign:firefox:only` 会把当前 `dist-firefox/` 提交 AMO unlisted 签名并输出可直接安装的 `openbiliclaw-extension-vX.Y.Z-firefox.xpi`。Safari CI 在 Apple 凭据齐全时自动走 `npm run package:safari -- --notarize`，否则自动回退 `npm run package:safari` 产 ad-hoc DMG；本地同样可用 `npm run package:safari` 打包；完整流程见 [safari-extension-build.md](../safari-extension-build.md)
- AMO 公开商店使用独立的手动 workflow `.github/workflows/publish-firefox-amo.yml`，不复用 `extension-v*` 的 unlisted 签名步骤。它从当前 commit 构建 Firefox 包，用 `git archive` 附带 `extension/`、共享 Web 模块、lockfile、构建说明和隐私政策，再执行 `web-ext sign --channel=listed --amo-metadata=... --upload-source-code=...`；提交后查询 authenticated versions API，只有目标版本真实显示为 `listed` 才成功。AMO 的 `eula_policy` API 对当前 developer JWT 实测返回无正文 HTTP 406，因此该字段改为提审后 best-effort 同步并发出显式 warning，不会阻断已经具备 manifest 数据类别、reviewer notes、listing 描述和随包 `docs/privacy.md` 的提审；若 Developer Hub 暴露该字段，维护者需手动回填。首次与后续公开提审都必须先准备未被任一 AMO channel 使用的新扩展版本。
- v0.3.62 起，Chrome / Firefox 发布包移除默认授予的 `http://*/*` 宽泛主机权限；当前固定权限覆盖 B站 / 小红书 / 抖音 / TikTok / YouTube / X / 知乎 / Reddit / Linux.do / V2EX / 微博 / Bangumi / Instagram 和 `127.0.0.1` / `localhost` 本机后端。`https://linux.do/*` 只用于同源只读任务、普通页行为 adapter 与 `_t` 布尔存在性判断，不上传 Cookie 值。局域网或远程后端通过 `optional_host_permissions` 在用户显式保存地址时请求对应 `scheme://host/*`，实际请求仍固定到配置端口。
- v0.3.64 起，Chrome / Firefox 发布包不再声明 `tabs` permission；后台任务仍可使用 `chrome.tabs.create/update/remove/onUpdated/sendMessage` 打开、导航和清理受支持平台任务页，发布包仅保留实际需要的最小 permission 集合。
- 插件更新不走后端自动更新 API：商店安装版本由 Chrome / Edge / Firefox 原生更新；GitHub Release 下载的 Chrome zip / Firefox signed XPI / Firefox 临时 zip / Safari dmg、开发者模式加载和临时加载用户按 release 页面下载新版并重新加载。

Chrome Web Store 上传自动化走官方 API v2，不使用第三方上传 action：

- 本地上传：`cd extension && npm run webstore:upload -- --zip openbiliclaw-extension-vX.Y.Z.zip`
- 本地上传并提交审核：`cd extension && npm run webstore:upload -- --zip openbiliclaw-extension-vX.Y.Z.zip --publish`
- GitHub Actions：手动运行 `Publish Chrome Web Store Package` workflow；默认只上传 zip，不提交审核，勾选 `publish` 才调用 Chrome Web Store `publish` API。若上一版仍在审核且必须用新版替换，可显式勾选 `replace_pending`；脚本仅在上传返回官方 `NOT_UPDATEABLE` 时调用 `cancelSubmission` 撤回旧审核并重试一次，默认关闭且不会吞掉其它上传错误。
- 需要在本地环境变量或 GitHub Secrets 设置：`CHROME_WEBSTORE_CLIENT_ID`、`CHROME_WEBSTORE_CLIENT_SECRET`、`CHROME_WEBSTORE_REFRESH_TOKEN`、`CHROME_WEBSTORE_PUBLISHER_ID`、`CHROME_WEBSTORE_EXTENSION_ID`。
- `CHROME_WEBSTORE_REFRESH_TOKEN` 必须由拥有该 Chrome Web Store item 管理权限的 Google 账号生成，OAuth scope 为 `https://www.googleapis.com/auth/chromewebstore`。
- Chrome Web Store 详情页文案与三张 1280×800 截图的上传顺序维护在 `docs/chrome-webstore-listing.md`。`scripts/build_chrome_webstore_demo_covers.py` 先确定性生成七条推荐 + 一个惊喜推荐使用的 8 张本地插画封面；`scripts/chrome_webstore_demo.py` 只通过固定假域名和本机 `/api/image-proxy` 返回这些素材，不读取真实配置 / 数据库；`scripts/capture_chrome_webstore_ui.py` 只允许 loopback 请求，等待封面解码后实拍桌面 Web、移动 Web 和 unpacked 插件 UI；`scripts/build_chrome_webstore_assets.py` 最终只生成 `01-seven-platform-recommendations.png`、`02-three-surfaces.png` 和 `03-truthful-status-local-data.png`。`tests/test_chrome_webstore_demo.py` / `tests/test_chrome_webstore_listing.py` 锁定封面主机、尺寸、文件顺序和 1280×800 成品合同。
- 商店文案 API bridge 使用独立 workflow `Update Chrome Web Store Listing` 和 `extension/scripts/chrome-webstore-metadata.mjs`。默认 `probe` 只读 v1.1 draft 并输出字段名、长度和 SHA-256；只有 response 明确暴露 `summary` / `description` 与 listing identity 时，显式 `apply + replace_pending + publish` 才会按「探测 → 状态 → 撤审（如需要）→ allowlist PUT → 精确 GET 回读 → v2 publish → PENDING_REVIEW 校验」执行。任何认证、schema 或回读失败都会在写入 / 提审前相应停止，日志不输出 token 或 draft 原文；该 workflow 不上传 ZIP。
- Chrome Web Store API v1.1 已弃用且只支持到 2026-10-15；其公开 `Item` resource 没有承诺详情页文案字段，因此 probe 不支持时必须回到 Developer Dashboard，不得猜测 Dashboard 私有 RPC。API v2 仍只负责包上传、状态、撤审、提审和 rollout；截图没有公开写 API，三张 PNG 仍需在 Dashboard 替换。
- Chrome Web Store 隐私权政策网址可填写 `https://github.com/whiteguo233/OpenBiliClaw/blob/main/docs/privacy.md`；该文档说明插件单一用途、权限理由、数据类型、本地后端数据流和无远程代码声明。

后端源码更新仍只通过 `backend-v*` tag 标记，桌面安装包仍由 `desktop-v*` workflow 构建；两者都会同步到 `openbiliclaw-v*` 聚合 Release，避免 GitHub Releases 首页只露出某一个通道。

## 手动联调

1. 在项目根目录启动后端：

```bash
openbiliclaw start
```

2. 在 `extension/` 目录构建插件：

```bash
npm run build
```

3. 在 Chrome 的扩展管理页加载 `extension/` 目录
4. 打开 B 站首页、搜索页、视频页，执行点击、搜索、播放、暂停、滚动等行为
5. 观察后端 `/api/events` 写入效果，或直接查看 SQLite `events` 表

目前已通过真实联调确认：

- `collector` 能在首页和搜索页成功注入
- `service worker` 能启动并批量上报
- `/api/events` 能接收插件预检请求与事件批次
- SQLite `events` 表已能写入 `snapshot` 事件
- popup 能根据 `/api/ping`（连接徽章活性，404 回退 `/api/health`）、`/api/health`（embedding / profile 就绪）与 `/api/recommendations` 切换在线、空状态与推荐列表展示；如果打开时后端尚未就绪，side panel 会离线短轮询 `/api/ping`，后端启动后自动恢复在线状态并刷新推荐
- side panel 页面反馈按钮已能经 `/api/feedback` 写回推荐表和事件层
- side panel 现已支持 `推荐 / 内容库 / 画像 / 对话` 四个一级 tab，内容库内含 `稍后再看 / 收藏 / 历史记录` 三个子项；历史与 PC Web、移动 Web 共用 30 天、三分类、cursor 分页及多 context 独立恢复语义
- side panel 聊天信号已进入后端学习链，但仍采用受控积累，不会因为单轮聊天立即重写画像
- side panel 聊天已支持 durable turn 恢复：主聊天、惊喜推荐内聊和兴趣猜测内聊在页面 reload 后会按 `turn_id` 从后端恢复 pending / completed / failed 状态
- side panel 推荐、画像和聊天回复现在共用“老B友”动态语气，不再固定成一套机械模板
- side panel 能根据 `/api/runtime-status` 切换“先初始化 / 正在补货 / 推荐可用”三态
- side panel 现在还能通过 websocket 看到“开始补候选 / 当前跑到哪个策略 / 刚补进几条新的 / 这批先换好了”这类实时运行状态
- service worker 现在会在高置信推荐出现时触发浏览器通知，并通过后端回写 `notification_sent`
- service worker 现在也会拉取认知变化通知；如果最近系统对用户形成了新的高置信理解，会发一条更克制的“阿B 又对你多看清了一点”提醒
- side panel 新版亮色布局已通过本地静态结构检查，四个一级视图与内容库三个子视图结构渲染正常
- 小红书 `bootstrap_profile` 任务已通过单元测试覆盖：dispatcher 识别任务类型并能跟随 profile URL 二次执行，executor 可从 mock `__INITIAL_STATE__` 的 saved / liked / history 分组提取 scoped notes，并能用 `partial` 批次在滚动任务中持续回传新增结果
- 抖音 `bootstrap_profile` 任务已通过扩展和后端回归覆盖：`RENDER_DATA` 只提供已显式登录的候选，`profile/self` MAIN-world bridge 对当前账号做最终权威确认（冲突时 profile 优先、未确认不缓存），API harvester 可分页拉取四个 scope 并报告后续页错误；dispatcher 的 partial 批次会在后端合并、去重并转成统一 memory 事件，身份 / 分页不完整时最终状态保持为 `degraded` 而不是伪装 `ok`
- 抖音 `search` / `hot` / `feed` 任务已通过扩展回归覆盖：dispatcher 三类 discovery 都从抖音首页启动；search 会通过首页搜索框提交并用 `search_navigation_ok` 校验是否进入真实搜索结果路由；content script 声明 search / hot 均支持 DOM interaction + passive fetch tap + active API bridge，feed 仍是 DOM interaction + passive fetch tap；fetch / XHR tap 可被动转发页面自身 search / related / feed 响应，并按目标 scope 过滤结果；`search-douyin -k 猫 --max-items-per-keyword 10 -w 180` 可用于 smoke `dy_search` 候选，`discover-douyin --source search --keyword 猫 --limit 5 --no-cache --no-evaluate` 可预览 `dy-plugin-search` 候选
- 知乎 `bootstrap_events` / `search` / `hot` / `feed` / `creator` / `related` 任务已通过扩展单测覆盖：executor 能解析浏览历史、收藏夹、个人动态点赞/收藏，并能把 search_v3、热榜、首页推荐、作者页、问题相关 mock 响应归一化为 `zhihu_*` 候选；`discover --source zhihu` 可验证正式 producer 流程，`discover-zhihu* -n 10 -w 240` 可用于分支级真实插件 smoke
- Linux.do `bootstrap_events` / `search` / `hot` / `feed` / `creator` / `related` 已通过 fixture、typecheck 与 Chrome/Firefox 构建；实际安装的 Chrome unpacked extension 已完成真实登录只读 E2E，Firefox 仍只声明构建和自动化验证完成
- V2EX 已接入后端匿名公开 discovery、可选 PAT 和扩展只读 bootstrap：`discover-v2ex*` 是只读 smoke，`discover --source v2ex` 使用正式 producer 和共享候选池；四个 bootstrap scope 的结果按 Topic 聚合回复，并在后端 identity gate 通过后写入账号分区事件和 Node affinity。executor 先校验目标 route 与 `#Main` 页面壳，错误路由不会被当成空 scope；dispatcher 只有在分页耗尽时才把 scope 标成 complete，并以渲染后的 `.page_current` 处理 V2EX“越界 URL 仍显示末页”的真实行为，避免重复末页直到上限。达到条目上限仍显式 `item_limit_reached`，达到 `max_pages_per_scope` 同样保持 partial。首次完整 guided 收藏 scope 会种下基线；后续连续第二次完整快照仍缺失才生成 retraction，重新收藏按新 generation 恢复。任务 lease、MV3 session 恢复、全局来源 mutex、idle / absolute deadline 和逐字节相同的结果重试都已落地；只有后端 2xx ACK 后才清理本地 pending payload。桌面设置页与 popup 可选择冲突身份，账号切换只在完整画像提交后激活，新旧账号事件 / Affinity / 快照互相隔离。2026-08-09 已用 `8420`、已安装开发扩展和真实登录态完成 4 / 19 / 1 / 0、24 条 canonical 事件的全 scope E2E

## 当前限制

- 行为按钮识别基于 DOM 文本、类名和 `aria-label`，不是服务端最终结果确认
- 采集范围优先覆盖首页、搜索页和视频页，未承诺所有 B 站模板完全一致
- side panel 主聊天和内联聊天回复已由后端 `chat_turns` 持久化；仍不提供完整聊天管理界面、删除能力或跨设备同步
- inline comment 采用轻量输入，不支持复杂反馈历史浏览
- side panel 视觉验证当前以静态快照 + extension 构建回归为主，仍建议结合真实后端做一次手动联调
- 八源账号周期回拉默认关闭；显式设置 `source_incremental_enabled=true` 后，还要求至少一个 background runtime-stream 连接及对应平台有效登录态。自动测试只覆盖 dispatcher/协议，真实账号烟测必须在已安装扩展环境单独执行，不能用普通网页自动化冒充；Linux.do 已完成 Chrome 安装版真实登录只读 E2E，Firefox 同等安装版验收仍待执行。GitHub 不属于这八源，不需要也不会使用已安装扩展
- V2EX 任务桥已接入 `*.v2ex.com` host permission、登录布尔心跳和四个只读 scope；当前仍没有 Cookie 值上报、私信读取或站内写操作。登出心跳会清除旧 observed identity；完整收藏 scope 会驱动后端双快照 retraction outbox，错误 route、条目 / 页数截断和失败 scope 不会推进缺失计数。已安装扩展 + 真实登录浏览器 E2E 已通过；自动化回归仍不能替代不同账号、隐藏主题和大收藏量账号的额外真机覆盖
- 浏览器通知当前只推送一条最高分未通知内容，不做通知中心或多条队列
- 惊喜推荐当前只维护一个首屏候选位，不做多条历史收件箱；`稍后看` / `收藏`
  已通过 `/api/saved/*` 长期持久化，只有 `忽略` 仍是当前候选队列的本地展示动作
- 认知变化通知当前只提示最重要的一条，不支持用户确认/反驳，也不会在插件里维护完整通知历史
- 聚合型认知卡片如果后端暂时拿不到可信标题，会保守显示为“基于最近几条相关内容”，不会伪造具体视频名
- “换一批”依赖 discovery pool 当前已有候选；如果候选池本身供给不足，仍可能提示“池子里这会儿还没刷出新的”，但已有推荐卡片会保留，不会被空响应清掉
- 自动续页同样依赖 discovery pool 当前已有候选；如果池子暂时不够，续页结果可能少于 10 条，甚至直接提示先等后台再补一点新的
- 池子摘要里的“最近在补”目前基于策略和候选标签做轻量聚合，属于方向提示，不是精确 taxonomy
- 小红书初始化导入是 best-effort：后端不登录、不爬取小红书，只等待插件在用户已登录浏览器里解析页面；收藏/点赞/浏览记录任一 scope 不暴露时，会跳过该 scope。普通推荐流不会被标成 `xhs_history`；受控滚动只在任务显式设置 `max_scroll_rounds` 时启用

### Agent 网页与笔记能力

移动 Web 和插件 popup 共用后端 search_web/read_webpage 与聊天笔记读写，无需
另开页面：现有 SSE 工具过程、来源链接、通用审批卡支持这些能力。delete_memory
需批准后执行且校验原值，保存/更正仍沿用明确用户请求触发的 soft_write。
共享 Markdown 渲染器将正文中的裸 http(s) 来源安全转为链接，代码与已有链接不重复
处理；popup 构建时同步同一脚本，移动端与桌面端直接使用后端共享资源。

### 2026-10-02 聊天真实请求复验

Popup 按当前回合和 hop 累积 `delta`，历史刷新/会话切回可恢复临时正文；`thinking` 清掉工具中间文本，`final`/`done` 权威全文替换，未收到 `done` 仍走恢复流程。新开待聊卡片成功后自动折叠列表并滚动到卡片，防止窄窗口列表把聊天区压到零高度；失败时保留列表重试入口。HTTP 接口不变。

首次发送和历史恢复使用已有 turn 直接建立 agent SSE，不在连接前用 GET 唤醒后台补算；断流后仍回到 durable GET 恢复。这样保留断线恢复，同时避免刚发送就退化为最终正文重放。


### 自定义网站设置 API

popup 打开设置时，移动 Web 打开设置弹层时调用 `GET /api/custom-sources`。
三端共用来源管理组件，API 请求沿用各端既有鉴权：popup 使用 `popup-api.requestJson`，
移动端使用 `web/js/api.requestJson`。名称、1–20 份候选池占比、5–10080 分钟间隔由
`PATCH /api/custom-sources/{source_id}` 单独保存，启停也使用 PATCH；归档前显示确认，
随后 DELETE。最近运行通过 `GET /{source_id}/runs` 读取，来源卡片与运行列表不做
周期刷新，打开设置也不触发站点探测。插件与移动端请求 helper 接受 DELETE 的 JSON
成功响应，也将无响应体的 HTTP `204` 视为成功并返回 `null`。
列表 GET 则必须含 `items` 与 `executors` 数组；共享组件拒绝不完整响应并保留来源卡、
编辑值、份额和执行器状态。保存成功与后续刷新失败分别反馈，不把空响应当成来源已清空。

保存与启停按钮是用户显式操作，直接调用管理 API；聊天工具
`prepare_discovery_source/trial_discovery_source` 为 `soft_write`，
`activate_discovery_source/manage_discovery_source` 为 `hard_write`，仍由确认卡批准后执行。
共享聊天组件显示中文工具进度与确认动作名称，保留服务端从草稿或来源生成的具体审批
摘要；恢复待批准记录后仍显示网站、目标及配置，而不是仅显示 opaque draft ID。

共享组件根据后端能力显示 Ego 状态。托管环境通常在安装或部署时自动准备，未准备完成
时可点击「准备 Ego Lite」补救，通过 `POST /api/custom-sources/executors/ego/prepare`
触发。准备中每 3 秒读取来源列表的 `executors`，仅更新执行器提示，不覆盖来源字段
编辑；页面或设置区域不可见时不发送轮询，组件销毁后清理定时器。`setup_state`、
`connection_state` 和 `detail` 用于显示结果，已准备且空闲退出时说明会按需后台启动。
组件不从客户端操作系统推断后端能力，也不为网页来源切换执行器。

「去聊一聊添加网站」复用当前对话入口；登录失效的来源可点「重新登录」，先 POST
`/{source_id}/login`，再进入同后端 origin 的 `takeover_url`。popup 在新标签打开；
移动端在当前页进入接管页，避免异步弹窗被浏览器拦截。设置不采集网站密码或 Cookie。
移动设置关闭或重开时销毁旧组件，晚到响应不会覆盖新界面。

移动 Web 的来源共享资源使用相对路径。部署在 `/claw/m/` 等代理前缀时，来源接管进入
同一前缀下的 `/claw/m/desktop/source-login.html`；接管 API 与返回聊天链接也保留该前缀。
兼容后端返回的根路径接管 URL，但仍只接受同源、固定接管页和有效 `draft_id`，不接受
任意跳转地址或凭据 URL。桌面接管页同样按所在路径保留 API 和返回入口的前缀。

组件脚本和样式由现有 extension build 的 `web/shared/` 复制流程打包，不依赖远程脚本。
popup 候选池比例区按网站名称逐项显示独立份额；移动设置直接编辑同一站点份额。
旧版公开 Web recipe 设置仍是兼容入口，与新的动态来源分开显示。
### 来源卡片启用框可访问性（2026-10-10）

来源关闭后卡片折叠、禁止展开，但嵌套的启用复选框必须仍可操作。`syncSourceCardEnabledState()` 以 `data-source-off` 控制折叠行为，不在包裹复选框的祖先节点设置 `aria-disabled=true`，避免读屏器和浏览器自动化把重新启用入口也判定为禁用。TikTok 安装版设置页关闭→保存→重新开启回归覆盖该边界。

## TikTok full-source 修复验收（2026-10-11）

- dispatcher 接受真实 `bootstrap_profile + scopes[] + max_items_per_scope`，在后台自有 tab 顺序执行四 scope；校验实际 sender tab、固定首次 viewer 身份形式，每 scope 最多 300。
- content 只接受本人 profile 的目标列表或明确选中 tabpanel，登录墙优先；拒绝全页 DOM fallback、陌生人 profile。每轮采集先持久化再继续，整页导航重入和重复消息可恢复。
- partial/final 使用 durable FIFO，持久 idle deadline 为 120 秒、absolute deadline 最多 360 秒，仅业务进展可延长 idle；后续 timeout 不覆盖未 ACK 行；scope 失败保留既有 rows/degraded。native-save 等待/确认阶段重新核对当前视频，防 SPA 串视频。
- fixtures / Python↔TS 协议测试不代表已安装真站验收；Chrome 控制连接当前失败。详见 [台账](../platform-source-acceptance.tiktok.md)。

后端 CI 显式使用 Node 22 执行 Python next-task → 原始 TypeScript dispatcher → API ingress 协议回归，防止两端各自单测通过却不能互通；此测试使用合成浏览器响应。


### TikTok 登录墙文本边界

TikTok 内容脚本的 `detectTiktokAccessState` 仅以页面可见文字作为登录墙文字依据，避免 SSR/翻译脚本中的登录文案误报；可见登录控件仍优先，缺少正向登录证据仍失败关闭。开发热重载可通过 `POST /api/extension/reload` 广播到当前已连接的扩展；装载路径与产物摘要必须另行核对。

2026-10-14 已用该本地入口完成 TikTok 修复包实机热加载：先比较注册目录的 manifest/生成文件，保留已有配置改动，再更新实际不同的产物，核对 delivered 与重连并用新建任务页验收。Chrome 管理通道不可用不必然阻塞该路径；delivered 本身只证明广播送达，不证明收藏成功，仍须核对正式任务终态与新文档持久化结果，详见 [TikTok 验收](../platform-source-acceptance.tiktok.md)。

`runScope` 在执行前有界等待可识别的已登录 viewer；本人资料导航等待页面 URL 与身份标题一致，最多 10 秒，不以点击成功代替归属证据。原 task idle/absolute deadline 与累计预算仍生效。

渲染等待同时限制轮数和墙钟时间；已在本人 URL 时原地等待标题，避免重复点击资料入口导致整页导航恢复循环。

本人资料归属验证兼容 `user-title` / `user-subtitle` 两个可见身份标题；必须精确匹配 viewer handle，并继续要求本人 URL。

TikTok 每 scope 的基础预算由 30 秒调整为 60 秒，覆盖新增渲染等待和整页恢复；滚动预算公式、360 秒绝对上限与 120 秒 idle 限制保持。

范围切换后先有界等待 `resolveTiktokScopeRoot` 成功，再进入收集器；未确认范围的容器不回退为整页扫描。


### TikTok 分阶段渲染与回传有界等待（2026-10-11）

- 本人标题出现后，喜欢/收藏标签仍可能尚未挂载；`navigateToProfileTab` 单独等待目标可见入口（最多 10 秒），然后点击并等待已证明的 scope root。实机已从提前 `scope_tab_not_found` 推进到 `liked-tab[aria-selected=true]`；列表识别尚未通过，不扩大为整页抓取。
- 公共 API `TiktokTaskResultRetryOptions.requestTimeoutMs` 为结果回传单次尝试的可选上限，默认且最大 10 秒，覆盖 URL 解析与 POST。超时中止请求并释放串行等待，原 canonical body 留在 durable FIFO；迟到的 URL 解析不再发送 POST。回调重试不会重做上游收藏动作。
- 已用永不完成的 POST 和迟到 URL 解析验证：失败可退出，原结果不丢失，恢复后按原 body 重放。该回归不冒充真实断连原因；本轮后续浏览器断连来自临时诊断包构建失败。


### TikTok 当前桌面页兼容与消息注册等待（2026-10-11）

| 已实现行为 | 验证边界 |
| --- | --- |
| 喜欢/收藏/关注显式空态 | 当前页面形态的回归包括未知 viewer、他人弹窗、followers、隐藏/空白/通用错误等反例；不扩大到任意 main 下的视频列表。 |
| session viewer 与设置页恢复 | canonical app-context user 需额外正向登录证据，显式 logout 覆盖 DOM；设置页无 nav-profile 时仍可识别 session viewer。 |
| 分阶段 hydration | 登录与本人标题最多等待 20 秒，关注弹窗最多 20 秒；scope 基础预算 90 秒，总绝对上限 360 秒与 idle 120 秒不变。 |
| 内容脚本投递 | 文档 complete/12 秒兜底之后，如果 receiver 尚未注册，以同一 scope 最多重试 20 秒；scope/任务切换或清理后停止，重试不延长任务 deadline，不重放站内写操作。 |

公开 API：`readTiktokUniversalData` 新增显式登出字段，`resolveTiktokScopeRoot` 可传预期 viewer；`TIKTOK_SCOPE_EXECUTE` 和 task-result wire 不变。Chrome/Firefox 构建只能证明可打包，不能替代已安装 Chrome 的账号链路验收；实时结果见[台账](../platform-source-acceptance.tiktok.md)。

### TikTok 慢加载和列表交接修复（2026-10-12）

| 已实现行为 | 验证边界 |
| --- | --- |
| 列表内容晚于标签挂载 | 喜欢/收藏/历史 scope root 最多等待 60 秒，关注仍 20 秒；没有已证明的容器仍失败，不扩大到整页采集。dispatcher 的 idle/absolute deadline 仍优先。 |
| scope 结果与下一 scope 交接 | 结果持久化后、等待后台 ACK 前释放采集锁；旧回调清理只能释放自己的锁和存储记录。同一文档在上一结果 ACK 前收到下一列表任务不再被忽略。 |
| 原生收藏登录 hydration | 复用 TikTok 正向登录证据，明确登录墙或显式 logout 可提前终止；尚未挂载登录控件时继续等待，匿名上传按钮不能证明登录。 |

公共 API：`waitForNativeSaveReadiness(ready, sleep, timeoutMs=10_000)` 新增可选等待预算（夹紧到 250–30,000ms，轮数和墙钟双重有界）；其他来源默认不变，TikTok save/verify 使用 20 秒。`TiktokNativeSaveEnvironment.isLoginRequired?()` 区分明确未登录和正在加载；wire、权限与配置均不变。真实验收状态见[台账](../platform-source-acceptance.tiktok.md)。

### TikTok 原生收藏视口与持久化确认（2026-10-12）

| 已实现行为 | 验证边界 |
| --- | --- |
| 精确视频的可见按钮 | 排除视口外、零尺寸和被裁切的控件，避免下一条预加载视频导致候选歧义；优先点击唯一可见的内层 button，多个内层按钮拒绝执行。 |
| 当前桌面书签状态 | `favorite-icon` 内唯一 `SpanBookmarkWrapper` SVG 的已观察金色 `rgb(250, 206, 21)` 可作为即时选中态；继续支持 aria 和明确“取消收藏”文案，不把任意黄色图标当作收藏。 |
| 刷新后持久化 | TikTok 的 `synced` / `already_synced` 即时结果也降为待确认，沿用一次刷新、新文档与 `verification_only` 路径；只有新文档的 `already_synced` 才能成功。无法刷新/未见新文档/再次未确认均失败，绝不再点一次。其他来源语义不变。 |

公开函数和 wire 字段不变；`createTiktokBrowserEnvironment` 的实现与 `runNativeSaveTask` 的 TikTok 成功条件收紧，无新增权限、依赖、配置或架构连线。真实授权测试观察到请求成功和临时金色图标，但刷新后 25 秒仍未收藏，不能据此宣称原生写入通过；见[验收台账](../platform-source-acceptance.tiktok.md)。

### TikTok scope 接收确认（2026-10-12）

四列表真实复查仍出现喜欢已完成、下一 scope idle 超时，暴露原先把 `tabs.sendMessage` resolve 等同于执行接收的缺口。`TIKTOK_SCOPE_EXECUTE` 现在回复 `{accepted, task_id, scope}`：content 先持久化记录和 session 恢复指针，再允许肯定 ACK；重复同任务/同 scope 仅在可恢复后 ACK，忙于其它 scope 或存储失败拒绝接收。`executeTiktokScopeOnce(data, onAccepted?)` 新增可选回调。

后台每次接收 ACK 最多等待 1 秒，缺失/错误 scope/否定/断开的 ACK 都沿原 20 秒投递预算重试同一只读 scope；正向 ACK 必须与任务和 scope 同时匹配。重试不扩展 idle/absolute deadline，不重放 native save。该改动补齐现有 dispatcher↔content 通道的接收边界，后端 wire、浏览器权限与配置不变；真实连续任务结果见[台账](../platform-source-acceptance.tiktok.md)。


### TikTok 收藏请求完成观察（2026-10-13）

| 已实现行为 | 验证边界 |
| --- | --- |
| 先观察再点击 | `TiktokNativeSaveEnvironment.watchFavoriteRequest(contentId)` 返回 `TiktokFavoriteRequestWatch`（`isComplete()` / `dispose()`）或 null；浏览器不支持观察时不执行写入。 |
| 乐观 UI 不提前刷新 | 原生按钮已变金色仍须等待网页自身请求完成；只匹配同源 `/api/item/collect/`、`action=1`、精确 `itemId`、本次观察后的 fetch/XHR Resource Timing。不读取 Cookie 或响应体，不构造请求。 |
| 完成与保存分开确认 | 观察请求完成不是证明服务端保存；runner 仍必须刷新并从新文档只读确认。未完成最多等待原有 100 轮/100ms 确认预算，未确认不报成功；所有退出路径释放观察器。 |

只增加 content 内部环境接口，不改变后台 wire、权限、配置或跨模块架构。回归覆盖请求未完成时不刷新、旧请求/其他视频/取消收藏/异源请求不计入，以及观察器清理。实机人工点击等待响应后仍不保留收藏，详见 [TikTok 验收](../platform-source-acceptance.tiktok.md)。

### 多语言（v0.3.230+）

设置 → 通用 → **默认语言（所有端共用）** 提供 `简体中文` / `繁體中文` / `English`，与 Web / CLI 共用同一份
`[general].language`。侧边栏在 `initializePopup()` 最先初始化 `/shared/i18n.js`，目录由构建
脚本从 `src/openbiliclaw/i18n/ui/` 复制到 `popup/locales/`（`extension/popup/locales/` 已
gitignore），因此后端不可达时插件自身界面仍可本地化；后端恢复后 `refreshConfig` 会按最新
`language` 再切一次。`bg` / 通知里的用户可见文案随 `/i18n/ui` 目录一起覆盖。完整契约见
[多语言模块](i18n.md)。

2026-11-08：共享来源管理组件区分托管 Ego 的已准备空闲状态与故障，前者显示「已准备，按需启动」，不提供重复安装／手动打开建议；公开 Feed 仍无需 Ego。扩展回归 1833 项通过，包含 Chrome 构建和模块加载检查；共享组件另有 DOM 单元测试及真实 PC 页面验证。本轮没有重新加载已安装的扩展包。

### 免费聊天后台恢复（2026-11-05）

| 已实现能力 | 行为 |
| --- | --- |
| 流式暂时故障 | `streamAgentChatTurn()` 保留SSE的 `retrying` 为异常的 `agentRetrying`；`popupDriveAgentStream()` 保留消息pending并交回现有轮询，直到服务端完成或真正失败。 |

公开函数签名不变，错误对象新增上述布尔标记；终态错误仍沿用 `agentStreamError`。共享移动Web采用相同区分。手工验证：开启免费方案、创建聊天，在首段前中断测试连接，看到后台重试提示后读取同一turn结果；完成消息重连不重复执行。证据与重复步骤见[验收](../testing/2026-11-05-sponsored-resilience.md)。


### 初始化期间的对话错误（2026-11-05）

已实现：插件与 PC/手机共用的 `contextErrorMessage` 保留后端初始化守卫的扁平错误详情；初始化期间未送出的草稿不会误报成内容问题。公开共享 helper 签名、发送与持久队列协议不变，新增实际错误形状回归。

### Safari 公证票据网络恢复（2026-11-08）

打包内部 `stapleNotarizationTicket(path)` 对 staple、validate 分别最多四次执行，每次限时 60 秒，仅重试明确 Apple 网络错误或命令超时，退避 5／15／30 秒。永久票据或签名错误立即失败，未成功验证不产出可发布包；已接受的公证不会因票据重试而再次提交。功能 JS、清单和商店包不变。
