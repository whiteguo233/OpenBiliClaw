"""HTTPS relay transport reusing the complete sponsored task/tool/embedding layer."""

from __future__ import annotations

import asyncio
import json
import threading
import time
import weakref
from contextlib import aclosing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx

from openbiliclaw.runtime.relay_release import validate_relay_url

from .base import LLMResponse, LLMStreamChunk
from .relay_auth import load_device_key, signed_headers, wire_json
from .sponsored_errors import SponsoredProtocolError, SponsoredUnavailableError, error_from_payload
from .sponsored_provider import SponsoredProvider, _coerce_usage

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Mapping
    from pathlib import Path

    from .sponsored_contracts import SponsoredTaskContract


@dataclass
class _SharedRelaySession:
    """Process-shared session state keyed by ``(relay_url, resolved_device_path)``.

    Tracks both monotonic and wall-clock expiration so system sleep/hibernation
    (where ``time.monotonic()`` pauses while the server's wall clock advances)
    never leaves the client believing an expired session is still valid.
    """

    token: str = ""
    mono_expires: float = 0.0
    wall_expires: float = 0.0

    def remaining_seconds(self) -> float:
        if not self.token:
            return 0.0
        return min(self.mono_expires - time.monotonic(), self.wall_expires - time.time())

    def is_fresh(self, *, margin: float = 60.0) -> bool:
        return self.remaining_seconds() > margin

    def update(self, token: str, ttl_seconds: float) -> None:
        self.token = token
        self.mono_expires = time.monotonic() + ttl_seconds
        self.wall_expires = time.time() + ttl_seconds

    def clear(self, expected_token: str | None = None) -> None:
        if expected_token is None or self.token == expected_token:
            self.token = ""
            self.mono_expires = 0.0
            self.wall_expires = 0.0


_SHARED_SESSIONS_GUARD = threading.Lock()
_SHARED_SESSIONS: dict[tuple[str, str], _SharedRelaySession] = {}
_SESSION_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[str, str], asyncio.Lock]
] = weakref.WeakKeyDictionary()


def _shared_session_for(
    relay_url: str, device_path: Path
) -> tuple[tuple[str, str], _SharedRelaySession]:
    key = (relay_url, str(device_path.resolve()))
    with _SHARED_SESSIONS_GUARD:
        session = _SHARED_SESSIONS.get(key)
        if session is None:
            session = _SharedRelaySession()
            _SHARED_SESSIONS[key] = session
        return key, session


def _session_lock_for(key: tuple[str, str]) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    locks = _SESSION_LOCKS.setdefault(loop, {})
    lock = locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        locks[key] = lock
    return lock


def clear_shared_relay_sessions() -> None:
    """Clear all process-shared relay sessions (used by tests and explicit resets)."""
    with _SHARED_SESSIONS_GUARD:
        for session in _SHARED_SESSIONS.values():
            session.clear()
        _SHARED_SESSIONS.clear()


