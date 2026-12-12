"""Optional local speech preview for an explicitly requested public video part."""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import wave
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from openbiliclaw.sources.research_documents import Document, timed_line

from .api import BilibiliAPIClient

_MAX_BYTES = 3 * 1024 * 1024
_BUSY = asyncio.Lock()


async def _public_clip(bvid: str, cid: int) -> bytes:
    # Only media playable without credentials. Never forward account headers to a CDN.
    client = BilibiliAPIClient()
    try:
        info = await client.get_play_info(bvid, cid=cid, qn=16)
    finally:
        await client.close()
    track = info.get("audio") or info.get("video") or {}
    url = str(track.get("url") or "")
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.username is not None
        or parts.port not in (443, None)
        or not (parts.hostname or "").endswith(".bilivideo.com")
    ):
        return b""
    headers = {
        "Range": f"bytes=0-{_MAX_BYTES - 1}",
        "Referer": "https://www.bilibili.com/",
        "User-Agent": BilibiliAPIClient.DEFAULT_USER_AGENT,
        "Accept-Encoding": "identity",
    }
    async with (
        httpx.AsyncClient(trust_env=False, timeout=8) as http,
        http.stream("GET", url, headers=headers) as response,
    ):
        if response.status_code not in {200, 206}:
            return b""
        if response.status_code == 206 and not response.headers.get("Content-Range", "").startswith(
            "bytes 0-"
        ):
            return b""
        data = bytearray()
        async for chunk in response.aiter_raw(65536):
            data.extend(chunk[: _MAX_BYTES - len(data)])
            if len(data) == _MAX_BYTES:
                break
        return bytes(data)


async def _run(*args: str, data: bytes | None = None) -> bool:
    process = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE if data else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        await process.communicate(data)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return process.returncode == 0


async def transcribe_preview(bvid: str, cid: int, title: str) -> Document | None:
    """Try at most one minute, with a preinstalled Whisper binary and local model only."""
    ffmpeg = shutil.which("ffmpeg")
    whisper = shutil.which("whisper")
    model = Path.home() / ".cache" / "whisper" / "tiny.pt"
    if not (ffmpeg and whisper and model.is_file()) or _BUSY.locked():
        return None
    try:
        async with _BUSY, asyncio.timeout(45):
            clip = await _public_clip(bvid, cid)
            if not clip:
                return None
            with tempfile.TemporaryDirectory(prefix="obc-speech-") as directory:
                wav = Path(directory) / "audio.wav"
                # A bounded prefix can end midway through a media packet.
                await _run(
                    ffmpeg,
                    "-v",
                    "error",
                    "-nostdin",
                    "-protocol_whitelist",
                    "pipe",
                    "-f",
                    "mov",
                    "-i",
                    "pipe:0",
                    "-t",
                    "60",
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-f",
                    "wav",
                    str(wav),
                    data=clip,
                )
                with wave.open(str(wav), "rb") as stream:
                    seconds = stream.getnframes() // stream.getframerate()
                if not 3 <= seconds <= 60:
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
                text = "\n".join(
                    timed_line(s["start"], s["text"].strip())
                    for s in result["segments"]
                    if s["text"].strip()
                    and 0 <= s["start"] < seconds
                    and s.get("no_speech_prob", 0) < 0.6
                )
                if text:
                    return Document(
                        title,
                        text,
                        "transcript",
                        f"本机 Whisper 转写开头约 {seconds} 秒",
                        "仅为音频片段的自动识别，可能有误，不能作为发布字幕或全片原文",
                        str(result.get("language") or ""),
                    )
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
    return None
