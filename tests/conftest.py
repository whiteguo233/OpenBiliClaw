"""Shared pytest fixtures for the OpenBiliClaw test suite."""

from __future__ import annotations

import logging
import shutil
from collections import OrderedDict
from functools import wraps
from typing import TYPE_CHECKING

import pytest

from openbiliclaw.bilibili import search_backoff
from openbiliclaw.bilibili.api import BilibiliAPIClient

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path
    from typing import Any


@pytest.fixture
def isolated_api_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Pin config snapshots and hot-reload data to the API test's own project."""
    # A mocked load_config or injected database alone doesn't redirect either path.
    monkeypatch.setenv("OPENBILICLAW_PROJECT_ROOT", str(tmp_path))


@pytest.fixture
def isolated_cli_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, isolated_logging: None
) -> None:
    """Give real CLI commands a fresh config, data and log root per test."""
    from openbiliclaw import config

    # Setting the root environment variable would also turn on Docker bootstrap.
    # Keep that path opt-in and use the checkout fallback with a clean template.
    root = tmp_path / "cli-runtime"
    root.mkdir()
    shutil.copyfile(config._PROJECT_ROOT / "config.example.toml", root / "config.example.toml")
    monkeypatch.delenv("OPENBILICLAW_PROJECT_ROOT", raising=False)
    monkeypatch.delenv("OPENBILICLAW_CONFIG_TEMPLATE", raising=False)
    monkeypatch.setattr(config, "_PROJECT_ROOT", root)


@pytest.fixture
def isolated_logging() -> Iterator[None]:
    """Keep a test's application or evaluation logs inside its own lifetime."""
    from openbiliclaw.logging_setup import _NOISY_LOGGERS

    root = logging.getLogger()
    original = root.handlers
    levels = {root: root.level}
    for name in _NOISY_LOGGERS:
        logger = logging.getLogger(name)
        levels[logger] = logger.level

    # Both setup functions close the handlers they replace. Detach the originals
    # first so they cannot be restored closed, pointing at a removed tmp_path.
    root.handlers = []
    try:
        yield
    finally:
        temporary, root.handlers = root.handlers, original
        for logger, level in levels.items():
            logger.setLevel(level)
        for handler in temporary:
            if handler not in original:
                handler.close()


@pytest.fixture(autouse=True)
def _isolate_autostart_startup_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give each test its own process-start snapshot, including entry tests."""
    from openbiliclaw.runtime.autostart import guards

    monkeypatch.setattr(guards, "_startup_env_keys", None)


@pytest.fixture(autouse=True)
def _isolate_cover_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """API startup prunes aged covers even when a test only reads a status endpoint."""
    from openbiliclaw.runtime import image_cache

    monkeypatch.setattr(image_cache, "_CACHE_DIR", tmp_path / "image-cache")


@pytest.fixture(autouse=True)
def _isolate_image_service_wiring(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep image-service wiring out of every test, and out of its neighbours.

    ``openbiliclaw start`` and the frozen desktop entry write these straight into
    ``os.environ`` so the API process can reach the child proxy. A test that runs
    either entry (or the wiring helpers) would otherwise hand the next test a
    live port/URL — and the autostart env guard reads exactly that environment.
    """
    from openbiliclaw import image_service_port

    for name in (
        image_service_port.IMAGE_SERVICE_PORT_ENV,
        image_service_port.IMAGE_SERVICE_PORT_FILE_ENV,
        image_service_port.IMAGE_SERVICE_URL_ENV,
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _default_test_client_is_local(monkeypatch: pytest.MonkeyPatch) -> None:
    """Model the local app origin; security tests pass an explicit peer/origin.

    Starlette's synthetic 'testclient' peer and 'testserver' Host are not
    trusted network addresses. Private API tests must exercise the same
    loopback boundary as the installed app, without disabling authentication.
    """
    from starlette.testclient import TestClient

    original = TestClient.__init__

    @wraps(original)
    def local_init(self: TestClient, *args: Any, **kwargs: Any) -> None:
        if "client" not in kwargs:
            kwargs["client"] = ("127.0.0.1", 50000)
            if len(args) < 2 and "base_url" not in kwargs:
                kwargs["base_url"] = "http://127.0.0.1:8420"
        original(self, *args, **kwargs)

    monkeypatch.setattr(TestClient, "__init__", local_init)

    original_websocket = TestClient.websocket_connect

    @wraps(original_websocket)
    def websocket_at_client_origin(self: TestClient, url: str, *args: Any, **kwargs: Any) -> Any:
        # Starlette hardcodes ws://testserver for relative URLs, ignoring
        # base_url. Use the actual test origin for HTTP and WebSocket alike.
        if url.startswith("/"):
            scheme = "wss" if self.base_url.scheme == "https" else "ws"
            url = str(self.base_url.copy_with(scheme=scheme)).rstrip("/") + url
        return original_websocket(self, url, *args, **kwargs)

    monkeypatch.setattr(TestClient, "websocket_connect", websocket_at_client_origin)


@pytest.fixture(autouse=True)
def _isolate_ollama_embedding_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Runner failures in fake transports must not affect later tests."""
    from openbiliclaw.llm import ollama_embedding_runtime

    monkeypatch.setattr(ollama_embedding_runtime, "_cpu_models", set())


@pytest.fixture(autouse=True)
def _isolate_bilibili_search_backoff(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Redirect the shared search-backoff state file into a tmp dir.

    The Bilibili API client persists its search cooldown so every runtime
    process backs off together; without this isolation the suite would read
    and write the real ``data/bilibili_search_backoff.json``.
    """
    monkeypatch.setattr(
        search_backoff,
        "_state_path_override",
        tmp_path / "bilibili_search_backoff.json",
    )


@pytest.fixture(autouse=True)
def _isolate_bilibili_view_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give every test an empty /view payload cache.

    The cache is a process-wide ClassVar keyed by bvid; without isolation a
    payload cached by one test's fake transport would leak into the next.
    """
    monkeypatch.setattr(BilibiliAPIClient, "_view_data_cache", OrderedDict())
