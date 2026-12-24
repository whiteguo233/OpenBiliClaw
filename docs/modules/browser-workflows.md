# Browser discovery workflows

浏览器发现由真实 Ego Lite 宿主执行声明式流程；聊天负责建立和修改来源，
调度、去重、评估和入池沿用统一发现链路。新建来源的 `auto` 只对实际解析成功的
RSS / Atom / JSON Feed 选择 HTTP，普通网页选择 `ego`。旧 HTTP Sitemap / 静态列表
与已保存的 Playwright 流程保留兼容；更新流程默认沿用原执行器，不自动迁移。

macOS 源码安装和桌面安装后首次启动自动准备专用 Ego Lite，不必等添加网页。
服务部署启动也会补齐尚未准备的环境；后续采集按需启动已准备的宿主。
真实验收及平台限制见[本轮记录](../testing/2026-10-22-ego-lite-discovery-e2e.md)；
安装检测和历史 Playwright 记录不计作 Ego 网站执行证据。最新部署恢复与聊天入池见
[部署端到端复验](../testing/2026-10-23-ego-live-deployment-e2e.md)。

## 已实现能力

| 能力 | 行为 |
| --- | --- |
| 持续故障与恢复记录 | 普通采集连续 3 次失败后提醒，登录／验证立即提醒；同一故障期间不重复写历史。成功采集／发布恢复版本后清除当前问题并保留恢复事件。已停用来源不显示当前提醒 |
| 已有平台的独立网页源 | V2EX 等已注册平台可走 Ego 创建独立 `custom_` 来源；试跑、审批和同源限制保留，不借用专用适配器凭据 |
| 持久待处理提醒 | 采集确认登录失效／人工验证后暂停该流程，强制刷新也不绕过；来源份额与策略保留。`source_attention` 从已启用来源与未发布草稿投影一条提醒，Web／原生 App 消息入口和设置可恢复；成功试采并发布才解除 |
| 网站安全验证 | 明确的 403/503 Document + 验证页标题和可见验证文字进入人工接管；不让模型误询新网址，不将验证文字当候选 |
| 验证域授权 | 明确验证页中被拒的 iframe origin 可列入人工授权选项；不自动授权，不将普通广告 iframe 或静态资源当成登录页；刷新和操作后移除过期选项 |
| 接管内嵌页 | 人工模式允许同一自有页面的受控 iframe，继续校验内容／已授权登录 origin；子会话执行前安装守卫，共享请求与流量预算，后台、弹窗和 worker 仍拒绝 |
| 非语义新闻列表 | 表格／article 行与带链接的标题共享 16 组结构证据、总计 100 元素的上限；保留头尾样本，避免前置侧栏耗尽观察额度。模型仍须根据原目标编制并真实试跑，不写死站点选择器 |
| 重复列表证据 | 抽样行提供同一容器内至少两条记录共享的结构与实际匹配数，避免编制把某条内容编号写入祖先 class 选择器；原始证据和用户过滤条件保留 |
| 流程编译 | `version=1`；只接受导航、搜索、等待、链接和最终采集；拒绝代码、秘密字段、临时 snapshot ref 和越界预算 |
| 动态参数 | `query`、`date_from`、`date_to` 每轮替换；URL 参数进行编码 |
| 标准提取 | 标题、URL、作者、发布时间、摘要；浏览器网页条目明确标为 `article`；支持下一页、循环检测、条数和页数限制 |
| 手机登录返回 | 移动网页/PWA 的设置和聊天入口保留在 `/m/` 范围，接管页返回 `/m/#/chat`；桌面行为不变，Flutter 原生 APP 单独验收 |
| 登录会话 | 不透明 session ID 映射到应用拥有的 Ego task space 和固定 profile ID；显式独立新来源默认新建会话，Ego profile 仍共享 Cookie；追加现有来源或显式选择旧会话时复用 |
| 冷启动空间 ID 回收 | 宿主代次已变化且原逻辑名称缺失时，若数字 ID 已被另一个当前代次的应用会话占用，可重新创建原命名空间；需匹配私有记录、宿主、profile、真实 agent ownership。未知占用、用户所有、改名、同名空间仍拒绝 |
| 原生开页超时恢复 | 只在托管原生初始化超时后，释放失败会话并尝试独占租约；没有其他会话才停止失效宿主，让原有一次重试自动冷启动。总预算不延长，不重放已经开始的采集步骤、登录操作或其他错误 |
| DOM 就绪等待 | 完整加载文档仍稳定等待 1.5 秒；已提交、已解析的 `interactive` 文档在相同 loader／URL 稳定 8 秒后可读取，避免外围资源拖住整页加载。`loading` 或旧文档仍超时拒绝，最终 URL 仍授权，内容仍由原选择器与范围验证 |
| 人工接管 | 同一会话提供 viewport PNG、脱敏 DOM snapshot、点击／输入／按键；只允许在显式 interactive 模式调用 |
| 人工窗口恢复 | 人工接管建页和截图前恢复自己复用的最小化窗口，并等待窗口实际恢复；后台采集从不执行窗口恢复 |
| 空结果 | 必须匹配明确的空结果元素；找不到内容且没有空结果证据会报告提取失败 |
| 草稿 href 修正 | Ego 首次试采失败时，固定 DOM 证据可证明字段或零行 `:has` 条件的同源、无 query/hash 相对／绝对前缀误用；最多修正重试一次，成功非空后保存，已发布采集不自动改策略 |
| 草稿结构修正 | 对重复／嵌套 `:has` 导致的零条目失败，保留原基础行范围与完整链接过滤构造一个候选；真实试采后由模型按原意逐条审查实际样例，严格同意才保存；与 href 修正共用一次重试预算 |
| Ego Lite | 官方 `ego-browser nodejs` 加载仓库固定脚本，通过 `ego.sendCDPMessage` 执行；没有 Playwright 中转或静默回退 |
| 后台资源节流 | 非交互观察、试跑与采集跳过 Image／Media／Font 下载，保留 DOM、脚本、样式与数据请求；跳过的资源不占传输预算，仍观察域名授权以支持之后的完整交互页。人工接管保留原加载方式，250 请求、单响应 4 MiB／总量 16 MiB 上限不放宽 |
| 页面观察 | 导航在 30 秒内等待文档完成并稳定 1.5 秒，自动跳转后重新计时；长表格／文章列表分散抽样，保留带 ID 链接的真实 class selector、脱敏前的入口一致性和相对 href 属性前缀 |
| 卡片字段观察 | 最多 16 个抽样内容行各带最多 8 个可见标题／段落／时间／span 字段及相对选择器，避免长页头挤掉卡片内真实标题和摘要；编制优先独立标题字段，不把整张卡片混合文字用作标题 |
| 托管准备 | 源码安装及桌面首次启动自动下载官方应用、校验签名、完成专用 profile 首次设置并验证原生连接；网页建源、设置页和 CLI 保留重试 |
| 建源等待部署准备 | 聊天遇到部署准备正在运行时有界等待并复用其结果；成功后继续观察，真实失败才保留失败草稿，取消等待不停止准备持有者 |
| 首次设置恢复 | 下载传输与安全系统命令有界重试；设置响应超时后停止自己的宿主，再观察现有步骤继续，不要求用户重启；兼容 0.6.2.7 已观察到的“加入用户体验计划”选项并关闭它 |
| 原生会话就绪 | 初始化等待使用计划已有时限，避免将多步初始化总计提前截为 30 秒；单个原生命令仍限 30 秒，托管初始化超时仅重试一次并复用任务身份，宿主启动／导航／采集共同受整轮预算约束 |
| 托管宿主握手 | 冷启动原生就绪 CLI 最多等待 120 秒，覆盖实测约 70 秒的存活启动；整个连接阶段仍限 300 秒，避免每 20 秒提前杀掉有效启动 |
| 用户链接约束 | 用户明确给出的 `read.php?tid=` 等空值模板在页面内比较路径、参数存在及原属性分隔符，只返回布尔证据，不披露查询值或其他参数名 |
| 编制失败反馈 | 观察／编制超时返回明确说明并保留草稿；编制失败清除旧试跑成功标记，不能作为已验证来源激活 |
| 模型失败反馈 | 已知模型提供者执行失败转换成受控的工作流失败，保留草稿并给出重试说明；失败来源不会激活，不再因未捕获异常返回 500 |
| 网络失败反馈 | Ego 导航失败保留有界 `net::ERR_*` 枚举至试跑详情和正式运行记录；不保留浏览器原始错误文本、URL 或 query，不自动修改代理、证书、采集计划或增加重试 |
| 精确域名直连 | 显式保存精确域名后，托管 Ego 每次冷启动读取 macOS 当前手动代理规则与排除项，仅给指定域名追加直连；默认空列表。活跃会话保护、外部宿主及原请求权限保持，PAC/WPAD 无法安全合并时明确拒绝 |
| 状态轮询与清理 | 来源列表的同步环境检查在 API worker 线程执行，不阻塞 Ego 授权；会话关闭后拒绝新的普通 CDP／授权请求，仅允许自身窗口与目标清理 |
| 原生预算默认建议 | 新编制 Ego 流程向模型提供 120 秒总预算默认建议，覆盖冷启动与一次恢复；用户明确限制优先，已发布计划与 DSL 的缺省 45 秒不迁移。Ego 单次入口观察最多 120 秒，旧执行器仍为 60 秒 |
| 宿主回收 | 准备完成与最后一个采集会话共用托管宿主的默认 120 秒空闲回收；复用在线宿主也补挂回收，活跃会话租约阻止误停，CLI 退出时清理无会话宿主 |
| 托管后台运行 | macOS 官方 Ego 应用以自身 `--headless=new` 模式完成首次设置、观察、采集和接管截图；不显示本机浏览器窗口，登录仍在用户主动打开的接管页完成，空闲回收规则不变 |
| 代理合成 DNS | 本机域名解析全部落入 `198.18.0.0/15` 时，使用有界、TLS 校验的公共 DoH 重新验证；不将合成地址放行，私网／混合答案仍拒绝，网站路由不变 |
| 用户采集上限 | 明确的中英文条数／页数上限在试采前收紧并保存；日期、频率不当作条数；Feed 同样执行 |
| Windows Beta 托管执行 | 通过系统 PowerShell 安全模块校验已安装浏览器和 CLI 的 Authenticode 签名。官方 Ego 尚未首次打开时，可从 Windows 的安装注册信息识别浏览器及同版本 CLI。命名宿主以专用 profile 与无窗口空白页启动。校验原生 Node 的父进程和映像，应用与 Node 之间使用一次一密的回环握手。 |
| 环境边界 | macOS 自动安装准备，Windows Beta 需手动安装，Linux/Docker 暂无原生宿主。 |
| 历史兼容 | 已保存的 Playwright 流程继续使用原完整 Chromium 执行器；新建工具与 CLI 不再提供该选择 |

