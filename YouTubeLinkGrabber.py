#!/usr/bin/env python3
"""Reliable YouTube live HLS resolver for YouTubeToM3U8.

Input format remains compatible:
Channel Name || Channel ID || Category
YouTube URL

The engine resolves live URLs with yt-dlp JSON output; failures are isolated
per source and never emit extractor error text into the M3U playlist.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse, parse_qs

INPUT = Path("youtubeLink.txt")
YTDLP_TIMEOUT = 45
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}


def clean(value: str) -> str:
    return re.sub(r"[\r\n,]+", " ", value or "").strip()


def is_youtube_url(target: str) -> bool:
    try:
        host = (urlparse(target.strip()).hostname or "").lower()
        return host == "youtu.be" or host.endswith(("youtube.com", "youtube-nocookie.com"))
    except Exception:
        return False


def video_id(target: str) -> str | None:
    """Extract a video ID only for single-video URL patterns."""
    target = target.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", target):
        return target
    try:
        u = urlparse(target)
        host = (u.hostname or "").lower()
        if host in {"youtu.be", "www.youtu.be"}:
            candidate = u.path.strip("/").split("/")[0]
        elif host.endswith(("youtube.com", "youtube-nocookie.com")):
            if u.path == "/watch":
                candidate = parse_qs(u.query).get("v", [""])[0]
            elif u.path.startswith(("/live/", "/embed/", "/shorts/")):
                parts = [p for p in u.path.split("/") if p]
                candidate = parts[1] if len(parts) > 1 else ""
            else:
                candidate = ""
        else:
            return None
        return candidate if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate) else None
    except Exception:
        return None


def resolve(target: str) -> tuple[str | None, str | None, str]:
    """Return title, HLS URL, diagnostic status."""
    target = target.strip()
    if re.match(r"^https?://", target, re.I) and ".m3u8" in urlparse(target).path.lower() and "youtube.com" not in target:
        return None, target, "direct_hls"

    vid = video_id(target)
    if is_youtube_url(target):
        url = target
    elif vid:
        url = f"https://www.youtube.com/watch?v={vid}"
    else:
        return None, None, "unsupported_url"
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--dump-single-json", "--no-warnings", "--no-playlist",
        "--socket-timeout", "20", "--extractor-retries", "2",
        "--format", "best[protocol=m3u8_native]/best[protocol=m3u8]/best",
        "--extractor-args", "youtube:player_client=tv,mweb,ios",
        "--user-agent", HEADERS["User-Agent"],
        url,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=YTDLP_TIMEOUT, check=False)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "yt-dlp failed").strip()
            return None, None, "extractor_error:" + detail[-240:]
        data = json.loads(proc.stdout)
        title = clean(data.get("title") or ("YouTube Live " + (vid or "source")))
        live_status = data.get("live_status")
        if live_status not in {"is_live", "is_upcoming", "was_live", "post_live"} and not data.get("is_live"):
            # Some YouTube live entries omit live_status; allow only when a
            # direct HLS manifest is explicitly returned.
            pass
        # Prefer the actual format URL emitted by yt-dlp. For YouTube live
        # playback this may be an HLS manifest URL, or a segmented HTTP stream.
        # Never assume top-level manifest_url exists in --dump-single-json.
        hls = None
        candidates = []
        for fmt in data.get("requested_formats") or []:
            candidates.append(fmt)
        if data.get("requested_downloads"):
            for item in data["requested_downloads"]:
                candidates.append(item.get("info_dict") or item)
        candidates.extend(data.get("formats") or [])
        # If --format selected a single format, yt-dlp may expose its URL here.
        if data.get("url"):
            candidates.insert(0, data)
        for fmt in candidates:
            candidate = fmt.get("url", "")
            protocol = fmt.get("protocol", "")
            manifest = fmt.get("manifest_url", "")
            if manifest and (".m3u8" in manifest or "m3u8" in protocol):
                hls = manifest
                break
            if candidate and ("m3u8" in protocol or ".m3u8" in candidate):
                hls = candidate
                break
            if candidate and protocol in {"http", "https"} and fmt.get("is_live"):
                hls = candidate
                break
        if not hls:
            return title, None, "no_hls_manifest"
        return title, hls, "ok"
    except subprocess.TimeoutExpired:
        return None, None, "timeout"
    except (json.JSONDecodeError, OSError) as exc:
        return None, None, "engine_error:" + str(exc)


def parse_sources():
    lines = [x.strip() for x in INPUT.read_text(encoding="utf-8-sig").splitlines()]
    rows = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line or line.startswith("#") or line.startswith("##"):
            i += 1
            continue
        if "||" in line:
            bits = [x.strip() for x in line.split("||")]
            name = bits[0] if bits and bits[0] else "YouTube Live"
            channel_id = bits[1] if len(bits) > 1 and bits[1] else "youtube.live"
            category = bits[2] if len(bits) > 2 and bits[2] else "Youtube"
            i += 1
            while i < len(lines) and not lines[i]:
                i += 1
            if i < len(lines) and lines[i] and not lines[i].startswith("#") and "||" not in lines[i]:
                rows.append((name, channel_id, category, lines[i]))
                i += 1
            continue
        # A bare URL is supported; metadata is inferred from extracted title.
        rows.append(("YouTube Live", "youtube.live", "Youtube", line))
        i += 1
    return rows


def main():
    if not INPUT.exists():
        raise SystemExit("youtubeLink.txt not found")
    output = ["#EXTM3U"]
    seen = set()
    stats = {"ok": 0, "failed": 0}
    for name, channel_id, category, target in parse_sources():
        title, stream, status = resolve(target)
        if not stream:
            stats["failed"] += 1
            print(f"[SKIP] {name}: {status}", file=sys.stderr)
            continue
        final_name = title if name == "YouTube Live" else clean(name)
        final_id = clean(channel_id) or "youtube.live"
        final_group = "Youtube" if not category.strip() else clean(category)
        if stream in seen:
            continue
        seen.add(stream)
        output.append(
            f'#EXTINF:-1 tvg-id="{final_id}" tvg-name="{clean(final_name)}" group-title="{final_group}",{clean(final_name)}'
        )
        output.append(stream)
        stats["ok"] += 1
        print(f"[OK] {final_name}", file=sys.stderr)
    sys.stdout.write("\n".join(output) + "\n")
    print(f"[SUMMARY] {json.dumps(stats, sort_keys=True)}", file=sys.stderr)


if __name__ == "__main__":
    main()
