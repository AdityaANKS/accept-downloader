/* ============================================================================
   VAULT STUDIO — Frontend Workstation Controller
   Full CLI parity + In-Browser Media Preview, Watchlist Sync & Studio Tools
   ============================================================================ */

let currentInfo = null;
let currentMode = 'video';
let currentJobId = null;
let eventSource = null;
let currentMainTab = 'url';
let currentSearchFilter = 'all';
let currentPlaylistTracks = [];
let allHistoryItems = [];
let lastCompletedFile = '';
let lastCompletedTitle = '';
let lastPreviewPath = '';
let lastPreviewTitle = '';
let downloadStartedAt = 0;
let elapsedTimer = null;
const PLAYER_SYNC_CH = ('BroadcastChannel' in window) ? new BroadcastChannel('vault_player_sync') : null;

// Sniffer state
let currentUniCandidates = [];
let currentUniIndex = 0;
let currentUniSelectedQuality = null;
let currentUniAudioOnly = false;
let currentUniJobId = null;
let currentUniEventSource = null;

// Studio Tools state
let studioFiles = [];
let selectedStudioFile = '';

const $ = id => document.getElementById(id);

document.addEventListener('DOMContentLoaded', () => {
    loadStats();
    loadHistory();
    loadSystemStatus();
    pollActiveJobs();
    setupPasteListener();
    setupKeyboardShortcuts();
    setupPlayerSyncListeners();
    setInterval(pollActiveJobs, 5000);
});

// ============================================================================
// SYSTEM STATUS & DIAGNOSTICS
// ============================================================================

async function loadSystemStatus() {
    try {
        const resp = await fetch('/api/system-status');
        if (!resp.ok) return;
        const data = await resp.json();

        const engineLabel = data.yt_dlp_version
            ? `yt-dlp ${data.yt_dlp_version} ${data.ffmpeg_available ? '• FFmpeg Ready' : '• FFmpeg Missing'}`
            : 'Engine Ready';
        if ($('headerEngineStatus')) $('headerEngineStatus').textContent = engineLabel;
        if ($('statFreeSpace') && data.free_space_str) $('statFreeSpace').textContent = data.free_space_str;

        const ffBanner = $('ffmpegMissingBanner');
        if (ffBanner) {
            if (data.ffmpeg_available) ffBanner.classList.add('hidden');
            else ffBanner.classList.remove('hidden');
        }

        if ($('diagYtdlp')) $('diagYtdlp').textContent = data.yt_dlp_version ? `v${data.yt_dlp_version}` : 'Not found';
        if ($('diagFfmpeg')) $('diagFfmpeg').textContent = data.ffmpeg_available ? (data.ffmpeg_version || 'Available') : 'Missing';
        if ($('diagPlaywright')) $('diagPlaywright').textContent = data.playwright_available ? 'Chromium Ready' : 'Fallback';
    } catch (err) {
        console.warn('System status check:', err);
    }
}

async function pollActiveJobs() {
    try {
        const resp = await fetch('/api/jobs');
        if (!resp.ok) return;
        const data = await resp.json();
        const jobs = data.jobs || [];
        const pill = $('headerActiveJobsPill');
        const label = $('headerActiveJobsCount');
        if (pill && label) {
            if (jobs.length > 0) {
                pill.classList.remove('hidden');
                label.textContent = `${jobs.length} active`;
            } else {
                pill.classList.add('hidden');
            }
        }
    } catch {
        // Silent
    }
}

async function openDownloadsFolder(folderPath = null) {
    try {
        const url = folderPath ? `/api/open-folder?path=${encodeURIComponent(folderPath)}` : '/api/open-folder';
        const resp = await fetch(url, { method: 'POST' });
        const data = await resp.json();
        if (data.success) showToast('Opened folder in file explorer', 'success');
        else showToast(`Path: ${data.path || 'Saved'}`, 'info');
    } catch {
        showToast('Could not open folder automatically', 'warning');
    }
}

// ============================================================================
// NAVIGATION & TABS
// ============================================================================

function toggleSidebar() {
    $('sidebar')?.classList.toggle('open');
}

function switchMainTab(tab) {
    currentMainTab = tab;

    const containers = {
        url: $('urlModeContainer'),
        search: $('searchModeContainer'),
        universal: $('universalModeContainer'),
        watchlist: $('watchlistModeContainer'),
        tools: $('toolsModeContainer'),
        history: $('historyModeContainer'),
    };
    const tabBtns = {
        url: $('tabUrlMode'),
        search: $('tabSearchMode'),
        universal: $('tabUniversalMode'),
        watchlist: $('tabWatchlistMode'),
        tools: $('tabToolsMode'),
        history: $('tabHistoryMode'),
    };
    const navItems = {
        url: $('navDirectLink'),
        search: $('navSearch'),
        universal: $('navUniversal'),
        watchlist: $('navWatchlist'),
        tools: $('navTools'),
        history: $('navHistory'),
    };

    Object.keys(containers).forEach(k => {
        containers[k]?.classList.toggle('hidden', k !== tab);
        tabBtns[k]?.classList.toggle('active', k === tab);
        navItems[k]?.classList.toggle('active', k === tab);
    });

    if (tab === 'url') setTimeout(() => $('urlInput')?.focus(), 40);
    else if (tab === 'search') setTimeout(() => $('searchInput')?.focus(), 40);
    else if (tab === 'universal') setTimeout(() => $('uniUrlInput')?.focus(), 40);
    else if (tab === 'watchlist') loadWatchlist();
    else if (tab === 'tools') loadStudioFiles();
    else if (tab === 'history') {
        loadHistory();
        loadStats();
        setTimeout(() => $('historyFilterInput')?.focus(), 40);
    }

    $('sidebar')?.classList.remove('open');
}

function setDownloadInputMode(subMode) {
    const isBatch = subMode === 'batch';
    $('singleUrlBox')?.classList.toggle('hidden', isBatch);
    $('batchUrlBox')?.classList.toggle('hidden', !isBatch);
    $('dlSubSingle')?.classList.toggle('active', !isBatch);
    $('dlSubBatch')?.classList.toggle('active', isBatch);
}

// ============================================================================
// DIRECT URL FETCHING & BATCH DOWNLOAD
// ============================================================================

async function fetchInfo() {
    const url = $('urlInput').value.trim();
    if (!url) {
        showToast('Please enter or paste a URL', 'warning');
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
            showError(data.error || 'Could not extract media info.');
            return;
        }

        currentInfo = data;
        renderMediaPreview(data);
        $('mainCard').classList.remove('hidden');
    } catch {
        showError('Network error while contacting VAULT server.');
    } finally {
        showFetching(false);
    }
}

function renderMediaPreview(data) {
    $('titleText').textContent = data.title || 'Unknown Title';
    $('uploaderText').textContent = data.uploader ? `By ${data.uploader}` : '';

    const durBadge = $('durationBadge');
    if (durBadge) {
        durBadge.textContent = data.duration_str || formatDuration(data.duration) || '--:--';
    }

    const platBadge = $('platformBadge');
    if (platBadge) {
        const platform = (data.platform || 'Media').toLowerCase();
        platBadge.textContent = data.platform || 'Media';
        platBadge.className = 'studio-pill font-mono';
        if (platform.includes('youtube')) platBadge.classList.add('brand-pill-youtube');
        else if (platform.includes('spotify')) platBadge.classList.add('brand-pill-spotify');
        else if (platform.includes('tiktok')) platBadge.classList.add('brand-pill-tiktok');
        else if (platform.includes('instagram')) platBadge.classList.add('brand-pill-instagram');
        else if (platform.includes('twitter') || platform.includes('x')) platBadge.classList.add('brand-pill-twitter');
        else platBadge.classList.add('active');
    }

    const thumbEl = $('videoThumb');
    if (thumbEl) {
        thumbEl.src = data.thumbnail || '';
    }

    // Playlist detection
    const plRow = $('playlistRangeRow');
    if (plRow) {
        if (data.is_playlist) {
            plRow.classList.remove('hidden');
            $('playlistDetectedLabel').textContent = data.playlist_count
                ? `Playlist Detected (${data.playlist_count} items)`
                : 'Playlist Detected';
        } else {
            plRow.classList.add('hidden');
        }
    }

    if (data.is_music || (data.platform && data.platform.toLowerCase() === 'spotify')) {
        setMode('audio');
    } else {
        setMode('video');
    }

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
        ['2160p', '1440p', '1080p', '720p', '480p'].forEach(q => {
            const opt = document.createElement('option');
            opt.value = q;
            opt.textContent = q === '1080p' ? '1080p (Default)' : q;
            if (q === '1080p') opt.selected = true;
            videoSelect.appendChild(opt);
        });
        $('qualityBadge').textContent = '1080p';
    }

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
                opt.textContent = (s.name || s.code).toUpperCase();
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
            subLangSelect.classList.toggle('hidden', !subCheck.checked);
        };
    } else {
        subRow.classList.add('hidden');
    }
}

