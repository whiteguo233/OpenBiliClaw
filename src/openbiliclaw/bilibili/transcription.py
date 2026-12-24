"""Local transcription of an explicitly requested public Bilibili video part."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from openbiliclaw.proc import no_window_kwargs
from openbiliclaw.sources.captions import CaptionTrack, Cue
from openbiliclaw.sources.research_documents import Document

from .api import BilibiliAPIClient

_BUSY = asyncio.Lock()
_PREVIEW_BYTES = 3 * 1024 * 1024
_MAX_BYTES = 128 * 1024 * 1024
_MAX_SECONDS = 1800


@dataclass(frozen=True)
class _Clip:
    duration: int
    finished: bool


def _cdn(url: str) -> bool:
    parts = urlsplit(url)
    return (
        parts.scheme == "https"
        and parts.username is None
        and parts.port in (443, None)
        and (parts.hostname or "").endswith(".bilivideo.com")
    )


async def _public_clip(bvid: str, cid: int, destination: Path, *, limit: int) -> _Clip | None:
    # Only media playable without credentials. Never send account headers to a CDN.
    client = BilibiliAPIClient()
    try:
        info = await client.get_play_info(bvid, cid=cid, qn=16)
    finally:
        await client.close()
    track = info.get("audio") or info.get("video") or {}
    url = str(track.get("url") or "")
    if not _cdn(url):
        return None
    headers = {
        "Range": f"bytes=0-{limit - 1}",
        "Referer": "https://www.bilibili.com/",
        "User-Agent": client.DEFAULT_USER_AGENT,
        "Accept-Encoding": "identity",
    }
    async with httpx.AsyncClient(trust_env=False, timeout=12) as http:
        for _ in range(3):
            async with http.stream("GET", url, headers=headers) as response:
                if response.is_redirect:
                    url = str(response.url.join(response.headers.get("location", "")))
                    if not _cdn(url):
                        return None
                    continue
                if response.status_code not in {200, 206}:
                    return None
                total = int(response.headers.get("Content-Length") or 0)
                if response.status_code == 206:
                    content_range = re.fullmatch(
                        r"bytes 0-([0-9]+)/([0-9]+)", response.headers.get("Content-Range", "")
                    )
                    if not content_range or int(content_range[1]) >= limit:
                        return None
                    total = int(content_range[2])
                with destination.open("wb") as target:
                    async for chunk in response.aiter_raw(65536):
                        target.write(chunk[: limit - target.tell()])
                        if target.tell() >= limit:
                            break
                    if not target.tell():
                        return None
                    return _Clip(int(info.get("duration") or 0), target.tell() == total)
    return None


async def _run(*args: str) -> bool:
    process = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        **no_window_kwargs(),
    )
    try:
        await process.wait()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return process.returncode == 0


def _result(
    title: str, data: dict[str, object], clip: _Clip, start: int, duration: float
) -> Document | None:
    segments = data.get("segments")
    if not isinstance(segments, list):
        return None
    cues = []
    for segment in segments:
        if not isinstance(segment, dict) or segment.get("no_speech_prob", 0) >= 0.6:
            continue
        text = str(segment.get("text") or "").strip()
        begin = segment.get("start")
        end = segment.get("end")
        if not text or not isinstance(begin, (int, float)) or not isinstance(end, (int, float)):
            continue
        if 0 <= begin < duration and end > begin:
            cues.append(Cue.from_seconds(text, start + begin, start + min(end, duration)))
    if not cues:
        return None
    track = CaptionTrack(tuple(cues))
    stop = start + int(duration)
    finished = clip.finished and clip.duration > 0 and stop >= clip.duration - 1
    complete = finished and start == 0
    span = f"{start // 60:02}:{start % 60:02}–{stop // 60:02}:{stop % 60:02}"
    scope = "整集" if complete else "片段"
    gap = "本机语音识别可能有误，不能作为发布字幕"
    if not finished:
        gap += f"。本次转写到第 {stop} 秒"
    return Document(
        title,
        track.text,
        "transcript",
        f"本机 Whisper {scope}转写 {span}",
        gap,
        str(data.get("language") or ""),
        track=track,
        complete=complete,
    )


async def transcribe_preview(
    bvid: str, cid: int, title: str, *, extended: bool = False, start: int = 0
) -> Document | None:
    """Transcribe a preview or one bounded segment with an already installed model."""
    ffmpeg, whisper = shutil.which("ffmpeg"), shutil.which("whisper")
    model = Path.home() / ".cache" / "whisper" / "tiny.pt"
    if not (ffmpeg and whisper and model.is_file()) or _BUSY.locked() or start < 0:
        return None
    seconds = _MAX_SECONDS if extended else 60
    try:
        async with _BUSY, asyncio.timeout(600 if extended else 45):
            with tempfile.TemporaryDirectory(prefix="obc-speech-") as directory:
                media = Path(directory) / "media.mp4"
                wav = Path(directory) / "audio.wav"
                clip = await _public_clip(
                    bvid, cid, media, limit=_MAX_BYTES if extended else _PREVIEW_BYTES
                )
                if not clip or (clip.duration and start >= clip.duration):
                    return None
                # Only local bytes from the checked CDN are visible to the MOV demuxer.
                decoded = await _run(
                    ffmpeg,
                    "-v",
                    "error",
                    "-nostdin",
                    "-protocol_whitelist",
                    "file",
                    "-f",
                    "mov",
                    "-ss",
                    str(start),
                    "-i",
                    str(media),
                    "-t",
                    str(seconds),
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-f",
                    "wav",
                    str(wav),
                )
                if not decoded and clip.finished:
                    return None
                with wave.open(str(wav), "rb") as stream:
                    duration = stream.getnframes() / stream.getframerate()
                if not 1 <= duration <= seconds + 0.1:
                    return None
                if not await _run(
                    whisper,
                    str(wav),
                    "--model",
                    str(model),
                    "--fp16",
                    "False",
                    "--output_format",
                    "json",
                    "--output_dir",
                    directory,
                    "--threads",
                    "3",
                    "--verbose",
                    "False",
                    "--condition_on_previous_text",
                    "False",
                ):
                    return None
                result = json.loads(wav.with_suffix(".json").read_text(encoding="utf-8"))
                return _result(title, result, clip, start, duration)
    except (
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        KeyError,
        EOFError,
        wave.Error,
        httpx.HTTPError,
    ):
        return None
