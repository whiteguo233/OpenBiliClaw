"""Native caption timing shared by video readers, local ASR and chat downloads."""

from __future__ import annotations

import math
from dataclasses import dataclass

# Bound the optional file in a durable turn separately from the model's context.
MAX_TRACK_BYTES = 512 * 1024


@dataclass(frozen=True, slots=True)
class Cue:
    """One source cue. Unknown endpoints stay unknown instead of guessing duration."""

    text: str
    start_ms: int | None
    end_ms: int | None

    @classmethod
    def from_seconds(cls, text: str, start: object, end: object) -> Cue:
        def millis(value: object) -> int | None:
            if isinstance(value, (float, int)) and 0 <= value < 360000 and math.isfinite(value):
                return round(value * 1000)
            return None

        return cls(text.strip(), millis(start), millis(end))

    def line(self) -> str:
        if self.start_ms is None:
            return self.text
        minutes, second = divmod(self.start_ms // 1000, 60)
        return f"[{minutes:02}:{second:02}] {self.text}"


@dataclass(frozen=True, slots=True)
class CaptionTrack:
    """Keep source timings separate from the character-paged tool view."""

    cues: tuple[Cue, ...]

    @property
    def text(self) -> str:
        return "\n".join(c.line() for c in self.cues)

    def attachment(self, *, complete: bool) -> dict[str, object] | None:
        """Return one bounded, lossless track for the UI, never a partial file labeled full."""
        import json

        if not self.cues or len(self.cues) > 20000:
            return None
        rows = [(c.start_ms, c.end_ms, c.text) for c in self.cues]
        if (
            len(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode())
            > MAX_TRACK_BYTES
        ):
            return None
        return {"cues": rows, "complete": complete}
