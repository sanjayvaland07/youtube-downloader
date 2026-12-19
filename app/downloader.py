from __future__ import annotations

import copy
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, quote, urlparse

import yt_dlp

BASE_DIR = Path(__file__).resolve().parent.parent

ALLOWED_AUDIO_BITRATES = [
    (320, "320 kbps", "Studio quality"),
    (256, "256 kbps", "High quality"),
    (192, "192 kbps", "Balanced (recommended)"),
    (128, "128 kbps", "Standard"),
    (96, "96 kbps", "Compact file size"),
]

QUALITY_BADGES = {
    4320: "8K UHD",
    2160: "4K UHD",
    1440: "2K QHD",
    1080: "Full HD",
    720: "HD",
    480: "SD",
    360: "Standard",
    240: "Low",
    144: "Data Saver",
}

INFO_CACHE_TTL_SECONDS = 600
INFO_CACHE_MAX_ITEMS = max(5, int(os.getenv("INFO_CACHE_MAX_ITEMS", "50")))
RANGE_CHUNK_SIZE = 512 * 1024  # 512 KB chunks saturate YouTube CDN fast
RANGE_WORKERS = max(1, int(os.getenv("RANGE_WORKERS", "10")))

_info_cache_lock = threading.Lock()
_info_cache: dict[str, tuple[float, dict[str, Any]]] = {}

RETRY_PROFILES: list[tuple[str, dict[str, Any]]] = [
    ("default", {}),
    ("IPv4", {"source_address": "0.0.0.0"}),
    ("fallback client", {"extractor_args": {"youtube": {"player_client": ["android_vr", "tv_samsung", "web"]}}}),
]


def find_ffmpeg_path() -> Optional[str]:
    """Locate ffmpeg binary from system PATH or bundled imageio-ffmpeg."""
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.isfile(exe):
            return exe
    except Exception:
        pass
    return None


def find_js_runtime() -> Optional[dict[str, dict[str, str]]]:
    """Detect Node.js runtime so yt-dlp can solve YouTube JS challenges reliably."""
    node_path = shutil.which("node")
    if node_path:
        return {"node": {"path": node_path}}
    return None


def _base_ydl_opts() -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "nocolor": True,
        "windowsfilenames": True,
        "socket_timeout": 20,
        "retries": 5,
        "fragment_retries": 5,
        "concurrent_fragment_downloads": 8,
        "http_chunk_size": 10 * 1024 * 1024,
        "buffersize": 1024 * 1024,
    }
    ffmpeg_path = find_ffmpeg_path()
    if ffmpeg_path:
        opts["ffmpeg_location"] = ffmpeg_path
    js_runtimes = find_js_runtime()
    if js_runtimes:
        opts["js_runtimes"] = js_runtimes
    cookies_file = os.getenv("YT_DLP_COOKIES_FILE", "").strip()
    if cookies_file and os.path.isfile(cookies_file):
        opts["cookiefile"] = cookies_file
    return opts


def validate_url(raw_url: str) -> str:
    url = raw_url.strip()
    if not url:
        raise ValueError("Please enter a valid URL.")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("URL must start with http:// or https://")
    return url


def _extract_playlist_hint(url: str) -> tuple[bool, Optional[str], bool]:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    list_id = qs.get("list", [None])[0]
    if not list_id:
        return False, None, False
    playlist_url = f"https://www.youtube.com/playlist?list={list_id}"
    is_pure_playlist = parsed.path.rstrip("/").endswith("/playlist")
    return is_pure_playlist, playlist_url, True


def _strip_playlist_param(url: str) -> str:
    parsed = urlparse(url)
    if parsed.netloc.endswith("youtube.com") and parsed.path == "/watch":
        qs = parse_qs(parsed.query)
        v = qs.get("v", [None])[0]
        if v:
            return f"https://www.youtube.com/watch?v={v}"
    return url


def _cache_key(url: str) -> str:
    clean = _strip_playlist_param(url.strip())
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})", clean)
    return f"yt:{m.group(1)}" if m else clean


def _set_cached_info(url: str, info: dict[str, Any]) -> None:
    if info.get("_type") == "playlist":
        return
    now = time.time()
    key = _cache_key(url)
    with _info_cache_lock:
        expired = [k for k, (ts, _) in _info_cache.items() if now - ts > INFO_CACHE_TTL_SECONDS]
        for k in expired:
            _info_cache.pop(k, None)
        while len(_info_cache) >= INFO_CACHE_MAX_ITEMS:
            oldest_key = min(_info_cache, key=lambda k: _info_cache[k][0])
            _info_cache.pop(oldest_key, None)
        _info_cache[key] = (now, copy.deepcopy(info))