function setMode(mode) {
    currentMode = mode;
    const map = {
        video: $('modeVideo'),
        audio: $('modeAudio'),
        thumbnail: $('modeThumbnail'),
        subtitles: $('modeSubtitles'),
    };
    Object.keys(map).forEach(k => map[k]?.classList.toggle('active', k === mode));

    $('videoSection')?.classList.toggle('hidden', mode !== 'video');
    $('audioSection')?.classList.toggle('hidden', mode !== 'audio');
    $('thumbnailSection')?.classList.toggle('hidden', mode !== 'thumbnail');

    const showClip = (mode === 'video' || mode === 'audio');
    $('clipTrimRow')?.classList.toggle('hidden', !showClip);
    if (mode === 'subtitles' && $('subtitleRow') && !$('subtitleRow').classList.contains('hidden')) {
        $('subtitleCheck').checked = true;
        $('subtitleLang')?.classList.remove('hidden');
    }
}

function toggleMoreOptions() {
    $('moreOptions')?.classList.toggle('hidden');
}

async function startDownload() {
    if (!currentInfo) return;
    const url = currentInfo.url || $('urlInput').value.trim();
    if (!url) return;

    const clipStart = $('clipStartInput')?.value.trim() || '';
    const clipEnd = $('clipEndInput')?.value.trim() || '';
    const clipRange = (clipStart && clipEnd) ? `${clipStart}-${clipEnd}` : '';

    const body = {
        url,
        mode: currentMode,
        quality: currentMode === 'video' ? $('videoFormatSelect').value : 'best',
        audio_format: $('audioExtractFormat').value,
        audio_track: currentMode === 'video' ? ($('audioTrackSelect')?.value || '') : '',
        output_template: $('outputTemplate')?.value?.trim() || '',
        clip_range: clipRange,
        sponsorblock: $('optSponsorBlock')?.checked || undefined,
        split_chapters: $('optSplitChapters')?.checked || undefined,
        is_playlist: !!currentInfo.is_playlist,
        playlist_start: $('playlistStartInput')?.value.trim() || null,
        playlist_end: $('playlistEndInput')?.value.trim() || null,
        skip_existing: $('playlistSkipExisting')?.checked ?? true,
        custom_args: $('customArgs')?.value || '',
    };

    if ($('subtitleCheck')?.checked || currentMode === 'subtitles') {
        const lang = $('subtitleLang')?.value;
        body.subtitles = lang ? [lang] : ['en'];
    }

    await launchDownloadJob('/api/download', body, 'Initializing media download...');
}

async function startBatchDownload() {
    const raw = $('batchUrlsInput')?.value || '';
    const urls = raw.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
    if (urls.length === 0) {
        showToast('Paste at least one URL for batch download', 'warning');
        return;
    }

    const body = {
        urls,
        mode: $('batchModeSelect')?.value || 'video',
        quality: $('batchQualitySelect')?.value || '1080p',
        audio_format: $('batchAudioSelect')?.value || 'mp3',
    };

    await launchDownloadJob('/api/batch/download', body, `Starting batch of ${urls.length} URL(s)...`);
}

function stopElapsedTimer() {
    if (elapsedTimer) {
        clearInterval(elapsedTimer);
        elapsedTimer = null;
    }
}

function startElapsedTimer() {
    stopElapsedTimer();
    downloadStartedAt = Date.now();
    const lbl = $('progElapsed');
    if (lbl) lbl.textContent = 'Elapsed: 00:00';
    elapsedTimer = setInterval(() => {
        if (!$('progElapsed')) return;
        const sec = Math.floor((Date.now() - downloadStartedAt) / 1000);
        $('progElapsed').textContent = `Elapsed: ${formatDuration(sec)}`;
    }, 1000);
}

function setDownloadPhase(phase) {
    const pRes = $('phaseResolve');
    const pDl = $('phaseDownload');
    const pPost = $('phasePost');
    if (!pRes || !pDl || !pPost) return;

    pRes.classList.remove('active', 'done');
    pDl.classList.remove('active', 'done');
    pPost.classList.remove('active', 'done');

    if (phase === 'postprocess') {
        pRes.classList.add('done');
        pDl.classList.add('done');
        pPost.classList.add('active');
    } else if (phase === 'download') {
        pRes.classList.add('done');
        pDl.classList.add('active');
    } else {
        pRes.classList.add('active');
    }
}

