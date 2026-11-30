/* ============================================================================
   VAULT STUDIO — Frontend Application Controller
   Ultra-Premium Glassmorphic UI with Real-Time SSE, Offline Recovery & Audio/Video
   ============================================================================ */

// ---- Global State ----
let currentInfo = null;
let currentMode = 'video';
let currentJobId = null;
let eventSource = null;
let currentMainTab = 'url';
let currentSearchFilter = 'all';
let currentPlaylistTracks = [];
let allHistoryItems = [];

// Sniffer state
let currentUniCandidates = [];
let currentUniIndex = 0;
let currentUniSelectedQuality = null;
let currentUniAudioOnly = false;
let currentUniJobId = null;
let currentUniEventSource = null;

// ---- DOM Ref Helper ----
const $ = id => document.getElementById(id);

// ---- Init on DOM Ready ----
document.addEventListener('DOMContentLoaded', () => {
    loadStats();
    loadHistory();
    loadSystemStatus();
    setupPasteListener();
    setupKeyboardShortcuts();
});

// ============================================================================
// SYSTEM STATUS & DIAGNOSTICS
// ============================================================================

async function loadSystemStatus() {
    try {
        const resp = await fetch('/api/system-status');
        if (!resp.ok) return;
        const data = await resp.json();

        // Header engine status badge
        const engineLabel = data.yt_dlp_version ? `Engine Online (yt-dlp ${data.yt_dlp_version})` : 'Engine Ready';
        $('headerEngineStatus').textContent = engineLabel;

        // Disk space
        if (data.free_space_str) {
            $('statFreeSpace').textContent = data.free_space_str;
        }

        // Settings modal diagnostics
        if ($('diagYtdlp')) $('diagYtdlp').textContent = data.yt_dlp_version ? `v${data.yt_dlp_version}` : 'Active';
        if ($('diagFfmpeg')) $('diagFfmpeg').textContent = data.ffmpeg_available ? 'Available (Lossless Copy Active)' : 'Not detected';
        if ($('diagPlaywright')) $('diagPlaywright').textContent = data.playwright_available ? 'Active (Chromium Ready)' : 'Fallback mode';
        if ($('settingBaseDir')) $('settingBaseDir').value = data.base_dir || '';

    } catch (err) {
        console.warn('System status check note:', err);
    }
}

async function openDownloadsFolder(folderPath = null) {
    try {
        const url = folderPath ? `/api/open-folder?path=${encodeURIComponent(folderPath)}` : '/api/open-folder';
        const resp = await fetch(url, { method: 'POST' });
        const data = await resp.json();
        if (data.success) {
            showToast('Opened downloads folder', 'success');
        } else {
            showToast(`Directory: ${data.path || 'Saved'}`, 'info');
        }
    } catch (err) {
        showToast('Could not open folder automatically', 'warning');
    }
}

// ============================================================================
// NAVIGATION & TABS
// ============================================================================

function toggleSidebar() {
    const sidebar = $('sidebar');
    if (sidebar) {
        sidebar.classList.toggle('open');
    }
}

function switchMainTab(tab) {
    currentMainTab = tab;

    // Containers
    const containers = {
        'url': $('urlModeContainer'),
        'search': $('searchModeContainer'),
        'universal': $('universalModeContainer'),
        'history': $('historyModeContainer')
    };

    Object.keys(containers).forEach(k => {
        if (containers[k]) {
            if (k === tab) {
                containers[k].classList.remove('hidden');
            } else {
                containers[k].classList.add('hidden');
            }
        }
    });

    // Top Segmented Buttons
    const tabBtns = {
        'url': $('tabUrlMode'),
        'search': $('tabSearchMode'),
        'universal': $('tabUniversalMode'),
        'history': $('tabHistoryMode')
    };

    Object.keys(tabBtns).forEach(k => {
        if (tabBtns[k]) {
            if (k === tab) {
                tabBtns[k].classList.add('active');
            } else {
                tabBtns[k].classList.remove('active');
            }
        }
    });

    // Sidebar Nav items
    const navItems = {
        'url': $('navDirectLink'),
        'search': $('navSearch'),
        'universal': $('navUniversal'),
        'history': $('navHistory')
    };

    Object.keys(navItems).forEach(k => {
        if (navItems[k]) {
            if (k === tab) {
                navItems[k].classList.add('active');
            } else {
                navItems[k].classList.remove('active');
            }
        }
    });

    // Focus helpers
    if (tab === 'url') {
        setTimeout(() => $('urlInput')?.focus(), 50);
    } else if (tab === 'search') {
        setTimeout(() => $('searchInput')?.focus(), 50);
    } else if (tab === 'universal') {
        setTimeout(() => $('uniUrlInput')?.focus(), 50);
    } else if (tab === 'history') {
        loadHistory();
        setTimeout(() => $('historyFilterInput')?.focus(), 50);
    }

    // Auto-close mobile sidebar if open
    $('sidebar')?.classList.remove('open');
}

// ============================================================================
// DIRECT URL FETCHING & MEDIA EXTRACTION
// ============================================================================

async function fetchInfo() {
    const url = $('urlInput').value.trim();
    if (!url) {
        showToast('Please enter or paste a valid URL', 'warning');
        return;
    }

    hideError();
    showFetching(true);
    $('mainCard').classList.add('hidden');
    $('progressSection').classList.add('hidden');
    $('completeSection').classList.add('hidden');

    try {
        const resp = await fetch(`/api/info?url=${encodeURIComponent(url)}`);
        const data = await resp.json();

        if (!resp.ok || data.error) {
            showError(data.error || 'Could not fetch media info.');
            showFetching(false);
            return;
        }

        currentInfo = data;
        renderMediaPreview(data);
        $('mainCard').classList.remove('hidden');

    } catch (err) {
        showError('Network error. Unable to communicate with downloader server.');
    } finally {
        showFetching(false);
    }
}

