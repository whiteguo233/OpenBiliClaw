# 配置参考

## 推荐批次的平台分散（待发布）

在 `[scheduler]` 下设置 `batch_platform_cap = 3`，每 10 张推荐里同一平台的软上限为 3 张，按请求数量向上取整。请求 5 张时上限为 2 张，候选分差较大时仍可超出。旧配置无需迁移，默认 0 保持原排序。手写 TOML 中字段类型或范围无效时，加载会记录警告并按 0 处理。API 和保存操作会拒绝无效值。

### 旧版配置升级与回退

旧客户端调用 `PUT /api/config` 更新其他调度项时，省略 `batch_platform_cap` 会保留当前值。`pool_source_shares` 按提交的平台更新，旧表单未列出的平台保留已保存权重。`load_config()` 读取旧文件时不改写原文件，`save_config()` 保存时才写入新字段。此开关不改变数据目录或数据库结构。

以下结果来自各发布标签的 `save_config()` 生成的合成 TOML，使用新版加载、保存，再交给对应旧版读取。

| 后端版本 | 升级 | 回退 |
| --- | --- | --- |
| 0.3.241、0.3.220、0.3.200 | 默认关闭，保留候选池目标、文案水位、已有来源权重和刷新周期 | 旧版忽略新字段，可正常读取。若用旧版再次保存，新字段会被移除，下次升级后需重新开启。 |
| 0.3.180 | 默认关闭，按既有规则把小时刷新周期转换为分钟 | 恢复升级前的 `config.toml` 备份，或使用 `config-export-legacy --target-version 0.3.180` 另存兼容副本。该版无法识别新版已有的 `llm_budget_max_calls` 等字段，即使关闭平台分散也无法直接读取新版保存的配置。 |

