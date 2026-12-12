"""Opt-in chat acceptance run against a running, isolated loopback API.

Creates sessions, uses enabled sources and calls the configured model. Never
prints tool payloads, model text, URLs, session IDs or credentials.
Exit zero requires flow, minimum evidence and (for 'all') an explicit coverage
manifest. This does not certify that the cited sources support the conclusions.
"""

from __future__ import annotations

import argparse
import json
import re
import time
from collections import defaultdict, deque
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlsplit

import httpx

from openbiliclaw.sources.link_ingest import extract_urls
from openbiliclaw.sources.platforms import infer_source_platform_from_url

_CASES = {
    "links": "只用以下两个链接，对比两个框架的用途。分别引用两个完整 URL。https://github.com/fastapi/fastapi 和 https://github.com/pallets/flask",
    "scoped": "只看 GitHub 和 V2EX 搜索「Python」，跨平台对比学习资料，附原文。",
    "all": "全平台搜索「Python」，跨平台比较适合初学者的资源，附原文。",
    "monitor": "我现在想买一台显示器，预算一千到两千元，主要用来办公，推荐哪款？",
}


_READ = {"read_content", "read_webpage"}
_SCOPED = {"github", "v2ex"}


def _source(url: str) -> str:
    """Use the same platform families and public host fallback as ResearchTurn."""
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            return ""
        return infer_source_platform_from_url(url) or parts.hostname.removeprefix("www.")
    except ValueError:
        return ""


def _budget_match(offers: list[dict[str, Any]], url: str, answer: str) -> bool:
    """Conservative match to the purchase renderer, not a claim of offer validity."""
    for offer in offers:
        if not isinstance(offer, dict) or offer.get("terms") or offer.get("currency") != "CNY":
            continue
        product = str(offer.get("product") or "").strip()
        try:
            price = Decimal(str(offer.get("price")))
        except InvalidOperation:
            continue
        if not price.is_finite() or not 1000 <= price <= 2000 or not re.search(r"\d", product):
            continue
        # Do not combine a model, price and source from different candidate rows.
        for line in answer.splitlines():
            if url not in extract_urls(line):
                continue
            visible = line.replace(url, "")
            if re.search(rf"(?<![\w-]){re.escape(product)}(?![\w-])", visible, re.I) and re.search(
                rf"(?<![\d.,-]){re.escape(str(price))}\s+CNY\b", visible
            ):
                return True
    return False


