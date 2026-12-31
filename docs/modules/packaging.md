# Desktop packaging

## Provider 结构统一（2026-11-06，应用待发布）

| 已实现能力 | 公共接口与行为 |
| --- | --- |
| 预置服务与本地向量播种 | 桌面首次配置落为普通免费实例及独立 BGE-M3 Provider；自检按实际路由判断。云端向量不触发本地权重播种；本地自定义端口/模型保持。签名组件的固定版本、归档验签与 staging 入口不变。 |

配置见 [Config](config.md#硅基流动作为普通-provider)，验证见 [本次验收](../testing/2026-11-06-unified-providers.md)。

## 免费组件构建门禁（2026-11-06）

| 已实现能力 | 合同 |
| --- | --- |
| 自动纳入 Rust 组件 | 桌面与 Docker 的 `stage_runtime_bundle()` 只接收匹配发行锁的签名 SDK。仅安装目录、版本签名旧包或摘要不符均停止打包。 |
| 真实冻结自检 | Mac签名后和Windows安装后，`OPENBILICLAW_SELFTEST=1` 校验随包组件并运行原生 `--check-policy`；全新配置必须自动启用免费Provider。 |

公开API与调用约定：构建接口仍为 `packaging/build.py`，无需另装Rust或人工复制SDK。`_verify_packaged_sponsored_runtime(resources)` 是冻结入口内部自检；不请求上游模型、不输出凭据。打包及签名后的文件保持SDK manifest字节一致。手动 `build-installers.yml` 只生成Actions附件，正式发布仍走独立release流程。


## Phone access defaults (2026-10-26)

| Feature | Status | Contract |
| --- | --- | --- |
| Consistent listener default | Implemented | Normal config and recovery fallbacks use `0.0.0.0`; explicit configured or `OPENBILICLAW_HOST` loopback bindings are preserved. |
| Effective QR port | Implemented | The packaged entry records its effective host / port on FastAPI state before serving `/api/qr-info`, including `OPENBILICLAW_PORT` overrides. |

The bundled desktop Web offers LAN, Tailscale and public scan targets. A browser opens `/m/`; the companion App can import the same URL. No packaging dependency or signing change; details: [phone connections](../mobile-connection.md).

## Implemented features

| Feature | Status | Contract |
| --- | --- | --- |
| LLM price catalog resource | Implemented | The desktop PyInstaller spec stages `src/openbiliclaw/llm/pricing_catalog.json` at `openbiliclaw/llm` so frozen macOS/Windows builds keep provider/model prices, confidence, long-context tiers and peak windows; a missing or malformed file still degrades to static pricing instead of blocking startup. |
| Ego native workflow resources | Implemented | The wheel includes `sources/ego_host.mjs` and `sources/ego_dom.mjs`. The desktop spec explicitly stages both under `openbiliclaw/sources`, beside `ego_executor.py`, so the native host's relative module import works from frozen paths. The upstream Ego Lite app is prepared automatically at macOS deployment startup, in a private managed directory outside the signed OpenBiliClaw bundle; it does not wait for the first chat. Bundling these modules does not itself establish an available host or successful website trial. |
| Windows listener recovery | Implemented | The desktop entry uses the same server factory as the CLI. A lost server is reported by the tray. The child supervisor can restart a failed image or recommendation process. |
| Credential refresh | Implemented | The desktop entry and CLI pass `backend_credential_generation(app)` to `ChildProcessSupervisor(credential_generation_provider=...)`. Bilibili session changes reload the full and discovery workers. TikTok changes reload discovery only. The supervisor coalesces changes per worker for 10 seconds, capped at 30 seconds. Bilibili account switches and logout bypass that wait. Recommendation and image services stay online. |
| Background configuration recovery | Implemented | After a successful full API handoff and a settled settings queue, the shared parent supervisor replaces all backend children on its next 5-second sweep. Old processes must exit before replacements start; children retain the parent's locked data path through `backend_child_env`. Known chat-only updates preserve workers. Runtime helpers: `backend_config_generation(app)` and `ChildProcessSupervisor(config_generation_provider=...)`; no installer/dependency change. |
| macOS crypto linkage | Implemented | `validate_macos_crypto_linkage()` rejects dynamically linked OpenSSL before PyInstaller; Mac CI installs with `OPENSSL_STATIC=1` and without wheel cache, avoiding a Homebrew/Python libssl collision. |
| Verified free-model runtime | Implemented | Stage the Core-pinned native SDK after PyInstaller, preserve its independently signed bytes when signing the outer app, and verify the manifest again afterward. Frozen startup reconstructs its packaged SDK path, so it does not block login-item registration as a temporary external setting. |
| macOS Developer ID | Implemented | Explicitly sign all nested Mach-O binaries and code bundles inside-out with secure timestamps and Hardened Runtime, then seal the app. |
| Apple notarization | Implemented | Submit app ZIP, require `Accepted`, staple and assess app; create final ZIP/DMG, sign DMG, notarize, staple and assess DMG. Errors stop the build. |
| Local experimental builds | Retained outside hosted CI | Without either signing option, retain ad-hoc signing and the existing installation helper/first-launch guidance. Partial signing configuration is an error. |
| Signed installation | Implemented | The notarized DMG opens in Finder icon view with OpenBiliClaw on the left, Applications on the right, and a bilingual background showing the drag direction and how to open the installed copy. The app can also be dragged to another writable Finder folder; upgrade in place in the existing folder. |
| Windows installation destination | Implemented | Both installer variants show the destination page in the interactive wizard, including upgrades. The previous directory is preselected. To change the directory of an existing installation, uninstall it first so Inno maintains one uninstall record for this app. |
| DMG volume capacity | Implemented | The writable volume accounts for file allocation, partition space and HFS metadata. An app payload of at least 1 GiB gets 1 GiB of extra staging space. The final DMG is compacted and compressed. |
| CI keychain | Implemented | Desktop workflows require signing and share a temporary keychain action; credentials match the Safari secret names. Delete the temporary keychain even after failure. |
| Windows bundled Ollama integrity | Implemented | The staged `ollama.exe` and `lib/ollama` runners ship byte-identical to the upstream signed zip. Never rewrite PE headers after staging: the removed `patch_pe_subsystem.py` flipped the Subsystem byte, which invalidated Ollama's Authenticode signature and got the installer flagged by Kaspersky (#281). Windowless operation relies on upstream spawning the runner with `CREATE_NO_WINDOW` (ollama PR #8668) plus our supervisor launching `ollama serve` with `CREATE_NO_WINDOW`, not on binary patching. Both Windows workflows run a `Get-AuthenticodeSignature` gate after staging and before Inno compile — any staged exe whose signature is not `Valid` fails the build; `tests/test_github_workflows.py` locks the step ordering. PyInstaller UPX compression is disabled (`upx=False` in `packaging/openbiliclaw.spec`) because UPX-packed bootloaders are flagged by AV heuristics far more often. |

## Public build interface

Windows desktop builds use `runtime.api_server.create_api_server(config)` for the foreground and system tray. No build flag or installation change is required.

`python packaging/build.py --archive-version vX.Y.Z-x64` (use `-arm64` for an Apple Silicon native build) accepts:

- `--macos-signing-identity 'Developer ID Application: Name (TEAMID)'`, or `APPLE_SIGNING_IDENTITY`.
- `--macos-notary-profile openbiliclaw-notary`, or `APPLE_NOTARY_PROFILE`.
- `--macos-notary-keychain /path/to/signing.keychain-db`, or `APPLE_NOTARY_KEYCHAIN`: use the same explicit file keychain for saving, preflight, submit, wait and log.

Both must be supplied on macOS. Bundle version metadata uses numeric `X.Y.Z`; architecture, commit and variant labels remain in the artifact filenames. These are build settings, not `config.toml` fields or application CLI commands. Configure a local profile with `xcrun notarytool store-credentials openbiliclaw-notary --keychain "$HOME/Library/Keychains/login.keychain-db"`; use your **paid team's Team ID**, Apple ID and an app-specific password, stored in the macOS Keychain. Xcode login and an Apple Development certificate alone are insufficient. Without `--keychain`, Apple uses the data protection keychain, which was observed to become unreadable shortly after a successful save on the local build host. For automation, explicitly pass the same file keychain to both store and every subsequent operation; CI now uses its temporary signing keychain. Verify with `notarytool history --keychain-profile PROFILE --keychain PATH` in a new process before announcing success.

All resource mutations (Ollama, Tailnet, model seed, compatibility links) must finish before `sign_macos_app`. Never alter the app after signing/stapling. Signing enumerates real files without following symbolic links; data and model files are sealed as resources, not signed as executable code. No blanket Hardened Runtime exceptions are enabled.

Free-runtime packaging uses `openbiliclaw.runtime.sponsored_bundle.stage_runtime_bundle(destination)` and `verify_bundle(directory)`; the target is `Contents/Resources/sponsored` on Mac and `sponsored` under the Windows packaged root.

Public helpers in `packaging/build.py`: `validate_macos_signing`, `sign_macos_app`, `notarize_macos_artifact`, `notarize_macos_app`, `staple_macos_artifact`; `make_macos_dmg(..., notarized=True)` lays out the notarized app and Applications shortcut in Finder. The macOS `[packaging]` extra supplies `dmgbuild`, which writes the icon positions and Retina background reference into `.DS_Store` without a Finder session. The build verifies the copied app's signature before compressing, signing and notarizing the DMG.

`release-desktop.yml` 的可选 `embedding_backfill_tag` 只重建 Apple Silicon 内置向量 DMG。标签必须匹配当前源码版本，组件页和聚合页必须已存在。补发时拒绝覆盖不同摘要的同名附件。

macOS CI 在制作模型种子后移除临时下载库。构建先完成 DMG，再制作 ZIP，避免两个大文件和可写镜像同时占用构建机磁盘。DMG 打包日志会显示卷容量和宿主磁盘可用空间。

The Ego adapter resolves `ego_host.mjs` beside its Python module and passes its file URI to Ego's native Node channel. The host then imports `./ego_dom.mjs`; preserve both file names and their directory when staging desktop data. These are application-owned modules, not workflow-supplied scripts. The wheel's existing `src/openbiliclaw` package inclusion also carries these files; no separate build option is needed.

`EgoSetupManager` in `sources/ego_setup.py` and the bounded `ego_onboarding.py` driver handle deployment preparation. A signed drag-install DMG has no post-install hook: the first actual desktop launch performs this part of deployment. After migration, the single-instance/data guards, and final configuration resolution, `packaging/entry.py` calls `create_app(prepare_ego_on_startup=True)`. The API owns one background preparation task without blocking HTTP or the UI; selftests, duplicate launches, and worker children do not opt in. The build itself never initializes a user's Ego environment.

On macOS, preparation downloads the official app, verifies its Apple signature and identity, installs it under `<active database directory>/ego-managed`, and initializes a private profile and named host. This runtime directory is outside the signed application bundle. The desktop/API/CLI service-start check skips a ready, installed environment even if offline, without redownloading or launching the host. Source installer reruns instead call explicit `sources prepare-ego`, which verifies the native handshake and may start an offline host. Failed preparation is retried at the next service start, not in a loop; the settings action and `openbiliclaw sources prepare-ego` remain explicit retry paths. Shutdown cancels and awaits the API-owned preparation task. The installer removes only `com.apple.FinderInfo` and `com.apple.ResourceFork` from its new staged copy before strict signature verification, preserving quarantine, provenance and bundle contents; it does not weaken Gatekeeper checks.

Complete official downloads are cached as `installer.dmg`. Missing bundle/CLI or invalid signing identity invalidates only this regular managed cache, so the next preparation can download again; it never retries in a loop. System trust refusals, timeouts, cancellation and ambiguous mount failures preserve the cache and report their failure. The CLI is checked before moving the staged bundle into its final installation path.

Initialization uses a temporary loopback CDP endpoint only for the known official onboarding page, skips personal-data import, and disables the default-browser, Dock and crash-report options. It then restarts the owned host without the debugging port and verifies the native channel. Actual website workflows use that native channel. An initialized host restarts on demand; read-only status never starts it. Any explicit `OPENBILICLAW_EGO_BROWSER`, `OPENBILICLAW_EGO_SERVER_NAME` or `OPENBILICLAW_EGO_PROFILE` value opts out of managed preparation. Windows packages use a separately installed official Ego Lite Beta and the bundled native host module. Linux/Docker has no native Ego host. HTTP feeds remain available. See [configuration](config.md#ego-lite-执行宿主) and [installation guidance](../agent-install.md#dynamic-website-discovery-browser-runtime).

## CI configuration

Set these GitHub Actions repository secrets (same names used by Safari):

| Secret | Value |
| --- | --- |
| `APPLE_DEVELOPER_ID_CERTIFICATE_BASE64` | Base64 export of the Developer ID Application certificate **and private key** in a password-protected `.p12`. |
| `APPLE_DEVELOPER_ID_CERTIFICATE_PASSWORD` | Password protecting that export. |
| `APPLE_TEAM_ID` | Paid developer team identifier. |
| `APPLE_NOTARY_USER` | Apple ID. |
| `APPLE_NOTARY_PASSWORD` | Apple app-specific password. |

This repository has all five secrets configured; hosted arm64/x64 lean builds passed on 2026-10-06 (see [acceptance record](../testing/2026-10-05-macos-signing.md#hosted-signed-installer-acceptance--2026-10-06)). Both desktop GitHub Actions workflows **always require all five secrets**. Missing credentials, an invalid identity, failed notarization or failed verification stop the macOS job; there is no hosted ad-hoc fallback. The former `MACOS_SIGNING_ENABLED` variable is no longer read, including a stale `false` value. Local Xcode login does **not** configure GitHub runners. The action does not modify Safari's signing selection.

`release-desktop.yml` handles lean and with-embedding arm64 releases; `build-installers.yml` handles native manual arm64/x64 builds on `macos-15` / `macos-15-intel`. Use the manual `macos_only=true` input to validate both Mac architectures without starting Windows; do not combine it with `windows_only=true`. Signing credentials are validated before dependencies and runtimes are downloaded. Both workflows smoke-test the frozen macOS backend with an isolated profile and run the bundled Tailnet helper self-test after packaging. Windows signing is outside the signing workflow change. Signing itself adds no runtime dependencies, source-installer or Docker steps; managed Ego preparation is the separate runtime flow described above.

## Diagnostics and verification

`dist/notary-logs/` holds submission ID, final status and Apple diagnostic JSON, also uploaded by CI on failure. A wait timeout (90 minutes per submission) does not imply rejection. Use `xcrun notarytool info ID --keychain-profile PROFILE --keychain PATH` or `wait ID --keychain-profile PROFILE --keychain PATH` before retrying; do not blindly resubmit. For an accepted timed-out submission, use `notarytool log ID --keychain-profile PROFILE PATH`, then staple/validate the exact submitted app or DMG. Rebuilds change signatures and may require another submission.

Automated checks cover nested-code ordering, symlink/data exclusion, incomplete credentials and Apple rejection/timeouts. The native DMG test mounts the read-only image and verifies the Finder icon positions and background reference, the Applications shortcut and the copied app's signature. For a visual check, open the DMG in Finder and confirm the app and Applications icons flank the arrow and the launch instructions fit in the window. The signed builds and live startup results by architecture and macOS version are in the [native acceptance report](../testing/2026-11-10-macos-dmg-live.md). Release acceptance also requires real `codesign --verify --deep --strict`, `stapler validate`, `spctl --assess`, and a frozen application startup with an isolated data directory. Gatekeeper verification must not clear quarantine. A first internet-download confirmation is normal.

`tests/test_ego_packaging.py` checks the desktop spec's actual resource entries and imports the staged native host from a temporary path containing spaces and non-ASCII characters. This verifies the relative JavaScript module dependency without launching Ego or accessing a browser profile. `tests/test_packaging_entry.py` covers deployment opt-in after the migration guards and final config, plus selftest/duplicate-instance exclusions. These tests do not establish a completed PyInstaller build, signed installer, or actual Ego connection.

Official references: [Developer ID certificates](https://developer.apple.com/help/account/certificates/create-developer-id-certificates/), [distribution signing](https://developer.apple.com/documentation/xcode/creating-distribution-signed-code-for-the-mac/), [notarization](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution).

Runner reference: [GitHub hosted runner images](https://github.com/actions/runner-images). Intel uses the supported `macos-15-intel` label instead of retired `macos-13`; arm64 uses `macos-15` to avoid the announced macOS 14 retirement.
## 免费模型组件

免费方案开启时，`_ensure_embedding_model_async()`和`_seed_bundled_embedding_model()`均跳过本地BGE下载/播种，不改变保留的本地向量配置。聊天允许用户provider回退也不会改变文本向量的云端BGE路由。

打包时通过 `runtime.sponsored_bundle.stage_runtime_bundle` 纳入固定发行目录中的已验签组件。macOS主应用签名跳过组件可执行文件，保留其独立manifest中的字节摘要，并在主应用签名后再次验签；本机ad-hoc打包也采用逐层签名。新配置仅在组件可验证时启用免费方案，已有用户配置保留。详细发行与质量边界见[用户流程验收](../testing/2026-11-04-sponsored-user-flow.md)。

`Sponsored runtime installation`工作流在五种原生runner下载Core固定归档、验签、执行离线自检、激活并验证损坏更新保留旧组件；Linux x86_64/arm64另用实际Dockerfile构建并在容器执行自检。`scripts/sponsored_install_smoke.py`使用隔离数据目录，不调用模型API。

组件下载读取已保存的network策略，因此构建入口也能使用用户选择的系统或自定义代理，无需先启动API服务。

冻结入口每次启动会重新发现随包的SDK。自启动守卫仅豁免与当前可执行文件旁的 `sponsored`（Mac为 `Contents/Resources/sponsored`）一致且存在的路径；源码启动、外部SDK路径和用户provider环境变量仍按外部配置处理。Windows整包验收覆盖配置开启、旧注册项迁移和关闭清理。

Mac构建依赖必须使用静态链接的cryptography。2026-11-04的Intel runner对cryptography 50.0.2进行了源码编译，动态链接Homebrew OpenSSL；PyInstaller同时收集Python自己的旧libssl，导致已公证应用启动时报 `_SSL_get0_group_name` 缺失。两条Mac构建工作流现在以 `OPENSSL_STATIC=1` 安装依赖并禁用wheel缓存，构建入口在PyInstaller之前用otool拒绝动态libssl/libcrypto。已有环境需先执行 `OPENSSL_STATIC=1 python -m pip install --force-reinstall --no-cache-dir cryptography`；该配置只作用于构建，不改变用户配置或SDK签名。依据：[cryptography静态构建说明](https://cryptography.io/en/latest/installation/#building-cryptography-on-macos)。

安全SDK目录更新为 `sponsored-runtime-2026-11-06.1`，后端/桌面/Docker沿用固定目录强制验签暂存流程；五个平台发行、Mac旧账本兼容、公开下载与损坏包拒绝的证据见[安全验收](../testing/2026-11-06-security-metadata.md)。SDK发行不等于主应用整包已发布。

### v0.3.235 组件兼容发行

正式桌面与 Docker 构建继续自动纳入已验签 Rust SDK。本版固定 `sponsored-runtime-2026-11-08.1`，manifest 严格支持 Core 0.3.235；旧版 0.3.234 的组件不能直接复用。构建入口与配置不变，Mac 两架构组件均已签名公证，Windows 保持 manifest 验签；整包构建结果单独记入[发行验收](../testing/2026-11-08-release-v0.3.235.md)。

### v0.3.239 组件兼容发行

正式桌面和 Docker 构建固定 `sponsored-runtime-2026-11-16.1`。运行时二进制与上一发行相同，仅以 Core 0.3.239 契约快照重签 manifest，归档 manifest 兼容窗口严格为 0.3.239；Mac 归档需先完成 Developer ID 签名和 Apple 公证。配置与打包入口沿用现有接口。上一轮 0.3.238 因沿用 0.3.237 组件被兼容性检查拒绝，未发布任何安装包。

### v0.3.237 组件兼容发行

正式桌面和 Docker 构建固定 `sponsored-runtime-2026-11-10.1`。归档 manifest 兼容 Core 0.3.237，继续采用独立验签与安装暂存；Mac 归档需先完成 Developer ID 签名和 Apple 公证。配置与打包入口沿用现有接口。

### Intel 已验证产物发布

`publish-intel-installer.yml` 手动接收版本、成功的 `build-installers.yml` run ID 和已复核 DMG SHA-256。先确认构建提交等于对应 desktop tag，再下载该次 Intel 产物、校验版本／架构／提交后缀与字节摘要，将同一包附到 desktop 和 aggregate release。不会重新构建，不替换已有不同摘要的资产；仅移除文件名的构建 SHA 后缀，包内签名、公证和字节保持。脚本接口是 `.github/scripts/promote-intel-installer.py verify-source|publish`，仅供发布 CI 使用，不新增用户 CLI／配置。

## 免费模型组件发版门禁

**下一次直连发版须重新构建五个平台。** Core 已固定 v3 的 Rust 构建输入与依赖审计锁。旧目录中的 `install_only_sdk_lock` 仅供安装。桌面、Docker、SDK 交接和发版检查会拒绝该目录。单独删除这个字段不能让旧包符合新锁。

1. 用目标 Core 提交和匹配两份锁的私库提交，按私库发行手册使用新的专用短期凭据重新封装。构建和签名五个包，完成两个 Mac 包的公证。公仓只接收签名成品。
2. 先在干净安装中关闭回退，验证真实硅基流动请求。按[交付命令](runtime.md#免费-sdk-按契约复用)验签并上传，用输出完整替换 `sponsored_release.json`。新目录不含旧安装锁。
3. 用最终 Core 复核 `PYTHONPATH=src python scripts/verify_release_sdk.py`、依赖审计以及五平台和镜像验收。全部通过后才能打产品标签。此后契约不变时恢复下述复用流程。

2026-12-29 的离线演练直接使用提交中的两份锁，没有在临时目录改写摘要。旧目录固定的五个平台签名包均能按安装规则验签。移除仅安装标记后，五个旧包均因构建输入不匹配被拒。Intel Mac 还验证了旧包原生自检、激活与离线复用，以及打包失败后原安装仍可用。新构建使用合成凭据，覆盖 10 个任务、离线安装、桌面暂存和关闭回退的本地流式请求。正式签名、公证和真实模型验收留在发行阶段。

每次提升 Core 版本，先推送含目标版本的已审查提交，不先打产品标签。默认免费方案使用独立签名 SDK；仅更新 Python 版本、通过插件打包或发起私有 CI，都不能证明 SDK 可用。

1. 首先用目标 Core 验证已固定的五个 SDK。若契约、有效期、来源和依赖审计仍匹配，则复用原包；仅应用版本变化不要求重编格式 2 的 SDK。
2. 如需新包，可在本机检出已审查的私库和 Core 提交，按批准的授权窗口编译五平台、签名并公证两个 Mac 归档。用干净安装的原生组件完成关闭回退的真实模型请求，然后按下节将五个成品传给主仓。此路线不触发私有 Actions。受保护的私库发行流水线是另一个可选来源，不是本机发布的前置条件。
3. 发布已批准的组件资产，提交 `src/openbiliclaw/runtime/sponsored_release.json`。从最终 Core checkout 运行 `PYTHONPATH=src python scripts/verify_release_sdk.py`：五个官方归档的文件和 manifest 摘要、签名、平台、Core 兼容范围、策略有效期、任务合同和 macOS 公证声明全部通过，再发产品标签。使用 `--archives DIR` 可先对同一批包离线验收；原生安装与离线自检仍由 native smoke 覆盖，不发模型请求。

后端聚合、Docker 推镜像、桌面分发及同版本插件更新聚合页均必须过此门禁。单独发不同版本的插件不要求重新签后端 SDK。已发布源标签携带不可变清单；补建组件不会让指向老摘要的 checkout 自动恢复，应通过新修订交付正确的清单，不覆盖旧标签。

## 本地 SDK 输入分支

五个 Rust 归档由私库在本机编译、封装后交付。公共仓的 `sdk-input/<commit>` 是纯数据分支，不运行其中的脚本。发布分支更新目录即可触发 `sponsored-runtime-smoke.yml`：先独立验签全部输入并审计锁文件，再在五个原生系统和两个 Linux 镜像验收。正常应用打包继续从同一组 SHA 固定的归档取件，不读取私库，不接收赞助 Key 或签名私钥。见 [交付命令](runtime.md#免费-sdk-按契约复用)。

## 安全与运维加固

- `packaging/entry.py`：日志查看脚本使用 `shlex.quote` 转义 `log_path` 防止 Shell 注入；主线程注册 `SIGTERM` 清理钩子并统一收口子进程/Tailnet/托管 Ollama/监听套接字回收；托盘服务线程捕获 `BaseException` 并调用 `icon.stop()` 避免僵死图标；支持 `--openbiliclaw-rdt-cli` 隔离受控子进程分发。
- `packaging/openbiliclaw.iss`：增加 `[InstallDelete]` 清理升级残留的 `{app}\sponsored` 目录。
- `scripts/install.ps1`：`Get-PythonExe` 返回真实 `sys.executable` 路径保留 `py -3.11` 选择，并在调用原生 stderr 命令时局部切换 `$ErrorActionPreference = 'Continue'` 后显式检查 `$LASTEXITCODE`。
- 容器与中继部署：`Dockerfile` 切换非 root `USER openbiliclaw`、清理冗余 `/app/.sponsored` 并用 `ProxyHandler({})` 绕过代理健康检查；`docker-compose.yml` / `docker-compose.prebuilt.yml` 默认绑定 `127.0.0.1:8420:8420` 并对齐 `${OPENBILICLAW_VERSION:-latest}`；`docker-compose.https.yml` 为 `curl` 补充 `--noproxy '*'`；`deploy/sponsored-relay/compose.yaml` 补传 `--signature /runtime/sponsored-policy.sig` 并将 `pids_limit` 放宽至 `512`。