function renderMediaPreview(data) {
    $('titleText').textContent = data.title || 'Unknown Title';
    $('uploaderText').textContent = data.uploader ? `By ${data.uploader}` : '';

    // Duration badge
    const durBadge = $('durationBadge');
    if (durBadge) {
        durBadge.textContent = data.duration_str || formatDuration(data.duration) || '--:--';
    }

    // Platform Badge & Brand Styling
    const platBadge = $('platformBadge');
    if (platBadge) {
        const platform = (data.platform || 'Media').toLowerCase();
        platBadge.textContent = data.platform || 'Media';
        platBadge.className = 'glass-pill font-mono';
        if (platform.includes('youtube')) platBadge.classList.add('brand-pill-youtube');
        else if (platform.includes('spotify')) platBadge.classList.add('brand-pill-spotify');
        else if (platform.includes('tiktok')) platBadge.classList.add('brand-pill-tiktok');
        else if (platform.includes('instagram')) platBadge.classList.add('brand-pill-instagram');
        else if (platform.includes('twitter') || platform.includes('x')) platBadge.classList.add('brand-pill-twitter');
        else platBadge.classList.add('active');
    }

    // Thumbnail Preview
    const thumbEl = $('videoThumb');
    if (thumbEl) {
        thumbEl.src = data.thumbnail || 'https://via.placeholder.com/800x450.png?text=Media+Preview';
    }

    // Auto-switch to audio if Spotify or music stream
    if (data.is_music || (data.platform && data.platform.toLowerCase() === 'spotify')) {
        setMode('audio');
    } else {
        setMode('video');
    }

    // Render Video Formats
    const videoSelect = $('videoFormatSelect');
    videoSelect.innerHTML = '';
    const vFormats = data.video_formats || [];
    if (vFormats.length > 0) {
        vFormats.forEach(f => {
            const opt = document.createElement('option');
            opt.value = f.height ? `${f.height}p` : f.label.toLowerCase();
            const fps = f.fps && f.fps > 30 ? ` ${f.fps}fps` : '';
            const codec = f.vcodec ? ` [${f.vcodec}]` : '';
            const size = f.filesize_str ? ` (~${f.filesize_str})` : '';
            opt.textContent = `${f.label}${fps}${codec}${size}`;
            videoSelect.appendChild(opt);
        });
        $('qualityBadge').textContent = vFormats[0].label;
        videoSelect.onchange = () => {
            const sel = vFormats[videoSelect.selectedIndex];
            if (sel) $('qualityBadge').textContent = sel.label;
        };
    } else {
        ['1080p', '720p', '480p'].forEach(q => {
            const opt = document.createElement('option');
            opt.value = q;
            opt.textContent = `${q} (Standard)`;
            videoSelect.appendChild(opt);
        });
        $('qualityBadge').textContent = '1080p';
    }

    // Render Audio Tracks
    const audioSelect = $('audioTrackSelect');
    audioSelect.innerHTML = '';
    const aFormats = data.audio_formats || [];
    if (aFormats.length > 0) {
        aFormats.forEach(a => {
            const opt = document.createElement('option');
            opt.value = a.format_id || '';
            const lang = a.language && a.language !== 'default' ? ` [${a.language.toUpperCase()}]` : '';
            const br = a.bitrate ? ` ${a.bitrate}kbps` : '';
            const ch = a.channel_label ? ` • ${a.channel_label}` : '';
            const sz = a.filesize_str ? ` (~${a.filesize_str})` : '';
            opt.textContent = `${a.label || 'Audio Stream'}${lang}${br}${ch}${sz}`;
            audioSelect.appendChild(opt);
        });
    } else {
        const opt = document.createElement('option');
        opt.value = '';
        opt.textContent = 'Default Audio Track';
        audioSelect.appendChild(opt);
    }

    // Subtitles setup
    const subRow = $('subtitleRow');
    const subCheck = $('subtitleCheck');
    const subLangSelect = $('subtitleLang');

    const subs = data.subtitles || {};
    const manualSubs = subs.manual || [];
    const autoSubs = subs.auto_langs || [];

    if (manualSubs.length > 0 || autoSubs.length > 0) {
        subRow.classList.remove('hidden');
        subLangSelect.innerHTML = '';

        if (manualSubs.length > 0) {
            const grp = document.createElement('optgroup');
            grp.label = 'Official Subtitles';
            manualSubs.forEach(s => {
                const opt = document.createElement('option');
                opt.value = s.code;
                opt.textContent = s.name.toUpperCase();
                grp.appendChild(opt);
            });
            subLangSelect.appendChild(grp);
        }

        if (autoSubs.length > 0) {
            const grp = document.createElement('optgroup');
            grp.label = 'Auto-Generated Subtitles';
            autoSubs.forEach(langCode => {
                const opt = document.createElement('option');
                opt.value = langCode;
                opt.textContent = `${langCode.toUpperCase()} (auto)`;
                grp.appendChild(opt);
            });
            subLangSelect.appendChild(grp);
        }

        subCheck.onchange = () => {
            if (subCheck.checked) {
                subLangSelect.classList.remove('hidden');
            } else {
                subLangSelect.classList.add('hidden');
            }
        };
    } else {
        subRow.classList.add('hidden');
    }
}

function setMode(mode) {
    currentMode = mode;
    const btnVideo = $('modeVideo');
    const btnAudio = $('modeAudio');
    const vidSec = $('videoSection');
    const audSec = $('audioSection');

    if (mode === 'video') {
        btnVideo.className = 'flex-1 py-3 px-4 rounded-xl font-bold text-xs uppercase tracking-widest flex items-center justify-center gap-2 transition-all bg-emerald-500/20 text-emerald-400 border border-emerald-500/30 shadow-md';
        btnAudio.className = 'flex-1 py-3 px-4 rounded-xl font-bold text-xs uppercase tracking-widest flex items-center justify-center gap-2 transition-all text-slate-400 hover:text-white hover:bg-white/5 border border-transparent';
        vidSec.classList.remove('hidden');
        audSec.classList.add('hidden');
    } else {
        btnAudio.className = 'flex-1 py-3 px-4 rounded-xl font-bold text-xs uppercase tracking-widest flex items-center justify-center gap-2 transition-all bg-emerald-500/20 text-emerald-400 border border-emerald-500/30 shadow-md';
        btnVideo.className = 'flex-1 py-3 px-4 rounded-xl font-bold text-xs uppercase tracking-widest flex items-center justify-center gap-2 transition-all text-slate-400 hover:text-white hover:bg-white/5 border border-transparent';
        audSec.classList.remove('hidden');
        vidSec.classList.add('hidden');
    }
}

function toggleMoreOptions() {
    const el = $('moreOptions');
    el.classList.toggle('hidden');
}

// ============================================================================
// DIRECT DOWNLOAD EXECUTION & SSE HUD
// ============================================================================

async function startDownload() {
    if (!currentInfo) return;

    const url = currentInfo.url || $('urlInput').value.trim();
    if (!url) return;

    hideError();
    $('mainCard').classList.add('hidden');
    $('completeSection').classList.add('hidden');
    $('progressSection').classList.remove('hidden');

    $('btnDownload').disabled = true;
    $('progressBarFill').style.width = '0%';
    $('progPercent').textContent = '0%';
    $('progSpeed').textContent = '0 KB/s';
    $('progSize').textContent = '0 MB / 0 MB';
    $('progEta').textContent = 'ETA: --:--';
    $('progressStatus').textContent = 'Initializing media download...';

    const body = {
        url: url,
        mode: currentMode,
        quality: currentMode === 'video' ? $('videoFormatSelect').value : 'best',
        audio_format: $('audioExtractFormat').value,
        audio_track: currentMode === 'video' ? ($('audioTrackSelect')?.value || '') : '',
        output_template: $('outputTemplate')?.value?.trim() || '',
        custom_args: $('customArgs').value,
    };

    if ($('subtitleCheck') && $('subtitleCheck').checked) {
        const lang = $('subtitleLang').value;
        body.subtitles = lang ? [lang] : ['en'];
    }

    try {
        const resp = await fetch('/api/download', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });

        const data = await resp.json();

        if (!resp.ok || data.error) {
            showError(data.error || 'Download initialization failed');
            $('progressSection').classList.add('hidden');
            $('mainCard').classList.remove('hidden');
            $('btnDownload').disabled = false;
            return;
        }

        currentJobId = data.job_id;
        connectProgress(data.job_id);

    } catch (err) {
        showError('Network error while requesting download');
        $('progressSection').classList.add('hidden');
        $('mainCard').classList.remove('hidden');
        $('btnDownload').disabled = false;
    }
}

