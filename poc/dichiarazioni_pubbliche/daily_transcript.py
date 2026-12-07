"""Public YouTube subtitles as the captured text of a video item.

The vertical slice reads the public subtitle track with yt-dlp instead of
publishing the video description, which is not what the person said.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from dichiarazioni_pubbliche.source_watcher import FetchedBytes

SUBTITLE_LANGS = "it.*,it,it-orig"
TIMEOUT_SECONDS = 300
_TAG = re.compile(r"<[^>]+>")
# Auto-captions carry stage noise and speaker-change arrows, not spoken words.
_NOISE = re.compile(r"\[(?:applausi?|musica|risate|sovrapposizione)[^\]]*\]|>>")
_SKIP_PREFIX = ("WEBVTT", "NOTE", "Kind:", "Language:", "STYLE", "REGION")
_SPACE = re.compile(r"\s+")


class TranscriptUnavailable(RuntimeError):
    """No public subtitle track: the item is skipped, never guessed."""


def transcript_text(payload: str) -> str:
    """Cue lines in order, without timing markers or rolling repetitions."""
    kept: list[str] = []
    for raw in payload.splitlines():
        line = _NOISE.sub(" ", _TAG.sub("", raw)).strip()
        if (
            not line or line.startswith(_SKIP_PREFIX) or "-->" in line
            or line.isdigit()
        ):
            continue
        if not kept:
            kept.append(line)
        else:
            _extend(kept, line)
    return _SPACE.sub(" ", " ".join(kept)).strip()


def _extend(kept: list[str], line: str) -> None:
    """Auto-captions repeat and extend the previous cue word by word."""
    last = kept[-1]
    if line == last or line in last or last.endswith(line):
        return
    if line.startswith(last) or last in line:
        kept[-1] = line
        return
    for size in range(min(len(last), len(line)), 2, -1):
        if last.endswith(line[:size]):
            kept[-1] = last + line[size:]
            return
    kept.append(line)


def subtitle_file(directory: Path) -> Path:
    files = sorted(directory.glob("*.vtt"))
    if not files:
        raise TranscriptUnavailable("DP638_YOUTUBE_SUBTITLES_MISSING")
    for wanted in (".it.vtt", ".it-orig.vtt", ".it-origin.vtt", ".en.vtt"):
        matches = [path for path in files if path.name.endswith(wanted)]
        if matches:
            return matches[0]
    return files[0]


def transcript_fetcher(url: str, *, max_response_bytes: int = 0) -> FetchedBytes:
    # A user unit's PATH does not include ~/.local/bin.
    binary = shutil.which("yt-dlp") or str(Path.home() / ".local/bin/yt-dlp")
    if not Path(binary).is_file():
        raise TranscriptUnavailable("DP638_YTDLP_MISSING")
    # Node is already installed on the consumer; yt-dlp only enables Deno by default.
    node = shutil.which("node") or str(Path.home() / ".nvm/current/bin/node")
    runtime = ["--js-runtimes", f"node:{node}"] if Path(node).is_file() else []
    with tempfile.TemporaryDirectory(prefix="dp638-yt-") as directory:
        root = Path(directory)
        result = subprocess.run(
            [
                binary, *runtime, "--write-auto-subs", "--write-subs", "--sub-langs", SUBTITLE_LANGS,
                "--sub-format", "vtt", "--skip-download", "--no-progress",
                "-o", str(root / "%(id)s"), url,
            ],
            capture_output=True, timeout=TIMEOUT_SECONDS, check=False,
        )
        # A partial failure still leaves the file we need; a missing file does not.
        text = transcript_text(subtitle_file(root).read_text(errors="replace"))
    if len(text) < 200:
        raise TranscriptUnavailable("DP638_YOUTUBE_TRANSCRIPT_TOO_SHORT")
    body = text.encode()
    return FetchedBytes(
        body=body, final_url=url, status_code=200, media_type="text/plain",
        charset="utf-8", content_length=len(body),
    )