async function launchDownloadJob(endpoint, body, initialMsg) {
    hideError();
    $('mainCard').classList.add('hidden');
    $('completeSection').classList.add('hidden');
    $('progressSection').classList.remove('hidden');

    $('btnDownload').disabled = true;
    const fill = $('progressBarFill');
    if (fill) {
        fill.style.width = '0%';
        fill.classList.add('indeterminate');
    }
    setDownloadPhase('resolve');
    $('progStreamBadge')?.classList.add('hidden');
    $('progPercent').textContent = '...';
    $('progSpeed').textContent = 'Connecting...';
    $('progSize').textContent = '0 B / Estimating...';
    $('progEta').textContent = 'ETA: --:--';
    $('progressStatus').textContent = initialMsg || 'Resolving stream & formats...';
    startElapsedTimer();

    try {
        const resp = await fetch(endpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        const data = await resp.json();
        if (!resp.ok || data.error) {
            stopElapsedTimer();
            showError(data.error || 'Download failed to start', data.detail || '');
            $('progressSection').classList.add('hidden');
            $('mainCard').classList.remove('hidden');
            $('btnDownload').disabled = false;
            return;
        }
        currentJobId = data.job_id;
        connectProgress(data.job_id);
        pollActiveJobs();
    } catch {
        stopElapsedTimer();
        showError('Network error while starting download');
        $('progressSection').classList.add('hidden');
        $('mainCard').classList.remove('hidden');
        $('btnDownload').disabled = false;
    }
}

function connectProgress(jobId) {
    if (eventSource) eventSource.close();
    eventSource = new EventSource(`/api/progress/${jobId}`);
    eventSource.onmessage = e => {
        try {
            handleProgressEvent(JSON.parse(e.data));
        } catch {
            // Ignore malformed heartbeat
        }
    };
    eventSource.onerror = () => {
        eventSource?.close();
        eventSource = null;
    };
}

function handleProgressEvent(data) {
    const offBanner = $('networkOfflineBanner');
    const offText = $('networkOfflineText');
    const fill = $('progressBarFill');
    const badge = $('progStreamBadge');

    switch (data.type) {
        case 'progress': {
            const phase = data.phase || 'download';
            setDownloadPhase(phase);
            const isIndet = Boolean(data.indeterminate) || (!data.total && !(data.percent > 0));
            const pct = Math.max(0, Math.min(100, Number(data.percent || 0)));

            if (fill) {
                fill.classList.toggle('indeterminate', isIndet);
                if (!isIndet) fill.style.width = `${pct}%`;
            }
            $('progPercent').textContent = isIndet ? 'LIVE' : `${pct}%`;
            $('progSpeed').textContent = data.speed_str || 'Measuring...';
            $('progSize').textContent = `${data.downloaded_str || '0 B'} / ${data.total_str || 'Estimating...'}`;
            $('progEta').textContent = data.eta > 0 ? `ETA: ${formatDuration(data.eta)}` : (data.eta_str || 'ETA: Calculating...');
            $('progressStatus').textContent = data.message || 'Downloading media stream...';

            if (badge) {
                const tagParts = [data.stream_label, data.fragment_info].filter(Boolean);
                if (tagParts.length) {
                    badge.textContent = tagParts.join(' • ');
                    badge.classList.remove('hidden');
                }
            }
            offBanner?.classList.add('hidden');
            break;
        }
        case 'status': {
            setDownloadPhase(data.phase || 'resolve');
            if (fill && data.indeterminate) fill.classList.add('indeterminate');
            if ($('progPercent') && data.indeterminate) $('progPercent').textContent = '...';
            $('progressStatus').textContent = data.message || 'Resolving...';
            if (data.downloaded_str) $('progSize').textContent = data.downloaded_str;
            if (data.message && (data.message.includes('OFFLINE') || data.message.includes('Internet connection lost'))) {
                if (offBanner) {
                    offBanner.classList.remove('hidden');
                    offText.textContent = data.message;
                }
            } else if (data.message && data.message.includes('ONLINE')) {
                offBanner?.classList.add('hidden');
                showToast('Connection restored — resuming download', 'success');
            }
            break;
        }
        case 'postprocessing':
            setDownloadPhase('postprocess');
            if (fill) fill.classList.add('indeterminate');
            $('progPercent').textContent = 'PROC';
            $('progressStatus').textContent = data.message || 'Finalizing & muxing via FFmpeg...';
            $('progSpeed').textContent = 'FFmpeg';
            $('progEta').textContent = 'Finishing...';
            if (badge) {
                badge.textContent = 'Post-Processing';
                badge.classList.remove('hidden');
            }
            break;
        case 'complete':
        case 'done':
            stopElapsedTimer();
            if (eventSource) { eventSource.close(); eventSource = null; }
            $('progressSection').classList.add('hidden');
            offBanner?.classList.add('hidden');
            $('btnDownload').disabled = false;
            pollActiveJobs();

            if (data.status === 'failed' || data.error) {
                $('mainCard').classList.remove('hidden');
                showError(data.error || data.message || 'Download failed', data.detail || '');
                showToast('Download error occurred', 'error');
            } else {
                showComplete(data);
                loadHistory();
                loadStats();
                loadSystemStatus();
                showToast(`${data.title || 'Media'} ready`, 'success');
            }
            break;
        case 'error':
            stopElapsedTimer();
            if (eventSource) { eventSource.close(); eventSource = null; }
            $('progressSection').classList.add('hidden');
            $('mainCard').classList.remove('hidden');
            $('btnDownload').disabled = false;
            offBanner?.classList.add('hidden');
            pollActiveJobs();
            showError(data.message || 'Download failed', data.detail || '');
            showToast('Download stopped', 'error');
            break;
    }
}

function showComplete(data) {
    $('completeTitle').textContent = data.title || 'Download Complete';
    const details = [];
    if (data.filesize_str) details.push(`Size: ${data.filesize_str}`);
    if (data.filename) details.push(`File: ${data.filename}`);
    if (data.filepath) details.push(`Saved in: ${data.filepath}`);
    $('completeDetail').textContent = details.join(' • ');

    lastCompletedFile = data.filepath || '';
    lastCompletedTitle = data.title || data.filename || 'Media Preview';
    const previewBtn = $('btnCompletePreview');
    if (previewBtn) {
        const ext = (lastCompletedFile.split('.').pop() || '').toLowerCase();
        const previewable = ['mp4', 'mkv', 'webm', 'mov', 'mp3', 'm4a', 'flac', 'wav', 'opus', 'ogg', 'srt'].includes(ext);
        previewBtn.classList.toggle('hidden', !previewable);
    }

    $('completeSection').classList.remove('hidden');
}

function previewCompletedFile() {
    if (lastCompletedFile) openPreviewModal(lastCompletedFile, lastCompletedTitle);
}

function resetUI() {
    $('mainCard').classList.add('hidden');
    $('progressSection').classList.add('hidden');
    $('completeSection').classList.add('hidden');
    hideError();
    $('urlInput').value = '';
    $('clipStartInput').value = '';
    $('clipEndInput').value = '';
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
    ['filterAll', 'filterMusic', 'filterVideo'].forEach(id => $(id)?.classList.remove('active'));
    if (filter === 'all') $('filterAll')?.classList.add('active');
    else if (filter === 'music') $('filterMusic')?.classList.add('active');
    else if (filter === 'video') $('filterVideo')?.classList.add('active');
}

async function executeSearch() {
    const q = $('searchInput').value.trim();
    if (!q) {
        showToast('Enter a search query', 'warning');
        return;
    }

    const grid = $('searchResultsGrid');
    const sec = $('searchResultsSection');
    const loadingSec = $('searchLoadingSection');

    sec.classList.add('hidden');
    grid.innerHTML = '';
    loadingSec.classList.remove('hidden');

    try {
        const resp = await fetch(`/api/search/online?q=${encodeURIComponent(q)}&type=${currentSearchFilter}&limit=24`);
        const data = await resp.json();
        const results = data.results || [];

        loadingSec.classList.add('hidden');
        sec.classList.remove('hidden');
        $('searchResultsCount').textContent = `${results.length} result(s) for "${q}"`;

        if (results.length === 0) {
            grid.innerHTML = `<div class="col-span-full text-center py-14 text-zinc-500 text-sm">No results found for "${escHtml(q)}".</div>`;
            return;
        }

        results.forEach(item => {
            const isCollection = item.media_type === 'album' || item.media_type === 'playlist';
            const card = document.createElement('div');
            card.className = 'studio-card p-4 flex flex-col justify-between space-y-3';

            const thumbUrl = item.thumbnail || '';
            const typeBadge = (item.media_type || 'track').toUpperCase();
            const lyricsBadge = item.has_synced_lyrics
                ? `<span class="studio-pill active text-[10px] py-0.5 px-2">Synced Lyrics</span>`
                : '';

            const safeUrl = encodeURIComponent(item.url);
            const safeTitle = escHtml(item.title).replace(/'/g, "\\'");
            const safeThumb = encodeURIComponent(thumbUrl);

            card.innerHTML = `
                <div class="flex gap-3">
                    <img class="w-14 h-14 rounded-lg object-cover border border-white/10 bg-black shrink-0" src="${thumbUrl}" alt=""/>
                    <div class="flex-1 min-w-0">
                        <div class="flex items-center gap-1.5 mb-1 flex-wrap">
                            <span class="studio-pill font-mono text-[10px] py-0.5 px-2">${typeBadge}</span>
                            ${lyricsBadge}
                        </div>
                        <h4 class="font-semibold text-sm text-white truncate" title="${escHtml(item.title)}">${escHtml(item.title)}</h4>
                        <p class="text-xs text-zinc-400 truncate">${escHtml(item.artist || item.album || '')}</p>
                    </div>
                </div>
                <div class="flex items-center justify-between text-xs text-zinc-400 font-mono border-t border-white/[0.06] pt-2">
                    <span>${item.duration_str || '--:--'}</span>
                    <span class="text-zinc-500">${item.platform || 'Direct'}</span>
                </div>
                <div class="flex gap-2">
                    ${isCollection ? `
                        <button onclick="openPlaylistExplorer('${safeUrl}', '${safeTitle}', '${safeThumb}', '${item.media_type}')" class="flex-1 btn-secondary text-xs py-2">
                            <span class="material-symbols-outlined text-sm text-emerald-400">queue_music</span>
                            <span>Explore Tracks</span>
                        </button>
                    ` : `
                        <button onclick="downloadFromSearch('${safeUrl}', 'flac')" class="flex-1 btn-primary text-xs py-2">
                            <span class="material-symbols-outlined text-sm">download</span>
                            <span>Download</span>
                        </button>
                    `}
                    <button onclick="inspectMedia('${safeUrl}')" class="btn-secondary text-xs p-2" title="Inspect Lyrics & Tags">
                        <span class="material-symbols-outlined text-sm">info</span>
                    </button>
                </div>
            `;
            grid.appendChild(card);
        });
    } catch (err) {
        loadingSec.classList.add('hidden');
        sec.classList.remove('hidden');
        grid.innerHTML = `<div class="col-span-full text-center py-10 text-rose-400 text-sm">Search error: ${escHtml(err.message)}</div>`;
    }
}

function downloadFromSearch(encodedUrl) {
    $('urlInput').value = decodeURIComponent(encodedUrl);
    switchMainTab('url');
    fetchInfo();
}

async function inspectMedia(encodedUrl) {
    const url = decodeURIComponent(encodedUrl);
    const modal = $('inspectModal');
    const content = $('inspectModalContent');

    modal.classList.remove('hidden');
    content.innerHTML = `
        <div class="py-10 flex flex-col items-center justify-center gap-3 text-zinc-400">
            <div class="w-7 h-7 rounded-full border-2 border-emerald-500/25 border-t-emerald-400 animate-spin"></div>
            <span class="text-xs font-mono">Fetching tags and LRCLIB lyrics...</span>
        </div>
    `;

    try {
        const resp = await fetch(`/api/inspect?url=${encodeURIComponent(url)}`);
        const data = await resp.json();

        if (!resp.ok || data.error) {
            content.innerHTML = `<div class="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-300 text-xs">${escHtml(data.error || 'Could not fetch metadata')}</div>`;
            return;
        }

        const syncedText = data.synced_lyrics || (data.has_synced_lyrics ? data.lyrics_preview : '');
        const plainText = data.plain_lyrics || (!data.has_synced_lyrics ? data.lyrics_preview : '');

        const syncedLyricsHtml = syncedText ? `
            <div class="space-y-1.5">
                <span class="text-[11px] font-semibold text-emerald-400 uppercase tracking-wider font-mono">Synchronized Lyrics (.lrc)</span>
                <pre class="bg-black/40 p-3.5 rounded-xl text-xs font-mono text-emerald-300 max-h-56 overflow-y-auto whitespace-pre-wrap border border-emerald-500/20">${escHtml(syncedText)}</pre>
            </div>
        ` : '';

        const plainLyricsHtml = (!syncedText && plainText) ? `
            <div class="space-y-1.5">
                <span class="text-[11px] font-semibold text-zinc-400 uppercase tracking-wider font-mono">Plain Lyrics</span>
                <pre class="bg-black/40 p-3.5 rounded-xl text-xs font-mono text-zinc-300 max-h-56 overflow-y-auto whitespace-pre-wrap border border-white/10">${escHtml(plainText)}</pre>
            </div>
        ` : '';

        content.innerHTML = `
            <div class="flex gap-4 items-start">
                <img class="w-20 h-20 rounded-xl object-cover border border-white/10 bg-black" src="${data.thumbnail || ''}" alt=""/>
                <div class="space-y-1 min-w-0 flex-1">
                    <span class="studio-pill active text-[10px] py-0.5 px-2">${escHtml(data.platform || 'Media')}</span>
                    <h3 class="text-lg font-bold text-white truncate">${escHtml(data.title)}</h3>
                    <p class="text-sm text-zinc-300">${escHtml(data.artist || 'Unknown Artist')}</p>
                    <p class="text-xs text-zinc-400 font-mono">${escHtml(data.album || '')} ${data.release_year ? '• ' + data.release_year : ''} • ${data.duration_str || '--:--'}</p>
                </div>
            </div>
            <div class="grid grid-cols-2 gap-3 text-xs font-mono pt-3 border-t border-white/[0.08]">
                <div class="studio-inner p-3">
                    <span class="text-zinc-400 block text-[10px] uppercase">ISRC</span>
                    <span class="text-zinc-200 font-semibold">${escHtml(data.isrc || 'N/A')}</span>
                </div>
                <div class="studio-inner p-3">
                    <span class="text-zinc-400 block text-[10px] uppercase">Synced Lyrics</span>
                    <span class="text-emerald-400 font-semibold">${data.has_synced_lyrics ? 'Available (LRCLIB)' : 'Not available'}</span>
                </div>
            </div>
            ${syncedLyricsHtml}
            ${plainLyricsHtml}
            <div class="pt-2 flex justify-end">
                <button onclick="downloadFromSearch('${encodeURIComponent(url)}'); closeInspectModal();" class="btn-primary text-xs py-2 px-4">
                    <span class="material-symbols-outlined text-sm">download</span>
                    <span>Load in Downloader</span>
                </button>
            </div>
        `;
    } catch (err) {
        content.innerHTML = `<div class="text-rose-400 text-xs p-4">Error loading metadata: ${escHtml(err.message)}</div>`;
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
    $('playlistModalTitle').textContent = title;
    $('playlistModalSubtitle').textContent = `Loading tracks...`;
    $('playlistModalThumb').src = thumb;
    $('playlistModalType').textContent = (type || 'PLAYLIST').toUpperCase() + ' EXPLORER';
    $('playlistModal').classList.remove('hidden');

    $('playlistTrackList').innerHTML = `
        <div class="py-10 flex flex-col items-center justify-center gap-3 text-zinc-400">
            <div class="w-7 h-7 rounded-full border-2 border-emerald-500/25 border-t-emerald-400 animate-spin"></div>
            <span class="text-xs font-mono">Fetching tracklist...</span>
        </div>
    `;

    try {
        const resp = await fetch(`/api/playlist/tracks?url=${encodeURIComponent(url)}`);
        const data = await resp.json();
        currentPlaylistTracks = data.tracks || [];
        $('playlistModalSubtitle').textContent = `${currentPlaylistTracks.length} tracks • Select items to download`;
        renderPlaylistTracklist();
    } catch (err) {
        $('playlistTrackList').innerHTML = `<div class="p-4 text-rose-400 text-center text-xs">Failed: ${escHtml(err.message)}</div>`;
    }
}

function renderPlaylistTracklist() {
    const container = $('playlistTrackList');
    container.innerHTML = '';
    if (currentPlaylistTracks.length === 0) {
        container.innerHTML = '<div class="text-center py-8 text-zinc-500 text-xs">No tracks found.</div>';
        return;
    }

    currentPlaylistTracks.forEach((t, idx) => {
        const row = document.createElement('label');
        row.className = 'studio-inner p-2.5 flex items-center justify-between gap-3 cursor-pointer hover:bg-white/[0.05]';
        row.innerHTML = `
            <div class="flex items-center gap-3 min-w-0 flex-1">
                <input type="checkbox" name="playlistTrackCheckbox" value="${idx}" checked class="rounded bg-zinc-900 border-white/20 text-emerald-500 w-4 h-4"/>
                <span class="font-mono text-xs text-zinc-500 w-6">${idx + 1}</span>
                <div class="min-w-0 flex-1">
                    <div class="text-xs font-semibold text-white truncate">${escHtml(t.title)}</div>
                    <div class="text-[11px] text-zinc-400 truncate">${escHtml(t.artist || '')}</div>
                </div>
            </div>
            <span class="text-xs font-mono text-zinc-400 shrink-0">${t.duration_str || '--:--'}</span>
        `;
        row.querySelector('input').addEventListener('change', updatePlaylistSelectionCount);
        container.appendChild(row);
    });
    updatePlaylistSelectionCount();
}

function selectAllPlaylistTracks(state) {
    document.querySelectorAll('input[name="playlistTrackCheckbox"]').forEach(cb => { cb.checked = state; });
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
        showToast('Select at least one track', 'warning');
        return;
    }

    const items = selectedIndices.map(idx => currentPlaylistTracks[idx]);
    const quality = $('playlistDownloadQuality').value;

    closePlaylistModal();
    switchMainTab('url');
    await launchDownloadJob('/api/playlist/download-selected', { items, quality }, `Downloading ${items.length} selected track(s)...`);
}

// ============================================================================
// UNKNOWN MEDIA SNIFFER & SITE RECIPES
// ============================================================================

async function pasteToUniversalInput() {
    try {
        const text = await navigator.clipboard.readText();
        if (text) {
            $('uniUrlInput').value = text.trim();
            showToast('Pasted URL from clipboard', 'success');
            sniffUniversal();
        }
    } catch {
        showToast('Press Ctrl+V to paste manually', 'warning');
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
        showToast('Enter a webpage or stream URL', 'warning');
        return;
    }

    $('uniErrorMsg').classList.add('hidden');
    $('uniResultsCard').classList.add('hidden');
    $('uniProgressSection').classList.add('hidden');
    $('uniCompleteSection').classList.add('hidden');
    $('uniScanningBox').classList.remove('hidden');
    $('uniScanningStatus').textContent = 'Launching headless browser and inspecting network traffic...';
    $('btnUniSniff').disabled = true;
    $('uniBtnIcon').textContent = 'sync';
    $('uniBtnIcon').classList.add('animate-spin');
    $('uniBtnText').textContent = 'Sniffing...';

    const steps = [
        'Checking learned API recipes...',
        'Traversing nested iframe players...',
        'Intercepting HLS/DASH master manifests...',
        'Inspecting audio tracks and subtitles...',
    ];
    let stepIdx = 0;
    const stepTimer = setInterval(() => {
        if (stepIdx < steps.length) $('uniScanningStatus').textContent = steps[stepIdx++];
    }, 2400);

    try {
        const resp = await fetch('/api/universal/sniff', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url, timeout: 25 }),
        });
        clearInterval(stepTimer);

        const data = await resp.json();
        $('uniScanningBox').classList.add('hidden');
        $('btnUniSniff').disabled = false;
        $('uniBtnIcon').textContent = 'travel_explore';
        $('uniBtnIcon').classList.remove('animate-spin');
        $('uniBtnText').textContent = 'Sniff Streams';

        if (!resp.ok || data.error) {
            $('uniErrorText').textContent = data.error || 'Failed to sniff streams.';
            $('uniErrorMsg').classList.remove('hidden');
            return;
        }
        if (!data.candidates || data.candidates.length === 0) {
            $('uniErrorText').textContent = 'No playable media streams found on this webpage.';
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
                opt.textContent = `${idx + 1}. [${c.type.toUpperCase()}] ${c.title.slice(0, 32)}`;
                sel.appendChild(opt);
            });
        } else {
            switcher.classList.add('hidden');
        }

        renderUniversalCandidate(0);
        $('uniResultsCard').classList.remove('hidden');
    } catch (err) {
        clearInterval(stepTimer);
        $('uniScanningBox').classList.add('hidden');
        $('btnUniSniff').disabled = false;
        $('uniBtnIcon').textContent = 'travel_explore';
        $('uniBtnIcon').classList.remove('animate-spin');
        $('uniBtnText').textContent = 'Sniff Streams';
        $('uniErrorText').textContent = 'Network error: ' + err.message;
        $('uniErrorMsg').classList.remove('hidden');
    }
}