function connectProgress(jobId) {
    if (eventSource) {
        eventSource.close();
    }

    eventSource = new EventSource(`/api/progress/${jobId}`);

    eventSource.onmessage = (e) => {
        try {
            const data = JSON.parse(e.data);
            handleProgressEvent(data);
        } catch (err) {
            console.warn('Progress parse note:', err);
        }
    };

    eventSource.onerror = () => {
        eventSource.close();
        eventSource = null;
    };
}

function handleProgressEvent(data) {
    const offBanner = $('networkOfflineBanner');
    const offText = $('networkOfflineText');

    switch (data.type) {
        case 'progress':
            const pct = data.percent || 0.0;
            $('progressBarFill').style.width = `${pct}%`;
            $('progPercent').textContent = `${pct}%`;
            $('progSpeed').textContent = data.speed_str || '---';
            $('progSize').textContent = `${data.downloaded_str || '0 MB'} / ${data.total_str || '---'}`;
            $('progEta').textContent = data.eta > 0 ? `ETA: ${formatDuration(data.eta)}` : (data.eta_str || 'ETA: ---');
            $('progressStatus').textContent = 'Downloading media fragments...';
            if (offBanner) offBanner.classList.add('hidden');
            break;

        case 'status':
            $('progressStatus').textContent = data.message || 'Connecting...';
            // Check if status is offline notification
            if (data.message && (data.message.includes('OFFLINE') || data.message.includes('Internet connection lost'))) {
                if (offBanner) {
                    offBanner.classList.remove('hidden');
                    offText.textContent = data.message;
                }
            } else if (data.message && data.message.includes('ONLINE')) {
                if (offBanner) offBanner.classList.add('hidden');
                showToast('🌐 Internet restored! Resuming download...', 'success');
            }
            break;

        case 'postprocessing':
            $('progressBarFill').style.width = '99%';
            $('progPercent').textContent = '99%';
            $('progressStatus').textContent = '⚙ Muxing and finalizing metadata via FFmpeg...';
            $('progSpeed').textContent = 'FFmpeg';
            $('progEta').textContent = '--:--';
            break;

        case 'complete':
        case 'done':
            if (eventSource) { eventSource.close(); eventSource = null; }
            $('progressSection').classList.add('hidden');
            if (offBanner) offBanner.classList.add('hidden');

            if (data.status === 'failed' || data.error) {
                $('mainCard').classList.remove('hidden');
                $('btnDownload').disabled = false;
                showError(data.error || data.message || 'Download failed');
                showToast('Download error occurred', 'error');
            } else {
                showComplete(data);
                loadHistory();
                loadStats();
                showToast(`✓ ${(data.title || 'Media')} downloaded successfully!`, 'success');
            }
            break;

        case 'error':
            if (eventSource) { eventSource.close(); eventSource = null; }
            $('progressSection').classList.add('hidden');
            $('mainCard').classList.remove('hidden');
            $('btnDownload').disabled = false;
            if (offBanner) offBanner.classList.add('hidden');
            showError(data.message || 'Download stopped with error');
            showToast('Download failed', 'error');
            break;
    }
}

function showComplete(data) {
    $('completeTitle').textContent = data.title ? `${data.title}` : 'Download Complete!';
    const details = [];
    if (data.filesize_str) details.push(`Size: ${data.filesize_str}`);
    if (data.filename) details.push(`File: ${data.filename}`);
    if (data.filepath) details.push(`Saved in: ${data.filepath}`);
    $('completeDetail').textContent = details.join(' • ');
    $('completeSection').classList.remove('hidden');
}

function resetUI() {
    $('mainCard').classList.add('hidden');
    $('progressSection').classList.add('hidden');
    $('completeSection').classList.add('hidden');
    hideError();
    $('urlInput').value = '';
    $('urlInput').focus();
    $('btnDownload').disabled = false;
    currentInfo = null;
    currentJobId = null;
}

// ============================================================================
// SEARCH ENGINE & PLAYLIST EXPLORER
// ============================================================================

function setSearchFilter(filter) {
    currentSearchFilter = filter;
    ['filterAll', 'filterMusic', 'filterVideo'].forEach(id => {
        const btn = $(id);
        if (btn) btn.classList.remove('active');
    });
    if (filter === 'all') $('filterAll')?.classList.add('active');
    else if (filter === 'music') $('filterMusic')?.classList.add('active');
    else if (filter === 'video') $('filterVideo')?.classList.add('active');
}