def _get_cached_info(url: str) -> Optional[dict[str, Any]]:
    key = _cache_key(url)
    now = time.time()
    with _info_cache_lock:
        entry = _info_cache.get(key)
        if not entry:
            return None
        ts, info = entry
        if now - ts > INFO_CACHE_TTL_SECONDS:
            _info_cache.pop(key, None)
            return None
        return copy.deepcopy(info)


def _evict_cached_info(url: str) -> None:
    with _info_cache_lock:
        _info_cache.pop(_cache_key(url), None)


def format_duration(seconds: Optional[float | int]) -> str:
    if seconds is None:
        return ""
    total = int(round(seconds))
    if total < 0:
        return ""
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def _pick_thumbnail(info: dict[str, Any]) -> Optional[str]:
    thumb = info.get("thumbnail")
    if thumb:
        return thumb
    thumbs = info.get("thumbnails") or []
    if thumbs:
        best = max(thumbs, key=lambda t: (t.get("width") or 0) * (t.get("height") or 0))
        return best.get("url")
    return None


def _estimate_stream_size(fmt: dict[str, Any], duration: Optional[float]) -> Optional[int]:
    size = fmt.get("filesize") or fmt.get("filesize_approx")
    if size:
        return int(size)
    tbr = fmt.get("tbr") or fmt.get("vbr") or fmt.get("abr")
    if tbr and duration:
        return int(tbr * 1000 / 8 * duration)
    return None


def _build_video_formats(info: dict[str, Any]) -> list[dict[str, Any]]:
    formats = info.get("formats") or []
    duration = info.get("duration")

    best_audio_size = 0
    for f in formats:
        if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none"):
            est = _estimate_stream_size(f, duration) or 0
            if f.get("ext") == "m4a" or best_audio_size == 0:
                if est > best_audio_size:
                    best_audio_size = est

    by_height: dict[int, dict[str, Any]] = {}
    for f in formats:
        vcodec = f.get("vcodec")
        height = f.get("height")
        if not vcodec or vcodec == "none" or not height:
            continue
        height = int(height)
        if height < 144:
            continue

        ext = (f.get("ext") or "").lower()
        fps = f.get("fps") or 0
        is_h264 = vcodec.startswith("avc1") or vcodec.startswith("h264")
        is_mp4 = ext == "mp4"
        has_audio = f.get("acodec") not in (None, "none")
        est_video = _estimate_stream_size(f, duration) or 0
        total_est = est_video if has_audio else (est_video + best_audio_size if est_video else 0)

        score = (
            1 if is_h264 else 0,
            1 if is_mp4 else 0,
            round(float(fps)),
            f.get("tbr") or f.get("vbr") or 0,
        )

        existing = by_height.get(height)
        if not existing or score > existing["_score"]:
            codec_hint = (
                "H.264"
                if is_h264
                else ("AV1" if vcodec.startswith("av01") else ("VP9" if vcodec.startswith("vp") else ext.upper()))
            )
            by_height[height] = {
                "_score": score,
                "height": height,
                "label": f"{height}p" + (f" {int(round(fps))}fps" if fps and fps > 30 else ""),
                "quality_badge": QUALITY_BADGES.get(height, ""),
                "fps": float(fps) if fps else None,
                "filesize_approx": total_est if total_est > 0 else None,
                "codec_hint": codec_hint,
                "is_best": False,
            }

    sorted_heights = sorted(by_height.keys(), reverse=True)
    result: list[dict[str, Any]] = []
    if sorted_heights:
        top = by_height[sorted_heights[0]]
        result.append(
            {
                "height": None,
                "label": f"Best Available ({top['height']}p)",
                "quality_badge": "Recommended",
                "fps": top["fps"],
                "filesize_approx": top["filesize_approx"],
                "codec_hint": top["codec_hint"],
                "is_best": True,
            }
        )
    for h in sorted_heights:
        item = dict(by_height[h])
        item.pop("_score", None)
        result.append(item)

    if not result:
        result.append(
            {
                "height": None,
                "label": "Best Available",
                "quality_badge": "Auto",
                "fps": None,
                "filesize_approx": None,
                "codec_hint": "MP4",
                "is_best": True,
            }
        )
    return result