function onSwitchUniversalCandidate() {
    renderUniversalCandidate(parseInt($('uniCandidateSelect').value, 10) || 0);
}

function renderUniversalCandidate(idx) {
    currentUniIndex = idx;
    const c = currentUniCandidates[idx];
    if (!c) return;

    $('uniStreamTitle').textContent = c.title || 'Discovered Media Stream';
    $('uniStreamTypeBadge').textContent = (c.type || 'HLS').toUpperCase();
    $('uniStreamDuration').textContent = `Duration: ${c.duration_str || '--:--'}`;
    $('uniStreamCandidatesCount').textContent = `Streams: ${currentUniCandidates.length}`;

    if (c.is_drm) {
        $('uniDrmBanner').classList.remove('hidden');
        $('uniDrmNotice').textContent = c.drm_notice || 'DRM Protection detected.';
        $('uniDownloadControls').classList.add('opacity-40', 'pointer-events-none');
    } else {
        $('uniDrmBanner').classList.add('hidden');
        $('uniDownloadControls').classList.remove('opacity-40', 'pointer-events-none');
    }

    const pillsContainer = $('uniQualityPills');
    pillsContainer.innerHTML = '';
    currentUniSelectedQuality = null;
    currentUniAudioOnly = false;

    const heights = c.unique_resolutions || [];
    if (heights.length > 0) {
        const bestBtn = document.createElement('button');
        bestBtn.type = 'button';
        bestBtn.className = 'uni-q-pill studio-pill active py-1.5 px-3 cursor-pointer';
        bestBtn.textContent = `Best (${heights[0]}p)`;
        bestBtn.onclick = () => selectUniversalQuality(null, bestBtn, `Best (${heights[0]}p)`);
        pillsContainer.appendChild(bestBtn);

        heights.forEach(h => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'uni-q-pill studio-pill py-1.5 px-3 cursor-pointer';
            btn.textContent = `${h}p`;
            btn.onclick = () => selectUniversalQuality(h, btn, `${h}p`);
            pillsContainer.appendChild(btn);
        });
        $('uniSelectedQualityLabel').textContent = `Best (${heights[0]}p)`;
    } else {
        const defaultBtn = document.createElement('button');
        defaultBtn.type = 'button';
        defaultBtn.className = 'uni-q-pill studio-pill active py-1.5 px-3 cursor-pointer';
        defaultBtn.textContent = 'Standard Stream';
        defaultBtn.onclick = () => selectUniversalQuality(null, defaultBtn, 'Standard Stream');
        pillsContainer.appendChild(defaultBtn);
        $('uniSelectedQualityLabel').textContent = 'Standard Stream';
    }

    const audioOnlyBtn = document.createElement('button');
    audioOnlyBtn.type = 'button';
    audioOnlyBtn.className = 'uni-q-pill studio-pill py-1.5 px-3 cursor-pointer';
    audioOnlyBtn.textContent = 'Audio Only';
    audioOnlyBtn.onclick = () => selectUniversalAudioOnly(audioOnlyBtn);
    pillsContainer.appendChild(audioOnlyBtn);

    const audioSelect = $('uniAudioSelect');
    audioSelect.innerHTML = '<option value="">Default Audio Stream</option>';
    (c.audio_options || []).forEach(at => {
        const opt = document.createElement('option');
        opt.value = at.format_id;
        opt.textContent = at.label;
        audioSelect.appendChild(opt);
    });

    const subContainer = $('uniSubtitlesList');
    subContainer.innerHTML = '';
    const subs = c.subtitles || [];
    if (subs.length > 0) {
        subs.forEach(st => {
            const label = document.createElement('label');
            label.className = 'flex items-center gap-2 text-xs text-white cursor-pointer p-1 rounded hover:bg-white/5';
            label.innerHTML = `
                <input type="checkbox" name="uniSubCheckbox" value="${escHtml(st.language)}" class="rounded bg-zinc-900 border-white/20 text-emerald-500"/>
                <span class="truncate">${escHtml(st.label)}</span>
            `;
            subContainer.appendChild(label);
        });
    } else {
        subContainer.innerHTML = '<div class="text-xs text-zinc-500 col-span-3">No subtitles detected for this stream.</div>';
    }
}

