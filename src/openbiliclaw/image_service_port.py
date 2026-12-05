"""Port handoff between the parent process and the image-service child.

The image service used to treat its configured port as a hard requirement: when
something else already held 8421 the child crash-looped on ``bind`` while the
parent kept proxying image requests at that same address, so covers failed with
someone else's 404 and the only evidence was a log file nobody reads.

The configured port is now only a *preference*. The child binds the first free
port in a small window and publishes the result to a handoff file; the parent
waits for that file and points ``OPENBILICLAW_IMAGE_SERVICE_URL`` at the port
that really exists.

Both launch paths go through this module --- :func:`openbiliclaw.cli._run_api_server`
for ``openbiliclaw start`` and ``packaging/entry.py`` for the frozen desktop
build. They spawn the same child, so hand-rolling the URL in either one
reintroduces the original bug in that install mode only. The structural guard
in ``tests/test_image_service_port.py`` fails if a launch path stops using it.
"""

from __future__ import annotations

import os
import time
from contextlib import suppress
from pathlib import Path

#: Port the image service prefers. Only a preference --- see module docstring.
DEFAULT_IMAGE_SERVICE_PORT = "8421"
#: Existing knob: the preferred port. Parents may rewrite it once they learn
#: the real one, so a supervisor respawn lands on the same port when it can.
IMAGE_SERVICE_PORT_ENV = "OPENBILICLAW_IMAGE_SERVICE_PORT"
#: Where the child publishes the port it actually bound.
IMAGE_SERVICE_PORT_FILE_ENV = "OPENBILICLAW_IMAGE_SERVICE_PORT_FILE"
#: Base URL the API reverse-proxies image requests to.
IMAGE_SERVICE_URL_ENV = "OPENBILICLAW_IMAGE_SERVICE_URL"
#: Default file name inside the configured ``logs/`` directory.
PORT_FILE_NAME = "image-service.port"
#: Startup budget for the child to bind and publish. A cold machine that is
#: busy enough to take our port can also be slow to import FastAPI; 10s keeps
#: the failure loud without stalling the API listener forever.
DEFAULT_PUBLISH_TIMEOUT_SECONDS = 10.0
_POLL_INTERVAL_SECONDS = 0.1
_MAX_TCP_PORT = 65535


def preferred_port() -> str:
    """Return the configured preferred port, falling back to the default."""
    configured = os.environ.get(IMAGE_SERVICE_PORT_ENV, "").strip()
    return configured or DEFAULT_IMAGE_SERVICE_PORT


def port_file_path(log_directory: Path | str) -> str:
    """Resolve the handoff file and export it so the child writes to the same place.

    An exported ``OPENBILICLAW_IMAGE_SERVICE_PORT_FILE`` wins, which is what
    lets a test (or an operator) point both processes somewhere writable.
    """
    configured = os.environ.get(IMAGE_SERVICE_PORT_FILE_ENV, "").strip()
    path = configured or str(Path(log_directory) / PORT_FILE_NAME)
    os.environ[IMAGE_SERVICE_PORT_FILE_ENV] = path
    return path


def clear_published_port(path: str) -> None:
    """Drop a port published by an earlier run so a stale value cannot win."""
    if path.strip() == "":
        return
    with suppress(OSError):
        Path(path).unlink()


def await_published_port(
    path: str,
    *,
    timeout_seconds: float = DEFAULT_PUBLISH_TIMEOUT_SECONDS,
) -> str | None:
    """Wait for the child to publish a port.

    Returns ``None`` when nothing is published in time (the child crashed, the
    file is not writable, ...). Callers must then warn and fall back ---
    silently proxying to a port the child already reported as busy is exactly
    the failure this handoff exists to prevent.
    """
    if path.strip() == "":
        return None
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    while True:
        try:
            published = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            published = ""
        if published.isdigit() and 0 < int(published) <= _MAX_TCP_PORT:
            return str(int(published))
        if time.monotonic() >= deadline:
            return None
        time.sleep(_POLL_INTERVAL_SECONDS)


def publish_port(port: int | str, *, path: str | None = None) -> bool:
    """Child side: record the port that was actually bound.

    Written to a sibling temp file and moved into place, because the parent
    polls the handoff path: a direct write can be observed as ``"18"`` while
    ``18423`` is still on its way, and ``18`` parses as a perfectly valid port.

    Returns ``False`` when there is nothing to write to or the write fails, so
    the child can log it instead of dying over a cosmetic handoff.
    """
    raw_path = os.environ.get(IMAGE_SERVICE_PORT_FILE_ENV, "") if path is None else path
    target = raw_path.strip()
    if target == "":
        return False
    staging = f"{target}.{os.getpid()}.tmp"
    try:
        # The child owns the write so it also repairs a missing directory: a
        # first run whose ``logs/`` has not been created yet would otherwise
        # spend the parent's whole timeout learning nothing.
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(staging).write_text(str(port), encoding="utf-8")
        os.replace(staging, target)
    except OSError:
        with suppress(OSError):
            Path(staging).unlink()
        return False
    return True


def publish_url(port: int | str) -> str:
    """Parent side: point the API's image proxy at the port that really exists.

    The resolved port is written back into ``OPENBILICLAW_IMAGE_SERVICE_PORT``
    so a supervisor respawn keeps preferring the port we already wired up. A
    caller-supplied value is restored by ``build_restart_env()`` on an exec
    restart, so this does not rewrite the user's configuration.
    """
    resolved = str(port).strip()
    os.environ[IMAGE_SERVICE_PORT_ENV] = resolved
    url = f"http://127.0.0.1:{resolved}"
    os.environ[IMAGE_SERVICE_URL_ENV] = url
    return url