def _build_audio_bitrates(duration: Optional[float]) -> list[dict[str, Any]]:
    return [
        {
            "bitrate": br,
            "label": label,
            "description": desc,
            "filesize_approx": int(br * 1000 / 8 * duration) if duration else None,
        }
        for br, label, desc in ALLOWED_AUDIO_BITRATES
    ]


def fetch_info(raw_url: str, expand_playlist: bool = False) -> dict[str, Any]:
    url = validate_url(raw_url)
    is_pure_playlist, playlist_url, has_playlist_param = _extract_playlist_hint(url)

    should_expand = is_pure_playlist or (expand_playlist and has_playlist_param)
    target_url = (
        playlist_url if (should_expand and playlist_url) else (_strip_playlist_param(url) if not should_expand else url)
    )

    opts = _base_ydl_opts()
    if should_expand:
        opts["extract_flat"] = "in_playlist"
        opts["noplaylist"] = False
    else:
        opts["noplaylist"] = True

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target_url, download=False)

    if not info:
        raise ValueError("Could not extract video information from this URL.")

    if info.get("_type") == "playlist" or (should_expand and "entries" in info):
        raw_entries = [e for e in (info.get("entries") or []) if e]
        entries = []
        for idx, entry in enumerate(raw_entries, start=1):
            entry_id = entry.get("id") or str(idx)
            entry_url = entry.get("url") or entry.get("webpage_url") or ""
            if entry_url and not entry_url.startswith("http"):
                entry_url = f"https://www.youtube.com/watch?v={entry_url}"
            if not entry_url and entry.get("id"):
                entry_url = f"https://www.youtube.com/watch?v={entry['id']}"
            dur = entry.get("duration")
            thumb = _pick_thumbnail(entry)
            if not thumb and entry_id and re.match(r"^[A-Za-z0-9_-]{11}$", entry_id):
                thumb = f"https://i.ytimg.com/vi/{entry_id}/mqdefault.jpg"
            entries.append(
                {
                    "index": idx,
                    "id": entry_id,
                    "title": entry.get("title") or f"Video {idx}",
                    "url": entry_url,
                    "duration": dur,
                    "duration_string": format_duration(dur),
                    "thumbnail": thumb,
                    "channel": entry.get("channel") or entry.get("uploader") or "",
                }
            )

        return {
            "type": "playlist",
            "id": info.get("id") or uuid.uuid4().hex[:8],
            "title": info.get("title") or "Untitled Playlist",
            "url": info.get("webpage_url") or target_url,
            "channel": info.get("channel") or info.get("uploader") or "",
            "duration": None,
            "duration_string": "",
            "view_count": info.get("view_count"),
            "upload_date": info.get("modified_date") or info.get("upload_date"),
            "thumbnail": _pick_thumbnail(info) or (entries[0]["thumbnail"] if entries else None),
            "has_playlist_param": True,
            "playlist_url": playlist_url or target_url,
            "video_formats": [
                {"height": None, "label": "Best Available", "quality_badge": "Recommended", "fps": None, "filesize_approx": None, "codec_hint": "MP4", "is_best": True},
                {"height": 2160, "label": "2160p", "quality_badge": "4K UHD", "fps": None, "filesize_approx": None, "codec_hint": "MP4", "is_best": False},
                {"height": 1440, "label": "1440p", "quality_badge": "2K QHD", "fps": None, "filesize_approx": None, "codec_hint": "MP4", "is_best": False},
                {"height": 1080, "label": "1080p", "quality_badge": "Full HD", "fps": None, "filesize_approx": None, "codec_hint": "MP4", "is_best": False},
                {"height": 720, "label": "720p", "quality_badge": "HD", "fps": None, "filesize_approx": None, "codec_hint": "MP4", "is_best": False},
                {"height": 480, "label": "480p", "quality_badge": "SD", "fps": None, "filesize_approx": None, "codec_hint": "MP4", "is_best": False},
                {"height": 360, "label": "360p", "quality_badge": "Standard", "fps": None, "filesize_approx": None, "codec_hint": "MP4", "is_best": False},
            ],
            "audio_bitrates": _build_audio_bitrates(None),
            "playlist_count": len(entries),
            "entries": entries,
        }

    duration = info.get("duration")
    _set_cached_info(target_url, info)
    return {
        "type": "video",
        "id": info.get("id") or uuid.uuid4().hex[:8],
        "title": info.get("title") or "Untitled Video",
        "url": info.get("webpage_url") or target_url,
        "channel": info.get("channel") or info.get("uploader") or "",
        "duration": duration,
        "duration_string": format_duration(duration),
        "view_count": info.get("view_count"),
        "upload_date": info.get("upload_date"),
        "thumbnail": _pick_thumbnail(info),
        "has_playlist_param": has_playlist_param,
        "playlist_url": playlist_url if has_playlist_param else None,
        "video_formats": _build_video_formats(info),
        "audio_bitrates": _build_audio_bitrates(duration),
        "playlist_count": 0,
        "entries": [],
    }