function selectUniversalQuality(height, btnEl, labelText) {
    currentUniSelectedQuality = height;
    currentUniAudioOnly = false;
    $('uniSelectedQualityLabel').textContent = labelText;
    document.querySelectorAll('.uni-q-pill').forEach(b => b.classList.remove('active'));
    btnEl.classList.add('active');
}

function selectUniversalAudioOnly(btnEl) {
    currentUniSelectedQuality = null;
    currentUniAudioOnly = true;
    $('uniSelectedQualityLabel').textContent = 'Audio Only';
    document.querySelectorAll('.uni-q-pill').forEach(b => b.classList.remove('active'));
    btnEl.classList.add('active');
}

function setAllUniversalSubs(selectAll) {
    document.querySelectorAll('input[name="uniSubCheckbox"]').forEach(cb => { cb.checked = selectAll; });
}

async function startUniversalDownload() {
    const c = currentUniCandidates[currentUniIndex];
    if (!c || c.is_drm) return;

    const selectedSubs = Array.from(document.querySelectorAll('input[name="uniSubCheckbox"]:checked')).map(cb => cb.value);
    const outputFormat = document.querySelector('input[name="uniOutputFormat"]:checked')?.value || 'mkv';
    const audioId = $('uniAudioSelect').value || null;

    $('uniResultsCard').classList.add('hidden');
    $('uniProgressSection').classList.remove('hidden');
    $('uniCompleteSection').classList.add('hidden');
    $('uniProgressStatus').textContent = 'Connecting to stream...';
    $('uniProgressBarFill').style.width = '0%';
    $('uniProgPercent').textContent = '0%';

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
                output_format: outputFormat,
            }),
        });
        const data = await resp.json();
        if (!resp.ok || data.error) {
            showToast(data.error || 'Start failed', 'error');
            $('uniProgressSection').classList.add('hidden');
            $('uniResultsCard').classList.remove('hidden');
            return;
        }
        currentUniJobId = data.job_id;
        listenToUniversalProgress(currentUniJobId);
    } catch (err) {
        showToast('Error: ' + err.message, 'error');
        $('uniProgressSection').classList.add('hidden');
        $('uniResultsCard').classList.remove('hidden');
    }
}

function listenToUniversalProgress(jobId) {
    if (currentUniEventSource) currentUniEventSource.close();
    currentUniEventSource = new EventSource(`/api/progress/${jobId}`);
    currentUniEventSource.onmessage = e => {
        try {
            const data = JSON.parse(e.data);
            if (data.type === 'progress') {
                const pct = data.percent || 0;
                $('uniProgressBarFill').style.width = `${pct}%`;
                $('uniProgPercent').textContent = `${pct.toFixed(1)}%`;
                $('uniProgSpeed').textContent = data.speed_str || '---';
                $('uniProgSize').textContent = `${data.downloaded_str || '---'} / ${data.total_str || '---'}`;
                $('uniProgEta').textContent = data.eta_str ? `ETA: ${data.eta_str}` : 'ETA: ---';
                $('uniProgressStatus').textContent = pct >= 99 ? 'Muxing via FFmpeg...' : 'Downloading stream...';
            } else if (data.type === 'done' || data.status === 'complete') {
                currentUniEventSource.close();
                $('uniProgressSection').classList.add('hidden');
                $('uniCompleteSection').classList.remove('hidden');
                $('uniCompleteTitle').textContent = 'Download Complete';
                $('uniCompleteDetail').textContent = `${data.title || 'File'} • ${data.filesize_str || ''} • ${data.filepath || ''}`;
                showToast('Stream downloaded & muxed', 'success');
                loadStats();
                loadHistory();
            } else if (data.type === 'error') {
                currentUniEventSource.close();
                $('uniProgressSection').classList.add('hidden');
                $('uniResultsCard').classList.remove('hidden');
                showToast(data.message || 'Stream download failed', 'error');
            }
        } catch {
            // Ignore
        }
    };
    currentUniEventSource.onerror = () => currentUniEventSource?.close();
}

