from __future__ import annotations

import asyncio
import os
import shutil
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from app.downloader import (
    BASE_DIR,
    build_batch_zip,
    build_content_disposition,
    fetch_info,
    find_ffmpeg_path,
    find_js_runtime,
    prepare_single_download,
)
from app.schemas import (
    BatchDownloadRequest,
    BatchErrorItem,
    BatchInfoRequest,
    BatchInfoResponse,
    InfoRequest,
    VideoInfoResponse,
)

STATIC_DIR = BASE_DIR / "static"
SITE_URL = os.getenv("SITE_URL", "https://youtube-downloader-oya3.onrender.com").rstrip("/")

app = FastAPI(title="SV YouTube Download — Sanjay YouTube", version="2.1.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    return HTMLResponse(content=(STATIC_DIR / "index.html").read_text(encoding="utf-8"))


@app.get("/robots.txt", response_class=PlainTextResponse)
async def robots_txt() -> PlainTextResponse:
    content = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /api/\n\n"
        f"Sitemap: {SITE_URL}/sitemap.xml\n"
    )
    return PlainTextResponse(content=content)


@app.get("/sitemap.xml")
async def sitemap_xml() -> Response:
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        "  <url>\n"
        f"    <loc>{SITE_URL}/</loc>\n"
        "    <changefreq>weekly</changefreq>\n"
        "    <priority>1.0</priority>\n"
        "  </url>\n"
        "</urlset>\n"
    )
    return Response(content=content, media_type="application/xml")


@app.get("/api/health")
async def health() -> dict:
    ffmpeg = find_ffmpeg_path()
    js_rt = find_js_runtime()
    return {
        "status": "ok",
        "ffmpeg_available": bool(ffmpeg),
        "js_runtime": list(js_rt.keys())[0] if js_rt else None,
    }


@app.post("/api/info", response_model=VideoInfoResponse)
async def get_info(payload: InfoRequest):
    try:
        return await asyncio.to_thread(fetch_info, payload.url, payload.expand_playlist)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to fetch info: {exc}") from exc


@app.post("/api/info/batch", response_model=BatchInfoResponse)
async def get_batch_info(payload: BatchInfoRequest):
    cleaned = []
    seen = set()
    for raw in payload.urls:
        u = raw.strip()
        if u and u not in seen:
            seen.add(u)
            cleaned.append(u)

    if not cleaned:
        raise HTTPException(status_code=400, detail="Please provide at least one URL.")

    sem = asyncio.Semaphore(4)

    async def fetch_one(url: str):
        async with sem:
            try:
                data = await asyncio.to_thread(fetch_info, url, False)
                return data, None
            except Exception as exc:
                return None, BatchErrorItem(url=url, error=str(exc))

    results = await asyncio.gather(*(fetch_one(u) for u in cleaned))
    videos = [r[0] for r in results if r[0] is not None]
    errors = [r[1] for r in results if r[1] is not None]
    return BatchInfoResponse(videos=videos, errors=errors)


@app.get("/api/download")
async def download_media(
    url: str = Query(..., min_length=1, max_length=2048),
    format_type: Literal["mp4", "mp3"] = Query("mp4"),
    resolution: Optional[int] = Query(None, ge=144, le=4320),
    audio_bitrate: int = Query(192, ge=64, le=320),
):
    try:
        tmp_dir, file_path, filename, media_type = await asyncio.to_thread(
            prepare_single_download, url, format_type, resolution, audio_bitrate
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    headers = {
        "Content-Disposition": build_content_disposition(filename),
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    return FileResponse(
        path=str(file_path),
        media_type=media_type,
        headers=headers,
        background=BackgroundTask(shutil.rmtree, tmp_dir, True),
    )


@app.post("/api/download-batch-zip")
async def download_batch_zip(payload: BatchDownloadRequest):
    items = [item.model_dump() for item in payload.items]
    try:
        tmp_dir, zip_path = await asyncio.to_thread(build_batch_zip, items)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    zip_name = "pulsetube_playlist.zip"
    if payload.batch_name:
        safe = "".join(c if c.isalnum() or c in " -_()" else "_" for c in payload.batch_name).strip()
        if safe:
            zip_name = f"{safe[:60]}.zip"

    return FileResponse(
        path=str(zip_path),
        filename=zip_name,
        media_type="application/zip",
        background=BackgroundTask(shutil.rmtree, tmp_dir, True),
    )