async function executeSearch() {
    const q = $('searchInput').value.trim();
    if (!q) {
        showToast('Please type a search query', 'warning');
        return;
    }

    const grid = $('searchResultsGrid');
    const sec = $('searchResultsSection');
    const loadingSec = $('searchLoadingSection');

    sec.classList.remove('hidden');
    grid.innerHTML = '';
    loadingSec.classList.remove('hidden');

    try {
        const resp = await fetch(`/api/search/online?q=${encodeURIComponent(q)}&type=${currentSearchFilter}&limit=24`);
        const data = await resp.json();
        const results = data.results || [];

        $('searchResultsCount').textContent = `Found ${results.length} result(s) for "${q}"`;
        loadingSec.classList.add('hidden');

        if (results.length === 0) {
            grid.innerHTML = `<div class="col-span-full text-center py-16 text-slate-500 font-medium">No results found for "${escHtml(q)}". Try different keywords.</div>`;
            return;
        }

        results.forEach((item) => {
            const isCollection = item.media_type === 'album' || item.media_type === 'playlist';
            const card = document.createElement('div');
            card.className = 'glass-card p-4 flex flex-col justify-between space-y-3';

            const thumbUrl = item.thumbnail || 'https://via.placeholder.com/400x400.png?text=Cover+Art';
            const typeBadge = item.media_type.toUpperCase();
            const lyricsBadge = item.has_synced_lyrics ? `<span class="glass-pill active text-[10px] py-0.5 px-2">🎵 Synced Lyrics</span>` : '';

            const safeUrl = encodeURIComponent(item.url);
            const safeTitle = escHtml(item.title).replace(/'/g, "\\'");
            const safeThumb = encodeURIComponent(thumbUrl);

            card.innerHTML = `
                <div class="flex gap-3.5">
                    <img class="w-16 h-16 rounded-xl object-cover border border-white/10 bg-black/40 shrink-0 shadow-md" src="${thumbUrl}" alt="Thumb"/>
                    <div class="flex-1 min-w-0">
                        <div class="flex items-center gap-1.5 mb-1 flex-wrap">
                            <span class="glass-pill font-mono text-[10px] py-0.5 px-2">${typeBadge}</span>
                            ${lyricsBadge}
                        </div>
                        <h4 class="font-bold text-sm text-white truncate" title="${escHtml(item.title)}">${escHtml(item.title)}</h4>
                        <p class="text-xs text-slate-400 truncate mt-0.5">${escHtml(item.artist || item.album || '')}</p>
                    </div>
                </div>

                <div class="flex items-center justify-between text-xs text-slate-400 font-mono border-t border-white/10 pt-2.5">
                    <span>${item.duration_str || '--:--'}</span>
                    <span class="text-slate-500">${item.platform || 'Direct'}</span>
                </div>

                <div class="flex gap-2 pt-1">
                    ${isCollection ? `
                        <button onclick="openPlaylistExplorer('${safeUrl}', '${safeTitle}', '${safeThumb}', '${item.media_type}')" class="flex-1 btn-glass-secondary text-xs py-2">
                            <span class="material-symbols-outlined text-sm text-cyan-400">queue_music</span>
                            <span>Explore Tracks</span>
                        </button>
                    ` : `
                        <button onclick="downloadFromSearch('${safeUrl}', 'flac')" class="flex-1 btn-glass-primary text-xs py-2">
                            <span class="material-symbols-outlined text-sm">download</span>
                            <span>Download</span>
                        </button>
                    `}
                    <button onclick="inspectMedia('${safeUrl}')" class="btn-glass-secondary text-xs p-2" title="Inspect Lyrics & Tags">
                        <span class="material-symbols-outlined text-sm">info</span>
                    </button>
                </div>
            `;
            grid.appendChild(card);
        });

    } catch (err) {
        loadingSec.classList.add('hidden');
        grid.innerHTML = `<div class="col-span-full text-center py-12 text-rose-400">Search error: ${err.message}</div>`;
    }
}

function downloadFromSearch(encodedUrl, quality) {
    const url = decodeURIComponent(encodedUrl);
    $('urlInput').value = url;
    switchMainTab('url');
    fetchInfo();
}

async function inspectMedia(encodedUrl) {
    const url = decodeURIComponent(encodedUrl);
    const modal = $('inspectModal');
    const content = $('inspectModalContent');

    modal.classList.remove('hidden');
    content.innerHTML = `
        <div class="py-12 flex flex-col items-center justify-center gap-3 text-slate-400">
            <div class="w-8 h-8 rounded-full border-2 border-emerald-500/20 border-t-emerald-400 animate-spin"></div>
            <span class="text-xs font-mono">Fetching full track tags and synchronized lyrics from LRCLIB...</span>
        </div>
    `;

    try {
        const resp = await fetch(`/api/inspect?url=${encodeURIComponent(url)}`);
        const data = await resp.json();

        if (!resp.ok || data.error) {
            content.innerHTML = `<div class="p-4 rounded-xl bg-rose-500/15 border border-rose-500/30 text-rose-300 text-sm">${data.error || 'Could not fetch metadata'}</div>`;
            return;
        }

        const syncedText = data.synced_lyrics || (data.has_synced_lyrics ? data.lyrics_preview : '');
        const plainText = data.plain_lyrics || (!data.has_synced_lyrics ? data.lyrics_preview : '');

        const syncedLyricsHtml = syncedText ? `
            <div class="space-y-2 pt-2">
                <span class="text-xs font-bold text-emerald-400 uppercase tracking-widest font-mono">Synchronized Lyrics (.lrc)</span>
                <pre class="bg-black/40 p-4 rounded-xl text-xs font-mono text-emerald-300 max-h-60 overflow-y-auto whitespace-pre-wrap border border-emerald-500/20 leading-relaxed">${escHtml(syncedText)}</pre>
            </div>
        ` : '';

        const plainLyricsHtml = (!syncedText && plainText) ? `
            <div class="space-y-2 pt-2">
                <span class="text-xs font-bold text-slate-400 uppercase tracking-widest font-mono">Plain Lyrics</span>
                <pre class="bg-black/40 p-4 rounded-xl text-xs font-mono text-slate-300 max-h-60 overflow-y-auto whitespace-pre-wrap border border-white/10 leading-relaxed">${escHtml(plainText)}</pre>
            </div>
        ` : '';

        content.innerHTML = `
            <div class="flex gap-4 items-start">
                <img class="w-24 h-24 rounded-2xl object-cover border border-white/15 bg-black/40 shadow-xl" src="${data.thumbnail || 'https://via.placeholder.com/300'}" alt="Cover"/>
                <div class="space-y-1 min-w-0 flex-1">
                    <span class="glass-pill active text-[10px] py-0.5 px-2">${data.platform || 'Spotify'}</span>
                    <h3 class="text-xl font-bold text-white truncate">${escHtml(data.title)}</h3>
                    <p class="text-sm text-slate-300 font-medium">${escHtml(data.artist || 'Unknown Artist')}</p>
                    <p class="text-xs text-slate-400 font-mono">${escHtml(data.album || '')} • ${data.release_year || '2024'} • ${data.duration_str || '--:--'}</p>
                </div>
            </div>

            <div class="grid grid-cols-2 gap-3 text-xs font-mono pt-3 border-t border-white/10">
                <div class="glass-inner p-3 rounded-xl">
                    <span class="text-slate-400 block text-[10px] uppercase">ISRC Code</span>
                    <span class="text-slate-200 font-bold">${data.isrc || 'N/A'}</span>
                </div>
                <div class="glass-inner p-3 rounded-xl">
                    <span class="text-slate-400 block text-[10px] uppercase">Synced Lyrics</span>
                    <span class="text-emerald-400 font-bold">${data.has_synced_lyrics ? '✓ Available (LRCLIB)' : 'Not available'}</span>
                </div>
            </div>

            ${syncedLyricsHtml}
            ${plainLyricsHtml}

            <div class="pt-4 flex justify-end">
                <button onclick="downloadFromSearch('${encodeURIComponent(url)}', 'flac'); closeInspectModal();" class="btn-glass-primary text-xs py-2.5 px-6">
                    <span class="material-symbols-outlined text-sm">download</span>
                    Download Lossless FLAC
                </button>
            </div>
        `;

    } catch (err) {
        content.innerHTML = `<div class="text-rose-400 p-4">Error loading metadata: ${err.message}</div>`;
    }
}

function closeInspectModal() {
    $('inspectModal')?.classList.add('hidden');
}

// ============================================================================
// PLAYLIST & ALBUM EXPLORER
// ============================================================================

async function openPlaylistExplorer(encodedUrl, title, thumbUrl, type) {
    const url = decodeURIComponent(encodedUrl);
    const thumb = decodeURIComponent(thumbUrl);
    const modal = $('playlistModal');

    $('playlistModalTitle').textContent = title;
    $('playlistModalSubtitle').textContent = `Loading tracks from ${url}...`;
    $('playlistModalThumb').src = thumb;
    $('playlistModalType').textContent = (type || 'PLAYLIST').toUpperCase() + ' EXPLORER';

    modal.classList.remove('hidden');
    $('playlistTrackList').innerHTML = `
        <div class="py-12 flex flex-col items-center justify-center gap-3 text-slate-400">
            <div class="w-8 h-8 rounded-full border-2 border-emerald-500/20 border-t-emerald-400 animate-spin"></div>
            <span class="text-xs font-mono">Fetching full tracklist and metadata...</span>
        </div>
    `;

    try {
        const resp = await fetch(`/api/playlist/tracks?url=${encodeURIComponent(url)}`);
        const data = await resp.json();
        currentPlaylistTracks = data.tracks || [];

        $('playlistModalSubtitle').textContent = `${currentPlaylistTracks.length} tracks found • Select tracks to download`;
        renderPlaylistTracklist();
    } catch (err) {
        $('playlistTrackList').innerHTML = `<div class="p-4 text-rose-400 text-center">Failed to fetch playlist tracks: ${err.message}</div>`;
    }
}

function renderPlaylistTracklist() {
    const container = $('playlistTrackList');
    container.innerHTML = '';

    if (currentPlaylistTracks.length === 0) {
        container.innerHTML = '<div class="text-center py-10 text-slate-500">No tracks found.</div>';
        return;
    }

    currentPlaylistTracks.forEach((t, idx) => {
        const row = document.createElement('label');
        row.className = 'glass-inner p-3 rounded-xl flex items-center justify-between gap-3 cursor-pointer hover:bg-white/[0.06] transition-colors';
        row.innerHTML = `
            <div class="flex items-center gap-3 min-w-0 flex-1">
                <input type="checkbox" name="playlistTrackCheckbox" value="${idx}" checked class="rounded bg-slate-900 border-white/20 text-emerald-500 focus:ring-emerald-500 w-4 h-4"/>
                <span class="font-mono text-xs text-slate-500 w-6">${idx + 1}</span>
                <div class="min-w-0 flex-1">
                    <h5 class="text-sm font-bold text-white truncate">${escHtml(t.title)}</h5>
                    <p class="text-xs text-slate-400 truncate">${escHtml(t.artist || '')}</p>
                </div>
            </div>
            <span class="text-xs font-mono text-slate-400 shrink-0">${t.duration_str || '--:--'}</span>
        `;
        row.querySelector('input').addEventListener('change', updatePlaylistSelectionCount);
        container.appendChild(row);
    });

    updatePlaylistSelectionCount();
}

function selectAllPlaylistTracks(state) {
    document.querySelectorAll('input[name="playlistTrackCheckbox"]').forEach(cb => {
        cb.checked = state;
    });
    updatePlaylistSelectionCount();
}

function updatePlaylistSelectionCount() {
    const checked = document.querySelectorAll('input[name="playlistTrackCheckbox"]:checked').length;
    $('playlistSelectionCount').textContent = `${checked} / ${currentPlaylistTracks.length} selected`;
}

function closePlaylistModal() {
    $('playlistModal')?.classList.add('hidden');
}

async function downloadSelectedPlaylistTracks() {
    const selectedIndices = Array.from(document.querySelectorAll('input[name="playlistTrackCheckbox"]:checked')).map(cb => parseInt(cb.value, 10));
    if (selectedIndices.length === 0) {
        showToast('Please select at least one track', 'warning');
        return;
    }

    const items = selectedIndices.map(idx => currentPlaylistTracks[idx]);
    const quality = $('playlistDownloadQuality').value;

    closePlaylistModal();
    switchMainTab('url');

    $('mainCard').classList.add('hidden');
    $('completeSection').classList.add('hidden');
    $('progressSection').classList.remove('hidden');

    $('progressBarFill').style.width = '0%';
    $('progPercent').textContent = '0%';
    $('progressStatus').textContent = `Starting batch download of ${items.length} track(s)...`;

    try {
        const resp = await fetch('/api/playlist/download-selected', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ items: items, quality: quality }),
        });
        const data = await resp.json();
        if (data.job_id) {
            currentJobId = data.job_id;
            connectProgress(data.job_id);
        } else {
            showError(data.error || 'Failed to start batch download');
        }
    } catch (err) {
        showError('Batch download failed: ' + err.message);
    }
}

