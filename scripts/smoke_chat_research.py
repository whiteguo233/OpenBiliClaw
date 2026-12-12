"""Opt-in chat acceptance run against a running, isolated loopback API.

Creates sessions, uses enabled sources and calls the configured model. Never
prints tool payloads, model text, URLs, session IDs or credentials.
"""

from __future__ import annotations

import argparse
import json
import time
from typing import Any

import httpx

_CASES = {
    "links": "只用以下两个链接，对比两个框架的用途。分别引用两个完整 URL。https://github.com/fastapi/fastapi 和 https://github.com/pallets/flask",
    "scoped": "只看 GitHub 和 V2EX 搜索「Python」，跨平台对比学习资料，附原文。",
    "all": "全平台搜索「Python」，跨平台比较适合初学者的资源，附原文。",
    "monitor": "我现在想买一台显示器，预算一千到两千元，主要用来办公，推荐哪款？",
}


def run(client: httpx.Client, case: str) -> dict[str, Any]:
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
        c["arguments"].get("platform") for c in calls if c["tool_name"] == "search_platform_content"
    }
    if case == "links":
        complete &= all(
            c["tool_name"] in {"read_content", "read_webpage"}
            and c["arguments"].get("url")
            in {"https://github.com/fastapi/fastapi", "https://github.com/pallets/flask"}
            for c in calls
        )
    if case == "scoped":
        complete &= platforms == {"github", "v2ex"} and all(
            c["tool_name"] in {"search_platform_content", "read_content", "read_webpage"}
            for c in calls
        )
    opened = set()
    primary = set()
    for e in results:
        if e["tool_name"] not in {"read_content", "read_webpage"} or not e.get("ok"):
            continue
        page = json.loads(e["text"])
        url = page.get("url")
        if url and page.get("content"):
            opened.add(url)
            if (
                page.get("material") in {"readme", "body", "subtitles", "web_text"}
                or e["tool_name"] == "read_webpage"
            ):
                primary.add(url)
    if case == "links":
        complete &= len(primary) == 2
    else:
        complete &= bool(platforms)
    return {
        "case": case,
        "checks_passed": complete,
        "elapsed_seconds": round(time.monotonic() - start, 1),
        "tools": len(calls),
        "platform_count": len(platforms),
        "failures": sum(not e.get("ok") for e in results),
        "opened": len(opened),
        "primary_documents": len(primary),
        "cited_primary": sum(u in final for u in primary),
        "model_interrupted": "模型服务未完成" in final,
        "comparison_incomplete": "未能完成可靠对比" in final,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=int, help="Isolated API port on 127.0.0.1")
    parser.add_argument("cases", choices=tuple(_CASES), nargs="+")
    args = parser.parse_args()
    passed = True
    with httpx.Client(
        base_url=f"http://127.0.0.1:{args.port}", timeout=900, trust_env=False
    ) as client:
        for case in args.cases:
            result = run(client, case)
            print(json.dumps(result), flush=True)
            passed &= result["checks_passed"]
    raise SystemExit(0 if passed else 1)