Windows 上 `EgoSetupManager.status()` 返回 `setup_mode=manual_install`，只读识别已安装程序。`await EgoSetupManager.prepare()` 验证签名、命名宿主与 Node 进程身份，握手失败时返回 `available=false` 和失败阶段。`EgoLiteWorkflowExecutor.open_session()` 在每个 Windows 会话创建 Task Space 前重新核验宿主身份。已发布 workflow 使用同一 `ego` 执行器 ID。设置页的域名直连偏好用于 macOS。

## 公共接口

- `ego_dom.mjs` 的固定 `SNAPSHOT_JS` 观察接口保留原字段；为 `h1` 至 `h6` 中的可见链接预留结构取样，和表格／article 共用原有总量上限。标题节点继续提供父级、重复路径及有界子字段证据，URL 查询值仍脱敏。

- `EgoRequestPolicy.authorize()` 复用公开 Web DNS 预检：仅已识别的全合成地址触发
  `resolve_public_addresses(..., use_public_dns=True)`。只向固定 DoH 服务发送域名；
  解析失败或非公网答案仍拒绝。Ego 的实际 socket 仍由官方宿主负责，不增加 DNS pin
  保证，不改写系统代理或指定站点直连规则。

- `EgoSetupManager` 的所有托管启动统一使用官方应用自身的无界面模式，包括临时
  loopback 调试端口上的首次设置及后续无调试端口的原生运行。无需用户配置，
  不切换浏览器或安装另一份 headless shell；失败仍按现有原因报告，不降级为有窗口
  启动。Web、插件、CLI 和原生 App 共用后端行为。截图及人工操作由原接管 API
  提供，后台检测到登录／验证不会自行打开客户端接管页。显式外部 Ego 宿主仍由
  使用者管理，本应用不重启或改变其显示模式。已运行的旧宿主在下一次正常冷启动
  时采用新参数；不为切换模式中断活跃会话。