// ============================================================================
// UNIVERSAL MEDIA SNIFFER & STREAM REVERSE-ENGINEER
// ============================================================================

async function pasteToUniversalInput() {
    try {
        const text = await navigator.clipboard.readText();
        if (text) {
            $('uniUrlInput').value = text.trim();
            showToast('Pasted URL from clipboard', 'success');
            sniffUniversal();
        }
    } catch (e) {
        showToast('Please press Ctrl+V to paste', 'warning');
    }
}

function resetUniversalUI() {
    $('uniScanningBox').classList.add('hidden');
    $('uniResultsCard').classList.add('hidden');
    $('uniProgressSection').classList.add('hidden');
    $('uniCompleteSection').classList.add('hidden');
    $('uniErrorMsg').classList.add('hidden');
    $('uniUrlInput').value = '';
    $('btnUniSniff').disabled = false;
    currentUniCandidates = [];
}

async function sniffUniversal() {
    const url = $('uniUrlInput').value.trim();
    if (!url) {
        showToast('Please enter a webpage or stream URL', 'warning');
        return;
    }

    $('uniErrorMsg').classList.add('hidden');
    $('uniResultsCard').classList.add('hidden');
    $('uniProgressSection').classList.add('hidden');
    $('uniCompleteSection').classList.add('hidden');
    $('uniScanningBox').classList.remove('hidden');
    $('uniScanningStatus').textContent = 'Launching headless browser and inspecting network streams...';
    $('btnUniSniff').disabled = true;
    $('uniBtnIcon').textContent = 'sync';
    $('uniBtnIcon').classList.add('animate-spin');
    $('uniBtnText').textContent = 'Sniffing...';

    const statusSteps = [
        'Launching headless Chromium...',
        'Traversing nested <iframe> players & dismissing popups...',
        'Synthesizing direct API patterns & bitwise ciphers...',
        'Intercepting HLS/DASH master manifests and subtitles...',
        'Inspecting audio renditions and unique resolutions...'
    ];
    let stepIdx = 0;
    const stepInterval = setInterval(() => {
        if (stepIdx < statusSteps.length) {
            $('uniScanningStatus').textContent = statusSteps[stepIdx++];
        }
    }, 2400);

    try {
        const resp = await fetch('/api/universal/sniff', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url: url, timeout: 25 })
        });
        clearInterval(stepInterval);

        const data = await resp.json();
        $('uniScanningBox').classList.add('hidden');
        $('btnUniSniff').disabled = false;
        $('uniBtnIcon').textContent = 'travel_explore';
        $('uniBtnIcon').classList.remove('animate-spin');
        $('uniBtnText').textContent = 'Sniff Streams';

        if (!resp.ok || data.error) {
            $('uniErrorText').textContent = data.error || 'Failed to sniff webpage streams.';
            $('uniErrorMsg').classList.remove('hidden');
            return;
        }

        if (!data.candidates || data.candidates.length === 0) {
            $('uniErrorText').textContent = 'No playable media streams found on this webpage. It may use unsupported proprietary canvas or DRM.';
            $('uniErrorMsg').classList.remove('hidden');
            return;
        }

        currentUniCandidates = data.candidates;
        currentUniIndex = 0;

        const switcher = $('uniCandidateSwitcher');
        const sel = $('uniCandidateSelect');
        if (currentUniCandidates.length > 1) {
            switcher.classList.remove('hidden');
            sel.innerHTML = '';
            currentUniCandidates.forEach((c, idx) => {
                const opt = document.createElement('option');
                opt.value = idx;
                opt.textContent = `${idx + 1}. [${c.type.toUpperCase()}] ${c.title.slice(0, 32)}...`;
                sel.appendChild(opt);
            });
        } else {
            switcher.classList.add('hidden');
        }

        renderUniversalCandidate(0);
        $('uniResultsCard').classList.remove('hidden');

    } catch (err) {
        clearInterval(stepInterval);
        $('uniScanningBox').classList.add('hidden');
        $('btnUniSniff').disabled = false;
        $('uniBtnIcon').textContent = 'travel_explore';
        $('uniBtnIcon').classList.remove('animate-spin');
        $('uniBtnText').textContent = 'Sniff Streams';
        $('uniErrorText').textContent = 'Network error while analyzing webpage: ' + err.message;
        $('uniErrorMsg').classList.remove('hidden');
    }
}