function toggleRecipesPanel() {
    const panel = $('siteRecipesPanel');
    if (!panel) return;
    panel.classList.toggle('hidden');
    if (!panel.classList.contains('hidden')) loadSiteRecipes();
}

async function loadSiteRecipes() {
    const list = $('siteRecipesList');
    if (!list) return;
    list.innerHTML = '<div class="text-zinc-500">Loading recipes...</div>';
    try {
        const resp = await fetch('/api/recipes');
        const data = await resp.json();
        const recipes = data.recipes || [];
        if (recipes.length === 0) {
            list.innerHTML = '<div class="text-zinc-500">No cached domain recipes yet.</div>';
            return;
        }
        list.innerHTML = '';
        recipes.forEach(r => {
            const row = document.createElement('div');
            row.className = 'studio-inner p-2.5 flex items-center justify-between gap-2';
            row.innerHTML = `
                <div class="font-mono text-zinc-200">${escHtml(r.domain)} <span class="studio-pill ml-2">${escHtml(r.stream_type)}</span></div>
                <button onclick="deleteSiteRecipe('${escHtml(r.domain)}')" class="btn-danger py-1 px-2 text-[11px]">Remove</button>
            `;
            list.appendChild(row);
        });
    } catch {
        list.innerHTML = '<div class="text-rose-400">Failed to load recipes.</div>';
    }
}

async function deleteSiteRecipe(domain) {
    await fetch(`/api/recipes/${encodeURIComponent(domain)}`, { method: 'DELETE' });
    showToast(`Removed recipe for ${domain}`, 'info');
    loadSiteRecipes();
}

// ============================================================================
// WATCHLIST SYNC (CLI Option 25 Parity)
// ============================================================================

async function loadWatchlist() {
    const grid = $('watchlistGrid');
    if (!grid) return;
    grid.innerHTML = '<div class="text-xs text-zinc-500 py-4">Loading watchlist...</div>';
    try {
        const resp = await fetch('/api/watchlist');
        const data = await resp.json();
        const items = data.items || [];
        if (items.length === 0) {
            grid.innerHTML = '<div class="studio-panel p-8 text-center text-xs text-zinc-500">No playlists or channels watched yet. Add one above to track new releases.</div>';
            return;
        }
        grid.innerHTML = '';
        items.forEach(it => {
            const card = document.createElement('div');
            card.className = 'studio-card p-3.5 flex flex-wrap items-center justify-between gap-3';
            const synced = it.last_synced ? formatDate(it.last_synced) : 'Never synced';
            card.innerHTML = `
                <div class="min-w-0 flex-1">
                    <div class="flex items-center gap-2">
                        <span class="studio-pill active font-mono text-[10px]">${escHtml(it.platform || 'Playlist')}</span>
                        <span class="studio-pill font-mono text-[10px]">${escHtml(it.media_type)}</span>
                    </div>
                    <h4 class="font-semibold text-sm text-white truncate mt-1">${escHtml(it.title || it.url)}</h4>
                    <p class="text-[11px] text-zinc-400 font-mono truncate">${escHtml(it.url)} • Last synced: ${escHtml(synced)}</p>
                </div>
                <div class="flex items-center gap-2 shrink-0">
                    <button onclick="syncWatchlist(${it.id})" class="btn-secondary text-xs py-1.5 px-3">
                        <span class="material-symbols-outlined text-sm text-emerald-400">sync</span>
                        <span>Sync</span>
                    </button>
                    <button onclick="removeWatchlistItem(${it.id})" class="btn-danger py-1.5 px-2.5 text-xs">
                        <span class="material-symbols-outlined text-sm">delete</span>
                    </button>
                </div>
            `;
            grid.appendChild(card);
        });
    } catch {
        grid.innerHTML = '<div class="text-rose-400 text-xs">Failed to load watchlist.</div>';
    }
}

async function addWatchlistItem() {
    const url = $('wlUrlInput')?.value.trim();
    if (!url) {
        showToast('Enter a playlist or channel URL', 'warning');
        return;
    }
    const title = $('wlTitleInput')?.value.trim() || '';
    const mediaType = $('wlModeSelect')?.value || 'video';
    try {
        const resp = await fetch('/api/watchlist', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url, title, media_type: mediaType }),
        });
        const data = await resp.json();
        if (data.success) {
            $('wlUrlInput').value = '';
            $('wlTitleInput').value = '';
            showToast(`Added "${data.title}" to watchlist`, 'success');
            loadWatchlist();
        } else {
            showToast(data.error || 'Could not add item', 'error');
        }
    } catch {
        showToast('Failed to add watchlist item', 'error');
    }
}

async function removeWatchlistItem(id) {
    await fetch(`/api/watchlist/${id}`, { method: 'DELETE' });
    showToast('Removed from watchlist', 'info');
    loadWatchlist();
}

async function syncWatchlist(id) {
    switchMainTab('url');
    await launchDownloadJob('/api/watchlist/sync', id !== null ? { id } : {}, 'Syncing watchlist feeds...');
}

// ============================================================================
// LOCAL STUDIO TOOLS & IN-BROWSER MEDIA PLAYER (CLI Option 26 Parity)
// ============================================================================

async function loadStudioFiles() {
    const list = $('studioFilesList');
    if (!list) return;
    list.innerHTML = '<div class="text-xs text-zinc-500 py-4">Scanning media folders...</div>';
    try {
        const resp = await fetch('/api/tools/files');
        const data = await resp.json();
        studioFiles = data.files || [];
        if (studioFiles.length === 0) {
            list.innerHTML = '<div class="studio-panel p-8 text-center text-xs text-zinc-500">No local media or subtitle files found yet.</div>';
            return;
        }
        list.innerHTML = '';
        studioFiles.forEach((f, idx) => {
            const row = document.createElement('div');
            const isSelected = selectedStudioFile === f.filepath;
            row.className = `studio-card p-3 flex items-center justify-between gap-3 cursor-pointer ${isSelected ? 'border-emerald-500/60' : ''}`;
            row.onclick = () => selectStudioFile(idx);
            const icon = f.ext === 'srt' ? 'subtitles' : (['mp3', 'flac', 'm4a', 'opus', 'wav', 'ogg'].includes(f.ext) ? 'music_note' : 'movie');
            row.innerHTML = `
                <div class="flex items-center gap-3 min-w-0 flex-1">
                    <div class="w-9 h-9 rounded-lg bg-white/[0.04] border border-white/[0.08] flex items-center justify-center text-emerald-400 shrink-0">
                        <span class="material-symbols-outlined text-lg">${icon}</span>
                    </div>
                    <div class="min-w-0 flex-1">
                        <div class="text-xs font-semibold text-white truncate">${escHtml(f.name)}</div>
                        <div class="text-[11px] text-zinc-400 font-mono">${escHtml(f.category)} • .${escHtml(f.ext)} • ${escHtml(f.filesize_str)}</div>
                    </div>
                </div>
                <div class="flex items-center gap-1.5 shrink-0">
                    <button type="button" onclick="event.stopPropagation(); openPreviewModal('${escHtml(f.filepath).replace(/'/g, "\\'")}', '${escHtml(f.name).replace(/'/g, "\\'")}')" class="btn-secondary p-1.5 text-xs" title="Preview in browser">
                        <span class="material-symbols-outlined text-sm text-emerald-400">play_circle</span>
                    </button>
                    <button type="button" onclick="event.stopPropagation(); openDownloadsFolder('${escHtml(f.filepath).replace(/'/g, "\\'")}')" class="btn-secondary p-1.5 text-xs" title="Open folder">
                        <span class="material-symbols-outlined text-sm">folder_open</span>
                    </button>
                </div>
            `;
            list.appendChild(row);
        });
    } catch {
        list.innerHTML = '<div class="text-rose-400 text-xs">Error scanning local files.</div>';
    }
}

function selectStudioFile(idx) {
    const f = studioFiles[idx];
    if (!f) return;
    selectedStudioFile = f.filepath;
    $('toolSelectedFileLabel').textContent = `${f.name} (${f.filesize_str})`;
    if (f.ext === 'srt') {
        $('toolActionSelect').value = 'clean_subtitles';
        onToolActionChange();
    }
    loadStudioFiles();
}