- `browser_login_origins(observation)` 返回最多八个经 URL 校验的精确 origin：顶层被拒跳转，以及满足 `browser_verification_required` 的页面中被拒 iframe。`WorkflowService.record_login_observation(draft, observation)` 排除已授权域、更新草稿候选并返回带 `suggested_login_origins` 的观察；不保存页面正文或修改执行权限。takeover 首次打开、复用刷新和人工 action 共用该入口，只有显式提交已观察到的 `login_origin` 才加入人工会话授权。

- Ego snapshot 的 `repeated_path_selector` / `repeated_match_count` 仅为抽样行提供重复结构证据：最多检查五层祖先、500 个同标签兄弟与匹配节点，保留公共 class，要求全部命中仍属于该实际父容器且跨至少两个兄弟。单条、越界或超限不提供建议；原 `path_selector` 不改写。编制可据此避开每项编号，仍需保留排除条件、真实试跑与审批；不是自动扩大范围或迁移已发布流程。
- 固定 Ego 宿主只在 `interactive` 会话接纳自有父会话附加的 iframe，最多八个同时附加的子会话；安装完整请求／重定向守卫后才解除暂停。父会话脱离时递归撤销子会话，不操作其他任务的事件；同进程 iframe 走根会话相同守卫。所有会话共用原请求／传输上限，耗尽后拒绝新请求。`blocked_frame_origins` 区分被拒内嵌页和顶层 `blocked_navigation_origins`；广告 iframe 被拒不生成顶层登录跳转，子文档成功也不会清掉顶层 403。没有新增授权 API 或配置。
- `browser_verification_required(observation)` 识别有界、明确的验证页证据，普通正文、普通 403 或图片失败不触发。草稿返回 `needs_login` 和原生兼容的 `takeover_url`，验证页本身不强制声明需要账号登录；Ego 正式执行返回 `login_required` 暂停，并保留原范围。
- `CustomSourceStore.upsert_source(..., allow_dedicated_browser=False)` 的内部开关仅由成功试跑的 Ego 激活路径开启；普通来源写入默认仍拒绝专用平台域。

- Ego snapshot 的 `elements[].child_fields` 是抽样内容行内的有界文字证据，包含 `selector`、`class_selector` 和 `text`，最多检查每行前 80 个文本元素并返回 8 个；不读取输入值、不增加 URL 权限、仍最多 100 个顶层观察元素。过长路径使用真实 class/tag 选择器，编制及试跑仍需验证匹配范围。既有已发布计划不自动更改，字段修正通过原来源更新、真实试跑和审批发布。
- 固定原生宿主的 `interactive` 模式同时决定被动资源加载策略。后台 `Fetch.requestPaused` 对 Image／Media／Font 保留原请求域名授权观察后终止下载，不将此优化误报为资源超限；Document／Script／Stylesheet／XHR／Fetch 与所有实际传输仍走原规则。没有新增配置或模型可控开关；交互登录继续加载图片等资源并执行原预算。
- `GET /api/custom-sources/executors/ego/network` 只读返回 `direct_hosts`；`PUT` 显式替换最多 64 个精确 DNS 域名，不接受 URL、IP、通配符或代理规则。保存到数据库旁 `ego-managed/network.json`（0600），不会写系统网络设置或增加 TOML 字段。空闲宿主会安全退出，下次任务按新规则启动，无需重启后端；有采集／接管租约或准备锁时返回 409 且不改变规则。外部宿主／非 macOS 不允许写入。
- `EgoSetupManager.network_settings()` / `configure_direct_hosts(hosts)` 是上述接口的共享入口。规则持久化独立于临时握手状态；清空列表恢复原生系统代理发现。配置了域名时，每次启动物化同一组系统 HTTP/HTTPS/SOCKS 代理及原排除项，再追加精确域名；同次宿主保持该启动快照，下一次冷启动重新读取。PAC/WPAD、无法解析的规则或损坏的路由文件显式失败，不静默改为全站直连。不自动从某个网站的错误决定切换出口。
- `EgoLiteWorkflowSession.command()` 的导航异常仍使用 `ego_navigation_failed`；固定宿主仅在本次导航失败时附带安全网络枚举，Python 再次校验后写入 `detail`。后续导航先清除旧原因；登录和其他错误不混用该详情。正式 producer 将安全枚举追加至既有 `error` / `last_error` 字符串，不改变 API 字段。
- 会话恢复给固定原生宿主传递的 `current_owned_tasks` 只来自相同宿主／当前 PID／profile 的本应用私有会话文件，并限定到发生碰撞的数字 ID。它仅证明另一个已登记应用会话在冷启动后复用了 ID，不允许接管、修改或关闭那个空间；仍要求原逻辑名称不存在。
- 导航诊断可带 `navigation_ready_state=complete/interactive`。`interactive` 仅说明已解析 DOM 的有界读取条件满足，不代表所有资源加载成功或内容提取成功；后续截图、选择器、空结果、scope 和审批门照常执行。单次导航与父工作流总预算均不延长。
- `compile_browser_workflow(payload) -> BrowserWorkflowPlan`：保存前、运行前均校验。
- `WorkflowService.prepare()` / `author_browser()` 在编译后用用户明确的采集上限收紧预算，
  `prepare(separate_source=True)` 的全新来源在没有显式会话引用时生成独立 session；
  追加现有来源、更新流程或显式选择的同站会话继续复用，已有身份映射不被改写。
  同一计划用于试采和发布。只读网站观察不能提高这些上限；已有版本不被静默迁移。
  生成提示要求同时检查行与子链接上的排除标记、用户指定的反例；证据不足应补问。
  这是生成约束，不是任意自然语言条件的确定性验证器，启用前仍需核对样例。