function onSwitchUniversalCandidate() {
    const sel = $('uniCandidateSelect');
    const idx = parseInt(sel.value, 10) || 0;
    renderUniversalCandidate(idx);
}

function renderUniversalCandidate(idx) {
    currentUniIndex = idx;
    const c = currentUniCandidates[idx];
    if (!c) return;

    $('uniStreamTitle').textContent = c.title || 'Discovered Media Stream';
    $('uniStreamTypeBadge').textContent = (c.type || 'HLS').toUpperCase();
    $('uniStreamDuration').textContent = `Duration: ${c.duration_str || '--:--'}`;
    $('uniStreamCandidatesCount').textContent = `Streams: ${currentUniCandidates.length}`;

    // DRM Banner
    if (c.is_drm) {
        $('uniDrmBanner').classList.remove('hidden');
        $('uniDrmNotice').textContent = c.drm_notice || 'DRM Protection detected. This stream cannot be downloaded.';
        $('uniDownloadControls').classList.add('opacity-40', 'pointer-events-none');
    } else {
        $('uniDrmBanner').classList.add('hidden');
        $('uniDownloadControls').classList.remove('opacity-40', 'pointer-events-none');
    }

    // 1. Video Quality Pills
    const pillsContainer = $('uniQualityPills');
    pillsContainer.innerHTML = '';
    currentUniSelectedQuality = null;
    currentUniAudioOnly = false;

    const heights = c.unique_resolutions || [];
    if (heights.length > 0) {
        const bestBtn = document.createElement('button');
        bestBtn.type = 'button';
        bestBtn.className = 'uni-q-pill glass-pill active py-2 px-4 cursor-pointer';
        bestBtn.textContent = `⭐ Best (${heights[0]}p)`;
        bestBtn.onclick = () => selectUniversalQuality(null, bestBtn, `Best (${heights[0]}p)`);
        pillsContainer.appendChild(bestBtn);

        heights.forEach(h => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'uni-q-pill glass-pill py-2 px-4 cursor-pointer';
            btn.textContent = `${h}p`;
            btn.onclick = () => selectUniversalQuality(h, btn, `${h}p`);
            pillsContainer.appendChild(btn);
        });

        $('uniSelectedQualityLabel').textContent = `Best (${heights[0]}p)`;
    } else {
        const defaultBtn = document.createElement('button');
        defaultBtn.type = 'button';
        defaultBtn.className = 'uni-q-pill glass-pill active py-2 px-4 cursor-pointer';
        defaultBtn.textContent = 'Standard Video Stream';
        defaultBtn.onclick = () => selectUniversalQuality(null, defaultBtn, 'Standard Stream');
        pillsContainer.appendChild(defaultBtn);
        $('uniSelectedQualityLabel').textContent = 'Standard Stream';
    }

    // Audio-Only Pill
    const audioOnlyBtn = document.createElement('button');
    audioOnlyBtn.type = 'button';
    audioOnlyBtn.className = 'uni-q-pill glass-pill py-2 px-4 cursor-pointer';
    audioOnlyBtn.textContent = '🎵 Audio Only';
    audioOnlyBtn.onclick = () => selectUniversalAudioOnly(audioOnlyBtn);
    pillsContainer.appendChild(audioOnlyBtn);

    // 2. Audio Renditions
    const audioSelect = $('uniAudioSelect');
    audioSelect.innerHTML = '<option value="">Default Audio Stream</option>';
    const audioTracks = c.audio_options || [];
    if (audioTracks.length > 0) {
        audioTracks.forEach(at => {
            const opt = document.createElement('option');
            opt.value = at.format_id;
            opt.textContent = at.label;
            audioSelect.appendChild(opt);
        });
    }

    // 3. Subtitles
    const subContainer = $('uniSubtitlesList');
    subContainer.innerHTML = '';
    const subs = c.subtitles || [];
    if (subs.length > 0) {
        subs.forEach(st => {
            const label = document.createElement('label');
            label.className = 'flex items-center gap-2 text-xs text-white cursor-pointer p-1.5 rounded hover:bg-white/5';
            label.innerHTML = `
                <input type="checkbox" name="uniSubCheckbox" value="${st.language}" class="rounded bg-slate-900 border-white/20 text-emerald-500 focus:ring-emerald-500"/>
                <span class="truncate">${st.label}</span>
            `;
            subContainer.appendChild(label);
        });
    } else {
        subContainer.innerHTML = '<div class="text-xs text-slate-500 italic col-span-3">No embedded or external subtitles found for this stream.</div>';
    }
}

function selectUniversalQuality(height, btnEl, labelText) {
    currentUniSelectedQuality = height;
    currentUniAudioOnly = false;
    $('uniSelectedQualityLabel').textContent = labelText;

    document.querySelectorAll('.uni-q-pill').forEach(b => {
        b.className = 'uni-q-pill glass-pill py-2 px-4 cursor-pointer';
    });
    btnEl.className = 'uni-q-pill glass-pill active py-2 px-4 cursor-pointer';
}

function selectUniversalAudioOnly(btnEl) {
    currentUniSelectedQuality = null;
    currentUniAudioOnly = true;
    $('uniSelectedQualityLabel').textContent = 'Audio Only (Lossless / Best)';

    document.querySelectorAll('.uni-q-pill').forEach(b => {
        b.className = 'uni-q-pill glass-pill py-2 px-4 cursor-pointer';
    });
    btnEl.className = 'uni-q-pill glass-pill active py-2 px-4 cursor-pointer';
}

function setAllUniversalSubs(selectAll) {
    document.querySelectorAll('input[name="uniSubCheckbox"]').forEach(cb => {
        cb.checked = selectAll;
    });
}

