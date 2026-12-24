#requires -Version 5.1
<#
.SYNOPSIS
    OpenBiliClaw one-command installer for native Windows (PowerShell).

.DESCRIPTION
    Mirrors scripts/install.sh for users on native Windows who do NOT
    want to use Docker or WSL2. Clones the repo, installs Python deps
    via uv (preferred) or pip+venv, runs the bootstrap helper, and
    prints the same status block install.sh emits so an AI coding agent
    (Claude Code, Codex, Cursor, OpenClaw, etc.) can drive the rest of
    the install with no shell-style ambiguity.

.PARAMETER InstallDir
    Target directory. Default: $env:USERPROFILE\OpenBiliClaw

.PARAMETER ReuseFrom
    Path to an existing OpenBiliClaw checkout whose API keys + Bilibili
    cookie should be reused. When unset, the script auto-detects under
    common locations. Pass an empty string to disable auto-detect.

.PARAMETER Branch
    Git branch to clone. Default: main

.PARAMETER Port
    Backend API port. Default: 8420

.PARAMETER ApiHost
    Backend bind address. Default: 0.0.0.0

.PARAMETER Mode
    Bootstrap mode. Default: "local" (no Docker on Windows by design;
    pass --mode docker only if Docker Desktop is configured).

.PARAMETER SkipStart
    When present, agent_bootstrap.py prepares the install but does not
    start the backend. Useful for CI pre-bake.

.EXAMPLE
    # PowerShell 5.1 (Win10/Win11 default) needs the TLS 1.2 prefix —
    # GitHub no longer accepts TLS 1.0/1.1, which is what PS 5.1 picks.
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    iwr https://raw.githubusercontent.com/whiteguo233/OpenBiliClaw/main/scripts/install.ps1 -UseBasicParsing | iex

.EXAMPLE
    # PowerShell 7+ — TLS 1.2 is already the default, no prefix needed.
    iwr https://raw.githubusercontent.com/whiteguo233/OpenBiliClaw/main/scripts/install.ps1 -UseBasicParsing | iex

.EXAMPLE
    $env:INSTALL_DIR = "$env:USERPROFILE\obc"
    iwr <url> -UseBasicParsing | iex
#>

[CmdletBinding()]
param(
    [string] $InstallDir = $env:INSTALL_DIR,
    [string] $ReuseFrom  = $env:REUSE_FROM,
    [string] $Branch     = $env:OPENBILICLAW_BRANCH,
    [int]    $Port       = 0,
    [string] $ApiHost    = $env:HOST,
    [string] $Mode       = $env:MODE,
    [switch] $SkipStart
)

$ErrorActionPreference = 'Stop'