def run(
    client: httpx.Client, case: str, *, all_platforms: set[str] | None = None
) -> dict[str, Any]:
    """Check final event, durable replay, channel boundaries and evidence depth separately."""
    session = client.post("/api/chat/sessions", json={"title": "Research QA " + case})
    body = {
        "session": "desktop",
        "session_id": session.raise_for_status().json()["session_id"],
        "scope": "chat",
        "turn_id": f"research-qa-{time.time_ns()}",
        "message": _CASES[case],
    }
    client.post("/api/chat/turns", json={**body, "streaming": True}).raise_for_status()
    event = final = done = ""
    start = time.monotonic()
    with client.stream("POST", "/api/chat/agent/stream", json=body) as stream:
        stream.raise_for_status()
        for line in stream.iter_lines():
            if line.startswith("event:"):
                event = line[6:].strip()
            if line.startswith("data:") and event in {"final", "done"}:
                data = json.loads(line[5:])
                if event == "final":
                    final = data["text"]
                else:
                    done = data["reply"]
    row = client.get("/api/chat/turns/" + str(body["turn_id"])).raise_for_status().json()
    events = row["payload"]["agent_events"]
    calls = [e for e in events if e["type"] == "tool_call"]
    results = [e for e in events if e["type"] == "tool_result"]

    def key(e: dict[str, Any]) -> tuple[int, str]:
        return e["step"], e["tool_name"]

    complete = bool(
        final
        and final == done == row["reply"]
        and row["status"] == "completed"
        and sorted(map(key, calls)) == sorted(map(key, results))
    )
    platforms = {
        c.get("arguments", {}).get("platform")
        for c in calls
        if c["tool_name"] == "search_platform_content"
    } - {None, ""}
    requested = set(extract_urls(_CASES[case]))
    if case == "links":
        complete &= all(
            c["tool_name"] in _READ and c.get("arguments", {}).get("url") in requested
            for c in calls
        )
    if case == "scoped":
        complete &= platforms == _SCOPED and all(
            c["tool_name"] == "search_platform_content"
            or c["tool_name"] in _READ
            and _source(c.get("arguments", {}).get("url", "")) in _SCOPED
            for c in calls
        )

    # Multiple sequential calls can share (step, name). Retain call order within
    # that key even when the planner has issued several searches in parallel.
    pending: dict[tuple[int, str], deque[dict[str, Any]]] = defaultdict(deque)
    for call in calls:
        pending[key(call)].append(call.get("arguments", {}))
    attempted: set[str] = set()
    hits: set[str] = set()
    opened: set[str] = set()
    primary: set[str] = set()
    cited = set(extract_urls(final))
    budget_match = False
    for result in results:
        name = result["tool_name"]
        if not pending[key(result)]:
            continue
        args = pending[key(result)].popleft()
        search = name in {"search_platform_content", "search_web"}
        channel = "web" if name == "search_web" else str(args.get("platform") or "")
        if search:
            if not channel or (
                case != "monitor" and str(args.get("query")).strip().lower() != "python"
            ):
                continue
            attempted.add(channel)
        if not result.get("ok") or result.get("truncated") or not (search or name in _READ):
            continue
        try:
            page = json.loads(result.get("text") or "{}")
        except json.JSONDecodeError:
            continue
        if not isinstance(page, dict):
            continue
        if search:
            rows = page.get("results" if name == "search_web" else "items") or []
            if isinstance(rows, list) and any(
                isinstance(r, dict) and _source(str(r.get("url") or "")) for r in rows
            ):
                hits.add(channel)
            continue
        url = str(page.get("url") or "")
        content = page.get("content")
        if not _source(url) or not isinstance(content, str) or not content.strip():
            continue
        opened.add(url)
        if args.get("item_key") or "scope" in args or page.get("item_key"):
            continue
        kind = page.get("material") or ("web_text" if name == "read_webpage" else "")
        if kind not in {"readme", "body", "subtitles", "web_text"}:
            continue
        primary.add(url)
        if case == "monitor" and url in cited:
            budget_match |= _budget_match(page.get("offers") or [], url, final)

    cited_primary = primary & cited
    sources = {_source(url) for url in cited_primary}
    interrupted = "模型服务未完成" in final or any(e["type"] == "error" for e in events)
    incomplete = "未能完成可靠对比" in final or "综合回答的引用未通过核对" in final
    limited = any(e["type"] == "step_limit_reached" for e in events)
    # The service currently signals provider fallback in the final text only.
    quality = not (interrupted or incomplete or limited or cited - opened)
    coverage = None
    if case == "links":
        complete &= len(primary) == 2
        quality &= cited_primary == requested
    else:
        complete &= bool(platforms or (case == "monitor" and "web" in attempted))
        if case == "monitor":
            quality &= bool(hits) and budget_match
        elif case == "scoped":
            quality &= sources == _SCOPED and hits == _SCOPED and attempted == _SCOPED
        else:
            quality &= len(hits) >= 2 and len(sources) >= 2
            if all_platforms:
                coverage = attempted == all_platforms
    return {
        "case": case,
        "checks_passed": complete and quality and (case != "all" or coverage is True),
        "flow_passed": complete,
        "quality_passed": quality,
        "all_coverage_passed": coverage,
        "search_channels_with_hits": len(hits),
        "cited_live_sources": len(sources),
        "step_limit_reached": limited,
        "elapsed_seconds": round(time.monotonic() - start, 1),
        "tools": len(calls),
        "platform_count": len(platforms),
        "failures": sum(not e.get("ok") for e in results),
        "opened": len(opened),
        "primary_documents": len(primary),
        "cited_primary": len(cited_primary),
        "model_interrupted": interrupted,
        "comparison_incomplete": incomplete,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=int, help="Isolated API port on 127.0.0.1")
    parser.add_argument(
        "--all-platforms",
        help="Expected enabled search channels for 'all', e.g. github,v2ex,web "
        "(include enabled topic channels). Without this manifest, coverage is unknown "
        "and 'all' exits nonzero even if the available evidence passes.",
    )
    parser.add_argument("cases", choices=tuple(_CASES), nargs="+")
    args = parser.parse_args()
    expected = {p.strip() for p in (args.all_platforms or "").split(",") if p.strip()}
    passed = True
    with httpx.Client(
        base_url=f"http://127.0.0.1:{args.port}", timeout=900, trust_env=False
    ) as client:
        for case in args.cases:
            result = run(client, case, all_platforms=expected)
            print(json.dumps(result), flush=True)
            passed &= result["checks_passed"]
    raise SystemExit(0 if passed else 1)
