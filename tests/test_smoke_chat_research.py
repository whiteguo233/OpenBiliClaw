"""Offline chat smoke checks through the same POST, SSE, GET and CLI paths."""

from __future__ import annotations

import json
import runpy
import sys
from typing import Any

import httpx
import pytest
from scripts import smoke_chat_research as smoke

_GH = "https://github.com/fastapi/fastapi"
_OTHER = "https://github.com/pallets/flask"
_V2 = "https://www.v2ex.com/t/42"
_SHOP = "https://shop.example/abc"
_BOTH = f"对照 [A]({_GH}) 与 [B]({_V2})"
_ALL = {"github", "v2ex", "web"}
Trace = list[dict[str, Any]]


def _tool(name: str, args: dict[str, str], data: Any, step: int = 1) -> Trace:
    # Deliberately exercise more than one call sharing a step and name.
    key = {"tool_name": name, "step": step}
    return [
        {**key, "type": "tool_call", "arguments": args},
        {**key, "type": "tool_result", "ok": data is not None, "text": json.dumps(data)},
    ]


def _search(channel: str, url: str = "") -> Trace:
    web = channel == "web"
    return _tool(
        "search_web" if web else "search_platform_content",
        {"query": "Python", **({} if web else {"platform": channel})},
        {("results" if web else "items"): [{"url": url}]} if url else None,
    )


def _read(url: str, kind: str = "body", **page: Any) -> Trace:
    return _tool(
        "read_content",
        {"url": url},
        {"url": url, "content": "doc", "material": kind, **page},
        step=2,
    )


def _client(events: Trace, reply: str, *, durable: str | None = None) -> httpx.Client:
    def handle(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/chat/sessions":
            return httpx.Response(200, json={"session_id": "private-session"})
        if req.url.path == "/api/chat/turns":
            assert json.loads(req.content)["streaming"]
            return httpx.Response(200)
        if req.url.path == "/api/chat/agent/stream":
            text = "".join(
                f"event: {event}\ndata: {json.dumps({key: reply})}\n\n"
                for event, key in [("final", "text"), ("done", "reply")]
            )
            return httpx.Response(200, text=text)
        assert req.method == "GET" and req.url.path.startswith("/api/chat/turns/research-qa-")
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "reply": reply if durable is None else durable,
                "payload": {"agent_events": events},
            },
        )

    return httpx.Client(base_url="http://127.0.0.1", transport=httpx.MockTransport(handle))


def _two() -> Trace:
    return _search("github", _GH) + _search("v2ex", _V2) + _read(_GH) + _read(_V2)


@pytest.mark.parametrize("case", ["scoped", "all", "monitor"])
def test_completed_transport_without_evidence_never_passes(case: str) -> None:
    with _client(_search("github") + _search("v2ex"), "没有取得材料。") as client:
        got = smoke.run(client, case, all_platforms={"github", "v2ex"})
    assert got["flow_passed"] and got["failures"] == 2
    assert got["cited_primary"] == 0
    assert not got["quality_passed"] and not got["checks_passed"]


@pytest.mark.parametrize("note", ["模型服务未完成后续核对。", "本轮未能完成可靠对比。", ""])
def test_partial_even_when_two_inputs_are_cited(note: str) -> None:
    events = _read(_GH) + _read(_OTHER)
    if not note:
        events.append({"type": "step_limit_reached"})
    with _client(events, f"{note} [a]({_GH}) [b]({_OTHER})") as client:
        got = smoke.run(client, "links")
    assert got["flow_passed"] and got["cited_primary"] == 2
    assert not got["checks_passed"]


def test_links_allow_two_requested_repositories_on_one_site() -> None:
    with _client(_read(_GH) + _read(_OTHER), f"{_GH} {_OTHER}") as client:
        assert smoke.run(client, "links")["checks_passed"]


@pytest.mark.parametrize("text", ["无原文", f"{_GH} {_V2}1", _BOTH + " https://unread.test/"])
def test_requires_exact_citations_and_rejects_unread_links(text: str) -> None:
    with _client(_two(), text) as client:
        assert not smoke.run(client, "scoped")["checks_passed"]


def test_durable_disagreement_fails_independently_of_evidence() -> None:
    with _client(_two(), _BOTH, durable="other") as client:
        got = smoke.run(client, "scoped")
    assert got["quality_passed"] and not got["flow_passed"] and not got["checks_passed"]


def test_does_not_count_titles_snapshots_or_local_bodies_as_live() -> None:
    trace = _two()[:6] + _read(_V2, "snapshot") + _read(_V2, "title")
    trace += _read(_V2, item_key="v2ex:id") + _read(_GH)
    trace[-2]["arguments"]["scope"] = "collected"
    with _client(trace, _BOTH) as client:
        got = smoke.run(client, "scoped")
    assert got["primary_documents"] == got["cited_live_sources"] == 1
    assert not got["checks_passed"]


def test_distinct_sites_not_fragments_or_same_platform() -> None:
    trace = _two()[:6] + _read(_OTHER) + _search("web")
    with _client(trace, f"{_GH} {_OTHER}") as client:
        got = smoke.run(client, "all", all_platforms=_ALL)
    assert got["all_coverage_passed"] and got["cited_primary"] == 2
    assert not got["quality_passed"] and not got["checks_passed"]


@pytest.mark.parametrize(
    ("offer", "ok"),
    [
        ({}, True),
        ({"currency": "USD"}, False),
        ({"price": "1200"}, False),
        ({"product": "ACME A123"}, False),
        ({"terms": "会员价"}, False),
    ],
)
def test_monitor_price_model_and_currency_must_match(offer: dict[str, str], ok: bool) -> None:
    row = {"product": "ACME A123-X", "currency": "CNY", "price": "1400", **offer}
    events = _search("web", _SHOP) + _read(_SHOP, "web_text", offers=[row])
    with _client(events, f"- [ACME A123-X]({_SHOP}) **1400 CNY**") as client:
        assert smoke.run(client, "monitor")["checks_passed"] is ok


@pytest.mark.parametrize(
    ("args", "coverage"),
    [
        ([], None),
        (["--all-platforms", "github,v2ex"], False),
        (["--all-platforms", "github,v2ex,web"], True),
    ],
)
def test_cli_requires_all_channel_manifest_for_full_acceptance(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    args: list[str],
    coverage: bool | None,
) -> None:
    client = _client(_two() + _search("web"), _BOTH)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client)
    monkeypatch.setattr(sys, "argv", [smoke.__file__, "--port", "18761", *args, "all"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(smoke.__file__, run_name="__main__")
    out = capsys.readouterr().out
    assert "https:" not in out and "private-session" not in out
    got = json.loads(out)
    assert got["quality_passed"] and got["all_coverage_passed"] is coverage
    assert got["checks_passed"] == (coverage is True)
    assert exc.value.code == (0 if coverage else 1)