def _sanitize_filename(name: str, max_len: int = 120) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "youtube_media"
    return cleaned[:max_len].strip(" .")


def build_download_filename(
    title: str,
    format_type: str,
    resolution: Optional[int],
    audio_bitrate: int,
) -> str:
    base = _sanitize_filename(title)
    if format_type == "mp3":
        return f"{base} [{audio_bitrate}kbps].mp3"
    tag = f"{resolution}p" if resolution else "best"
    return f"{base} [{tag}].mp4"


def build_content_disposition(filename: str) -> str:
    ascii_fallback = re.sub(r"[^\x20-\x7e]", "_", filename).replace('"', "'")
    utf8_encoded = quote(filename, safe="")
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{utf8_encoded}"


def _select_streams(
    info: dict[str, Any],
    format_type: str,
    resolution: Optional[int],
) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    """Return (video_fmt, audio_fmt). If muxed, video_fmt has audio and audio_fmt is None."""
    formats = [f for f in (info.get("formats") or []) if f.get("url")]
    if not formats:
        raise ValueError("No downloadable streams found for this video.")

    audio_only = [f for f in formats if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none")]

    def is_http_direct(f: dict[str, Any]) -> int:
        proto = (f.get("protocol") or "").lower()
        return 1 if proto in ("http", "https") else 0

    def audio_score(f: dict[str, Any]) -> tuple:
        ext = (f.get("ext") or "").lower()
        acodec = (f.get("acodec") or "").lower()
        is_m4a = 1 if (ext == "m4a" or "mp4a" in acodec) else 0
        return (is_m4a, is_http_direct(f), f.get("abr") or f.get("tbr") or 0)

    def any_audio_score(f: dict[str, Any]) -> tuple:
        return (is_http_direct(f), f.get("abr") or f.get("tbr") or 0)

    if format_type == "mp3":
        if audio_only:
            return None, max(audio_only, key=any_audio_score)
        with_audio = [f for f in formats if f.get("acodec") not in (None, "none")]
        if with_audio:
            return None, max(with_audio, key=any_audio_score)
        raise ValueError("No audio stream found for this video.")

    video_only = [f for f in formats if f.get("vcodec") not in (None, "none") and f.get("acodec") == "none"]
    muxed = [f for f in formats if f.get("vcodec") not in (None, "none") and f.get("acodec") not in (None, "none")]

    def video_score(f: dict[str, Any]) -> tuple:
        ext = (f.get("ext") or "").lower()
        vcodec = (f.get("vcodec") or "").lower()
        is_h264 = 1 if (vcodec.startswith("avc1") or vcodec.startswith("h264")) else 0
        is_mp4 = 1 if ext == "mp4" else 0
        return (
            is_h264,
            is_mp4,
            is_http_direct(f),
            f.get("height") or 0,
            round(float(f.get("fps") or 0)),
            f.get("tbr") or f.get("vbr") or 0,
        )

    candidates = video_only
    if resolution:
        exact = [f for f in candidates if int(f.get("height") or 0) == resolution]
        if exact:
            candidates = exact
        else:
            le = [f for f in candidates if 0 < int(f.get("height") or 0) <= resolution]
            candidates = le if le else candidates

    if candidates and audio_only:
        return max(candidates, key=video_score), max(audio_only, key=audio_score)

    mux_candidates = muxed
    if resolution:
        le = [f for f in muxed if 0 < int(f.get("height") or 0) <= resolution]
        if le:
            mux_candidates = le
    if mux_candidates:
        return max(mux_candidates, key=video_score), None

    raise ValueError("No matching video stream found for the requested resolution.")


def _extract_raw_info(url: str, extra_opts: dict[str, Any]) -> dict[str, Any]:
    opts = _base_ydl_opts()
    opts["noplaylist"] = True
    opts.update(extra_opts)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        raise ValueError("Could not extract video information.")
    return info


def _resolve_exact_size(fmt: dict[str, Any]) -> Optional[int]:
    """Return exact stream byte length, or probe Content-Range if missing."""
    size = fmt.get("filesize")
    if size and int(size) > 0:
        return int(size)
    proto = (fmt.get("protocol") or "").lower()
    if proto not in ("http", "https"):
        return None
    url = fmt["url"]
    headers = dict(fmt.get("http_headers") or {})
    if "googlevideo.com" in url:
        sep = "&" if "?" in url else "?"
        req_url = f"{url}{sep}range=0-0"
    else:
        req_url = url
        headers["Range"] = "bytes=0-0"
    try:
        req = urllib.request.Request(req_url, headers=headers)
        with urllib.request.urlopen(req, timeout=10) as resp:
            cr = resp.headers.get("Content-Range", "")
            m = re.search(r"/(\d+)$", cr)
            if m:
                return int(m.group(1))
            cl = resp.headers.get("Content-Length")
            if cl and int(cl) > 1:
                return int(cl)
    except Exception:
        pass
    return None


def _download_range_chunk(
    url: str,
    headers: dict[str, str],
    start: int,
    end: int,
    retries: int = 4,
) -> bytes:
    is_googlevideo = "googlevideo.com" in url
    sep = "&" if "?" in url else "?"
    req_url = f"{url}{sep}range={start}-{end}" if is_googlevideo else url
    req_headers = dict(headers)
    if not is_googlevideo:
        req_headers["Range"] = f"bytes={start}-{end}"

    expected = end - start + 1
    last_err: Optional[Exception] = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(req_url, headers=req_headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = resp.read()
            if len(data) == expected:
                return data
            if attempt == retries - 1 and data:
                return data
            last_err = IOError(f"Short read: got {len(data)}/{expected} bytes")
        except Exception as exc:
            last_err = exc
        time.sleep(0.25 * (attempt + 1))
    raise RuntimeError(f"Chunk {start}-{end} failed: {last_err}")


def _parallel_download_stream(fmt: dict[str, Any], out_path: Path) -> bool:
    """
    Download a direct HTTP stream using parallel &range= requests (~5-8 MB/s on YouTube).
    Returns True on success, False if caller should fall back to yt-dlp.
    """
    proto = (fmt.get("protocol") or "").lower()
    if proto not in ("http", "https"):
        return False
    total = _resolve_exact_size(fmt)
    if not total or total <= 0:
        return False

    url = fmt["url"]
    headers = {k: str(v) for k, v in (fmt.get("http_headers") or {}).items()}
    ranges = [(i, min(i + RANGE_CHUNK_SIZE - 1, total - 1)) for i in range(0, total, RANGE_CHUNK_SIZE)]
    workers = min(RANGE_WORKERS, max(1, len(ranges)))

    write_lock = threading.Lock()
    with open(out_path, "wb") as fh:
        fh.truncate(total)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(_download_range_chunk, url, headers, s, e): s for s, e in ranges
            }
            for fut in as_completed(futures):
                start = futures[fut]
                chunk = fut.result()
                with write_lock:
                    fh.seek(start)
                    fh.write(chunk)
    return out_path.is_file() and out_path.stat().st_size == total


def _run_ffmpeg_to_file(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        err = proc.stderr.decode(errors="ignore").strip()
        raise RuntimeError(err or "FFmpeg failed while processing media.")


def _ytdlp_download_fallback(
    url: str,
    format_type: str,
    resolution: Optional[int],
    audio_bitrate: int,
    out_dir: Path,
    extra_opts: dict[str, Any],
) -> Path:
    tag = f"{audio_bitrate}kbps" if format_type == "mp3" else (f"{resolution}p" if resolution else "best")
    opts = _base_ydl_opts()
    opts.update(extra_opts)
    opts.update(
        {
            "outtmpl": str(out_dir / f"%(title).110B [%(id)s] [{tag}].%(ext)s"),
            "noplaylist": True,
            "overwrites": True,
        }
    )
    if format_type == "mp3":
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": str(audio_bitrate)},
            {"key": "FFmpegMetadata"},
        ]
        opts["postprocessor_args"] = {"extractaudio": ["-threads", "0"]}
    else:
        if resolution:
            h = int(resolution)
            opts["format"] = (
                f"bestvideo[height={h}][ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
                f"bestvideo[height={h}][ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo[height={h}]+bestaudio/"
                f"best[height<={h}][ext=mp4]/best[height<={h}]"
            )
        else:
            opts["format"] = (
                "bestvideo[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
                "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
                "bestvideo+bestaudio/best"
            )
        opts["merge_output_format"] = "mp4"
        opts["postprocessors"] = [{"key": "FFmpegMetadata"}]

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)

    for req in (info or {}).get("requested_downloads") or []:
        fp = req.get("filepath")
        if fp and Path(fp).is_file():
            return Path(fp)
    vid = (info or {}).get("id")
    if vid:
        matches = list(out_dir.glob(f"*[{vid}] [{tag}].{format_type}"))
        if matches:
            return matches[0]
    raise RuntimeError("Download completed, but output file was not found.")


