"""Download YouTube videos/audio via yt-dlp.

Thin subprocess wrapper around the ``yt-dlp`` CLI; ``yt-dlp`` must be on PATH.
"""
from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path
from typing import List, Optional

from tutubo import backoff


def _family_args(family: Optional[str]) -> List[str]:
    from tutubo.transport import resolve_family
    return {"ipv4": ["--force-ipv4"], "ipv6": ["--force-ipv6"]}.get(resolve_family(family), [])


def _require_ytdlp() -> None:
    """Raise RuntimeError if the ``yt-dlp`` binary is not on PATH."""
    if not shutil.which("yt-dlp"):
        raise RuntimeError(
            "yt-dlp not found. Install it with: uv pip install yt-dlp "
            "(without uv: pip install yt-dlp)"
        )


def _run(cmd: List[str]) -> "subprocess.CompletedProcess":
    """Run yt-dlp once. A pause the shared back-off holds stops it before it starts; a bot check in its output starts one."""
    backoff.check("download")
    started = time.time()
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        if backoff.failed("download", result.stderr):
            raise backoff.paused("download")
        raise RuntimeError(f"yt-dlp failed:\n{result.stderr}")
    backoff.after_success("download", started)
    return result


def download(url: str, output_path: str = ".", audio_only: bool = False,
             quality: Optional[str] = None, filename: Optional[str] = None,
             family: Optional[str] = None) -> str:
    """Download a YouTube video or audio track using yt-dlp.

    :param url:        YouTube watch URL.
    :param output_path: Directory to save the file (default: current directory).
    :param audio_only: Extract audio only (mp3). Default False.
    :param quality:    Video quality hint, e.g. ``"720"``, ``"1080"``, ``"best"``.
                       Ignored when ``audio_only=True``.
    :param filename:   Output filename stem (without extension). Optional.
    :param family:      ``"ipv4"`` / ``"ipv6"`` passes ``--force-ipv4`` / ``--force-ipv6``;
                       defaults to :func:`tutubo.transport.set_default_family`.
    :returns:          Path to the downloaded file.
    """
    _require_ytdlp()
    Path(output_path).mkdir(parents=True, exist_ok=True)

    template = str(Path(output_path) / (f"{filename}.%(ext)s" if filename else "%(title)s.%(ext)s"))

    cmd = ["yt-dlp", "--no-playlist", *_family_args(family), "-o", template]

    if audio_only:
        cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "0"]
    else:
        fmt = f"bestvideo[height<={quality}]+bestaudio/best[height<={quality}]" if quality else "bestvideo+bestaudio/best"
        cmd += ["-f", fmt, "--merge-output-format", "mp4"]

    cmd.append(url)
    result = _run(cmd)

    # Parse the output filename from yt-dlp's stdout
    for line in reversed(result.stdout.splitlines()):
        if "[download] Destination:" in line:
            return line.split("Destination:")[-1].strip()
        if "[ExtractAudio] Destination:" in line:
            return line.split("Destination:")[-1].strip()
        if "Merging formats into" in line:
            return line.split('"')[1]

    # Fallback: find the newest file in output_path matching expected extensions
    exts = {".mp3", ".mp4", ".webm", ".mkv", ".m4a", ".ogg"}
    files = sorted(
        (p for p in Path(output_path).iterdir() if p.suffix in exts),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if files:
        return str(files[0])
    raise RuntimeError(f"yt-dlp reported success but no output file found in {output_path!r}")


def download_playlist(playlist_url: str, output_path: str = ".",
                      audio_only: bool = False, quality: Optional[str] = None,
                      family: Optional[str] = None) -> List[str]:
    """Download all videos in a playlist.

    :returns: List of downloaded file paths.
    """
    _require_ytdlp()
    Path(output_path).mkdir(parents=True, exist_ok=True)

    template = str(Path(output_path) / "%(playlist_index)s - %(title)s.%(ext)s")
    cmd = ["yt-dlp", *_family_args(family), "-o", template]

    if audio_only:
        cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "0"]
    else:
        fmt = f"bestvideo[height<={quality}]+bestaudio/best" if quality else "bestvideo+bestaudio/best"
        cmd += ["-f", fmt, "--merge-output-format", "mp4"]

    cmd.append(playlist_url)
    result = _run(cmd)

    paths = []
    for line in result.stdout.splitlines():
        if "[download] Destination:" in line:
            paths.append(line.split("Destination:")[-1].strip())
    return paths
