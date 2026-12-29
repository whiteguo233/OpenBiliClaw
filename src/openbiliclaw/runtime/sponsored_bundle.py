"""Install and locate the signed private runtime without executing untrusted code.

The release catalog is part of Core. Neither a downloaded public key nor a
browser setting can establish trust or choose an executable. Installations keep
versioned directories so failed downloads never overwrite a working runtime.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from openbiliclaw import __version__
from openbiliclaw.proc import no_window_kwargs

PROFILE = "siliconflow-free-v1"
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_UNPACKED_BYTES = 200 * 1024 * 1024
CATALOG = Path(__file__).with_name("sponsored_release.json")


class BundleError(ValueError):
    """A runtime bundle could not be installed or verified."""


class BundleUnavailableError(BundleError):
    """This Core release has no published bundle for the current platform."""


class BundleExpiredError(BundleError):
    """Authentic installed policy has expired; the application must be updated."""


def platform_id() -> str:
    system = {"Darwin": "macos", "Linux": "linux", "Windows": "windows"}.get(platform.system())
    machine = platform.machine().lower()
    arch = {"aarch64": "arm64", "arm64": "arm64", "amd64": "x86_64", "x86_64": "x86_64"}.get(
        machine
    )
    if system is None or arch is None or (system == "windows" and arch != "x86_64"):
        raise BundleError("此平台尚无免费模型运行组件")
    return f"{system}-{arch}"


def _root() -> Path:
    from openbiliclaw.config import _project_root

    return _project_root() / ".sponsored"


def _catalog() -> dict[str, Any]:
    try:
        value = json.loads(CATALOG.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or value.get("schema_version") != 1:
            raise ValueError("unknown catalog")
        return value
    except (OSError, ValueError) as exc:
        raise BundleError("免费模型发行目录不可用，请更新 OpenBiliClaw") from exc


def require_release_catalog(catalog: dict[str, Any]) -> None:
    """Keep a transitional installation catalog out of new builds and SDK uploads."""
    if "install_only_sdk_lock" in catalog:
        raise BundleError(
            "install-only SDK catalog: rebuild and sign all five SDKs for the release lock"
        )


def _version(value: object) -> tuple[int, int, int]:
    if not isinstance(value, str) or not re.fullmatch(r"\d+\.\d+\.\d+", value):
        raise BundleError("invalid Core compatibility version")
    return tuple(int(part) for part in value.split("."))  # type: ignore[return-value]


def _compatible_manifest(
    manifest: dict[str, Any], catalog: dict[str, Any], target: str, raw: bytes
) -> bool:
    if "core_compatibility" not in manifest:
        # Old signatures explicitly bind their assets to this version range.
        current = _version(__version__)
        return _version(manifest.get("core_min")) <= current <= _version(manifest.get("core_max"))
    claim = manifest["core_compatibility"]
    if (
        not isinstance(claim, dict)
        or set(claim)
        != {"format", "abi", "rust_inputs_sha256", "client_sha256", "cargo_lock_sha256"}
        or "core_min" in manifest
        or "core_max" in manifest
    ):
        return False
    if "install_only_sdk_lock" in catalog:
        # Only the exact catalog shipped by Core may retain the previous installation.
        # A candidate catalog passed by an uploader cannot supply its own build lock.
        if catalog != _catalog():
            return False
        lock = catalog["install_only_sdk_lock"]
    else:
        lock = json.loads(Path(__file__).with_name("sponsored_sdk_lock.json").read_bytes())
    if not isinstance(lock, dict) or type(lock.get("abi")) is not int or lock["abi"] != 1:
        return False
    return (
        type(claim["format"]) is int
        and claim["format"] == 2
        and type(claim["abi"]) is int
        and claim["abi"] == lock["abi"]
        and bool(re.fullmatch(r"[0-9a-f]{64}", claim["rust_inputs_sha256"]))
        and claim["rust_inputs_sha256"] == lock["rust_inputs_sha256"]
        and claim["cargo_lock_sha256"] == lock["cargo_lock_sha256"]
        and bool(re.fullmatch(r"[0-9a-f]{64}", claim["client_sha256"]))
        and catalog["releases"].get(target, {}).get("manifest_sha256")
        == hashlib.sha256(raw).hexdigest()
    )


def _read_regular_file_bounded(path: Path, *, max_bytes: int) -> bytes:
    """Validate non-symlink regular file and size bound before reading bytes."""
    st = path.lstat()
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise BundleError("invalid bundle member")
    if st.st_size > max_bytes:
        raise BundleError("bundle member too large")
    return path.read_bytes()


def verify_bundle(
    directory: Path,
    *,
    catalog: dict[str, Any] | None = None,
    expected_platform: str | None = None,
) -> dict[str, Any]:
    """Verify signatures, platform, compatibility and every byte before execution."""
    from openbiliclaw.llm.sponsored_profiles import approved_registry

    catalog = _catalog() if catalog is None else catalog
    target_platform = expected_platform or platform_id()
    try:
        dir_stat = directory.lstat()
        if stat.S_ISLNK(dir_stat.st_mode) or not stat.S_ISDIR(dir_stat.st_mode):
            raise BundleError("invalid bundle directory")
        public_bytes = bytes.fromhex(str(catalog["public_key_hex"]))
        public = Ed25519PublicKey.from_public_bytes(public_bytes)
        raw = _read_regular_file_bounded(directory / "manifest.json", max_bytes=65536)
        manifest_sig = _read_regular_file_bounded(directory / "manifest.sig", max_bytes=4096)
        public.verify(manifest_sig, raw)
        manifest = json.loads(raw)
        if not isinstance(manifest, dict):
            raise BundleError("invalid manifest")
        executable = (
            "obc-sponsored-runtime.exe"
            if target_platform.startswith("windows-")
            else "obc-sponsored-runtime"
        )
        names = {
            executable,
            "sponsored-policy.json",
            "sponsored-policy.sig",
            "release-public-key.bin",
        }
        if (
            manifest.get("protocol") != 2
            or manifest.get("profile") != PROFILE
            or manifest.get("platform") != target_platform
            or set(manifest.get("files", {})) != names
            or {p.name for p in directory.iterdir()} != names | {"manifest.json", "manifest.sig"}
        ):
            raise BundleError("免费模型组件的平台、协议或文件清单不匹配")
        if not _compatible_manifest(manifest, catalog, target_platform, raw):
            if "core_compatibility" not in manifest:
                raise BundleError(
                    f"旧组件签名仅适用 Core {manifest['core_min']} 至 {manifest['core_max']}，"
                    "请更新免费模型组件"
                )
            raise BundleError("免费模型组件 SDK 契约或目录指纹不匹配")
        for name in names | {"manifest.json", "manifest.sig"}:
            path = directory / name
            st = path.lstat()
            if (
                stat.S_ISLNK(st.st_mode)
                or not stat.S_ISREG(st.st_mode)
                or st.st_size > MAX_UNPACKED_BYTES
            ):
                raise BundleError("invalid bundle member")
            if (
                name in names
                and hashlib.sha256(path.read_bytes()).hexdigest() != manifest["files"][name]
            ):
                raise BundleError("免费模型组件校验失败")
        if (directory / "release-public-key.bin").read_bytes() != public_bytes:
            raise BundleError("bundle trust key mismatch")
        policy_bytes = (directory / "sponsored-policy.json").read_bytes()
        public.verify((directory / "sponsored-policy.sig").read_bytes(), policy_bytes)
        policy = json.loads(policy_bytes)
        expiry = datetime.fromisoformat(policy["expires_at"].replace("Z", "+00:00"))
        if expiry <= datetime.now(UTC):
            raise BundleExpiredError("免费模型组件已到期，请更新 OpenBiliClaw 安装包/版本")
        if policy["policy_version"] != manifest["policy_version"]:
            raise BundleError("免费模型组件策略版本不匹配，请更新")
        expected = {f"{c.task_id}.v{c.contract_version}": c for c in approved_registry()}
        reusable = "core_compatibility" in manifest
        if reusable:
            now = datetime.now(UTC)
            if not any(
                datetime.fromisoformat(k["not_before"].replace("Z", "+00:00"))
                <= now
                < datetime.fromisoformat(k["not_after"].replace("Z", "+00:00"))
                for k in policy["keys"]
            ):
                raise BundleError("免费模型组件没有生效的赞助凭据")
            if policy["core"] != {"min": "", "max": ""}:
                # Do not reinterpret an issuer's bounded policy as version-independent.
                raise BundleError("免费模型组件策略限定了应用版本，不能作为跨版本组件")
        if set(policy["tasks"]) != set(expected):
            raise BundleError("免费模型组件缺少所需任务")
        for name, contract in expected.items():
            task = policy["tasks"][name]
            expected_task = contract.to_policy_task()
            if reusable and task != expected_task:
                raise BundleError("免费模型组件任务或配额已变化")
            if any(
                task.get(key) != value for key, value in expected_task.items() if key != "limits"
            ):
                raise BundleError("免费模型组件任务契约不匹配")
        return manifest
    except BundleError:
        raise
    except (OSError, ValueError, KeyError, TypeError, InvalidSignature) as exc:
        raise BundleError("免费模型组件签名或内容校验失败") from exc


def _command(directory: Path) -> str:
    verify_bundle(directory)
    binary = directory / (
        "obc-sponsored-runtime.exe" if os.name == "nt" else "obc-sponsored-runtime"
    )
    return shlex.join(
        [
            str(binary),
            "--policy",
            str(directory / "sponsored-policy.json"),
            "--signature",
            str(directory / "sponsored-policy.sig"),
            "--data-dir",
            str(_root() / "ledger"),
        ]
    )


def _installed_candidates() -> list[Path]:
    bundled = os.environ.get("OPENBILICLAW_SPONSORED_BUNDLE", "").strip()
    try:
        active = (_root() / "active").read_text().strip()
    except OSError:
        active = ""
    candidates = []
    if re.fullmatch(r"[0-9a-f]{64}", active):
        candidates.append(_root() / "bundles" / active)
    if bundled:
        candidates.append(Path(bundled))
    # An application upgrade can carry a new credential generation while the
    # user's active pointer still names an older, validly signed release. Prefer
    # the Core-pinned manifest already on disk before considering that fallback;
    # replacing an app must work offline and must not keep using its retired Key.
    try:
        pinned = _catalog().get("releases", {}).get(platform_id(), {}).get("manifest_sha256")
    except BundleError:
        pinned = None
    if isinstance(pinned, str) and pinned:
        expected_digest = pinned

        def matches_pin(path: Path) -> bool:
            try:
                return (
                    hashlib.sha256((path / "manifest.json").read_bytes()).hexdigest()
                    == expected_digest
                )
            except OSError:
                return False

        candidates.sort(key=lambda path: not matches_pin(path))
    return candidates


def installed_runtime_command() -> str:
    """Return only a verified bundle command; explicit local CLI overrides live elsewhere."""
    for path in _installed_candidates():
        try:
            return _command(path)
        except BundleError:
            continue
    return ""


def bundle_status() -> dict[str, Any]:
    """Safe UI metadata, without local executable paths or credentials."""
    expired = False
    for path in _installed_candidates():
        try:
            _command(path)
            return {"available": True, "code": "", "message": "免费模型组件已就绪"}
        except BundleExpiredError:
            expired = True
        except BundleError:
            continue
    return {
        "available": False,
        "code": "POLICY_INVALID" if expired else "",
        "message": "免费模型组件已到期，请更新安装包/版本"
        if expired
        else "免费模型组件尚未安装或需要更新",
    }


def unpack_bundle_archive(archive: Path, destination_dir: Path) -> None:
    """Extract only bounded, flat release files to a fresh directory without executing them."""
    if archive.stat().st_size > MAX_ARCHIVE_BYTES:
        raise BundleError("runtime archive too large")
    destination_dir.mkdir(mode=0o700)
    total = 0
    allowed = {
        "obc-sponsored-runtime",
        "obc-sponsored-runtime.exe",
        "sponsored-policy.json",
        "sponsored-policy.sig",
        "release-public-key.bin",
        "manifest.json",
        "manifest.sig",
    }
    with tarfile.open(archive, "r:gz") as tar:
        seen: set[str] = set()
        for member in tar:
            total += member.size
            if (
                member.name not in allowed
                or member.name in seen
                or not member.isfile()
                or total > MAX_UNPACKED_BYTES
            ):
                raise BundleError("unsafe runtime archive")
            seen.add(member.name)
            source = tar.extractfile(member)
            if source is None:
                raise BundleError("missing archive member")
            destination = destination_dir / member.name
            with source, destination.open("xb") as target:
                shutil.copyfileobj(source, target)
            destination.chmod(0o700 if member.name.startswith("obc-sponsored-runtime") else 0o600)


def install_archive(archive: Path, *, catalog: dict[str, Any] | None = None) -> Path:
    """Safely unpack, verify and atomically activate an archive (also used by packagers)."""
    root = _root()
    bundles = root / "bundles"
    bundles.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="install-", dir=root) as scratch:
        temporary = Path(scratch) / "bundle"
        unpack_bundle_archive(archive, temporary)
        verify_bundle(temporary, catalog=catalog)
        binary = temporary / (
            "obc-sponsored-runtime.exe" if os.name == "nt" else "obc-sponsored-runtime"
        )
        try:
            check = subprocess.run(
                [
                    str(binary),
                    "--policy",
                    str(temporary / "sponsored-policy.json"),
                    "--signature",
                    str(temporary / "sponsored-policy.sig"),
                    "--check-policy",
                ],
                capture_output=True,
                timeout=15,
                check=False,
                **no_window_kwargs(),
            )
            if check.returncode:
                raise BundleError("免费模型组件离线自检失败，已保留原组件")
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BundleError("免费模型组件无法运行，已保留原组件") from exc
        identity = hashlib.sha256((temporary / "manifest.json").read_bytes()).hexdigest()
        destination = bundles / identity

        def _replace_corrupt_destination() -> None:
            quarantine = Path(scratch) / "corrupt-existing"
            try:
                destination.rename(quarantine)
            except FileNotFoundError:
                pass
            else:
                shutil.rmtree(quarantine, ignore_errors=True)
            temporary.rename(destination)

        if destination.exists() or destination.is_symlink():
            try:
                verify_bundle(destination, catalog=catalog)
            except BundleError:
                _replace_corrupt_destination()
        else:
            try:
                temporary.rename(destination)
            except OSError as exc:
                if exc.errno not in {errno.EEXIST, errno.ENOTEMPTY} and not isinstance(
                    exc, FileExistsError
                ):
                    raise
                try:
                    verify_bundle(destination, catalog=catalog)
                except BundleError:
                    _replace_corrupt_destination()
        pointer = Path(scratch) / "active"
        pointer.write_text(identity, encoding="ascii")
        os.replace(pointer, root / "active")
    return destination


def ensure_runtime() -> str:
    """Acquire the Core-pinned release. Never download a URL supplied by a browser."""
    import httpx

    from openbiliclaw.config import load_config
    from openbiliclaw.network import httpx_kwargs_for

    catalog = _catalog()
    release = catalog.get("releases", {}).get(platform_id())
    current = installed_runtime_command()
    if not release:
        if current:
            return current
        raise BundleUnavailableError(
            "此版本尚未配置已签名的免费模型安装包，请安装包含该组件的正式版本"
        )
    if current and release.get("manifest_sha256"):
        installed = Path(shlex.split(current)[0]).parent / "manifest.json"
        if hashlib.sha256(installed.read_bytes()).hexdigest() == release["manifest_sha256"]:
            return current
    root = _root()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    expected = str(release.get("sha256", ""))
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise BundleError("invalid pinned archive digest")
    url = str(release.get("url", ""))
    # Bootstrap and packaging call this before API/CLI network initialization.
    # Resolve the saved policy here instead of inheriting the pre-init direct sentinel.
    network = load_config().network
    with tempfile.TemporaryDirectory(prefix="download-", dir=root) as scratch:
        archive = Path(scratch) / "bundle.tar.gz"
        with httpx.Client(
            timeout=60,
            follow_redirects=False,
            **httpx_kwargs_for(network.mode, network.proxy),
        ) as client:
            for _ in range(6):
                if urlparse(url).scheme != "https" or urlparse(url).username is not None:
                    raise BundleError("runtime downloads require HTTPS")
                with client.stream("GET", url) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers["location"])
                        continue
                    response.raise_for_status()
                    size = 0
                    digest = hashlib.sha256()
                    with archive.open("wb") as target:
                        for part in response.iter_bytes():
                            size += len(part)
                            if size > MAX_ARCHIVE_BYTES:
                                raise BundleError("runtime download too large")
                            target.write(part)
                            digest.update(part)
                    if digest.hexdigest() != expected:
                        raise BundleError("runtime download digest mismatch")
                    install_archive(archive)
                    return installed_runtime_command()
            raise BundleError("too many runtime download redirects")


def stage_runtime_bundle(destination: Path) -> bool:
    """Require and stage the exact Core-pinned release; never ship an incomplete package."""
    from .relay_release import official_relay_url

    if official_relay_url():
        if destination.exists():
            raise BundleError("relay-only package must not contain an old key-bearing SDK")
        return True
    catalog = _catalog()
    require_release_catalog(catalog)
    release = catalog.get("releases", {}).get(platform_id())
    if not release:
        raise BundleUnavailableError("此平台缺少正式免费模型组件，已停止打包")
    pinned = release.get("manifest_sha256", "")
    if not isinstance(pinned, str) or not re.fullmatch(r"[0-9a-f]{64}", pinned):
        raise BundleError("missing pinned runtime manifest digest")
    command = ensure_runtime()
    source = Path(shlex.split(command)[0]).parent
    manifest = verify_bundle(source, catalog=catalog)
    if hashlib.sha256((source / "manifest.json").read_bytes()).hexdigest() != pinned:
        raise BundleError("runtime does not match the Core-pinned manifest")
    if "core_compatibility" not in manifest:
        raise BundleError("legacy SDK has no signed build and dependency audit identity")
    if destination.exists():
        raise BundleError("refusing to overwrite a staged runtime bundle")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sponsored-stage-", dir=destination.parent) as scratch:
        staged = Path(scratch) / "bundle"
        shutil.copytree(source, staged)
        verify_bundle(staged, catalog=catalog)
        if hashlib.sha256((staged / "manifest.json").read_bytes()).hexdigest() != pinned:
            raise BundleError("staged runtime does not match the Core-pinned manifest")
        staged.rename(destination)
    return True


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="install an independently signed local bundle")
    parser.add_argument(
        "--stage", type=Path, help="stage the verified release for a native package"
    )
    parser.add_argument(
        "--if-available", action="store_true", help="allow releases without a bundle catalog"
    )
    args = parser.parse_args()
    from .relay_release import official_relay_url

    if official_relay_url() and not args.archive and not args.stage:
        print("免费服务使用 HTTPS 中继，无需下载含供应商凭据的本地组件")
        return
    try:
        if args.stage:
            if not stage_runtime_bundle(args.stage):
                if not args.if_available:
                    raise BundleError("此版本尚未配置正式免费模型组件")
                print("尚无免费模型发行包，保留初始化配置入口")
                return
        elif args.archive:
            install_archive(args.archive)
        else:
            ensure_runtime()
        print("免费模型组件已安装并通过签名校验")
    except BundleUnavailableError as exc:
        if args.if_available:
            print(str(exc))
            return
        parser.exit(1, f"{exc}\n")
    except BundleError as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