function onToolActionChange() {
    const act = $('toolActionSelect').value;
    const fmtSel = $('toolFormatSelect');
    const clipIn = $('toolClipRange');

    clipIn.classList.toggle('hidden', act !== 'trim');
    fmtSel.classList.toggle('hidden', !['convert', 'extract_audio'].includes(act));

    if (act === 'convert') {
        fmtSel.innerHTML = '<option value="mp4">MP4</option><option value="mkv">MKV</option><option value="webm">WebM</option>';
    } else if (act === 'extract_audio') {
        fmtSel.innerHTML = '<option value="mp3">MP3 320k</option><option value="flac">FLAC</option><option value="m4a">M4A</option><option value="opus">OPUS</option>';
    }
}

async function runStudioTool() {
    if (!selectedStudioFile) {
        showToast('Select a local file from the list below first', 'warning');
        return;
    }
    const action = $('toolActionSelect').value;
    const target_format = $('toolFormatSelect').value;
    const clip_range = $('toolClipRange').value.trim();

    $('btnRunTool').disabled = true;
    const banner = $('toolResultBanner');
    banner.classList.remove('hidden');
    banner.textContent = 'Processing with FFmpeg / Subtitle AI...';

    try {
        const resp = await fetch('/api/tools/process', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ filepath: selectedStudioFile, action, target_format, clip_range }),
        });
        const data = await resp.json();
        if (resp.ok && data.success) {
            banner.textContent = `Done: ${data.filename} (${data.filesize_str}) — ${data.detail}`;
            showToast(`Processed: ${data.filename}`, 'success');
            loadStudioFiles();
        } else {
            banner.textContent = `Error: ${data.error || 'Processing failed'}`;
            showToast(data.error || 'Processing failed', 'error');
        }
    } catch (err) {
        banner.textContent = `Error: ${err.message}`;
    } finally {
        $('btnRunTool').disabled = false;
    }
}

function setupPlayerSyncListeners() {
    window.addEventListener('message', (ev) => {
        if (!ev.data) return;
        if (ev.data.type === 'vault-popout-opened') {
            closePreviewModal();
            showToast('Opened Pop-Out Player — stopped tab playback', 'info');
        }
    });
    if (PLAYER_SYNC_CH) {
        PLAYER_SYNC_CH.onmessage = (ev) => {
            const msg = ev.data || {};
            if (msg.type === 'POPOUT_CLAIMED' && !$('previewModal')?.classList.contains('hidden')) {
                closePreviewModal();
            }
        };
    }
}

async function openMusicPlayer() {
    try {
        const resp = await fetch('/api/media/queue?type=audio');
        const data = await resp.json();
        const items = data.items || [];
        if (!items.length) {
            showToast('No downloaded audio files found yet', 'info');
            return;
        }
        openPreviewModal(items[0].filepath, items[0].title);
    } catch {
        showToast('Unable to load music library', 'error');
    }
}

async function openPreviewModal(filepath, title) {
    lastPreviewPath = filepath || '';
    lastPreviewTitle = title || 'Media Preview';
    const modal = $('previewModal');
    const frame = $('previewIframe');
    $('previewModalTitle').textContent = lastPreviewTitle;
    modal.classList.remove('hidden');

    if (frame) {
        const q = new URLSearchParams({
            path: lastPreviewPath,
            title: lastPreviewTitle,
        });
        frame.src = `/player?${q.toString()}`;
    }
}

function closePreviewModal() {
    const frame = $('previewIframe');
    if (frame) {
        try {
            frame.contentWindow?.postMessage({ type: 'vault-stop-player' }, '*');
        } catch {}
        frame.src = 'about:blank';
    }
    $('previewModal')?.classList.add('hidden');
}

function popOutFromModal() {
    const frame = $('previewIframe');
    try {
        if (frame && frame.contentWindow && typeof frame.contentWindow.popOutPlayer === 'function') {
            frame.contentWindow.popOutPlayer();
            closePreviewModal();
            return;
        }
    } catch {}
    // Fallback if iframe wasn't ready
    const q = new URLSearchParams({
        popout: '1',
        path: lastPreviewPath,
        title: lastPreviewTitle,
    });
    closePreviewModal();
    window.open(`/player?${q.toString()}`, 'VaultMediaPlayerWindow', 'width=1220,height=800,resizable=yes,scrollbars=no');
}

// ============================================================================
// LIBRARY, HISTORY & STATS
// ============================================================================

async function loadHistory() {
    try {
        const resp = await fetch('/api/history?limit=60');
        const data = await resp.json();
        allHistoryItems = data.downloads || [];
        renderHistoryList(allHistoryItems);
    } catch {
        // Silent
    }
}

function renderHistoryList(items) {
    const list = $('historyList');
    if (!list) return;
    if (!items || items.length === 0) {
        list.innerHTML = '<div class="text-center py-10 text-zinc-500 text-xs">No downloads recorded yet.</div>';
        return;
    }

    list.innerHTML = '';
    items.forEach(d => {
        const item = document.createElement('div');
        item.className = 'studio-card p-3 flex items-center justify-between gap-3';

        const icon = d.media_type === 'audio' ? 'music_note' : (d.media_type === 'thumbnail' ? 'image' : (d.media_type === 'subtitles' ? 'subtitles' : 'movie'));
        const isFailed = d.status !== 'complete';
        const size = isFailed ? 'FAILED' : (d.filesize_str || '');
        const sizeClass = isFailed ? 'text-rose-400' : 'text-zinc-300';

        item.innerHTML = `
            <div class="flex items-center gap-3 min-w-0 flex-1">
                <div class="w-9 h-9 rounded-lg bg-white/[0.04] border border-white/[0.08] flex items-center justify-center text-emerald-400 shrink-0">
                    <span class="material-symbols-outlined text-lg">${icon}</span>
                </div>
                <div class="min-w-0 flex-1">
                    <h4 class="font-semibold text-xs text-white truncate" title="${escHtml(d.title)}">${escHtml(d.title || 'Unknown')}</h4>
                    <p class="text-[11px] text-zinc-400 font-mono flex items-center gap-2 mt-0.5">
                        <span class="text-emerald-400">${escHtml(d.platform || 'Direct')}</span>
                        <span>•</span>
                        <span>${formatDate(d.created_at)}</span>
                    </p>
                </div>
            </div>
            <div class="flex items-center gap-2 shrink-0">
                <span class="font-mono text-xs font-semibold ${sizeClass}">${size}</span>
                ${d.filepath && !isFailed ? `
                    <button class="btn-secondary p-1.5 text-xs" data-act="preview" title="Preview in browser">
                        <span class="material-symbols-outlined text-sm text-emerald-400">play_circle</span>
                    </button>
                ` : ''}
                ${isFailed ? `
                    <button class="btn-secondary p-1.5 text-xs" data-act="retry" title="Retry failed download">
                        <span class="material-symbols-outlined text-sm text-amber-400">refresh</span>
                    </button>
                ` : `
                    <button class="btn-secondary p-1.5 text-xs" data-act="reanalyze" title="Analyze URL again">
                        <span class="material-symbols-outlined text-sm">replay</span>
                    </button>
                `}
                ${d.filepath ? `
                    <button class="btn-secondary p-1.5 text-xs" data-act="folder" title="Open containing folder">
                        <span class="material-symbols-outlined text-sm">folder_open</span>
                    </button>
                ` : ''}
            </div>
        `;

        item.querySelector('[data-act="preview"]')?.addEventListener('click', () => openPreviewModal(d.filepath, d.title));
        item.querySelector('[data-act="folder"]')?.addEventListener('click', () => openDownloadsFolder(d.filepath));
        item.querySelector('[data-act="reanalyze"]')?.addEventListener('click', () => {
            if (d.url) { $('urlInput').value = d.url; switchMainTab('url'); fetchInfo(); }
        });
        item.querySelector('[data-act="retry"]')?.addEventListener('click', async () => {
            if (!d.url) return;
            switchMainTab('url');
            await launchDownloadJob('/api/history/retry', { url: d.url, media_type: d.media_type || 'video' }, `Retrying ${d.title || 'download'}...`);
        });

        list.appendChild(item);
    });
}

function filterHistoryList(query) {
    const q = (query || '').toLowerCase().trim();
    if (!q) { renderHistoryList(allHistoryItems); return; }
    renderHistoryList(allHistoryItems.filter(it =>
        (it.title && it.title.toLowerCase().includes(q)) ||
        (it.platform && it.platform.toLowerCase().includes(q))
    ));
}

async function confirmClearHistory() {
    if (!confirm('Clear download history from database? Files on disk will remain untouched.')) return;
    try {
        const resp = await fetch('/api/history/clear', { method: 'POST' });
        const data = await resp.json();
        if (data.success) {
            allHistoryItems = [];
            renderHistoryList([]);
            loadStats();
            showToast('Download history cleared', 'success');
        }
    } catch {
        showToast('Failed to clear history', 'error');
    }
}