- `BrowserWorkflowPlan.to_dict()`：持久化格式，不包含账号密码或 Cookie。
- `WorkflowService.fetch()` 将浏览器提取结果转换为 `source_platform=web`、
  `content_type=article`，供统一发现与推荐链路使用；不批量修改历史已入池条目。
- `WorkflowService.trial(draft_id)` 对 Ego 的零条目 `extraction_unverified` 可消费
  `BrowserWorkflowResult.observation.href_selector_repairs`，仅在草稿试跑内重试一次。
  证据由固定 `COLLECT_JS` 针对原 `item_selector` 的全部匹配行生成（超过 100 行则不修正），只列出
  `link_selector` / `title_selector`，不携带替代代码、URL query 或网页自由指令。
  每一行必须原字段无匹配、保留其他 CSS 约束后唯一匹配 anchor、解析 URL 符合原前缀，
  且真实 href 的根相对路径与原绝对 URL pathname 完全相同；修正后必须仍唯一命中原 anchor。
  同页采集上限以外的混合行也会阻止修正；实际输出条目仍受原 `max_items` 限制。
  此外，零匹配行可提供 `item_href_selector_repair: {origin}`：只支持单个终端
  `:has(a.class[href^="/path"])` 条件，把根相对前缀改成当前同源绝对前缀；完整保留
  行结构、anchor class 与路径条件，不移除过滤。修正候选不得超过 100 行，每一行的
  `:has` anchor、原 link/title 字段必须唯一且为同一节点，标题非空，原属性与解析地址
  都与预期绝对路径一致；跨 origin 的 base URL、已有匹配／混合行、空候选或歧义均拒绝。
  后端独立重建窄变更，保留入口、origin、其余步骤、查询、登录和预算。
  两类修正都拒绝 query/hash、跨 origin、CSS 转义／列表；item 修正只接受上述单个
  `:has`，不支持其他函数、复杂条件、编码路径或非根相对前缀。
  第二次真实试采成功且得到同源非空条目才替换草稿计划；异常、再次失败或空结果保留原计划
  并报告失败，不激活来源。正常 `fetch()` 与已发布定时采集严格执行保存的策略。
- 固定 `COLLECT_JS` 只将 CSS `SyntaxError` 转为
  `collection_diagnostics.error=invalid_css_selector`，由 executor 连同实际页面 snapshot
  返回 `extraction_unverified`；其他 DOM、网络、登录、宿主错误不触发选择器恢复。
  没有适用 href 证据时，`trial()` 可生成一个单页结构候选（`max_pages=1`）：仅支持显式 tag/class/id/combinator
  基础行范围和单个终端 `:has`；保持完整原 link selector 及 href 目标，把重复的同目标
  href 条件合并为 `原行范围:has(原link_selector)`。不允许宽通配符回退、丢弃额外 class／属性／
  后代关系、`:not`、后置条件、列表或 query/hash 限制。入口、全部前置步骤、字段、分页、
  登录、origin、查询参数和预算都保持不变。
  候选必须实际试采成功、非空且全部条目有效同源；`EgoLiteWorkflowExecutor.run(capture_observation=True)`
  在自有页面关闭前捕获该次成功页面 snapshot，作为 `candidate_observation` 与实际样例一起审核。
  仅 capture 模式下，固定采集读器把每条已验证／去重／预算截断的结果绑定到同次实际
  row/anchor 的有界 tag/id/classes/text 与脱敏 href 前缀；`collection_evidence` 还提供原基础
  行数、候选匹配／排除数及最多十条排除行示例。模型审核选择集合，不把页面别处存在导航
  等同于已采集导航。缺失、重复、URL／selector 错配或非 anchor 证据直接拒绝，模型不能补足。
  未请求 capture 的普通／已发布运行不额外观察；缺少当前观察不接受结构候选。
  再用一次模型请求审核原用户意图、
  排除条件、失败页面证据与每条实际样例（包括预览卡上限之外的已采条目）。只接受
  JSON `scope_preserved: true`；拒绝、缺少证据、异常、空结果均保留原失败计划，不激活。
  审核说明沿用脱敏前入口分项比较语义，不把站点追加参数误判为原请求丢失；份额和调度
  由既有设置管理，不属于选择器审核。此审核是有界语义检查，不是对任意自然语言条件或
  未来 DOM 的形式证明；证据不足仍须失败，用户启用前继续核对样例。
  两种确定性 href 修正与结构候选合计最多一次重试；结构审核最多一次，不递归重新编制，
  已发布 `fetch()` 不请求模型修复。
- 登录接管页面复用现有静态挂载：`/web/source-login.html?draft_id=...` 返回桌面；
  `/m/desktop/source-login.html?draft_id=...` 返回手机对话。只按固定页面路径选择目标，
  不接收自定义返回地址；不改变登录、试跑或审批 API。
- `WorkflowStore.pending_draft_summaries()` 返回最近 10 条未应用草稿的有界名称、网址、
  目标、状态与 ID；聊天 `list_sources` 可在重启后恢复草稿，不要求用户记住内部 ID。