# Force TLS 1.2 for any HTTP calls. PowerShell 5.1 (the default on
# Windows 10/11 without manual upgrade) defaults to TLS 1.0/1.1 + SSL3,
# but GitHub.com / pypi.org / raw.githubusercontent.com require TLS 1.2+.
# Without this, Invoke-WebRequest / git-https handshakes fail with
# misleading messages like "underlying connection was closed".
try {
    [Net.ServicePointManager]::SecurityProtocol = `
        [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch {
    # Older .NET (pre-4.5) won't have Tls12 — nothing we can do, but most
    # PS 5.1 installs ship .NET 4.6+ so this almost never triggers.
}

function Add-LocalNoProxy {
    $parts = @()
    foreach ($name in @('NO_PROXY', 'no_proxy')) {
        $raw = [Environment]::GetEnvironmentVariable($name, 'Process')
        if ($raw) {
            foreach ($part in ($raw -split ',')) {
                $value = $part.Trim()
                if ($value -and -not $parts.Contains($value)) {
                    $parts += $value
                }
            }
        }
    }
    foreach ($hostName in @('localhost', '127.0.0.1', '::1')) {
        if (-not $parts.Contains($hostName)) {
            $parts += $hostName
        }
    }
    $value = ($parts -join ',')
    $env:NO_PROXY = $value
    $env:no_proxy = $value
}

Add-LocalNoProxy

# -----------------------------------------------------------------------------
# Defaults

$DefaultRepoUrl    = 'https://github.com/whiteguo233/OpenBiliClaw.git'
$DefaultBranch     = 'main'
$DefaultInstallDir = Join-Path $env:USERPROFILE 'OpenBiliClaw'
$CandidateSources  = @(
    Join-Path $env:USERPROFILE 'workspace\OpenBiliClaw'
    Join-Path $env:USERPROFILE 'OpenBiliClaw'
    Join-Path $env:USERPROFILE 'projects\OpenBiliClaw'
    Join-Path $env:USERPROFILE 'code\OpenBiliClaw'
)

if (-not $InstallDir) { $InstallDir = $DefaultInstallDir }
if (-not $Branch)     { $Branch     = if ($env:OPENBILICLAW_BRANCH) { $env:OPENBILICLAW_BRANCH } else { $DefaultBranch } }
if ($Port -le 0)      { $Port       = if ($env:PORT) { [int]$env:PORT } else { 8420 } }
if (-not $ApiHost)    { $ApiHost    = '0.0.0.0' }
if (-not $Mode)       { $Mode       = 'local' }   # native Windows defaults to local, not docker
$RepoUrl = if ($env:OPENBILICLAW_REPO_URL) { $env:OPENBILICLAW_REPO_URL } else { $DefaultRepoUrl }

# Distinguish "user explicitly set ReuseFrom='' to disable" vs "not passed".
$ReuseExplicit = $PSBoundParameters.ContainsKey('ReuseFrom') -or ($null -ne $env:REUSE_FROM)

# -----------------------------------------------------------------------------
# Logging helpers

function Write-LogLine([string]$Color, [string]$Message) {
    Write-Host -NoNewline -ForegroundColor $Color '[openbiliclaw] '
    Write-Host $Message
}
function Log-Info  { param($m) Write-LogLine 'Cyan'   $m }
function Log-OK    { param($m) Write-LogLine 'Green'  $m }
function Log-Warn  { param($m) Write-LogLine 'Yellow' $m }
function Log-Err   { param($m) Write-LogLine 'Red'    $m }

# -----------------------------------------------------------------------------
# Prerequisites

function Require-Command([string]$Name, [string]$Hint) {
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        Log-Err "Missing required command: $Name"
        if ($Hint) { Log-Err "  $Hint" }
        exit 1
    }
}

function Get-PythonExe {
    foreach ($candidate in @('python', 'python3', 'py')) {
        $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
        if ($cmd) {
            $probeAttempts = if ($candidate -eq 'py') {
                @(
                    @('-3.11', '-c', 'import sys; print(sys.version_info[0], sys.version_info[1], sys.executable)'),
                    @('-3', '-c', 'import sys; print(sys.version_info[0], sys.version_info[1], sys.executable)')
                )
            } else {
                @(
                    @('-c', 'import sys; print(sys.version_info[0], sys.version_info[1], sys.executable)')
                )
            }
            $prevEap = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            try {
                foreach ($probeArgs in $probeAttempts) {
                    $version = $null
                    try {
                        $version = & $cmd @probeArgs 2>$null
                    } catch {
                        continue
                    }
                    if ($LASTEXITCODE -ne 0 -or -not $version) { continue }
                    $line = ($version | Select-Object -First 1).ToString().Trim()
                    # Python prints 'major minor executable' (whitespace-separated) — using
                    # print(...) instead of an f-string avoids a PS 5.1 quoting bug where
                    # inner double-quotes / { } get stripped before reaching python.exe.
                    $parts = $line -split '\s+', 3
                    if ($parts.Count -lt 2) { continue }
                    $major = [int]$parts[0]; $minor = [int]$parts[1]
                    if (($major -gt 3) -or ($major -eq 3 -and $minor -ge 11)) {
                        # Resolve the real python.exe path from sys.executable so `py -3.11`
                        # never drops `-3.11` and falls back to an older default interpreter.
                        if ($parts.Count -ge 3 -and $parts[2] -and (Test-Path -LiteralPath $parts[2].Trim())) {
                            return $parts[2].Trim()
                        }
                        return $cmd.Path
                    }
                }
            } finally {
                $ErrorActionPreference = $prevEap
            }
        }
    }
    Log-Err 'Python 3.11+ is required.'
    Log-Err '  Install from https://www.python.org/downloads/  (check "Add python.exe to PATH" during install)'
    exit 1
}

# -----------------------------------------------------------------------------
# Source discovery (auto-reuse existing install)

function Detect-ReuseSource {
    if ($ReuseExplicit) {
        if ($ReuseFrom) { Log-Info "REUSE_FROM explicitly set to $ReuseFrom" }
        else            { Log-Info 'REUSE_FROM explicitly set to empty — skipping auto-detection.' }
        return
    }
    foreach ($cand in $CandidateSources) {
        if ($cand -ieq $InstallDir) { continue }
        if (-not (Test-Path $cand -PathType Container)) { continue }
        $hasConfig = Test-Path (Join-Path $cand 'config.toml')
        $hasCookie = Test-Path (Join-Path $cand 'data\bilibili_cookie.json')
        if ($hasConfig -or $hasCookie) {
            $script:ReuseFrom = $cand
            Log-Info "Found existing OpenBiliClaw at $ReuseFrom — will reuse API keys and cookie."
            return
        }
    }
}

# -----------------------------------------------------------------------------
# Checkout: clone or update existing

function Test-UserDataOnlyRoot([string]$Path) {
    if (-not (Test-Path $Path -PathType Container)) { return $false }
    $allowed = @('config.toml', 'config.local.toml', 'data', 'logs', 'openbiliclaw.lock')
    $entries = @(Get-ChildItem -LiteralPath $Path -Force | Where-Object { $_.Name -ne '.DS_Store' })
    if ($entries.Count -eq 0) { return $false }
    foreach ($entry in $entries) {
        if (-not $allowed.Contains($entry.Name)) { return $false }
    }
    return $true
}

function Invoke-GitClone([string]$CloneRepoUrl, [string]$CloneBranch, [string]$Destination) {
    $cloneStderrLog = [IO.Path]::GetTempFileName()
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        # Windows PowerShell 5.1 treats native stderr as a terminating error
        # when $ErrorActionPreference is Stop. Git writes normal clone progress
        # to stderr, so switch locally to Continue and inspect LASTEXITCODE (issue #177).
        git clone --branch $CloneBranch --depth 1 $CloneRepoUrl $Destination 2> $cloneStderrLog | Out-Host
        $cloneExitCode = $LASTEXITCODE
        if ($cloneExitCode -ne 0 -and (Test-Path -LiteralPath $cloneStderrLog)) {
            Get-Content -LiteralPath $cloneStderrLog -ErrorAction SilentlyContinue |
                ForEach-Object { if ($_) { Log-Err $_ } }
        }
        return [int]$cloneExitCode
    } finally {
        $ErrorActionPreference = $prevEap
        Remove-Item -LiteralPath $cloneStderrLog -Force -ErrorAction SilentlyContinue
    }
}

function Clone-IntoUserDataRoot {
    $parent = Split-Path $InstallDir -Parent
    if ($parent -and -not (Test-Path $parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    $tmp = Join-Path $parent ("openbiliclaw-clone." + [Guid]::NewGuid().ToString('N'))
    Log-Info "Target contains existing user data only; cloning source into $InstallDir without touching config/data/logs."
    $cloneExitCode = Invoke-GitClone $RepoUrl $Branch $tmp
    if ($cloneExitCode -ne 0) {
        if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue }
        Log-Err 'git clone failed.'
        exit 1
    }
    foreach ($entry in Get-ChildItem -LiteralPath $tmp -Force) {
        $dest = Join-Path $InstallDir $entry.Name
        if (Test-Path $dest) {
            Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
            Log-Err "Cannot merge checkout into ${InstallDir}: destination exists: $dest"
            exit 1
        }
        Move-Item -LiteralPath $entry.FullName -Destination $InstallDir
    }
    Remove-Item -Force $tmp -ErrorAction SilentlyContinue
}

function Ensure-Checkout {
    $hasPyproject = Test-Path (Join-Path $InstallDir 'pyproject.toml')
    $hasExample   = Test-Path (Join-Path $InstallDir 'config.example.toml')

    if ($hasPyproject -and $hasExample) {
        Log-Info "Using existing checkout at $InstallDir"
        # Auto-update when safe: clean working tree + fast-forward available.
        if (Test-Path (Join-Path $InstallDir '.git')) {
            try {
                Push-Location $InstallDir
                git fetch --quiet origin $Branch 2>$null | Out-Null
                if ($LASTEXITCODE -ne 0) {
                    Log-Warn 'git fetch failed; skipping update check.'
                    return
                }
                $local  = (git rev-parse HEAD 2>$null).Trim()
                $remote = (git rev-parse "origin/$Branch" 2>$null).Trim()
                if (-not $local -or -not $remote -or $local -eq $remote) { return }
                $behind = (git rev-list --count "$local..$remote" 2>$null).Trim()
                $dirty  = git status --porcelain 2>$null
                if ($dirty) {
                    # `uv sync` / `npm ci` during install rewrite uv.lock and
                    # extension/package-lock.json, leaving the tree "dirty" and
                    # permanently blocking auto-update — users got stranded on
                    # weeks-old code (e.g. v0.3.89) without noticing. If the ONLY
                    # dirty paths are these regenerated lockfiles, discard them
                    # (the dependency step rebuilds them) and update anyway.
                    $nonLock = git status --porcelain 2>$null |
                        Where-Object { $_ -notmatch '\s(uv\.lock|extension/package-lock\.json)$' }
                    if (-not $nonLock) {
                        Log-Info 'Local changes are only regenerated lockfiles (uv.lock / package-lock.json) — resetting and updating…'
                        # Reset each present lockfile independently: a single
                        # `git checkout -- a b` aborts if any pathspec is missing
                        # (older checkouts lack package-lock.json).
                        foreach ($lf in @('uv.lock', 'extension/package-lock.json')) {
                            git cat-file -e "HEAD:$lf" 2>$null
                            if ($LASTEXITCODE -eq 0) { git checkout HEAD -- $lf 2>$null | Out-Null }
                        }
                        $prevPullEap = $ErrorActionPreference
                        $ErrorActionPreference = 'Continue'
                        try {
                            git pull --ff-only --quiet origin $Branch 2>&1 | Out-Null
                            $pullRc = $LASTEXITCODE
                        } finally {
                            $ErrorActionPreference = $prevPullEap
                        }
                        if ($pullRc -eq 0) {
                            Log-OK "✓ Updated to $((git rev-parse --short HEAD).Trim())"
                        } else {
                            Log-Warn 'git pull failed after resetting lockfiles; keeping current checkout.'
                        }
                        return
                    }
                    # Genuine local edits: make the stale-version risk impossible
                    # to miss (a quiet one-line skip is why people ran old code).
                    $curLine = git show 'HEAD:pyproject.toml' 2>$null | Select-String '^version = "(.*)"' | Select-Object -First 1
                    $newLine = git show ("origin/{0}:pyproject.toml" -f $Branch) 2>$null | Select-String '^version = "(.*)"' | Select-Object -First 1
                    $curVer = if ($curLine) { $curLine.Matches.Groups[1].Value } else { '?' }
                    $newVer = if ($newLine) { $newLine.Matches.Groups[1].Value } else { '?' }
                    Log-Warn '──────────────────────────────────────────────────────────────'
                    Log-Warn "⚠  NOT updated: checkout is $behind commits behind origin/$Branch and has local edits."
                    Log-Warn "   Version v$curVer -> latest v$newVer; continuing will run OLD code."
                    Log-Warn '   Locally modified files:'
                    git status --porcelain 2>$null | ForEach-Object { Log-Warn "     $_" }
                    Log-Warn "   Update (keep your edits): cd $InstallDir; git stash; git pull --ff-only; git stash pop"
                    Log-Warn "   Or let the installer do it (auto git stash first): `$env:FORCE_UPDATE='1'; then rerun the install command"
                    Log-Warn '──────────────────────────────────────────────────────────────'
                    if ($env:FORCE_UPDATE -eq '1') {
                        Log-Info 'FORCE_UPDATE=1 -> stashing local changes and updating…'
                        $prevPullEap = $ErrorActionPreference
                        $ErrorActionPreference = 'Continue'
                        try {
                            git stash push -u -m 'install.ps1 auto-stash before update' 2>$null | Out-Null
                            git pull --ff-only --quiet origin $Branch 2>&1 | Out-Null
                            $pullRc = $LASTEXITCODE
                        } finally {
                            $ErrorActionPreference = $prevPullEap
                        }
                        if ($pullRc -eq 0) {
                            Log-OK "✓ Updated to $((git rev-parse --short HEAD).Trim())"
                            $prevPopEap = $ErrorActionPreference
                            $ErrorActionPreference = 'Continue'
                            try {
                                git stash pop 2>$null | Out-Null
                                $popRc = $LASTEXITCODE
                            } finally {
                                $ErrorActionPreference = $prevPopEap
                            }
                            if ($popRc -ne 0) {
                                Log-Warn "  Your edits are saved in git stash but auto-restore hit a conflict — run 'cd $InstallDir; git stash pop' to resolve."
                            }
                        } else {
                            Log-Warn "Auto-update failed; checkout unchanged (edits preserved in git stash — 'git stash pop' to restore)."
                        }
                    }
                    return
                }
                Log-Info "Updating existing checkout: $behind commits behind origin/$Branch — pulling…"
                $prevPullEap = $ErrorActionPreference
                $ErrorActionPreference = 'Continue'
                try {
                    git pull --ff-only --quiet origin $Branch 2>&1 | Out-Null
                    $pullRc = $LASTEXITCODE
                } finally {
                    $ErrorActionPreference = $prevPullEap
                }
                if ($pullRc -eq 0) {
                    $sha = (git rev-parse --short HEAD).Trim()
                    Log-OK "✓ Updated to $sha"
                } else {
                    Log-Warn 'git pull failed (non-fast-forward?); keeping current checkout.'
                    Log-Warn "  Force fresh install: Remove-Item -Recurse -Force $InstallDir ; rerun this installer"
                }
            } finally {
                Pop-Location
            }
        }
        return
    }

    if ((Test-Path $InstallDir) -and ((Get-ChildItem -Path $InstallDir -Force | Measure-Object).Count -gt 0)) {
        if (Test-UserDataOnlyRoot $InstallDir) {
            Clone-IntoUserDataRoot
            return
        }
        Log-Err "Target directory is not empty and not an OpenBiliClaw checkout: $InstallDir"
        Log-Err 'Set $env:INSTALL_DIR to an empty/non-existent path, or remove the existing one first.'
        exit 1
    }

    $parent = Split-Path $InstallDir -Parent
    if ($parent -and -not (Test-Path $parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    Log-Info "Cloning $RepoUrl (branch $Branch) into $InstallDir"
    $cloneExitCode = Invoke-GitClone $RepoUrl $Branch $InstallDir
    if ($cloneExitCode -ne 0) { Log-Err 'git clone failed.'; exit 1 }
}

# -----------------------------------------------------------------------------
# Run bootstrap

$script:BootstrapLog = ''
function Cleanup-BootstrapLog {
    if ($script:BootstrapLog -and (Test-Path $script:BootstrapLog)) {
        Remove-Item -Force $script:BootstrapLog -ErrorAction SilentlyContinue
    }
}

function Invoke-Bootstrap([string]$PythonExe) {
    $bootstrap = Join-Path $InstallDir 'scripts\agent_bootstrap.py'
    if (-not (Test-Path $bootstrap)) {
        Log-Err "Bootstrap script missing: $bootstrap"
        Log-Err "Your checkout may be stale — cd $InstallDir; git pull and retry."
        exit 1
    }
    $bootstrapArgs = @(
        '--project-dir', $InstallDir
        '--mode',        $Mode
        '--host',        $ApiHost
        '--port',        "$Port"
    )
    if ($ReuseFrom) { $bootstrapArgs += '--reuse-from'; $bootstrapArgs += $ReuseFrom }
    if ($SkipStart) { $bootstrapArgs += '--skip-start' }
    if (-not $env:OPENBILICLAW_NONINTERACTIVE -and -not $env:CI) {
        $bootstrapArgs += '--interactive-confirm'
        $bootstrapArgs += '--wait-for-extension-cookie'
    }

    $script:BootstrapLog = [IO.Path]::GetTempFileName()
    Log-Info "Running bootstrap: $PythonExe $bootstrap $($bootstrapArgs -join ' ')"

    # Windows PowerShell 5.1 turns any native stderr line piped through `2>&1`
    # into a terminating ErrorRecord when $ErrorActionPreference is 'Stop'.
    # Temporarily relax to 'Continue' and check $LASTEXITCODE explicitly.
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $PythonExe $bootstrap @bootstrapArgs 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $script:BootstrapLog
        $rc = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($rc -ne 0) {
        Log-Err "Bootstrap exited with code $rc."
        Log-Err "The log above contains [bootstrap] lines and BOOTSTRAP_STATUS JSON events; the 'error' event tells you which step failed."
        Log-Err 'Once the underlying issue is fixed, re-run this installer.'
        exit $rc
    }
}

# -----------------------------------------------------------------------------
# Status block (parsed from agent_bootstrap.py's BOOTSTRAP_STATUS lines)

function Print-InstallSummary([string]$PythonExe) {
    $parser = @'
import json
import sys
from pathlib import Path
log_path, install_dir, port, host, reuse_from = sys.argv[1:6]
final = None
for raw in Path(log_path).read_text(encoding="utf-8", errors="replace").splitlines():
    marker = "BOOTSTRAP_STATUS:"
    if marker in raw:
        try:
            final = json.loads(raw.split(marker, 1)[1].strip())
        except json.JSONDecodeError:
            pass
if final is None:
    print("STATUS=unknown")
    print("HEALTH_URL=")
    print("MISSING=")
    sys.exit(0)
details = final.get("details") or {}
missing = details.get("missing") or []
init_decisions = details.get("init_decisions") or {}
decision_missing = init_decisions.get("missing") or []
xhs_flag = ((init_decisions.get("xhs") or {}).get("flag") or "")
douyin_flag = ((init_decisions.get("douyin") or {}).get("flag") or "")
youtube_flag = ((init_decisions.get("youtube") or {}).get("flag") or "")
service_checks = details.get("service_checks") or {}
service_failed = service_checks.get("failed") or []
service_errors = []
services = service_checks.get("services") or {}
for name in service_failed:
    item = services.get(name) or {}
    provider = str(item.get("provider") or "").strip()
    model = str(item.get("model") or "").strip()
    error = str(item.get("error") or "").strip()
    label = name
    if provider:
        label += f"({provider}{('/' + model) if model else ''})"
    if error:
        label += f": {error}"
    service_errors.append(label)
print(f"STATUS={final.get('status', 'unknown')}")
print(f"HEALTH_URL={details.get('health_url', '')}")
print(f"MISSING={','.join(missing)}")
print(f"DECISIONS={','.join(decision_missing)}")
print(f"XHS_FLAG={xhs_flag}")
print(f"DOUYIN_FLAG={douyin_flag}")
print(f"YOUTUBE_FLAG={youtube_flag}")
print(f"SERVICE_FAILED={','.join(service_failed)}")
print(f"SERVICE_ERRORS={' | '.join(service_errors)}")
'@
    # PS 5.1 (Windows 10/11 default) lacks the ?? null-coalescing operator
    # — that's a PS 7+ feature. Use a defensive fallback instead.
    $reuseArg = if ($null -ne $ReuseFrom) { $ReuseFrom } else { '' }
    $summary = & $PythonExe -c $parser $script:BootstrapLog $InstallDir "$Port" $ApiHost $reuseArg

    $status = ''; $healthUrl = ''; $missing = ''; $decisions = ''; $xhsFlag = ''; $douyinFlag = ''; $youtubeFlag = ''; $serviceFailed = ''; $serviceErrors = ''
    foreach ($line in $summary -split "`r?`n") {
        if ($line -like 'STATUS=*')     { $status    = $line.Substring(7) }
        elseif ($line -like 'HEALTH_URL=*') { $healthUrl = $line.Substring(11) }
        elseif ($line -like 'MISSING=*')    { $missing   = $line.Substring(8) }
        elseif ($line -like 'DECISIONS=*')  { $decisions = $line.Substring(10) }
        elseif ($line -like 'XHS_FLAG=*')   { $xhsFlag   = $line.Substring(9) }
        elseif ($line -like 'DOUYIN_FLAG=*') { $douyinFlag = $line.Substring(12) }
        elseif ($line -like 'YOUTUBE_FLAG=*') { $youtubeFlag = $line.Substring(13) }
        elseif ($line -like 'SERVICE_FAILED=*') { $serviceFailed = $line.Substring(15) }
        elseif ($line -like 'SERVICE_ERRORS=*') { $serviceErrors = $line.Substring(15) }
    }
    if (-not $xhsFlag) { $xhsFlag = '--no-xhs' }
    if (-not $douyinFlag) { $douyinFlag = '--no-douyin' }
    if (-not $youtubeFlag) { $youtubeFlag = '--no-youtube' }
    if (-not $healthUrl) {
        if ($ApiHost -in @('0.0.0.0', '::', '[::]')) {
            $healthUrl = "http://127.0.0.1:$Port/api/health"
        } else {
            $healthUrl = "http://${ApiHost}:$Port/api/health"
        }
    }

    # v0.3.20: distinguish "only B站 cookie missing" (the expected state for
    # users on the recommended browser-extension auto-sync path) from
    # "still need an LLM key". The yellow + "partial / credentials still
    # missing" wording on the cookie-only case used to read like an
    # install failure to users.
    $missingOnlyCookie = ($missing -eq 'bilibili.cookie')

    Write-Host ''
    Write-Host '================================================================'
    Write-Host ' OpenBiliClaw ' -NoNewline
    if ($status -eq 'complete') {
        Write-Host 'install complete' -ForegroundColor Green
    } elseif ($status -eq 'needs_decisions') {
        Write-Host 'backend ready - waiting for init choices' -ForegroundColor Green
    } elseif ($status -eq 'service_check_failed') {
        Write-Host 'backend ready - AI service check failed before init' -ForegroundColor Yellow
    } elseif ($missingOnlyCookie) {
        Write-Host 'backend ready - waiting for browser extension to sync B站 Cookie' -ForegroundColor Green
    } elseif ($missing) {
        Write-Host 'install partial (credentials still missing)' -ForegroundColor Yellow
    } else {
        Write-Host "install status: $status" -ForegroundColor Yellow
    }
    Write-Host '================================================================'
    Write-Host "Status:      $status"
    Write-Host "Checkout:    $InstallDir"
    if ($ReuseFrom) {
        Write-Host "Reused from: $ReuseFrom"
        if ($missing -like '*bilibili.cookie (stale*') {
            # The backend's live probe REJECTED the reused cookie — confirmed
            # stale, not the generic "not validated" disclaimer below
            # (init-progress spec Phase 3).
            Write-Host '             [x] 复用的 B站 Cookie 已失效（后端实测校验未通过）。' -ForegroundColor Yellow
            Write-Host '                 请在浏览器重新登录 bilibili.com，安装/打开扩展让它自动'
            Write-Host '                 同步新 Cookie；或用 --bilibili-cookie 手动更新后重跑 bootstrap。'
            Write-Host '                 Agents: the reused cookie FAILED live validation -'
            Write-Host '                 ask the user to re-login before running init.'
        } else {
            Write-Host '             [i] Reused API keys / B站 cookie are NOT validated.'
            Write-Host '                 B站 cookies expire within weeks; if the previous'
            Write-Host '                 install''s cookie is stale, init will silently'
            Write-Host '                 return 0 history items and the soul profile will'
            Write-Host '                 be hollow. Agents: surface this reuse to the user'
            Write-Host '                 (HARD RULE 4 in docs/agent-install.md) before'
            Write-Host '                 proceeding - do not skip the cookie question just'
            Write-Host '                 because the file already exists.'
            Write-Host '                 To skip auto-reuse and supply fresh credentials:'
            Write-Host '                 install.ps1 -ReuseFrom ""'
        }
    }
    Write-Host "Health URL:  $healthUrl"
    Write-Host 'Phone:       Web / extension Mobile - LAN / Tailscale / public QR'
    Write-Host 'Remote API:  Access password is off on fresh installs. Enable it in local Web Settings > General for remote access.'
    Write-Host '             Phone camera opens Web; App Scan to connect imports the backend.'
    if ($healthUrl) {
        $setupUrl = $healthUrl -replace '/api/health$', '/setup/'
        Write-Host "Setup wizard: $setupUrl"
        Write-Host '             (open in a browser to configure LLM / embedding and'
        Write-Host '              run prerequisite checks - same guided page as the desktop app)'
        Write-Host 'Free models: choose Qwen3-8B or Qwen3.5-4B + BGE-M3 in the setup wizard.'
        Write-Host '             No shared API key entry; requires a verified runtime release.'
    }
    if ($missing) { Write-Host "Missing:     $missing" }
    else { Write-Host 'Missing:     (none)' }
    if ($decisions) { Write-Host "Init choices needed: $decisions" }
    if ($serviceFailed) { Write-Host "AI service check failed: $serviceFailed" }
    Write-Host ''

    if ($status -eq 'needs_decisions') {
        Write-Host 'Next steps - ask the user before running init:'
        Write-Host ''
        Write-Host '  1. Embedding service (default recommendation):'
        Write-Host '       Local Ollama bge-m3 - free/offline/no extra API key.'
        Write-Host '       If they choose Gemini/OpenAI/custom instead, replace'
        Write-Host '       the --embedding-* flags below.'
        Write-Host ''
        Write-Host '  2. Source bootstrap data (privacy choice):'
        Write-Host '       Ask whether to include Xiaohongshu likes/favorites and'
        Write-Host '       Douyin post/favorite/like/follow and YouTube history/'
        Write-Host '       subscriptions/likes in the initial profile.'
        Write-Host '       Default is NO unless they opt in per source.'
        Write-Host ''
        Write-Host '  3. Re-run bootstrap with explicit choices (DO NOT add --skip-init):'
        Write-Host ''
        Write-Host "     python $InstallDir\scripts\agent_bootstrap.py ``"
        Write-Host "         --project-dir $InstallDir ``"
        if ($decisions -match 'embedding') {
            Write-Host "         --embedding-provider ollama ``"
            Write-Host "         --embedding-model bge-m3 ``"
        }
        Write-Host "         $xhsFlag ``"
        Write-Host "         $douyinFlag ``"
        Write-Host "         $youtubeFlag ``"
        Write-Host "         --port $Port --host $ApiHost"
        Write-Host ''
        Write-Host '     Use --yes-xhs / --yes-douyin / --yes-youtube only after'
        Write-Host '     the user says yes; otherwise keep the matching --no-* flag.'
        Write-Host '     This then runs init: B站 history, soul profile, first discovery.'
    } elseif ($status -eq 'service_check_failed') {
        Write-Host 'Next steps - init has NOT run because an AI service is not usable:'
        Write-Host ''
        if ($serviceErrors) {
            Write-Host "  Failed check(s): $serviceErrors"
            Write-Host ''
        }
        Write-Host '  1. Fix the failing service:'
        Write-Host '       - llm: check provider, API key, base_url/model, quota, or Ollama chat model.'
        Write-Host '       - embedding: check [llm.embedding], API key/base_url/model, or run Ollama + pull bge-m3.'
        Write-Host '  2. Re-run the same bootstrap command after the fix (DO NOT add --skip-init).'
        Write-Host '     It will repeat the service checks and only then run openbiliclaw init.'
        Write-Host ''
        Write-Host '  Verify the backend is still healthy:'
        Write-Host "      Invoke-RestMethod $healthUrl"
    } elseif ($missingOnlyCookie) {
        Write-Host 'Next step - get your B站 Cookie to the backend (pick ONE):'
        Write-Host ''
        Write-Host '  (A) [recommended, zero config]'
        Write-Host '      Install the browser extension and log in to bilibili.com.'
        Write-Host '      It auto-syncs your cookie to this backend within seconds.'
        Write-Host '        Extension: https://github.com/whiteguo233/OpenBiliClaw/releases'
        Write-Host '      Once the cookie arrives, ask the init choices below and'
        Write-Host "      re-run bootstrap so it can run 'openbiliclaw init'."
        Write-Host ''
        Write-Host '      Required before init:'
        Write-Host '        - Embedding model/service (default: Ollama bge-m3)'
        Write-Host '        - Xiaohongshu likes/favorites? (default: no; yes only on opt-in)'
        Write-Host '        - Douyin post/favorite/like/follow? (default: no; yes only on opt-in)'
        Write-Host '        - YouTube history/subscriptions/likes? (default: no; yes only on opt-in)'
        Write-Host ''
        Write-Host '  (B) [manual fallback]'
        Write-Host "      F12 -> Network -> copy the 'Cookie' header from any"
        Write-Host '      bilibili.com request, then run:'
        Write-Host "        python $InstallDir\scripts\agent_bootstrap.py ``"
        Write-Host "            --project-dir $InstallDir ``"
        Write-Host "            --bilibili-cookie '<YOUR_COOKIE>' ``"
        if ($decisions -match 'embedding') {
            Write-Host "            --embedding-provider ollama ``"
            Write-Host "            --embedding-model bge-m3 ``"
        }
        Write-Host "            $xhsFlag ``"
        Write-Host "            $douyinFlag ``"
        Write-Host "            $youtubeFlag ``"
        Write-Host "            --port $Port --host $ApiHost"
        Write-Host '      Use --yes-xhs / --yes-douyin / --yes-youtube only after'
        Write-Host '      the user opts in; otherwise keep the matching --no-* flag.'
        Write-Host ''
        Write-Host '  Verify the backend is healthy any time:'
        Write-Host "      Invoke-RestMethod $healthUrl"
    } elseif ($missing) {
        Write-Host 'Next steps (credentials are missing):'
        Write-Host ''
        Write-Host '  1. Open the setup wizard for the recommended free Qwen + BGE-M3 option.'
        Write-Host '     If this build has no verified runtime release, choose your own provider:'
        Write-Host '     Supported: deepseek | openai | gemini | claude | openrouter | requesty | api_route | cheaperinference | opencode_go | openai_compatible'
        Write-Host '     (Local Ollama is embedding-only here - not offered as a chat provider.)'
        Write-Host ''
        if ($missing -match 'api_key') {
            Write-Host '     LLM API key - get one from your chosen provider:'
            Write-Host '         DeepSeek:   https://platform.deepseek.com/api_keys'
            Write-Host '         OpenAI:     https://platform.openai.com/api-keys'
            Write-Host '         Gemini:     https://aistudio.google.com/apikey'
            Write-Host '         Claude:     https://console.anthropic.com/settings/keys'
            Write-Host '         OpenRouter: https://openrouter.ai/keys'
            Write-Host '         Requesty:   https://app.requesty.ai/api-keys'
            Write-Host '         API Route:  https://global.api-route.com/'
            Write-Host '         Cheaper Inference: https://cheaperinference.com/signup'
            Write-Host '         OpenCode Go:       https://opencode.ai/console'
            Write-Host ''
        }
        if ($missing -match 'bilibili.cookie') {
            Write-Host '     For the Bilibili cookie you have TWO options (pick ONE):'
            Write-Host ''
            Write-Host '     (A) [recommended] Install the browser extension and let it'
            Write-Host '         auto-sync - no F12, no copy/paste.'
            Write-Host '         Download: https://github.com/whiteguo233/OpenBiliClaw/releases'
            Write-Host '         Log in to bilibili.com if you are not already; the extension'
            Write-Host '         pushes the cookie to this backend within seconds. You can then'
            Write-Host '         omit --bilibili-cookie below after the extension syncs.'
            Write-Host ''
            Write-Host '     (B) Paste the cookie manually via --bilibili-cookie below.'
            Write-Host ''
        }
        Write-Host '  2. Ask which embedding service to use:'
        Write-Host '     Default: local Ollama bge-m3 (free/offline/no extra API key).'
        Write-Host '     Alternatives: Gemini embedding, OpenAI text-embedding-3-small,'
        Write-Host '     or a custom OpenAI-compatible embedding endpoint.'
        Write-Host ''
        Write-Host '  3. Ask whether to include source bootstrap data:'
        Write-Host '     Xiaohongshu likes/favorites, Douyin post/favorite/like/follow,'
        Write-Host '     and YouTube history/subscriptions/likes.'
        Write-Host '     Default: no. Use --yes-* flags only after explicit opt-in.'
        Write-Host ''
        Write-Host '  4. Prepare missing values, then run with values filled in (DO NOT add --skip-init):'
        Write-Host ''
        Write-Host "     python $InstallDir\scripts\agent_bootstrap.py ``"
        Write-Host "         --project-dir $InstallDir ``"
        Write-Host "         --provider <YOUR_PROVIDER> ``"
        if ($missing -match 'api_key')         { Write-Host "         --llm-api-key '<YOUR_API_KEY>' ``" }
        if ($decisions -match 'embedding') {
            Write-Host "         --embedding-provider ollama ``"
            Write-Host "         --embedding-model bge-m3 ``"
        }
        Write-Host "         $xhsFlag ``"
        Write-Host "         $douyinFlag ``"
        Write-Host "         $youtubeFlag ``"
        if ($missing -match 'bilibili.cookie') { Write-Host "         --bilibili-cookie '<YOUR_COOKIE>' ``" }
        Write-Host "         --port $Port --host $ApiHost"
        Write-Host ''
        Write-Host '     Replace the embedding/source flags according to the'
        Write-Host '     user answers before running the command.'
        Write-Host ''
        Write-Host "     This auto-runs 'openbiliclaw init' once credentials check out:"
        Write-Host '       - pulls your Bilibili history'
        Write-Host '       - generates the soul profile'
        Write-Host '       - runs the first content discovery pass'
        Write-Host '     Takes 2-5 minutes. Without this step the extension shows nothing.'
        Write-Host '     During init, relay BOOTSTRAP_STATUS init_progress events to the user.'
        Write-Host ''
        Write-Host '  3. Verify the backend is healthy:'
        Write-Host "      Invoke-RestMethod $healthUrl"
    } else {
        Write-Host 'All credentials present — init has been run automatically.'
        Write-Host ''
        Write-Host '  - Verify the backend is healthy:'
        Write-Host "      Invoke-RestMethod $healthUrl"
        Write-Host '  - See recommendations:'
        Write-Host "      Set-Location $InstallDir ; uv run openbiliclaw recommend"
        Write-Host '  - View your soul profile:'
        Write-Host "      Set-Location $InstallDir ; uv run openbiliclaw profile"
        Write-Host '  - Re-run init manually if needed:'
        Write-Host "      Set-Location $InstallDir ; uv run openbiliclaw init"
    }
    Write-Host ''
    Write-Host 'Optional: enable local Ollama as the embedding fallback'
    Write-Host '  (no extra API key needed; useful if your remote embedding quota runs out)'
    Write-Host '      1. Install Ollama from https://ollama.com/download'
    Write-Host '      2. Start Ollama (the desktop app launches the local service automatically)'
    Write-Host '      3. Set-Location ' "$InstallDir" ' ; uv run openbiliclaw setup-embedding'
    Write-Host ''
    Write-Host 'Optional recommendation director / Jev filter (disabled by default):'
    Write-Host '  Configure TOML only after opting in; fully restart the backend.'
    Write-Host '  Jev routes need the configured key environment variable in the backend.'
    Write-Host "  See: $InstallDir\docs\modules\config.md#director"
    Write-Host ''
    Write-Host 'Optional website discovery: install the official Ego Lite Windows Beta from https://lite.ego.app/download.'
    Write-Host '  Complete Ego Lite setup, then use Settings > Sources > Custom sources > Prepare Ego Lite.'
    Write-Host ''
    Write-Host 'Reference docs:'
    Write-Host "  - $InstallDir\docs\agent-install.md     (install guide)"
    Write-Host "  - $InstallDir\docs\agent-deployment.md  (troubleshooting)"
    Write-Host '================================================================'
}

# -----------------------------------------------------------------------------
# Main

function Main {
    Log-Info 'OpenBiliClaw one-command installer (Windows / PowerShell)'
    Require-Command 'git' 'Install Git from https://git-scm.com/downloads'
    $pythonExe = Get-PythonExe
    Detect-ReuseSource
    Ensure-Checkout
    try {
        Invoke-Bootstrap $pythonExe
        Print-InstallSummary $pythonExe
    } finally {
        Cleanup-BootstrapLog
    }
}

try {
    Main
} catch {
    Log-Err $_.Exception.Message
    exit 1
}
