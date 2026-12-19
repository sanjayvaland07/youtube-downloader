(() => {
  const state = {
    mode: "single",
    preview: null, // { kind: 'video' | 'playlist' | 'batch', data, errors? }
    selectedFormat: "mp4",
    selectedResolution: null, // null = best available
    selectedBitrate: 192,
    selectedEntries: new Set(),
    playlistFilter: "",
  };

  const els = {
    engineStatus: document.getElementById("engineStatus"),
    modeBtns: document.querySelectorAll(".mode-btn"),
    singleForm: document.getElementById("singleForm"),
    batchForm: document.getElementById("batchForm"),
    urlInput: document.getElementById("urlInput"),
    pasteBtn: document.getElementById("pasteBtn"),
    clearUrlBtn: document.getElementById("clearUrlBtn"),
    fetchBtn: document.getElementById("fetchBtn"),
    batchUrlsInput: document.getElementById("batchUrlsInput"),
    batchLineCount: document.getElementById("batchLineCount"),
    clearBatchBtn: document.getElementById("clearBatchBtn"),
    fetchBatchBtn: document.getElementById("fetchBatchBtn"),
    fetchError: document.getElementById("fetchError"),
    previewArea: document.getElementById("previewArea"),
    toastContainer: document.getElementById("toastContainer"),
  };

  function escapeHtml(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "";
    const units = ["B", "KB", "MB", "GB"];
    let val = Number(bytes);
    for (const u of units) {
      if (val < 1024 || u === "GB") {
        return u === "B" ? `${Math.round(val)} B` : `${val.toFixed(1)} ${u}`;
      }
      val /= 1024;
    }
    return "";
  }

  function formatViews(num) {
    if (!num) return "";
    if (num >= 1e9) return `${(num / 1e9).toFixed(1)}B views`;
    if (num >= 1e6) return `${(num / 1e6).toFixed(1)}M views`;
    if (num >= 1e3) return `${(num / 1e3).toFixed(1)}K views`;
    return `${num} views`;
  }

  function formatDate(yyyymmdd) {
    if (!yyyymmdd || yyyymmdd.length !== 8) return "";
    return `${yyyymmdd.slice(0, 4)}-${yyyymmdd.slice(4, 6)}-${yyyymmdd.slice(6, 8)}`;
  }

  function parseBatchUrls(text) {
    return text
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter((s) => s.length > 0);
  }

  function buildDownloadUrl({ url, formatType, resolution, audioBitrate }) {
    const params = new URLSearchParams({
      url,
      format_type: formatType,
      audio_bitrate: String(audioBitrate || 192),
    });
    if (formatType === "mp4" && resolution) {
      params.set("resolution", String(resolution));
    }
    return `/api/download?${params.toString()}`;
  }

  function showToast(message, type = "info") {
    const t = document.createElement("div");
    t.className = `toast ${type}`;
    t.textContent = message;
    els.toastContainer.appendChild(t);
    setTimeout(() => {
      t.style.opacity = "0";
      t.style.transition = "opacity 0.25s ease";
      setTimeout(() => t.remove(), 260);
    }, 3200);
  }

  function setButtonLoading(btn, loading, idleText, loadingText = "Fetching…") {
    const label = btn.querySelector(".btn-label");
    const spinner = btn.querySelector(".spinner");
    btn.disabled = loading;
    if (spinner) spinner.classList.toggle("hidden", !loading);
    if (label && idleText) label.textContent = loading ? loadingText : idleText;
  }

  function showError(msg) {
    if (!msg) {
      els.fetchError.classList.add("hidden");
      els.fetchError.textContent = "";
      return;
    }
    els.fetchError.textContent = msg;
    els.fetchError.classList.remove("hidden");
  }

  function triggerBrowserDownload(href) {
    const a = document.createElement("a");
    a.href = href;
    a.rel = "noopener";
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  async function checkHealth() {
    try {
      const res = await fetch("/api/health");
      const data = await res.json();
      const pill = els.engineStatus;
      if (data.ffmpeg_available) {
        pill.classList.add("ready");
        pill.innerHTML = `<span class="dot"></span><span>Engine Ready</span>`;
        pill.title = `FFmpeg ready${data.js_runtime ? ` · JS: ${data.js_runtime}` : ""}`;
      } else {
        pill.innerHTML = `<span class="dot"></span><span>FFmpeg Missing</span>`;
      }
    } catch {
      els.engineStatus.innerHTML = `<span class="dot"></span><span>Offline</span>`;
    }
  }

  async function handleFetchSingle(url, expandPlaylist = false) {
    showError("");
    setButtonLoading(els.fetchBtn, true, "Fetch Info");
    try {
      const res = await fetch("/api/info", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url, expand_playlist: expandPlaylist }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not fetch video info.");

      state.playlistFilter = "";
      if (data.type === "playlist") {
        state.selectedEntries = new Set(data.entries.map((e) => e.id));
        state.selectedResolution = null;
        state.preview = { kind: "playlist", data };
      } else {
        state.selectedResolution = null;
        state.preview = { kind: "video", data };
      }
      renderPreview();
    } catch (err) {
      showError(err.message);
    } finally {
      setButtonLoading(els.fetchBtn, false, "Fetch Info");
    }
  }

  async function handleFetchBatch(urls) {
    showError("");
    setButtonLoading(els.fetchBatchBtn, true, "Load All URLs");
    try {
      const res = await fetch("/api/info/batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ urls }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not load batch URLs.");
      if (!data.videos.length && data.errors.length) {
        throw new Error(data.errors[0].error || "None of the provided URLs could be loaded.");
      }
      state.selectedEntries = new Set(data.videos.map((v) => v.id));
      state.selectedResolution = null;
      state.playlistFilter = "";
      state.preview = { kind: "batch", data: data.videos, errors: data.errors };
      renderPreview();
    } catch (err) {
      showError(err.message);
    } finally {
      setButtonLoading(els.fetchBatchBtn, false, "Load All URLs");
    }
  }

  function renderPreview() {
    if (!state.preview) {
      els.previewArea.innerHTML = "";
      return;
    }
    if (state.preview.kind === "video") {
      renderSinglePreview(state.preview.data);
    } else if (state.preview.kind === "playlist") {
      renderPlaylistPreview(state.preview.data);
    } else {
      renderBatchPreview(state.preview.data, state.preview.errors || []);
    }
  }

  function renderSinglePreview(v) {
    const isMp4 = state.selectedFormat === "mp4";
    const formatOptionsHtml = isMp4
      ? v.video_formats
          .map((f) => {
            const selected = f.height === state.selectedResolution;
            const sizeTxt = f.filesize_approx ? `~${formatBytes(f.filesize_approx)}` : "Auto size";
            const sub = [f.codec_hint, sizeTxt].filter(Boolean).join(" · ");
            return `
              <button type="button" class="quality-option ${selected ? "selected" : ""}" data-res="${f.height ?? "best"}">
                <div class="quality-top">
                  <span class="quality-label">${escapeHtml(f.label)}</span>
                  ${f.quality_badge ? `<span class="quality-badge">${escapeHtml(f.quality_badge)}</span>` : ""}
                </div>
                <span class="quality-sub">${escapeHtml(sub)}</span>
              </button>
            `;
          })
          .join("")
      : v.audio_bitrates
          .map((b) => {
            const selected = b.bitrate === state.selectedBitrate;
            const sizeTxt = b.filesize_approx ? `~${formatBytes(b.filesize_approx)}` : "";
            const sub = [b.description, sizeTxt].filter(Boolean).join(" · ");
            return `
              <button type="button" class="quality-option audio ${selected ? "selected" : ""}" data-br="${b.bitrate}">
                <div class="quality-top">
                  <span class="quality-label">${escapeHtml(b.label)}</span>
                  <span class="quality-badge">MP3</span>
                </div>
                <span class="quality-sub">${escapeHtml(sub)}</span>
              </button>
            `;
          })
          .join("");

    const selectedSummary = isMp4
      ? state.selectedResolution
        ? `MP4 · ${state.selectedResolution}p`
        : "MP4 · Best Available"
      : `MP3 · ${state.selectedBitrate} kbps`;

    const downloadHref = buildDownloadUrl({
      url: v.url,
      formatType: state.selectedFormat,
      resolution: state.selectedResolution,
      audioBitrate: state.selectedBitrate,
    });

    const metaParts = [v.channel, formatViews(v.view_count), formatDate(v.upload_date)].filter(Boolean);

    const playlistBanner =
      v.has_playlist_param && v.playlist_url
        ? `
          <div class="alert alert-info" style="margin-top:0; margin-bottom:18px;">
            <span>This link is part of a YouTube playlist. Want to download multiple videos?</span>
            <button type="button" class="btn btn-sm btn-ghost" id="expandPlaylistBtn">Load Full Playlist</button>
          </div>
        `
        : "";

    els.previewArea.innerHTML = `
      <div class="preview-card glass">
        ${playlistBanner}
        <div class="video-layout">
          <div class="thumb-wrap">
            ${v.thumbnail ? `<img src="${escapeHtml(v.thumbnail)}" alt="" />` : ""}
            ${v.duration_string ? `<span class="duration-badge">${escapeHtml(v.duration_string)}</span>` : ""}
          </div>
          <div>
            <h3 class="video-meta-title">${escapeHtml(v.title)}</h3>
            <div class="meta-chips">
              ${metaParts.map((m) => `<span class="meta-chip">${escapeHtml(m)}</span>`).join("")}
            </div>

            <div class="format-bar">
              <div class="segmented" role="group" aria-label="Output format">
                <button type="button" class="seg-btn ${isMp4 ? "active" : ""}" data-format="mp4">MP4 Video</button>
                <button type="button" class="seg-btn ${!isMp4 ? "active" : ""}" data-format="mp3">MP3 Audio</button>
              </div>
              <span class="muted small">${isMp4 ? "Choose resolution" : "Choose audio bitrate"}</span>
            </div>

            <div class="quality-grid">
              ${formatOptionsHtml}
            </div>

            <div class="download-cta-row">
              <span class="muted small">Selected: <strong style="color:#fff;">${escapeHtml(selectedSummary)}</strong></span>
              <a class="btn btn-lg ${isMp4 ? "btn-primary" : "btn-mp3"}" id="directDownloadBtn" href="${escapeHtml(downloadHref)}">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M12 3v12m0 0l-4-4m4 4l4-4M4 17v2a2 2 0 002 2h12a2 2 0 002-2v-2"/></svg>
                <span>Download ${isMp4 ? "MP4" : "MP3"}</span>
              </a>
            </div>
          </div>
        </div>
      </div>
    `;

    els.previewArea.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.selectedFormat = btn.dataset.format;
        renderSinglePreview(v);
      });
    });

    els.previewArea.querySelectorAll("[data-res]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.selectedResolution = btn.dataset.res === "best" ? null : Number(btn.dataset.res);
        renderSinglePreview(v);
      });
    });

    els.previewArea.querySelectorAll("[data-br]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.selectedBitrate = Number(btn.dataset.br);
        renderSinglePreview(v);
      });
    });

    const expandBtn = document.getElementById("expandPlaylistBtn");
    if (expandBtn) {
      expandBtn.addEventListener("click", () => {
        els.urlInput.value = v.playlist_url;
        handleFetchSingle(v.playlist_url, true);
      });
    }

    document.getElementById("directDownloadBtn").addEventListener("click", () => {
      showToast(`Sending ${isMp4 ? "MP4" : "MP3"} to browser downloads…`, "success");
    });
  }

  function renderPlaylistPreview(pl) {
    renderMultiCollection({
      title: pl.title,
      subtitle: `${pl.channel ? pl.channel + " · " : ""}${pl.playlist_count} videos in playlist`,
      thumbnail: pl.thumbnail,
      entries: pl.entries,
      errors: [],
      batchName: pl.title,
      isPlaylist: true,
    });
  }

  function renderBatchPreview(videos, errors) {
    renderMultiCollection({
      title: `Batch Ready (${videos.length} video${videos.length === 1 ? "" : "s"})`,
      subtitle: errors.length ? `${errors.length} link(s) failed to load` : "Download individually or grab all selected as a ZIP",
      thumbnail: videos[0]?.thumbnail || null,
      entries: videos.map((v, i) => ({
        index: i + 1,
        id: v.id,
        title: v.title,
        url: v.url,
        duration_string: v.duration_string,
        thumbnail: v.thumbnail,
        channel: v.channel,
      })),
      errors,
      batchName: `pulsetube_batch_${videos.length}`,
      isPlaylist: false,
    });
  }

  function renderMultiCollection({ title, subtitle, thumbnail, entries, errors, batchName, isPlaylist }) {
    const isMp4 = state.selectedFormat === "mp4";
    const filterLower = state.playlistFilter.toLowerCase();
    const visibleEntries = entries.filter(
      (e) =>
        !filterLower ||
        e.title.toLowerCase().includes(filterLower) ||
        (e.channel || "").toLowerCase().includes(filterLower)
    );
    const selectedCount = entries.filter((e) => state.selectedEntries.has(e.id)).length;

    const qualitySelectHtml = isMp4
      ? `
        <select id="multiQualitySelect" class="select-compact" aria-label="Resolution">
          <option value="best" ${state.selectedResolution === null ? "selected" : ""}>Best Available</option>
          <option value="2160" ${state.selectedResolution === 2160 ? "selected" : ""}>2160p (4K UHD)</option>
          <option value="1440" ${state.selectedResolution === 1440 ? "selected" : ""}>1440p (2K QHD)</option>
          <option value="1080" ${state.selectedResolution === 1080 ? "selected" : ""}>1080p (Full HD)</option>
          <option value="720" ${state.selectedResolution === 720 ? "selected" : ""}>720p (HD)</option>
          <option value="480" ${state.selectedResolution === 480 ? "selected" : ""}>480p (SD)</option>
          <option value="360" ${state.selectedResolution === 360 ? "selected" : ""}>360p (Standard)</option>
        </select>
      `
      : `
        <select id="multiQualitySelect" class="select-compact" aria-label="Audio bitrate">
          <option value="320" ${state.selectedBitrate === 320 ? "selected" : ""}>320 kbps (Studio)</option>
          <option value="256" ${state.selectedBitrate === 256 ? "selected" : ""}>256 kbps (High)</option>
          <option value="192" ${state.selectedBitrate === 192 ? "selected" : ""}>192 kbps (Balanced)</option>
          <option value="128" ${state.selectedBitrate === 128 ? "selected" : ""}>128 kbps (Standard)</option>
          <option value="96" ${state.selectedBitrate === 96 ? "selected" : ""}>96 kbps (Compact)</option>
        </select>
      `;

    const errorsHtml = errors.length
      ? `
        <div class="alert alert-error" style="margin-top:0; margin-bottom:14px;">
          <strong>${errors.length} URL(s) could not be loaded:</strong>
          <ul style="margin:6px 0 0; padding-left:18px;">
            ${errors.slice(0, 5).map((er) => `<li>${escapeHtml(er.url)} — ${escapeHtml(er.error)}</li>`).join("")}
          </ul>
        </div>
      `
      : "";

    const rowsHtml = visibleEntries
      .map((e) => {
        const checked = state.selectedEntries.has(e.id);
        const rowHref = buildDownloadUrl({
          url: e.url,
          formatType: state.selectedFormat,
          resolution: state.selectedResolution,
          audioBitrate: state.selectedBitrate,
        });
        return `
          <div class="entry-row ${checked ? "selected" : ""}">
            <input type="checkbox" data-entry-id="${escapeHtml(e.id)}" ${checked ? "checked" : ""} />
            ${e.thumbnail ? `<img class="entry-thumb" src="${escapeHtml(e.thumbnail)}" alt="" loading="lazy" />` : `<div class="entry-thumb"></div>`}
            <div style="min-width:0;">
              <div class="entry-title">${escapeHtml(e.index)}. ${escapeHtml(e.title)}</div>
              <div class="entry-sub">${escapeHtml([e.channel, e.duration_string].filter(Boolean).join(" · ") || "YouTube Video")}</div>
            </div>
            <a class="btn btn-ghost btn-sm" href="${escapeHtml(rowHref)}" data-row-download="1">Download</a>
          </div>
        `;
      })
      .join("");

    const ctaLabel = selectedCount === 1 ? "Download Selected (1)" : `Download Selected as ZIP (${selectedCount})`;

    els.previewArea.innerHTML = `
      <div class="preview-card glass">
        <div class="playlist-header">
          <div style="display:flex; gap:16px; align-items:center; min-width:0;">
            ${thumbnail ? `<img src="${escapeHtml(thumbnail)}" alt="" style="width:116px; height:65px; border-radius:10px; object-fit:cover; border:1px solid var(--border);" />` : ""}
            <div style="min-width:0;">
              <span class="badge ${isPlaylist ? "badge-mp3" : "badge-mp4"}" style="margin-bottom:6px;">${isPlaylist ? "PLAYLIST" : "BATCH"}</span>
              <h3 class="video-meta-title" style="margin-bottom:4px;">${escapeHtml(title)}</h3>
              <p class="muted small" style="margin:0;">${escapeHtml(subtitle)}</p>
            </div>
          </div>
          <button type="button" class="btn ${isMp4 ? "btn-primary" : "btn-mp3"}" id="startBatchDownloadBtn" ${selectedCount === 0 ? "disabled" : ""}>
            <span class="btn-label">${escapeHtml(ctaLabel)}</span>
            <span class="spinner hidden"></span>
          </button>
        </div>

        ${errorsHtml}

        <div class="playlist-controls">
          <div class="btn-row">
            <div class="segmented">
              <button type="button" class="seg-btn ${isMp4 ? "active" : ""}" data-format="mp4">MP4</button>
              <button type="button" class="seg-btn ${!isMp4 ? "active" : ""}" data-format="mp3">MP3</button>
            </div>
            ${qualitySelectHtml}
          </div>
          <div class="btn-row">
            <input type="search" id="playlistSearchInput" class="search-input" placeholder="Filter videos…" value="${escapeHtml(state.playlistFilter)}" />
            <button type="button" class="btn btn-ghost btn-sm" id="selectAllBtn">Select All</button>
            <button type="button" class="btn btn-ghost btn-sm" id="selectNoneBtn">None</button>
          </div>
        </div>

        <div class="entries-scroll">
          ${rowsHtml || `<p class="muted small" style="text-align:center; padding:18px;">No matching videos.</p>`}
        </div>
      </div>
    `;

    els.previewArea.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.selectedFormat = btn.dataset.format;
        renderPreview();
      });
    });

    document.getElementById("multiQualitySelect").addEventListener("change", (ev) => {
      if (isMp4) {
        state.selectedResolution = ev.target.value === "best" ? null : Number(ev.target.value);
      } else {
        state.selectedBitrate = Number(ev.target.value);
      }
      renderPreview();
    });

    document.getElementById("playlistSearchInput").addEventListener("input", (ev) => {
      state.playlistFilter = ev.target.value;
      const pos = ev.target.selectionStart;
      renderPreview();
      const input = document.getElementById("playlistSearchInput");
      if (input) {
        input.focus();
        input.setSelectionRange(pos, pos);
      }
    });

    document.getElementById("selectAllBtn").addEventListener("click", () => {
      visibleEntries.forEach((e) => state.selectedEntries.add(e.id));
      renderPreview();
    });

    document.getElementById("selectNoneBtn").addEventListener("click", () => {
      visibleEntries.forEach((e) => state.selectedEntries.delete(e.id));
      renderPreview();
    });

    els.previewArea.querySelectorAll("[data-row-download]").forEach((a) => {
      a.addEventListener("click", () => {
        showToast("Sending to browser downloads…", "success");
      });
    });

    els.previewArea.querySelectorAll("[data-entry-id]").forEach((cb) => {
      cb.addEventListener("change", () => {
        const id = cb.dataset.entryId;
        if (cb.checked) state.selectedEntries.add(id);
        else state.selectedEntries.delete(id);
        cb.closest(".entry-row").classList.toggle("selected", cb.checked);
        const count = entries.filter((e) => state.selectedEntries.has(e.id)).length;
        const dlBtn = document.getElementById("startBatchDownloadBtn");
        dlBtn.querySelector(".btn-label").textContent =
          count === 1 ? "Download Selected (1)" : `Download Selected as ZIP (${count})`;
        dlBtn.disabled = count === 0;
      });
    });

    document.getElementById("startBatchDownloadBtn").addEventListener("click", async () => {
      const chosen = entries.filter((e) => state.selectedEntries.has(e.id));
      if (!chosen.length) return;

      if (chosen.length === 1) {
        const href = buildDownloadUrl({
          url: chosen[0].url,
          formatType: state.selectedFormat,
          resolution: state.selectedResolution,
          audioBitrate: state.selectedBitrate,
        });
        triggerBrowserDownload(href);
        showToast("Sending to browser downloads…", "success");
        return;
      }

      const btn = document.getElementById("startBatchDownloadBtn");
      const idleLabel = `Download Selected as ZIP (${chosen.length})`;
      setButtonLoading(btn, true, idleLabel, "Preparing ZIP…");
      try {
        const res = await fetch("/api/download-batch-zip", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            batch_name: batchName,
            items: chosen.map((e) => ({
              url: e.url,
              title: e.title,
              thumbnail: e.thumbnail,
              duration_string: e.duration_string,
              format_type: state.selectedFormat,
              resolution: state.selectedFormat === "mp4" ? state.selectedResolution : null,
              audio_bitrate: state.selectedBitrate,
            })),
          }),
        });
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.detail || "Could not create batch ZIP.");
        }
        const blob = await res.blob();
        const blobUrl = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = blobUrl;
        a.download = `${batchName.replace(/[^a-zA-Z0-9 _()-]/g, "_").slice(0, 60) || "pulsetube_batch"}.zip`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(blobUrl), 10000);
        showToast("ZIP download started in your browser!", "success");
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        setButtonLoading(btn, false, idleLabel);
      }
    });
  }

  // Event Wiring
  els.modeBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      state.mode = btn.dataset.mode;
      els.modeBtns.forEach((b) => b.classList.toggle("active", b === btn));
      els.singleForm.classList.toggle("hidden", state.mode !== "single");
      els.batchForm.classList.toggle("hidden", state.mode !== "batch");
      showError("");
    });
  });

  els.urlInput.addEventListener("input", () => {
    els.clearUrlBtn.classList.toggle("hidden", !els.urlInput.value.trim());
  });

  els.clearUrlBtn.addEventListener("click", () => {
    els.urlInput.value = "";
    els.clearUrlBtn.classList.add("hidden");
    showError("");
    els.urlInput.focus();
  });

  els.pasteBtn.addEventListener("click", async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (text) {
        els.urlInput.value = text.trim();
        els.clearUrlBtn.classList.remove("hidden");
      }
    } catch {
      showToast("Clipboard access blocked — press Ctrl+V to paste.", "error");
    }
  });

  els.singleForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const url = els.urlInput.value.trim();
    if (!url) return;
    handleFetchSingle(url, false);
  });

  els.batchUrlsInput.addEventListener("input", () => {
    const count = parseBatchUrls(els.batchUrlsInput.value).length;
    els.batchLineCount.textContent = `${count} URL${count === 1 ? "" : "s"} detected`;
  });

  els.clearBatchBtn.addEventListener("click", () => {
    els.batchUrlsInput.value = "";
    els.batchLineCount.textContent = "0 URLs detected";
    showError("");
  });

  els.batchForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const urls = parseBatchUrls(els.batchUrlsInput.value);
    if (!urls.length) {
      showError("Please paste at least one YouTube URL.");
      return;
    }
    handleFetchBatch(urls);
  });

  checkHealth();
})();
