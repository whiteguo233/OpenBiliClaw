import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_installers_link_optional_director_without_enabling_or_probing_it() -> None:
    for path in ("scripts/install.sh", "scripts/install.ps1"):
        source = _read(path)
        assert "Optional recommendation director / Jev filter (disabled by default):" in source
        assert "Configure TOML only after opting in; fully restart the backend." in source
        assert "Jev routes need the configured key environment variable in the backend." in source
        assert "config.md#director" in source
    assert "TOML-only" in _read("docs/agent-install.md")


def test_shell_installers_recommend_same_default_llm_provider() -> None:
    install_sh = _read("scripts/install.sh")
    install_ps1 = _read("scripts/install.ps1")
    config_example = _read("config.example.toml")

    expected_default = "Open the setup wizard for the recommended free Qwen + BGE-M3 option."
    expected_supported = (
        "Supported: deepseek | openai | gemini | claude | openrouter | requesty | "
        "api_route | cheaperinference | opencode_go | openai_compatible"
    )
    # Local Ollama is embedding-only in onboarding (v0.3.177); the chat menu
    # must not offer it, and both shell installers must say so identically.
    retired_supported = (
        "Supported: deepseek | openai | gemini | claude | openrouter | ollama | openai_compatible"
    )

    assert expected_default in install_sh
    assert expected_default in install_ps1
    assert expected_supported in install_sh
    assert expected_supported in install_ps1
    assert retired_supported not in install_sh
    assert retired_supported not in install_ps1
    assert "DeepSeek:   https://platform.deepseek.com/api_keys" in install_sh
    assert "DeepSeek:   https://platform.deepseek.com/api_keys" in install_ps1
    config_lines = {
        line.strip()
        for line in config_example.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert "routing_version = 2" in config_lines
    assert 'default_chain = ["deepseek"]' in config_lines
    assert 'default_chain = ["openai"]' not in config_lines


def test_install_sh_uses_interactive_auto_init_contract() -> None:
    install_sh = _read("scripts/install.sh")

    assert "--interactive-confirm" in install_sh
    assert "--wait-for-extension-cookie" in install_sh
    assert "docker exec -it openbiliclaw-backend openbiliclaw init" not in install_sh


def test_install_ps1_uses_interactive_auto_init_contract() -> None:
    install_ps1 = _read("scripts/install.ps1")

    assert "--interactive-confirm" in install_ps1
    assert "--wait-for-extension-cookie" in install_ps1
    assert "docker exec -it openbiliclaw-backend openbiliclaw init" not in install_ps1


def test_one_line_installers_default_to_lan_accessible_backend() -> None:
    install_sh = _read("scripts/install.sh")
    install_ps1 = _read("scripts/install.ps1")
    bootstrap = _read("scripts/agent_bootstrap.py")

    assert 'HOST="${HOST:-0.0.0.0}"' in install_sh
    assert "HOST             API host  (default: 0.0.0.0)" in install_sh
    assert "Backend bind address. Default: 0.0.0.0" in install_ps1
    assert "if (-not $ApiHost)    { $ApiHost    = '0.0.0.0' }" in install_ps1
    assert 'DEFAULT_HOST = "0.0.0.0"' in bootstrap
    assert "default: 0.0.0.0" in bootstrap


def test_docs_make_auto_init_primary_for_all_install_channels() -> None:
    readme = _read("README.md")
    docker_doc = _read("docs/docker-deployment.md")
    agent_doc = _read("docs/agent-install.md")

    assert "自动运行 init" in readme
    assert "agent_bootstrap.py --mode docker" in docker_doc
    assert "init_complete" in agent_doc
    assert "手动 fallback" in docker_doc


def test_readmes_explain_notarized_macos_installation() -> None:
    readme = _read("README.md")
    readme_en = _read("README_EN.md")

    assert "macOS 签名与公证" in readme
    assert "拖入「应用程序」或其他可写目录" in readme
    assert "Apple 公证" in readme
    assert "xattr -dr com.apple.quarantine" not in readme
    assert "codesign --force" not in readme

    assert "macOS signing and notarization" in readme_en
    assert "drag the app into Applications or another writable folder" in readme_en
    assert "Apple notarization" in readme_en
    assert "xattr -dr com.apple.quarantine" not in readme_en
    assert "codesign --force" not in readme_en


def test_docker_docs_promote_human_one_line_installer_contract() -> None:
    install_sh = _read("scripts/install.sh")
    docker_doc = _read("docs/docker-deployment.md")

    assert "MODE=docker curl -fsSL .../install.sh | bash" in install_sh
    assert "MODE=docker curl -fsSL https://raw.githubusercontent.com" in docker_doc
    assert (
        "human Docker one-line installer asks language first, then the same LLM provider"
        in docker_doc
    )
    assert "http://ollama:11434/v1" in docker_doc
    assert "127.0.0.1:8420/api/bilibili/cookie" in docker_doc
    assert "init` 是 v0.3.20+ 的交互式向导" not in docker_doc
    assert "在 Docker 里跑时也会弹一个交互式问题" not in docker_doc
    assert "写到 `[llm.openai]` 同段" not in docker_doc


def test_install_contract_blocks_init_when_ai_service_checks_fail() -> None:
    install_sh = _read("scripts/install.sh")
    install_ps1 = _read("scripts/install.ps1")
    agent_doc = _read("docs/agent-install.md")
    docker_doc = _read("docs/docker-deployment.md")
    cli_doc = _read("docs/modules/cli.md")

    assert "service_check_failed" in install_sh
    assert "service_check_failed" in install_ps1
    assert "AI service check failed before init" in install_sh
    assert "AI service check failed before init" in install_ps1
    assert "status=service_check_failed" in agent_doc
    assert "global LLM instance chain or embedding service failed" in agent_doc
    assert "service_check_failed" in docker_doc
    assert "service_check_failed" in cli_doc


def test_human_installers_run_full_terminal_wizard_before_init() -> None:
    install_sh = _read("scripts/install.sh")
    install_ps1 = _read("scripts/install.ps1")
    bootstrap = _read("scripts/agent_bootstrap.py")
    agent_doc = _read("docs/agent-install.md")

    assert "--interactive-confirm" in install_sh
    assert "--interactive-confirm" in install_ps1
    assert "human_install_choices_set" in bootstrap
    assert "human one-line installer asks language first, then LLM provider" in agent_doc
    assert "openai_compatible" in bootstrap
    assert "GetPassWarning" in bootstrap


def test_agent_install_llm_menu_numbering_matches_current_options() -> None:
    doc = _read("docs/agent-install.md")

    assert "Present **eleven top-level options**" in doc
    assert "Present **three top-level options**" not in doc
    assert 'is folded into "Advanced" further down' not in doc
    assert "**Hardware caveat for local Ollama**" in doc
    assert (
        "#### Options 3-11 (OpenAI 官方 / Gemini / Claude / OpenRouter / "
        "OrcaRouter / Requesty / API Route / Cheaper Inference / OpenCode Go)"
    ) in doc
    assert "#### Option 2 (OpenAI 官方 / Gemini / Claude / OpenRouter)" not in doc


def test_cli_module_docs_show_current_init_llm_menu() -> None:
    doc = _read("docs/modules/cli.md")
    bootstrap = _read("scripts/agent_bootstrap.py")

    assert "1   DeepSeek 官方 ★默认推荐" in doc
    assert "2   ★ 第二推荐 — 中转站 / OpenAI 协议兼容服务" in doc
    assert "3   OpenAI 官方" in doc
    assert "Tip:不确定就选 1 (DeepSeek)" in doc
    assert "请输入序号或名称（默认 1=DeepSeek） [1]:" in doc
    assert "1   本地 Ollama bge-m3 ★默认推荐" in doc
    assert "3   暂不启用 embedding" in doc
    assert "不会跟随主 LLM" in doc
    assert "| 1 | 本地 Ollama，自动探测 + 拉取 `bge-m3` |" in doc
    assert "Ollama 排第一" not in doc
    assert "1) 跟随你刚才选的 LLM" not in doc
    assert "跟随主 provider（默认）" not in doc
    assert "User picked OpenAI 官方 (option 2 in agent-install.md)" not in bootstrap


def test_backend_tag_workflow_only_updates_aggregate_release() -> None:
    workflow = _read(".github/workflows/release-backend.yml")
    docs_index = _read("docs/index.md")
    extension_doc = _read("docs/modules/extension.md")

    assert "backend-v*" in workflow
    assert "Validate Backend Source Tag" in workflow
    assert "Verify backend version matches source tag" in workflow
    assert "Update aggregate latest release" in workflow
    assert "CHANNEL: backend" in workflow
    assert ".github/scripts/sync-aggregate-release.sh" in workflow
    assert "softprops/action-gh-release" not in workflow
    assert "upload-artifact" not in workflow
    assert "Build backend release archive" not in workflow
    assert "Publish backend release" not in workflow

    assert "`openbiliclaw-v*` 聚合页" in docs_index
    assert "维护者通道仍保留 `extension-v*` / `desktop-v*` / `backend-v*`" in docs_index
    assert "后端源码更新仍只通过 `backend-v*` tag 标记" in extension_doc
    assert "桌面安装包仍由 `desktop-v*` workflow 构建" in extension_doc


def test_ollama_bundled_dockerfile_retries_model_pull_before_verification() -> None:
    dockerfile = _read("docker/ollama-bundled.Dockerfile")
    run_block = dockerfile.split("RUN set -eux;", maxsplit=1)[1].split(
        "COPY docker/seed-bge-m3.sh", maxsplit=1
    )[0]

    assert "start_ollama()" in run_block
    assert 'ollama serve & pid="$!"' in run_block
    assert 'model_blob="/root/.ollama/models/blobs/sha256-${BGE_M3_MODEL_DIGEST}"' in run_block
    assert 'until start_ollama && ollama pull bge-m3 && [ -f "$model_blob" ]; do' in run_block
    assert "attempts=$((attempts + 1))" in run_block
    assert "find /root/.ollama/models" in run_block

    between_pull_and_verify = run_block[
        run_block.index("ollama pull bge-m3") : run_block.index(
            "cp -a /root/.ollama/models/blobs /opt/bge-m3-seed/blobs"
        )
    ]
    assert 'kill "$pid"' not in between_pull_and_verify


def test_installers_can_clone_code_into_existing_packaged_data_root() -> None:
    install_sh = _read("scripts/install.sh")
    install_ps1 = _read("scripts/install.ps1")
    bootstrap = _read("scripts/agent_bootstrap.py")

    assert "is_user_data_only_dir" in install_sh
    assert "clone_into_user_data_root" in install_sh
    assert "Test-UserDataOnlyRoot" in install_ps1
    assert "Clone-IntoUserDataRoot" in install_ps1
    assert "_is_user_data_only_root" in bootstrap


def test_install_ps1_captures_git_clone_stderr_before_exit_code_check() -> None:
    install_ps1 = _read("scripts/install.ps1")

    # Windows PowerShell 5.1 can terminate a script with
    # $ErrorActionPreference=Stop when git writes normal progress to stderr.
    # Keep both clone paths behind the same guarded invocation so a successful
    # clone reaches bootstrap and a failed clone still exposes Git diagnostics.
    assert "function Invoke-GitClone" in install_ps1
    assert (
        "git clone --branch $CloneBranch --depth 1 $CloneRepoUrl $Destination "
        "2> $cloneStderrLog | Out-Host"
    ) in install_ps1
    assert "$cloneExitCode = $LASTEXITCODE" in install_ps1
    assert install_ps1.count("Invoke-GitClone $RepoUrl $Branch") == 2
    assert "Windows PowerShell 5.1 treats native stderr as a terminating error" in install_ps1


def test_install_ps1_starts_with_utf8_bom() -> None:
    # `install.ps1` declares `#requires -Version 5.1`. Windows PowerShell 5.1
    # (the default shell on Win10/11) decodes a BOM-less script with the system
    # ANSI/GBK codepage, corrupting the Chinese comments and here-string
    # boundaries and producing dozens of parse errors. A UTF-8 BOM is what makes
    # 5.1 read the file as UTF-8 (issue #157).
    raw = (ROOT / "scripts" / "install.ps1").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), (
        "scripts/install.ps1 must start with a UTF-8 BOM so Windows PowerShell "
        "5.1 decodes it as UTF-8, not ANSI/GBK."
    )


