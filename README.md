# PulseTube — YouTube MP4 & MP3 Downloader

A fast local/self-hostable web app built with **FastAPI**, **yt-dlp**, **yt-dlp-ejs**, and **FFmpeg** that sends YouTube downloads straight to your browser's native download manager.

## Features

- **Direct Browser Downloads**: No in-app queue or extra files left on disk — clicking **Download** streams finished MP4/MP3 files directly into your browser's download manager with exact `Content-Length`.
- **High-Speed Parallel Engine**: Uses parallel `&range=` chunk downloads (`~5–8 MB/s` in local tests) and merges video + audio locally via FFmpeg with `-movflags +faststart`.
- **MP4 & MP3 Support**: Dynamic resolution options (`2160p`, `1440p`, `1080p`, `720p`, `480p`, `360p`, etc.) and MP3 bitrates (`320`–`96 kbps`) with embedded title/artist metadata.
- **Metadata Preview & Caching**: Previews thumbnail, title, channel, duration, views, and approximate sizes; caches extracted stream metadata for 10 minutes.
- **Playlist & Batch Support**: Download single videos directly or selected items as a single **ZIP** file.
- **Automatic Retry**: Retries with fresh extraction, IPv4, and fallback YouTube clients on transient `403` errors.

## Quick Start (Windows)

Double-click **`start.bat`**, or run in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

- **This PC:** `http://127.0.0.1:8000`
- **Other devices on same Wi-Fi:** `http://<YOUR-PC-IP>:8000`

## Deploy to Render (via GitHub)

1. Push this project to a GitHub repository (`.gitignore` already excludes `.venv/`, `__pycache__/`, and secrets).
2. On **Render**, click **New → Web Service** and connect your GitHub repo.
3. Render automatically detects **`Dockerfile`** and **`render.yaml`** (Python 3.13 + Node.js + FFmpeg pre-installed).
4. Optional environment variables:
   - `RANGE_WORKERS` — concurrent range requests per stream (default `10`; `render.yaml` sets `4` for 512 MB RAM plans)
   - `INFO_CACHE_MAX_ITEMS` — max cached videos in memory (default `50`; `render.yaml` sets `20`)
   - `YT_DLP_COOKIES_FILE` — path to an uploaded `cookies.txt` Secret File if YouTube blocks the cloud IP with a bot check