- `EgoLiteWorkflowExecutor(profile_root).run(plan, session_id=..., parameters=...)`
  返回 `BrowserWorkflowResult`，明确区分成功、已证实为空、需要登录、降级和失败。
  原生连接就绪使用计划已有时限；单个原生命令仍最多等待 30 秒，整轮预算不变。
  托管宿主打开会话期间的 `ego_connection_timeout`
  或 `ego_protocol_timeout` 自动重试一次，范围包括初始入口的只读导航，已开始执行的
  采集步骤不重放。Python 侧命令等待超时也统一为 `ego_protocol_timeout`。
  失败会话先释放进程、锁和租约，再以同一 session / task name / profile 重试；任务空间
  创建后即回传并保存身份，避免后续 CDP 初始化超时丢失空间。外部宿主、身份错误、
  明确导航错误和取消不重试。两次尝试仍共同受现有整轮预算约束；
  仅持有独占会话租约时可重启空闲托管宿主，不放宽网络范围。
- `EgoSetupManager(data_dir).prepare(wait=False)` 安装与初始化；`status()` 只读，
  `connection()` 返回专用 CLI／宿主／profile，`ensure_running()` 只启动已初始化的宿主。
  成功准备会调用同一管理器的 `schedule_idle_stop(grace=None)` 与
  `register_exit_cleanup()`；即使没有打开过采集会话也会回收。工作流关闭委托给该管理器，
  跨入口共用按数据目录去重的定时器与退出清理，停止前仍检查跨进程会话租约。
  data_dir 为当前数据库父目录；源码 bootstrap 在依赖安装后调用，主 API 的部署启动
  通过 `create_app(prepare_ego_on_startup=True)` 排队后台准备。
  `create_app()` 默认不安装，供嵌入、自检与独立 worker 使用。
  `WorkflowService.author_browser()` 使用 `prepare(wait=True)`：若部署准备持有锁，
  最多等待安装与连接预算之和（1500 秒），共享其成功或失败结果，不重复安装；
  等待取消／耗尽预算不停止持有者、不改写其状态。默认调用仍立即返回进行中。
  `prepare()` 在同次调用内恢复暂时失败；设置动作回执丢失后先停止宿主，重新观察当前步骤。
  下载／系统命令与宿主恢复各最多三次，安装阶段受 1200 秒预算约束，初始化与连接另有独立 300 秒预算；取消仍立即清理。
  该连接阶段的原生就绪 CLI 单次最多等待 120 秒，仍必须返回真实版本和 Default profile 标记才算成功；重试与等锁不能扩展 300 秒总时限。
  首次设置末页仍要求恰好三个已知选项；0.6.2.7 的“加入用户体验计划”与旧版崩溃报告选项均先取消勾选，未知／重复选项仍停止，不跳过确认。
  前台网页建源兜底准备在页面运行预算以外执行，Feed 请求本身不触发此路径。
- `open_session(plan, session_id=..., interactive=False, observation_only=False)`
  打开入口但不执行采集。`observation_only` 可以在跨域跳转被阻止后保留页面供观察；
  不会授权该跳转。原生导航等待当前文档完成并稳定 1.5 秒，文档 URL／loader 变化时
  重新计时；允许观察已经完成的后续 loader，仍逐请求及最终 URL 检查访问边界。
  总导航预算保持 30 秒，不保证捕获在稳定窗口之后才启动的任意延迟跳转。
- 会话的 `snapshot()` 返回有限的 tag、selector、文字和链接信息，
  不包含输入框值或 URL query；优先保留主内容及搜索／登录控件，并提供实际
  parent、ancestor、前后兄弟及相对 child-link selector。数组顺序不是 DOM 邻接证据。
  元素与 child-link 的 `class_selector` 保留真实 tag/class，即使它有独立 ID。
  Ego 观察额外提供 `url_matches_entry`：在页面内比较完整入口 URL（含 query 与
  fragment）后只输出布尔值；未提供可比较入口时为 `null`。`url_redactions` 明示
  `userinfo/query/fragment` 已移除，不能把脱敏后的同路径 URL 当作错误板块证据。
  `entry_url_comparison` 进一步给出 origin/path 是否相同、请求中每个 query 参数的
  完整多值是否保留、额外 query 参数个数，以及请求 fragment 保留／新增 fragment
  的事实；不输出参数名或值。网站增加随机参数与原有板块参数被改变/移除分别表达。
  编制器仍根据标题、列表和分页判断范围，新增参数本身既不是拒绝原因，也不是扩展
  页面、板块或过滤条件的许可；完整 URL 的精确比对结果保持不变。
  `href_attribute_prefix` 保留原 HTML href 在 query／fragment 之前的相对或绝对
  写法（包括属性原有的首尾空白），供 CSS `^=` 选择器使用；含 userinfo、非 HTTP(S)
  或无路径前缀（包括只有空白）的链接返回空串。
  `href` 仍是脱敏后的解析绝对 URL，不可直接当作原属性进行前缀匹配。
  Ego 的 `snapshot(link_patterns=[{path,query_key}])` 只比较用户原话明确给出的空值 URL
  模板（最多 8 个）。返回 `requested_link_patterns`，并在链接及 child-link 上提供
  `href_query_checks`：模式序号、路径是否匹配、参数是否存在，以及原 href 中是否有
  `?key=` / `&key=`。不枚举其他参数、不输出查询值；不能据此扩大 origin 或采集范围。
  此契约同样覆盖 `item_selector` 的 `:has` 等 href 条件，不能只检查字段选择器。
  编制提示区分“正确入口内存在导航／子版块链接”和“实际入口不同”，继续要求用真实
  结构排除反例；证据确实不足时仍返回 `needs_details`，不自动绕过补问或试采。
  在最多 500 个可见表格行／文章容器中保留前 4 个、对余下分散取最多 12 个结构样本及其首尾链接，
  避免导航和置顶区占满观察；总元素数仍最多 100，采集预算不随观察样本改变。
  同时返回 `blocked_resource_origins`、`blocked_frame_origins` 和
  `blocked_navigation_origins`，分别描述资源、内嵌页和顶层导航拦截。
  `resource_failures` 有界保留资源 origin、类型、HTTP 失败状态及固定网络
  错误码；不包含 URL query、响应正文或 Cookie。主文档随后成功返回 2xx 时清除过期
  文档错误，仍保留脚本等资源失败和所有访问拦截诊断。核心资源失败导致页面完全没有
  可见文字／控件时，建源直接报告访问失败，不把空白页面误判为需要更多用户信息。
  明确的登录墙或待授权跳转证据优先进入人工接管；先前可选资源失败不能遮蔽这些证据。
