"""Identify refill tasks at the registry boundary without storing prompt text."""

from __future__ import annotations


def refill_logical_caller(messages: list[dict[str, str]]) -> str:
    """Read the request sections shared by the live and controlled registries."""
    if not messages or messages[-1].get("role") != "user":
        return "interactive_or_other"
    header, batch, _ = messages[-1]["content"].partition("\n<content_batch>\n")
    if batch:
        if "\n<tone_profile>\n" in header:
            return "refill.expression"
        if "\n<source_context>\n" in header:
            return "refill.evaluation"
    return "interactive_or_other"