async function startUniversalDownload() {
    const c = currentUniCandidates[currentUniIndex];
    if (!c) return;

    if (c.is_drm) {
        showToast('Cannot download: Stream has DRM encryption', 'error');
        return;
    }

    const selectedSubs = [];
    document.querySelectorAll('input[name="uniSubCheckbox"]:checked').forEach(cb => {
        selectedSubs.push(cb.value);
    });

    const outputFormat = document.querySelector('input[name="uniOutputFormat"]:checked')?.value || 'mkv';
    const audioId = $('uniAudioSelect').value || null;

    $('uniResultsCard').classList.add('hidden');
    $('uniProgressSection').classList.remove('hidden');
    $('uniCompleteSection').classList.add('hidden');
    $('uniProgressStatus').textContent = 'Connecting and initializing stream download...';
    $('uniProgressBarFill').style.width = '0%';
    $('uniProgPercent').textContent = '0%';
    $('uniProgSpeed').textContent = '0 KB/s';
    $('uniProgSize').textContent = '0 MB / 0 MB';
    $('uniProgEta').textContent = 'ETA: --:--';

    try {
        const resp = await fetch('/api/universal/download', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                url: c.url,
                stream_url: c.url,
                type: c.type,
                headers: c.headers,
                title: c.title,
                page_url: c.page_url,
                is_drm: c.is_drm,
                duration_s: c.duration_s,
                resolution: currentUniSelectedQuality,
                audio_id: audioId,
                audio_only: currentUniAudioOnly,
                selected_subtitles: selectedSubs,
                subtitles_info: c.subtitles || [],
                local_manifest_path: c.local_manifest_path || '',
                output_format: outputFormat
            })
        });

        const data = await resp.json();
        if (!resp.ok || data.error) {
            showToast('Download start failed: ' + (data.error || 'Unknown error'), 'error');
            $('uniProgressSection').classList.add('hidden');
            $('uniResultsCard').classList.remove('hidden');
            return;
        }

        currentUniJobId = data.job_id;
        listenToUniversalProgress(currentUniJobId);

    } catch (err) {
        showToast('Error initiating download: ' + err.message, 'error');
        $('uniProgressSection').classList.add('hidden');
        $('uniResultsCard').classList.remove('hidden');
    }
}

function listenToUniversalProgress(jobId) {
    if (currentUniEventSource) {
        currentUniEventSource.close();
    }

    currentUniEventSource = new EventSource(`/api/progress/${jobId}`);

    currentUniEventSource.onmessage = e => {
        try {
            const data = JSON.parse(e.data);

            if (data.type === 'progress') {
                const pct = data.percent || 0.0;
                $('uniProgressBarFill').style.width = `${pct}%`;
                $('uniProgPercent').textContent = `${pct.toFixed(1)}%`;
                $('uniProgSpeed').textContent = data.speed_str || '---';
                $('uniProgSize').textContent = `${data.downloaded_str || '---'} / ${data.total_str || '---'}`;
                $('uniProgEta').textContent = data.eta_str ? `ETA: ${data.eta_str}` : 'ETA: ---';
                $('uniProgressStatus').textContent = (pct >= 99) ? 'Muxing video, audio & subtitles via FFmpeg...' : 'Downloading media stream...';
            } else if (data.type === 'done' || data.status === 'complete') {
                currentUniEventSource.close();
                $('uniProgressSection').classList.add('hidden');
                $('uniCompleteSection').classList.remove('hidden');
                $('uniCompleteTitle').textContent = 'Download Complete!';
                $('uniCompleteDetail').textContent = `${data.title || 'Media File'} • ${data.filesize_str || ''} • Saved to: ${data.filepath || ''}`;
                showToast('Stream downloaded & muxed successfully!', 'success');
                loadStats();
                loadHistory();
            } else if (data.type === 'error') {
                currentUniEventSource.close();
                $('uniProgressSection').classList.add('hidden');
                $('uniResultsCard').classList.remove('hidden');
                showToast('Download error: ' + (data.message || 'Stream download failed'), 'error');
            }
        } catch (err) {
            console.error('Error parsing SSE event:', err);
        }
    };

    currentUniEventSource.onerror = () => {
        currentUniEventSource?.close();
    };
}

// ============================================================================
// HISTORY, STATS & SETTINGS
// ============================================================================

async function loadHistory() {
    try {
        const resp = await fetch('/api/history?limit=50');
        const data = await resp.json();
        allHistoryItems = data.downloads || [];
        renderHistoryList(allHistoryItems);
    } catch (err) {
        // Silent fail
    }
}

function renderHistoryList(items) {
    const list = $('historyList');
    if (!list) return;

    if (!items || items.length === 0) {
        list.innerHTML = '<div class="text-center py-12 text-slate-500 text-sm">No downloads recorded yet. Paste a URL to get started!</div>';
        return;
    }

    list.innerHTML = '';
    items.forEach(d => {
        const item = document.createElement('div');
        item.className = 'glass-card p-3.5 flex items-center justify-between gap-4';

        const isVideo = d.media_type !== 'audio';
        const icon = isVideo ? 'movie' : 'music_note';
        const title = d.title || 'Unknown Media';
        const size = d.status === 'complete' ? (d.filesize_str || '') : 'FAILED';
        const sizeClass = d.status === 'complete' ? 'text-slate-300' : 'text-rose-400';

        item.innerHTML = `
            <div class="flex items-center gap-3.5 min-w-0 flex-1">
                <div class="w-10 h-10 rounded-xl bg-white/[0.05] border border-white/10 flex items-center justify-center text-emerald-400 shrink-0">
                    <span class="material-symbols-outlined text-lg">${icon}</span>
                </div>
                <div class="min-w-0 flex-1">
                    <h4 class="font-bold text-sm text-white truncate" title="${escHtml(title)}">${escHtml(title)}</h4>
                    <p class="text-xs text-slate-400 font-mono flex items-center gap-2 mt-0.5">
                        <span class="text-emerald-400">${d.platform || 'Direct'}</span>
                        <span>•</span>
                        <span>${formatDate(d.created_at)}</span>
                    </p>
                </div>
            </div>

            <div class="flex items-center gap-4 shrink-0">
                <span class="font-mono text-xs font-semibold ${sizeClass}">${size}</span>
                <div class="flex items-center gap-1">
                    <button class="btn-glass-secondary p-2 text-xs" title="Re-download">
                        <span class="material-symbols-outlined text-sm">replay</span>
                    </button>
                    ${d.filepath ? `
                        <button class="btn-glass-secondary p-2 text-xs" title="Open containing folder">
                            <span class="material-symbols-outlined text-sm">folder_open</span>
                        </button>
                    ` : ''}
                </div>
            </div>
        `;

        const [replayBtn, folderBtn] = item.querySelectorAll('button');
        if (replayBtn) {
            replayBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                if (d.url) {
                    $('urlInput').value = d.url;
                    switchMainTab('url');
                    fetchInfo();
                }
            });
        }
        if (folderBtn) {
            folderBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                openDownloadsFolder(d.filepath);
            });
        }

        list.appendChild(item);
    });
}