- 会话的 `act()` 仅供已授权的人工接管 API 使用，不能作为模型采集工具。
- Ego 人工会话建页及 `screenshot()` 检查自己的窗口状态；复用到后台采集留下的
  最小化窗口时恢复为 normal，等待原生窗口状态完成转换后再截图（状态轮询窗口
  最多 3 秒，仍受命令总预算约束）。只发送恢复回执不代表已可截图。
  托管宿主的无界面模式下，这只恢复内部绘制状态，不显示或激活本机窗口。
  后台会话不恢复窗口；无法恢复时返回 `ego_window_unavailable`，不改为伪成功图片。
  就绪检查后若并发后台会话再次最小化同一窗口，只对已识别的最小化截图错误恢复并
  重试一次；连续竞争仍明确失败，其他协议错误不重试、不扩大窗口控制范围。
  截图 API 将已知浏览器执行失败投影为不缓存的 409，保留人工会话供后续重试。
- Ego `availability()` 只读本机安装与匹配宿主进程，不启动 CLI 或首次设置。
  `connection_state=unverified` 表示已安装、待实际试跑握手；不能用 `installed=true`
  宣称已连接。托管宿主使用持久握手记录与当前专用进程身份核对，跨后端进程仍可读；
  外部宿主使用本进程的原生握手记录。实际打开托管会话会按需启动已初始化宿主。
- 以下两个接口只维护历史 Playwright 流程：`browser_runtime_status()` 检查匹配的
  Chromium 文件是否存在；仅装 Python 模块不算就绪。
  `PlaywrightWorkflowExecutor` 默认启动该完整 Chromium；显式 `executable_path` 仍优先。
  无界面模式不再隐式选择另一份 headless shell，避免就绪检测与执行不一致及站点兼容差异。
- `install_browser_runtime(with_system_deps=False)` 调用随 Playwright 打包的 Node driver，
  适用于冻结桌面程序，不依赖 `sys.executable -m playwright`。

## 流程权限

`allowed_origins` 是精确的内容导航和提取范围。`resource_origins` 仅允许相应域的
只读子资源，不能用来扩大来源的内容范围。`auth.login_origins` 只在用户开启人工
接管时允许登录导航和 POST；周期发现遇到该跳转会报告需要登录。

计划只接受稳定 CSS selector。原生采集将条目字段的相对选择器（如 `> a`）按
`:scope` 解析，`:scope` 自身也可作为链接条目；不改写模型保存的计划。
`click_link` 读取链接 href 再导航；`submit_search`
只支持无密码字段的 GET 表单。后台不能提交 POST；需要 POST 搜索、复杂应用内操作
或未支持登录流程的网站会明确失败，不能偷偷扩展权限。后台流程仍针对顶层文档，
阻止 iframe、弹窗和 worker。人工接管允许自有页面的 iframe，但文档只能访问原内容
或已经授权的登录 origin，不能借用静态资源权限；跨进程子会话在脚本恢复前安装相同
请求守卫，并与顶层共享预算。未授权域仍拒绝，弹窗和 worker 不因此开放。
这使本轮 V2EX 自身安全检查能够完成；未自动解题、点击验证框或代输账号，
不能推断所有验证码、跨站登录或弹窗 SSO 均已支持。

Ego 原生桥在导航前、CDP 请求和重定向响应阶段校验精确 origin、允许方法与公共 DNS，
并限制请求数量和运行时间。脚本只使用仓库固定的观察、表单和提取逻辑，不能执行模型
提供的 JavaScript。工作流任务只复用 ID、随机名称与 agent ownership 均匹配的
task space，不接管个人标签页；关闭采集页后保留会话映射供定期执行。
官方宿主重启会丢弃空 task space。仅对托管宿主，在已记录的宿主进程确实改变、
旧 ID 与随机名称都不存在时，才在同一固定 profile 重建任务空间；同进程丢失、
名称／ID 冲突、用户接管、profile 改变及缺少历史进程记录均继续失败。
外部宿主不自动重建。该恢复证明公开采集可续跑，不等于真实账号登录持久已经验收。
响应长度与已接收流量超过阈值会终止加载并报告资源预算错误；在途数据可能超过阈值，
这不是宿主网络层的严格字节配额。后台连接前检查命名宿主仍在运行；官方 CLI 没有
原子 no-autolaunch 开关，检查后宿主立刻退出的竞态尚不能完全消除。

Ego 自己负责底层 DNS、socket 与网络设置，本适配器**没有 socket DNS pin**，
`network_guarantee=origin_and_public_dns_preflight`、`dns_pinned=false` 如实报告。
公共 DNS 预检不等同于实际连接地址固定；不把旧执行器的网络保证套用到 Ego。
真实公共网页的 DOM、截图与采集已经过官方宿主验证；人工登录和复杂站点的适用范围
仍按各项实测结果报告，不能由公共列表采集推导。

历史 Playwright 执行器运行前检查所有允许域的 DNS 地址均为公网，并给 Chromium 配置固定解析地址。
未知域解析失败；每个请求还受精确 origin、方法和总请求数约束。显式 browser-context
proxy bypass 防止系统代理代替浏览器解析域名，破坏 DNS pin；未使用的本机代理端口
只作为 fail-closed 兜底。服务工作线程、WebSocket、下载和额外页面被禁用或关闭。
重定向另用 CDP 响应阶段检查，因为 Playwright `route` 不会重新回调同一重定向链。
单次导航最多等待 30 秒，整个发现运行仍受计划的总时间预算约束；总预算取消后
会释放 profile，允许后续重新打开。