# Legitimate PowerShell scope / provider qualifiers that may appear as `$name:`
# inside double-quoted strings (e.g. `$env:PATH`, `$script:ReuseFrom`).
_PS_SCOPE_PROVIDERS = {
    "env",
    "variable",
    "function",
    "alias",
    "global",
    "local",
    "script",
    "private",
    "using",
    "workflow",
}


def test_install_ps1_has_no_bare_variable_colon_in_double_quotes() -> None:
    install_ps1 = _read("scripts/install.ps1")

    # In a double-quoted PowerShell string, `$name:` is parsed as a
    # scope/provider-qualified reference (like `$env:PATH`). When `name` is a
    # plain variable the `:` is followed by a non-name character and the whole
    # script fails to parse with "Variable reference is not valid" — the exact
    # breakage from issue #157. `${InstallDir}:` (braced) is the correct
    # escaping; `$env:` / `$script:` and a backtick-escaped `` `$name `` are
    # legitimate and must stay allowed.
    for match in re.finditer(r"\$([A-Za-z_][A-Za-z0-9_]*):", install_ps1):
        name = match.group(1)
        escaped = install_ps1[match.start() - 1 : match.start()] == "`"
        assert name in _PS_SCOPE_PROVIDERS or escaped, (
            f"scripts/install.ps1 has a bare `$name:` variable reference at "
            f"offset {match.start()}; use `${{{name}}}:` in double-quoted strings."
        )