function filterHistoryList(query) {
    const q = (query || '').toLowerCase().trim();
    if (!q) {
        renderHistoryList(allHistoryItems);
        return;
    }
    const filtered = allHistoryItems.filter(item => {
        return (item.title && item.title.toLowerCase().includes(q)) ||
               (item.platform && item.platform.toLowerCase().includes(q));
    });
    renderHistoryList(filtered);
}

async function confirmClearHistory() {
    if (!confirm('Are you sure you want to clear your download history? Downloaded files on disk will NOT be deleted.')) {
        return;
    }
    try {
        const resp = await fetch('/api/history/clear', { method: 'POST' });
        const data = await resp.json();
        if (data.success) {
            allHistoryItems = [];
            renderHistoryList([]);
            loadStats();
            showToast('Download history cleared', 'success');
        } else {
            showToast(data.error || 'Failed to clear history', 'error');
        }
    } catch (err) {
        showToast('Error communicating with server', 'error');
    }
}

async function loadStats() {
    try {
        const resp = await fetch('/api/stats');
        const data = await resp.json();
        $('statTotal').textContent = data.total_downloads || 0;
        $('statSize').textContent = data.total_size_human || '0 B';
    } catch (err) {
        // Silent fail
    }
}

// ============================================================================
// SETTINGS MODAL & PREFERENCES
// ============================================================================

async function openSettingsModal() {
    const modal = $('settingsModal');
    modal.classList.remove('hidden');

    try {
        const resp = await fetch('/api/settings');
        const data = await resp.json();
        $('settingBaseDir').value = data.video_dir ? data.video_dir.split('\\videos')[0].split('/videos')[0] : '';
        $('settingOutputTemplate').value = data.output_template || '%(title)s.%(ext)s';
        $('settingEmbedThumbnail').checked = !!data.embed_thumbnail;
        $('settingEmbedMetadata').checked = !!data.embed_metadata;
    } catch (err) {
        console.warn('Settings load error:', err);
    }

    loadSystemStatus();
}

function closeSettingsModal() {
    $('settingsModal')?.classList.add('hidden');
}

async function saveSettings() {
    const body = {
        output_template: $('settingOutputTemplate').value.trim() || '%(title)s.%(ext)s',
        embed_thumbnail: $('settingEmbedThumbnail').checked,
        embed_metadata: $('settingEmbedMetadata').checked,
    };

    try {
        const resp = await fetch('/api/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        });
        if (resp.ok) {
            showToast('Preferences saved successfully', 'success');
            closeSettingsModal();
        } else {
            showToast('Could not save settings', 'error');
        }
    } catch (err) {
        showToast('Error saving settings', 'error');
    }
}

// ============================================================================
// UTILITIES & FEEDBACK
// ============================================================================

function showFetching(show) {
    const btn = $('btnFetch');
    if (show) {
        btn.disabled = true;
        $('loadingSection').classList.remove('hidden');
    } else {
        btn.disabled = false;
        $('loadingSection').classList.add('hidden');
    }
}

function showError(msg) {
    const el = $('errorMsg');
    const textEl = $('errorMsgText');
    textEl.textContent = msg;
    el.classList.remove('hidden');
}

function hideError() {
    $('errorMsg')?.classList.add('hidden');
}

function showToast(message, type = 'success') {
    const toast = $('toast');
    const icon = $('toastIcon');
    const text = $('toastMessage');

    text.textContent = message;
    toast.className = `toast-${type}`;

    if (type === 'success') {
        icon.textContent = 'check_circle';
        icon.className = 'material-symbols-outlined text-lg text-emerald-400';
    } else if (type === 'error') {
        icon.textContent = 'error';
        icon.className = 'material-symbols-outlined text-lg text-rose-400';
    } else if (type === 'warning') {
        icon.textContent = 'warning';
        icon.className = 'material-symbols-outlined text-lg text-amber-400';
    } else {
        icon.textContent = 'info';
        icon.className = 'material-symbols-outlined text-lg text-cyan-400';
    }

    toast.classList.add('show');
    setTimeout(() => toast.classList.remove('show'), 3800);
}

async function pasteFromClipboard() {
    try {
        const text = await navigator.clipboard.readText();
        if (text) {
            $('urlInput').value = text.trim();
            showToast('Pasted URL from clipboard', 'success');
            fetchInfo();
        }
    } catch (err) {
        showToast('Press Ctrl+V to paste link manually', 'warning');
    }
}

function setupPasteListener() {
    const input = $('urlInput');
    if (!input) return;

    input.addEventListener('paste', () => {
        setTimeout(() => {
            const val = input.value.trim();
            if (val && (val.startsWith('http://') || val.startsWith('https://'))) {
                fetchInfo();
            }
        }, 80);
    });
}

function setupKeyboardShortcuts() {
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
            closeInspectModal();
            closePlaylistModal();
            closeSettingsModal();
        }
    });
}

function formatDuration(seconds) {
    if (!seconds || seconds <= 0) return '0:00';
    const h = Math.floor(seconds / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    const s = Math.floor(seconds % 60);
    if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
    return `${m}:${String(s).padStart(2, '0')}`;
}

function formatDate(dateStr) {
    try {
        const d = new Date(dateStr);
        if (isNaN(d.getTime())) return '';
        const now = new Date();
        const diff = now - d;
        const mins = Math.floor(diff / 60000);
        if (mins < 1) return 'just now';
        if (mins < 60) return `${mins}m ago`;
        const hrs = Math.floor(mins / 60);
        if (hrs < 24) return `${hrs}h ago`;
        const days = Math.floor(hrs / 24);
        if (days < 7) return `${days}d ago`;
        return d.toLocaleDateString();
    } catch {
        return '';
    }
}

function escHtml(str) {
    const div = document.createElement('div');
    div.textContent = str || '';
    return div.innerHTML;
}

// ============================================================================
// CANCEL DOWNLOAD HANDLERS
// ============================================================================

async function cancelDownload() {
    if (!currentJobId) return;
    try {
        await fetch(`/api/cancel/${currentJobId}`, { method: 'POST' });
    } catch (err) {
        // Fallback
    }
    if (eventSource) {
        eventSource.close();
        eventSource = null;
    }
    $('progressSection').classList.add('hidden');
    $('mainCard').classList.remove('hidden');
    $('btnDownload').disabled = false;
    showToast('Download cancelled', 'info');
}

async function cancelUniversalDownload() {
    if (!currentUniJobId) return;
    try {
        await fetch(`/api/universal/cancel/${currentUniJobId}`, { method: 'POST' });
    } catch (err) {
        // Fallback
    }
    if (currentUniEventSource) {
        currentUniEventSource.close();
        currentUniEventSource = null;
    }
    $('uniProgressSection').classList.add('hidden');
    $('uniResultsCard').classList.remove('hidden');
    if ($('btnUniStartDownload')) $('btnUniStartDownload').disabled = false;
    showToast('Universal download cancelled', 'info');
}
