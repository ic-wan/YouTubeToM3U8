#!/usr/bin/env python3
"""YouTube live/video source resolver producing an IPTV M3U playlist.

Input format (compatible with the historical repository):
Channel Name || Channel ID || Category
YouTube URL

Playlist URLs are expanded into individual entries. Extractor diagnostics go
only to stderr; stdout always remains a valid M3U document.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlparse

INPUT = Path("youtubeLink.txt")
REQUEST_TIMEOUT = 45
PLAYLIST_LIMIT = 30
MAX_WORKERS = 6
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "Chrome/131.0.0.0 Safari/537.36"
)


def clean(value: str) -> str:
    return re.sub(r"[\r\n,]+", " ", value or "").strip()


def is_youtube_url(target: str) -> bool:
    try:
        host = (urlparse(target.strip()).hostname or "").lower().rstrip(".")
        allowed = ("youtube.com", "youtube-nocookie.com", "youtu.be")
        return any(host == domain or host.endswith("." + domain) for domain in allowed)
    except Exception:
        return False


def video_id(target: str) -> str | None:
    target = target.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", target):
        return target
    try:
        parsed = urlparse(target)
        host = (parsed.hostname or "").lower().rstrip(".")
        if not is_youtube_url(target):
            return None
        if host == "youtu.be" or host.endswith(".youtu.be"):
            candidate = parsed.path.strip("/").split("/")[0]
        elif host == "youtube.com" or host.endswith(".youtube.com") or host == "youtube-nocookie.com" or host.endswith(".youtube-nocookie.com"):
            if parsed.path == "/watch":
                candidate = parse_qs(parsed.query).get("v", [""])[0]
            elif parsed.path.startswith(("/live/", "/embed/", "/shorts/")):
                parts = [part for part in parsed.path.split("/") if part]
                candidate = parts[1] if len(parts) > 1 else ""
            else:
                candidate = ""
        else:
            return None
        return candidate if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate) else None
    except Exception:
        return None


def run_ytdlp(url: str, args: list[str]) -> dict:
    command = [
        sys.executable, "-m", "yt_dlp",
        "--dump-single-json",
        "--no-warnings",
        "--no-call-home",
        "--socket-timeout", "20",
        "--extractor-retries", "2",
        "--user-agent", USER_AGENT,
        *args,
        url,
    ]
    result = subprocess.run(
        command, capture_output=True, text=True,
        timeout=REQUEST_TIMEOUT, check=False,
    )
    if result.returncode != 0:
        message = (result.stderr or result.stdout or "yt-dlp returned an error").strip()
        raise RuntimeError(message[-500:])
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("yt-dlp did not return valid JSON") from exc


def is_playlist_source(target: str) -> bool:
    """Return true only for YouTube playlist URLs, not individual watch URLs."""
    parsed = urlparse(target.strip())
    playlist_id = parse_qs(parsed.query).get("list", [""])[0]
    return is_youtube_url(target) and bool(playlist_id) and parsed.path != "/watch"


def expand_source(target: str) -> list[tuple[str, str]]:
    """Expand playlists into title/URL pairs; ordinary URLs remain one item."""
    target = target.strip()
    if not is_playlist_source(target):
        return [("", target)]

    data = run_ytdlp(
        target,
        ["--flat-playlist", "--playlist-end", str(PLAYLIST_LIMIT)],
    )
    expanded = []
    for item in data.get("entries") or []:
        if not item:
            continue
        item_id = item.get("id")
        item_url = item.get("webpage_url") or item.get("original_url")
        if not item_url and item_id:
            item_url = f"https://www.youtube.com/watch?v={item_id}"
        if item_url:
            expanded.append((clean(item.get("title") or ""), item_url))
    if not expanded:
        raise RuntimeError("Playlist tidak berisi video yang dapat dibaca")
    return expanded


def extract_stream(target: str) -> tuple[str, str, str]:
    """Return title, direct media URL and source video ID."""
    parsed = urlparse(target)
    if (
        parsed.scheme in {"http", "https"}
        and ".m3u8" in parsed.path.lower()
        and not is_youtube_url(target)
    ):
        return "YouTube source", target, ""

    if not is_youtube_url(target) and not video_id(target):
        raise RuntimeError("URL tidak dikenali sebagai URL YouTube atau HLS")
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", target.strip()):
        target = f"https://www.youtube.com/watch?v={target.strip()}"

    data = run_ytdlp(
        target,
        [
            "--no-playlist",
            "--js-runtimes", "node",
            "--format", "best[protocol*=m3u8]/best[acodec!=none][vcodec!=none]/best",
        ],
    )
    title = clean(data.get("title") or "YouTube Stream")
    vid = data.get("id") or video_id(target) or ""

    # --dump-single-json normally exposes the selected format at top level.
    stream_url = data.get("url")
    if not stream_url:
        choices = list(data.get("requested_formats") or [])
        choices.extend(data.get("formats") or [])
        for fmt in choices:
            candidate = fmt.get("url")
            if not candidate:
                continue
            protocol = (fmt.get("protocol") or "").lower()
            has_audio = fmt.get("acodec") not in (None, "none")
            has_video = fmt.get("vcodec") not in (None, "none")
            if "m3u8" in protocol or ".m3u8" in candidate:
                stream_url = candidate
                break
            if has_audio and has_video:
                stream_url = candidate
                break
    if not stream_url:
        raise RuntimeError("yt-dlp tidak menemukan URL media yang dapat diputar")
    return title, stream_url, vid


def parse_sources() -> list[tuple[str, str, str, str]]:
    if not INPUT.exists():
        raise FileNotFoundError(f"{INPUT} not found")
    lines = [line.strip() for line in INPUT.read_text(encoding="utf-8-sig").splitlines()]
    rows = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line or line.startswith("#"):
            index += 1
            continue
        if "||" in line:
            fields = [part.strip() for part in line.split("||")]
            name = fields[0] if fields and fields[0] else "YouTube Stream"
            channel_id = fields[1] if len(fields) > 1 and fields[1] else "youtube.stream"
            category = fields[2] if len(fields) > 2 and fields[2] else "Youtube"
            index += 1
            while index < len(lines) and not lines[index]:
                index += 1
            if index < len(lines) and lines[index] and "||" not in lines[index]:
                rows.append((name, channel_id, category, lines[index]))
                index += 1
            continue
        rows.append(("YouTube Stream", "youtube.stream", "Youtube", line))
        index += 1
    return rows


def resolve_source(source: tuple[str, str, str, str]) -> dict:
    """Resolve one configured source without mutating shared playlist state."""
    source_name, source_id, _category, target = source
    result = {
        "youtube_source": is_youtube_url(target) or video_id(target) is not None,
        "expanded": 0,
        "truncated": 0,
        "failed": 0,
        "youtube_ok": 0,
        "entries": [],
        "errors": [],
    }
    try:
        items = expand_source(target)
    except Exception as exc:
        result["failed"] += 1
        result["errors"].append(f"[PLAYLIST-ERROR] {source_name}: {exc}")
        return result

    result["expanded"] = len(items)
    # yt-dlp is deliberately capped at PLAYLIST_LIMIT. Reaching that cap
    # means completeness is unknown; report it explicitly instead of
    # confusing a large set of independent video URLs with a truncated playlist.
    result["truncated"] = int(
        is_playlist_source(target) and len(items) >= PLAYLIST_LIMIT
    )
    for item_title, item_url in items:
        try:
            extracted_title, stream_url, vid = extract_stream(item_url)
            title = (
                extracted_title
                if source_name in {"YouTube Stream", "YouTube Playlist", "YouTube Live"}
                else clean(source_name if len(items) == 1 else item_title or extracted_title)
            )
            title = clean(title or item_title or "YouTube Stream")
            base_id = clean(source_id) or "youtube.stream"
            entry_id = f"{base_id}.{vid}" if len(items) > 1 and vid else base_id
            result["entries"].append((title, entry_id, stream_url))
            if is_youtube_url(item_url) or video_id(item_url) is not None:
                result["youtube_ok"] += 1
        except Exception as exc:
            result["failed"] += 1
            result["errors"].append(f"[SOURCE-ERROR] {item_url}: {exc}")
    return result


def main() -> None:
    output = ["#EXTM3U"]
    seen_urls = set()
    stats = {"ok": 0, "failed": 0, "expanded": 0, "truncated": 0, "youtube_sources": 0, "youtube_ok": 0}
    sources = parse_sources()

    # Bounded concurrency reduces total runtime while limiting simultaneous
    # requests to YouTube. executor.map preserves input order for stable M3U output.
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        for result in executor.map(resolve_source, sources):
            stats["youtube_sources"] += int(result["youtube_source"])
            stats["expanded"] += result["expanded"]
            stats["truncated"] += result.get("truncated", 0)
            stats["failed"] += result["failed"]
            stats["youtube_ok"] += result["youtube_ok"]
            for message in result["errors"]:
                print(message, file=sys.stderr)

            for title, entry_id, stream_url in result["entries"]:
                if stream_url in seen_urls:
                    continue
                seen_urls.add(stream_url)
                output.append(
                    f'#EXTINF:-1 tvg-id="{entry_id}" '
                    f'tvg-name="{title}" group-title="Youtube",{title}'
                )
                output.append(stream_url)
                stats["ok"] += 1
                print(f"[OK] {title}", file=sys.stderr)

    sys.stdout.write("\n".join(output) + "\n")
    print(f"[SUMMARY] {json.dumps(stats, sort_keys=True)}", file=sys.stderr)
    if stats["ok"] == 0:
        raise SystemExit("Tidak ada stream berhasil diekstrak; playlist dianggap gagal.")
    # Direct HLS sources are valid fallback entries even when all YouTube URLs fail.
    # The caller can safely merge these known-good streams without aborting the pipeline.


if __name__ == "__main__":
    main()