历史 Playwright 执行不继承 `[network]` 的系统／自定义代理。把普通代理直接传给
Chromium 会让代理重新解析目标域名，失去已校验 IP 与实际连接目标一致的保证。
需要代理才能访问的网站当前可能超时；HTTP 客户端可通过代理访问，并不意味着
浏览器工作流也已支持该路由。

本地浏览器测试仅通过 Python 依赖注入，允许受控 fixture DNS 名解析到 `127.0.0.1`。
该开关不属于计划、配置或 API 输入，不能通过聊天启用。

## 安装与维护

源码安装在依赖安装完成后自动准备[官方 Ego Lite](https://lite.ego.app/download)，
即使选择暂不启动服务也会执行。正式 macOS DMG 为拖拽安装，没有安装后执行钩子，
因此在安装后首次启动时准备；`start` / `serve-api` 部署同样会补齐环境。
主 API 在实际数据库和迁移锁确定后拥有一个后台任务，下载期间 HTTP 与设置界面可用。
服务启动检查发现已准备且应用存在时直接跳过，不为该检查启动浏览器；
重新运行源码安装器仍调用 `prepare-ego` 验证原生握手，可能启动离线宿主。
准备完成但没有采集会话时也保温默认 120 秒后退出；`prepare-ego` 命令结束时立即清理
没有活跃会话的托管宿主，成功 JSON 描述的是退出前已完成的握手，不承诺宿主常驻。
同一次准备内恢复下载中断、可安全重试命令的超时及已知首次设置的响应超时，
无需用户重启；最多三次尝试、1／3 秒退避，系统命令单次预算依次为原值的 1／2／3 倍，
安装最多 1200 秒，初始化与连接另有独立 300 秒。实际签名／信任拒绝、未知设置页不自动重放。用尽预算才报告失败，
仍可显式重试或下次启动恢复。退出服务会取消并等待其未完成的准备任务。
冷启动的原生就绪握手最多等待 120 秒，仍包含在这 300 秒内；实际存活启动约 70 秒后可以就绪，不能在 20 秒处反复终止并从头重来。
专用应用和 profile 位于数据库旁的 `ego-managed/`，无需填写 CLI 路径、服务名或启动参数。
实际任务遇到其它进程正在启动已初始化的宿主时，在连接预算内异步等待启动锁，
共享已完成的握手结果；不会将 `preparing` 立即判为执行环境不可用，也不会重复启动。
等待取消不停止启动持有者，等待超时不覆盖其状态；手动准备接口仍可立即返回进行中状态。
设置页“准备 Ego Lite”和 `openbiliclaw sources prepare-ego` 保留手动重试；
直接添加网页也仍能补齐准备。
完整安装包缓存于专用目录。镜像内缺应用/CLI 或明确签名不符时清除自身常规缓存，
下一次准备会重新下载；系统信任拒绝、超时、取消或无法确定原因的挂载失败保留缓存，
下载超时、传输中断或 HTTP 408／429／5xx 可有限重试，只移除未完成的临时文件。
完整缓存继续复用；不自动重新下载明确被拒绝的应用。准备流程验证官方签名与系统信任，在专用首次设置页面跳过数据导入和可选订阅，
关闭默认浏览器、Dock 和崩溃报告／用户体验计划选项。仅准备期间开放已验证的 loopback CDP，
完成后关闭调试端口、重启并核验真实原生连接；正常采集使用原生接口。
停止过程在同一个 6 秒预算内等待主进程与调试端口共同关闭，主进程先退出不代表端口已关闭；
未确认关闭仍报告失败并保留诊断，不额外杀死其它进程或放宽就绪条件。
首次启动的 OS 监听归属探测若暂时超时，在原有有限循环内继续检查，不能据此认定端口已验证。
官方设置页的只读 snapshot 超时可在原单轮总预算内重试；点击回执超时不会原样重放，
而是先确认本次宿主停止，再新建连接观察实际步骤继续。
设置日志仅记录步骤号、超时命令名和预算，便于区分系统校验、宿主启动和页面响应问题。
遇到未知设置页面或校验失败明确报告，不通过隐藏偏好跳过设置或取消系统隔离属性。
Windows Beta 由用户安装，Python 适配器负责签名与隔离宿主的核验。当前可用性见[真机验收记录](../testing/2026-11-21-ego-windows-beta.md)。Linux/Docker 不运行托管准备。

任一 `OPENBILICLAW_EGO_*` 环境变量表示显式使用外部宿主，托管流程不会修改它。
此时 `OPENBILICLAW_EGO_BROWSER` 指定官方 CLI 路径（未指定时从 PATH 查找 `ego-browser`）；
`OPENBILICLAW_EGO_SERVER_NAME` 选择命名宿主；`OPENBILICLAW_EGO_PROFILE` 指定 Ego
profile ID（默认 `Default`）。环境变量由运行后端的进程继承，见[配置模块](config.md)。
真实测试使用官方 `--user-data-dir` 隔离数据，不导入日常浏览器账号。

历史 Playwright 流程可继续用 `openbiliclaw browser install` 维护完整 Chromium；
`[browser]` extra 仍为兼容别名。桌面包含匹配 Node driver，Docker 保留旧执行环境。
这些依赖可用不代表 Ego 可用，也不触发新网站自动回退。

Ego profile 是登录凭据存储，由官方宿主管理；应用数据只保存私有会话映射。不要把
profile、Cookie、截图或接管输入写入流程版本、模型提示、公共日志或代码仓库。

## 历史 Playwright 验证记录

2026-10-03，使用真实 Chromium、公开 Django 官方博客和当前配置的真实模型，
以“跟踪最新官方公告，提取标题和官方文章链接”为目标完成自然语言建源。
模型基于脱敏 DOM 层级生成采集选择器，通过严格编译后试跑取得 5 条公告。
隔离数据库内启用来源后，首次执行和关闭数据库再重开的执行均成功取得 5 条；
重开执行不配置模型，保存的流程版本及内容散列保持一致。该验证未修改生产数据，
未使用登录账号；它证明公开列表的完整建源与持久执行路径，不代表所有动态网站
或登录方式均已验收。

本地真实浏览器 fixture 覆盖分页、登录持久化与失效、跨域登录授权、私网与多跳
重定向阻断、资源域与内容域分离，以及正文优先观察和选择器跨会话复用。
Linux/amd64 Docker 已完成镜像构建、默认入口与健康检查、匹配 Chromium 的连续分页
回放、总预算取消后 profile 复用和资源失败诊断；采用容器内匿名 fixture，外网关闭。
这不替代外站账号、Linux/arm64、Ego Lite 或 macOS/Windows 冻结程序验收。

同日真实豆瓣验证中，`/group/` 未登录时转到公开讨论精选；其实际登录入口的
核心脚本对 Chromium 返回 HTTP 418，并被浏览器 ORB 阻止。此时尚无登录表单
或 iframe，已验证诊断会明确报告资源访问失败。没有向用户交接空白页面，也没有
输入凭据、导入 Cookie 或绕过网站限制。Hugging Face Papers 的当前网络则表现为
直接连接超时、既有 HTTP 代理路由可响应；尚未通过浏览器建源验收。

真实 Django 5.2 文档搜索另完成“按当前关键词，每轮第一页前 5 条”的自然语言
建源、试跑和启用。模型生成 `{query}` 导航参数与 5 条／1 页预算；同一流程从
`database` 改为 `authentication` 后取得两组不同的文档 URL。关闭数据库再重开且
不配置模型，原查询仍返回相同 5 条，流程版本与内容散列一致。
此前未限制分页的尝试在第二页遇到另一个 origin 的官方博客链接，严格报告降级，
未扩大允许域；Python 文档的 JavaScript 搜索虽曾成功呈现，但后续索引加载反复
超时，未通过持久执行验收。查询参数验收不等于复杂 JavaScript 页面全部已支持。

## 官方安装包下载与约束持久化

官方 CDN 支持字节范围且返回强 ETag、已知长度不少于 4 MiB 时，使用四个互不重叠
的并行范围请求，并校验每段的 206、Content-Range、ETag 与精确字节数。忽略 Range
的服务器回到单流下载；任一失败先取消并等待所有同伴，再清理未完成文件。
只有完整文件才进入安装缓存；随后照常挂载并校验应用签名与系统信任。
预分配临时文件的长度不表示下载完成。单次下载预算 900 秒，安装预算 1200 秒，初始化与连接另有独立 300 秒。

`discovery_scope_limits(intent, request_limits=None)` 识别常见中英文显式条数／页数
（不把“最近 10 天”“每 5 分钟”当作条数），取各约束最小值。prepare 先正常编译
再收紧，持久化 `scope_limits`；聊天还从当前用户原话提取内部 `request_limits`，
避免模型转述遗漏。更新可用新的明确数字覆盖旧字段；未提及字段和后台修复继承旧值。
`workflow_presentation()` 返回实际 `max_items/max_pages`，供 API、工具与审批卡共用。

修复及真实验收见[自动恢复与采集上限复验](../testing/2026-10-23-ego-reliability-fixes.md)。

### 来源待处理状态

`WorkflowService.attention()` / `WorkflowStore.attention_drafts()` 仅返回有界待处理元数据，
`source_attention.attention_reason/workflow_attention` 使用固定文案，不暴露原始网页错误、凭据或流程。
Ego 在保持 `status=login_required` 门控的同时区分 `verification_required` 与 `login_required`。
producer 只有在带租约完成记录成功后写一次 discovery 转移事件；轮询跳过不重复报警。
来源诊断历史持久保留最近 500 条；消息提醒从数据库当前状态重建，重启后仍在。手动停用／归档来源
会隐藏提醒，重新启用仍保留暂停门控；打开接管或退出页面不会提前消除提醒。
同一来源多个暂停流程合并为一条提醒，数量在 `health.attention_count` 表达。

部分页面已取得内容、后续页面触发登录／验证时，即使候选队列容量不足或交接失败，
也保留 `login_required` 和原验证原因，不能被一般队列异常覆盖为可自动重试的 degraded/failed。


### 持续采集故障的接口边界（2026-11-06）

`source_attention.failure_reason/workflow_issue/workflow_attention` 将固定错误码映射为安全提示，
连续普通失败达到 3 次才触发 source_settings；前两次仅更新来源健康提示。运行中的重试保留故障。
`source_alerts.record_transition()` 只写状态转移，`alert_events()` 读取最近 500 条，
`diagnostics_snapshot()` 合并旧诊断，`relay_alerts()` 由 API 生命周期跨进程转发。
成功恢复不改变来源份额；多任务来源保留其他未恢复任务的提醒。接口与 cursor 见 [API](api.md#异常报警与恢复历史)。

### 传输、编码与安全边界加固

- `sources/link_ingest.py` 复用 `SafeWebTransport` 执行 DNS pinning、公网 IP 校验与逐跳重定向 SSRF 防护，并按 `platforms.requires_overseas_network` 路由代理；`sources/llm_extractor.py` 仅放行 `http`/`https` 协议 URL。
- `sources/browser.py` 在 CDP `goto` 前校验 `http(s)` 与公网 IP 并关闭新建的临时 `BrowserContext`。
- `sources/ego_host.mjs` 启用 `connection.setEncoding('utf8')` 防止多字节分片损坏；`sources/ego_executor.py` 为 `_writer` 写入/drain 加 `asyncio.Lock`；`sources/ego_setup.py` 使用 `asyncio.shield` 安全卸载 DMG（不盲目 `-force`）。
- `sources/workflow_service.py` 在 `_browser_fetch_result` 中优雅回退处理非默认端口工作流 URL；`sources/workflow_store.py` 改为按 DB 实例一次性幂等建表，不再每次实例化调用 `executescript()`。
