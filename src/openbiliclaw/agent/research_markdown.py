"""Exclude code examples from research evidence and citations."""

from __future__ import annotations

import re

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_INLINE_TICKS = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", re.S)
_BLOCKQUOTE = re.compile(r"^(?: {0,3}> ?)+")


def without_markdown_code(
    text: str, *, inline: bool = True, keep_indented_lists: bool = False
) -> str:
    """Mask fenced blocks and optionally inline code without joining separate text."""
    fence = ""
    prose: list[str] = []
    for line in text.splitlines():
        match = _FENCE.fullmatch(_BLOCKQUOTE.sub("", line))
        if fence:
            if match and match[1].startswith(fence) and not match[2].strip():
                fence = ""
            prose.append("")
        elif match:
            fence = match[1]
            prose.append("")
        elif (
            inline
            and line.startswith(("    ", "\t"))
            and not (keep_indented_lists and re.match(r"(?:[-+*]|\d+[.、)])\s", line.lstrip()))
        ):
            prose.append("")
        else:
            prose.append(line)
    joined = "\n".join(prose)
    return (
        _INLINE_TICKS.sub(lambda match: re.sub(r"[^\n]", " ", match[0]), joined)
        if inline
        else joined
    )


_GUIDED_LINK = re.compile(r"- \[来源 \d{1,2}\]\((https?://[^\s<>()\[\]`\\]+)\)")


def unwrap_guided_citations(text: str, allowed: set[str]) -> str:
    """Unwrap only top-level markdown fences whose entire body copies the guide."""
    lines = text.splitlines(keepends=True)
    result: list[str] = []
    fence = ""
    start = 0
    guided = False
    for i, raw in enumerate(lines):
        line = raw.rstrip("\r\n")
        match = _FENCE.fullmatch(_BLOCKQUOTE.sub("", line))
        if not match:
            continue
        if fence:
            if not match[1].startswith(fence) or match[2].strip():
                continue
            if guided and not _BLOCKQUOTE.match(line):
                body = [row.strip() for row in lines[start + 1 : i] if row.strip()]
                if body and all(
                    (link := _GUIDED_LINK.fullmatch(row)) is not None and link[1] in allowed
                    for row in body
                ):
                    result.extend(lines[:start])
                    result.append("\n" + "\n".join(body) + "\n\n")
                    # Use placeholders so subsequent block indices remain unchanged.
                    lines[: i + 1] = [""] * (i + 1)
            fence = ""
        else:
            fence, start = match[1], i
            guided = match[2].strip().lower() == "markdown" and not _BLOCKQUOTE.match(line)
    return "".join((*result, *lines))