定向导出 0.3.180 副本时，`config.toml` 必须已存在且可解析，即使设置了模板路径也不会自动创建源文件。普通 `config-show` 仍保留首次初始化行为。见[导出命令](cli.md#openbiliclaw-config-export-legacy)。

## 每日预算账本故障语义（待发布）

既有 scheduler 金额和预留配置字段不变。共享账本无法读取/预留时，pause/stop 的准入约束不再降级为各进程独立计数；仅已确认的内置免费调用在故障中可继续，warn 延续提醒模式。

Instagram 与其它平台共用 `recommendation_date_preset/start/end/weight`，经 TOML、配置 API、桌面与插件日期表单往返；默认全部日期，候选仍走共享日期准入。

> `[llm].concurrency` 缺省/非法值为 3；显式正数原样保留。后台容量为 `max(1, total-1)`（默认 2）；`candidate_eval_concurrency` 仍默认 3。

> `config.toml` 所有配置段落详解。

## LLM 超时（2026-11-08，待发布）

原生免费与自有 Key 的 LLM 实例统一继承 `[llm].timeout`（秒，默认 1200，现有校验范围 10..1200）。`[llm.sponsored].request_timeout_seconds` 的兼容默认同步为 1200，供直接 SDK / 中继使用；原生免费 LLM 实例以全局值为准，不修改持久化的旧字段。Embedding 请求独立限制为最多 180 秒。旧 Rust SDK 仍受自身 180 秒限制，需更新随包 SDK。

## 配置写入完整性与环境变量覆写（2026-12-24，待发布）

- **TOML 字符串完整转义与落盘校验**：`_toml_string` / `_toml_multiline_string` 统一转义 `\b`/`\t`/`\n`/`\f`/`\r` 及全部 TOML 1.0 控制字符（`U+0000`–`U+001F`、`U+007F`）；`save_config()` 在写盘前先用 `tomllib.loads()` 校验生成内容合法，拒绝写入损坏配置。
- **原子替换、跨进程锁与 `0600` 权限**：`save_config()` 使用每路径线程锁 + POSIX `fcntl.flock`（非 POSIX 降级线程锁）、同目录 `0o600` 临时文件 + `fsync` + `os.replace()` 原子落盘，所有持久化配置统一强制 `0600`（不再仅在 `jev.api_key` 非空时设置）。读取已有磁盘配置遇 `TOMLDecodeError` / `UnicodeDecodeError` 时显式抛 `ConfigError` 拒绝覆写，避免静默清空 `[api.auth]`。
- **叠加层来源保留**：通过 `load_config_with_diagnostics()` 加载后以 `save_config(cfg, diag.config_path)` 保存回默认路径时，仍识别 `config.local.toml` 覆盖关系不将其烘焙回 `config.toml`；存在 `OPENBILICLAW_RUNTIME_DATA_DIR` 时保留磁盘 `general.data_dir`。
- **Schema 感知环境变量解析与校验补齐**：`_apply_env_overrides` 按 `Config` schema 树最长键匹配拆分 `OPENBILICLAW_*`（支持含下划线的字段如 `OPENBILICLAW_LLM_DEFAULT_PROVIDER`、`OPENBILICLAW_DIRECTOR_PLAN_TTL_SECONDS`），并将布尔字符串（`"false"`/`"0"`/`"no"` → `False`）统一经 `_coerce_bool` 转换；`EmbeddingConfig.model` 默认值改为 `""`（与 `config.example.toml` 对齐）；`config.example.toml` 补齐 `[llm.sponsored]` 与 `[soul]` 字段；Embedding 校验支持 `openrouter`，v1 渲染保留 `ollama.num_ctx` 与 `gemini.base_url`，数值归一化拒绝 `NaN`/`Inf`/`bool`，`posture_gate_enforce_readiness_issue` 统一 UTC 比较，非法 `default_provider` 升为 blocking 且不再跳过 `codex_oauth` 端点防泄漏校验。

## 快速开始

```bash
cp config.example.toml config.toml
# 编辑 config.toml，填入 LLM API Key；或对 OpenAI 实验性启用 Codex OAuth
```

## 配置文件位置与恢复

> 测试说明。需要执行默认配置读写的 CLI 用例使用临时项目根目录，并隔离继承的 `OPENBILICLAW_PROJECT_ROOT` 和 `OPENBILICLAW_CONFIG_TEMPLATE`。容器启动测试仍可显式指定这两个变量。以下配置查找规则适用于实际运行。
>
> 接口测试在临时项目下执行保存和热重载。`tests/test_api_config_guards.py` 会核对 `config.toml.bak` 的字节内容与这次保存前的 `config.toml` 一致。

托管 Ego 的显式域名直连偏好保存于实际数据库旁 `ego-managed/network.json`，不属于
`[network].mode/proxy` 的海外后端客户端配置。默认 `direct_hosts=[]`，所有网站沿用
浏览器系统代理。`GET/PUT /api/custom-sources/executors/ego/network` 可读写精确域名列表；
它仅影响本应用的托管 Ego，升级／宿主回收后保留，清空列表恢复原生系统路由。
API 保存只会停止无活跃租约的自有宿主，下次工作自动启动；活跃会话／安装准备中返回
409，不要求重启后端。手动系统代理在每次冷启动时读取；PAC/WPAD 等无法安全合并的
配置会报告不支持，不扩大直连范围。详情见[浏览器工作流](browser-workflows.md)。

后台子进程由父入口自动携带内部环境变量 `OPENBILICLAW_RUNTIME_DATA_DIR`，将热重启后的 `load_config()` 固定在父进程已经持有 migration lock 的目录；不需要用户配置。磁盘新保存的 `general.data_dir` 仍只在完整退出并重新启动后生效，`load_config(..., consult_environment=False)` 继续返回磁盘目标值，供回滚与 restart-required 判断使用。模型与 scheduler 设置成功应用后，父进程自动重启读取配置快照的后台服务，避免 API 配置已更新而补池 evaluator 留在旧配置。

源码 / AI 一键安装 / 桌面安装包默认都使用同一个运行目录：macOS / Linux 为 `~/OpenBiliClaw`，Windows 为 `%USERPROFILE%\OpenBiliClaw`。`config.toml` 保存主配置，`config.local.toml` 是可选本机覆盖文件，加载时后者覆盖前者。

桌面安装包启动时会先检查 `config.toml` 与 `config.local.toml` 是否可解析、是否能构建运行时 `Config` 对象。若发现 TOML 语法错误、文件编码错误，或结构形状导致配置对象无法构建，入口会把坏文件改名为 `config.toml.invalid` / `config.local.toml.invalid`（已有同名备份时追加 `.1`、`.2`），再从随包 `config.example.toml` 重新生成默认 `config.toml` 并打开 `/setup/` 重新初始化。这个恢复流程只处理配置文件，不会移动或删除 `data/`、数据库、Cookie 缓存或日志。

CLI / 源码运行仍按普通错误处理：配置文件损坏时直接暴露异常，方便开发和部署排查。

配置读取接口把所有 API Key、Cookie、令牌及代理 URL userinfo 视为**只写秘密**：`GET /api/config` 始终返回掩码；旧客户端携带的 `?reveal_keys=true` 仅作兼容参数接受，不能再导出原值。桌面 Web 与扩展只请求普通 `/api/config`，扩展写入 `chrome.storage` 的也只是掩码快照。设置输入留空或回传掩码仍表示“保持原值”，新值只通过 `PUT /api/config` 写入。

## 配置页跨机器迁移

桌面 Web 的「设置 → 通用 → 数据迁移」可以在旧机器导出 `.obcbackup`，再到新机器选择该文件导入。这里的“全部信息”指**全部可移植用户状态**：磁盘上的 `config.toml` 与 `config.local.toml` 会先合并（不读取环境变量覆盖），移除 `[api.auth]` 后扁平化为包内单份 `config/config.toml`，其中仍包括文件中保存的模型 Key 与来源凭据；其余还包括当前进程已锁定的 active data dir 中的主 SQLite 和其它数据库、画像 / 记忆、平台 Cookie 文件、图片缓存，以及白名单内的桌面主题与滚动偏好。若刚在线保存了尚待重启的新 `data_dir`，配置快照仍来自磁盘两层，但数据成员不会提前改从新目录读取。它不是系统镜像，也不会复制日志、已有备份、embedding 派生缓存、评测 / 临时缓存、证书、自启动文件、Tailnet 节点身份 / 状态、`data/bin/` 可执行文件、OpenBiliClaw Web / 扩展访问会话、外部 CLI 凭据或环境变量值；平台 Cookie 则是明确包含的敏感登录态。源机器的 API 登录开关、密码 / password hash、session secret、受信代理、Bearer Origin 和扩展设备 key 都属于整段 `[api.auth]`，不会写入包。

`.obcbackup` 是**未加密的敏感 ZIP**。只有在可信设备之间传递，并像保护 API Key / Cookie 一样保护和及时删除它。manifest 的 `source_omitted_environment_variables` 会列出源机器导出时有值、会影响运行结果的环境变量名称（`OPENBILICLAW_*`、Gemini 标准 Key、系统代理 / CA），但不会写入这些变量的值；如果源机器的有效配置依赖它们，目标机需自行重新提供。导入响应 / staged 状态中的 `target_active_environment_variables` 则是导入当时目标进程有值、重启后仍可能覆盖文件配置的环境变量快照；重启前如果环境改变，应以实际启动环境为准。两者都不是“已迁移的值”。

导入不会在当前 API 进程里热替换配置或前端偏好。后端会先完整校验并暂存，设置页显示“需要重启”；下一次受支持的后端启动取得独占迁移锁并成功应用后，才写入规范化后的新 `config.toml`、替换后端数据并让设置页应用白名单桌面偏好。每个浏览器按 applied status 的 `migration_id` 在本地记录一次性交接回执，同一迁移的偏好只应用一次，所以用户之后修改主题、色相或滚动设置不会被持久存在的旧 status 再覆盖；每次打开「通用」仍会强制向后端对账，而不是只依赖页面启动时的缓存。来源机的 local overlay 已扁平化，不会以 `config.local.toml` 身份恢复；目标机原 `config.local.toml` 会按存在情况改名为 `config.local.toml.pre-import-<id>.bak`，其机器专属 / auth 取值已先合并进新 `config.toml` 的保留基线。

以下机器专属字段始终采用**目标机器**的当前值，不从迁移包覆盖：

- `general.data_dir` 与 `[storage]`（包括 `db_path`）；
- `[api].host` / `[api].port`；
- `[logging].directory` / `[logging].filename`；
- `[network]`、`[tls_proxy]`、`[tailnet]`、`[autostart]`；
- `sources.browser_cdp_url`；
- `bilibili.proxy` 与 `bilibili.browser_executable`（目标机网络策略和本机浏览器路径）。

`[api.auth]` 也整段以**目标机器应用时的最新磁盘值**为基线：迁移包不提供或覆盖其中任何来源字段，重启应用会重新读取目标机两层配置，不使用暂存时的陈旧 auth 快照。应用时只执行安全收口——生成新的文件 `api.auth.session_secret`，把 `api.auth.extension_access_enabled` 设为 `false` 并清空 `extension_access_keys`；prepared DB 还把 `auth_epoch` 严格提升为 `max(来源 prepared DB epoch, 目标 active DB epoch) + 1`、删除来源 password fingerprint，启动后再按目标凭据 reconcile。因此目标机既有的门禁开关、密码凭据、会话 TTL、loopback / proxy / Origin 策略继续保留，但来源 / 目标旧 Web 会话都会失效（即使 session secret 由目标环境固定），扩展远程设备也需重新生成 key 并配对。目标数据目录里的 `certs/`、`autostart/` 与 `tailnet/` 会保留；任一保留根含嵌套 symlink 时迁移会 fail closed，来源机的 tsnet 节点私钥不会被克隆到目标机。`data/bin/` 的所有大小写变体都从迁移包排除且在导入校验时拒绝；只保留目标机上 exact 当前平台 helper 文件名的普通文件，POSIX 还要求原文件已可执行再恢复 `0700`，来源包既不能迁入可执行代码，也不能借迁移把普通文件升级成 executable。详细包格式、校验和回滚流程见[存储层](storage.md#可移植数据迁移)，HTTP 契约见[后端 API](api.md#本机数据迁移)。

## 配置段落

插件、桌面 Web 和移动 Web 的「保存时自动同步到对应平台」都从 API 读取，默认关闭。插件与移动 Web 的配置 GET/PUT 使用 AbortController 有界 timeout；插件的同一 deadline 从后端地址解析开始，覆盖初次设备会话交换、401 强制换票、受保护请求与响应解析，认证 fetch 接收同一 AbortSignal。移动 Web 使用模态设置对话框：Escape 可关闭、Tab 焦点留在对话框内，关闭后回到原设置按钮；配置 GET 超时或失败时保存与开关保持禁用，用户必须通过「重试加载」成功取得当前值后才能写回，避免用默认 false 覆盖未知远端状态。

### `[general]`

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `language` | string | `"zh"` | 界面 / CLI / 新生成内容的语言：`zh-Hans`（简体，默认）、`zh-Hant`（繁體・台灣）、`en`；兼容 `zh`、`zh-TW`、`en-US` 等别名，保存时规范化为规范 id |
| `data_dir` | string | `"data"` | 数据目录（记忆、Cookie、数据库）；通过配置 API 改动时只持久化，完整重启后才切换 |

### `[api]`

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `host` | string | `"0.0.0.0"` | 后端 API 监听地址。默认绑定所有网卡，方便同局域网手机访问 `/m/`；如只允许本机访问可改为 `"127.0.0.1"` |
| `port` | int | `8420` | 后端 API 监听端口 |

`openbiliclaw start` 和桌面安装包入口默认读取这里的 host / port；显式设置 `OPENBILICLAW_HOST` / `OPENBILICLAW_PORT` 时环境变量优先。默认 `host = "0.0.0.0"` 会创建独立的 IPv4 `0.0.0.0` 与 IPv6 `[::]` listener（系统无 IPv6 时保留 IPv4），避免不同操作系统对 IPv4-mapped IPv6 的行为差异。浏览器插件的手机二维码入口会在后端地址仍是 loopback 时调用轻量端点 `GET /api/qr-info`（不触发 embedding readiness probe）并读取响应中的 `lan_ip` 字段，用局域网 IP 生成 `/m/` 二维码；IPv4 优先，没有可用 IPv4 时回退 ULA / global IPv6，并用方括号生成合法 URL。桌面 Web 的手机二维码会优先使用设置中手动填写的后端地址/端口（若已填写），未填写时才按页面来源或自动探测的局域网 IP 生成。

应用内 Tailnet helper 的 upstream 固定为 `127.0.0.1:<本次有效端口>`。启用 `[tailnet]` 时，`host`
必须使用 `"127.0.0.1"`、`"localhost"` 或 `"0.0.0.0"`，推荐只需远程 App 的用户设为
`"127.0.0.1"`，减少不必要的 LAN 暴露。若 API 只绑定某个特定网卡 IP，Tailnet helper 无法
连接 loopback upstream；该远程入口会明确降级，但本地 API 仍继续启动。

### `[tailnet]`

默认关闭的应用内 Tailscale 私网入口（`TailnetConfig`）。电脑端通过独立 `tsnet` helper
加入用户自己的 tailnet，把 tailnet 的 HTTP / WebSocket 固定反代到同机
`127.0.0.1:<本次启动的有效 API 端口>`；不要求安装系统 Tailscale，不启用 Funnel / Serve，
也不发布公网地址。客户端范围仅包括 `OpenBiliClaw-mobile` 的 Android / iOS 原生 App；其 Web、
Linux、macOS、Windows Flutter 构建不属于首版内嵌 tsnet 支持面。
完整生命周期与安全边界见[应用内 Tailnet 模块](tailnet.md)。

```toml
[tailnet]
enabled = false
hostname = "openbiliclaw-host"
```

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `enabled` | bool | `false` | 是否在下一次完整启动时托管应用内 Tailnet helper；helper 失败不阻止本机 API |
| `hostname` | string | `"openbiliclaw-host"` | Tailnet 节点名；1–63 字符单个 DNS label，保存时转小写，首尾只能是字母/数字，中间可含连字符 |

端口不在本表重复配置。通常使用 `[api].port`，但 `openbiliclaw start --port` /
`openbiliclaw serve-api --port` 或桌面入口 `OPENBILICLAW_PORT` 会把当前入口的有效 server port
同时交给 helper；`tailnet status` 分开显示配置端口与
最近监听端口，MagicDNS URL 使用最近运行事件的端口。节点注册状态和私钥保存在
`{data_dir}/tailnet/`，不写 `config.toml`。桌面 Web 与浏览器插件的「设置 → 通用」都通过
`PUT /api/config.tailnet` 修改这两个持久字段，并可额外提交 write-only 的
`bootstrap_credential`、`advertise_tags`、`clear_bootstrap_credential`。前者只接受
`tskey-auth-…` Auth Key 或 `tskey-client-…` OAuth Client Secret；OAuth 必须同时提交至少一个
已获授权的 `tag:name`。凭据只允许真实本机请求写入，原子暂存到
`{data_dir}/tailnet/.bootstrap-credential.json`，POSIX 权限 `0600`，下一次成功写入 helper stdin
后删除。`GET /api/config.tailnet` 只返回 `bootstrap_credential_staged` 和脱敏运行状态，永不回显
凭据、登录 URL 或原始错误。

父进程也可用 `OPENBILICLAW_TAILNET_AUTH_KEY` 提供一次性注册输入；若值是 OAuth Client Secret，
需同时设置逗号分隔的 `OPENBILICLAW_TAILNET_ADVERTISE_TAGS`。环境输入优先于设置页暂存。
`OPENBILICLAW_TAILNET_HELPER` 可覆盖 helper 路径，但只面向开发 / 诊断。这些都是 runtime-only，
不是 TOML 配置字段。源码 / 一句话安装可用 `openbiliclaw tailnet enable|disable` 修改配置；所有
方式修改后都要完整重启，关闭时保留节点身份并清除尚未消费的暂存凭据。

Tailnet 的完整字段级优先级是：`OPENBILICLAW_TAILNET_ENABLED` /
`OPENBILICLAW_TAILNET_HOSTNAME` 显式环境覆盖 > `config.local.toml` > `config.toml`。
`save_config()` 全文件保存会保留 base 文件中被环境或 local 覆盖的 `enabled` / `hostname`
原值，不把有效覆盖值“烘焙”回 base；删除高优先级来源后会恢复下一层值。CLI 若发现本次要修改
的字段受环境或 local 覆盖，会拒绝假成功并指出真实来源，此时应直接修改该来源。

#### Config 模块公开 Tailnet API

| API | 说明 |
|---|---|
| `TailnetConfig` | 根 `Config.tailnet` 的 typed 配置对象 |
| `normalize_tailnet_hostname()` | 规范化并校验单个 DNS label；拒绝点、下划线、控制字符和首尾连字符 |
| `tailnet_override_source()` | 返回某个 `enabled` / `hostname` 字段的显式环境或 `config.local.toml` 覆盖来源，供写入口拒绝 shadowed 修改 |

### `[api.auth]`

局域网 / 远程访问的**必需认证门禁**（`ApiAuthConfig`）。`enabled=false` 时私有 API 只允许可信本机，远程 HTTP 返回 `401 auth_setup_required`、WebSocket 返回 `4401`；`enabled=true` 后远程必须登录。可信本机默认免登录。远程浏览器扩展必须另行启用设备密钥认证。详见 [`docs/modules/api-auth.md`](api-auth.md)。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enabled` | bool | `false` | 是否允许经过密码认证的局域网 / 远程访问；关闭时仅可信本机可访问私有 API。`true` 且 `password_hash` 为空时按配置错误处理（blocking） |
| `password_hash` | string | `""` | scrypt 密码哈希。**请勿手填明文**；通过本机 Web「设置 → 通用」设置。无界面部署可用 `openbiliclaw set-password` 或环境变量 |
| `session_secret` | string | `""` | 登录态 HMAC 签名密钥。首次启用为空时自动生成并写回 config；请勿外泄 |
| `session_ttl_hours` | int | `0` | 登录态有效期（小时）。`0` = 永不过期（默认，「记住登录」）；`>0` = 限时登录 |
| `trust_loopback` | bool | `true` | 本机请求是否免登录（扩展 / CLI 依赖此项）。设 `false` 连本机也要登录。带代理转发头（`X-Forwarded-For` 等）的请求不算本机 |
| `trusted_proxies` | list[string] | `[]` | 受信任的同机 / 前置反向代理 IP；仅当直接对端命中此列表，才采信 `X-Forwarded-For`（从右向左）解析真实客户端 IP。**仅 TOML**（env 不支持列表）。同机反代必须配置，否则远程会被误判为本机 |
| `allowed_bearer_origins` | list[string] | `[]` | 允许「跨源 Bearer 登录」的 Origin 白名单。默认空 = 只允许同源 Cookie 登录，绝不向 JS 返回 token。**仅 TOML** |
| `extension_access_enabled` | bool | `false` | 远程扩展设备认证总开关；默认关闭。至少生成一个设备密钥后才能用 `ext-key enable` 开启 |
| `extension_access_keys` | list[string] | `[]` | `<12位 key ID>:<SHA-256 digest>` 记录，仅存高熵设备 secret 的摘要。使用 CLI 管理，不要写入明文密钥；不会由 `GET /api/config` 返回 |
| `extension_token_ttl_hours` | int | `24` | 扩展短会话有效期，范围 `1..168` 小时；长期设备密钥仅用于换取短会话 |

> **环境变量覆盖（显式读取）**：`OPENBILICLAW_API_AUTH_ENABLED` / `_PASSWORD`（明文，启动时即 hash）/ `_PASSWORD_HASH` / `_SESSION_SECRET` / `_SESSION_TTL_HOURS` / `_TRUST_LOOPBACK`。`trusted_proxies` 与 `allowed_bearer_origins` 是列表，**只支持 TOML**，没有 env 覆盖。
>
> 撤销纪元 `auth_epoch` 与密码指纹 `password_fingerprint` 是运行时高频可变状态，**不在 config.toml**，由后端写在 SQLite `data/openbiliclaw.db` 的 `auth_state` 表（改密 / 登出所有设备 / 轮换密钥时自增，使旧登录态立即失效）。`session_secret` / `password_hash` 也**永不经 `GET /api/config` 返回**（即便 `reveal_keys=true`）。

### `[tls_proxy]`

默认关闭的局域网 / 自管 HTTPS 入口（`TlsProxyConfig`）。只由
`openbiliclaw serve-api` 消费；普通 `start` 与未启用 TLS 的行为不变。完整安全与证书流程见
[`TLS Proxy 模块`](tls-proxy.md) 和 [`HTTPS 部署`](../https-deployment.md)。
公网域名的 Docker Caddy overlay 不读取本表；它只消费部署变量 `OPENBILICLAW_DOMAIN`。

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `enabled` | bool | `false` | 是否在 `serve-api` 启动可选 TLS listener |
| `port` | int | `8443` | TLS 监听端口；严格限制 `1..65535`，不能与 API 端口相同 |
| `cert_dir` | string | `""` | 空值解析为 `{data_dir}/certs`；相对路径按 runtime project root 解析；控制字符非法 |
| `san_names` | list[string] | `[]` | 客户端实际使用的 DNS/IP；规范化大小写、IDNA/IP 并去重；非法 hostname、URL、带端口值会拒绝加载/保存 |

`save_config()` 会完整渲染 `[tls_proxy]`，因此 enable/disable、端口、目录与 SAN 会经过
load → save → load round-trip；保存其他已知配置表时也不会再丢掉 TLS 表。环境变量覆盖的字段
始终从基础 `config.toml` 的磁盘值回写（基础文件没有该字段则省略），不会把临时有效值烘焙
进去；默认路径加载时，`config.local.toml` 遮蔽的字段采用同一 provenance 规则。显式
`load_config(path)` / `save_config(config, path)` 不合并也不咨询 project-root local 文件。

显式支持的环境变量只有：

| 环境变量 | 字段 |
|---|---|
| `OPENBILICLAW_TLS_PROXY_ENABLED` | `enabled` |
| `OPENBILICLAW_TLS_PROXY_PORT` | `port` |
| `OPENBILICLAW_TLS_PROXY_CERT_DIR` | `cert_dir` |
| `OPENBILICLAW_TLS_SAN_NAMES` | `san_names`（逗号分隔） |

这些多词变量绕过通用下划线拆分器，由 `_build_tls_proxy()` 显式读取。不要推断其它
`OPENBILICLAW_TLS_*` 名称可用。若 `enabled` 被环境变量或 `config.local.toml` 覆盖，
`tls-proxy enable/disable` 会拒绝报告虚假的持久化成功，并指出应修改的上层来源。

#### Config 模块公开 TLS API

| API | 说明 |
|---|---|
| `TlsProxyConfig` | 根 `Config.tls_proxy` 的 typed 配置对象 |
| `normalize_tls_proxy_port()` | 严格验证 TLS TCP port |
| `normalize_tls_cert_dir()` | 规范化目录并拒绝控制字符 |
| `normalize_tls_san_names()` | 验证、规范化并去重 DNS/IP SAN |
| `resolve_tls_cert_dir(config)` | 按 project root / data_dir 解析运行时证书目录 |

### `[saved_sync]`

```toml
[saved_sync]
auto_sync_enabled = false
```

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `auto_sync_enabled` | bool | `false` | 是否在 OpenBiliClaw 本地收藏 / 稍后再看成功后创建对应平台账号写入任务。默认关闭；首次从插件、桌面 Web 或移动 Web 开启时必须确认外部账号修改警告。关闭不影响保存页手动同步。 |

插件 side panel 设置、桌面 Web 和移动 Web 都从 `GET /api/config` 回读该值，并以 `PUT /api/config` 的 `{saved_sync: {auto_sync_enabled}}` 严格保存。卡片保存始终先写本地；平台失败不回滚本地成功。列表页移除只删除 OpenBiliClaw membership，不反向删除平台收藏、书签、Saved、播放列表或稍后观看记录。

六平台授权 E2E 同样从 `auto_sync_enabled = false` 开始并在退出时恢复原值。手动 favorite / watch-later 不修改该开关；自动同步用例只有在用户对 exact platform、action、public content ID 和 expected target 明确同意后才临时开启。配置同意不能替代当次 `allow_state_changing=true` 精确授权。

推荐卡保存不会在前端按平台决定是否同步：只有后端读到 `auto_sync_enabled = true` 才创建 native task。关闭时响应中的 `pending` 不带 task ID，三个图形化保存页仍保留手动同步；带 task ID 的 `pending` / `syncing` 才表示已有任务并禁用重复提交。

旧 `config.toml` 缺少该段时，加载、`GET /api/config` 与 `openbiliclaw config-show` 都按
`false` 解析；保存其它配置字段不会意外把它改成 `true`。首次在任一图形界面从关闭切到
开启，必须先确认外部账号写入警告。列表页的手动单项 / 批量同步是独立的显式授权入口，
即使这里仍为 `false` 也可用。

### `[autostart]`

当前用户作用域的**开机 / 登录自启动**配置（`AutostartConfig`）。该功能只注册当前用户的桌面登录项，不写系统级服务、不要求管理员权限；Docker / 容器环境和未知平台会显示为不支持。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enabled` | bool | `false` | 是否期望系统登录后自动拉起 `openbiliclaw start`。可通过插件 / 桌面 Web 设置页或 `openbiliclaw autostart enable/disable` 修改 |
| `manage_ollama` | bool | `true` | `start` 时如果检测到当前配置需要本机 Ollama，且 endpoint 是默认 `127.0.0.1:11434`，会在 Ollama 未运行时尝试后台拉起 `ollama serve`。自定义端口或远端 endpoint 只探测不拉起 |

`save_config()` 默认会保留磁盘上已有的 `[autostart].enabled`，避免普通配置保存用陈旧快照覆盖用户刚从 API / CLI 改过的自启动开关。只有 `/api/autostart/apply` 和 `openbiliclaw autostart enable/disable` 会以 `autostart_authoritative=true` 权威写入该字段。

如果当前进程依赖 `OPENBILICLAW_*`、`GOOGLE_API_KEY` / `GEMINI_API_KEY`、或配置的抖音 Cookie 环境变量，自启动开启会被拒绝：登录会话通常拿不到交互式 shell 环境变量，应先把这些值写进 `config.toml`。

### `[decision.providers.jev]`

独立 typed decision provider 的开发者配置，类型为
`Config.decision → DecisionConfig.providers → DecisionProvidersConfig.jev → JevDecisionConfig`。
不加入聊天 `[llm]` 调用链，不复用聊天或 embedding 凭据。`enabled=true` 只允许
构建 client；是否调用由 `[director]`、`[discovery.semantic_filter]` 和
`discovery.eval_scorer="jev"` 三条业务路由独立决定。
所有业务路由都不需要 Jev 时，不创建 client、不读取凭据、不产生后台 Jev 调用。

```toml
[decision.providers.jev]
enabled = false
model = "jev-1.13.0"
api_key_env = "TYPESAFE_API_KEY"
timeout_seconds = 2.0
max_attempts = 2
```

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `enabled` | bool | `false` | 允许显式构建 provider；只接受真实布尔值，不把字符串或数字当作开关 |
| `model` | string | `"jev-1.13.0"` | 非空且无首尾空白的模型 ID；固定版本方便归因，换模型须重新校准 |
| `api_key_env` | string | `"TYPESAFE_API_KEY"` | 合法环境变量名称，不是 key 本身；实际秘密由显式调用进程提供 |
| `api_key` | string | `""` | 本机 Token，非空优先于环境变量；API/CLI/对象 repr 不回显。含 Token 保存时 POSIX 文件权限收紧为 0600 |
| `endpoint_url` | string | `"https://api.typesafe.ai/v1/systemone"` | 完整原生接口 URL，HTTPS；仅回环地址允许测试 HTTP。禁止账号密码、查询、片段、空白及重定向 |
| `timeout_seconds` | float | `2.0` | 有限且大于 0 的总请求预算，覆盖所有尝试及重试等待，不是每次尝试各有一份预算 |
| `max_attempts` | int | `2` | 大于等于 1 的整数，包含第一次请求；不接受布尔或小数 |
| `context_limits` | model ID → table | `{}` | 精确模型 ID 对应 `max_request_tokens` 和 `max_state_question_tokens`；两项均必填且为整数，后者不能大于前者 |

模型始终由用户选择，程序只适应它的容量。内置登记含 `jev-1.13.0` / `jev-1.14.0` 的官方
64k / 32k token 双限制（按十进制处理）；未知模型须按服务商规格在设置页或 TOML 登记，
不能把 `G5` 猜成 GPT-5 或套用 Jev 1.13 容量。示例表名为
`[decision.providers.jev.context_limits."实际选中的完整模型ID"]`，两个 token 数须自行核实，
不提供猜测值。关闭所有 Jev 路由可保留未知模型；启用路由但缺容量则报错且 readiness=false。
设置页/API 保存沿既有后台应用 revision 流程，新任务使用新配置；直接改 TOML 仍需完整重启。
`config-show` 和配置 API 显示容量来源、token 限制与工程字节护栏，
不请求 `/models` 或付费接口，不下载 tokenizer，不自动升级模型。

共享预算以所配 token 容量整数作为 UTF-8 字节上限，不再额外扣除 25%：标准窗口对应
64,000 / 32,000 bytes。逐请求计算 native JSON 包装、state 及全部问题和最长单题；
这仍是工程字节上限，不是精确 tokenizer、等比例 token 估算或保证，服务端仍可能拒绝。
旧的显式 48,000 / 24,000（或更小）字节设置仍保留；设为 0 才采用新自动预算。
不将所有 422/429 都误认作上下文溢出。官方依据：[模型文档](https://docs.typesafe.ai/models)、
[OpenAPI](https://api.typesafe.ai/openapi.json)（2026-10-04 核实）。

旧配置缺段时使用默认关闭值；加载 / 保存通过
`validate_jev_decision_config()` 严格校验，非法字段抛 `ConfigError`，不静默回落默认值。
`decision` 命名空间拒绝未知字段（如拼错的 `api_keey`），报错不回显其值。
CLI `config-show` 展示开关、URL、模型、变量名、是否保存 Token 与超时/尝试次数，不执行远端探测。
旧 env-only 配置不改变，不把环境变量值写回 TOML；本机保存的 Token 则随配置进入备份/迁移包，
文件未加密。清除只移除当前配置，不擦除历史备份或环境变量。启用 Jev 路由却未启用 provider
或没有有效凭据时，保存/构建明确失败。

`update_decision_config(current, update)` 是 API 共用的严格部分更新入口：
`decision.providers.jev` 接受上表字段；Token 省略/空串保留，`clear_api_key=true`
明确清除，不能同时替换；URL 变化必须重新填写 Token，避免旧凭据误发。
`context_limits` 是完整替换表，空对象恢复自动容量；三端共享表单保留其它模型条目，
切换模型 ID 不继承上一模型的手动容量。配置校验不做付费探测，启用路由后的正常评估可能计费。

设置页可选择 **Base URL / 完整接口地址**，不限制官方域名。Base URL 经
`jev_endpoint_from_base_url()` 解析：服务根或代理前缀追加 `/v1/systemone`，以 `/v1`
结尾只追加 `/systemone`，忽略末尾斜杠；OpenRouter 示例为 `https://openrouter.ai/api`。
API 部分更新接受 `base_url` 作为 `endpoint_url` 的互斥输入别名；TOML 仍只保存完整
`endpoint_url`，不是新增第二个持久字段。自定义 `/api/alpha/decisions` 等原生接口选择完整地址，
不自动猜路径、不使用 Chat Completions。旧自定义路径保持原样。地址变化仍须重新填写 Token；
仅切换等价 Base/完整表示不需要换 Token。未知网关模型仍须登记精确模型 ID 的双上下文容量，
返回的实际模型必须与所选固定版本一致，不自动改模型或追随浮动别名。

一个 runtime 的完整评估、发现过滤与逐对编排共享有界 client：默认最多 2 个 adapter 调用并发、
32 个已接纳请求（包含运行和等待），排队计入请求的绝对 deadline；连续 5 次真实
adapter 失败打开 30 秒熔断。排队超时与调用方取消不计入 provider 失败。参数是
保守工程预算，不是 Jev 实测吞吐或质量承诺。关闭或重建 runtime 时停止接纳、取消
旧任务并关闭 client；详见[独立决策模块](decision.md)。standalone CLI 的过滤与完整评估调用
采用每请求创建 / 关闭 transport、同一 event loop 共享 gate 的方式，兼容命令内部多次
`asyncio.run()`，不跨 loop 复用 HTTP 连接池。不新增 SDK 或安装依赖。

### `[discovery.jev_evaluation]`

`discovery.eval_scorer="jev"` 是与 `llm` 完整评估互斥的纯 Jev 实验选项；现有
`shadow / learned` 的含义不变。桌面高级设置、插件高级设置、移动设置可选择它，
`GET/PUT /api/config` 读写模式与下列预算 / 词表；API 的 `jev_provider` 只提供
readiness 信息，不返回 key。`config-show` 展示模式及非 token 的字节护栏。

| 字段 | 默认 | 含义 |
|---|---|---|
| `topic_labels` | 内置粗分类 | 受控主题列表；未知明确保留，不动态创造新标签 |
| `franchise_labels` | `[]` | 受控 IP / 系列 / 品牌名称；未配词表时无法识别新 IP |
| `max_state_question_bytes` | `0` | 0=按选定模型自动；非零是 state 加最长题的额外 UTF-8 护栏，不得超过该模型工程预算 |
| `max_request_bytes` | `0` | 0=按选定模型自动；非零是完整原生请求的额外 UTF-8 护栏，不得超过该模型工程预算 |
| `max_candidates_per_request` | `64` | 有界打包搜索上限，1–64；实际批量由双预算决定，不再默认停在 4 条；原有手动小上限保留 |
| `max_questions_per_request` | `0` | 0=仅受容量限制；非零为 8–640。原生无独立题数上限，不能把候选的 8 题拆开 |
| `max_question_bytes` | `0` | 0=仅受组合窗口限制；非零为单题 canonical JSON 字节护栏，至少 256 |
| `max_calls` | `32` | 一次 evaluator 调用的子批调用数上限 |
| `budget_seconds` | `30.0` | 一次 evaluator 共用的总预算，不是每个子批各一份 |

8 题使用联合时效结论，硬过期字段不再独立组合。已有非零题数上限保持原值；
端点进入证据缓存／停放恢复身份，Token 不进入。

预算与词表严格验证；词表预留 unknown 选项，不能静默截断。固定模型版本进入缓存
身份；旧配置显式 24000/48000 会保留为更严的人工护栏，想随更大模型扩大需改为 0。
按需画像保留必需约束，再加载相关事实；所有已开批次可接受后续能装下的完整候选，
不因一条大候选关闭前批空位；到达 max_calls 后仍可填已有空位，不增加 HTTP 调用。
单条仍超限时使用带
源位置/摘要/覆盖标记的完整原文摘录；不能放下必需内容则预算停放，不切模型或隐式调 LLM。
三个新增打包字段可由 TOML 或配置 API 更新，API 重建 evaluator 后的新任务生效，
在飞任务使用旧快照。官方标准容量只可收紧，不能通过配置扩大；实验扩窗 header 默认不发送。
模型容量、选择策略也进入缓存
命名空间；完整评估拒绝 `jev-latest / jev-preview` 浮动别名。可在设置页 Jev 连接区启用
`decision.providers.jev`、填写 URL/Token/模型/容量，与评估模式在同一次保存中生效，也可沿用 TOML/env；
保存时缺少凭据会失败，不显示虚假的切换成功。Jev 与封面多模态评估、Jev 预过滤
同时开启会报错。它原生仅文本，未识别类别如实保留；不会隐式改成混合 LLM 模式。
沿用的入池阈值尚未做 Jev 中文标定。该切换影响后续评估，不批量迁移历史结果。

三端连接区的“测试连接与评估”使用当前填写草稿（不是必须先保存），向当前固定模型发送
1 条合成内容完整 8 题；一次 HTTP 尝试，可能少量计费。不读取真实画像、不写配置，
成功仅代表本次完整探测通过。修改配置后旧提示失效，保存仍是独立操作。

### `[director]`

推荐导演的业务路由，类型为 `Config.director → DirectorConfig`。`mode` 是灰度开关，
`strategy` 才是用户选择的三种编排方式，两者不能混用。默认关闭，保留既有推荐路径。

`[director]` 和 `[discovery.semantic_filter]` 当前是
TOML-only 配置，不在设置页 / `/api/config` 暴露切换入口；`[decision.providers.jev]`
已可由共用连接表单配置。手动修改 TOML 后必须完整停止并
重新启动后端，使 API、推荐与发现子进程一起读取新配置；仅刷新页面或重建 API
进程内 runtime 不会同步其他子进程。桌面安装需退出后重新启动整个应用。
内核重建时的 epoch / 取消机制保证旧请求不跨配置提交，但不是跨进程配置分发。

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `mode` | string | `"off"` | `off / shadow / enforce`；shadow 记录导演提案，返回同一 safety shortlist 的确定性 pair baseline，仍消耗模型预算；不是旧 MMR 严格不干预，恢复旧路径用 off |
| `strategy` | string | `"agent_jev"` | `jev_recurrent` 逐次选两张拼屏；`agent_jev` 先排未来草稿再局部修补；`agent_only` 只由 Agent 提前编排 |
| `decision_provider` | string | `"jev"` | 当前只支持独立 Jev provider；Agent-only 编排不会隐式调用它 |
| `planning_horizon_screens` | int | `3` | Agent 最多提前规划的屏数，`1..3`；不等于一次提交这些屏，库存不足可缩短 |
| `plan_ttl_seconds` | int | `300` | 提前草稿有效期，`1..3600` 秒；过期不能冒充有效计划 |
| `planning_budget_seconds` | float | `20.0` | 一次 Agent 规划总预算，`0.01..60` 秒 |
| `decision_budget_seconds` | float | `8.0` | 一次屏内决策总预算，`0.01..60` 秒；共享 client 的排队也计入 |
| `max_decision_calls` | int | `10` | 一次屏内最多决策调用数，`1..10` |
| `max_candidates` | int | `40` | 本地 shortlist 上限，`2..40`；全库候选不进入 prompt |

屏大小来自本次推荐请求，而不是隐藏的固定 6 张。每步追加两张；剩一个位置时允许
确定性合法尾卡。任何逐对结果都只是 tentative，最终整屏校验后一次提交。
已提交屏即使尚无曝光确认也不可原位换卡。完整执行与反馈合同见[推荐导演](director.md)。

最小安全试用配置（真实环境先用 shadow）：

```toml
[decision.providers.jev]
enabled = true
model = "jev-1.13.0"
api_key_env = "TYPESAFE_API_KEY"

[director]
mode = "shadow"
strategy = "agent_jev"

[discovery.semantic_filter]
mode = "off"
```

只试纯 Agent 时把 `strategy` 改为 `agent_only`，并保持过滤关闭，即可不启用 Jev 或配置
其 Key。只开启过滤也不要求启用导演。TOML 的未知字段、错误枚举、bool 冒充数值、
非有限数值均在加载 / 渲染 / 保存时拒绝；运行诊断同样报告具体字段。

这些配置在源码、Docker、桌面安装中使用同一 TOML 合同；无新增模型下载或依赖安装。
环境变量必须由**实际启动后端的进程**继承：在另一个终端临时设置变量不会改变已经
运行的桌面进程，Docker 容器也不会自动继承任意宿主机变量。迁移配置后应在目标运行
环境重新提供 Key；不要把 Key 填入 `api_key_env` 或提交到仓库。
Docker 必须在 backend 服务中显式映射该变量；变更环境后重新创建容器，普通
`restart` 不会更新容器环境，步骤见[Docker 部署](../docker-deployment.md#可选jev-决策与推荐导演)。

### `[discovery.semantic_filter]`

独立发现阶段语义过滤，类型为 `DiscoveryConfig.semantic_filter → SemanticFilterConfig`。
当前只询问候选是否明确违反**稳定避雷偏好**，不把陌生、兴趣相关性弱或“今天不想看”
自动当作长期拒绝。探索候选始终保留，原有 LLM 仍提供 temporal/topic/style/franchise
元数据。Jev 的 Noul 数值是模型证据，不是点击率或用户满意度。

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `mode` | string | `"off"` | `off / shadow / enforce`，与导演模式完全独立 |
| `provider` | string | `"jev"` | 当前唯一支持的独立 decision provider |
| `refusal_threshold` | float | `1.0` | `0.5..1.0`；默认只是保守 shadow 起点，不是经验证的分类阈值 |
| `calibration_tag` | string | `""` | 至多 200 字符的领域校准记录标识；enforce 必填；填写标识本身不是质量证明 |
| `calibration_model` | string | `""` | enforce 必须等于当前固定 Jev 模型；禁止用 `jev-latest / jev-preview` 校准别名 |
| `max_candidates_per_cycle` | int | `30` | 每个 evaluator wave 最多送入 Jev 的非探索候选，`1..90` |
| `max_calls_per_cycle` | int | `1` | 每 wave 最大请求次数，`1..3`；单次最多 30 个候选 |
| `decision_budget_seconds` | float | `2.0` | 整个 wave 的请求与排队总预算，`0.01..30` 秒 |

这里的 cycle 是一次 `evaluate_content_batch()` wave，不是无限持续的 daemon 周期。
另有 24,000 UTF-8 字节的工程输入上限；超限不截断完整避雷项，而是保留候选交给原流程。
模型失败、拒答、结果绑定错误、超时、超预算、审计未落库都 fail-open，不伪造成功。

`eval_prefilter_mode="enforce"` 与 Jev filter enforce 在加载 / 保存时互斥。
校准 cohort 在两种模型过滤之前冻结：embedding shadow、learned/shadow scorer、
Jev shadow 的样本都绕过双方模型拒绝，保留完整 LLM 对照，确定性硬规则仍生效。
因此要让 Jev enforce 实际延期候选，应关闭 embedding prefilter，并使用普通 `llm`
scorer；若保留任一校准路由，就只观察 would-filter。

有效且校准匹配的拒绝只是**本 wave 延期**：持有当前 claim token 的行回到
`pending_eval`，不写低分、不增加失败重试、不改画像或删除内容。下一次 claim 自动绕过
模型拒绝取得完整 LLM 评估，避免反复拒绝造成永久饥饿。当前实现不承诺永久省掉这次
LLM 评估，也不会从“本轮不合适”推导长期不喜欢。审计与接口见[发现模块](discovery.md#独立-jev-语义过滤)。

### `[llm]`

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `routing_version` | int | `2` | LLM 实例路由配置版本。新配置固定为 `2` |
| `default_chain` | list[string] | `["deepseek"]` | 全局有序实例链。每一项引用一个 `[llm.instances.<id>]`；请求按从左到右的顺序尝试 |
| `concurrency` | int | `3` | 单 runtime 的 LLM 总并发上限；后台容量派生为 `max(1, total-1)`（默认 2）。合法范围 `1..16` |
| `timeout` | int | `1200` | 每个实例请求的超时秒数，默认 20 分钟，合法范围 `10..1200` |
| `cost_aware_routing` | bool | `false` | 同模型多实例时，按当前价格把便宜的实例排到调用链前面（只重排相同归一化 model 的实例；不同模型永不互换）。未知价格排最后，排序器异常时回退配置顺序。默认关闭，不改变现有路由行为 |
| `cost_multiplier` | float | `1.0` | `llm_usage.estimated_cost_cny` 的校准系数（issue #353），合法范围 `0.1..20`。静态价目表与实际账单有稳定倍差时（尤其 `openai_compatible` 中转）设成实测倍数；`UsageRecorder` 写库时整体缩放，`openbiliclaw cost`、每日预算与 `budget_exceeded` 事件随之对齐。只影响新写入行 |

`default_chain` 里的元素是**实例 ID**，不是 Provider 类型。一个实例是一套完整、可独立调用的端点配置，因此可以同时存在两个 `provider_type = "openai_compatible"` 的中转渠道、两个 OpenAI 账号，或同一网关上的不同模型：

```toml
[llm]
routing_version = 2
default_chain = ["relay-primary", "relay-backup", "deepseek"]
concurrency = 3
timeout = 1200

[llm.instances.relay-primary]
name = "主中转"
provider_type = "openai_compatible"
enabled = true
api_key = "sk-..."
model = "gpt-5-nano"
base_url = "https://primary.example.com/v1"

[llm.instances.relay-backup]
name = "备用中转"
provider_type = "openai_compatible"
enabled = true
api_key = "sk-..."
model = "gpt-5-nano"
base_url = "https://backup.example.com/v1"

[llm.instances.deepseek]
name = "DeepSeek 官方"
provider_type = "deepseek"
enabled = true
api_key = "sk-..."
model = "deepseek-v4-flash"
base_url = "https://api.deepseek.com"
```

**手工添加备用渠道**。以 [Infron](https://infron.ai/docs/frameworks-and-integrations/openai-sdk) 为例，在本机 `config.toml` 中启用 [示例文件](../../config.example.toml) 的 `[llm.instances.infron]`，填写该渠道的密钥，保留 `openai/gpt-4o-mini` 的模型前缀。若已有可用的 `deepseek` 实例，回到文件前面的 `[llm]`，把原有的 `default_chain` 改成 `["deepseek", "infron"]`。只用新渠道时，改成 `["infron"]`。在实例表下另写 `default_chain` 会把它放进该实例，无法改变全局顺序。加入备用渠道之前，确认可以把请求内容发给该服务。

链只在当前实例出现 Provider 级失败、超时、限流或无有效内容时继续；限流冷却按**实例 ID**隔离，同类型的健康备用渠道不会被一起冷却。保存时会阻止空链、重复引用、不存在或停用的实例，以及缺少必要凭据的启用实例。`PUT /api/config` 遇到 blocking issue 返回 400，并保持磁盘和运行时原状。

> DeepSeek 官方 API 对内容安全审核较严，`rebuild-profile` / `init` 偏好分析遇到
> HTTP 400 `"Content Exists Risk"` 时，系统会自动拆分并跳过命中事件；更稳的做法是给
> `default_chain` 加一个第三方中转（`openai_compatible`）作为 fallback。

### `[llm.instances.<instance_id>]`

实例 ID 必须以小写字母或数字开头，后续只允许小写字母、数字、`_`、`-`，最长 64 个字符；它必须唯一且保存后应保持稳定，调用统计、失败日志、路由和冷却都用它区分具体渠道。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `name` | string | 实例 ID | 设置页显示名称，可重复 |
| `provider_type` | string | `""` | 适配器类型：`openai` / `claude` / `gemini` / `deepseek` / `ollama` / `openrouter` / `orcarouter` / `requesty` / `api_route` / `cheaperinference` / `opencode_go` / `openai_compatible` |
| `enabled` | bool | `true` | 是否允许注册和引用；停用实例不能留在任何链里 |
| `api_key` | string | `""` | 此实例自己的凭据；API 默认只回显掩码 |
| `model` | string | `""` | 此实例固定使用的聊天模型 |
| `base_url` | string | `""` | 此实例的服务地址；留空时按适配器默认值 |
| `auth_mode` | string | `""` | OpenAI 的 `api_key` / `codex_oauth` 认证模式 |
| `api_flavor` | string | `""` | OpenAI / OpenAI-compatible 的 `chat_completions` / `responses` 协议选择 |
| `http_referer` / `x_title` | string | `""` | OpenRouter 可选归属请求头 |
| `reasoning_effort` | string | `"medium"` | 支持该能力的适配器默认推理档位；空字符串表示不请求通用 effort（DeepSeek 例外：显式关闭 thinking） |
| `num_ctx` | int | `0` | 仅 Ollama 使用；`0` 采用服务端默认上下文 |

以下小节说明各 `provider_type` 的专属语义。

#### OpenAI（`provider_type = "openai"`）

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `api_key` | string | `""` | API Key；启用并进入任意调用链时必填（`codex_oauth` 除外） |
| `model` | string | `"gpt-5-nano"` | 模型名称（按 `base_url` 后端实际部署的模型填，例如 vLLM 上是 `meta-llama/Llama-3.1-70B-Instruct`） |
| `base_url` | string | `""` | 留空使用 OpenAI 官方 `https://api.openai.com/v1`；指向任何 OpenAI 兼容服务的 `/v1` 端点：Azure OpenAI / vLLM / LMStudio / OneAPI / Cloudflare AI Gateway / 自建 LLM 网关 |
| `auth_mode` | string | `""` | 认证模式：`""` / `"api_key"` 使用 `api_key`；`"codex_oauth"` 使用 `openbiliclaw login codex` 导入的 Codex CLI ChatGPT OAuth 凭据 |
| `api_flavor` | string | `""` | API 端点协议（issue #72）：`""` / `"chat_completions"` 走 `/v1/chat/completions`（默认）；`"responses"` 走 `/v1/responses`——部分第三方网关的 GPT 模型只开放这个端点。非法值会被 `_collect_config_issues` 以 blocking 级拦下 |
| `reasoning_effort` | string | `"medium"` | OpenAI 官方 GPT-5 / o-series 生效；Chat Completions 映射到 `reasoning_effort`，Responses 映射到 `reasoning.effort`。空字符串省略该字段，明确填写的 `none/minimal/low/medium/high/xhigh/max` 原样交给官方接口按具体模型校验；普通 GPT-4 不发送 |

> `openai` 实例默认指 OpenAI 官方，也能通过 `base_url` 指向兼容服务；需要同时管理多个兼容渠道时，优先使用多个 `openai_compatible` 实例，身份和用量归属更清晰。
> 例如：
> - Azure OpenAI → `base_url = "https://your-resource.openai.azure.com/openai/deployments/your-deployment"`
> - 本地 vLLM → `base_url = "http://localhost:8000/v1"`，`api_key` 任填或留空
> - OneAPI 网关 → `base_url = "https://your-oneapi.example.com/v1"`

> `auth_mode = "codex_oauth"` 是实验性 / 非官方路径：OpenAI 官方 API 认证仍以 Platform API key 为稳定入口。启用前先运行 `openbiliclaw login codex`，OpenBiliClaw 会从官方 Codex CLI 登录态导入 token 到 `~/.openbiliclaw/codex_auth.json`，并立即做一次真实 LLM 能力探测。该模式下 `api_key` 会被忽略，`api_flavor` 不再需要设置（传输层固定为官方 Codex 通道）；请求发往 `https://chatgpt.com/backend-api/codex/responses`——官方 Codex CLI 同款通道，而不是 `api.openai.com/v1`。`base_url` 只能留空或指向官方 Codex 域名，避免把 ChatGPT OAuth token 发给第三方代理。`model` 必须是 Codex 后端模型（如 `gpt-5.4` / `gpt-5.5` / `gpt-5.6-*` / `gpt-5.3-codex-spark`）；Platform API 模型（如 `gpt-5-nano`）会被该通道以 HTTP 400 拒绝。

#### Claude（`provider_type = "claude"`）

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `api_key` | string | `""` | Anthropic API Key |
| `model` | string | `"claude-sonnet-5-5"` | 模型名称。留空时回退到该值；2026-10-14 起 `claude-sonnet-4-20250514` 已下线 |
| `base_url` | string | `""` | 留空 = Anthropic 官方 `https://api.anthropic.com`；使用第三方中转 / 网关时填其地址（需实现 Anthropic 协议 `/v1/messages`，issue #72） |
| `reasoning_effort` | string | `"medium"` | Claude Sonnet 4.6+、Opus 4.5+ 等已确认型号映射到 `output_config.effort`；旧型号不发送。空渠道调用在支持型号上映射为最低安全档 `low` |

#### Gemini（`provider_type = "gemini"`）

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `api_key` | string | `""` | Gemini API Key；未填写时可读取 `GOOGLE_API_KEY` / `GEMINI_API_KEY` |
| `model` | string | `"gemini-2.5-flash"` | Gemini 模型名称 |
| `reasoning_effort` | string | `"medium"` | Gemini 3 映射 `thinkingLevel`；Gemini 2.5 以当前输出上限的 50% budget 近似中档。空渠道调用在 2.5 Flash 关闭 thinking，在不能关闭的 2.5 Pro / Gemini 3 降到最低合法档 |

> Gemini provider 按官方 quickstart 走 `google-genai` SDK 的 Gemini Developer API，不是 Vertex AI。

#### DeepSeek（`provider_type = "deepseek"`）

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `api_key` | string | `""` | DeepSeek API Key |
| `model` | string | `"deepseek-v4-flash"` | 模型名称（可选 `deepseek-v4-pro`；旧 `deepseek-chat` / `deepseek-reasoner` 将于 2026/07/24 弃用） |
| `base_url` | string | `"https://api.deepseek.com"` | API 地址；可填 DeepSeek-compatible 中转 / 私有网关，registry 会把该值实际传给 SDK，并按这个 endpoint 决定直连或使用 `[network]` 代理 |
| `reasoning_effort` | string | `"medium"` | 深度任务默认均衡档；DeepSeek 官方会把 portable `low/medium` 映射为 native `high`，`xhigh/max` 映射为 `max`。渠道型 discovery / recommendation / sources 调用仍按单次 `""` 真正关闭 thinking；手动设 `""` 可全局关闭 |

#### Ollama（`provider_type = "ollama"`）

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `model` | string | `"qwen2.5:7b"` | 本地模型名称 |
| `base_url` | string | `"http://127.0.0.1:11434/v1"` | Ollama OpenAI-compatible `/v1` 服务地址。默认用 `127.0.0.1`（而非 `localhost`）与 Ollama 只监听 IPv4 的默认行为对齐，避免 `localhost` 被解析到 IPv6 (`::1`) 导致连接超时 |
| `num_ctx` | int | `0` | 上下文窗口 (tokens)。`0` = 用 Ollama 服务端默认值（通常 4096），走 `/v1` 兼容层。`>0`（推荐 `8192`）时聊天改走原生 `/api/chat` 端点并传 `options.num_ctx`——`/v1` 兼容层会静默丢弃 `num_ctx`，大批量 prompt 超 4096 即被截断、本地小模型输出无法解析的 JSON。仅 Ollama 生效 |

> Ollama 不需要 API Key，适合本地开发测试。

> **聊天模型必须明确填写：** `model` 为空时 Ollama 不会进入 chat registry，即使实例已启用也不会猜模型或回退到 `llama3`。只使用 Ollama `bge-m3` 做 embedding 时无需创建聊天实例；embedding 会走独立配置，不会触发聊天探针。
>
> **`num_ctx` 为何重要：** Ollama 的 OpenAI 兼容 `/v1` 端点不接受 `num_ctx`，模型按服务端默认上下文（多为 4096）加载。发现循环里 discovery 批量评估 / 推荐文案批量生成等 prompt 很容易超 4096，被静默截断后小模型（如 `qwen:7b`）就会吐出非法 JSON、或为整批视频生成同一句重复文案。设 `num_ctx = 8192` 后，OpenBiliClaw 改用原生 `/api/chat` 端点（已实测 `context_length` 真正变为 8192）即可规避。

#### OpenRouter（`provider_type = "openrouter"`）

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `api_key` | string | `""` | OpenRouter API Key |
| `model` | string | `"openai/gpt-5-nano"` | OpenRouter 模型名称 |
| `base_url` | string | `"https://openrouter.ai/api/v1"` | OpenRouter API 地址 |
| `http_referer` | string | `""` | 可选的 `HTTP-Referer` 请求头 |
| `x_title` | string | `"OpenBiliClaw"` | 可选的 `X-Title` 请求头 |
| `reasoning_effort` | string | `"medium"` | 通过 OpenRouter `reasoning.effort` 统一映射目标厂商；空渠道调用不发送（adapter 没有 per-model mandatory metadata，不能安全地对强制推理模型发 `none`） |

> `http_referer` 和 `x_title` 都是可选项；留空时不会阻止请求发送。

#### OrcaRouter（`provider_type = "orcarouter"`）

[OrcaRouter](https://www.orcarouter.ai) 是 OpenAI 协议兼容的模型路由网关，一个 Key 即可按需路由 150+ 模型，并在网关层提供默认拒绝的零信任安全。它继承 OpenAI 系 adapter 的超时 / 重试 / 错误归一化 / JSON mode / per-call model 语义。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `api_key` | string | `""` | OrcaRouter API Key |
| `model` | string | `"openai/gpt-4o"` | OrcaRouter 路由的模型名（`<vendor>/<model>` 或平台别名） |
| `base_url` | string | `"https://api.orcarouter.ai/v1"` | OrcaRouter API 地址 |
| `reasoning_effort` | string | `"medium"` | 保留以对齐统一配置面；网关把推理参数原样转发给上游路由，非推理模型会以 HTTP 400 拒绝，因此适配器**不发送** `reasoning_effort` / `reasoning`，推理模型使用自身默认档位 |

> OrcaRouter 没有 embedding 接口；需要向量化时在 `[llm.embedding]` 独立配置 Ollama / Gemini / OpenAI 等。

#### Requesty（`provider_type = "requesty"`）

[Requesty](https://www.requesty.ai) 是 OpenAI 协议兼容的 LLM 网关，一个 Key 即可路由 OpenAI / Anthropic / Google / DeepSeek 等多家模型。它继承 OpenAI 系 adapter 的超时 / 重试 / 错误归一化 / JSON mode / per-call model 语义。API Key 在 https://app.requesty.ai/api-keys 创建，文档见 https://docs.requesty.ai 。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `api_key` | string | `""` | Requesty API Key |
| `model` | string | `"openai/gpt-4o-mini"` | 模型名（`<vendor>/<model>`，或 `GET /v1/models/managed` 返回的托管策略 ID） |
| `base_url` | string | `"https://router.requesty.ai/v1"` | Requesty API 地址；数据需留在欧盟时可改为 `https://router.eu.requesty.ai/v1` |
| `reasoning_effort` | string | `"medium"` | 保留以对齐统一配置面；适配器**不发送** `reasoning_effort` / `reasoning`，推理模型使用自身默认档位 |

> 设置页「获取模型」会先列出 `GET /v1/models/managed` 的托管策略，再合并 `GET /v1/models` 的完整模型目录。Requesty 没有接入 embedding；需要向量化时在 `[llm.embedding]` 独立配置 Ollama / Gemini / OpenAI 等。

#### API Route（`provider_type = "api_route"`）

API Route 是 OpenAI 兼容的多模型网关。可在桌面设置页、首次运行向导、浏览器扩展或 CLI 选择 API Route，创建独立实例并将实例 ID 加入 `default_chain`。API Key 在 [API Route](https://global.api-route.com/) 获取。

| 键 | 默认值 | 说明 |
|----|--------|------|
| `api_key` | `""` | API Route API Key；加入调用链时必填 |
| `model` | `"gpt-5.5"` | 模型 ID，可在设置页获取模型或手填 |
| `base_url` | `"https://global.api-route.com/v1"` | OpenAI 兼容接口，可覆盖 |

API Route 适配器不发送 `reasoning_effort`，且不提供 embedding；需要向量化时单独配置 `[llm.embedding]`。

#### Cheaper Inference（`provider_type = "cheaperinference"`）

Cheaper Inference 是 OpenAI 兼容的多模型网关，一个 Key 即可调用多家模型，模型名不带厂商前缀（如 `gpt-5.4-mini` / `claude-sonnet-5`）。可在桌面设置页、首次运行向导、浏览器扩展或 CLI 选择 Cheaper Inference，创建独立实例并将实例 ID 加入 `default_chain`。API Key 在 https://cheaperinference.com/signup 创建（`ci_live_` 开头）。

| 键 | 默认值 | 说明 |
|----|--------|------|
| `api_key` | `""` | Cheaper Inference API Key；加入调用链时必填 |
| `model` | `"gpt-5.4-mini"` | 模型 ID，可在设置页获取模型或手填 |
| `base_url` | `"https://api.cheaperinference.com/v1"` | OpenAI 兼容接口，可覆盖 |

Cheaper Inference 适配器不发送 `reasoning_effort`，且不提供 embedding；需要向量化时单独配置 `[llm.embedding]`。「获取模型」只列出 `GET /v1/models` 中 `type` 为 `text` 的聊天模型，图像 / 视频模型不会出现。

#### OpenCode Go（`provider_type = "opencode_go"`）

OpenCode Go 是 OpenCode 的订阅网关（Go / Go Plus，$10/月起），走 OpenAI 兼容端点 `https://opencode.ai/inference/go/openai/v1`。Go 对 chat 请求有两条协议外要求：必须带稳定的 `x-opencode-session` 头（缺失直接 HTTP 400，用于上游路由与 prompt cache），并用自己的 User-Agent 而非 SDK 默认值。两项都由适配器自动补齐，用户只需填 Key 与模型名；session id 由 endpoint + model 确定性派生，进程重启后不变。

| 键 | 默认值 | 说明 |
|----|--------|------|
| `api_key` | `""` | OpenCode Go API Key；加入调用链时必填 |
| `model` | `"kimi-k3"` | 模型 ID，见 https://opencode.ai/console/go#models |
| `base_url` | `"https://opencode.ai/inference/go/openai/v1"` | OpenAI 兼容接口，可覆盖（例如前置中转） |

适配器不发送 `reasoning_effort`：Go 在同一端点上同时路由推理 / 非推理模型，透传该字段可能被拒。「获取模型」不接 Go——它的 `/v1/models` 位于 `/inference/go/v1/models`，不在 OpenAI 兼容 base_url 下，界面会提示去 Go 控制台复制模型 ID。`supports_embedding = False`：Go 的 embedding / decision 端点不需要 session 头，但本适配器只覆盖 chat 路径，向量化请单独配置 `[llm.embedding]`。

> ⚠️ OpenCode Go 的服务条款把目标流量描述为 coding agent 请求，并声明会监控滥用。把该订阅用于本项目的批量内容评估属于用户自己的订阅决定，是否合规由用户自行确认；OpenBiliClaw 不代用户绕过该监控。

#### OpenAI-compatible（`provider_type = "openai_compatible"`）

通用 OpenAI 协议兼容适配器，用于接入 Groq / Together / Azure OpenAI / vLLM / 自建等任何兼容端点。每个 `[llm.instances.<id>]` 都是独立身份，可以同时配置任意数量的账号、网关与模型；cost、retry、限流冷却和探测结果不会互相混淆。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `api_key` | string | `""` | 上游服务的 API Key；可留空——不鉴权的自建服务（vLLM / LM Studio / llama.cpp server 等）无需填写，适配器会发送占位 Key |
| `model` | string | `""` | 上游服务的模型名（如 `llama-3.1-70b-versatile`、`Qwen/Qwen2.5-72B-Instruct-Turbo`、Azure 部署名等） |
| `base_url` | string | `""` | **必填**。上游服务的 OpenAI 协议端点；缺失时配置校验会指向具体实例并拒绝保存 |
| `api_flavor` | string | `""` | API 端点协议（issue #72）：`""` / `"chat_completions"` 走 `/v1/chat/completions`（默认）；`"responses"` 走 `/v1/responses`——部分第三方网关的 GPT 模型只开放这个端点 |
| `reasoning_effort` | string | `""`（新实例） | 空值不发送；明确填写非空值时分别透传到 Chat `reasoning_effort` 或 Responses `reasoning.effort`。兼容协议没有统一能力声明，目标网关是否接受由其自身校验 |

常见示例：

| 服务 | base_url | model 示例 |
|------|----------|-----------|
| Groq | `https://api.groq.com/openai/v1` | `llama-3.1-70b-versatile` |
| Together | `https://api.together.xyz/v1` | `Qwen/Qwen2.5-72B-Instruct-Turbo` |
| Azure OpenAI | `https://<resource>.openai.azure.com/openai/deployments/<deployment>` | `(matches deployment name)` |
| vLLM 自建 | `http://localhost:8000/v1` | `(vLLM 加载的模型名)` |

`[llm.embedding].provider` 也接受 `openai_compatible`：多数 OpenAI-compat 后端（Together / vLLM / Azure）都暴露 `/v1/embeddings`，可以直接挂上来，与 chat 用同一组 base_url 也行（互相独立的 provider 实例）。

### `[llm.pricing]`

价格目录与用户覆盖（issue #353 后续）。随包 catalog 由 `scripts/build_llm_price_catalog.py` 从 models.dev（provider/model 价目）与 OpenRouter（UTC 峰谷窗口 + 长上下文档位）生成；运行时按 provider/model/当前时刻解析，解析不到才回退 `llm.pricing` 静态表（`pricing.py`）并标 `fallback` 置信度。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `usd_cny_rate` | float | `7.2` | catalog 的 USD 报价换算成 CNY 的汇率，合法范围 `1..50`。写死在配置里，避免历史 `llm_usage` 行随汇率变化而重算 |
| `catalog_path` | string | `""` | 自定义 catalog JSON 路径；空 = 优先 `data/pricing_catalog.json`（`openbiliclaw price --sync` 写入），否则随包 `src/openbiliclaw/llm/pricing_catalog.json` |
| `overrides` | array | `[]` | 用户单价覆盖，优先级最高；同步/重建 catalog 不会覆盖 |

覆盖示例（单价单位是**每百万 token**，币种 `USD` 或 `CNY`）：

```toml
[llm.pricing]
usd_cny_rate = 7.2

[[llm.pricing.overrides]]
provider = "openai_compatible"
model = "glm-5.3-flash"
input = 0.15
output = 0.50
cache_read = 0.03
currency = "USD"
```

`provider/model` 都必填，`input` / `output` 必须是有限非负数且不超过 `1e6`/百万 token；缺字段、负数、`nan/inf` 或超限的条目会被忽略并打 WARNING。`llm.cost_multiplier` 同样只接受有限正数，`nan/inf` 回退 `1.0`。`openbiliclaw price --provider … --model …` 可以查看解析结果、当前峰谷档位和置信度。目录里 `0` / 缺失价格不会被当成免费：未知中转站按同模型跨 provider 的**最高价**做保守上界。

### `[llm.embedding]`

Embedding 服务用于多个语义任务：discovery 内容兴趣预过滤、recommendation 跨主题去重、PoolCurator 反馈相似度判定、interest / avoidance probe 主题归类。

**本段拥有独立的 `api_key` / `base_url`，与聊天实例和 `[llm].default_chain` 完全解耦。** 不再被迫为「embedding 用 OpenAI 但 chat 用 DeepSeek」这种场景在两处填同一组凭据。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `provider` | string | `""` | 留空 = 不启用 embedding；不会跟随聊天调用链。可填 `"openai"` / `"gemini"` / `"ollama"` / `"openai_compatible"` / `"openrouter"` / **`"dashscope"`**（阿里百炼多模态向量）。Claude / DeepSeek 没有 embedding 接口；OpenRouter 必须显式配 `model` |
| `model` | string | `"gemini-embedding-001"` | embedding 模型名；按 provider 自动填合理默认：`gemini → gemini-embedding-001` / `openai → text-embedding-3-small` / `ollama → bge-m3` / **`dashscope → qwen3-vl-embedding`**。`openrouter` / `openai_compatible` 无安全默认，需要显式指定 |
| `api_key` | string | `""` | v0.3.32+ embedding 专属 API Key。默认不会借用 `[llm.<provider>].api_key`；只有 `fallback_enabled=true` 时才允许旧配置借用 chat-side 凭据并打一条 WARNING。Ollama 不需要 |
| `base_url` | string | `""` | v0.3.32+ embedding 专属 base URL。留空使用 provider 默认值（OpenAI → `api.openai.com/v1`、Ollama → `localhost:11434/v1`、Gemini → 官方 API）；Gemini 可填代理地址 |
| `output_dimensionality` | int | `1024` | embedding 目标向量维度。默认 1024，与本地 Ollama `bge-m3` 对齐；Gemini 会传 `output_dimensionality`，`provider = "openai"` 且模型为 `text-embedding-3-*` 时会传 `dimensions`。Ollama / OpenRouter / 泛 OpenAI-compatible 等未确认支持的后端不传参数，也不会把 cache 标成伪维度。设为 `0` 表示使用 provider 原生默认维度 |
| `similarity_threshold` | float | `0.82` | 余弦相似度阈值，超过即视为"同主题" |
| `fallback_enabled` | bool | `false` | 旧兼容开关；允许备选类型借用第一个同类型、已启用聊天实例的凭据 |
| `fallback_provider` | string | `""` | 构建服务时的第二个 embedding 备选 Provider。留空 = 不 fallback；可填 `openai` / `gemini` / `ollama` / `openai_compatible`。当前不是实例调用链，请求失败后不会自动切换到备选，也不会自动走 `ollama → gemini → openai` 链 |
| `multimodal_enabled` | bool | `false` | 是否启用**封面图单独** embedding（image-only 向量，与文本同一模型空间），供 recommendation `precompute_delight_scores` 的封面视觉加成消费。默认关闭。开启后仍需当前 `model` 支持图像（如 `gemini-embedding-2`，或 `dashscope` + `qwen3-vl-embedding`）；本地 `ollama` + `bge-m3` 等纯文本模型会自动跳过，不报错。与 `[discovery].multimodal_evaluation_enabled`（vision LLM 评估）相互独立。**插件设置页与桌面 Web 设置的 Embedding 段均可直接勾选**（`dashscope` 也已加入 provider 下拉），无需手改 TOML |
| `cache_max_bytes` | int | `0` | L2 持久化缓存（`data/embedding_cache.db`）磁盘预算，单位字节；`0` = 不设上限（默认）。向量本身已按紧凑 float32 二进制存储（4096 维约 16 KiB/行），此上限进一步约束长跑 discovery/warmup 的磁盘增长：占用超过 `cache_max_bytes × cache_high_watermark` 时开始淘汰（先删失效 namespace / 旧 legacy 行，再按最近访问时间淘汰 active namespace 最旧行），直到降到 `cache_max_bytes × cache_low_watermark`。缓存可重建，淘汰只影响冷数据。建议值 `536870912`（512 MiB） |
| `cache_high_watermark` | float | `0.9` | 容量淘汰触发水位（占用 / 预算 的比例，0..1），需 `>= cache_low_watermark` |
| `cache_low_watermark` | float | `0.7` | 容量淘汰停止水位（占用 / 预算 的比例，0..1），需 `<= cache_high_watermark` |

#### DashScope / Qwen 多模态 embedding 示例

```toml
[llm.embedding]
provider = "dashscope"
model = "qwen3-vl-embedding"
api_key = "sk-..."          # 或环境变量 DASHSCOPE_API_KEY
base_url = ""               # 默认 https://dashscope.aliyuncs.com；国际站可填 https://dashscope-intl.aliyuncs.com
output_dimensionality = 1024  # qwen3-vl-embedding 支持 2560/2048/1536/1024/768/512/256
similarity_threshold = 0.82
multimodal_enabled = true   # 封面 image-only 向量；与文本同一空间
```

说明：DashScope 多模态向量走**原生** `.../multimodal-embedding/multimodal-embedding` 接口，**不是** `compatible-mode/v1/embeddings`。聊天若要用通义，新建 `provider_type = "openai_compatible"` 的聊天实例并指向 `compatible-mode/v1`；embedding 与 chat 凭据可共用同一把 `sk-` Key，但配置段彼此独立。

#### 配置页服务探测 API（v0.3.114+）

桌面 Web `/web` 与插件 side panel 都可测试单个聊天实例、整条默认链和 embedding。插件可直接新建、编辑、删除实例并调整全局 `default_chain`；模块自定义链在插件中只读展示，需进入 PC Web 编辑。探测走一个**无写入**接口，不会保存 `config.toml`，也不会触发运行时热重载；guided init 运行期间仍可调用，不受 `409 init_running` 写端门控影响。真正保存草稿的 `PUT /api/config` 在 init 期间仍被禁止。

```http
POST /api/config/probe-service
Content-Type: application/json

{
  "kind": "llm_chain",
  "config": {
    "llm": {
      "routing_version": 2,
      "default_chain": ["relay-primary", "relay-backup"],
      "instances": {
        "relay-primary": {
          "name": "主中转",
          "provider_type": "openai_compatible",
          "enabled": true,
          "api_key": "sk-...",
          "model": "gpt-5-nano",
          "base_url": "https://primary.example.com/v1"
        },
        "relay-backup": {
          "name": "备用中转",
          "provider_type": "openai_compatible",
          "enabled": true,
          "api_key": "sk-...",
          "model": "gpt-5-nano",
          "base_url": "https://backup.example.com/v1"
        }
      }
    }
  }
}
```

后端先读取当前 `load_config()`，再把请求里的 `config.llm` 按 `PUT /api/config` 的同一套规则合并到内存副本上：

| kind | 行为 | 成功条件 |
|------|------|----------|
| `llm_instance` | 通过请求体 `instance_id` 精确探测一个实例，不走 fallback | 实例已启用、可注册、chat-capable，并返回非空 `content` |
| `llm_chain` | 从 `default_chain[0]` 开始真实执行整条顺序链 | 任一实例成功；响应的 `instance_id` 表明最终由谁处理 |
| `llm` | 旧客户端兼容入口，精确探测全局首实例 | 首实例返回非空 `content` |
| `llm_fallback` | 旧客户端兼容入口，精确探测链中第二项 | 第二实例存在且返回非空 `content` |
| `embedding` | 构建临时 `EmbeddingService`，调用 `EmbeddingService.probe()` 绕过缓存真实取一次向量 | provider 已配置，并返回各维有限、可用 float32 存储且舍入后非全零的向量 |

响应统一为：

```json
{
  "ok": true,
  "kind": "llm_chain",
  "instance_id": "relay-backup",
  "provider": "openai_compatible",
  "model": "gpt-5-nano",
  "message": "LLM chain is available.",
  "error": "",
  "latency_ms": 428
}
```

探测失败也会返回 `200` + `ok=false`，让前端以行内状态显示错误原因；只有请求体 schema 错误等 API 层问题才按常规 4xx 处理。

#### 启用本地 Ollama embedding（v0.3.0+，**v0.3.3 起真实生效**）

> ⚠️ **如果你装的是 v0.3.0~v0.3.2**：`setup-embedding` 当时虽然写了 `[llm.embedding] provider="ollama"`，但 LLM 注册表静默回退到 default provider，embedding 实际仍走 Gemini。
> **升级到 v0.3.3+ 重启 backend** 即可生效，不需要改配置；当前版本可再跑一次 `openbiliclaw setup-embedding`，向导会把 provider / model / base_url 写入独立的 `[llm.embedding]` 段。

不想再多一份 embedding API Key、或要支持离线，可以用 Ollama + bge-m3 跑本地 embedding：

```bash
# 1. 装 Ollama（一次性）
# Mac
# 安装并启动官方 Ollama.app（会创建 ollama 命令行入口）
open https://ollama.com/download/mac
# Windows: 从 https://ollama.com/download 下载安装包
# Linux
curl -fsSL https://ollama.com/install.sh | sh && ollama serve &

# 2. 跑向导自动拉模型 + 写配置
openbiliclaw setup-embedding
```

或手动改 `config.toml`：

```toml
[llm.embedding]
provider = "ollama"
model = "bge-m3"
```

CPU 即可跑（~100-200ms/次），跨 Mac / Win / Linux 一致。

### `[llm.routes.soul]` / `discovery` / `recommendation` / `evaluation`

每个模块默认继承全局 `default_chain`；需要隔离成本、速度、地区或模型能力时，可以改为自己的有序实例链。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `inherit` | bool | `true` | `true` 使用全局链，忽略本段 `chain` |
| `chain` | list[string] | `[]` | `inherit = false` 时使用的实例 ID 顺序；至少一项 |

四个模块在管线里的位置：

| 段 | 用途 | 典型选型 |
|---|---|---|
| `[llm.routes.soul]` | 灵魂画像生成（5 层 Event → Soul），稳定性优先 | 高质量实例，例如 Claude Sonnet / GPT / Gemini Pro |
| `[llm.routes.discovery]` | 关键词生成与来源抽取，调用频次高 | 低成本、低延迟实例 |
| `[llm.routes.recommendation]` | 朋友式解释生成，影响最终用户体感 | 平衡型实例 |
| `[llm.routes.evaluation]` | 池子打分、相关度评估，高频后台调用 | 低成本实例 |

运行时路由（v0.3.75+）：

- `LLMService` 不再用 caller 第一段朴素判断模块，而是内置 caller bucket。例：`soul.*` → soul，`discovery.keyword*`、`discovery.search/explore/trending/related.*`、`yt_search.*`、`sources.xhs.*` → discovery，`recommendation.evaluate_batch`、`discovery.evaluate*`、`eval.*` → evaluation，其他 `recommendation.*` → recommendation。
- `inherit = true` 时调用 `LLMRegistry.complete()`，完整继承全局链。
- `inherit = false` 时调用 `LLMRegistry.complete_chain(route.chain, ...)`，只在该模块链内顺序降级；即使链在运行时全部不可用，也**不会越界回落到全局链**。
- 保存时会阻止不存在、停用、重复或空的自定义链引用。

例：发现/评估优先走低成本中转，画像优先走 Claude：

```toml
[llm.routes.soul]
inherit = false
chain = ["claude-quality", "relay-backup"]

[llm.routes.discovery]
inherit = false
chain = ["relay-cheap", "deepseek"]

[llm.routes.evaluation]
inherit = false
chain = ["relay-cheap", "deepseek"]
```

> 通过 `agent_bootstrap.py` 的命令行写入：
> ```bash
> python3 scripts/agent_bootstrap.py \
>   --module-override soul=claude:claude-sonnet-4-5-20250929 \
>   --module-override discovery=deepseek:deepseek-v4-flash \
>   --module-override evaluation=deepseek:deepseek-v4-flash
> ```

bootstrap 会复用类型和模型都匹配的已有实例；只有模型不同才创建一个完整的派生实例并把模块链指向它。

### 旧配置兼容与迁移

旧的 `default_provider` / `fallback_provider`、`[llm.<provider>]` 和 `[llm.<module>] provider/model` 仍可直接加载和运行。读取旧文件不会自动改盘；`GET /api/config` 会返回等价的实例/调用链投影，用户在新版桌面设置页保存后才写成 v2。迁移规则会保留凭据、Base URL、模型和模块模型覆盖；同类型主备不再因为 Provider 名相同而折叠。旧样例曾为所有远程 Provider 预填默认模型，因此迁移时只投影被路由引用、带真实凭据或可免密运行的端点，不会把只有模板默认值的未启用远程分段变成实例并触发伪缺密钥错误。

首次把一个已有旧格式文件保存成 v2 时，`save_config` 会先在同目录创建逐字节副本
`config.toml.pre-llm-routing.bak`，权限沿用原文件。该备份只创建一次，之后即使再次迁移也绝不覆盖；
新建 v2 文件、只读旧配置、旧格式保存和后续 v2 保存都不会额外生成备份。若备份已经存在，系统把它
视为用户的永久恢复点。

新二进制直接读取旧配置属于向前兼容；旧二进制则不认识 `instances`、`default_chain` 和
`routes`，**不能直接拿 v2 的 `config.toml` 启动**。需要回退程序版本时，先在新版本运行：

```bash
openbiliclaw config-export-legacy
# 默认输出 config.legacy.toml；不会覆盖当前 config.toml
```

导出采用旧格式能表达的确定性子集：保留全局第一项作为主 Provider，再保留后续第一个不同
Provider 类型作为唯一 fallback；每种 Provider 类型只保留一个端点；模块只保留链首的
Provider + model。多个同类型 Base URL / Token、全局第三项及之后、模块 fallback 无法写入旧
schema，命令会逐项告警，不会静默宣称无损。Embedding 的独立配置原样保留。确认告警后应先停止
daemon，保留当前 v2 文件和自动备份，再由操作者显式把导出副本换成旧版本使用的
`config.toml`。导出文件含明文凭据：POSIX 权限会收紧为 `0600`；Windows 上应放在仅当前账户
可访问的目录。完整参数与操作示例见 [CLI 文档](cli.md#openbiliclaw-config-export-legacy)。

**回退到 0.3.180** 时，该版本会拒绝 `[scheduler]` 中的未知字段。
使用 `openbiliclaw config-export-legacy --target-version 0.3.180` 生成独立副本。
旧版会跳过空密钥的 OpenAI 兼容聊天端点。`render_legacy_180_export()` 只在主、备或模块路由选中了该端点且密钥为空时，向副本写入公开占位值 `not-needed`。已有密钥、未选用的端点和源文件保持原样。选中端点必须显式配置 `base_url`。
`load_legacy_export_source(path)` 仅读取已有的主配置，避免把环境变量或
`config.local.toml` 中的临时凭据和目录写入副本。源配置缺失、为空或损坏时拒绝导出。
若主配置开启旧免费开关，或在全局链、独立模块链、Embedding 中使用硅基流动免费模型，
命令会在投影前拒绝导出，避免将付费备选提升为默认模型。未使用的内置免费实例不受影响。
`render_legacy_180_export(projected)` 接受 `project_config_to_legacy` 投影后的配置，
仅写旧版支持的字段。热门、探索刷新周期从分钟换算为整小时，向上取整，最低一小时。
例如 180 分钟仍是 3 小时，61 分钟改为 2 小时。旧版缺少新版的预算与限流、峰时策略、
平台分散、新增平台和对应权重，使用副本前请核对费用、访问控制和环境变量。
灵感搜索仅保留旧版支持的来源及原顺序。如果已开启灵感搜索且所选来源均不受支持，导出会中止，避免旧版自动启用其他服务。
该命令不会新增迁移备份。设置页的 `config.toml.bak` 会随保存更新，不能用作长期恢复点。

旧版扩展仍可写固定 Provider 字段：后端只更新同类型的第一个匹配实例，不会删除、合并或重排其它同类型实例。新版扩展直接读写 v2 `instances` / `default_chain` / `routes`：可维护端点身份和全局链，保存时会完整回传模块路由，因而不会把 PC Web 配置的模块链压回旧格式；模块链本身仍由 PC Web 编辑。

### `[bilibili]`

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `auth_method` | string | `"cookie"` | 认证方式：`cookie` / `qrcode` / `none` |
| `cookie` | string | `""` | 浏览器 Cookie（推荐通过 `auth login` 命令设置） |
| `proxy` | string | `""` | B站 请求专用代理（v0.3.153+）。留空 = 恒直连：客户端忽略环境变量与系统代理（代理出口 IP 常触发 B站 风控，导致已登录仍显示"未登录"）。仅当网络无法直连 B站 时才填，如 `"http://127.0.0.1:7890"` |

### `[sources.<name>]` 发布日期偏好

所有来源（`bilibili` / `xiaohongshu` / `douyin` / `youtube` / `tiktok` / `twitter` / `zhihu` /
`reddit` / `bangumi` / `github` / `linuxdo` / `v2ex` / `weibo` / `instagram` / `web`）都支持以下四个字段，默认
`"all"` = 不按发布日期过滤：

`web` 的四个字段经 TOML 与配置 API 往返，统一作用于旧 Web recipe 与动态网站/Feed 的候选准入；
本轮自定义来源卡片只管理份额和频率，未添加每个动态实例的日期编辑器。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `recommendation_date_preset` | string | `"all"` | 发布日期范围：`all`、`last_7_days`、`last_30_days`、`last_6_months`、`last_1_year` 或 `custom` |
| `recommendation_date_start` | string | `""` | `custom` 的包含式起始自然日，格式为 `YYYY-MM-DD`；留空表示无下界 |
| `recommendation_date_end` | string | `""` | `custom` 的包含式结束自然日，格式为 `YYYY-MM-DD`；留空表示无上界 |
| `recommendation_date_weight` | float | `0.5` | 范围外权重：`1` = 严格过滤；`<1` = 软模式保留候选。「分数乘数 `1 - weight`」仅 B 站池/推荐打分生效 |

修改严格日期范围后，按新范围核对已排队的候选，再计算可领取数、来源名额和可入库数。暂缓的记录仍保留，放宽范围后可再次参与。已完成评分且仍然符合时效的记录可以复用分数。

发布日期范围按用户本地自然日换算为包含式 UTC 边界，所有来源共用同一套 discovery 判定：严格
模式（`weight=1`）在入库 / LLM 评估前丢弃范围外或无法判定发布时间的候选，不消耗评估预算；
软模式（`weight<1`）保留这些候选（缺失时间不再阻止入库），不再按发布日期做硬过滤。`1 - weight`
的分数乘数只作用于 B 站候选池打分与推荐服务阶段（B 站历史语义）；非 B 站来源的日期偏好只做
discovery 层分流，软模式保留候选但不降权。缺失或无法解析发布时间不能用发现时间代替。

YouTube 在配置非 `all` 日期偏好时，会对缺精确发布时间的候选按可解析的 `UC...` channel id
抓取频道公开 Atom feed（RSS，最多覆盖该频道最近约 15 条）补 `published_at`；只写入 feed 的精确
`<published>`，相对 `publishedTimeText` 永远只作为 label，不会伪造成精确时间。feed 未覆盖的旧
视频或无法解析 channel 的候选保持 label-only，严格模式下按无法判定排除。

小红书搜索 / 收藏卡片接口本身不返回发布时间。配置非 `all` 日期偏好时，后端会在下发扩展任务时带
`need_published_at`：扩展从 `user_posted` 响应补 `time`（epoch ms），并对仍缺时间的候选用同源隐藏
iframe 打开笔记页（单任务最多 5 条、并发 2），读取 `__INITIAL_STATE__.note.noteDetailMap[noteId].note.time`
（epoch ms）。默认 `all` 不产生额外请求；卡片没有时间字段时严格模式仍按无法判定排除。

运行时诊断：`GET /api/runtime-status` 的 `publication_date_filter` 按来源透出入队门计数
（`input` / `filtered_by_publication_date` / `inserted` / `last_*`）。当某来源一轮候选被日期
偏好 100% 丢弃时会写 WARNING（同一来源 10 分钟最多一次），避免「生产者 ledger 仍显示成功、
来源已被静默饿死」的盲区。

配置文件、`GET /api/config` 和 `PUT /api/config` 使用同一组字段。保存阶段会拒绝非法 preset、日期
或权重，不会先写入再在运行时悄悄修正；合法保存沿用现有备份、原子写入和 RuntimeContext 热更新事务。
桌面 Web「设置 → 平台源 → Bilibili」提供这些字段的编辑控件；本次切片不在插件 popup 或移动 Web
重复实现编辑表单，它们继续读取后端生效配置并使用共享推荐行为。

### `[bilibili.browser]`

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `executable` | string | `""` | agent-browser 路径（留空使用全局安装） |
| `headed` | bool | `false` | 是否显示浏览器窗口（调试用） |

> 运行时行为：
> 如果 `bilibili.cookie` 留空，CLI 命令和本地 API 服务会自动回退到 `auth login` 保存的 `data/bilibili_cookie.json`。
> 只有在你想显式覆盖本地登录态时，才需要把 cookie 直接写进 `config.toml`。

### `[network]` (v0.3.164+，v0.3.165 路由模式补强，v0.3.166 国内网关豁免)

海外网络路由。也供动态订阅／公开 HTTP Web recipe 使用（逐跳显式代理、DoH 与公共 IP 固定，无 Cookie）；其他既有**海外客户端**：OpenAI / Claude / Gemini / OpenRouter / openai_compatible 的 chat + embedding SDK、YouTube（yt-dlp、scrapetube、InnerTube / 页面 fallback）、X 的服务端 `twitter-cli`、Reddit 的 `rdt-cli` / OpenCLI 命令后端、Bangumi（`api.bgm.tv` 与封面 CDN `lain.bgm.tv` 均为海外 Cloudflare，实测 2026-07-18 国内网络直连超时、走代理正常）、GitHub 内容来源（`api.github.com`）与自动更新、封面图片代理的境外 CDN（`i.ytimg.com` / `ggpht.com`；v0.3.209 起跟随本节策略，此前硬编码 `trust_env=true` 在 `custom` 模式下拿不到代理、国内直连超时致 YouTube 封面全裂）、Codex OAuth 令牌刷新、discovery 灵感搜索的海外后端（Exa `api.exa.ai` / You.com `api.ydc-index.io` / Serply `api.serply.io` 的直连 HTTP 客户端与 mcporter 子进程；v0.3.209 起跟随本节策略，此前硬编码 `trust_env=false` 在 custom 模式下拿不到代理，实测 api.exa.ai 国内直连超时；Bing RSS 属国内可达服务保持恒直连）与可选 `keenable` 后端的 Keenable `api.keenable.ai` 直连 HTTP 客户端（匿名免费端点 `/v1/search/public`，无 API Key、无 mcporter 兜底，同样读取本节策略）。X / Reddit 回落到浏览器扩展任务时，请求由浏览器发出并沿用浏览器自己的网络设置；GitHub 始终由后端 client 发出，不使用浏览器 Cookie 或插件代理；微博的项目自有 `httpx` client 固定 `trust_env=false` 国内直连，也不读取本段。**注意**：`openai_compatible` / `openai` 若指向的是国内网关或本机地址，则按下方「国内网关豁免」强制直连，不受本节代理影响。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `mode` | string | `"system"`（v0.3.175 起；此前为 `"direct"`） | `system` 继承 `HTTP(S)_PROXY` / OS 代理（macOS 还含系统偏好设置里的代理）；`direct` 显式忽略环境 / 系统代理；`custom` 只使用下方 `proxy` |
| `proxy` | string | `""` | `custom` 模式的代理 URL。支持 `http://` / `https://` / `socks5://` / `socks5h://`，如 `"socks5://127.0.0.1:1080"` |

独立图片服务在发布端口前加载本节配置。知乎 `zhimg.com` 等国内 CDN 优先使用本机 DNS 并直连。如果本机地址全部属于 `198.18.0.0/15`，且该域名在 system 或 custom 下可用代理，才通过该代理按下述规则复核域名，图片仍直连。direct 和代理排除项不复核。通过代理下载的普通海外封面先向 Cloudflare 查询 A 与 AAAA，遇传输故障、HTTP 429 或 5xx 时可经同一代理改查 Google Public DNS。两端共用 5 秒预算。非公网或格式异常的回答会导致请求失败。公开 Web、Ego 和 TikTok 专用下载路径不启用此备用服务。

**TikTok / Instagram 海外路由**：TikTok 后端 Web API、登录验证与封面使用上述默认 `system` 策略。curl_cffi 会话显式物化 macOS/环境代理，不依赖 libcurl 自行发现系统设置；显式 `direct` 不继承环境代理，`custom` 不被环境 NO_PROXY 覆盖。Instagram 的采集，以及 TikTok 的本人列表/站内收藏由浏览器发出，沿用浏览器/系统代理；后端的海外网络选项不能替 Chrome 切换出口。Instagram 封面由后端共享图片代理按本节配置请求。没有配置任何系统/环境代理时，`system` 不会凭空创建代理。

> 与 `[bilibili].proxy` 的区别：`[network].proxy` 是「海外出口」，`[bilibili].proxy` 是「B站专用」，两者语义相反、互不影响。
>
> **国内直连隔离**：B站 / 抖音 / 微博 / Ollama / 国内 CDN 图片缓存等所有 `trust_env=False` 客户端**永远不使用**此代理（继承代理曾触发 B站 风控，`df626f3f`）。该隔离由 `tests/test_network_proxy_isolation.py` 与微博 client 测试守卫。
>
> **国内大模型网关豁免（v0.3.166）**：即使 `mode` 为 `system` / `custom`，指向国内网关的 LLM 请求也会被识别并**强制直连**——DeepSeek（`api.deepseek.com`）、商汤 SenseNova（`.cn`）、通义千问（`aliyuncs.com`）、智谱、文心千帆、混元、火山方舟、Kimi、MiniMax、阶跃、百川、硅基流动、无问芯穹、PPIO 等，以及 `localhost` / 内网自建端点（cpa、vLLM 等）。识别覆盖 `.cn` 顶级域、已知厂商的非 `.cn` 域名白名单、loopback / 私有 / link-local IP，由 `openbiliclaw.network.is_domestic_endpoint` 裁决。避免「为连墙外模型开了代理 → 国内模型请求被绕道境外 → 总是超时」。豁免按 endpoint 生效，genuine 墙外网关仍走上面的代理策略。
>
> **默认值为什么是 `system`（v0.3.175）**：本节列出的全是海外服务，`direct` 下国内网络必然超时；而这是开箱默认值，新用户配好令牌、启用来源，然后撞上一句没头没尾的网络错误。`system` 即 `trust_env=True`，读取环境变量 `HTTP(S)_PROXY`，macOS 上还会读系统偏好设置里的代理；**没有配代理时 `system` 与直连完全等价**，所以海外用户无损失。国内直连隔离与国内网关豁免（上面两条）不受影响，改的只是「海外那一侧」的缺省出口。
>
> **第三方 CLI 也遵循同一语义**：`system` 保留环境代理，并将操作系统代理物化成 CLI 能读取的 `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY`；`custom` 将配置地址显式注入这些变量（X 同时用于 `TWITTER_PROXY`）；`direct` 从子进程环境移除代理变量。运行时切换模式会重建 twitter-cli 缓存的 curl 会话。浏览器扩展 fallback 不属于后端 CLI，仍跟随浏览器网络设置。
>
> **只有「从没写过」才吃新默认值**：`_build_network_config` 按 `mode` **键是否存在**判定，不看解析后的值。`config.toml` 里显式写了 `mode = "direct"` 的照旧直连，`OPENBILICLAW_NETWORK_MODE=direct` 同理（env override 注入的是同一张表，也算显式）。因此凡是通过设置页保存过配置的用户，磁盘上已有显式 `mode`，升级后行为一律不变；受益的是全新安装与从未配置过 `[network]` 的老配置。非法值（未知模式、`custom` 但 `proxy` 为空）仍然回退 `direct` 而不是新默认值——用户确实写了东西，不该因为写错就悄悄开始继承环境代理。
>
> 旧配置只有非空 `proxy` 而没有 `mode` 时自动迁移为 `custom`；空旧配置取默认值 `system`。**API 侧同一套判定**：`PUT /api/config` 与 `POST /api/config/probe-service` 收到只带 `proxy`、不带 `mode` 的 payload（旧版 UI、第三方客户端）时，与磁盘上缺 `mode` 键走同一条路——非空 `proxy` 仍是 `custom`，清空 `proxy` 则落到 `system` 而不是 `direct`；显式送了 `mode` 的一律照送的值处理。保存时校验模式、协议与主机，`custom` 缺地址或非法值经 `PUT /api/config` 返回 400、不落盘。桌面 Web 与扩展 popup 都提供模式选择、地址输入和按当前模式真实探测；CLI `config-show` 分别显示模式与地址；移动 Web 无设置页。

### 动态网站来源策略（数据库）

网站、RSS、Atom、JSON Feed 均由聊一聊建立并试跑，确认启用后在三端设置的“自定义来源”
管理名称、推荐比例（1–20）、间隔（5–10080 分钟）、启停与归档。类型从已固化流程推导，
无需用户选择 HTTP 或浏览器。保存某一来源或刷新列表保留其他卡片未保存的字段；
主动关闭/离开设置不保存这些临时编辑。关闭自动调度后，显式“换一批”仍可补充启用来源，
但会尊重失败/限流冷却；配置策略不影响已有浏览器会话引用。

聊天中确认的新网站以 `custom_<uuid>` 注册在应用数据库，不向 `[sources]` 增加任意 TOML 平台键。每个来源独立拥有 `target_share`（1–20，默认 1）、`interval_minutes`（5–10080，默认 30）和启停状态；同一网站可以有多个流程，也可拆成不同来源共享一个适用登录引用。名称、比例、周期与开关可直接修改；入口、目标和账号变化走新试跑/确认。

配置读取策略 `effective_pool_source_shares(config, database=...)` 合并这些实例和内置平台份额；动态来源不聚合到旧 `[sources.web]` 的 `web` 份额，未知 custom ID 也不能通过手写 scheduler keys 预留配额。归档来源从列表与调度中移除，历史内容保留。浏览器凭据由执行宿主的 session profile 保存；注册表只保存不透明引用。新网页通过 Ego Lite 的任务空间执行，不使用下面历史实验的 CDP 设置。Ego profile 内的登录状态由宿主保存；任务空间隔离页面，不等于不同 Cookie profile。

### Ego Lite 执行宿主

Windows Beta 从本机已安装的官方程序启动。安装目录无法自动识别时，可通过
`OPENBILICLAW_EGO_WINDOWS_APP` 和 `OPENBILICLAW_EGO_WINDOWS_CLI` 指定
浏览器与 CLI 的绝对路径。两个路径仍接受同样的 Authenticode 校验。已有
`OPENBILICLAW_EGO_BROWSER/SERVER_NAME/PROFILE` 外部宿主配置用于 macOS。

新网页的 `auto` 和 `ego` 使用官方 Ego Lite；只有实际识别成功的 RSS/Atom/JSON Feed 自动使用 HTTP。更新已有流程时 `auto` 保留该流程执行器，避免悄然迁移。新建不接受 Playwright，已有旧流程仍按原执行器运行。

默认在部署阶段准备托管宿主，无需新增 `config.toml` 开关。macOS 本机源码安装在依赖
安装后、`--skip-start` 返回前自动准备；桌面包在安装后首次启动、CLI `start` / `serve-api`
在实际服务启动时，于后台补齐未完成的环境，不等待聊天且不阻塞 HTTP/UI。
准备会下载并验证官方应用，在**当前 SQLite 数据库所在目录的 `ego-managed`** 下安装、
初始化私有 profile 和 named host，再验证原生连接；使用迁移和配置重读后的实际数据根。
API、桌面和 CLI 服务启动检查在 `ready` 且已安装时跳过，即使宿主已退出也不重下或启动。
源码安装重跑仍调用显式 `sources prepare-ego` 验证握手，必要时启动宿主。同进程失败不循环重试，
下次服务启动会重试；设置页「准备 Ego Lite」或 `openbiliclaw sources prepare-ego` 也可重试。
聊天网页准备仍可补救未完成环境，安装不占用页面观察预算。实际网页任务按需启动已准备
宿主；只读状态查询不下载、不启动应用、不打开首次设置。
自动初始化跳过个人浏览数据导入，不设默认浏览器、不添加 Dock、不启用崩溃报告。
上面的自动下载与引导适用于 macOS。Windows 需要独立安装官方 Beta，Linux 容器没有原生 Ego 宿主。

启动后端时显式提供以下**任一非空环境变量**即退出托管（`managed=false`）。它们仅用于
操作者自行管理的外部宿主；不接受网页或模型指定可执行文件，不会自动安装、初始化或
重启该外部宿主。未配置任一变量时，默认并不是日常浏览器或 PATH 中的其他 Ego：

| 环境变量 | 外部宿主用途 |
| --- | --- |
| `OPENBILICLAW_EGO_BROWSER` | 官方 `ego-browser` 的可执行文件路径；外部模式下未指定此项时从 PATH 查找 |
| `OPENBILICLAW_EGO_SERVER_NAME` | 官方 named host 服务名；未指定时使用官方默认宿主 |
| `OPENBILICLAW_EGO_PROFILE` | 本应用任务空间使用的 Ego profile ID；未指定时为 `Default` |

来源/API 只保存不透明会话引用，私有会话目录保存本应用拥有的任务空间映射；网站凭据
留在所选 Ego profile，不复制到配置或模型。默认托管 profile 与日常浏览数据隔离，
但其中的多个任务空间仍可能共享同一 profile 的登录状态；页面隔离不等于各来源 Cookie 隔离。
网站登录始终由用户在接管页完成。

`installed`、`setup_state` 与 `available` 分别表示应用存在、准备阶段与当前原生连接。
`setup_state=ready,available=false` 可以是已准备宿主暂时退出，下次实际工作再启动。
外部连接 `connection_state=unverified` 则需实际试跑验证，不能从安装成功推断网页可用。
状态 GET 没有这些启动副作用；准备失败不会触发 Playwright 回退，HTTP Feed 仍可用。

### `[sources.browser]`

历史 `web_extract` / 自定义网页实验使用的浏览器配置。与 `bilibili.browser` 独立 —— 后者控制 B 站登录 / 扫码用的 agent-browser CLI。

> 动态网站与旧匿名 Web recipe 都不读取本段。新网页流程使用 Ego Lite 宿主任务空间；
> 旧 `feed / sitemap / listing` recipe 保持匿名 HTTP，不使用 CDP、登录 Cookie 或 JavaScript。
> 小红书和抖音稳定链路也走 Chrome 插件任务，不依赖 `[sources.browser].cdp_url`。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `cdp_url` | string | `""` | 预启动 Chrome 的 CDP 端点，例如 `"http://localhost:9222"`。设置后优先走 Playwright `connect_over_cdp` 复用你手动登录的会话；留空则回退到 agent-browser（无登录态） |
| `headed` | bool | `false` | agent-browser 回退路径是否显示窗口 |

> **仅在显式调用历史 `web_extract` 兼容实验时使用 CDP。** typed Web recipe API 不接受
> `web_extract`，正式 producer 也不会把 CDP 当作失败 fallback。普通 B 站 / 小红书 / 抖音
> 使用路径同样不需要配置这里。
>
> 启动步骤：
> 1. 安装 Playwright：`pip install 'openbiliclaw[browser]'`
> 2. 启一个独立 profile 的 Chrome：
>    ```bash
>    open -na "Google Chrome" --args \
>      --remote-debugging-port=9222 \
>      --user-data-dir="$HOME/.openbiliclaw-chrome"
>    ```
> 3. 在这个 Chrome 里手动登录目标网页源，profile 会记住，后续复用
> 4. 在 `config.toml` 里填 `cdp_url = "http://localhost:9222"`
>
> `127.0.0.1` 与 `localhost` 并非总是等价：macOS 上 Chrome 常只绑定 IPv6 `::1:9222`，而 Python urllib 默认走 IPv4。用 `localhost` 最稳妥（`getaddrinfo` 会同时尝试两边）。

> **关于 `daily_*_budget`：** 多数来源的这些字段是**每 UTC 日、按任务类型的入队次数上限**；微博例外，三个 budget 只计最终经全局去重和 candidate pipeline 实际保留的候选条数。它们都不是启用 / 关闭来源的开关（来源开关是各段的 `enabled`）。显式填 `0` 表示不设每日上限，补池只受平台缺口 / `discovery_limit` / producer 节流控制；字段缺省时使用各来源表格所列默认值，其中小红书搜索为 `20`。对按任务计数的来源，填 `1` 只会把该任务类型限制到每天 1 次——配置加载时对落在 1–4 的可疑值会打印一次 WARN 提示；但等于官方默认值的字段不触发该警告（例如 TikTok 官方默认 `daily_feed_budget=3` / `daily_search_budget=3` 落在 1–4 区间，官方默认不可能是不小心当成了开关），只有手写偏离默认的 1–4 值才提醒。

### `[sources.bilibili]`

Bilibili discovery 的平台级开关。B 站账号登录 / Cookie 获取仍由 `[bilibili.auth]` 和 `[bilibili.browser]` 控制；本段只决定后台候选池是否继续调度 B 站 `search` / `related_chain` / `trending` / `explore` 策略。

> **`min_interval_minutes` 的作用范围（2026-07-26 实测澄清）**：这道闸只拦 **producer loop** 这一条路径——
> `ContinuousRefreshController` 每 `[scheduler].refresh_check_interval_seconds`（默认 60 秒）唤醒一次
> `_loop_<source>_producer`，`_tick_<source>_producer` 先算该来源缺口，再由 producer 的 `_is_due()` 判定是否到点。
> **非 B 站的十一个来源，这是稳态补货的唯一路径**，所以配置真实生效。
>
> **节流地板的判定口径（v0.3.186 起统一）**：抖音 / YouTube / X / 知乎 / Reddit / Linux.do / 微博的共享-cadence producer 使用 `source_producer_runs`，且**只记录真正产出候选的轮次**；XHS、Bangumi、V2EX 与 GitHub 分别使用自己的持久 runtime state / run ledger。这样重启不失效，空跑不烧周期。未接数据库构造的共享-cadence producer（单测 / CLI 一次性调用）自动回落到进程内时间戳。
>
> B 站不同：它有两条路径，而闸门只管其中较少走的那条。
>
> | B 站的触发路径 | 走哪套门控 | 过 `min_interval_minutes` 吗 |
> |---|---|---|
> | 主发现（`search` / `related_chain` / `trending` / `explore`） | `_build_refresh_plan` → `_run_refresh_plan`，由 `[scheduler]` 的 `signal_event_threshold` / `trending_refresh_minutes` / `explore_refresh_minutes` / `discovery_limit` 决定 | **否** |
> | 手动「立即补货」 | `force_refresh` → `_build_source_replenishment_plan` → 同上 | **否** |
> | 初始化回填 `run_init_backfill` | 直接调 `discovery_engine.discover()` | **否** |
> | API 搜索被风控冷却时接管的扩展搜索兜底 | `BilibiliExtensionSearchProducer.produce_if_due()` | **是** |
>
> 换句话说，日常看到的 B 站补货绝大多数不受本字段影响；要调 B 站主发现的节奏请改 `[scheduler]`。
>
> **`trending_refresh_minutes` / `explore_refresh_minutes` 通常只在池子不缺货时才生效（2026-07-27 实测，2026-08-15 补充）**：`_build_refresh_plan` 先看池子是否低于目标——低于时优先返回 `_build_source_replenishment_plan()` 的结果，而那条路径把 B 站四个策略 `search / related_chain / trending / explore` **整组下发、完全不查这两个间隔**。只有池子**不低于**目标时才走到按间隔挑选策略的巡航分支。**例外**：当 B 站已达自身份额、`_build_source_replenishment_plan()` 为空，且 discovery candidate 管线没有 `pending_eval/evaluating` 在途工作时，`_build_refresh_plan` 会回落到按 `trending_refresh_minutes` / `explore_refresh_minutes` 的 B 站周期计划，让健康超份额来源在其它来源不可用或节流时继续补全局库存。真机采样：B 站有缺口时 `last_trending_refresh_at` / `last_explore_refresh_at` 每 ~1.1 分钟（即每个 refresh tick）同步推进一次，而不是配置的 3 分钟。也就是说这两个字段管的是「池子够用时的巡航节奏」，不是「缺货时的补货节奏」——后者由缺口大小、`discovery_limit` 和 B 站客户端自身的风控冷却决定。
> 另有显式绕过：`openbiliclaw discover-xhs --force` 把间隔置 0，Bangumi / 微博的统一
> `openbiliclaw discover --source <source> --force` 会把 `force=True` 交给 producer；它们都只跳过
> cadence，不会绕过平台 cooldown、日预算或 pool gate，常驻流程不会强制执行。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enabled` | bool | `true` | 是否启用 Bilibili discovery。设为 `false` 后，B 站候选池占比会从运行时有效配比中剔除，已保存的 `scheduler.pool_source_shares.bilibili` 数值仍保留，重新开启后继续使用 |
| `min_interval_minutes` | int | `3` | `BilibiliExtensionSearchProducer` 两次入队之间的最小间隔；`0` 表示每个 refresh tick 都允许检查执行。**只作用于「B 站 API 搜索被风控冷却」时接管的扩展搜索兜底路径**，主发现路径（`search` / `related_chain` / `trending` / `explore`）的节奏由 `[scheduler]` 的 `signal_event_threshold` / `trending_refresh_minutes` / `explore_refresh_minutes` / `discovery_limit` 决定 |

### `[sources.xiaohongshu]`

小红书专用配置。内容发现和元数据提取都由浏览器扩展在真实登录态下完成：被动收集、短暂前台渲染的搜索任务和创作者订阅都会通过扩展任务桥回写后端。主后端不主动爬取小红书，也不再依赖 `sidecar_url`。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enabled` | bool | `false` | 是否启用小红书 discovery 和 init bootstrap；默认关闭，`init` 选 Yes、`--yes-xhs` 或插件设置页打开后才会写回 `true`。关闭后 producer 停止产词，`/api/sources/xhs/next-task` 也不会领取此前已排队的自动 search / creator / bootstrap 任务，因此扩展不会继续打开自动发现页面；任务保留为 pending，重新开启后恢复 |
| `incremental_enabled` | bool | `false` | 是否允许小红书参与扩展在线周期回拉（`bootstrap_profile`）。默认关闭；需同时开启 `[scheduler].source_incremental_enabled` 才会生效。开启后插件可能短暂打开前台标签页抓取账号数据 |
| `daily_search_budget` | int | `20` | 每天后端允许入队的 Soul 驱动搜索任务数上限；`0` 表示不设每日上限。默认 20 是保守工程起点，不代表小红书官方阈值 |
| `daily_creator_budget` | int | `0` | 每天订阅创作者抓取任务上限；`0` 表示不设每日上限 |
| `task_interval_seconds` | int | `1200` | 后端领取连续 search / creator 任务的**目标间隔**（默认 20 分钟）；每个任务按稳定的 ±25% 抖动得到实际 15–25 分钟窗口，下一次可领取时间持久化在 SQLite，后端重启、MV3 service worker 重启或多个浏览器 profile 都不能绕过。bootstrap 不受普通间隔限制，但仍受来源开关和平台风控冷却约束 |
| `min_interval_minutes` | int | `20` | `XhsTaskProducer` 两次入队之间的最小间隔；producer 还会在 pending + in-progress 搜索任务达到 5 条时停止 claim / 生成关键词，只补到 5 条，不让积压继续增长。`0` 只关闭 producer 时间闸，不关闭这道积压门 |

> **默认值升级边界：** 上述 `20 / 1200 / 20` 只用于新配置或缺少对应键的配置。已有 `config.toml` 中显式写入的值（包括 `0 / 300 / 3`）继续原样读取，不做静默迁移或强制覆盖。
>
> **安全设计要点：** 后端从不直接调用小红书搜索 / Feed API。所有“主动发现”（关键词搜索、创作者主页浏览）都在用户自己的浏览器中由扩展代理完成；搜索页因隐藏标签不渲染笔记虚拟列表，会短暂切到前台，任务结束后自动关闭并恢复原标签。被动发现则利用用户正常浏览时已经加载的卡片 URL，零额外请求。扩展识别到可见的安全验证、操作频繁或 HTTP 429 后会返回结构化 `rate_limited`；后端按连续风控轮次使用 `1h → 2h → 4h → 8h → 16h → 24h` 持久化冷却（24 小时封顶），同一活动冷却内的重复报告不增加轮次，冷却后完成一条正常 search / creator 任务才重置。冷却期间停止全部任务领取和关键词生产；安全窗口不提供可调短配置。

### `[sources.douyin]`

抖音专用 discovery 配置。初始化画像仍由浏览器扩展执行；本段控制 `openbiliclaw discover --source douyin` / `discover-douyin` 的内容发现。Cookie 不写进 `config.toml`：`cookie_env` 指向的环境变量优先；未设置时，后端读取浏览器扩展通过 `/api/sources/dy/cookie` 同步到 `data/douyin_cookie.json` 的值。设置页（插件 / 桌面 Web）可手动粘贴新 Cookie，但 `GET /api/config` 的 API-only `sources.douyin.cookie` 始终只返回脱敏预览（`reveal_keys=true` 也是兼容 no-op）；`PUT /api/config` 把非空、非掩码的新值路由到 `data/douyin_cookie.json`。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enabled` | bool | `false` | 是否启用抖音 discovery。默认关闭，必须显式 opt-in |
| `incremental_enabled` | bool | `false` | 是否允许抖音参与扩展在线周期回拉（`bootstrap_profile`）。默认关闭；需同时开启 `[scheduler].source_incremental_enabled` 才会生效。开启后插件可能短暂打开前台标签页抓取账号数据 |
| `mode` | string | `"direct"` | 当前仅支持 `direct`，保留字段用于后续 extension/direct 切换 |
| `cookie_env` | string | `"OPENBILICLAW_DOUYIN_COOKIE"` | douyin.com Cookie header 的环境变量覆盖名；为空时使用扩展同步文件 |
| `daily_search_budget` | int | `0` | 每日搜索插件任务预算，限制 `dy_tasks(type="search")` 入队次数；`0` 表示不设每日上限 |
| `daily_hot_budget` | int | `0` | 每日热点插件任务预算，限制 `dy_tasks(type="hot")` 入队次数；`0` 表示不设每日上限，正数时 runtime 抖音缺口较大时会把有效预算临时抬高到 `max(配置值, min(缺口, 60))` |
| `daily_feed_budget` | int | `0` | 每日首页推荐流插件任务预算，限制 `dy_tasks(type="feed")` 入队次数；`0` 表示不设每日上限 |
| `request_interval_seconds` | int | `2` | direct 诊断请求的建议最小间隔；当前默认 discovery 走插件 DOM-first 链路，主要由任务预算和 runtime producer 节流保护 |
| `min_interval_minutes` | int | `3` | `DouyinDiscoveryProducer` 两次执行之间的最小间隔；`0` 表示每个 refresh tick 都允许检查执行。v0.3.186 前写死为 `15` 且不可配置 |

当前 `search` 子来源使用浏览器插件的登录会话，从抖音首页通过 DOM 搜索框输入 / 提交触发页面加载，并以 `dy-plugin-search` 进入 discovery；`hot` 子来源同样从首页点击热榜 / 热点入口和目标热词，并以 `dy-plugin-hot-related` 进入 discovery；`feed` 子来源在首页推荐流滚动触发加载，并以 `dy-plugin-feed` 进入 discovery。插件只被动监听页面自己发出的响应和已渲染 DOM，不主动跳 `/search/...`、`/hot/...` 快捷 URL，也不主动调用 search / related / feed API bridge。插件任务空 / 失败时默认返回 0 条；direct-cookie fallback 仅保留给显式 `allow_direct_fallback=True` 的诊断代码。因 daemon 重启或插件未及时消费而被清理的 `failed/stale_pending` 任务不消耗正数每日预算。runtime 大缺口补池会优先 search / hot，feed 只用于小缺口补零散名额。`msToken` 如果存在会随 Cookie 一起使用，但扩展同步不再硬依赖它。若 Cookie 过期、页面布局变化或插件未在线，命令可能返回 0 条并提示检查登录态。

### `[sources.youtube]`

YouTube discovery 配置。初始化画像由浏览器扩展读取观看历史 / 订阅 / 点赞，也可通过 `import-youtube` 导入 Google Takeout；steady-state discovery 由后端 `YoutubeDiscoveryProducer` 独立调度 `yt_search` / `yt_trending` / `yt_channel` 三个策略。这里的预算是可选每日执行上限；默认 `0` 表示不设每日上限，每轮执行规模由平台缺口和 `scheduler.discovery_limit` 决定，行为与 B 站补池保持一致。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enabled` | bool | `false` | 是否让 YouTube 参与候选池配比和后台 discovery；`init --yes-youtube` 会写回 `true`，`--no-youtube` 或 `OPENBILICLAW_NO_YOUTUBE=1` 会写回 `false` |
| `incremental_enabled` | bool | `false` | 是否允许 YouTube 参与扩展在线周期回拉（`bootstrap_profile`）。默认关闭；需同时开启 `[scheduler].source_incremental_enabled` 才会生效。开启后插件可能短暂打开前台标签页抓取账号数据 |
| `daily_search_budget` | int | `0` | `yt_search` 每天最多生成 / 执行的 YouTube 搜索 query 数；`0` 表示不设每日上限，本轮 query 数由平台缺口 / `discovery_limit` 决定 |
| `daily_trending_budget` | int | `0` | `yt_trending` 每天最多拉取的热门候选数；`0` 表示不设每日上限，本轮拉取规模由平台缺口 / `discovery_limit` 决定 |
| `daily_channel_budget` | int | `0` | `yt_channel` 每天最多选择的订阅频道数；`0` 表示不设每日上限，本轮频道数由平台缺口 / `discovery_limit` 决定 |
| `request_interval_seconds` | int | `2` | 预留的 YouTube 请求间隔配置；当前策略主要由单轮预算和 runtime 补池节奏控制 |
| `min_interval_minutes` | int | `3` | `YoutubeDiscoveryProducer` 两次执行之间的最小间隔；`0` 表示每个 refresh tick 都允许检查执行 |

### `[sources.tiktok]`

TikTok discovery 配置（issue #88）。steady-state discovery 由后端 `TiktokDiscoveryProducer` 独立调度 `tiktok_feed` / `tiktok_tag` / `tiktok_user` 三个策略。后端由 `mode` 选择：默认 `auto` 走 **Web API 后端**（访客身份 + 纯 Python 请求签名 + curl_cffi Chrome TLS 指纹，不登录即可读推荐流 / 创作者 / 话题标签列表），失败回退 yt-dlp 后端；`web` 强制 Web API，`ytdlp` 保持旧行为（yt-dlp 列表 extractor 上游失效时无候选产出但不报错）。关键词搜索对访客身份被上游 gate，因此 `tiktok_search` 策略默认不启用——仅在配置登录 Cookie 且 mode 允许 web 时挂载（登录态抓取违反 TikTok ToS，有账号风险）；统一关键词规划器 claim 的词在搜索挂载时原样喂 `tiktok_search`（tag 退回常驻 tags + LLM 自生成），未挂载时压缩成无空格 hashtag 后喂 `tiktok_tag`。TikTok 在海外，`[network].mode = "direct"` 时国内通常直连超时。完整机制见 [TikTok 来源文档](tiktok.md)。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enabled` | bool | `false` | 是否让 TikTok 参与候选池配比和后台 discovery；默认关闭，只能显式 opt-in |
| `mode` | str | `"auto"` | 后端选择：`auto`（Web API 优先、后端级失败回退 yt-dlp）/ `web`（仅 Web API）/ `ytdlp`（仅 yt-dlp）；非法值在 `PUT /api/config` 保存时拒绝 |
| `cookie_env` | str | `"OPENBILICLAW_TIKTOK_COOKIE"` | 可选登录 Cookie 环境变量（优先于 `data/tiktok_cookie.json`）；不配置时访客身份是完整合法模式，配置后解锁关键词搜索与更高限额，保存前经 passport 会话心跳探针验证 |
| `region` | str | `"JP"` | Web API 请求的地区参数；应匹配你的网络出口地区，被风控 gate（空响应）时首先检查 |
| `tz_name` | str | `"Asia/Tokyo"` | Web API 请求的时区参数，与 `region` 配套 |
| `tags` | list[str] | `[]` | `tiktok_tag` 的常驻标签，省略 `#`。独立生成时常驻标签在本地去重后优先，仅请求剩余数量。统一规划器注入时先取全部已领取的词，余量才放常驻标签。 |
| `creators` | list[str] | `[]` | `tiktok_user` 跟踪的创作者 handle（`@` 前缀可省略）；TikTok 无账号 bootstrap，创作者列表完全由配置维护 |
| `daily_feed_budget` | int | `3` | `tiktok_feed` 每日推荐流拉取上限（1 单位 = 1 次拉取，高曝光面默认压低）；`0` 表示不设每日上限 |
| `daily_search_budget` | int | `3` | `tiktok_search` 每日关键词搜索上限（1 单位 = 1 个关键词）；搜索需登录 Cookie（登录态抓取违反 TikTok ToS，有账号风险），仅在配置 Cookie 且 mode 允许 web 时挂载 |
| `daily_tag_budget` | int | `0` | `tiktok_tag` 每天最多执行的话题标签批次数；`0` 表示不设每日上限 |
| `daily_user_budget` | int | `0` | `tiktok_user` 每天最多抓取的创作者数；`0` 表示不设每日上限 |
| `request_interval_seconds` | int | `2` | 每个 TikTok Web 请求的最小间隔（含 bootstrap/重试），formal/inspiration 通过持久状态共享 |
| `min_interval_minutes` | int | `3` | `TiktokDiscoveryProducer` 两次执行之间的最小间隔；`0` 表示每个 refresh tick 都允许检查执行 |

### `[sources.twitter]`

X (Twitter) discovery 配置。X 是第六个内容源，发现走**服务端 cookie 重放**（对标 `[sources.douyin]` 的 direct 模式），由后端 `XDiscoveryProducer` 调度 `search`（画像驱动关键词）/ `feed`（推荐流 For-You）/ `creator`（账号订阅）三个策略，把推文灌入统一候选池。行为采集（用户在 x.com 上自己的点赞 / 收藏 / 回复）走浏览器扩展 MAIN-world tap，与本段无关。Cookie 不写进 `config.toml`：`cookie_env` 指向的环境变量优先；未设置时，后端读取浏览器扩展通过 `/api/sources/x/cookie` 同步到 `data/x_cookie.json` 的 `auth_token` + `ct0`。设置页（插件 / 桌面 Web）可手动粘贴新 Cookie，但 `GET /api/config` 的 API-only `sources.twitter.cookie` 始终只返回脱敏预览（`reveal_keys=true` 也是兼容 no-op）；`PUT /api/config` 把非空、非掩码的新值路由到 `data/x_cookie.json`，含 `auth_token` + `ct0` 的有效粘贴会同时解除 re-login 健康封锁。X 客户端 `XClient` 封装默认安装自带的 `twitter-cli`，只在 `enabled=true` 且真正 fetch 时 lazy import，`enabled=false` 路径绝不 import；`openbiliclaw[x]` 仍保留为兼容旧脚本的安装别名。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enabled` | bool | `false` | 是否让 X 参与候选池配比和后台 discovery。默认关闭，必须显式 opt-in；`init --yes-x` / 插件设置页 X 源卡 / `--no-x` 会写回对应值。关闭后 `XDiscoveryProducer` 不下发任何任务，`pool_source_shares.twitter` 配额从有效配比中剔除，`twitter-cli` 也不会被 import |
| `mode` | string | `"cookie"` | 当前仅支持 `cookie`（服务端 cookie 重放）；保留字段 |
| `cookie_env` | string | `"OPENBILICLAW_X_COOKIE"` | x.com Cookie（含 `auth_token` + `ct0`）的环境变量覆盖名，优先级高于 `data/x_cookie.json`；为空时使用扩展同步文件 |
| `daily_search_budget` | int | `0` | `search` 策略每日抓取预算；`0` 表示不设每日上限，本轮规模由平台缺口 / `discovery_limit` 决定 |
| `daily_feed_budget` | int | `0` | `feed`（推荐流 For-You）每日拉取预算；`0` 表示不设每日上限。For-You 抓首页 home timeline 最易被注意，建议压低；producer 还会把 For-You 节流到很低的每日频次，并在连续失败后自动暂停 |
| `daily_creator_budget` | int | `0` | `creator`（账号订阅）每日抓取预算；`0` 表示不设每日上限 |
| `request_interval_seconds` | int | `3` | 两次 X 请求之间的最小间隔（抗检测）；TLS 指纹由 `twitter-cli`（`curl_cffi`）负责 |
| `min_interval_minutes` | int | `3` | `XDiscoveryProducer` 两次执行之间的最小间隔；`0` 表示每个 refresh tick 都允许检查执行 |

X 源健康状态（`ok` / `missing_cookie` / `expired_cookie` / `rate_limited` / `blocked`）由 `storage/x_health.py` 持久化，按 401 / 403 / 429 分别退避，连续 For-You 失败会自动暂停 For-You 拉取，状态经 `GET /api/sources/x/status` 暴露到插件 / 桌面 Web 设置页。账号订阅用 `x_creator_subscriptions` 表持久化，经 `GET/POST/DELETE /api/sources/x/creators` 管理。

### `[sources.zhihu]`

知乎 discovery 配置。知乎是浏览器插件登录态源：后端入队 `zhihu_tasks`，插件在已登录 `zhihu.com` 标签页中执行 `search` / `hot` / `feed` / `creator` / `related` 任务并把 `zhihu_*` 候选回写，后端再转换为 `source_platform="zhihu"` 的 `DiscoveredContent` 写入统一待评估候选池。`fetch-zhihu` 的事件 smoke 也复用同一张 `zhihu_tasks` 表，但任务类型是 `bootstrap_events`，命令本身只打印计数、不写 memory；guided init 里选择知乎时会显式收集同一类 `bootstrap_events` 结果，把浏览 / 收藏 / 点赞 / 动态收藏转换为首轮画像信号，并写回 `enabled=true`。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enabled` | bool | `false` | 是否让知乎参与候选池配比和后台 discovery。默认关闭，必须显式 opt-in；关闭后 `ZhihuDiscoveryProducer` 不入队任务，`/api/sources/zhihu/next-task` 也不再领取自动任务，扩展不会因已排队任务打开知乎标签页；`pool_source_shares.zhihu` 配额从有效配比中剔除 |
| `incremental_enabled` | bool | `false` | 是否允许知乎参与扩展在线周期回拉（`bootstrap_events`）。默认关闭；需同时开启 `[scheduler].source_incremental_enabled` 才会生效。开启后插件可能短暂打开前台标签页抓取账号数据 |
| `source_modes` | list[str] | `["search", "hot", "feed", "creator", "related"]` | 后台和 `openbiliclaw discover --source zhihu` 允许调度的知乎 discovery 分支。插件 side panel 与桌面 Web 配置页都提供五个显式勾选项。`search` 使用统一关键词 planner；`hot` 拉热榜；`feed` 拉首页推荐；`creator` 优先用最近任务结果里的作者主页作种子，没有历史种子时使用本轮 search / hot / feed 返回的作者页；`related` 优先用最近知乎候选 URL，没有历史种子时使用本轮已返回内容 URL 作相关扩展种子 |
| `daily_search_budget` | int | `0` | 知乎搜索 discovery 每日任务预算；`0` 表示不设每日上限，本轮关键词数由统一关键词 planner / fallback 画像兴趣和平台缺口决定 |
| `daily_hot_budget` | int | `0` | 知乎热榜 discovery 每日任务预算；`0` 表示不设每日上限 |
| `daily_feed_budget` | int | `0` | 知乎首页推荐 discovery 每日任务预算；`0` 表示不设每日上限 |
| `daily_creator_budget` | int | `0` | 知乎作者 discovery 每日任务预算；`0` 表示不设每日上限 |
| `daily_related_budget` | int | `0` | 知乎相关扩展 discovery 每日任务预算；`0` 表示不设每日上限 |
| `request_interval_seconds` | int | `3` | 后端等待任务时的轮询间隔 / 插件搜索节奏提示；真实平台请求仍发生在用户已登录浏览器内 |
| `min_interval_minutes` | int | `3` | `ZhihuDiscoveryProducer` 两次执行之间的最小间隔；`0` 表示每个 refresh tick 都允许检查执行 |

### `[sources.reddit]`

Reddit 来源配置。Reddit 日常 discovery 默认走随 OpenBiliClaw 安装的 `rdt-cli` 登录态命令后端；已连接浏览器插件会把 `reddit_session` 自动同步到 `~/.config/rdt-cli/credential.json`，插件不可用时才需要手动运行 `rdt login`。Cookie 不写进 `config.toml`：桌面 Web 设置页的 Reddit Cookie 覆盖输入框可手动粘贴（`PUT /api/config` 的 `sources.reddit.cookie` 为 API-only 字段，非 `config.toml` 键），非空新值路由到 rdt-cli credential store，与插件自动同步同一存储；粘贴内容缺少 `reddit_session` 时保存以 400 `missing_reddit_session` 显式拒绝，不静默丢弃。后端会拉取 `search` / `hot` / `subreddit` / `related` 候选后转换为 `source_platform="reddit"` 的 `DiscoveredContent` 并只写入统一待评估候选池；LLM 评估和入正式推荐池由后台 `DiscoveryCandidatePipeline` 统一处理。初始化阶段仍可入队 `reddit_tasks(type="bootstrap_events")`，插件在已登录 `reddit.com` 会话里读取 saved / upvoted / subscribed subreddit 并转换为 `favorite` / `like` / `follow` 画像信号。`extension` 可显式作为浏览器登录态 discovery 后端；默认 `rdt` / `opencli` 命令后端不可用或未登录时也会自动 fallback 到插件任务。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enabled` | bool | `false` | 是否让 Reddit 参与初始化 opt-in、候选池配比和后台 discovery。默认关闭，必须显式 opt-in；关闭后 `RedditDiscoveryProducer` 不入队任务，`pool_source_shares.reddit` 配额从有效配比中剔除 |
| `incremental_enabled` | bool | `false` | 是否允许 Reddit 参与扩展在线周期回拉（`bootstrap_events`）。默认关闭；需同时开启 `[scheduler].source_incremental_enabled` 才会生效。开启后插件可能短暂打开前台标签页抓取账号数据 |
| `backend` | string | `"rdt"` | Reddit 取数后端。`rdt` 使用默认安装的 rdt-cli 登录态命令后端，并优先使用插件同步的 `reddit_session` credential；`rdt login` 仅作为手动 fallback；`extension` 使用 OpenBiliClaw 浏览器插件和当前浏览器登录态，且仍负责 bootstrap 初始化信号；`opencli` / `auto` 为兼容命令路径。命令后端状态不是 `ready` 时，CLI / producer 会自动 fallback 到插件任务 |
| `source_modes` | list[str] | `["search", "hot", "subreddit", "related"]` | 后台和 `openbiliclaw discover --source reddit` 允许调度的 Reddit discovery 分支。`search` 使用统一关键词 planner，关键词池为空时回退画像兴趣；`hot` 默认拉 `r/all`；`subreddit` 优先用最近 Reddit 候选里的 subreddit 作种子；`related` 优先用最近 Reddit 内容 URL 作相关扩展种子 |
| `daily_search_budget` | int | `300` | Reddit 搜索 discovery 每日条目预算 |
| `daily_hot_budget` | int | `300` | Reddit 热门 discovery 每日条目预算 |
| `daily_subreddit_budget` | int | `300` | Reddit subreddit discovery 每日条目预算 |
| `daily_related_budget` | int | `300` | Reddit related discovery 每日条目预算 |
| `request_interval_seconds` | int | `3` | 后端等待任务时的轮询间隔 / 插件任务节奏提示；真实平台请求发生在用户已登录浏览器内 |
| `min_interval_minutes` | int | `3` | `RedditDiscoveryProducer` 两次执行之间的最小间隔；`0` 表示每个 refresh tick 都允许检查执行 |

### `[sources.bangumi]`

Bangumi 使用官方 `https://api.bgm.tv/v0` 只读 API，默认匿名，不需要 Cookie 或浏览器登录态。启用后，`BangumiDiscoveryProducer` 按 `search / ranked / latest` 抓取 Subject，只写入统一待评估池；用户显式填写公开用户名后，guided init 还可以读取该账号的公开收藏作为画像信号。可选配置个人令牌（Personal Access Token）：设置后 init/discovery 经 `GET /v0/me` 自动识别账号并带 `Authorization: Bearer` 读取本人收藏（含私密）。首版不调用任何 Bangumi 站内写接口。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enabled` | bool | `false` | 是否让 Bangumi 参与候选池配比和后台 discovery；默认关闭，关闭时保留配置值但从有效 share 中剔除 |
| `username` | string | `""` | 可选公开 Bangumi 用户名，仅用于公开收藏初始化；匿名 discovery 不需要。保存时裁剪首尾空白，并拒绝路径分隔符、控制字符和超长值 |
| `access_token` | string | `""` | 可选个人令牌，在 https://next.bgm.tv/demo/access-token 自助生成（约 1 年有效）。设置后所有 Bangumi 请求带 Bearer，init/同步经 `/v0/me` 自动识别用户名并可读私密收藏；留空保持匿名公开用户名老路。保存时做结构校验（单行 ASCII、≤512 字符），guided init 提交的令牌先经 `/v0/me` 实测通过才落盘，坏令牌当场拒绝。令牌视同密码：只存 gitignored 的 `config.toml`，日志与设置 GET 响应不回传明文 |
| `subject_types` | list[str] | `["anime", "book", "game"]` | 允许的条目类型：`book / anime / music / game / real`；桌面 Web 与扩展设置页提供全部五类，默认勾选核心三类 |
| `source_modes` | list[str] | `["search", "ranked", "latest"]` | producer 分支；`latest` 的真实语义是官方 `sort=date`，可能包含未播条目 |
| `daily_search_budget` | int | `300` | 每 UTC 日最多抓取的搜索条目数；`0` 表示不设每日上限，本轮仍受平台缺口和 `discovery_limit` 控制 |
| `daily_ranked_budget` | int | `100` | 每 UTC 日最多抓取的排名条目数；`0` 表示不设每日上限 |
| `daily_latest_budget` | int | `100` | 每 UTC 日最多抓取的日期浏览条目数；`0` 表示不设每日上限 |
| `request_interval_seconds` | int | `1` | 同一 client 两次官方 API 请求间的本地最小间隔；`0` 仅适合显式诊断/测试 |
| `min_interval_minutes` | int | `3` | producer 两次执行之间的最小间隔；`--force` 可跳过本次检查，但不能绕过上游 `429` cooldown |
| `bootstrap_limit` | int | `300` | guided init / `fetch-bangumi` 默认公开收藏上限，保存范围 `1..1000` |

用户名不是登录凭据。guided init 的账号解析按三级优先取值：个人令牌 `/v0/me` > 显式/已配置公开用户名 > 浏览器扩展在已登录 bgm.tv 页面自动识别并上报的用户名（`discovery_runtime_state["bangumi_self_info"]`，见 extension 文档）；Bangumi-only guided init 三者至少满足一个，混合初始化全部缺失时只跳过 Bangumi 画像分支并提示“仍可用于 discovery”。init 请求显式发送空 username 时会覆盖并清除旧配置值；只有 username 字段缺失的旧客户端才回退已保存值。令牌存在时以 `/v0/me` 解析出的用户名为准（与显式用户名不一致会 WARNING 并覆盖）；同步期令牌被拒绝（401）时记 WARNING 并降级到匿名公开路径，不静默失败。完整边界见 [Bangumi 来源文档](bangumi.md)。

### `[sources.github]`

GitHub 使用官方 `https://api.github.com` REST API，只把公开 repository 建模为内容。
`search / ranked / latest` 匿名即可运行；显式公开 `username` 可让 guided init / 手动
fetch 读取该账号的公开 starred repositories。PAT 只提高公开 API 限额并通过只读
`GET /user` 形成 verified identity，即使 PAT 具有更高权限，服务端仍固定公开范围并拒绝
`private=true` 行。首版不读取 GitHub 浏览器 Cookie、不做后台账号增量，也不执行 star、
watch、follow 或其它上游写操作。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enabled` | bool | `false` | 是否让 GitHub 参与候选池配比和后台 discovery；关闭时配置值与 credential verdict 保留，但有效 share 中剔除 GitHub |
| `username` | string | `""` | 可选公开用户名，用于 public starred bootstrap；只证明账号存在，不证明所有权 |
| `access_token` | string | `""` | 可选 PAT，write-only；配置 GET 不回显明文。保存 / init 时用只读 `GET /user` 校验，明确空字符串表示清除 |
| `token_env` | string | `"OPENBILICLAW_GITHUB_TOKEN"` | 固定兼容字段。运行时只读取这个专用变量；改成其它名称不会生效，也不会读取 `GITHUB_TOKEN` / `GH_TOKEN` |
| `source_modes` | list[str] | `["search", "ranked", "latest"]` | 正式 producer 分支；`ranked` 是按 stars 的公开搜索，`latest` 以 `created:>=...` 限定近 30 天创建窗口并按最近更新排序，不冒充 GitHub Trending/feed |
| `daily_search_budget` | int | `120` | search 每 UTC 日最终保留条目预算 |
| `daily_ranked_budget` | int | `60` | ranked 每 UTC 日最终保留条目预算 |
| `daily_latest_budget` | int | `60` | latest 每 UTC 日最终保留条目预算 |
| `request_interval_seconds` | int | `6` | API 请求的本地最小间隔；默认对齐匿名 repository search 的 10 次/分钟边界 |
| `min_interval_minutes` | int | `10` | producer 两次到期执行之间的本地最小间隔；显式 force 不绕过持久 rate-limit cooldown |
| `bootstrap_limit` | int | `300` | init / `fetch-github` 最多接纳的公开 starred repositories 数 |
| `bootstrap_max_pages` | int | `10` | public starred 分页硬上限；达到上限而仍有 next link 时结果为 partial，不冒充完整 |

PAT 解析顺序固定为专用环境变量优先、`access_token` 次之。PAT `/user` 与公开
`/users/{username}` 的 numeric user id 冲突时，bootstrap 返回 `identity_mismatch`；公开
discovery 仍保持匿名可用。CLI、正式 producer 与 inspiration 路径共用 public query sanitizer；正式 / inspiration 限流也共用持久来源 cooldown。来源状态只聚合当前 `source_modes`，关闭分支的旧运行不影响当前结论。完整配置、数据与安全边界见 [GitHub 来源文档](github.md)。

### `[sources.linuxdo]`

Linux.do 通过浏览器扩展在真实 `linux.do` task tab 内执行同源只读 JSON `GET`；后端不持有 Linux.do Cookie，也不直连站点。公开 search / hot / feed / creator / related discovery 不要求登录；本人 bookmarks / likes / read history 仅在扩展通过 `/session/current.json` 正面确认账号后读取。`_t` 只转换成登录布尔心跳，Cookie 值和原始响应不会上传。完整契约见 [Linux.do 来源文档](linuxdo.md)。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enabled` | bool | `false` | 是否让 Linux.do 参与候选池配比、后台 discovery 和扩展在线周期 bootstrap；默认关闭，必须显式 opt-in |
| `incremental_enabled` | bool | `false` | 是否允许 Linux.do 参与扩展在线周期回拉（`bootstrap_events`）。默认关闭；需同时开启 `[scheduler].source_incremental_enabled` 才会生效。开启后插件可能短暂打开前台标签页抓取账号数据 |
| `source_modes` | list[str] | `["search", "hot", "feed", "creator", "related"]` | 允许 producer 调度的五种只读分支；`search` claim 统一关键词，`creator` / `related` 使用最近结果或同轮结果作种子 |
| `daily_search_budget` | int | `0` | search 每 UTC 日任务预算；`0` 表示不设日上限，仍受缺口、关键词和任务条数上限约束 |
| `daily_hot_budget` | int | `0` | hot 每 UTC 日任务预算；`0` 表示不设日上限 |
| `daily_feed_budget` | int | `0` | feed 每 UTC 日任务预算；`0` 表示不设日上限 |
| `daily_creator_budget` | int | `0` | creator 每 UTC 日任务预算；`0` 表示不设日上限 |
| `daily_related_budget` | int | `0` | related 每 UTC 日任务预算；`0` 表示不设日上限 |
| `request_interval_seconds` | int | `3` | 同一任务内相邻 Linux.do GET 的最小间隔秒数，保存时裁剪到 `0..30`；同时作为 producer 等待任务结果的轮询节奏提示，不改变单请求超时或分页硬上限 |
| `min_interval_minutes` | int | `3` | `LinuxdoDiscoveryProducer` 两次执行的最小间隔；`0` 允许每个 refresh tick 检查 |
| `bootstrap_limit` | int | `300` | bookmarks / likes / read history 每个 scope 的默认条数上限，保存范围 `1..300`；bootstrap 按每页 20 条估算并自动扩到足够页数（300 条对应 15 页），生产任务最多 15 页；content executor 另保留 50 页绝对防御 cap |

`[scheduler].enabled=false` 只暂停 daemon 自动补池；用户显式运行 `openbiliclaw discover-linuxdo` 或 `openbiliclaw discover --source linuxdo` 时仍会执行。显式命令不会绕过 `[sources.linuxdo].enabled`、`source_modes`、daily budget、`min_interval_minutes`、候选池或扩展在线约束。

#### 配置页来源状态契约

插件 side panel 与桌面 Web `/web` 的平台源配置页统一读取 `GET /api/sources/status`。这个端点是**纯本地读取**：不会访问任何上游平台，也不会运行 `rdt` / `opencli` 命令。页面可见时每 30 秒刷新一次，但请求只到 OpenBiliClaw 本地后端；真实平台请求仅由用户显式初始化、发现、诊断任务或已启用的后台 producer 发起。

桌面 Web 的来源卡片是设置面板 DOM 的结构边界：Linux.do、V2EX 及后续来源必须作为来源列表中的同级节点闭合，不能嵌套或包住来源总览、调度、模型等其它设置面板。否则浏览器会按容错规则重排后续节点，表现为配置页标签仍在但面板内容空白；该结构由 `tests/test_desktop_web_linuxdo_settings.py` 固定检查。
### `[sources.v2ex]`

V2EX 是匿名公开 discovery 源，支持官方匿名 JSON API / Feed，以及可选的 API 2.0 PAT。`search`、`node`、`tab`、`hot`、`latest` 都只把 Topic 写入统一待评估池；Reply 不作为独立候选。PAT 只用于增强 Node / Topic 读取和 `/api/v2/member` live probe，401/403 时自动降级为匿名。扩展任务已接入四个只读 bootstrap scope，`init --yes-v2ex` 或 guided init 来源选择可以等待其结果；浏览器登录态与 PAT 分开显示。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `chat_use_network` | bool | `false` | 设为 `true` 时，聊一聊的 V2EX 搜索和主题阅读遵循 `[network]`，只使用匿名接口。默认仍直连。通过 `load_config`、`save_config` 持久化。 |
| `enabled` | bool | `false` | 是否让 V2EX 参与候选池配比和后台 discovery；默认关闭 |
| `incremental_enabled` | bool | `false` | 是否允许 V2EX 参与扩展在线周期回拉（`bootstrap_profile`）。默认关闭；需同时开启 `[scheduler].source_incremental_enabled` 才会生效。开启后插件可能短暂打开前台标签页抓取账号数据 |
| `username` | string | `""` | 可选公开用户名；用于公开 discovery / bootstrap 的身份候选，不等于登录凭据 |
| `access_token` | string | `""` | 可选 V2EX API 2.0 PAT；设置页只显示是否已配置，保存前用 `/api/v2/member` 做只读校验 |
| `token_env` | string | `"OPENBILICLAW_V2EX_TOKEN"` | PAT 环境变量名，优先级高于 `access_token` |
| `source_modes` | list[str] | `[...]` | `search / node / tab / hot / latest` |
| `tab_modes` | list[str] | `["tech", "creative", "qna"]` | Tab Feed 分支 |
| `node_allowlist` | list[str] | `[]` | 手工指定 Node slug；为空时使用画像兴趣回退 |
| `node_blocklist` | list[str] | `["sandbox"]` | 不抓取的 Node |
| `node_downweight` | list[str] | `["promotions", "jobs", "deals"]` | 提高候选准入阈值到至少 `0.72`，且单批最多保留 2 条；不会像 blocklist 一样完全删除 |
| `daily_*_budget` | int | `120/180/80/40/40` | 五个分支的 UTC 日预算；只按全局去重和共享预筛后真正保留的候选扣费，HTTP 请求与已知重复不扣；`0` 表示不设日上限 |
| `request_interval_seconds` | int | `2` | 同一 client 两次请求之间的间隔 |
| `min_interval_minutes` | int | `5` | producer 两次执行之间的最小间隔；`--force` 仅绕过本地间隔，不绕过远端 cooldown |
| `detail_fetch_limit` | int | `15` | 每轮最多为多少条字段不完整的 Topic 补官方详情；`0` 关闭详情增强 |
| `reply_enrichment_limit` | int | `10` | PAT 可用时每轮最多为多少条 Topic 读取 Reply 第一页并生成确定性摘要；`0` 关闭 |
| `max_topic_chars` | int | `6000` | Topic 主楼进入候选前的最大文本长度 |
| `max_reply_digest_chars` | int | `1200` | Topic 讨论摘要的最大长度；Reply 不独立入池 |
| `max_profile_nodes` | int | `12` | allowlist / 画像 Node 进入单轮 Node 召回的最大数量 |
| `bootstrap_topics_limit` | int | `100` | guided init / bootstrap 每次最多导入的本人主题数 |
| `bootstrap_replies_limit` | int | `300` | guided init / bootstrap 每次最多导入的本人回复数 |
| `bootstrap_favorites_limit` | int | `300` | guided init / bootstrap 每次最多导入的收藏主题数 |
| `bootstrap_max_pages_per_scope` | int | `20` | 扩展任务每个 scope 的最大页面数 |

保存时 `source_modes` / `tab_modes` 必须非空且来自允许集合；Node / Tab slug 会小写、去重并限制字符与条数。所有数值字段在直接配置保存与 `PUT /api/config` 共用同一边界，未知 V2EX 字段和布尔伪装整数都会返回校验错误；读取旧配置时则安全裁剪到边界，避免历史异常值制造无界任务。

完整字段和公开路径见 [V2EX 来源文档](v2ex.md)。

### `[sources.instagram]`

Instagram 上游任务沿用浏览器自己的网络，不受后端 `[network]` 直接控制。推荐封面的后端共享代理则受 `[network]` 的海外路由控制：选择代理时通过同一代理进行上述 DoH 公网解析并固定 IP。direct 使用本机 DNS。该行为不新增配置项，详见 [runtime 封面安全边界](runtime.md#image-proxy-api) 与[隐私说明](../privacy.md)。

Instagram 是默认关闭的实验来源。公开 `topic` / `creator` 与个人 init 都由扩展隔离任务执行；后端不保存或重放 Instagram Cookie。完整安全、授权与终态边界见 [Instagram 来源文档](instagram.md)。

| 键 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `enabled` | bool | `false` | 是否允许 Instagram 参与候选配比、公开任务和显式 guided init |
| `source_modes` | list[str] | `["topic", "creator"]` | 只接受 `topic` / `creator`；不提供登录私有任意 keyword SERP，不执行会写 Recent Searches 的 UI 搜索 |
| `daily_topic_budget` | int | `60` | topic 分支每 UTC 日的 retained candidate 预算；`0` 表示不设日上限 |
| `daily_creator_budget` | int | `30` | creator 分支每 UTC 日的 retained candidate 预算；`0` 表示不设日上限 |
| `request_interval_seconds` | int | `3` | 同一任务内相邻只读请求的节流下限；不能绕过 task 的 absolute deadline |
| `min_interval_minutes` | int | `10` | producer 发现尝试的持久冷却间隔，跨 CLI 进程保留，空跑不反复派发；显式 smoke 仍受扩展 presence、task cap 与限流终态约束 |
| `bootstrap_limit` | int | `300` | liked / saved / following 每 scope 的最大条数，保存范围 `1..300`；达到 cap 不代表历史完整 |

Instagram 首版为 `init-only`，没有 `instagram_incremental_hours` 配置，也不进入周期账号回拉 roster。关闭来源时保存的 pool share 不参与有效配比。

`daily_topic_budget` / `daily_creator_budget` 按最终保留的候选条数计费，不是 HTTP 请求数或任务数。加载配置时，小预算提示也使用候选条数单位；提示不会改写配置，`0` 仍表示不设日上限。

状态语义如下：

| 状态 | 配置页文案 | 含义 |
|------|------------|------|
| `ok` | 接入可用 | 之前的真实任务 / 健康检查已验证（当前仅 X 健康状态机使用）；读取状态页本身不会再验证 |
| `ready` | 凭据已就绪 | 本地凭据结构完整，或浏览器刚同步为已登录；不等于本次刷新访问平台成功 |
| `unverified` | 状态待验证 | 已配置凭据但尚未由实际任务验证，或浏览器登录态从未同步 |
| `missing` / `login_required` | 需要登录 | 本地无凭据，或浏览器最近明确同步为未登录 |
| `partial` | 部分可用 | 本地凭据不完整 |
| `stale` | 需要刷新 | 最近同步的浏览器登录态或 credential 已过期 |
| `error` | 检查失败 | 本地 credential 文件不可读或格式无效 |
| `no_auth` | 无需登录 | 公开来源 |

平台特例：抖音只要本地 Cookie 存在即显示 `unverified`，必须由实际抖音任务确认；小红书 / 知乎优先使用插件上报的 `logged_in + updated_at`，知乎仅在从未收到浏览器心跳时回落最近任务历史；Reddit `backend="rdt"` 只读取本地 credential 文件。Bangumi 不探测登录，状态由本地开关与最近 producer run ledger 计算。Linux.do 的公开发现始终匿名可用，扩展 `_t` 布尔心跳只决定个人 bookmarks / likes / read-history 是否可尝试；V2EX 匿名时为 `no_auth`，配置 PAT 后由 live probe 区分验证结论，不会把 PAT 状态误写成浏览器登录态。GitHub 匿名时同样为 `no_auth`，PAT 的 live probe 只提高凭据验证强度；当前 PAT 的正式 discovery 401 会让 profile / bootstrap 轴显示 unavailable，但指纹不匹配的旧标记在令牌轮换后失效，且任何 PAT 失败都不得把独立匿名 discovery 误报为不可用。`xsec_token` 只是小红书内容 URL 的访问令牌，不会据此判断账号已登录。

### `[sources.web]`

正式通用 Web 来源只跟随显式保存的公开 `feed / sitemap / listing` recipe。`[sources.web]`
只保存全局 kill switch 和 transport/runtime ceiling；入口 URL、exact origin allowlist、间隔、
item/page/detail 预算及 listing selector 属于 `/api/sources` recipe，不写在本段。

| 键 | 类型 | 默认值 | 允许范围 | 说明 |
|----|------|--------|----------|------|
| `enabled` | bool | `true` | — | Web 全局紧急开关；没有 enabled Web recipe 时仍不预留 pool quota |
| `request_timeout_seconds` | int | `15` | `1..60` | 单个资源的全流程 deadline（含 DNS、robots、redirect 与 body 读取）；不是整轮 recipe 的无限等待预算 |
| `max_response_bytes` | int | `2097152` | `65536..5000000` | 普通响应解码后的字节上限；robots 另有更小的内部上限 |
| `max_redirects` | int | `5` | `0..10` | 每个资源的 redirect 上限；每一跳仍须命中 recipe origin 并重新通过 DNS/robots 校验 |
| `lease_seconds` | int | `300` | `30..3600` | recipe 初始 runtime lease；producer 会按有界请求预算续租，过期 worker 不能提交结果 |

`GET /api/config` / `PUT /api/config` 与 TOML loader 使用同一字段和边界。创建 recipe 是实际
opt-in：`enabled=true` 本身不会自动探测任何 URL。公开 HTTP transport 按 `[network].mode`
选择直连、系统或自定义代理，内部显式冻结每跳代理并保持 `trust_env=false`。代理路径通过
有界 DoH 解析并固定公共 IP；`[sources.browser]` 不改变它的出口，任何模式均不继承账号凭据。完整 recipe、
robots fail-closed、socket DNS pin 与状态语义见 [通用 Web 来源文档](web.md)。

### `[scheduler]`

TOML 与显式环境变量覆盖在构造 `SchedulerConfig` 前统一归一为真实布尔值。`enabled`、`pause_on_extension_disconnect`、`profile_consolidation_enabled`、`profile_consolidation_archive_enabled`、`auto_update_enabled`、`auto_update_allow_prerelease` 接受常见 `true/false/1/0`；空字符串或无法识别的值回到各字段默认值，绝不会把字符串 `""` 留到 API 响应后再触发类型校验错误。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enabled` | bool | `true` | daemon 后台调度总开关；插件设置页显示为「停止后台 LLM 请求」。关闭后 runtime 的刷新、补池预计算、账户同步、猜测兴趣、主动推送和八源扩展账号周期回拉都会跳过；手动 CLI / API 请求仍按显式操作执行。若候选池为空，推荐页可能暂时没有内容 |
| `llm_budget_max_calls` | int | `120` | daemon 后台 LLM 请求在 `llm_budget_window_seconds` 内的自设上限。v0.3.236 起是**请求级硬上限**：`LLMConcurrencyGate` 在每次后台请求发出前扣减额度，超限抛 `LLMBudgetExhaustedError`；计数落在共享 SQLite `background_llm_budget` 表，同一数据库上的多个进程（daemon / API / 桌面 worker / CLI）共用一份额度。`ContinuousRefreshController` 另在环路入口查额度以友好暂停自动循环并打 WARNING。认知循环在两个分片之间停下并保留水位。`0` 表示不启用预算。默认值按保护付费 API 额度的工程安全起点设定，正常单用户发现循环通常远低于该值 |
| `llm_budget_window_seconds` | int | `3600` | 后台 LLM 预算窗口长度（秒），最小 `60`；与 `llm_budget_max_calls` 配合形成固定窗口配额 |
| `daily_budget_cny` | float | `0.0` | 每日 LLM 花费上限（元，issue #353）。窗口是**本地日历日**，数据源是 `llm_usage.estimated_cost_cny` 当日累计；`LLMConcurrencyGate.slot()` 在每次调用前检查，`ContinuousRefreshController` 在环路入口暂停。`0` 或负数关闭，且不创建 spend ledger、不产生数据库读。允许 `0..100000`；设置页保存时越界/非有限值直接返回 HTTP 400，不再静默回退 0 |
| `daily_budget_reserve_cny` | float | `0.10` | 每次调用前预留的 worst-case 金额（自动 clamp 到不超过当日上限）。并发请求各自预留，避免同时读到同一份已花金额；实际费用仍以响应后的 `llm_usage` 行为准。`0` 关闭预留 |
| `budget_on_exceed` | string | `"pause"` | 超限行为。`pause`：只拒绝后台自动调用，聊天 / 设置 / 手动命令仍可用；`stop`：交互调用也拒绝；`warn`：全部放行，只记日志与每日一条 `budget_exceeded` 事件。非法值回退 `pause`，API 保存返回 400 |
| `peak_policy` | string | `"off"` | 峰谷策略。`off` 保持旧行为；`defer` 在价格目录标记的高峰窗口暂停后台维护，补货只在池子低于 `peak_refill_floor` 时紧急放行；`prefer` 只暂停维护，补货保持新鲜。窗口来自 `[llm.pricing]` catalog；目录没有窗口的 provider 不会假装有谷时。非法值回退 `off`，API 保存返回 400 |
| `peak_hours` | string | `""` | 手动峰谷窗口覆盖，格式 `"HH:MM-HH:MM,HH:MM-HH:MM"`，按 `peak_timezone_offset_minutes` 解释，**每天生效**（没有工作日维度）；空 = 使用 catalog（catalog 窗口自带工作日）。仅用于目录覆盖不到的 provider；非法值回退空并 WARNING |
| `peak_timezone_offset_minutes` | int | `480` | 手动 `peak_hours` 的时区偏移（北京 +480）；catalog 窗口本身是 UTC，不受此字段影响。范围 `-720..840` |
| `peak_refill_floor` | int | `30` | 可服务池数量 ≥ 该值时高峰暂停补货；低于该值时放行以免断供。`0` = 高峰完全停补货（不推荐） |
| `pause_on_extension_disconnect` | bool | `false` | 开启后，daemon-owned 后台 LLM / embedding 工作只在浏览器插件有 `/api/runtime-stream` 连接、或刚断开仍处于宽限窗口内时运行；离线期间不会自动补新内容 |
| `extension_disconnect_grace_seconds` | int | `90` | 插件最后一个 `runtime-stream` 连接断开后的宽限秒数；小于等于 0 或无法解析时回退到 `90` |
| `discovery_cron` | string | `"0 */8 * * *"` | 兼容旧配置的保留字段；当前 runtime 不消费这个 cron，发现补池由轮询、候选池缺口、行为阈值和下方策略间隔驱动。插件与桌面 Web 设置页均不再暴露该字段，只能通过手改 `config.toml` 保留 |
| `pool_target_count` | int | `300` | 前端真实可换候选目标；允许范围 `1..600`。`count_pool_candidates()`（含预生成 / 分类 / 可打开 / 最近看过过滤 / topic window）达到目标时 refresh（含 `force_refresh`）返回 `pool_at_cap` 不再 discover；后台定时 refresh 采用约 90% 的低水位，略低于目标时不立即跑 discovery，等库存真正低于水位再补货。raw 素材库存由独立 raw ceiling `max(pool_target_count * 2, pool_target_count + 120)` 控制，不再被压成与可换目标相同 |
| `batch_platform_cap` | int | `0` | 经典推荐每 10 张卡片的同平台软上限，取值 `0..10`。`0` 关闭平台分散。`save_config()` 拒绝非整数和越界值。 |
| `account_sync_interval_hours` | int | `6` | 账户侧长期信号同步间隔；运行时会低频拉取 history / favorites / following |
| `source_incremental_enabled` | bool | `false` | 八源扩展账号周期回拉的显式总开关。默认关闭，避免需要前台任务页的平台定期切换标签页并抢走焦点；旧配置未包含该字段时同样按关闭处理。只影响 runtime 自动入队，不影响手动初始化、手动 `fetch-*` 或正常 discovery |
| `source_incremental_hours` | int | `24` | `source_incremental_enabled=true` 后使用的全局周期（小时），范围 `0..168`；`0` 仍会关闭八源周期回拉。它复用浏览器登录态，不是无浏览器后台同步 |
| `xhs_incremental_hours` | int 或 null | `null` | 小红书周期覆盖；缺省 / `null` 继承全局，`0` 只关闭小红书，范围 `0..168` |
| `douyin_incremental_hours` | int 或 null | `0` | 抖音账号周期回拉默认关闭，避免 `bootstrap_profile` 为读取作品 / 收藏 / 点赞 / 关注而主动切到前台并打断浏览；设置 `1..168` 小时可显式开启，`0`、缺省或 API `null` 都恢复默认关闭。手动初始化、`fetch-douyin` 与后台 feed / search / hot discovery 不受影响 |
| `youtube_incremental_hours` | int 或 null | `null` | YouTube 周期覆盖；缺省 / `null` 继承全局，`0` 只关闭 YouTube，范围 `0..168` |
| `zhihu_incremental_hours` | int 或 null | `null` | 知乎周期覆盖；缺省 / `null` 继承全局，`0` 只关闭知乎，范围 `0..168` |
| `reddit_incremental_hours` | int 或 null | `null` | Reddit 周期覆盖；缺省 / `null` 继承全局，`0` 只关闭 Reddit，范围 `0..168` |
| `linuxdo_incremental_hours` | int 或 null | `null` | Linux.do 周期覆盖；缺省 / `null` 继承全局，`0` 只关闭 Linux.do，范围 `0..168` |
| `v2ex_incremental_hours` | int 或 null | `null` | V2EX 周期覆盖；缺省 / `null` 继承全局，`0` 只关闭 V2EX，范围 `0..168` |
| `tiktok_incremental_hours` | int 或 null | `null` | TikTok 周期覆盖；缺省 / `null` 继承全局，`0` 只关闭 TikTok，范围 `0..168` |
| `refresh_check_interval_seconds` | int | `60` | `ContinuousRefreshController` 主循环轮询间隔；小于 `15` 或无法解析时回退默认值 |
| `eval_min_batch_size` | int | `15` | API daemon raw candidate 评估 drain 的最小聚合批量；允许范围 `1..90`，小流量候选会等待凑批以减少 LLM trickle 调用。手动 CLI 是一次性进程，固定立即 drain，不读取该等待策略 |
| `eval_max_wait_seconds` | float | `90.0` | API daemon raw candidate 评估 drain 的最长等待秒数；允许范围 `0..600`，单个候选最多等待该时长后会小批量送评。协调器按剩余等待时间唤醒 |
| `signal_event_threshold` | int | `6` | 累计多少条新行为事件后触发 `search + related_chain` 补池；小于 `1` 时回退默认值 |
| `trending_refresh_minutes` | int | `3` | `trending` 策略的最小刷新间隔（分钟）；小于 `1` 时回退默认值。**v0.3.186 起单位由小时改为分钟**并与各来源 producer 的 `min_interval_minutes` 对齐；旧配置里的 `trending_refresh_hours` 仍会被读取并按 ×60 换算（`3` 小时 → `180` 分钟），保存后写回新键 |
| `explore_refresh_minutes` | int | `3` | `explore` 策略的最小刷新间隔（分钟）；小于 `1` 时回退默认值。**v0.3.186 起单位由小时改为分钟**，旧键 `explore_refresh_hours` 同样按 ×60 换算（`12` 小时 → `720` 分钟）。**它是纯下游消费闸，不驱动关键词生产**：`KeywordPlanner._explore_domains_request()` 只在「一次常规 merged 关键词调用已经在构建中」且 B 站有真实缺口时，才把 `<explore_domains>` 块搭上去，从不为 explore 单独发起 LLM 调用；LLM 调用频率完全由 planner 自己的背压决定（`_due_platforms()` 要求 `keyword_kind="regular"` 的缓存低于 `kw_cache_low` **且**该平台有真实缺口，外加 B 站的 catalyst——池子低于目标或信号事件超阈值，均与 explore 无关）。explore 词以 `keyword_kind="explore"` 独立入库，**不计入**触发生产的那条水位。因此缩短本间隔只会让 `ExploreStrategy` 更频繁地从 explore 缓存 claim 并请求 B 站，不会增加 LLM 调用次数；缓存抽干后该策略自然停摆，由背压模型兜住。统一关键词 planner 复用同一时钟：当该间隔已到或距到期不足一个 `refresh_check_interval_seconds`，且 B 站仍有补货空间时，会把探索 query 生成合并进当轮关键词调用 |
| `discovery_limit` | int | `30` | 单轮 discovery wave 的候选上限；允许范围 `1..60` |
| `delight_queue_limit` | int | `20` | 惊喜推荐队列默认加载数量；允许范围 `1..100`。桌面 Web、移动 Web 和浏览器插件默认调用 `/api/delight/pending-batch` 时共享该值，显式 query `limit` 可临时覆盖 |
| `proactive_push_interval_seconds` | int | `120` | 主动推荐 / probe 推送循环间隔；小于 `30` 时回退默认值 |
| `speculator_idle_interval_minutes` | int | `30` | `ProfileUpdatePipeline` 空闲时检查猜测兴趣生命周期的间隔；小于 `5` 时回退默认值 |
| `profile_consolidation_enabled` | bool | `true` | 是否启用 12 小时画像整理（LLM 合并重复的喜欢 / 讨厌主题，见 soul 模块 `ProfileConsolidator`）。五个 `profile_consolidation_*` 字段都会由 `_render_config_toml` 写回，设置保存后不会回落默认值 |
| `profile_consolidation_interval_hours` | int | `12` | 画像整理的最小间隔（小时）；输入未变化（digest 相同）且 active likes 未超过库存上限时该轮零 LLM 调用 |
| `profile_consolidation_like_target_upper` | int | `512` | active likes 目标上限；超过该值时整理会临时使用 full boundary，并在合并后尝试归档低权重长尾 |
| `profile_consolidation_like_target_soft` | int | `450` | active likes 整理水位；归档开启时会尽量把 active likes 降到该值（实际使用 `min(soft, upper)`） |
| `profile_consolidation_archive_enabled` | bool | `true` | 合并后仍超过上限时，是否把低权重、非用户保护的兴趣移入 `archived_interests` |
| `speculation_interval_minutes` | int | `10` | 猜测兴趣推测的运行间隔（分钟） |
| `speculation_ttl_days` | int | `3` | 猜测兴趣的默认存活天数 |
| `speculation_cooldown_days` | int | `7` | 猜测兴趣被否定后的冷却天数 |
| `speculation_confirmation_threshold` | int | `3` | 需要多少次正向信号确认猜测兴趣 |
| `speculation_max_active` | int | `5` | 最多同时活跃的猜测兴趣数 |
| `speculation_max_primary_interests` | int | `15` | 主要兴趣域的最大数量 |
| `speculation_max_secondary_interests` | int | `60` | 次要兴趣域的最大数量 |
| `avoidance_speculation_interval_minutes` | int | `10` | 不喜欢领域探针生成间隔（分钟），与正向兴趣探针独立 |
| `avoidance_speculation_ttl_days` | int | `3` | 不喜欢领域探针默认存活天数 |
| `avoidance_speculation_cooldown_days` | int | `7` | 不喜欢领域探针被否认或过期后的冷却天数 |
| `avoidance_speculation_confirmation_threshold` | int | `3` | 自动确认不喜欢领域所需显式负向信号数；用户直接确认不受此阈值限制 |
| `avoidance_speculation_max_active` | int | `5` | 最多同时活跃的不喜欢领域探针数，不占 `speculation_max_active` |
| `feedback_batch_threshold` | int | `3` | 累计多少条推荐反馈后重算偏好。旧反馈批线用它做游标批的阈值；开启 `unified_interest_line` 后同一个值改在认知流水线里计数（INTEREST 缓冲里的 FEEDBACK 信号数达到它即立即消费）。**v0.3.18x 修复：此前 `_render_config_toml` 不 emit 这一行**，插件与桌面设置页的「反馈分析积累阈值」是只写不读——任何一次保存都会把用户调过的值静默复位成 3（并因此静默改掉兴趣层节奏）。现已随保存落盘。三面构造点（`api/runtime_context.py`、`cli._build_soul_engine`、OpenClaw bootstrap）也已全部透传，此前只有 API 一面在传 |
| `unified_interest_line` | bool | `true` | 统一兴趣更新线开关（`docs/plans/2026-07-27-unified-interest-line-spec.md`）。`true` 时：① `/api/feedback` 与 `/api/events` 的显式内容反馈只写 durable event 并唤醒 app-owned `EventProcessingScheduler`（`FeedbackBatchScheduler` 为兼容 alias），HTTP 不等待 pipeline/LLM；② `process_feedback_batch_if_needed()` 只领取 `feedback_type ∈ {like,dislike,comment,dismiss}` 且非 import 的行，按稳定 `feedback-event-{row_id}` 用 `checkpointed_enqueue_batch()` 将 buffer+cursor 原子发布到 `pipeline_state.json`，再调用 `tick_if_buffered()`；hypothesis/import 行只推进 cursor，retraction 走 generic 折价；③ v0.3.191 升级先用 pipeline checkpoint 的 owner-v2 cutover fence 跳过旧 direct-owned 尾部，`feedback_state.json` 只作兼容 provenance；④ 已退役写点 `feedback_preference_overwrite` 默认停写，但历史行仍可查询。`false` 保留为恢复旧反馈批线的回退开关 |
| `auto_update_enabled` | bool | `false` | 是否启用后端自动检查并应用新版本；默认关闭，只影响后端源码，不更新浏览器插件 |
| `auto_update_check_interval_hours` | int | `6` | 后端自动更新检查间隔（小时），最小 `1`；TOML 中的 `0` / 负数 / 非整数字符串加载时回退安全默认值 `6`，`PUT /api/config` 与 `save_config()` 对非整数或 `<1` 的值直接拒绝且不落盘；手动检查不受该间隔限制 |
| `auto_update_allow_prerelease` | bool | `false` | 是否允许 `backend-vX.Y.Z-rc/beta/dev` 预发布 tag 被后端自动更新选择；默认忽略 |
| `auto_update_allowed_remotes` | list[str] | OpenBiliClaw GitHub HTTPS / SSH | 允许自动更新快进的 `origin` allowlist；守卫校验 `ls-remote --get-url` 改写后的地址和 `remote get-url --all` 的全部值，任一不可信即拒绝且绝不自动改写 git 配置。规范化支持可选 `.git`、大小写不敏感与 GitHub 官方 `ssh.github.com[:443]` 等价；镜像包装、带凭据或未匹配地址继续以 `untrusted_remote` 拒绝 |

> 运行时护栏：
> 即使 `pool_target_count` 设得较高，单次 refresh 里的 discover wave 也由 `discovery_limit` 控制（默认 `30`，最大 `60`），避免一次性把全部缺口都打满。
> 后台 refresh 还会使用约 90% 的可换池低水位；池子只是轻微低于 `pool_target_count` 时不跑 discovery。B 站完整四策略补货在小缺口阶段优先只给 `search + related_chain` 预算，`trending/explore` 延后到更深缺口。
> `pause_on_extension_disconnect` 只约束后端 daemon 自己发起的后台 LLM / embedding 工作；用户手动点击刷新、CLI 显式命令、配置保存和普通读取接口不因为插件离线而被拦截。`runtime-stream` 连接断开由后端 receive-side detector 记录，浏览器 idle disconnect 后不会让 presence 状态卡住。
>
> 八源账号周期回拉先检查 `source_incremental_enabled` 总开关，再检查每个来源自己的 `sources.<slug>.incremental_enabled`；默认两者都为 `false`，因此不会检查扩展 presence、创建任务或打开标签页。总开关为 `true` 但某来源的 `incremental_enabled=false` 时，该来源会被跳过，其 scheduler-owned pending / stale in-progress 任务也会被取消，避免再开一次标签页。scheduler 新建任务带独立 owner 标记；升级前由持久调度状态明确记录的旧任务也可识别，两者都会在 tick 或插件领取前被标记失败。手动 `incremental=true` 任务不带 scheduler owner，因此不会被误停；已被扩展领取并正在执行的页面无法由后端强制瞬间关闭，但不会再被重领。总开关开启后才检查 presence 并应用全局 / 逐源周期；除抖音外，逐源字段在 TOML 中应省略以继承，`PUT /api/config` 可用 JSON `null` 恢复继承。抖音仍额外默认 `douyin_incremental_hours=0`，只有正整数会加入轮转。

`daily_budget_cny` 按已落库的估算额累计。OpenAI 兼容接口的非流式重试和空响应有明确 token 用量时也会计入，因此可以更早达到当日上限。原有预算预留单位和次数限制不变，内部重试未新增独立准入检查。

### `[scheduler.pool_source_shares]`

候选池按平台族做保底配比，默认 Bilibili 权重为 `5`，GitHub、Instagram、Web 等其余 canonical source 权重均为 `1`。旧配置缺少后续新增的平台 key 时会自动补齐默认 share；关闭的平台保留配置值但从运行时有效配比中剔除，剩余平台重新归一化吃满 `pool_target_count`。默认安装只启用 Bilibili，因此初始有效配比仍只有 Bilibili。

Web 仅在全局开关开启且至少存在一个 enabled recipe 时参与有效份额；它不参与画像初始化。Web typed recipe 由 `/api/sources` 或经写确认的 `create_source` 保存，不进入 `/api/config` payload。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `bilibili` | int | `5` | B 站平台族占比；`search` / `related_chain` / `trending` / `explore` 四个策略统一计入该族 |
| `xiaohongshu` | int | `1` | 小红书平台族占比；`xhs-extension-*` 原始来源统一计入该族 |
| `douyin` | int | `1` | 抖音平台族占比；`dy-plugin-search` / `dy-plugin-hot-related` / `dy-plugin-feed` 等统一计入该族 |
| `youtube` | int | `1` | YouTube 平台族占比；`yt_search` / `yt_trending` / `yt_channel` 统一计入该族 |
| `tiktok` | int | `1` | TikTok 平台族占比；`tiktok_feed` / `tiktok_search` / `tiktok_tag` / `tiktok_user` 统一计入该族 |
| `twitter` | int | `1` | X (Twitter) 平台族占比；`search` / `feed`（For-You）/ `creator`（账号订阅）三个策略统一计入该族 |
| `github` | int | `1` | GitHub 平台族占比；`github-search` / `github-ranked` / `github-latest` 统一计入该族，`gh` alias 在写入前归一化 |
| `zhihu` | int | `1` | 知乎平台族占比；插件 `zhihu-search` / `zhihu-hot` / `zhihu-feed` / `zhihu-creator` / `zhihu-related` 候选统一计入该族 |
| `reddit` | int | `1` | Reddit 平台族占比；插件 / 命令后端 `reddit-search` / `reddit-hot` / `reddit-subreddit` / `reddit-related` 候选统一计入该族 |
| `bangumi` | int | `1` | Bangumi 平台族占比；`bangumi-search` / `bangumi-ranked` / `bangumi-latest` 统一计入该族 |
| `linuxdo` | int | `1` | Linux.do 平台族占比；`linuxdo-search` / `linuxdo-hot` / `linuxdo-feed` / `linuxdo-creator` / `linuxdo-related` 统一计入该族 |
| `v2ex` | int | `1` | V2EX 平台族占比；`v2ex-search` / `v2ex-node` / `v2ex-tab` / `v2ex-hot` / `v2ex-latest` 统一计入该族 |
| `web` | int | `1` | 通用 Web 平台族占比；`web-feed` / `web-sitemap` / `web-listing` 统一计入该族，仅在全局开关和 enabled recipe 同时存在时生效 |
| `weibo` | int | `1` | 微博平台族占比；`weibo-search` / `weibo-hot` / `weibo-creator` 统一计入该族 |
| `instagram` | int | `1` | Instagram 平台族占比；`instagram-topic` / `instagram-creator` 统一计入该族，仅在来源启用时生效 |

运行时会拆分两套 quota：前端可换来源目标用于补货和 `reactivate_under_quota_pool_sources()` 的缺口判断；raw ceiling 来源目标用于 `trim_pool_source_overflow()` / `trim_pool_to_target_count()` 的硬成本边界。小平台低于可换目标时，会优先保护 / 复活它们的候选，但不会超过 raw headroom；任一平台族 raw material 高于 raw ceiling 配额时，才会先压回配额内。B 站低于后台低水位且 `[sources.bilibili].enabled=true` 时，才由 B 站 discovery 补货；小缺口优先 `search + related_chain`，更深缺口再跑 `trending/explore`。抖音、YouTube、X、知乎与 Reddit 分别由既有正式 producer 补 raw candidates；GitHub 低于目标且 `[sources.github].enabled=true` 时，`GitHubDiscoveryProducer` 通过官方 REST API 执行 `search / ranked / latest`，按 canonical 去重与最终保留数扣预算，并遵守持久 cooldown。Bangumi 继续直连官方匿名 API；Linux.do 继续入队同源扩展任务。所有来源都只把 raw candidates 交给共享 evaluator/admission。

`openbiliclaw init` 会按用户选择写回可参与画像初始化的来源开关：知乎、Reddit、Linux.do、V2EX 与微博可通过扩展任务导入个人事件，Bangumi 按其账号解析规则读取收藏，GitHub 则用公开用户名或 verified PAT identity 读取 **公开** starred repositories。没有个人身份时，GitHub 仍可匿名 discovery，但不能单独提供画像信号。微博公开 discovery 不需要登录，但作为唯一画像来源时必须先收到已登录微博扩展 heartbeat。Bilibili 默认启用，也可手动关闭。交互式初始化会按事件量给出候选池比例建议，并动态计入存在有效 enabled recipe 的 Web discovery 来源；插件设置页与桌面 Web 均可编辑开关和比例，并通过 `/api/config/source-share-suggestion` 重新生成建议值。

### `[discovery]`

**统一关键词规划器 / Discover 背压 / 评估输入**（`DiscoveryConfig`）。把"每平台各自定时调 LLM 生成搜索词"换成**缺口拉动的双缓冲背压模型**：一个关键词存储（cache + 历史 + 产出）夹在「生成」与「抓取」之间，生成只在缓存见底且池子有真实缺口时触发（一次合并 LLM 调用覆盖所有缺货平台，带历史去重 + 池子分布避让）。B 站 explore 方向也复用这条关键词存储：到达 `[scheduler].explore_refresh_minutes` 的 refresh plan 窗口且 B 站有补货空间时，planner 会把 `explore_domains` 合并进同一次关键词生成，而不是新增配置项或单独 caller。同一段也承载 discovery evaluator 的可选封面图输入开关。本段**与 `[llm.routes.discovery]` 是两个独立的表**——后者选择 discovery 模块使用的 Provider 实例链，本段是规划器 / 背压 / 评估输入调参。完整设计见 [`docs/plans/2026-06-14-discover-backpressure-refactor-design.md`](../plans/2026-06-14-discover-backpressure-refactor-design.md) §6 参数表。

> ✅ `unified_keyword_planner_enabled` **v0.3.124 起默认 `true`**：搜索词走统一规划器 + 关键词存储，本段其余字段随之生效。设为 `false` 可逐字回退到旧的逐平台搜索词生成路径（旧路径保留、回退无副作用）。

#### 保存与运行时应用状态

`PUT /api/config` 的持久化阶段继续执行候选配置校验、`config.toml.bak` 快照、完整写盘和凭据 patch 语义；只有这些步骤成功才会返回 2xx。受保护的 dialogue execution、dialogue settlement、event owner 或另一轮 runtime rebuild 正忙时，后端不再让 HTTP 请求同步等待最长 25 分钟，而是返回 HTTP 202：`apply_state="queued"`、单调递增的 `apply_revision`、`reloaded=false`。插件与桌面 Web 应把它显示为“已保存、等待后台应用”，不能当作保存失败。

后台队列只合并尚未开始的修订并保留最新值；正在应用的修订完成后会立即追上最新 pending。`GET /api/config/apply-status` 返回 `requested_revision / applied_revision / state / message / error / updated_at`，其中不含配置或秘密。最终成功广播 `config_reloaded`；最新修订失败会恢复最后一次已生效配置并广播 `config_reload_failed`。初始化与配置应用互斥：应用中的 `POST /api/init` 返回 `409 config_applying`，运行中的 init 继续让配置保存返回 `409 init_running`。

#### Web 与插件设置页的「高级功能」

桌面 Web 与浏览器插件 side panel 的设置页都提供独立的「高级功能」Tab：桌面端共 7 个 Tab，插件端共 6 个 Tab；两端固定使用同一套五个 section，字段语义、默认值和保存行为保持一致。

- **候选评分模式**：把后端 canonical 值 `llm / shadow / learned` 映射为 `Agent（默认） / Shadow（校准观察） / Learned（仅相关性，实验性）`。只改变界面标签，不引入 `agent` wire 值；保存仍写 `discovery.eval_scorer`，并明确提示 Learned 只应在人工运行只读质量门禁并确认通过后启用，且切换只影响后续候选。
- **推荐增强**：包含 P1 用户视觉画像、P2 弹幕语义、P3 视频关键帧的开关和预热参数。三者都是排序信号加权，不是过滤；P1/P3 依赖图像 Embedding，P2 只需文本 Embedding。P1 每个极性反馈不足 8 条时安全 no-op。关闭任一开关会保留缓存与参数并回退到原排序，不影响现有主流程；关键帧和弹幕目前仅作用于 B 站。
- **多模态处理**：独立管理「图像 Embedding 能力」和「候选封面参与 LLM 评估」。前者是 P1/P3 的依赖，后者不会改变 P1/P3；Embedding provider、模型、凭据和探测仍在模型 Tab。
- **搜索词生成**：集中管理经典、混合、灵感三档模式及成本提示；option value、顺序和文案与桌面端 / 插件端一致。
- **认知循环预算**：管理觉察事件批量、洞察笔记批量与认知输出 token 上限。

两端保存按钮遵循同一状态机：配置无变化时禁用，有输入或程序化草稿修改时启用，请求进行中再次锁定。成功保存并以服务端配置重新回填后恢复禁用；请求失败会保留脏状态并重新允许保存，因此不会因无操作触发完整配置写入，也不会吞掉可重试的修改。

两端加载时都会显式回填 `eval_scorer`、`visual_profile_enabled`、`keyframe_enabled`、`keyframe_max_frames`、`keyframe_fetch_limit`、`danmaku_enabled`、`danmaku_fetch_limit`、`danmaku_max_chars`，保存时在已有 `discovery` 快照展开之后显式写入，数值范围分别为 `keyframe_max_frames=1..12`、两个 fetch limit 为 `1..200`、`danmaku_max_chars=100..2000`，默认值为 `4 / 50 / 50 / 500`。因此模式与关闭开关都不会因为保存设置而丢失其它高级参数或缓存。

视觉相关能力保持显式 opt-in：`[llm.embedding].multimodal_enabled`、`multimodal_evaluation_enabled`、`visual_profile_enabled`、`keyframe_enabled` 的后端默认值、配置样例和两端初始控件均为 `false`。搜索词生成则默认使用“混合”，即 `inspiration_search_enabled=true`、`inspiration_replace_merged_keywords=false`；已有配置里显式保存的值保持不变。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `unified_keyword_planner_enabled` | bool | `true` | 统一关键词规划器总开关（v0.3.124 起默认 `true`）。`true` = 走 planner + 关键词存储；`false` = 回退旧逐平台搜索词生成。其余字段仅在 `true` 时生效 |
| `kw_cache_high` | int | `30` | 每平台关键词缓存高水位；生成补到这个数。小于 `1` 或无法解析时回退默认值 |
| `kw_cache_low` | int | `10` | 每平台关键词缓存低水位；`pending < low` 且有真实缺口时触发生成。小于 `1` 时回退默认值 |
| `gen_batch` | int | `30` | 单平台单次合并 LLM 调用生成的关键词数。小于 `1` 时回退默认值 |
| `fetch_batch` | int | `5` | 单次原子领取（claim）的关键词数。小于 `1` 时回退默认值 |
| `history_window_size` | int | `150` | 去重窗口大小：最近最多这么多个关键词作为"别再出"喂给 planner。小于 `1` 时回退默认值 |
| `history_window_hours` | int | `48` | 去重窗口时长（小时），与 `history_window_size` 配合滚动过期。小于 `1` 时回退默认值 |
| `claim_lease_minutes` | int | `10` | 领取租约（分钟）：`claimed`/`executing` 超过这个时长未变会被回收成 `pending`，防 loop / 任务崩溃泄漏在途行。小于 `1` 时回退默认值 |
| `planner_poll_seconds` | int | `120` | 关键词规划器轮询间隔（秒）；空闲轮询近似零成本。小于 `1` 时回退默认值 |
| `plan_ttl_hours` | int | `12` | 兜底失效（小时）：即便画像 `profile_kw_digest` 未变，`pending` 关键词超过这个时长也会过期；同画像、同平台需求块、同池子避让提示的 merged keyword 生成结果也按这个 TTL 在进程内复用。小于 `1` 时回退默认值 |
| `keyword_digest_grace_hours` | int | `24` | 画像 digest 变化后，最近且安全的旧 `regular/pending` 关键词可继续领取的宽限时长，合法范围 `0..168`。整理时当前 digest 优先；旧词命中显式 dislike / 平台 avoid、过龄、重复或超过动态高水位都会过期，原 digest 与生成溯源不会改写。`0` 恢复旧版“digest 一变即硬过期”，也是独立回滚开关。GET/PUT 配置 API、热重载、CLI/OpenClaw 构造与 TOML round-trip 均透传该值 |
| `admission_min_score` | float | `0.60` | 普通推荐池、经典首页与预览的最低分。候选的 `score_threshold` 只能抬高入池门槛。仅策略名去除首尾空格并转小写后恰为 `explore` 时使用 `0.58`。平台名、插件来源与 `admission_policy="observed"` 均无特权。支持范围为 `[0.5, 1]`，非法值回退默认值。下界与 evaluator 的 reason 省略契约绑定，禁止低于 0.5 的无 reason 候选入池。 |
| `eval_prefilter_mode` | string | `"shadow"` | discovery evaluator 的 embedding 预过滤模式：`"off"` 不计算相似度；`"shadow"` 只记录 `prefilter-shadow` would-filter 日志但仍送 LLM；`"enforce"` 对 top-256 recall-visible 兴趣与 compact 兴趣域均低相似的非 explore 候选缓存低分并跳过 LLM。余弦值先夹到 `0..1`，单批过滤超过 50% 时 fail-open。非法值会被运行时配置校验拦截；OpenClaw、GET/PUT 配置接口与 daemon 热重载均透传该字段。上线时先用 shadow 观察 would-filter 中是否仍有高于 `admission_min_score` 的候选，再切 enforce |
| `candidate_eval_concurrency` | int | `3` | 候选 LLM 评估的期望 worker 数，合法范围 `1..3`；每个 worker 最多 30 条，因此总 raw 在途上限为 90。超出范围的手工 TOML / API 值按本段既有整型规则回退默认 `3`。有效值为 `min(本值, max(1, llm.concurrency-1))`，为聊天等交互保留一个全局 LLM 槽位；插件与桌面 Web 设置页可修改，CLI `config-show` 自动显示。移动 Web 没有配置面板，不适用。 |
| `inspiration_search_enabled` | bool | `true` | 是否启用 query inspiration 脑暴阶段。默认与 merged keyword planner 并行组成“混合”模式；`KeywordPlanner` 会通过搜索 provider 链获取搜索预览，再让 `discovery.keyword_inspiration` LLM caller 做 Profile Curator / Detail Expander，最终把带 `aspect_id/inspiration_id/expansion_id` 元数据的关键词写入 `discovery_keywords` |
| `inspiration_search_backends` | list[str] | `["local_cache", "platform_sources", "bing_rss", "exa", "you", "serply"]` | query inspiration 搜索后端顺序。可显式加入 `parallel`，通过 `https://search.parallel.ai/mcp` 匿名搜索，无需账户、API Key 或 mcporter；默认链不变。免费端点有速率限制，报错时沿用后续后端回退。也可显式加入 `keenable`，通过 Keenable 匿名免费搜索端点 `POST https://api.keenable.ai/v1/search/public` 检索，无需账户、API Key 或 mcporter；该后端没有 keyed 分支；默认链不变。`local_cache` 会先从本地 `content_cache` 抽取相关标题 / URL / 摘要作为 evidence，本地命中不消耗外部 grounding 预算；证据不足时才 fallback。`platform_sources` 会从用户已启用且当前可同步/可注入 bridge 的平台源里抽样做 inspiration-only grounding（B站 / YouTube / X / Reddit；抖音 direct client；小红书 / 知乎 bridge 可用时），只把标题 / URL / 摘要作为灵感证据，不写候选池；`bing_rss` 是无 key 免费全网搜索兜底（`bing.com/search?format=rss`，会跟随 `www.bing.com` → `cn.bing.com` 的 302 区域跳转，仅供个人本地 grounding，请遵守 Bing RSS 使用条款）；`exa` 优先用 `exa_api_key` 直连 Exa `POST /search`，未填 API Key 才回退 `mcporter call exa.web_search_exa`；`you` 优先用 `you_api_key` 直连 You.com `GET /search`，未填才回退 `mcporter call you.you-search`；`serply` 需要 `serply_api_key`，直连 Serply（[serply.io](https://serply.io)，文档见 [serply.io/docs](https://serply.io/docs)）的 `GET /v1/search`，没有 mcporter 兜底，留空即跳过该后端。某个后端报错 / 限流 / 返回空结果时会继续尝试后面的后端。mcporter 路径仍需要本机安装 Node CLI 并写入 `config/mcporter.json` |
| `exa_api_key` | string | `""` | Exa 直连 API Key（可选）。填写后 `ExaInspirationProvider` 直接调用 `https://api.exa.ai/search`（`x-api-key`），不再依赖 mcporter。留空时回退 mcporter（若已安装）；两者都没有则跳过该后端 |
| `you_api_key` | string | `""` | You.com 直连 API Key（可选）。填写后 `YouInspirationProvider` 直接调用 `https://api.ydc-index.io/search`（`x-api-key`），不再依赖 mcporter。留空时回退 mcporter（若已安装）；两者都没有则跳过该后端 |
| `serply_api_key` | string | `""` | Serply 直连 API Key（可选）。填写后 `SerplyInspirationProvider` 直接调用 `https://api.serply.io/v1/search`（`X-Api-Key`）。留空则跳过该后端（无 mcporter 兜底） |
| `inspiration_replace_merged_keywords` | bool | `false` | 实验性替换模式。仅在 `inspiration_search_enabled=true` 且 inspiration provider 可用时生效：due 平台跳过旧 `discovery.keyword_planner` merged call，只通过 search-backed inspiration flow 产词；当 B 站 explore 到期且有补货空间时，也会用同一轮共享 brainstorm / grounding stage 写入 `keyword_kind="explore"` 的探索词池。开 replace 前应先用 `keyword-inspiration-report` 跑 cohort 门禁，避免无质量数据直接替换 |
| `inspiration_breadth` | str | `"high"` | 探索广度档位（Phase 2 config 收敛，13→4）：`low` / `medium` / `high`。旧的 10 个 `inspiration_*` 细粒度旋钮已删除，其派生成内部常量的有效值由本档位决定（见下表）。**默认 `high`（更宽的素材/轴/关键词产量）**；`medium` 逐项等于旧的 `_DEFAULT_INSPIRATION_*` 默认值，需与收敛前行为逐项对齐时显式设 `medium`。注意 `high` 会把每轮真实 probe 搜索与 LLM 用量放大（daemon 常驻），成本敏感可设 `medium`/`low`。非法档位（非 `low`/`medium`/`high`）→ 配置错误（`ConfigError`），未设置回退 `high` |
| `eval_prefilter_mode` | string | `"shadow"` | discovery evaluator 的 embedding 预过滤模式：`"off"` 不计算相似度；`"shadow"` 只记录 `prefilter-shadow` would-filter 日志但仍送 LLM；`"enforce"` 将低于相似度阈值的非 explore 候选以低分缓存并跳过 LLM。非法值会被运行时配置校验拦截。上线时先用 shadow 观察 would-filter 中是否仍有高于 `admission_min_score` 的候选，再切 enforce |
| `eval_scorer` | string | `"llm"` | 完整候选评估器与校准模式。`"llm"` 默认显示 `Agent（默认）`，保持完整 LLM 与缓存；`"jev"` 显示 `Jev（完整评估，纯文本）`，用原生受控判断替代完整评估，失败不转 LLM，配置见上方 `[discovery.jev_evaluation]`。`"shadow"` 并跑 learned + LLM、仍由 LLM 决定 relevance；`"learned"` 须人工通过 gate 后启用，仅在 LLM 元数据与本批审计完整时覆盖 relevance。后两种校准模式继续调用 LLM、绕过缓存，scorer / 审计失败回退 LLM，不能作为降本开关。三端 UI 保存 canonical enum，不新增 `agent` wire 值；API / CLI / OpenClaw 及 daemon 重建共用配置。切换只影响后续评估，不重算已有推荐。非法值由运行时配置校验拒绝，旧文件加载则规范化为 `"llm"` |
| `multimodal_evaluation_enabled` | bool | `false` | 是否在 discovery batch evaluator 中加入候选封面图。默认关闭；LLM 路径仅当 evaluation 路由支持图像输入且候选有 `cover_url` 时使用，否则退回纯文本。完整 Jev 模式不支持图像，与此开关同开直接报配置错误，不静默忽略 |
| `danmaku_enabled` | bool | `false` | 是否启用**弹幕文本**加成（P2）：B 站候选喂给推荐的语义只有 `title` + `description`，而 description 常是"求三连"之类的无信息文本、`body_text` 在 B 站路径恒为空；弹幕是 B 站独有信号，反映观众实际在讨论什么。抓取走 `comment.bilibili.com/{cid}.xml`（**无需鉴权**，`cid` 直接从已有的 `/x/web-interface/view` 响应读，零额外请求），清洗后嵌入为独立排序信号。**纯文本信号，无需多模态嵌入模型**（与 P1/P3 不同）；仅对 B 站视频有效。默认关闭时加成恒 0，排序逐字节一致 |
| `danmaku_fetch_limit` | int | `50` | 每轮预热处理的视频数上限。合法范围 `1..200` |
| `danmaku_max_chars` | int | `500` | 弹幕摘要字数上限。合法范围 `100..2000`；摘要以完整配置长度走稳定 document-embedding/cache 路径，不会静默截成固定 200 字前缀 |
| `keyframe_enabled` | bool | `false` | 是否启用**视频关键帧**加成（P3）：封面是 UP 主手选的营销图、常常标题党，不代表视频内容；B 站已为每个视频预生成关键帧雪碧图（进度条悬停预览），一次请求即可取到，**无需下载视频、无需 ffmpeg**。关键帧与共享视觉画像共用质心；因此即使只开 `keyframe_enabled`，也会在多模态 embedding 可用时构建质心，但 P1 封面 bonus 仍只由 `visual_profile_enabled` 控制。帧向量取 max-pool。需同时开 `[llm.embedding].multimodal_enabled` + 多模态嵌入模型；仅对 B 站视频有效（实测 30/30 覆盖率，时长 45s–5106s）。默认关闭时加成恒 0，排序与旧版逐字节一致 |
| `keyframe_max_frames` | int | `4` | 每个视频采样的关键帧数。合法范围 `1..12`，超范围回退默认值。相邻关键帧高度冗余，4 帧已能覆盖正片（采样跨全部雪碧图均匀分布并跳过片头片尾） |
| `keyframe_fetch_limit` | int | `50` | 每轮预热处理的视频数上限。合法范围 `1..200` |
| `visual_profile_enabled` | bool | `false` | 是否启用**用户视觉画像**加成（P1）：把点赞/踩过的推荐封面聚成 k 个均值质心，候选封面↔质心同模态余弦经 **margin 评分**映射为**有符号**加成（能分清 like/dislike 的区域 boost/suppress，分不清的 contested 区弃权；聚类前 cross-clean 标签噪声、聚类后 contested 检测），在 `serve()` 排序上与封面↔文本锚点加成并行叠加。质心构建调度与 P1 bonus 开关分离：`visual_profile_enabled` 关闭时仍可为已开启的 P3 构建共享质心。**冷启动门控**：per-polarity 不足 8 个封面时不建质心（排序不变）。质心和反馈更新时间绑定当前 embedding fingerprint / 维度；切换模型会重建。需同时开 `[llm.embedding].multimodal_enabled` + 多模态嵌入模型；与 `multimodal_evaluation_enabled` 互相独立。默认关闭/无反馈数据时加成恒 0，排序与旧版逐字节一致 |
| `multimodal_batch_size` | int | `8` | 图文评估 batch 上限。合法范围 `1..12`，超范围回退默认值；纯文本评估仍使用调用方原 batch size |
| `multimodal_image_max_px` | int | `384` | 送入评估器前封面图压缩后的最大边。合法范围 `128..768`，超范围回退默认值 |
| `multimodal_image_quality` | int | `72` | JPEG 压缩质量。合法范围 `40..90`，超范围回退默认值 |
| `multimodal_image_timeout_seconds` | int | `6` | 单张封面抓取与压缩超时秒数。合法范围 `1..20`，超范围回退默认值 |

视觉 / 弹幕预热的四个数量字段（`keyframe_max_frames`、`keyframe_fetch_limit`、
`danmaku_fetch_limit`、`danmaku_max_chars`）由配置文件和 `PUT /api/config` 使用同一组范围
校验，并在 load → save → load 后保持原值。预热只查询当前 fresh、可服务的候选池；网络、HTTP、
解析或 embedding 的瞬时失败不写完成状态，确认无数据或成功产生向量后才会推进状态。关键帧状态还
绑定采样算法签名；视觉质心、关键帧和弹幕 embedding 绑定 provider / model / dimension fingerprint，
因此换模型或维度会重建 / 重嵌入，不会把旧向量与新向量比较。

默认 `[llm].concurrency=4`、`[discovery].candidate_eval_concurrency=3`，因此有效候选 worker 为 3，并为对话等交互保留一个总槽。高吞吐本地 profile 还可配合 `[scheduler].pool_target_count=600`、`[scheduler].discovery_limit=60`；显式旧值 `[llm].concurrency=3` 会保留为 3，此时后台与有效候选 worker 为 2。该 profile 不改变任何平台 `request_interval_seconds` / `min_interval_minutes`、daily budget、来源 share、raw ceiling 公式或 `admission_min_score`。

> **没有 `fetch_floor` 字段**：抓取最小间隔复用各平台已有的 `min_interval`（小红书 1h / 抖音 30m / YouTube·X 60m / B 站按风控），不在本段重复定义。
>
> **封面图评估能力边界**：当前通过 OpenAI-compatible `image_url` 消息格式发送压缩后的 `data:image/jpeg;base64,...`。`LLMService.supports_image_input()` 只会在当前 evaluation provider / model 明确看起来支持图像时开启；否则开关保持配置值，但运行时按文本 + 标题 / 描述 / 正文 / 标签 / 互动指标评估。
>
> **环境变量覆盖**：本段字段名都是多词键（如 `kw_cache_high`），与 `[scheduler]` 多词字段一样，**不被** 通用 `OPENBILICLAW_SECTION_KEY` 覆盖机制支持——`OPENBILICLAW_DISCOVERY_GEN_BATCH` 会被按 `_` 拆成 `discovery.gen.batch` 而落不到字段上（静默保持默认，不报错）。需要覆盖请直接改 `config.toml`。
>
> 两个例外：① 父进程写给子进程的图片服务接线变量（`OPENBILICLAW_IMAGE_SERVICE_HOST` / `_PORT` / `_PORT_FILE` / `_URL`）整组跳过覆盖扫描——它们不是用户配置，按 `_` 拆开会凭空造出一个 `[image]` 表；② 任何环境变量名与磁盘上的标量字段撞车时（例如已有 `[fabric] service = "x"` 又设 `OPENBILICLAW_FABRIC_SERVICE_PORT`），该覆盖被忽略、保留磁盘值——旧实现会在这里抛 `TypeError`，让同一进程之后**每一次** `load_config()` 都失败。
>
> 非法 / 缺失 / 超范围的数值字段都会回退到上表默认值（与 `[scheduler]` 数值字段同一套 `_normalize_scheduler_int` 规范化）；`discovery` 写成非表（标量）时整段回退默认。

#### `inspiration_breadth` 档位派生表（Phase 2）

`inspiration_breadth` 一个键派生出下列 9 个内部常量（Task 4 删掉的 10 个旧旋钮里，`inspiration_max_expansions_per_seed` 因 Phase-1 死代码清扫后已无消费者，直接删除、不入派生表）。**发布默认档位为 `high`**；`medium` 列逐项等于旧 `_DEFAULT_INSPIRATION_*` 默认值（表驱动断言强制），需与收敛前行为逐项对齐时显式设 `medium`。注意 planner 内部另有 `selected_interests ≤ 4` 的调用预算 cap，`interest_sample_size` 派生 6 / 8 后有效值仍是 4。

| 内部常量（原 key） | low | medium（=旧默认） | high |
|---|---|---|---|
| `aspect_window_size` | 16 | **32** | 48 |
| `interest_sample_size` | 3 | **6** | 8 |
| `max_probe_searches_per_stage` | 6 | **12** | 20 |
| `platforms_per_probe` | 1 | **2** | 3 |
| `riskcontrolled_probe_budget` | 2 | **4** | 8 |
| `search_pages_per_probe` | 1 | **1** | 2 |
| `search_results_per_query` | 3 | **5** | 8 |
| `max_seeds_per_aspect` | 2 | **3** | 5 |
| `max_keywords_per_platform` | 8 | **12** | 16 |

> **已移除的 10 个键（无兼容 shim，写了也会被忽略）**：`inspiration_aspect_window_size`、`inspiration_interest_sample_size`、`inspiration_max_probe_searches_per_stage`、`inspiration_platforms_per_probe`、`inspiration_riskcontrolled_probe_budget`、`inspiration_search_pages_per_probe`、`inspiration_search_results_per_query`、`inspiration_max_seeds_per_aspect`、`inspiration_max_expansions_per_seed`、`inspiration_max_keywords_per_platform`。`load_config_with_diagnostics()` 会在构建 discovery 段之前扫描 raw `[discovery]`，命中任一移除键就往 `diagnostics.issues` 追加一条"`inspiration_xxx` 已移除，值被忽略，请改用 `inspiration_breadth`"提示（CLI 的"配置提示"面板自然渲染），**不 fail-fast**——值被忽略、其余配置照常加载。
>
> 另有 1 个因功能收敛而移除的键：`keenable_api_key`。Keenable grounding 只使用匿名免费端点，不再有 API Key 模式；旧配置里残留该键时同样会追加一条「已移除、值被忽略」提示。

#### `keyword_generation_mode`（搜索词生成模式，UI/API 派生便利层）

配置页（**桌面 Web `/web` 与插件 popup 设置区**）把 `inspiration_search_enabled` / `inspiration_replace_merged_keywords` 两个布尔收成**单一「搜索词生成模式」下拉**（经典 / 混合 / 灵感）。这**不是** `DiscoveryConfig` 新字段——`config.toml` 仍只存这两个布尔（单一真相源）；`keyword_generation_mode` 只是 API 层的派生便利：`DiscoveryConfigOut` 读出它、`PUT /api/config` 把它翻译回两布尔，两端 UI 只见一个下拉。

新配置及缺少该字段的 UI/API 回退默认选择 **混合 / `hybrid`**；已有配置若显式保存为经典或灵感则继续尊重原值，不做迁移覆盖。

三档 ↔ 两布尔映射：

| 模式（下拉标签 / option value） | `inspiration_search_enabled` | `inspiration_replace_merged_keywords` | 语义 |
|---|---|---|---|
| 经典 / `legacy` | `false` | `false` | 只用合并关键词生成器 |
| 混合 / `hybrid` | `true` | `false` | 经典 + 叠加 search-backed 灵感轴链路（同时跑两套，**混合最贵**） |
| 灵感 / `inspiration` | `true` | `true` | 完全用灵感轴链路替代经典 |

- **读容忍**：`_derive_keyword_generation_mode(enabled, replace)` 在 `enabled=false` 时一律返回 `legacy`（无论 `replace` 取何值），避免过时的 `replace` 残留干扰显示。
- **写规范化（canonical）**：`PUT /api/config` 收到 `discovery.keyword_generation_mode` 时，每档都**显式写两个布尔**（legacy→`{false,false}`、hybrid→`{true,false}`、inspiration→`{true,true}`），不留 `replace` 残留旧值；`keyword_generation_mode` 本身**从不写入 `config.toml`**（config load 忽略未知 discovery 键，handler 也从不 setattr 它）。
- **非法值 → 422**：`ConfigUpdateIn.discovery` 是裸 dict，Pydantic 不校验嵌套 Literal，故 handler 手动校验，非 `legacy`/`hybrid`/`inspiration` 抛 `HTTPException(422)`。
- **mode 赢冲突**：同一 discovery 更新里若 mode 与显式 `inspiration_*` 布尔同时出现，**mode 赢**——mode 应用块在 discovery 段最后执行，且两个原始布尔本就不在该 handler 的显式白名单里。

### `[saved_sync]`

跨平台原生保存的同步配置契约（`SavedSyncConfig`）。默认值、TOML、配置 API、`config-show` 及桌面 / 移动 Web / 插件设置控件均已接入；平台中立保存 API 会在每次本地保存请求中读取当前热重载值。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `auto_sync_enabled` | bool | `false` | 是否允许把本地收藏自动同步到外部平台。默认关闭，只有用户明确开启后才为后续同步服务提供启用信号；本字段本身不执行同步 |

`GET /api/config` 返回 `saved_sync.auto_sync_enabled`；`PUT /api/config` 接受同形状的部分更新并保存到 `[saved_sync]`。输入采用 presence-aware 严格布尔校验：省略 `saved_sync` 仍是合法的部分更新；显式传 `saved_sync: null`、`auto_sync_enabled: null`、字符串 `"true"` 或数字 `1` 都返回 422。CLI `openbiliclaw config-show` 会显示解析后的「收藏自动同步」状态。

`false` 时 `POST /api/saved/{list_kind}` 只完成本地保存并返回 `pending`；`true` 时同一路径创建由 runtime registry 跟踪的后台平台任务，但仍立即返回本地成功，不等待 B 站网络。显式 `POST /api/saved/{list_kind}/sync` 是本批账号写入授权，始终无视该开关。旧 `/api/watch-later`、`/api/favorites` 不消费该开关。

### `[storage]`

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `db_path` | string | `"data/openbiliclaw.db"` | SQLite 数据库路径 |

### `[soul]`（态势门控与 task-scoped cognition rollout）

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `preference_prompt_view` | string | `"legacy"` | Preference prompt 的独立输入视图，只允许 `legacy` / `compact-v1`。2026-08-06 SenseTime task gate 未放行 Preference compact，因此默认保留逐字节回滚路径 |
| `awareness_prompt_view` | string | `"compact-v1"` | 仅控制 `AwarenessAnalyzer.analyze_with_confusions()` / `soul.awareness_confusions` 的输入视图，只允许 `legacy` / `compact-v1`。2026-08-06 SenseTime token + quality gate 只放行了该 caller，因此默认启用；普通 `analyze()` / `soul.awareness` 固定为 `legacy`，不继承这个值 |
| `insight_prompt_view` | string | `"legacy"` | Insight prompt 的独立输入视图，只允许 `legacy` / `compact-v1`。Insight 尚无预声明 token 阈值且本轮未获放行，默认保留 `legacy` |
| `posture_gate_mode` | string | `"shadow"` | 深层写入一致性门控（认知画像流水线 Phase 3）。`shadow`=判定异步旁路、**零延迟不阻塞原写入**，判定只落台账（`shadow_accept`/`shadow_downgrade`/`shadow_reject`，LLM 异常记 `shadow_error`）；`enforce`=写入前同步判定，reject/downgrade 拦截深层写入（downgrade 转为待验证假设），异常/解析失败保守 downgrade；`off`=完全旁路、与未接门控前逐字节一致。门控作用面仅三处：对话 goal/value/state 深层候选、管线 VALUES/CORE 层、soul 整份重建（interest 快线与 ROLE 层永不过门控） |
| `posture_gate_force_enforce` | bool | `false` | 逃生门。切到 `enforce` 需满足 save-time 三条件（最早有效 shadow 判定距今 ≥14 天 **且** 近 14 天有效判定 ≥10 条 **且** 近 7 天 ≥1 条），否则保存被 blocking 拒绝。置 `true` 无条件放行——**有风险**：门控尚未校准即启用可能误拦或误放深层写入 |
| `topic_lifecycle_serialization` | string | `"off"` | 画像归档过滤开关。默认 `off` 保留原有画像和兴趣顺序。设为 `on` 时，画像摘要、核心记忆的兴趣摘要、关键词缓存标识、规划器与分站备用词、发现预筛、补充兴趣、实时文案与封面、弹幕的兴趣匹配一起排除归档主题及子兴趣。`create_app` 和 CLI 的 `discover`、`recommend` 入口各自读取当前配置。其它值按 `off` 处理。 |
| `awareness_event_batch_size` | int | `300` | 单次觉察请求允许的新增有效行为数上限（issue #169）。过滤界面操作后尽量均分，首批另有少量已处理上下文。默认面向 256k+ 上下文，长记录仍可能使输入超过 100k token。80–100k 上下文可先用 80–150，按实际请求长度和输出预留调整。范围 `10..900` |
| `insight_note_batch_size` | int | `150` | 认知循环洞察每轮 LLM 调用最多携带的新觉察 note 数。默认按 256k+ 上下文模型设计；小上下文模型可调小。范围 `10..450` |
| `cognition_max_tokens` | int | `32768` | 认知循环觉察/洞察 LLM 调用的输出 token 上限。默认匹配 256k+ 模型的 dense batch；小上下文模型或严格输出限制的 provider 可调小（如 8192）。范围 `1024..128000` |
| `reply_style` | string | `""` | 自定义 AI 回复语气（issue #255，自由文本，上限 200 字符，超出为 blocking 校验错误）。解析时折叠所有空白为单行；为空时对话回复、推荐文案（单条+批量）、画像文本四类 prompt 输出逐字节不变，非空时在 `_render_tone_profile` 语气块末尾追加一行 `- 回复风格: <文本>`。经 `LLMService.reply_style` / `SoulEngine._reply_style` / `ProfileBuilder.reply_style` / `RecommendationEngine._reply_style` 透传，CLI、`serve-api` 热重载（经 `PUT /api/config` 触发；直接编辑 config.toml 文件需重启后端）与 OpenClaw bootstrap 三处构造点均已接线 |
| 会话聊天风格（非 TOML 配置） | metadata | `natural` | 聊天页面六种表达预设保存在会话 metadata.persona，保存无需重载。natural 延续现有全局语气；显式其他预设仅在 Agent chat 中优先于旧 reply_style/dialogue_tone_prompt 冲突的表达规则，当前用户要求与工具权限始终优先；推荐文案、画像、CLI/legacy 不受此选择影响 |
| `dialogue_tone_prompt` | string | `""` | 对话语气块整体替换（issue #255，自由文本，允许多行，上限 1000 字符，超出为 blocking 校验错误）。仅作用于 `build_socratic_dialogue_prompt`：非空（strip 后）时用原文替换 `_render_tone_profile` 语气块整段（此时 `reply_style` 对对话的追加行一并被替换掉），system prompt 的身份、行为说明、能力边界与 core memory 引导段落逐字节不变；推荐文案与画像 prompt 不接受此参数，行为零变化。为空时对话 prompt 逐字节不变。渲染经 `_toml_multiline_string()` 转义换行，round-trip 逐字节还原。经 `LLMService.dialogue_tone_prompt` / `SoulEngine._dialogue_tone_prompt` 透传，CLI、`serve-api` 热重载（同 reply_style，经 `PUT /api/config` 触发）与 OpenClaw bootstrap 均已接线 |

三个 prompt view 从 TOML、`GET/PUT /api/config`、CLI runtime、API 热重载与 OpenClaw
bootstrap 一路独立透传到 `SoulEngine`；其中 Awareness 值只进入 with-confusions seam，普通
Awareness seam 固定为 `legacy`。未发布的聚合字段
`soul.cognition_prompt_view` 已删除且不作为兼容别名读取，避免一次配置误把三个任务全部
切到 compact；replay 仍显式渲染 A/B 双臂，不读取这些生产默认值。

### `[soul.preference]`

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `satisfaction_filter_enabled` | bool | `true` | v0.3.x 事件满意度信号：默认开启。偏好分析会在构 prompt 前忽略 `quick_exit` 等被动 negative 事件，保留 positive / neutral / unknown 上下文；`feedback_type=dislike` 或 `reaction=thumbs_down` 的显式负反馈会继续进入分析器，只能作为 `disliked_topics` / 避让证据，不能提取为正向 `interests` |

### `[agent]`（聊一聊 agent loop 预算）

「聊一聊」多跳 agent loop 的步数与回填预算（`src/openbiliclaw/agent/loop.py`，M1 起生效）。

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `loop_max_steps` | int | `64` | 每轮对话「思考 → 调工具 → 再思考」的最大跳数（范围 `1..256`，越界回退默认值）。超限后 loop 发出 `step_limit_reached` 事件，并以无工具的收尾调用让模型汇报进展与建议 |
| `tool_result_max_chars` | int | `4000` | 单次工具结果回填进 prompt 的字符上限（范围 `200..100000`），上限包含外层截断标记。`read_memory` 会先按该值调整分页或拒绝超限的精确读取。网页搜索与阅读、研究工具的结果上限取本轮限制与 3,500 字符中较小的值。外层截断后的文本同时出现在 `tool_result` 事件（`truncated=true`）与回填消息里 |
| `loop_enabled` | bool | `true` | 流式 agent 聊天端点 `POST /api/chat/agent/stream` 的开关（M2 起生效）；`false` 时该端点返回 503，旧单跳端点 `/api/chat` 与 `/api/chat/stream` 不受影响 |
| `session_title_enabled` | bool | `true` | 多会话标题自动生成（M5 起生效）：新会话首条 chat 消息落库后异步调用 LLM 生成简短标题（caller `chat.session_title`，走全局并发闸），失败/超时回退为消息截断前缀；`false` 时直接用截断前缀、不发起 LLM 调用。已有标题（含手动改名）不被覆盖 |
| `task_max_steps` | int | `32` | 后台任务（任务中心，M6 起生效）单次执行的最大跳数（范围 `1..256`，越界回退默认值）。后台任务无人值守、只挂只读工具（`filter_by_permission("read")` + `propose_suggestion` 元工具），预算比交互对话小；超限后与交互 loop 一样发出 `step_limit_reached` 并以无工具收尾调用让模型汇报进展 |

### `[logging]`

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `level` | string | `"INFO"` | 控制台日志级别 |
| `file_level` | string | `"DEBUG"` | 文件日志级别 |
| `directory` | string | `"logs"` | 日志目录 |
| `filename` | string | `"openbiliclaw.log"` | 日志文件名 |
| `max_file_size_mb` | int | `100` | 单个日志文件上限（MB），超过即轮转；`0` 禁用轮转 |
| `backup_count` | int | `1` | 保留的历史日志份数；设为 `1` 时总占用封顶 `max_file_size_mb * 2` MB |
| `aggregate_budget_mb` | int | `500` | `logs/` 目录里非托管日志文件的总预算；启动或手动清理时会从最老文件开始删除到预算内，`0` 关闭 |
| `unmanaged_truncate_mb` | int | `200` | 单个非托管日志文件超过该大小时启动时截断到 0，`0` 关闭 |
| `unmanaged_max_age_days` | int | `30` | 非托管日志文件超过该天数时启动时删除，`0` 关闭 |

启动时如果现有日志文件已经超过 `max_file_size_mb`，会被重命名为 `<filename>.1`（覆盖旧的 `.1`）并重新开始写入——这样意外堆积的大日志不会在下次启动时继续增长。运行时到达上限则由 `RotatingFileHandler` 正常轮转：`app.log` → `app.log.1` → `app.log.2` → …，超出 `backup_count` 的旧份自动丢弃。

文件日志使用标准 formatter 写入异常 traceback；`RotatingFileHandler`、plain `FileHandler` 和 `/api/config` 热重载异常路径都有回归测试覆盖，避免 Windows / 非轮转配置下只留下错误摘要而丢失 stack trace。

`GET /api/config` 会额外返回只读字段 `logging.file_path`，即后端按项目根目录解析后的完整日志文件路径；`config.toml` 仍只保存 `directory` 和 `filename`。插件设置页展示和编辑「完整日志路径」时会在保存前拆回这两个字段，因此现有配置文件结构保持兼容。

## 插件设置页覆盖范围

浏览器插件的设置页通过后端 `/api/config` 读取和保存配置。当前 UI 已覆盖常用和高风险易漏项：

- 基础：`language`、`data_dir`、`storage.db_path`
- LLM：展示实例、全局调用链与四个模块链摘要，允许调整全局并发 / 超时、测试默认链，并跳转桌面 Web 完整编辑；插件保存其他字段时不会回写或压扁实例路由
- B 站与多源：`bilibili.browser.*`、`sources.bilibili.enabled`、`sources.browser.*`，以及小红书 / 抖音 / YouTube / X / 知乎 / Reddit / Linux.do / Bangumi / V2EX / 微博 / GitHub 的来源配置
- 调度：`scheduler.enabled`、`pause_on_extension_disconnect`、`extension_disconnect_grace_seconds`、`pool_target_count`、`account_sync_interval_hours`、eval drain 凑批参数、refresh / signal / trending / explore / discovery limit / proactive push / speculator idle 等 runtime 频率参数、十五个来源族的 `pool_source_shares`、猜测兴趣参数、不喜欢领域探针参数、自动更新参数；设置页可调用 `/api/config/source-share-suggestion` 按已有事件和当前表单开关填入建议比例
- 高级功能（桌面 Web 与插件设置页均有「认知循环预算」区块）：`soul.awareness_event_batch_size`、`soul.insight_note_batch_size`、`soul.cognition_max_tokens`（issue #169）
- 日志：控制台 / 文件级别、完整日志路径（保存时拆回 `directory` / `filename`）、轮转与非托管日志清理参数

`[saved_sync].auto_sync_enabled` 已在桌面 / 移动 Web 和插件设置控件中暴露，也可通过 `config.toml` 或严格校验的 `/api/config` 管理。保留但不单独暴露的字段还包括目前只有一个有效值的内部兼容项，例如 `[sources.douyin].mode = "direct"`；保存时插件会继续按当前支持值写回，不会删除其他高级字段。

## `/api/config` 保存与恢复语义

设置页和外部调用方都走同一条配置 API。`GET /api/config` 默认会 mask API Key；`PUT /api/config` 只更新请求体里出现的字段，并遵循以下安全规则：

- masked key（例如 `sk-****abcd`）不会写回 `config.toml`，避免把真实密钥覆盖成星号。
- 已有非空的 `model`、`base_url`、OpenRouter headers 和 embedding `model/base_url/api_key` 不会被空字符串覆盖；空值只在旧值本来为空时写入。
- DeepSeek `reasoning_effort` 是例外：空字符串是有效配置值，表示关闭 thinking，会被 `/api/config` 保存并热重载。
- 旧 schema 的 `openai_compatible.reasoning_effort` 即使被旧保存器物化为默认 `"medium"`，读取为 v2 投影时仍归一为空字符串，因为旧 adapter 实际从未发送它；原生 v2 实例中用户明确填写的值则完整保留。
- `saved_sync.auto_sync_enabled` 只接受 JSON 布尔值；省略整个段表示“不更新”，但段或字段显式传 `null`、字符串或数字等非布尔输入都由 Pydantic 返回 422，不做 truthy / null 转换。
- v2 实例编辑器只有在用户显式勾选“清除已保存密钥”时才会给该实例发送空 `api_key`；留空会保留现有密钥，masked echo 也不会被写盘。`reset_fields` 继续服务旧 Provider 分段和独立 embedding 配置；未知字段返回 400。
- 安装包 `/setup/` 第一页保存 LLM 配置时会传请求级字段 `suppress_background_llm_work=true`。该字段不写入 `config.toml`，只表示本次保存后热重载组件但暂停 refresh / account-sync 等 LLM 后台循环与 post-reload 探针 / 预热；用户在第二页点击「开始初始化」后，guided init 先严格生成完整画像和首轮可用推荐，init 终态后恢复后台循环并调度兴趣 / 避雷探针。普通设置页保存不传该字段，仍保持原有热重载和后台续跑行为。
- 首次启动的模板包含一个等待填写 Key 的 DeepSeek 占位实例；若用户在 `/setup/` 改选其他 Provider，向导会读取 `GET /api/config.issues`，只把其中明确指向 `llm.instances.<id>.*` 的 blocking 旧实例设为 `enabled=false` 并从全局链移除。被显式自定义模块链引用的实例不会被自动改写，正常或仅 warning 的既有实例也会保留；完整多实例整理仍由桌面/插件设置页负责。校验 400 会按 `ConfigUpdateResponse.config.issues` 展示具体原因，不再把响应 JSON 截成一段不可读文本。
- 写盘前会先用新配置构建 LLM registry；blocking issue 会返回 400 且不写入 `config.toml`。
- 聊天中批准的 `update_config` 与设置页共用保存锁、应用队列和 last-good 基线：保存最新磁盘配置上的单字段补丁并等待实际生效；不会提前修改 live Config，热重载失败回滚且审批报告 failed，后续设置保存失败也不会丢掉先前已批准的成功修改。
- 单独改变 `[agent]` 的 `loop_enabled`、`loop_max_steps`、`tool_result_max_chars`、`session_title_enabled`、`task_max_steps` 时局部应用，不等待画像/反馈/对话学习任务；在途回合保留原预算，新回合使用新值。判断以完整候选与当前配置的差异为准，不以请求键名为准；只要混有其他未应用配置或未来新增字段变化，就保留完整安全排空。局部成功同样更新 last-good 和审批终态。
- 上述资格仅限这些键的聊天审批；普通设置保存仍完整重载，以刷新配置对象外的 Cookie 等依赖。队列合并或失败接替不能丢失前一修订的完整重建要求；重复批准设置同值时也只有完整候选与当前配置严格相等才直接完成。
- 写盘前会生成 `config.toml.bak`。持久化成功后接口统一返回 `202 apply_state="queued"` 和单调 `apply_revision`；后台热重载失败会恢复最后一次已生效的磁盘与内存 runtime 配置，并广播 `config_reload_failed`。如果恢复本身失败，状态接口保留人工恢复提示。
- `general.data_dir` 是热重载的明确例外：如果请求值解析后的 canonical 路径不同于当前 `RuntimeContext` 已打开并由进程级锁保护的数据目录，接口会把新路径写入 `config.toml`，但本进程排队应用其它字段时仍强制使用旧的 active data dir，并在 202 响应返回 `restart_required=true`。当前数据库 / MemoryManager 和同一请求中的抖音、X 外部凭据读写都继续落在 active data dir；只有完整退出并重新启动、取得新目录的 canonical runtime lock 后才切换。`GET /api/config/apply-status` 的 `applied` 只表示可热重载部分已经应用，不表示新数据目录已启用。
- 热重载与唯一 `DialogueSettlementQueue` 交接时保持 admission 开放，直到旧 worker 的 active job 与 backlog 真正排空，再在无 `await` 临界段原子暂停、撤销旧 permit 并注册新 worker；因此保存配置期间的聊天/待聊请求不再被直接丢弃。对话 LLM 单请求上限为 20 分钟，安全 drain 窗口相应为 25 分钟；桌面/插件自己的 60 秒请求预算到期只表示后端仍在等待安全切换，不会取消后端保存。超过 25 分钟才回滚，空字符串 `TimeoutError` 会转换为可读诊断。
- `GET /api/config/apply-status` 保持 `applying` 状态，同时按阶段更新消息：等待画像/反馈任务、等待当前对话、等待对话学习任务并重建运行时、恢复后台任务。画像/反馈任务排空期间尚未暂停对话 lane，仍可按旧配置聊天。阶段消息只说明实际等待位置，不缩短安全排空窗口，也不提前把配置或审批报告为成功。

## 模型列表发现（不写配置）

`POST /api/config/discover-models` 接收 `instance_id` 和当前页面的 `config.llm` 草稿，在内存副本中精确构建该实例，并调用其 OpenAI-compatible `GET /models`。它不会调用 `save_config()`、不会创建迁移备份，也不会改变默认链；masked API Key 继续复用已保存密钥。PC Web、插件和 `/setup/` 都把结果填入可编辑的模型下拉框，失败时保留用户手填值。该端点与 `POST /api/config/probe-service` 都属于降级恢复控制面：即使 active registry 因旧配置无法构建，也会精确使用新草稿执行，而不是被降级 guard 提前返回 503；普通业务 API 仍不放行。

OpenAI-compatible 协议没有列举 reasoning effort 能力的标准接口；接口返回的 Effort 候选是按 Provider / 模型生成的 `local_advisory`。用户可以继续手填，最终是否接受由具体服务在真实请求时决定。

`PUT /api/config` 返回 `ConfigUpdateResponse`：

| 字段 | 说明 |
|------|------|
| `ok` | 请求是否完成。校验失败时为 `false`。 |
| `reloaded` | 是否已热重载运行时组件。 |
| `rollback_applied` | 热重载失败后是否已从 `config.toml.bak` 回滚。 |
| `restart_required` | 已写入的配置是否仍需完整重启才能全部生效。canonical `data_dir` 与当前 active data dir 不同时固定为 `true`；路径未变的正常保存和成功降级恢复为 `false`，异常 bootstrap 也可能为 `true`。 |
| `apply_state` | 后台应用阶段：持久化成功的响应为 `queued`；状态接口还会返回 `applying`、`applied` 或 `failed`。 |
| `apply_revision` | 单调递增的后台应用修订号；与 `GET /api/config/apply-status` 的 `requested_revision` / `applied_revision` 对应。 |
| `config` | 保存后或回滚后的配置快照，API Key 仍默认 masked。 |
| `message` | 给 UI 展示的人类可读状态。 |

当 daemon 因 LLM registry 配置错误进入降级模式时，`GET /api/config` 会返回 `degraded=true`、`degraded_reason="llm_registry_unavailable"` 和 blocking issues。`PUT /api/config` 写入通过校验的修复配置后，会复用降级上下文已经保留的数据库、MemoryManager、事件总线和稳定 total gate，通过 `RuntimeContext.rebuild_from_config()` 原子构造完整运行时；成功后同步清除 context / `app.state` 的 degraded 状态、重绑 API 自有 feedback scheduler，并调用 `restart_background_tasks()`。只要 `data_dir` 未改变，响应为 `reloaded=true / restart_required=false`，`/setup/` 会在同一进程中立即进入账号连接步骤，插件与桌面设置页也会立即读到可用状态；如果同时改了 `data_dir`，其它修复仍可在本进程生效，但目录切换继续要求完整重启。核心构造失败会恢复 `config.toml.bak`、保持 503 guard 并返回 `ok=false`；没有旧文件可回滚且新配置已经落盘等异常 bootstrap 也会使用 `restart_required=true`。前端保留短期续接标记与 `/api/ping` 轮询，仅用于兼容旧后端和需要重启的响应。

## 环境变量

| 变量 | 说明 |
|------|------|
| `OPENBILICLAW_BILIBILI_COOKIE` | 集成测试用 B 站 Cookie |
| `GOOGLE_API_KEY` | Gemini 官方推荐 API Key 环境变量，优先级高于 `GEMINI_API_KEY` |
| `GEMINI_API_KEY` | Gemini 官方兼容环境变量；启用的 Gemini 实例未显式配置密钥时可作为凭据来源 |
| `OPENBILICLAW_PROXY_HOST` | Docker 运行时可选宿主机代理地址，默认 `host.docker.internal` |
| `OPENBILICLAW_PROXY_PORT` | Docker 运行时可选宿主机代理端口，默认 `7897` |
| `OPENBILICLAW_PROXY_TIMEOUT` | Docker 运行时代理探测超时（秒），默认 `1.0` |
| `OPENBILICLAW_DOUYIN_COOKIE` | 抖音 direct-cookie discovery 的显式 Cookie 覆盖；未设置时读取扩展同步的 `data/douyin_cookie.json` |
| `OPENBILICLAW_SCHEDULER_SOURCE_INCREMENTAL_ENABLED` | 显式开启八源扩展在线周期回拉；缺省或 `false` 时完全不自动入队 |
| `OPENBILICLAW_SCHEDULER_SOURCE_INCREMENTAL_HOURS` | 开启后覆盖八源扩展在线周期回拉的全局小时数（`0..168`） |
| `OPENBILICLAW_SCHEDULER_XHS_INCREMENTAL_HOURS` | 覆盖小红书周期；空值按未覆盖处理，`0` 只关闭该源 |
| `OPENBILICLAW_SCHEDULER_DOUYIN_INCREMENTAL_HOURS` | 覆盖抖音周期；空值按未覆盖处理，`0` 只关闭该源 |
| `OPENBILICLAW_SCHEDULER_YOUTUBE_INCREMENTAL_HOURS` | 覆盖 YouTube 周期；空值按未覆盖处理，`0` 只关闭该源 |
| `OPENBILICLAW_SCHEDULER_ZHIHU_INCREMENTAL_HOURS` | 覆盖知乎周期；空值按未覆盖处理，`0` 只关闭该源 |
| `OPENBILICLAW_SCHEDULER_REDDIT_INCREMENTAL_HOURS` | 覆盖 Reddit 周期；空值按未覆盖处理，`0` 只关闭该源 |
| `OPENBILICLAW_SCHEDULER_LINUXDO_INCREMENTAL_HOURS` | 覆盖 Linux.do 周期；空值按未覆盖处理，`0` 只关闭该源 |
| `OPENBILICLAW_API_AUTH_ENABLED` | 覆盖 `[api.auth].enabled`（局域网密码门禁总开关） |
| `OPENBILICLAW_API_AUTH_PASSWORD` | 明文访问密码；启动时即 scrypt hash，优先于 `_PASSWORD_HASH`（适合 Docker / 多 worker 注入同一密码） |
| `OPENBILICLAW_API_AUTH_PASSWORD_HASH` | 预生成的 scrypt 密码哈希；覆盖 `[api.auth].password_hash` |
| `OPENBILICLAW_API_AUTH_SESSION_SECRET` | 登录态 HMAC 签名密钥；覆盖 `[api.auth].session_secret`（多进程共用同一密钥） |
| `OPENBILICLAW_API_AUTH_SESSION_TTL_HOURS` | 覆盖 `[api.auth].session_ttl_hours`（0=永不过期） |
| `OPENBILICLAW_API_AUTH_TRUST_LOOPBACK` | 覆盖 `[api.auth].trust_loopback`（本机是否免登录） |
| `OPENBILICLAW_NO_XHS` | 设为 `1` 时永久跳过 `init` 的小红书接入，即使脚本传了 `--yes-xhs` |
| `OPENBILICLAW_NO_DOUYIN` | 设为 `1` 时永久跳过 `init` 的抖音接入，即使脚本传了 `--yes-douyin` |
| `OPENBILICLAW_NO_YOUTUBE` | 设为 `1` 时永久跳过 `init` 的 YouTube 接入，即使脚本传了 `--yes-youtube` |
| `OPENBILICLAW_NO_LINUXDO` | 设为 `1` 时永久跳过 `init` 的 Linux.do 接入，即使脚本传了 `--yes-linuxdo` |
| `OPENBILICLAW_XHS_BOOTSTRAP_WAIT_SECONDS` | `init --yes-xhs` 收集小红书扩展任务结果的最大等待秒数，默认 `180`；`fetch-xhs --wait-seconds` 可覆盖单次 smoke 命令 |
| `OPENBILICLAW_XHS_BOOTSTRAP_DEDUPE_HOURS` | 小红书 `bootstrap_profile` 近期任务复用窗口，默认 `6` 小时；设为 `0` 可关闭复用，`fetch-xhs --force` 可绕过单次复用 |
| `OPENBILICLAW_XHS_BOOTSTRAP_SCROLL_ROUNDS` | `init --yes-xhs` 的小红书每个 scope 最大滚动轮数，默认 `15` |
| `OPENBILICLAW_XHS_BOOTSTRAP_MAX_ITEMS` | `init --yes-xhs` 的小红书每个 scope 最多采集条目数，默认 `300` |
| `OPENBILICLAW_DY_BOOTSTRAP_WAIT_SECONDS` | `init --yes-douyin` 收集抖音扩展任务结果的最大等待秒数，默认 `180`；`fetch-douyin --wait-seconds` 可覆盖单次 smoke 命令 |
| `OPENBILICLAW_DY_BOOTSTRAP_DEDUPE_HOURS` | 抖音 `bootstrap_profile` 近期任务复用窗口，默认 `6` 小时；设为 `0` 可关闭复用 |
| `OPENBILICLAW_DY_BOOTSTRAP_SCROLL_ROUNDS` | `init --yes-douyin` 的抖音每个 scope 最大滚动轮数，默认 `15` |
| `OPENBILICLAW_DY_BOOTSTRAP_MAX_ITEMS` | `init --yes-douyin` 的抖音每个 scope 最多采集条目数，默认 `300` |
| `OPENBILICLAW_YT_BOOTSTRAP_WAIT_SECONDS` | `init --yes-youtube` 收集 YouTube 扩展任务结果的最大等待秒数，默认 `240`；`fetch-youtube --wait-seconds` 可覆盖单次 smoke 命令 |
| `OPENBILICLAW_YT_BOOTSTRAP_DEDUPE_HOURS` | YouTube `bootstrap_profile` 近期任务复用窗口，默认 `6` 小时；设为 `0` 可关闭复用 |
| `OPENBILICLAW_YT_BOOTSTRAP_SCROLL_ROUNDS` | `init --yes-youtube` 的 YouTube 每个 scope 最大滚动轮数，默认 `10` |
| `OPENBILICLAW_YT_BOOTSTRAP_MAX_ITEMS` | `init --yes-youtube` 的 YouTube 每个 scope 最多采集条目数，默认 `300` |
| `OPENBILICLAW_LINUXDO_BOOTSTRAP_WAIT_SECONDS` | Linux.do 从任务入队到终态结果的总硬上限，默认 `1950` 秒（32.5 分钟）；pending 领取最多约 3 分钟，领取后还受按页数/scope/节流计算的最长约 29 分钟执行期限与 30 秒结果余量约束；显式较小值（如 `180`）可能截断已领取任务 |
| `OPENBILICLAW_LINUXDO_BOOTSTRAP_DEDUPE_HOURS` | Linux.do `bootstrap_events` 近期任务复用窗口，默认 `6` 小时；只复用在途或 `ok/empty` 终态，`failed/degraded` 会重新入队；设为 `0` 关闭复用，`fetch-linuxdo --force` 可绕过单次复用 |
| `OPENBILICLAW_LINUXDO_BOOTSTRAP_MAX_ITEMS` | Linux.do bookmarks / likes / read-history 每个 scope 的任务上限，默认 `300` |

## Docker 部署说明

使用仓库根目录下的 `docker-compose.yml` 时，默认会挂载：

- `openbiliclaw_config -> /app/runtime`
- `openbiliclaw_data -> /app/runtime/data`
- `openbiliclaw_logs -> /app/runtime/logs`

这意味着：

- 容器启动前不需要宿主机准备 `config.toml`
- 首次启动时会自动在 volume 中生成 `/app/runtime/config.toml`
- `data/` 会持久化 SQLite、画像、Cookie 和运行态文件
- `logs/` 会持久化后端日志，便于排查服务器问题
- 容器内运行时会把 `/app/runtime` 视为项目根目录，因此 `config-show` 中看到的路径应为 `/app/runtime/config.toml` 和 `/app/runtime/data`
- 容器启动时会自动尝试探测 `host.docker.internal:$OPENBILICLAW_PROXY_PORT`；可达时自动注入代理，不可达时直接回退直连
- 容器内每次执行 `openbiliclaw ...` 时也会重复这层探测，因此 `docker exec` 场景不需要额外手动补 `HTTP_PROXY`
- 可选 `docker-compose.https.yml` 只消费 `OPENBILICLAW_DOMAIN`，将 `8420` 收紧到宿主机 loopback，并通过 Caddy 发布 `80/443`；它不写入 `config.toml`，完整流程见 [HTTPS 部署](../https-deployment.md)

如果你修改了 `[general].data_dir` 或 `[logging].directory` 为自定义绝对路径，需要同步调整 Docker volume 的挂载目标路径。

### Docker 最小配置示例

```toml
[general]
language = "zh-Hans"
data_dir = "data"

[llm]
routing_version = 2
default_chain = ["deepseek"]

[llm.instances.deepseek]
name = "DeepSeek"
provider_type = "deepseek"
enabled = true
api_key = "sk-..."
model = "deepseek-v4-flash"
base_url = "https://api.deepseek.com/v1"

[bilibili]
auth_method = "cookie"
cookie = ""
```

建议：

- Docker 模式下的首选入口是 `python3 scripts/agent_bootstrap.py --mode docker --interactive-confirm --wait-for-extension-cookie`；它会确认配置、同步到容器 `/app/runtime`，并自动运行 init
- `docker exec -it openbiliclaw-backend openbiliclaw init` 是高级手动 fallback，用于重复初始化或排查
- 如果缺少 provider API Key 或 B 站 Cookie，bootstrap / init 会直接在终端里引导并写回 Docker volume
- provider 和 API Key 会写入 `/app/runtime/config.toml`
- B 站 cookie 会写入 `/app/runtime/data/bilibili_cookie.json`
- 首轮 `init` 和后续 `discover` 可能持续几分钟，因为它们会真实访问 B 站和当前 LLM provider
- 当前 discover 已启用保守受控并发；默认会并发处理少量 B 站请求和 LLM 评分，但不提供额外用户配置项
- `init` 的首轮补货会按 `search + related_chain -> trending -> explore` 分阶段推进，并尽量把 fresh 候选池补到至少 `100` 条
- 如不方便交互，可使用 `docker exec openbiliclaw-backend openbiliclaw auth login --cookie "..."`

补充：

- `docker compose up -d`、`build`、`down` 这类生命周期命令仍建议在项目目录执行
- 如果不在项目目录，可以显式传 `-f /path/to/docker-compose.yml`
- 如果你使用 Clash Verge 一类本机代理，并且对 Docker 暴露了 HTTP 代理端口，容器无需手动写 `HTTP_PROXY`
- 非交互终端不会进入引导；服务器脚本、CI 或批量部署仍需预置 `config.toml` 和 Cookie
- 如需手动编辑容器内配置，可使用 `docker cp` 导出 `/app/runtime/config.toml`，修改后再复制回去
- 如需彻底清空 Docker 内状态，可执行 `docker compose down -v`

### 聊天网页访问

Agent search_web 使用既有 `[network]` 出站策略连接固定公开 Exa MCP，不新增密钥或配置项；
免费端点限流直接报告。read_webpage 为避免代理改变已校验目标，使用不继承环境代理的
公开 IP 绑定直连，只支持标准 HTTP(S) 端口。无法直达、需登录或依赖脚本的正文会明确
提示限制，不自动调用用户浏览器会话。


### TikTok 来源验收补全（2026-10-04）

`sources.tiktok.request_interval_seconds` 现在实际约束每个上游请求（含 bootstrap/重试），formal 和 inspiration 共享。`daily_feed_budget` 是每日调用次数，不影响单次默认 12 条的取数上限；`mode=web` 在失败与冷却期间都禁止 yt-dlp 回退。

TikTok 封面的 DoH 查询和固定地址下载遵循 `[network]` 路由，system 模式会把系统代理传给 libcurl；不存在额外 Cookie 或模型配置。该安全路径依赖 `cloudflare-dns.com` 可达，失败时不降级到未验证 DNS。

TikTok 账号初始化等待默认 480 秒（`OPENBILICLAW_TIKTOK_BOOTSTRAP_WAIT_SECONDS`），独立于默认关闭的周期增量间隔。scope 预算在后端与插件两层累计限制为最多 300，不信任回调声明的 scope_counts。


## 抖音发现节流补充（issue #332）

本轮无新增配置字段。`[sources.douyin]` 的 `daily_*_budget`、成功轮次最小间隔和原模型路由保持。
`min_interval_minutes=0` 只关闭该成功 cadence，不绕过已领取发现任务失败后的共享冷却。
基础失败 15 分钟，明确限流 / 验证信号 30 分钟，连续失败指数增加、上限 6 小时；
这是本地保守退避，不是抖音官方承诺的安全阈值。共用 `DouyinPluginSearchClient` / `DyTaskQueue`
的正式发现、inspiration 和 direct fallback 路径遵守同一冷却，新进程也会读取；
正式 producer 在领取关键词之前暂停。显式 bootstrap / 验证与发现策略分开，独立 direct client 不是这道门控的网络防火墙。

热词选择沿用既有 6 小时复用 TTL，现在从已入队 hot payload 恢复，客户端重建 / 进程重启
也不会清空。它与失败冷却的 6 小时上限是两项独立规则，没有新增配置项或更改成功间隔。


### 硅基流动作为普通 Provider

| 已实现配置 | 语义 |
| --- | --- |
| `llm.instances.<id>.provider_type="siliconflow_free"` | 与其他实例同层，固定两个模型实例 `Qwen/Qwen3-8B`、`Qwen/Qwen3.5-4B`；名称、启用状态、模型及所有端点字段不可修改，不允许复制或删除。 |
| `llm.default_chain` / `llm.routes.*.chain` | 唯一聊天选择与备用顺序。可选择两个固定免费实例，也可显式把自有实例加入链；模块自定义链不会被免费服务截获。 |
| `llm.embedding.provider="siliconflow_free"` | 独立选择云端 `BAAI/bge-m3`，1024维、文本；可与任何 LLM 组合，也可改用原有 Ollama / 其他 Embedding Provider。 |
| `llm.builtin_providers_version=2` | 固定保留两个模型实例。旧版本按模型归并重复项并重写链引用，保留已有首个 ID / 模型与自有凭据；缺少的模型自动补入但不加入链。 |
| `[llm.sponsored]` | 仅承载受保护传输的超时、通知、本机 runtime 路径和可选 HTTPS 中继地址；不是第二套模型路由。旧启用/模型/互备/向量模式字段仅供迁移。 |

```toml
[llm]
routing_version = 2
builtin_providers_version = 2
default_chain = ["siliconflow-free"]

[llm.instances.siliconflow-free]
name = "硅基流动 · Qwen3-8B（免费）"
provider_type = "siliconflow_free"
enabled = true
model = "Qwen/Qwen3-8B"

[llm.embedding]
provider = "siliconflow_free"
model = "BAAI/bge-m3"
output_dimensionality = 1024
```

公开 API：`builtin_siliconflow_instance(model)` 构造固定目录项（供内部使用）；`migrate_sponsored_provider_config(llm, seed_preset=False)` 将旧全局开关转换为明确的主实例和可选备用实例，保留自有凭据及模块链，不隐式追加付费渠道；`uses_siliconflow_free(llm, include_embedding=True)` 按实际路由判断组件需求与通知。`load_config_with_diagnostics()` 读取时归一化，`save_config()` 在序列化前完成迁移。

旧 `embedding_mode=cloud` 迁移为上述独立配置；旧 `local` 保留已有 Ollama 模型和地址。云端/本地采用不同缓存 provenance，聊天切换不改变向量空间。旧免费独占时未使用且缺少凭据的模板保留为停用草稿。新客户端通过普通实例/Embedding API 修改，避免继续写旧全局开关。

仅改变默认调用链时，`RuntimeContext.try_apply_llm_instance_config()` 切换已有实例的顺序，已开始请求保留选定对象，新请求用新顺序；任何实例字段或模块链变更仍走既有修订队列与完整安全重建。SDK 每个模型保留交互首段预算和有界同模型重试，跨实例备用由正常链控制。

组件固定信任根与打包方式不变；`runtime_path` 不允许通过 Web 修改，`relay_url` 仅接受 HTTPS origin。见 [Runtime](runtime.md#免费模型组件安装与更新)。

## 免费中继与元信息交付（v0.3.234）

| 已实现能力 | 公共接口与边界 |
| --- | --- |
| config | `[llm.sponsored].relay_url` 为可选 HTTPS origin；禁止用户信息、路径、查询、fragment 和 HTTP。留空沿用 `runtime/relay_release.py` 的官方默认（目前尚未部署，默认仍空）。保存重载、registry、设置探测、初始化和更新器共用同一路由。设备私钥仅存于当前数据目录 `runtime/relay-device.key`，不通过配置 API 返回。 |
