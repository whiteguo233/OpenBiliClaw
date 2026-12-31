"""Tests for the parent/child image-service port handoff."""

from __future__ import annotations

import os
import socket
import threading
import time
from pathlib import Path

import pytest

from openbiliclaw import image_service, network
from openbiliclaw.image_service_port import (
    DEFAULT_IMAGE_SERVICE_PORT,
    IMAGE_SERVICE_PORT_ENV,
    IMAGE_SERVICE_PORT_FILE_ENV,
    IMAGE_SERVICE_URL_ENV,
    PORT_FILE_NAME,
    await_published_port,
    clear_published_port,
    port_file_path,
    preferred_port,
    publish_port,
    publish_url,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_LAUNCH_PATHS = (
    _REPO_ROOT / "src" / "openbiliclaw" / "cli.py",
    _REPO_ROOT / "packaging" / "entry.py",
)


@pytest.fixture(autouse=True)
def _clear_wiring_env(monkeypatch: pytest.MonkeyPatch, isolated_api_runtime: None) -> None:
    """Start every case with no inherited image-service wiring."""
    monkeypatch.setattr(network, "_outbound_mode", "direct")
    monkeypatch.setattr(network, "_outbound_proxy", None)
    monkeypatch.setattr("openbiliclaw.config.install_sponsored_settings", lambda *a, **kw: None)
    for name in (
        IMAGE_SERVICE_PORT_ENV,
        IMAGE_SERVICE_PORT_FILE_ENV,
        IMAGE_SERVICE_URL_ENV,
        "OPENBILICLAW_NETWORK_MODE",
        "OPENBILICLAW_NETWORK_PROXY",
    ):
        monkeypatch.delenv(name, raising=False)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _hold_window(size: int) -> tuple[int, list[socket.socket]]:
    """Bind ``size`` consecutive loopback ports and return them."""
    for base in range(20000, 60000, size):
        held: list[socket.socket] = []
        try:
            for offset in range(size):
                holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                holder.bind(("127.0.0.1", base + offset))
                holder.listen(1)
                held.append(holder)
        except OSError:
            for holder in held:
                holder.close()
            continue
        return base, held
    raise RuntimeError("could not reserve a consecutive port window")


def test_preferred_port_defaults_to_the_shared_constant() -> None:
    assert preferred_port() == DEFAULT_IMAGE_SERVICE_PORT == "8421"


def test_preferred_port_honours_the_exported_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(IMAGE_SERVICE_PORT_ENV, "18421")
    assert preferred_port() == "18421"


def test_port_file_path_defaults_to_the_log_directory(tmp_path: Path) -> None:
    path = port_file_path(tmp_path)
    assert path == str(tmp_path / PORT_FILE_NAME)
    # Exported so the child the parent spawns writes to the same place.
    assert os.environ[IMAGE_SERVICE_PORT_FILE_ENV] == path


def test_port_file_path_lets_an_exported_path_win(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    override = tmp_path / "custom.port"
    monkeypatch.setenv(IMAGE_SERVICE_PORT_FILE_ENV, str(override))
    assert port_file_path(tmp_path / "logs") == str(override)


def test_clear_published_port_drops_a_stale_value(tmp_path: Path) -> None:
    target = tmp_path / "image-service.port"
    target.write_text("18421", encoding="utf-8")
    clear_published_port(str(target))
    assert not target.exists()
    # Missing files and empty paths are not an error.
    clear_published_port(str(target))
    clear_published_port("")


def test_publish_port_and_await_round_trip(tmp_path: Path) -> None:
    target = tmp_path / "image-service.port"
    assert publish_port(18422, path=str(target))
    assert await_published_port(str(target), timeout_seconds=0.2) == "18422"


def test_publish_port_creates_a_missing_directory(tmp_path: Path) -> None:
    """A first run may not have created ``logs/`` yet."""
    target = tmp_path / "fresh" / "logs" / "image-service.port"
    assert publish_port(18422, path=str(target))
    assert target.read_text(encoding="utf-8") == "18422"


def test_publish_port_reports_a_failed_write(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    assert publish_port(18422, path=str(blocker / "image-service.port")) is False
    # No configured path at all: nothing to publish, not a crash.
    assert publish_port(18422) is False


def test_await_published_port_returns_none_when_nothing_is_published(tmp_path: Path) -> None:
    missing = tmp_path / "never-written.port"
    assert await_published_port(str(missing), timeout_seconds=0.2) is None


def test_await_published_port_returns_none_for_an_empty_path() -> None:
    assert await_published_port("", timeout_seconds=0.2) is None


def test_publish_port_is_atomic_and_leaves_no_staging_file(tmp_path: Path) -> None:
    """The parent polls this path, so a reader must never see a partial value."""
    target = tmp_path / "image-service.port"
    assert publish_port(18422, path=str(target))
    assert target.read_text(encoding="utf-8") == "18422"
    assert [entry.name for entry in tmp_path.iterdir()] == [target.name]


def test_await_published_port_waits_for_a_late_publish(tmp_path: Path) -> None:
    target = tmp_path / "image-service.port"

    def publish_soon() -> None:
        time.sleep(0.15)
        publish_port(18423, path=str(target))

    worker = threading.Thread(target=publish_soon)
    worker.start()
    try:
        assert await_published_port(str(target), timeout_seconds=5.0) == "18423"
    finally:
        worker.join()


def test_await_published_port_ignores_an_impossible_port(tmp_path: Path) -> None:
    target = tmp_path / "image-service.port"
    target.write_text("99999", encoding="utf-8")
    assert await_published_port(str(target), timeout_seconds=0.2) is None


def test_publish_url_points_the_api_at_the_resolved_port() -> None:
    url = publish_url(18424)
    assert url == "http://127.0.0.1:18424"
    assert os.environ[IMAGE_SERVICE_URL_ENV] == url
    # Kept in the preferred-port knob so a supervisor respawn reuses the port
    # that is already wired up instead of drifting to another one.
    assert os.environ[IMAGE_SERVICE_PORT_ENV] == "18424"


def test_resolve_port_keeps_a_free_port() -> None:
    port = _free_port()
    assert image_service.resolve_port("127.0.0.1", port) == port


def test_resolve_port_skips_the_taken_window() -> None:
    base, held = _hold_window(3)
    try:
        assert image_service.resolve_port("127.0.0.1", base) > base + 2
    finally:
        for holder in held:
            holder.close()


def test_resolve_port_fails_loudly_when_the_window_is_taken() -> None:
    base, held = _hold_window(3)
    try:
        with pytest.raises(RuntimeError, match="no free port"):
            image_service.resolve_port("127.0.0.1", base, span=3)
    finally:
        for holder in held:
            holder.close()


def test_resolve_port_never_probes_past_the_tcp_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probed: list[int] = []

    def fake_available(host: str, port: int) -> bool:
        probed.append(port)
        return False

    monkeypatch.setattr(image_service, "_port_available", fake_available)
    with pytest.raises(RuntimeError, match="no free port"):
        image_service.resolve_port("127.0.0.1", 65530, span=16)
    assert probed == list(range(65530, 65536))


def test_resolve_port_rejects_an_out_of_range_preference() -> None:
    with pytest.raises(ValueError, match="within 1..65535"):
        image_service.resolve_port("127.0.0.1", 70000)
    with pytest.raises(ValueError, match="within 1..65535"):
        image_service.resolve_port("127.0.0.1", 0)


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("direct", {"trust_env": False}),
        ("system", {"trust_env": True}),
        ("custom", {"trust_env": False, "proxy": "http://127.0.0.1:7897"}),
    ],
)
def test_main_applies_network_policy_before_publishing_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, expected: dict[str, object]
) -> None:
    (tmp_path / "config.toml").write_text(
        f'[network]\nmode = "{mode}"\nproxy = "http://127.0.0.1:7897"\n', encoding="utf-8"
    )
    network.set_outbound_proxy("", mode="system" if mode == "direct" else "direct")
    observed: list[dict[str, object]] = []

    def publish(port: int) -> bool:
        observed.append(network.outbound_httpx_kwargs())
        return True

    monkeypatch.setenv(IMAGE_SERVICE_PORT_FILE_ENV, str(tmp_path / "image-service.port"))
    monkeypatch.setattr(image_service, "resolve_port", lambda host, preferred: 18422)
    monkeypatch.setattr(image_service, "publish_port", publish)
    monkeypatch.setattr(image_service, "run_api_service", lambda *args, **kwargs: None)
    image_service.main()
    assert observed == [expected]