async function loadStats() {
    try {
        const resp = await fetch('/api/stats');
        const data = await resp.json();
        $('statTotal').textContent = data.total_downloads || 0;
        $('statSize').textContent = data.total_size_human || '0 B';

        const platBox = $('historyPlatformStats');
        if (platBox) {
            const byPlat = data.by_platform || {};
            const entries = Object.entries(byPlat);
            platBox.innerHTML = entries.map(([p, cnt]) =>
                `<span class="studio-pill font-mono">${escHtml(p || 'Direct')}: ${cnt}</span>`
            ).join('');
        }
    } catch {
        // Silent
    }
}

// ============================================================================
// SETTINGS, COOKIES & SYSTEM TOOLS
// ============================================================================

async function openSettingsModal() {
    $('settingsModal')?.classList.remove('hidden');
    try {
        const resp = await fetch('/api/settings');
        const data = await resp.json();
        $('settingBaseDir').value = data.base_dir || '';
        $('settingOutputTemplate').value = data.output_template || '%(title)s.%(ext)s';
        $('settingCookiesFile').value = data.cookies_file || '';
        $('settingEmbedThumbnail').checked = !!data.embed_thumbnail;
        $('settingEmbedMetadata').checked = !!data.embed_metadata;
        $('settingOrganizePlatform').checked = !!data.organize_by_platform;
        $('settingOrganizePlaylist').checked = !!data.organize_by_playlist;
        $('settingDownloadArchive').checked = !!data.download_archive;
        $('settingSponsorBlock').checked = !!data.sponsorblock;
        $('settingSplitChapters').checked = !!data.split_chapters;
        $('settingCleanSubtitles').checked = !!data.clean_subtitles;
    } catch {
        // Silent
    }
    loadSystemStatus();
}

function closeSettingsModal() {
    $('settingsModal')?.classList.add('hidden');
}

async function saveSettings() {
    const body = {
        base_dir: $('settingBaseDir').value.trim(),
        output_template: $('settingOutputTemplate').value.trim() || '%(title)s.%(ext)s',
        embed_thumbnail: $('settingEmbedThumbnail').checked,
        embed_metadata: $('settingEmbedMetadata').checked,
        organize_by_platform: $('settingOrganizePlatform').checked,
        organize_by_playlist: $('settingOrganizePlaylist').checked,
        download_archive: $('settingDownloadArchive').checked,
        sponsorblock: $('settingSponsorBlock').checked,
        split_chapters: $('settingSplitChapters').checked,
        clean_subtitles: $('settingCleanSubtitles').checked,
    };

    try {
        const resp = await fetch('/api/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        if (resp.ok) {
            showToast('Preferences saved', 'success');
            closeSettingsModal();
            loadSystemStatus();
        } else {
            showToast('Failed to save settings', 'error');
        }
    } catch {
        showToast('Error saving settings', 'error');
    }
}

async function uploadCookiesFile(inputEl) {
    const file = inputEl.files && inputEl.files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append('file', file);
    try {
        const resp = await fetch('/api/settings/cookies', { method: 'POST', body: fd });
        const data = await resp.json();
        if (data.success) {
            $('settingCookiesFile').value = data.cookies_file;
            showToast('cookies.txt uploaded and active', 'success');
        } else {
            showToast(data.error || 'Upload failed', 'error');
        }
    } catch {
        showToast('Cookie upload error', 'error');
    }
}

async function clearCookiesFile() {
    const resp = await fetch('/api/settings/cookies', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ clear: true }),
    });
    const data = await resp.json();
    if (data.success) {
        $('settingCookiesFile').value = '';
        showToast('Cookies file cleared', 'info');
    }
}

async function installFfmpegFromWeb() {
    closeSettingsModal();
    switchMainTab('url');
    await launchDownloadJob('/api/system/ffmpeg/install', {}, 'Downloading latest stable FFmpeg...');
}

async function updateYtdlpFromWeb() {
    showToast('Updating yt-dlp via pip...', 'info');
    try {
        const resp = await fetch('/api/system/ytdlp/update', { method: 'POST' });
        const data = await resp.json();
        if (data.success) {
            showToast(`yt-dlp updated to ${data.version}`, 'success');
            loadSystemStatus();
        } else {
            showToast(data.error || 'yt-dlp update failed', 'error');
        }
    } catch {
        showToast('Update failed', 'error');
    }
}

async function clearTempFromWeb() {
    const resp = await fetch('/api/system/clear-temp', { method: 'POST' });
    const data = await resp.json();
    if (data.success) showToast(`Cleared ${data.removed} item(s) (${data.freed_str})`, 'success');
}

async function verifyDirsFromWeb() {
    const resp = await fetch('/api/system/verify-dirs', { method: 'POST' });
    const data = await resp.json();
    const ok = Object.values(data.directories || {}).every(Boolean);
    showToast(ok ? 'All storage directories verified' : 'Some directories could not be created', ok ? 'success' : 'warning');
}

// ============================================================================
// UTILITIES & FEEDBACK
// ============================================================================

function showFetching(show) {
    $('btnFetch').disabled = show;
    $('loadingSection')?.classList.toggle('hidden', !show);
}

function showError(msg, detail = '') {
    $('errorMsgText').textContent = msg || 'An unexpected error occurred.';
    const dWrap = $('errorDetailWrap');
    const dText = $('errorDetailText');
    if (dWrap && dText) {
        const cleanDetail = (detail || '').trim();
        if (cleanDetail && cleanDetail !== (msg || '').trim()) {
            dText.textContent = cleanDetail;
            dWrap.classList.remove('hidden');
            dWrap.open = false;
        } else {
            dText.textContent = '';
            dWrap.classList.add('hidden');
        }
    }
    $('errorMsg')?.classList.remove('hidden');
}

function hideError() {
    $('errorMsg')?.classList.add('hidden');
}

function showToast(message, type = 'success') {
    const toast = $('toast');
    const icon = $('toastIcon');
    $('toastMessage').textContent = message;
    toast.className = `toast-${type}`;

    if (type === 'success') { icon.textContent = 'check_circle'; icon.className = 'material-symbols-outlined text-lg text-emerald-400'; }
    else if (type === 'error') { icon.textContent = 'error'; icon.className = 'material-symbols-outlined text-lg text-rose-400'; }
    else if (type === 'warning') { icon.textContent = 'warning'; icon.className = 'material-symbols-outlined text-lg text-amber-400'; }
    else { icon.textContent = 'info'; icon.className = 'material-symbols-outlined text-lg text-zinc-300'; }

    toast.classList.add('show');
    setTimeout(() => toast.classList.remove('show'), 3600);
}

async function pasteFromClipboard() {
    try {
        const text = await navigator.clipboard.readText();
        if (text) {
            $('urlInput').value = text.trim();
            showToast('Pasted URL from clipboard', 'success');
            fetchInfo();
        }
    } catch {
        showToast('Press Ctrl+V to paste manually', 'warning');
    }
}

function setupPasteListener() {
    const input = $('urlInput');
    if (!input) return;
    input.addEventListener('paste', () => {
        setTimeout(() => {
            const val = input.value.trim();
            if (val && (val.startsWith('http://') || val.startsWith('https://'))) fetchInfo();
        }, 60);
    });
}

function setupKeyboardShortcuts() {
    document.addEventListener('keydown', e => {
        if (e.key === 'Escape') {
            closeInspectModal();
            closePlaylistModal();
            closePreviewModal();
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
        const diff = new Date() - d;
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
// CANCEL HANDLERS
// ============================================================================

async function cancelDownload() {
    if (!currentJobId) return;
    stopElapsedTimer();
    try { await fetch(`/api/cancel/${currentJobId}`, { method: 'POST' }); } catch {}
    if (eventSource) { eventSource.close(); eventSource = null; }
    $('progressSection').classList.add('hidden');
    $('mainCard').classList.remove('hidden');
    $('btnDownload').disabled = false;
    pollActiveJobs();
    showToast('Download cancelled', 'info');
}

async function cancelUniversalDownload() {
    if (!currentUniJobId) return;
    try { await fetch(`/api/universal/cancel/${currentUniJobId}`, { method: 'POST' }); } catch {}
    if (currentUniEventSource) { currentUniEventSource.close(); currentUniEventSource = null; }
    $('uniProgressSection').classList.add('hidden');
    $('uniResultsCard').classList.remove('hidden');
    if ($('btnUniStartDownload')) $('btnUniStartDownload').disabled = false;
    showToast('Universal download cancelled', 'info');
}