def _prepare_media_in_dir(
    clean_url: str,
    format_type: str,
    resolution: Optional[int],
    audio_bitrate: int,
    work_dir: Path,
) -> tuple[Path, str, str]:
    """
    Fast download + mux/convert into work_dir using parallel &range= requests (~5-8 MB/s).
    Falls back cleanly to yt-dlp if parallel range download is unsupported or hits 403.
    Returns (output_path, download_filename, media_type).
    """
    ffmpeg = find_ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError("FFmpeg is not available. Install imageio-ffmpeg or ffmpeg.")

    cached_info = _get_cached_info(clean_url)
    last_err = ""

    for attempt_idx, (_, extra_opts) in enumerate(RETRY_PROFILES):
        used_cache = attempt_idx == 0 and cached_info is not None
        try:
            if used_cache:
                info = cached_info
            else:
                info = _extract_raw_info(clean_url, extra_opts)
                _set_cached_info(clean_url, info)

            title = info.get("title") or "YouTube Media"
            channel = info.get("channel") or info.get("uploader") or ""
            video_fmt, audio_fmt = _select_streams(info, format_type, resolution)
            actual_res = (
                int(video_fmt.get("height"))
                if (video_fmt and video_fmt.get("height") and resolution)
                else resolution
            )
            filename = build_download_filename(
                title, format_type, actual_res if format_type == "mp4" else None, audio_bitrate
            )
            media_type = "audio/mpeg" if format_type == "mp3" else "video/mp4"
            out_path = work_dir / f"output.{format_type}"

            if format_type == "mp3":
                assert audio_fmt is not None
                a_ext = audio_fmt.get("ext") or "audio"
                a_path = work_dir / f"raw_audio.{a_ext}"
                if _parallel_download_stream(audio_fmt, a_path):
                    cmd = [
                        ffmpeg, "-y", "-loglevel", "error",
                        "-i", str(a_path),
                        "-vn", "-c:a", "libmp3lame", "-b:a", f"{audio_bitrate}k",
                        "-threads", "0",
                        "-metadata", f"title={title}",
                    ]
                    if channel:
                        cmd.extend(["-metadata", f"artist={channel}"])
                    cmd.append(str(out_path))
                    _run_ffmpeg_to_file(cmd)
                    a_path.unlink(missing_ok=True)
                    return out_path, filename, media_type
            else:
                assert video_fmt is not None
                v_ext = video_fmt.get("ext") or "mp4"
                v_path = work_dir / f"raw_video.{v_ext}"
                if audio_fmt is not None:
                    a_ext = audio_fmt.get("ext") or "m4a"
                    a_path = work_dir / f"raw_audio.{a_ext}"
                    # Download video and audio simultaneously in parallel!
                    with ThreadPoolExecutor(max_workers=2) as pair_pool:
                        fv = pair_pool.submit(_parallel_download_stream, video_fmt, v_path)
                        fa = pair_pool.submit(_parallel_download_stream, audio_fmt, a_path)
                        ok_v, ok_a = fv.result(), fa.result()
                    if ok_v and ok_a:
                        acodec = (audio_fmt.get("acodec") or "").lower()
                        audio_args = (
                            ["-c:a", "copy"]
                            if ("mp4a" in acodec or "aac" in acodec or "mp3" in acodec)
                            else ["-c:a", "aac", "-b:a", "192k"]
                        )
                        cmd = [
                            ffmpeg, "-y", "-loglevel", "error",
                            "-i", str(v_path), "-i", str(a_path),
                            "-map", "0:v:0", "-map", "1:a:0",
                            "-c:v", "copy", *audio_args,
                            "-metadata", f"title={title}",
                        ]
                        if channel:
                            cmd.extend(["-metadata", f"artist={channel}"])
                        cmd.extend(["-movflags", "+faststart", str(out_path)])
                        _run_ffmpeg_to_file(cmd)
                        v_path.unlink(missing_ok=True)
                        a_path.unlink(missing_ok=True)
                        return out_path, filename, media_type
                else:
                    if _parallel_download_stream(video_fmt, v_path):
                        if v_ext.lower() == "mp4":
                            v_path.rename(out_path)
                        else:
                            _run_ffmpeg_to_file(
                                [ffmpeg, "-y", "-loglevel", "error", "-i", str(v_path), "-c", "copy", "-movflags", "+faststart", str(out_path)]
                            )
                            v_path.unlink(missing_ok=True)
                        return out_path, filename, media_type

            # Fallback to yt-dlp for non-HTTP / HLS / unknown-size streams
            fb_path = _ytdlp_download_fallback(clean_url, format_type, resolution, audio_bitrate, work_dir, extra_opts)
            return fb_path, filename, media_type
        except Exception as exc:
            last_err = str(exc)
            if used_cache:
                _evict_cached_info(clean_url)
                cached_info = None
            time.sleep(0.5)

    raise RuntimeError(f"Could not download video: {last_err}")