class SponsoredRelayProvider(SponsoredProvider):
    """Each installation has its own identity; the SiliconFlow key stays remote."""

    def __init__(self, url: str, device_path: Path, **kwargs: Any) -> None:
        self.url = validate_relay_url(url)
        super().__init__(["relay", self.url], **kwargs)
        self._device_path = device_path.resolve()
        self._device = load_device_key(device_path)
        self._http = httpx.AsyncClient(
            timeout=self._request_timeout, follow_redirects=False, trust_env=False
        )
        self._session_key, self._session = _shared_session_for(self.url, self._device_path)
        self._parallel = asyncio.Semaphore(3)
        self._streaming = True

    @property
    def _token(self) -> str:
        return self._session.token

    @_token.setter
    def _token(self, value: str) -> None:
        self._session.token = value

    @property
    def _expires(self) -> float:
        return min(self._session.mono_expires, self._session.wall_expires)

    @_expires.setter
    def _expires(self, value: float) -> None:
        self._session.mono_expires = value
        if value <= 0:
            self._session.wall_expires = 0.0

    @property
    def runtime_running(self) -> bool:
        return bool(self._session.token) and not self._http.is_closed

    async def _ensure_started(self) -> None:
        await self._ensure_session_token()

    async def _ensure_session_token(self, *, force: bool = False) -> str:
        async with _session_lock_for(self._session_key):
            if not force and self._session.is_fresh(margin=60.0):
                return self._session.token
            body = b"{}"
            try:
                response = await self._http.post(
                    self.url + "/v1/session",
                    content=body,
                    headers=signed_headers(self._device, "/v1/session", body),
                )
                if response.status_code != 200:
                    self._session.clear()
                    self._reject(response)
                data = response.json()
                token = data.get("token")
                if (
                    not isinstance(token, str)
                    or not 32 <= len(token) <= 128
                    or data.get("expires_in") != 300
                ):
                    raise SponsoredProtocolError("invalid relay session")
                self._session.update(token, 300.0)
                self._policy_version = 1
                return token
            except (httpx.HTTPError, ValueError) as exc:
                raise SponsoredUnavailableError("relay session unavailable") from exc

    @staticmethod
    def _reject(response: httpx.Response) -> None:
        codes = {401: "AUTH_FAILED", 429: "RATE_LIMITED"}
        raise error_from_payload({"code": codes.get(response.status_code, "UPSTREAM_ERROR")})

    async def _frames(
        self, contract: SponsoredTaskContract, payload: Mapping[str, Any], *, stream: bool
    ) -> AsyncGenerator[dict[str, Any], None]:
        self._serialize_payload(payload, contract, None)
        body = wire_json(
            {
                "task_id": contract.task_id,
                "contract_version": contract.contract_version,
                "input": dict(payload),
                "stream": stream,
            }
        )
        async with self._parallel, self._observe_task(contract):
            for attempt in range(2):
                token = await self._ensure_session_token()
                headers = signed_headers(self._device, "/v1/task", body, token)
                yielded_any = False
                should_retry = False
                try:
                    async with (
                        asyncio.timeout(self._operation_timeout(contract.operation)),
                        self._http.stream(
                            "POST",
                            self.url + "/v1/task",
                            content=body,
                            headers=headers,
                            timeout=self._operation_timeout(contract.operation),
                        ) as response,
                    ):
                        if response.status_code != 200:
                            # Bounded error parsing, no upstream body in messages/logs.
                            raw = bytearray()
                            async for chunk in response.aiter_bytes():
                                raw.extend(chunk)
                                if len(raw) > 4096:
                                    break
                            if response.status_code == 401 and attempt == 0 and not yielded_any:
                                async with _session_lock_for(self._session_key):
                                    self._session.clear(expected_token=token)
                                should_retry = True
                            else:
                                if len(raw) > 4096:
                                    self._reject(response)
                                try:
                                    error = json.loads(raw).get("error", {})
                                except (ValueError, AttributeError):
                                    error = {}
                                if isinstance(error, dict) and isinstance(error.get("code"), str):
                                    raise error_from_payload({"code": error["code"]})
                                self._reject(response)
                        if should_retry:
                            continue
                        pending = bytearray()
                        terminal = False
                        async for chunk in response.aiter_bytes():
                            pending.extend(chunk)
                            if len(pending) > 16 * 1024 * 1024:
                                raise SponsoredProtocolError("relay response too large")
                            while b"\n" in pending:
                                line, _, pending = pending.partition(b"\n")
                                frame = json.loads(line)
                                if (
                                    terminal
                                    or not isinstance(frame, dict)
                                    or frame.get("type") not in {"delta", "result"}
                                ):
                                    raise SponsoredProtocolError("invalid relay frame")
                                if frame["type"] == "result":
                                    terminal = True
                                    if frame.get("ok") is not True:
                                        error = frame.get("error", {})
                                        raise error_from_payload(
                                            {
                                                "code": error.get("code", "UPSTREAM_ERROR")
                                                if isinstance(error, dict)
                                                else "UPSTREAM_ERROR"
                                            }
                                        )
                                yielded_any = True
                                yield frame
                        if pending or not terminal:
                            raise SponsoredProtocolError("relay response ended before terminal")
                        return
                except (httpx.HTTPError, TimeoutError) as exc:
                    raise SponsoredUnavailableError("relay connection interrupted") from exc
                except (ValueError, TypeError) as exc:
                    raise SponsoredProtocolError("invalid relay response") from exc

    @staticmethod
    def _response(frame: dict[str, Any], contract: SponsoredTaskContract) -> LLMResponse:
        return LLMResponse(
            content=str(frame.get("content") or ""),
            model=str(frame.get("model") or contract.model),
            instance_id="sponsored",
            provider="sponsored",
            usage=_coerce_usage(frame.get("usage")),
            raw=frame,
        )

    async def _execute_task_once(
        self,
        *,
        caller: str = "",
        task_id: str = "",
        contract_version: int | None = None,
        user_payload: Mapping[str, Any],
        user_text: str | None = None,
        system_prompt: str | None = None,
    ) -> LLMResponse:
        from .sponsored_errors import SponsoredContractMismatchError

        contract = self._resolve_contract(
            caller=caller, task_id=task_id, contract_version=contract_version
        )
        if system_prompt is not None and system_prompt != contract.system_prompt:
            raise SponsoredContractMismatchError("system prompt does not match contract")
        self._serialize_payload(user_payload, contract, user_text)
        result = None
        async with aclosing(self._frames(contract, user_payload, stream=False)) as frames:
            async for frame in frames:
                if frame["type"] != "result":
                    raise SponsoredProtocolError("unexpected delta")
                result = self._response(frame, contract)
        if result is None:
            raise SponsoredProtocolError("missing relay result")
        return result

    async def _stream_task_once(
        self, contract: SponsoredTaskContract, payload: Mapping[str, Any]
    ) -> AsyncGenerator[LLMStreamChunk, None]:
        frames = self._frames(contract, payload, stream=True)
        try:
            async for frame in frames:
                if frame["type"] == "delta":
                    if not isinstance(frame.get("content"), str):
                        raise SponsoredProtocolError("invalid relay delta")
                    yield LLMStreamChunk(delta=frame["content"])
                else:
                    yield LLMStreamChunk(response=self._response(frame, contract))
        finally:
            await frames.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()