def test_main_publishes_the_port_it_resolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    published: list[int] = []
    monkeypatch.setenv(IMAGE_SERVICE_PORT_ENV, "18421")
    monkeypatch.setenv(IMAGE_SERVICE_PORT_FILE_ENV, str(tmp_path / "image-service.port"))
    monkeypatch.setattr(image_service, "resolve_port", lambda host, preferred: 18422)
    monkeypatch.setattr(image_service, "publish_port", lambda port: published.append(port) or True)
    monkeypatch.setattr(image_service, "run_api_service", lambda *args, **kwargs: None)

    image_service.main()

    assert published == [18422]


def test_main_has_no_handoff_when_run_standalone(monkeypatch: pytest.MonkeyPatch) -> None:
    """`python -m openbiliclaw.image_service` must not warn about a missing file."""
    published: list[int] = []
    monkeypatch.setattr(image_service, "resolve_port", lambda host, preferred: 18422)
    monkeypatch.setattr(image_service, "publish_port", lambda port: published.append(port) or False)
    monkeypatch.setattr(image_service, "run_api_service", lambda *args, **kwargs: None)

    image_service.main()

    assert published == []


def test_main_rejects_a_non_numeric_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(IMAGE_SERVICE_PORT_ENV, "not-a-port")
    with pytest.raises(SystemExit, match="must be an integer"):
        image_service.main()


def test_every_launch_path_uses_the_shared_handoff() -> None:
    """Both entries spawn the same child; neither may hard-code the URL again.

    The frozen desktop build kept building ``OPENBILICLAW_IMAGE_SERVICE_URL``
    from the configured port after the CLI learned to read the published one,
    so the fallback only worked for ``openbiliclaw start``.
    """
    for path in _LAUNCH_PATHS:
        source = path.read_text(encoding="utf-8")
        assert "await_published_port(" in source, path
        assert "publish_url(" in source, path
        assert "clear_published_port(" in source, path
        assert 'os.environ["OPENBILICLAW_IMAGE_SERVICE_URL"]' not in source, path