def prepare_single_download(
    raw_url: str,
    format_type: str = "mp4",
    resolution: Optional[int] = None,
    audio_bitrate: int = 192,
) -> tuple[str, Path, str, str]:
    """Download & prepare one MP4/MP3 into a temp directory. Returns (tmp_dir, file_path, filename, media_type)."""
    clean_url = _strip_playlist_param(validate_url(raw_url))
    if format_type not in ("mp4", "mp3"):
        raise ValueError("Format must be 'mp4' or 'mp3'.")
    valid_bitrates = {b[0] for b in ALLOWED_AUDIO_BITRATES}
    if audio_bitrate not in valid_bitrates:
        audio_bitrate = 192

    tmp_dir = tempfile.mkdtemp(prefix="pulsetube_")
    try:
        file_path, filename, media_type = _prepare_media_in_dir(
            clean_url, format_type, resolution, audio_bitrate, Path(tmp_dir)
        )
        return tmp_dir, file_path, filename, media_type
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def build_batch_zip(items: list[dict[str, Any]]) -> tuple[str, Path]:
    """Download selected batch/playlist items in parallel using the fast &range= engine and pack into a ZIP."""
    tmp_dir = tempfile.mkdtemp(prefix="pulsetube_")
    work_root = Path(tmp_dir)
    zip_path = work_root / "pulsetube_batch.zip"

    def fetch_one(idx: int, item: dict[str, Any]) -> Optional[tuple[Path, str]]:
        sub_dir = work_root / f"item_{idx}"
        sub_dir.mkdir(parents=True, exist_ok=True)
        try:
            url = _strip_playlist_param(validate_url(item["url"]))
            fmt = item.get("format_type", "mp4")
            res = item.get("resolution")
            br = int(item.get("audio_bitrate", 192))
            path, filename, _ = _prepare_media_in_dir(url, fmt, int(res) if res else None, br, sub_dir)
            return path, filename
        except Exception:
            return None

    downloaded: list[tuple[Path, str]] = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(fetch_one, i, item) for i, item in enumerate(items)]
        for fut in as_completed(futures):
            res = fut.result()
            if res and res[0].is_file():
                downloaded.append(res)

    if not downloaded:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise RuntimeError("Could not download any of the selected videos.")

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        seen: set[str] = set()
        for path, arcname in downloaded:
            final_name = arcname
            counter = 2
            while final_name in seen:
                stem = Path(arcname).stem
                suffix = Path(arcname).suffix
                final_name = f"{stem} ({counter}){suffix}"
                counter += 1
            seen.add(final_name)
            zf.write(path, arcname=final_name)

    return tmp_dir, zip_path
