"""
VAULT Web UI — Flask Backend
Wraps yt-dlp directly with REST API + SSE progress.
Supports ALL sites that yt-dlp supports (1800+).
"""

import os
import sys
import io
import json
import time
import uuid
import shutil
import hashlib
import subprocess
import threading
import re
from queue import Queue
from datetime import datetime
from urllib.parse import unquote

# Add parent dir so we can import local modules
PARENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PARENT_DIR)

from flask import Flask, request, jsonify, render_template, Response, send_file

# ---- Import yt-dlp directly ----
try:
    import yt_dlp
    YTDLP_OK = True
    YTDLP_VERSION = getattr(yt_dlp.version, '__version__', 'unknown')
except ImportError:
    YTDLP_OK = False
    YTDLP_VERSION = None

# ---- Import project modules ----
from config import Config
Config.init_directories()

try:
    from database import DatabaseManager
    db = DatabaseManager()
except Exception:
    db = None

from utils import (
    format_size, check_ffmpeg, format_duration, is_internet_available,
    is_network_error, wait_for_internet_connection, sanitize_filename,
    get_free_space_mb, parse_clip_range, format_timestamp_tag,
    ensure_ffmpeg_in_path, get_ffmpeg_version, get_latest_ffmpeg_release,
    get_local_ffmpeg_dir, install_ffmpeg,
)
ensure_ffmpeg_in_path()

try:
    from platforms import detect_platform, Platform
    PLATFORMS_AVAILABLE = True
except ImportError:
    PLATFORMS_AVAILABLE = False

try:
    from subtitle_ai import clean_subtitle_file, parse_srt, analyze_subtitle_quality
    SUBTITLE_AI_AVAILABLE = True
except ImportError:
    SUBTITLE_AI_AVAILABLE = False

try:
    from site_recipes import RECIPES_STORAGE_PATH
except ImportError:
    RECIPES_STORAGE_PATH = os.path.join(PARENT_DIR, 'site_recipes.json')

try:
    from spotiflac import SpotiFLACDownloader, SpotifyMetadataResolver, SpotifyTrack, SpotifyCollection, LRCLIBLyricsFetcher
    SPOTIFLAC_AVAILABLE = True
except ImportError:
    SPOTIFLAC_AVAILABLE = False
    LRCLIBLyricsFetcher = None

try:
    import mutagen
    from mutagen.id3 import ID3
    from mutagen.flac import FLAC
    from mutagen.mp4 import MP4
    MUTAGEN_AVAILABLE = True
except ImportError:
    MUTAGEN_AVAILABLE = False

try:
    from search_engine import MediaSearchEngine, SearchResultItem
    SEARCH_ENGINE_AVAILABLE = True
except ImportError:
    SEARCH_ENGINE_AVAILABLE = False

CDM_AVAILABLE = False

try:
    from universal_downloader import UniversalMediaDownloader, WebpageStreamSniffer, StreamCandidate, PLAYWRIGHT_AVAILABLE
    UNIVERSAL_AVAILABLE = True
except ImportError:
    UNIVERSAL_AVAILABLE = False
    PLAYWRIGHT_AVAILABLE = False



class _SilentLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


import contextlib

@contextlib.contextmanager
def _suppress_stderr():
    """Temporarily redirect stderr to devnull to silence yt-dlp's
    internal cookie/DPAPI error messages that bypass the logger."""
    old_stderr = sys.stderr
    try:
        sys.stderr = open(os.devnull, 'w')
        yield
    finally:
        try:
            sys.stderr.close()
        except Exception:
            pass
        sys.stderr = old_stderr


def _detect_js_runtimes():
    """Detect available JS runtimes for yt-dlp PhantomJS/Node challenges."""
    import shutil
    runtimes = []
    for name in ['phantomjs', 'node', 'nodejs', 'deno', 'bun']:
        if shutil.which(name):
            runtimes.append(name)
    return runtimes


def _apply_js_runtimes(opts):
    """Apply JS runtime paths and remote components for YouTube EJS challenges."""
    node_path = shutil.which("node") or r"C:\Program Files\nodejs\node.exe"
    if node_path and os.path.exists(node_path):
        opts['js_runtimes'] = {'node': {'path': node_path}}
    else:
        deno_path = shutil.which("deno")
        if deno_path:
            opts['js_runtimes'] = {'deno': {'path': deno_path}}
    opts.setdefault('remote_components', ['ejs:github'])


# ============================================================================
# APP INIT
# ============================================================================

app = Flask(__name__, static_folder='static', template_folder='templates')
app.config['SECRET_KEY'] = 'vault-downloader-secret'

@app.after_request
def add_cors_headers(response):
    response.headers['Access-Control-Allow-Origin'] = '*'
    response.headers['Access-Control-Allow-Methods'] = 'GET, POST, PUT, DELETE, OPTIONS'
    response.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization, X-Requested-With'
    return response

# Active download jobs
_jobs = {}
_jobs_lock = threading.Lock()


def _feature_settings_path() -> str:
    return os.path.join(Config.BASE_DIR, 'feature_settings.json')


def _get_feature_flags() -> dict:
    defaults = {
        'embed_thumbnail': Config.EMBED_THUMBNAIL,
        'embed_metadata': Config.EMBED_METADATA,
        'organize_by_platform': Config.ORGANIZE_BY_PLATFORM,
        'organize_by_playlist': Config.ORGANIZE_BY_PLAYLIST,
        'download_archive': bool(Config.DOWNLOAD_ARCHIVE),
        'sponsorblock': getattr(Config, 'SPONSORBLOCK_ENABLED', False),
        'split_chapters': getattr(Config, 'SPLIT_CHAPTERS', False),
        'clean_subtitles': getattr(Config, 'CLEAN_SUBTITLES', True),
    }
    path = _feature_settings_path()
    if os.path.isfile(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                saved = json.load(f)
            for k in defaults:
                if k in saved:
                    defaults[k] = bool(saved[k])
        except Exception:
            pass
    return defaults


def _sync_feature_flags(flags: dict) -> dict:
    current = _get_feature_flags()
    for k, v in flags.items():
        if k in current:
            current[k] = bool(v)
    Config.EMBED_THUMBNAIL = current['embed_thumbnail']
    Config.EMBED_METADATA = current['embed_metadata']
    Config.ORGANIZE_BY_PLATFORM = current['organize_by_platform']
    Config.ORGANIZE_BY_PLAYLIST = current['organize_by_playlist']
    Config.DOWNLOAD_ARCHIVE = os.path.join(Config.BASE_DIR, 'download_archive.txt') if current['download_archive'] else None
    Config.SPONSORBLOCK_ENABLED = current['sponsorblock']
    Config.SPLIT_CHAPTERS = current['split_chapters']
    Config.CLEAN_SUBTITLES = current['clean_subtitles']
    try:
        os.makedirs(Config.BASE_DIR, exist_ok=True)
        with open(_feature_settings_path(), 'w', encoding='utf-8') as f:
            json.dump(current, f, indent=2)
    except Exception:
        pass
    return current


_sync_feature_flags({})


def _is_safe_media_path(filepath: str) -> bool:
    """Restrict local media streaming/tools to paths inside Config.BASE_DIR."""
    if not filepath:
        return False
    try:
        real_target = os.path.realpath(filepath)
        allowed_roots = [
            os.path.realpath(Config.BASE_DIR),
            os.path.realpath(Config.VIDEO_DIR),
            os.path.realpath(Config.AUDIO_DIR),
            os.path.realpath(Config.MUSIC_DIR),
            os.path.realpath(Config.SUBTITLE_DIR),
            os.path.realpath(Config.THUMBNAIL_DIR),
            os.path.realpath(getattr(Config, 'UNKNOWN_DIR', os.path.join(Config.BASE_DIR, 'unknown'))),
        ]
        for root in allowed_roots:
            if os.path.commonpath([real_target, root]) == root:
                return True
    except Exception:
        pass
    return False


_ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')


def _is_cookie_reader_error(raw_err: str) -> bool:
    """Return True if an exception came from reading local browser cookies (e.g. Windows DPAPI)."""
    low = str(raw_err or '').lower()
    return (
        'dpapi' in low
        or 'failed to decrypt' in low
        or ('could not find' in low and 'cookie' in low)
        or 'cookie database' in low
    )


def _clean_error_message(raw_err: str) -> tuple:
    """Turn verbose yt-dlp/network stack strings into (friendly_message, technical_detail)."""
    cleaned = _ANSI_RE.sub('', str(raw_err or '')).strip()
    cleaned = re.sub(r'^(?:ERROR:\s*)+', '', cleaned).strip()
    technical = cleaned
    lower = cleaned.lower()

    # Strip extractor prefixes like "[youtube] id123: ..."
    concise = re.sub(r'^(?:\[[^\]]+\]\s*)?(?:[A-Za-z0-9_-]{6,15}:\s*)?', '', cleaned).strip()

    if _is_cookie_reader_error(cleaned):
        friendly = (
            'Windows blocked reading encrypted Chrome/Edge browser cookies (DPAPI). '
            'Export a Netscape cookies.txt file from your browser and upload it in Preferences & System -> Netscape cookies.txt.'
        )
    elif 'http error 403' in lower or 'forbidden' in lower:
        friendly = 'Access blocked by source (HTTP 403 Forbidden). Try updating yt-dlp in Preferences or uploading fresh cookies.txt.'
    elif 'sign in to confirm your age' in lower or 'age-restricted' in lower:
        friendly = 'This media is age-restricted. Upload a Netscape cookies.txt file in Preferences to access it.'
    elif "not a bot" in lower or 'confirm you’re not a bot' in lower or "confirm you're not a bot" in lower:
        friendly = 'Source triggered a bot verification check. Upload a Netscape cookies.txt file in Preferences or retry shortly.'
    elif 'private video' in lower:
        friendly = 'This video is private and cannot be accessed without authorized cookies.'
    elif 'video unavailable' in lower or 'has been removed' in lower or 'not available' in lower:
        friendly = 'Media is unavailable, deleted, or region-locked by the source platform.'
    elif 'ffmpeg' in lower and ('not found' in lower or 'not installed' in lower or 'postprocessing' in lower):
        friendly = 'FFmpeg is missing or could not process this stream. Click Install FFmpeg in the top bar.'
    elif 'requested format is not available' in lower or 'no video formats' in lower:
        friendly = 'Selected quality is unavailable for this URL. Try "Best" or "720p".'
    elif 'unsupported url' in lower:
        friendly = 'Direct extractor does not support this page URL. Try the Unknown Media Sniffer tab instead.'
    elif 'no audio stream downloaded' in lower:
        friendly = 'Could not locate a playable audio stream for this track across available sources.'
    elif concise:
        friendly = concise[:240]
    else:
        friendly = 'Download could not be completed. Check your connection, URL, or cookies.txt.'

    return friendly, technical


# ============================================================================
# CORE: GET INFO (supports ALL yt-dlp sites)
# ============================================================================

def get_video_info(url: str) -> dict:
    """Fetch video info using yt-dlp or SpotiFLAC. Works with ANY supported URL (1800+ sites)."""
    if url.startswith('track:'):
        parts = url[6:].split(':::')
        artist = parts[0] if len(parts) > 0 and parts[0] else 'Unknown Artist'
        title = parts[1] if len(parts) > 1 and parts[1] else 'Unknown Track'
        album = parts[2] if len(parts) > 2 else ''
        cover_url = parts[3] if len(parts) > 3 else ''
        dur = int(parts[4]) if len(parts) > 4 and parts[4].isdigit() else 0
        return {
            'title': title,
            'uploader': f"{artist} • {album}" if album else artist,
            'duration': dur,
            'duration_str': format_duration(dur) if dur else '--:--',
            'thumbnail': cover_url,
            'url': url,
            'platform': 'Spotify',
            'is_music': True,
            'is_playlist': False,
            'playlist_count': 0,
            'video_formats': [],
            'audio_formats': [
                {'label': 'FLAC (Lossless 16/24-bit Audio)', 'ext': 'flac', 'abr': 1411, 'format_id': 'flac', 'filesize_str': 'Lossless'},
                {'label': 'MP3 (320 kbps Extreme Quality)', 'ext': 'mp3', 'abr': 320, 'format_id': '320k', 'filesize_str': '320 kbps'},
            ],
            'subtitles': {'manual': [{'code': 'lrc', 'name': 'Synced Lyrics (.lrc)'}], 'auto_count': 0, 'auto_langs': []},
        }

    if SPOTIFLAC_AVAILABLE and SpotiFLACDownloader.is_spotify_url(url):
        try:
            info_dict = SpotiFLACDownloader.get_info(url)
            if info_dict:
                is_coll = info_dict.get('type') in ('album', 'playlist', 'artist')
                dur = info_dict.get('duration_s', 0) if not is_coll else 0
                dur_str = info_dict.get('duration_str', '') if not is_coll else f"{info_dict.get('total_tracks', 0)} tracks"
                return {
                    'title': info_dict.get('title') or info_dict.get('name', 'Unknown Track'),
                    'uploader': info_dict.get('artist') or info_dict.get('owner', 'Spotify'),
                    'duration': dur,
                    'duration_str': dur_str,
                    'thumbnail': info_dict.get('cover_url', ''),
                    'url': url,
                    'platform': 'Spotify',
                    'is_music': True,
                    'is_playlist': is_coll,
                    'playlist_count': info_dict.get('total_tracks', 0) if is_coll else 0,
                    'video_formats': [],
                    'audio_formats': [
                        {'label': 'FLAC (Lossless 16/24-bit Audio)', 'ext': 'flac', 'abr': 1411, 'format_id': 'flac', 'filesize_str': 'Lossless'},
                        {'label': 'MP3 (320 kbps Extreme Quality)', 'ext': 'mp3', 'abr': 320, 'format_id': '320k', 'filesize_str': '320 kbps'},
                    ],
                    'subtitles': {'manual': [{'code': 'lrc', 'name': 'Synced Lyrics (.lrc)'}], 'auto_count': 0, 'auto_langs': []},
                }
        except Exception as e:
            return {'error': f'Error resolving Spotify music info: {str(e)}'}

    if not YTDLP_OK:
        return {'error': 'yt-dlp is not installed. Run: pip install yt-dlp'}

    is_dedicated_playlist = bool(
        ('/playlist' in url.lower() or 'list=' in url.lower())
        and 'watch?v=' not in url.lower()
        and 'youtu.be/' not in url.lower()
    )

    opts = {
        'quiet': True,
        'no_warnings': True,
        'skip_download': True,
        'noplaylist': not is_dedicated_playlist,
        'socket_timeout': 15,
        'extractor_retries': 2,
        'geo_bypass': True,
        'nocheckcertificate': True,
        'ignore_no_formats_error': True,
        'logger': _SilentLogger(),
    }
    if is_dedicated_playlist:
        opts['extract_flat'] = 'in_playlist'
    if Config.COOKIES_FILE and os.path.isfile(Config.COOKIES_FILE):
        opts['cookiefile'] = Config.COOKIES_FILE
    _apply_js_runtimes(opts)

    is_yt = any(d in url.lower() for d in ['youtube.com', 'youtu.be', 'music.youtube.com'])
    info = None
    last_info_err = ''

    # Strategy 1: Direct extraction first (fast, avoids DPAPI/browser lock delays)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:
        last_info_err = str(e)

    # Strategy 2: Try alternate YouTube player clients (avoids Windows DPAPI lock altogether)
    if (not info or (is_yt and not info.get('formats'))) and is_yt:
        for client_list in [['tv', 'web_safari'], ['android_vr']]:
            try:
                ao = {**opts, 'extractor_args': {'youtube': {'player_client': client_list}}}
                with yt_dlp.YoutubeDL(ao) as ydl:
                    cand = ydl.extract_info(url, download=False)
                    if cand and cand.get('formats'):
                        info = cand
                        break
                    if cand and not info:
                        info = cand
            except Exception as e:
                if not last_info_err:
                    last_info_err = str(e)

    # Strategy 3: Try with browser cookies only if no cookies.txt is uploaded (Firefox first to avoid Chromium DPAPI)
    if (not info or (is_yt and not info.get('formats'))) and is_yt and not opts.get('cookiefile'):
        for browser in ['firefox', 'chrome', 'edge']:
            try:
                co = {**opts, 'cookiesfrombrowser': (browser,)}
                with _suppress_stderr():
                    with yt_dlp.YoutubeDL(co) as ydl:
                        cookie_info = ydl.extract_info(url, download=False)
                        if cookie_info and cookie_info.get('formats'):
                            info = cookie_info
                            break
                        if cookie_info and not info:
                            info = cookie_info
            except Exception:
                continue

    # Strategy 4: Fallback with process=False (gets basic metadata)
    if not info:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False, process=False)
        except Exception as e:
            friendly, _ = _clean_error_message(last_info_err or str(e))
            return {'error': friendly}

    if not info:
        return {'error': 'Could not extract video information. The URL may be invalid or geo-restricted.'}

    # Build structured response
    formats_raw = info.get('formats') or []

    # Video formats (deduplicate by height, pick best per height)
    video_formats = []
    height_best = {}
    for f in formats_raw:
        vc = f.get('vcodec')
        h = f.get('height')
        if not vc or vc == 'none' or not h or h <= 0:
            continue
        fmt_note = (f.get('format_note') or '').lower()
        proto = (f.get('protocol') or '').lower()
        ext = (f.get('ext') or '').lower()
        if 'storyboard' in fmt_note or proto == 'mhtml' or ext == 'mhtml':
            continue
        
        filesize = f.get('filesize') or f.get('filesize_approx') or 0
        fps = f.get('fps') or 0
        
        # Keep best (largest file) per height
        key = h
        if key not in height_best or filesize > height_best[key].get('_size', 0):
            height_best[key] = {
                'height': h,
                'fps': fps,
                'vcodec': vc.split('.')[0],
                'ext': ext,
                'filesize': filesize,
                'filesize_str': format_size(filesize) if filesize else '',
                'format_id': f.get('format_id', ''),
                '_size': filesize,
            }

    for h in sorted(height_best.keys(), reverse=True):
        entry = height_best[h]
        label_map = {4320: '8K', 2160: '4K', 1440: '2K', 1080: 'Full HD', 720: 'HD', 480: 'SD', 360: '360p', 240: '240p', 144: '144p'}
        entry['label'] = label_map.get(h, f'{h}p')
        del entry['_size']
        video_formats.append(entry)

    # Audio formats (deduplicate, show bitrate + size)
    audio_formats = []
    audio_seen = set()
    for f in formats_raw:
        ac = f.get('acodec')
        if not ac or ac == 'none':
            continue
        vc = f.get('vcodec')
        if vc and vc != 'none':
            continue

        abr = int(f.get('abr') or f.get('tbr') or 0)
        ext = (f.get('ext') or '').lower()
        channels = f.get('audio_channels') or 2
        lang = f.get('language') or 'default'
        filesize = f.get('filesize') or f.get('filesize_approx') or 0

        key = f"{lang}_{abr}_{channels}"
        if key in audio_seen:
            continue
        audio_seen.add(key)

        channel_label = '5.1 Surround' if channels >= 6 else 'Stereo' if channels >= 2 else 'Mono'
        audio_formats.append({
            'language': lang,
            'channels': channels,
            'channel_label': channel_label,
            'bitrate': abr,
            'codec': ac.split('.')[0],
            'ext': ext,
            'filesize': filesize,
            'filesize_str': format_size(filesize) if filesize else '',
            'format_id': f.get('format_id', ''),
        })

    audio_formats.sort(key=lambda t: (-t['channels'], -t['bitrate']))

    # Subtitles
    manual_subs = info.get('subtitles') or {}
    auto_subs = info.get('automatic_captions') or {}

    # Thumbnail
    thumb = info.get('thumbnail') or ''
    if not thumb:
        thumbs = info.get('thumbnails') or []
        if thumbs:
            thumb = thumbs[-1].get('url', '')

    # Detect platform from extractor
    extractor = info.get('extractor', '') or info.get('extractor_key', '') or ''

    is_pl = info.get('_type') == 'playlist' or bool(info.get('entries'))
    pl_count = len(list(info.get('entries') or [])) if is_pl else 0

    return {
        'title': info.get('title', 'Unknown'),
        'uploader': info.get('uploader') or info.get('channel') or info.get('uploader_id') or '',
        'duration': info.get('duration') or 0,
        'duration_str': f"{pl_count} items" if is_pl and pl_count else '',
        'thumbnail': thumb,
        'platform': extractor.replace(':', '').replace('Generic', 'Other'),
        'url': url,
        'is_playlist': is_pl,
        'playlist_count': pl_count,
        'view_count': info.get('view_count'),
        'upload_date': info.get('upload_date'),
        'description': (info.get('description') or '')[:300],
        'video_formats': video_formats,
        'audio_formats': audio_formats,
        'subtitles': {
            'manual': [{'code': k, 'name': k} for k in sorted(manual_subs.keys())],
            'auto_count': len(auto_subs),
            'auto_langs': list(auto_subs.keys())[:20],
        },
        'is_live': info.get('is_live', False),
    }


# ============================================================================
# CORE: DOWNLOAD (with progress callback)
# ============================================================================

def do_download(url: str, options: dict, progress_callback=None, cancel_event=None) -> dict:
    """Download media using yt-dlp (video, audio, thumbnail, subtitles, clips, playlists) or SpotiFLAC."""
    if not YTDLP_OK:
        return {'status': 'failed', 'error': 'yt-dlp not installed'}

    mode = (options.get('mode') or 'video').lower()
    quality = options.get('quality', '1080p')
    audio_format = options.get('audio_format', 'mp3')
    audio_track = (options.get('audio_track') or '').strip()
    output_template = (options.get('output_template') or '').strip() or Config.OUTPUT_TEMPLATE
    subtitle_langs = options.get('subtitles')
    clip_raw = (options.get('clip_range') or '').strip()
    clip_range = parse_clip_range(clip_raw) if clip_raw else None
    flags = _get_feature_flags()
    use_sponsorblock = bool(options.get('sponsorblock', flags['sponsorblock']))
    use_split_chapters = bool(options.get('split_chapters', flags['split_chapters']))
    use_clean_subs = bool(options.get('clean_subtitles', flags['clean_subtitles']))
    skip_existing = bool(options.get('skip_existing', flags['download_archive']))
    is_playlist_mode = bool(options.get('is_playlist', False))
    playlist_start = options.get('playlist_start')
    playlist_end = options.get('playlist_end')

    if SPOTIFLAC_AVAILABLE and (SpotiFLACDownloader.is_spotify_url(url) or url.startswith('track:')):
        if progress_callback:
            progress_callback({
                'type': 'status',
                'phase': 'resolve',
                'indeterminate': True,
                'message': 'Resolving track metadata & locating audio stream...',
            })

        target_quality = "flac" if (audio_format.lower() in ("flac", "wav") or quality.lower() == "flac") else "320k"
        downloader = SpotiFLACDownloader()
        last_sf_err = {'msg': ''}

        def _sf_progress(p):
            st = p.get('status', 'downloading')
            if st == 'error':
                last_sf_err['msg'] = p.get('message', '')
            if not progress_callback:
                return
            downloaded = p.get('downloaded', 0) or 0
            total = p.get('total', 0) or p.get('filesize', 0) or 0
            speed = p.get('speed', 0) or 0
            eta = p.get('eta', 0) or 0
            phase = p.get('phase') or ('postprocess' if st in ('transcoding', 'postprocess') else ('resolve' if st in ('searching', 'resolving') else 'download'))
            indeterminate = bool(p.get('indeterminate', False)) or (phase != 'download') or (total <= 0)

            if speed > 0:
                speed_str = f"{format_size(speed)}/s"
            elif phase == 'postprocess':
                speed_str = 'FFmpeg / Tagger'
            elif phase == 'resolve':
                speed_str = 'Searching'
            else:
                speed_str = 'Connecting...'

            if st in ('searching', 'resolving', 'paused_offline'):
                progress_callback({
                    'type': 'status',
                    'phase': phase,
                    'indeterminate': True,
                    'message': p.get('message', 'Searching stream...'),
                })
                return

            if st in ('transcoding', 'postprocess'):
                progress_callback({
                    'type': 'postprocessing',
                    'phase': 'postprocess',
                    'indeterminate': True,
                    'percent': 99,
                    'speed_str': 'FFmpeg',
                    'downloaded_str': format_size(downloaded) if downloaded else '',
                    'total_str': format_size(total) if total else '',
                    'message': p.get('message', 'Encoding & embedding artwork/lyrics...'),
                })
                return

            progress_callback({
                'type': 'progress',
                'phase': phase,
                'indeterminate': indeterminate,
                'percent': p.get('progress', 0),
                'downloaded': downloaded,
                'total': total,
                'speed': speed,
                'speed_str': speed_str,
                'eta': eta,
                'stream_label': 'Audio Stream',
                'downloaded_str': format_size(downloaded) if downloaded else '0 B',
                'total_str': format_size(total) if total else 'Estimating...',
                'message': p.get('message', 'Downloading audio stream...'),
            })

        try:
            results = downloader.download_url(url, quality=target_quality, progress_callback=_sf_progress)
            if results:
                first = results[0]
                title = first.get('title', 'Unknown')
                filepath = first.get('filepath', '')
                filesize = first.get('filesize', 0)

                if db:
                    for r in results:
                        try:
                            db.add_download(
                                url=url,
                                platform='Spotify',
                                title=r.get('title', 'Unknown'),
                                filesize=r.get('filesize', 0),
                                filepath=r.get('filepath', ''),
                                media_type='audio',
                                status='complete'
                            )
                        except Exception:
                            pass

                if progress_callback:
                    progress_callback({
                        'type': 'complete',
                        'filepath': filepath,
                        'title': title,
                        'filesize': filesize,
                        'filesize_str': format_size(filesize),
                    })
                return {
                    'status': 'complete',
                    'filepath': filepath,
                    'filesize': filesize,
                    'title': title,
                    'total_downloaded': len(results),
                }
            else:
                friendly, technical = _clean_error_message(last_sf_err['msg'] or 'No audio stream downloaded.')
                if progress_callback:
                    progress_callback({'type': 'error', 'message': friendly, 'detail': technical})
                return {'status': 'failed', 'error': friendly, 'detail': technical, 'title': 'Spotify Download'}
        except Exception as e:
            friendly, technical = _clean_error_message(str(e))
            if progress_callback:
                progress_callback({'type': 'error', 'message': friendly, 'detail': technical})
            return {'status': 'failed', 'error': friendly, 'detail': technical, 'title': 'Spotify Download'}

    platform_obj = detect_platform(url) if PLATFORMS_AVAILABLE else None
    platform_name = platform_obj.value if platform_obj else ''

    if mode == 'thumbnail':
        out_dir = Config.get_platform_dir(platform_obj, 'thumbnail') if (platform_obj and Config.ORGANIZE_BY_PLATFORM) else Config.THUMBNAIL_DIR
    elif mode == 'subtitles':
        out_dir = Config.get_platform_dir(platform_obj, 'subtitle') if (platform_obj and Config.ORGANIZE_BY_PLATFORM) else Config.SUBTITLE_DIR
    elif mode == 'audio':
        out_dir = Config.get_platform_dir(platform_obj, 'audio') if (platform_obj and Config.ORGANIZE_BY_PLATFORM) else Config.AUDIO_DIR
    else:
        out_dir = Config.get_platform_dir(platform_obj, 'video') if (platform_obj and Config.ORGANIZE_BY_PLATFORM) else Config.VIDEO_DIR
    os.makedirs(out_dir, exist_ok=True)

    stream_title_ref = {'title': 'Media'}

    def _detect_stream_label(info_dict: dict) -> str:
        if not isinstance(info_dict, dict):
            return 'Media stream'
        has_v = info_dict.get('vcodec') not in (None, 'none')
        has_a = info_dict.get('acodec') not in (None, 'none')
        if has_v and has_a:
            return 'Combined stream'
        if has_v:
            return 'Video stream'
        if has_a:
            return 'Audio stream'
        return 'Media stream'

    def _hook(d):
        if cancel_event and cancel_event.is_set():
            raise yt_dlp.utils.DownloadCancelled('Download cancelled by user')
        if not progress_callback:
            return
        st = d.get('status', '')
        info_d = d.get('info_dict') or {}
        stream_label = _detect_stream_label(info_d)
        cur_title = info_d.get('title') or stream_title_ref['title'] or 'Media'
        if st == 'downloading':
            downloaded = d.get('downloaded_bytes', 0) or 0
            total = d.get('total_bytes') or d.get('total_bytes_estimate') or 0
            speed = d.get('speed', 0) or 0
            eta = d.get('eta', 0) or 0
            pct = (downloaded / total * 100) if total > 0 else 0
            frag_idx = d.get('fragment_index')
            frag_cnt = d.get('fragment_count')
            frag_str = f"Frag {frag_idx}/{frag_cnt}" if frag_idx and frag_cnt else ''
            progress_callback({
                'type': 'progress',
                'phase': 'download',
                'indeterminate': total <= 0,
                'percent': round(pct, 1),
                'downloaded': downloaded,
                'total': total,
                'speed': speed,
                'eta': eta,
                'stream_label': stream_label,
                'fragment_info': frag_str,
                'speed_str': (format_size(speed) + '/s') if speed else 'Measuring...',
                'downloaded_str': format_size(downloaded),
                'total_str': format_size(total) if total else 'Estimating...',
                'message': f'Downloading {stream_label.lower()}: {cur_title[:52]}',
            })
        elif st == 'finished':
            downloaded = d.get('total_bytes') or d.get('downloaded_bytes') or 0
            progress_callback({
                'type': 'status',
                'phase': 'download',
                'indeterminate': True,
                'downloaded_str': format_size(downloaded) if downloaded else '',
                'message': f'{stream_label} transfer finished — checking next stage...',
            })

    def _pp_hook(d):
        if cancel_event and cancel_event.is_set():
            raise yt_dlp.utils.DownloadCancelled('Download cancelled by user')
        if not progress_callback:
            return
        if d.get('status') == 'started':
            pp = str(d.get('postprocessor') or '')
            pp_low = pp.lower()
            if 'merger' in pp_low:
                msg = 'Merging video & audio streams via FFmpeg...'
            elif 'extractaudio' in pp_low:
                msg = f'Converting audio to {audio_format.upper()} via FFmpeg...'
            elif 'thumbnail' in pp_low:
                msg = 'Embedding cover artwork...'
            elif 'metadata' in pp_low:
                msg = 'Writing metadata tags...'
            elif 'sponsorblock' in pp_low or 'modifychapters' in pp_low:
                msg = 'Removing SponsorBlock segments via FFmpeg...'
            elif 'splitchapters' in pp_low:
                msg = 'Splitting media by chapters via FFmpeg...'
            else:
                msg = f'Processing ({pp}) via FFmpeg...'
            progress_callback({
                'type': 'postprocessing',
                'phase': 'postprocess',
                'indeterminate': True,
                'filename': os.path.basename((d.get('info_dict') or {}).get('filepath') or ''),
                'message': msg,
            })

    tmpl = output_template
    if clip_range and '.%(ext)s' in tmpl:
        tag = f"[{format_timestamp_tag(clip_range[0])}-{format_timestamp_tag(clip_range[1])}]"
        tmpl = tmpl.replace('.%(ext)s', f' {tag}.%(ext)s')

    opts = {
        'outtmpl': os.path.join(out_dir, tmpl),
        'progress_hooks': [_hook],
        'postprocessor_hooks': [_pp_hook],
        'quiet': True,
        'no_warnings': True,
        'noplaylist': not is_playlist_mode,
        'retries': 20,
        'fragment_retries': 50,
        'continuedl': True,
        'socket_timeout': 15,
        'overwrites': False,
        'windowsfilenames': True,
        'geo_bypass': True,
        'nocheckcertificate': True,
        'logger': _SilentLogger(),
    }
    _apply_js_runtimes(opts)

    if Config.COOKIES_FILE and os.path.isfile(Config.COOKIES_FILE):
        opts['cookiefile'] = Config.COOKIES_FILE

    if skip_existing and not clip_range and mode in ('video', 'audio'):
        archive_path = Config.DOWNLOAD_ARCHIVE or os.path.join(Config.BASE_DIR, 'download_archive.txt')
        opts['download_archive'] = archive_path

    if is_playlist_mode:
        if playlist_start and str(playlist_start).isdigit():
            opts['playliststart'] = int(playlist_start)
        if playlist_end and str(playlist_end).isdigit():
            opts['playlistend'] = int(playlist_end)

    if clip_range:
        opts['download_ranges'] = yt_dlp.utils.download_range_func(None, [clip_range])
        opts['force_keyframes_at_cuts'] = True

    if mode == 'thumbnail':
        opts['skip_download'] = True
        opts['writethumbnail'] = True
    elif mode == 'subtitles':
        opts['skip_download'] = True
        opts['writesubtitles'] = True
        opts['writeautomaticsub'] = True
        opts['subtitleslangs'] = subtitle_langs or Config.SUBTITLE_LANGUAGES
        opts['subtitlesformat'] = 'srt'
    elif mode == 'audio':
        opts['format'] = f'{audio_track}/bestaudio/best' if audio_track else 'bestaudio/best'
        opts['postprocessors'] = [{
            'key': 'FFmpegExtractAudio',
            'preferredcodec': audio_format,
            'preferredquality': '320' if audio_format == 'mp3' else '192',
        }]
        if Config.EMBED_THUMBNAIL:
            opts['writethumbnail'] = True
            opts['postprocessors'].append({'key': 'EmbedThumbnail'})
        if Config.EMBED_METADATA:
            opts['postprocessors'].append({'key': 'FFmpegMetadata', 'add_metadata': True})
    else:
        height_map = {
            '8k': 4320, '4320p': 4320,
            '4k': 2160, '2160p': 2160,
            '2k': 1440, '1440p': 1440,
            'full hd': 1080, '1080p': 1080,
            'hd': 720, '720p': 720,
            'sd': 480, '480p': 480,
            '360p': 360, '240p': 240, '144p': 144,
            'best': 9999,
        }
        q_key = (quality or '1080p').strip().lower()
        h = height_map.get(q_key)
        if h is None:
            m_h = re.match(r'^(\d+)p?$', q_key)
            h = int(m_h.group(1)) if m_h else 1080

        audio_sel = audio_track if audio_track else 'bestaudio'
        if h >= 9999:
            opts['format'] = f'bestvideo+{audio_sel}/bestvideo+bestaudio/best'
        else:
            opts['format'] = f'bestvideo[height<={h}]+{audio_sel}/bestvideo[height<={h}]+bestaudio/best[height<={h}]/best'
        opts['merge_output_format'] = 'mp4'
        if Config.EMBED_THUMBNAIL:
            opts['writethumbnail'] = True
            opts.setdefault('postprocessors', []).append({'key': 'EmbedThumbnail'})
        if Config.EMBED_METADATA:
            opts.setdefault('postprocessors', []).append({'key': 'FFmpegMetadata', 'add_metadata': True})

    if subtitle_langs and mode in ('video', 'audio'):
        opts['writesubtitles'] = True
        opts['writeautomaticsub'] = True
        opts['subtitleslangs'] = subtitle_langs
        opts['subtitlesformat'] = 'srt'

    if mode in ('video', 'audio'):
        if use_sponsorblock:
            cats = list(getattr(Config, 'SPONSORBLOCK_CATEGORIES', ['sponsor', 'selfpromo', 'interaction']))
            opts['postprocessors'] = [
                {'key': 'SponsorBlock', 'categories': cats, 'when': 'after_filter'},
                {'key': 'ModifyChapters', 'remove_sponsor_segments': cats},
            ] + opts.get('postprocessors', [])
        if use_split_chapters:
            opts.setdefault('postprocessors', []).append({'key': 'FFmpegSplitChapters', 'force_keyframes': False})

    is_yt = any(d in url.lower() for d in ['youtube.com', 'youtu.be', 'music.youtube.com'])

    if progress_callback:
        progress_callback({
            'type': 'status',
            'phase': 'resolve',
            'indeterminate': True,
            'message': 'Resolving stream metadata & formats...',
        })

    title = 'Unknown'
    strategies = [{'label': 'Direct stream', 'cookies': None, 'extractor_args': None}]
    if is_yt:
        strategies.append({'label': 'TV / Safari player fallback', 'cookies': None, 'extractor_args': {'youtube': {'player_client': ['tv', 'web_safari']}}})
        strategies.append({'label': 'Android VR player fallback', 'cookies': None, 'extractor_args': {'youtube': {'player_client': ['android_vr']}}})
        if not opts.get('cookiefile'):
            # Try Firefox first (no Windows DPAPI lock), then Chromium browsers silently
            strategies.extend([
                {'label': 'Firefox cookies', 'cookies': ('firefox',), 'extractor_args': None},
                {'label': 'Chrome cookies', 'cookies': ('chrome',), 'extractor_args': None},
                {'label': 'Edge cookies', 'cookies': ('edge',), 'extractor_args': None},
            ])

    downloaded_ok = False
    primary_error = ''
    started_ts = time.time()

    def _record_error(err_msg: str):
        nonlocal primary_error
        if not _is_cookie_reader_error(err_msg) or not primary_error:
            primary_error = err_msg

    for s_idx, strat in enumerate(strategies):
        if cancel_event and cancel_event.is_set():
            return {'status': 'failed', 'error': 'Download cancelled by user', 'title': title, 'cancelled': True}
        cookies = strat['cookies']
        dl_opts = {**opts}
        if strat.get('extractor_args'):
            dl_opts['extractor_args'] = strat['extractor_args']
        if cookies:
            dl_opts['cookiesfrombrowser'] = cookies
        if s_idx > 0 and progress_callback:
            progress_callback({
                'type': 'status',
                'phase': 'resolve',
                'indeterminate': True,
                'message': f"Retrying with {strat['label']} ({s_idx + 1}/{len(strategies)})...",
            })
        try:
            _cm = _suppress_stderr() if cookies else contextlib.nullcontext()
            with _cm:
                probe_opts = {**dl_opts}
                probe_opts.pop('download_archive', None)
                with yt_dlp.YoutubeDL(probe_opts) as ydl:
                    info = ydl.extract_info(url, download=False, process=not is_playlist_mode)
                    if info:
                        title = info.get('title', 'Unknown')
                        stream_title_ref['title'] = title
                    if progress_callback:
                        progress_callback({
                            'type': 'status',
                            'phase': 'download',
                            'indeterminate': True,
                            'message': f'Starting transfer: {title[:55]}',
                        })
                    dl_opts['progress_hooks'] = [_hook]
                    dl_opts['postprocessor_hooks'] = [_pp_hook]

                with yt_dlp.YoutubeDL(dl_opts) as ydl:
                    ydl.download([url])
                    downloaded_ok = True
                    break
        except Exception as e:
            raw_e = str(e)
            _record_error(raw_e)
            if isinstance(e, yt_dlp.utils.DownloadCancelled) or (cancel_event and cancel_event.is_set()):
                return {'status': 'failed', 'error': 'Download cancelled by user', 'title': title, 'cancelled': True}
            if _is_cookie_reader_error(raw_e):
                # Do not stall or clobber primary_error when Windows DPAPI blocks reading browser SQLite
                continue
            if is_network_error(e) or not is_internet_available():
                if progress_callback:
                    progress_callback({'type': 'status', 'phase': 'download', 'indeterminate': True, 'message': 'Internet connection lost! Download paused... Waiting to reconnect.'})
                resumed = wait_for_internet_connection(
                    stop_event=cancel_event,
                    status_callback=lambda msg: progress_callback({'type': 'status', 'phase': 'download', 'indeterminate': True, 'message': msg}) if progress_callback else None,
                )
                if not resumed:
                    return {'status': 'failed', 'error': 'Download cancelled by user', 'title': title, 'cancelled': True}
                try:
                    with yt_dlp.YoutubeDL(dl_opts) as ydl:
                        ydl.download([url])
                        downloaded_ok = True
                        break
                except Exception as e_net:
                    _record_error(str(e_net))
                    if isinstance(e_net, yt_dlp.utils.DownloadCancelled) or (cancel_event and cancel_event.is_set()):
                        return {'status': 'failed', 'error': 'Download cancelled by user', 'title': title, 'cancelled': True}
                    if is_network_error(e_net) or not is_internet_available():
                        continue
            err_str = raw_e.lower()
            if 'requested format' in err_str or 'no video' in err_str:
                dl_opts['format'] = 'bestvideo+bestaudio/best' if mode != 'audio' else 'bestaudio/best'
                try:
                    if progress_callback:
                        progress_callback({'type': 'status', 'phase': 'resolve', 'indeterminate': True, 'message': 'Exact format unavailable — retrying best compatible stream...'})
                    with yt_dlp.YoutubeDL(dl_opts) as ydl:
                        ydl.download([url])
                        downloaded_ok = True
                        break
                except Exception as e_fmt:
                    _record_error(str(e_fmt))
                    continue
            continue

    if not downloaded_ok:
        friendly, technical = _clean_error_message(primary_error)
        if progress_callback:
            progress_callback({'type': 'error', 'message': friendly, 'detail': technical})
        if db:
            try:
                db.add_download(url=url, platform=platform_name, title=title, media_type=mode, status='failed')
            except Exception:
                pass
        return {'status': 'failed', 'error': friendly, 'detail': technical, 'title': title}

    # Clean downloaded .srt files via Subtitle AI if requested
    if SUBTITLE_AI_AVAILABLE and use_clean_subs and (mode == 'subtitles' or subtitle_langs):
        try:
            for fn in os.listdir(out_dir):
                if fn.lower().endswith('.srt'):
                    fp_sub = os.path.join(out_dir, fn)
                    if os.path.getmtime(fp_sub) >= started_ts - 5:
                        clean_subtitle_file(fp_sub, fp_sub)
        except Exception:
            pass

    if mode == 'thumbnail':
        exts = ('.jpg', '.jpeg', '.png', '.webp')
    elif mode == 'subtitles':
        exts = ('.srt', '.vtt', '.ass')
    elif mode == 'audio':
        exts = ('.mp3', '.m4a', '.opus', '.flac', '.ogg', '.wav')
    else:
        exts = ('.mp4', '.mkv', '.webm', '.avi', '.mov')

    filepath = None
    try:
        for f in sorted(os.listdir(out_dir), key=lambda x: os.path.getmtime(os.path.join(out_dir, x)), reverse=True):
            if f.lower().endswith(exts):
                fp = os.path.join(out_dir, f)
                if time.time() - os.path.getmtime(fp) < 300:
                    filepath = fp
                    break
    except Exception:
        pass

    filesize = os.path.getsize(filepath) if filepath and os.path.exists(filepath) else 0

    if db and filepath:
        try:
            db.add_download(
                url=url, platform=platform_name, title=title,
                filesize=filesize, filepath=filepath,
                media_type=mode, status='complete'
            )
        except Exception:
            pass

    result = {
        'status': 'complete',
        'filepath': filepath or out_dir,
        'filename': os.path.basename(filepath) if filepath else '',
        'filesize': filesize,
        'filesize_str': format_size(filesize),
        'title': title,
    }

    if progress_callback:
        progress_callback({'type': 'complete', **result})

    return result


# ============================================================================
# ROUTES
# ============================================================================

@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/info')
def api_info():
    url = request.args.get('url', '').strip()
    if not url:
        return jsonify({'error': 'No URL provided'}), 400
    result = get_video_info(url)
    if 'error' in result:
        return jsonify(result), 404
    return jsonify(result)


@app.route('/api/download', methods=['POST'])
def api_download():
    data = request.get_json(force=True, silent=True) or {}
    url = data.get('url', '').strip()
    if not url:
        return jsonify({'error': 'No URL'}), 400

    job_id = str(uuid.uuid4())[:8]
    q = Queue()
    cancel_event = threading.Event()

    options = {
        'mode': data.get('mode', 'video'),
        'quality': data.get('quality', '1080p'),
        'audio_format': data.get('audio_format', 'mp3'),
        'audio_track': data.get('audio_track', ''),
        'output_template': data.get('output_template', ''),
        'subtitles': data.get('subtitles'),
        'clip_range': data.get('clip_range', ''),
        'sponsorblock': data.get('sponsorblock'),
        'split_chapters': data.get('split_chapters'),
        'clean_subtitles': data.get('clean_subtitles'),
        'is_playlist': bool(data.get('is_playlist', False)),
        'playlist_start': data.get('playlist_start'),
        'playlist_end': data.get('playlist_end'),
        'skip_existing': data.get('skip_existing'),
        'custom_args': data.get('custom_args', ''),
    }
    # Drop None keys so do_download uses global feature flag defaults
    options = {k: v for k, v in options.items() if v is not None}

    def _worker():
        try:
            result = do_download(url, options, progress_callback=lambda e: q.put(e), cancel_event=cancel_event)
            if not cancel_event.is_set():
                q.put({'type': 'done', **result})
        except Exception as e:
            if not cancel_event.is_set():
                friendly, technical = _clean_error_message(str(e))
                q.put({'type': 'error', 'message': friendly, 'detail': technical})

    t = threading.Thread(target=_worker, daemon=True)
    with _jobs_lock:
        _jobs[job_id] = {'queue': q, 'thread': t, 'url': url, 'mode': options.get('mode', 'video'), 'started': time.time(), 'cancel_event': cancel_event}
    t.start()
    return jsonify({'job_id': job_id})


@app.route('/api/batch/download', methods=['POST'])
def api_batch_download():
    data = request.get_json(force=True, silent=True) or {}
    urls = [u.strip() for u in (data.get('urls') or []) if u and u.strip()]
    if not urls:
        return jsonify({'error': 'At least one URL is required'}), 400

    job_id = str(uuid.uuid4())[:8]
    q = Queue()
    cancel_event = threading.Event()
    base_opts = {
        'mode': data.get('mode', 'video'),
        'quality': data.get('quality', '1080p'),
        'audio_format': data.get('audio_format', 'mp3'),
        'subtitles': data.get('subtitles'),
    }

    def _worker():
        total = len(urls)
        ok_count = 0
        last_fp = Config.BASE_DIR
        try:
            for idx, item_url in enumerate(urls, 1):
                if cancel_event.is_set():
                    return

                def _batch_cb(evt, i=idx, tot=total):
                    et = evt.get('type')
                    if et in ('complete', 'done', 'error'):
                        return
                    out = dict(evt)
                    prefix = f"[{i}/{tot}] "
                    if out.get('message'):
                        out['message'] = prefix + out['message']
                    out['stream_label'] = out.get('stream_label') or f"Queue {i}/{tot}"
                    q.put(out)

                q.put({'type': 'status', 'phase': 'resolve', 'indeterminate': True, 'message': f'[{idx}/{total}] Resolving {item_url[:55]}...'})
                res = do_download(item_url, base_opts, progress_callback=_batch_cb, cancel_event=cancel_event)
                if res.get('status') == 'complete':
                    ok_count += 1
                    last_fp = res.get('filepath') or last_fp
            if cancel_event.is_set():
                return
            summary = {
                'status': 'complete',
                'title': f'Batch complete ({ok_count}/{total} succeeded)',
                'filepath': last_fp,
                'filesize': 0,
                'filesize_str': f'{ok_count}/{total} files',
            }
            q.put({'type': 'complete', **summary})
            q.put({'type': 'done', **summary})
        except Exception as e:
            if not cancel_event.is_set():
                friendly, technical = _clean_error_message(str(e))
                q.put({'type': 'error', 'message': friendly, 'detail': technical})

    t = threading.Thread(target=_worker, daemon=True)
    with _jobs_lock:
        _jobs[job_id] = {'queue': q, 'thread': t, 'url': f'batch:{len(urls)}', 'mode': 'batch', 'started': time.time(), 'cancel_event': cancel_event}
    t.start()
    return jsonify({'job_id': job_id})


@app.route('/api/jobs')
def api_jobs():
    with _jobs_lock:
        items = [{
            'job_id': jid,
            'url': info.get('url', ''),
            'mode': info.get('mode', 'download'),
            'started': info.get('started', 0),
            'cancelled': bool(info.get('cancelled', False)),
        } for jid, info in _jobs.items()]
    return jsonify({'jobs': items})


@app.route('/api/progress/<job_id>')
def api_progress(job_id):
    with _jobs_lock:
        job = _jobs.get(job_id)
    if not job:
        return jsonify({'error': 'Job not found'}), 404

    def generate():
        q = job['queue']
        while True:
            try:
                event = q.get(timeout=30)
                yield f"data: {json.dumps(event)}\n\n"
                if event.get('type') in ('done', 'error', 'complete'):
                    with _jobs_lock:
                        _jobs.pop(job_id, None)
                    break
            except Exception:
                yield f"data: {json.dumps({'type': 'heartbeat'})}\n\n"

    return Response(generate(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@app.route('/api/cancel/<job_id>', methods=['POST'])
@app.route('/api/universal/cancel/<job_id>', methods=['POST'])
def api_cancel(job_id):
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            return jsonify({'error': 'Job not found or already completed'}), 404
        job['cancelled'] = True
        ce = job.get('cancel_event')
        if ce:
            ce.set()
        q = job.get('queue')
        if q:
            q.put({'type': 'error', 'message': 'Download cancelled by user', 'cancelled': True})
    return jsonify({'success': True, 'message': 'Download cancelled'})


@app.route('/api/history')
def api_history():
    limit = request.args.get('limit', 50, type=int)
    if not db:
        return jsonify({'downloads': []})
    try:
        downloads = db.get_downloads(limit=limit)
        return jsonify({'downloads': [{
            'title': getattr(d, 'title', 'Unknown'),
            'platform': getattr(d, 'platform', ''),
            'url': getattr(d, 'url', ''),
            'filepath': getattr(d, 'filepath', ''),
            'filesize': getattr(d, 'filesize', 0) or 0,
            'filesize_str': format_size(getattr(d, 'filesize', 0) or 0),
            'status': getattr(d, 'status', 'unknown'),
            'media_type': getattr(d, 'media_type', 'video'),
            'created_at': str(getattr(d, 'download_date', '')),
        } for d in downloads]})
    except Exception:
        return jsonify({'downloads': []})


@app.route('/api/stats')
def api_stats():
    if not db:
        return jsonify({'total_downloads': 0, 'total_size_human': '0 B', 'failed_downloads': 0, 'by_platform': {}})
    try:
        return jsonify(db.get_statistics())
    except Exception:
        return jsonify({'total_downloads': 0, 'total_size_human': '0 B', 'failed_downloads': 0, 'by_platform': {}})


@app.route('/api/settings', methods=['GET'])
def api_get_settings():
    flags = _get_feature_flags()
    return jsonify({
        'base_dir': Config.BASE_DIR,
        'output_template': Config.OUTPUT_TEMPLATE,
        'cookies_file': getattr(Config, 'COOKIES_FILE', ''),
        'embed_thumbnail': flags['embed_thumbnail'],
        'embed_metadata': flags['embed_metadata'],
        'organize_by_platform': flags['organize_by_platform'],
        'organize_by_playlist': flags['organize_by_playlist'],
        'download_archive': flags['download_archive'],
        'sponsorblock': flags['sponsorblock'],
        'split_chapters': flags['split_chapters'],
        'clean_subtitles': flags['clean_subtitles'],
        'video_dir': Config.VIDEO_DIR,
        'audio_dir': Config.AUDIO_DIR,
        'music_dir': Config.MUSIC_DIR,
        'yt_dlp_version': YTDLP_VERSION,
        'ffmpeg_available': check_ffmpeg(),
        'ffmpeg_version': get_ffmpeg_version() or '',
        'ffmpeg_dir': get_local_ffmpeg_dir(),
    })


@app.route('/api/settings', methods=['POST'])
def api_set_settings():
    global db
    data = request.get_json(force=True, silent=True) or {}
    if 'output_template' in data and data['output_template']:
        Config.OUTPUT_TEMPLATE = data['output_template'].strip()
    if 'cookies_file' in data:
        cf = (data['cookies_file'] or '').strip()
        if not cf:
            Config.COOKIES_FILE = ''
        elif os.path.isfile(cf):
            Config.COOKIES_FILE = os.path.abspath(cf)
    if 'base_dir' in data and data['base_dir']:
        new_base = data['base_dir'].strip()
        if os.path.isdir(new_base) or os.path.isdir(os.path.dirname(os.path.abspath(new_base))):
            if Config.set_base_dir(new_base):
                try:
                    db = DatabaseManager(Config.DATABASE_PATH)
                except Exception:
                    pass

    flag_keys = (
        'embed_thumbnail', 'embed_metadata', 'organize_by_platform',
        'organize_by_playlist', 'download_archive', 'sponsorblock',
        'split_chapters', 'clean_subtitles',
    )
    flag_updates = {k: data[k] for k in flag_keys if k in data}
    _sync_feature_flags(flag_updates)

    try:
        Config.save_settings()
    except Exception:
        pass
    return jsonify({'status': 'ok', 'base_dir': Config.BASE_DIR, 'cookies_file': Config.COOKIES_FILE})


@app.route('/api/settings/cookies', methods=['POST'])
def api_upload_cookies():
    os.makedirs(Config.COOKIE_DIR, exist_ok=True)
    target = os.path.join(Config.COOKIE_DIR, 'cookies.txt')
    if 'file' in request.files:
        f = request.files['file']
        content = f.read().decode('utf-8', errors='replace')
    else:
        data = request.get_json(force=True, silent=True) or {}
        if data.get('clear'):
            Config.COOKIES_FILE = ''
            Config.save_settings()
            return jsonify({'success': True, 'cookies_file': ''})
        content = data.get('content', '')

    if not content.strip():
        return jsonify({'success': False, 'error': 'Empty cookie content'}), 400
    with open(target, 'w', encoding='utf-8') as out:
        out.write(content)
    Config.COOKIES_FILE = target
    Config.save_settings()
    return jsonify({'success': True, 'cookies_file': target})


@app.route('/api/open-folder', methods=['GET', 'POST'])
def api_open_folder():
    path = request.args.get('path')
    if not path and request.is_json:
        path = (request.get_json(silent=True) or {}).get('path')
    target_dir = path or Config.BASE_DIR
    if os.path.isfile(target_dir):
        target_dir = os.path.dirname(target_dir)
    if not os.path.exists(target_dir):
        try:
            os.makedirs(target_dir, exist_ok=True)
        except Exception:
            pass
    try:
        if sys.platform == 'win32':
            os.startfile(target_dir)
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', target_dir])
        else:
            subprocess.Popen(['xdg-open', target_dir])
        return jsonify({'success': True, 'path': target_dir})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e), 'path': target_dir}), 500


@app.route('/api/history/clear', methods=['POST'])
def api_clear_history():
    if not db:
        return jsonify({'success': False, 'error': 'Database not available'}), 500
    try:
        with db._lock:
            with db._cursor() as c:
                c.execute("DELETE FROM downloads")
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/history/retry', methods=['POST'])
def api_retry_history():
    data = request.get_json(force=True, silent=True) or {}
    url = (data.get('url') or '').strip()
    if not url:
        return jsonify({'error': 'URL required'}), 400
    mode = data.get('media_type', 'video')
    job_id = str(uuid.uuid4())[:8]
    q = Queue()
    cancel_event = threading.Event()

    def _worker():
        try:
            res = do_download(url, {'mode': mode}, progress_callback=lambda e: q.put(e), cancel_event=cancel_event)
            if not cancel_event.is_set():
                q.put({'type': 'done', **res})
        except Exception as e:
            if not cancel_event.is_set():
                q.put({'type': 'error', 'message': str(e)[:200]})

    t = threading.Thread(target=_worker, daemon=True)
    with _jobs_lock:
        _jobs[job_id] = {'queue': q, 'thread': t, 'url': url, 'mode': mode, 'started': time.time(), 'cancel_event': cancel_event}
    t.start()
    return jsonify({'job_id': job_id})


@app.route('/api/system-status', methods=['GET'])
def api_system_status():
    free_mb = get_free_space_mb(Config.BASE_DIR)
    ff_ok = check_ffmpeg()
    return jsonify({
        'yt_dlp_version': YTDLP_VERSION,
        'ffmpeg_available': ff_ok,
        'ffmpeg_version': get_ffmpeg_version() if ff_ok else '',
        'ffmpeg_dir': get_local_ffmpeg_dir(),
        'playwright_available': PLAYWRIGHT_AVAILABLE,
        'universal_available': UNIVERSAL_AVAILABLE,
        'search_available': SEARCH_ENGINE_AVAILABLE,
        'spotiflac_available': SPOTIFLAC_AVAILABLE,
        'subtitle_ai_available': SUBTITLE_AI_AVAILABLE,
        'base_dir': Config.BASE_DIR,
        'video_dir': Config.VIDEO_DIR,
        'audio_dir': Config.AUDIO_DIR,
        'music_dir': Config.MUSIC_DIR,
        'unknown_dir': getattr(Config, 'UNKNOWN_DIR', os.path.join(Config.BASE_DIR, 'unknown')),
        'free_space_mb': free_mb,
        'free_space_str': format_size(free_mb * 1024 * 1024) if free_mb else 'Available',
    })


# ============================================================================
# WATCHLIST, LOCAL STUDIO TOOLS, MEDIA PREVIEW, RECIPES & SYSTEM ACTIONS
# ============================================================================

@app.route('/api/watchlist', methods=['GET'])
def api_get_watchlist():
    if not db:
        return jsonify({'items': []})
    return jsonify({'items': db.get_watchlist()})


@app.route('/api/watchlist', methods=['POST'])
def api_add_watchlist():
    if not db:
        return jsonify({'error': 'Database unavailable'}), 500
    data = request.get_json(force=True, silent=True) or {}
    url = (data.get('url') or '').strip()
    if not url:
        return jsonify({'error': 'Playlist or channel URL is required'}), 400
    title = (data.get('title') or '').strip()
    platform_name = detect_platform(url).value if PLATFORMS_AVAILABLE else ''
    if not title:
        try:
            info = get_video_info(url)
            title = info.get('title') or url[:50]
        except Exception:
            title = url[:50]
    wid = db.add_watchlist(
        url=url,
        title=title,
        platform=platform_name,
        media_type=data.get('media_type', 'video'),
        quality=data.get('quality', '1080p'),
        audio_format=data.get('audio_format', 'mp3'),
    )
    return jsonify({'success': True, 'id': wid, 'title': title})


@app.route('/api/watchlist/<int:watch_id>', methods=['DELETE'])
def api_delete_watchlist(watch_id):
    if not db:
        return jsonify({'error': 'Database unavailable'}), 500
    ok = db.remove_watchlist(watch_id)
    return jsonify({'success': ok})


@app.route('/api/watchlist/sync', methods=['POST'])
def api_sync_watchlist():
    if not db:
        return jsonify({'error': 'Database unavailable'}), 500
    data = request.get_json(force=True, silent=True) or {}
    watch_id = data.get('id')
    items = db.get_watchlist()
    if watch_id is not None:
        items = [it for it in items if it['id'] == int(watch_id)]
    if not items:
        return jsonify({'error': 'No watchlist entries to sync'}), 400

    job_id = str(uuid.uuid4())[:8]
    q = Queue()
    cancel_event = threading.Event()

    def _worker():
        total = len(items)
        synced_ok = 0
        try:
            for idx, it in enumerate(items, 1):
                if cancel_event.is_set():
                    return
                lbl = it.get('title') or it['url'][:40]
                def _wl_cb(evt, i=idx, tot=total):
                    et = evt.get('type')
                    if et in ('complete', 'done', 'error'):
                        return
                    out = dict(evt)
                    prefix = f"Sync [{i}/{tot}] "
                    if out.get('message'):
                        out['message'] = prefix + out['message']
                    q.put(out)

                q.put({'type': 'status', 'phase': 'resolve', 'indeterminate': True, 'message': f'Syncing [{idx}/{total}]: {lbl}'})
                res = do_download(
                    it['url'],
                    {
                        'mode': it.get('media_type', 'video'),
                        'quality': it.get('quality', '1080p'),
                        'audio_format': it.get('audio_format', 'mp3'),
                        'is_playlist': True,
                        'skip_existing': True,
                    },
                    progress_callback=_wl_cb,
                    cancel_event=cancel_event,
                )
                if res.get('status') == 'complete':
                    synced_ok += 1
                    db.update_watchlist_sync(it['id'])
            if cancel_event.is_set():
                return
            summary = {
                'status': 'complete',
                'title': f'Watchlist synced ({synced_ok}/{total})',
                'filepath': Config.BASE_DIR,
                'filesize': 0,
                'filesize_str': f'{synced_ok}/{total} synced',
            }
            q.put({'type': 'complete', **summary})
            q.put({'type': 'done', **summary})
        except Exception as e:
            if not cancel_event.is_set():
                q.put({'type': 'error', 'message': str(e)[:200]})

    t = threading.Thread(target=_worker, daemon=True)
    with _jobs_lock:
        _jobs[job_id] = {'queue': q, 'thread': t, 'url': 'watchlist-sync', 'mode': 'watchlist', 'started': time.time(), 'cancel_event': cancel_event}
    t.start()
    return jsonify({'job_id': job_id})


@app.route('/api/tools/files', methods=['GET'])
def api_tools_files():
    exts = ('.mp4', '.mkv', '.webm', '.avi', '.mov', '.mp3', '.m4a', '.flac', '.wav', '.opus', '.ogg', '.srt')
    roots = [
        ('video', Config.VIDEO_DIR),
        ('audio', Config.AUDIO_DIR),
        ('music', Config.MUSIC_DIR),
        ('sniffer', getattr(Config, 'UNKNOWN_DIR', os.path.join(Config.BASE_DIR, 'unknown'))),
        ('subtitle', Config.SUBTITLE_DIR),
    ]
    seen = set()
    files = []
    for cat, root_dir in roots:
        if not root_dir or not os.path.isdir(root_dir):
            continue
        for cur, _, names in os.walk(root_dir):
            for fn in names:
                if not fn.lower().endswith(exts):
                    continue
                fp = os.path.join(cur, fn)
                norm = os.path.normcase(os.path.abspath(fp))
                if norm in seen:
                    continue
                seen.add(norm)
                try:
                    st = os.stat(fp)
                    files.append({
                        'name': fn,
                        'filepath': fp,
                        'category': cat,
                        'ext': os.path.splitext(fn)[1].lower().lstrip('.'),
                        'filesize': st.st_size,
                        'filesize_str': format_size(st.st_size),
                        'mtime': st.st_mtime,
                    })
                except Exception:
                    pass
    files.sort(key=lambda x: x['mtime'], reverse=True)
    return jsonify({'files': files[:60]})


@app.route('/player')
def player_view():
    """Customized detailed iframe & pop-out media player."""
    return render_template('player.html')


_lyrics_cache = {}
_VIDEO_EXTS = ('.mp4', '.mkv', '.webm', '.avi', '.mov')
_AUDIO_EXTS = ('.mp3', '.m4a', '.flac', '.wav', '.opus', '.ogg')
_IMAGE_EXTS = ('.jpg', '.jpeg', '.png', '.webp')


def _extract_media_artwork_bytes(fp: str):
    """Return (bytes, mime_type) or (None, None) for embedded cover art, sidecar image, or cached video frame."""
    ext = os.path.splitext(fp)[1].lower()
    folder = os.path.dirname(fp)
    stem = os.path.splitext(os.path.basename(fp))[0]

    # 1. Embedded tags via mutagen
    if MUTAGEN_AVAILABLE:
        try:
            if ext == '.mp3':
                id3 = ID3(fp)
                for key in id3.keys():
                    if key.startswith('APIC:'):
                        apic = id3[key]
                        if apic.data:
                            return bytes(apic.data), (apic.mime or 'image/jpeg')
            elif ext == '.flac':
                fl = FLAC(fp)
                if fl.pictures:
                    pic = fl.pictures[0]
                    if pic.data:
                        return bytes(pic.data), (pic.mime or 'image/jpeg')
            elif ext in ('.m4a', '.mp4'):
                mp = MP4(fp)
                covr = mp.tags.get('covr') if mp.tags else None
                if covr:
                    pic = covr[0]
                    mime = 'image/png' if getattr(pic, 'imageformat', None) == 14 else 'image/jpeg'
                    return bytes(pic), mime
            else:
                mf = mutagen.File(fp)
                if mf and getattr(mf, 'pictures', None):
                    pic = mf.pictures[0]
                    return bytes(pic.data), (pic.mime or 'image/jpeg')
        except Exception:
            pass

    # 2. Exact stem-matching sidecar thumbnail in same folder or THUMBNAIL_DIR
    for check_dir in [folder, Config.THUMBNAIL_DIR]:
        if not check_dir or not os.path.isdir(check_dir):
            continue
        for img_ext in _IMAGE_EXTS:
            cand = os.path.join(check_dir, stem + img_ext)
            if os.path.isfile(cand):
                try:
                    with open(cand, 'rb') as f:
                        mime = 'image/png' if img_ext == '.png' else ('image/webp' if img_ext == '.webp' else 'image/jpeg')
                        return f.read(), mime
                except Exception:
                    pass

    # 3. Folder cover art (only if folder isn't top-level MUSIC/AUDIO/VIDEO root, to avoid wrong track sharing cover.jpg)
    root_dirs = {os.path.normcase(os.path.abspath(d)) for d in [Config.BASE_DIR, Config.MUSIC_DIR, Config.AUDIO_DIR, Config.VIDEO_DIR] if d}
    if os.path.normcase(os.path.abspath(folder)) not in root_dirs:
        for name in ('cover.jpg', 'cover.png', 'folder.jpg', 'folder.png'):
            cand = os.path.join(folder, name)
            if os.path.isfile(cand):
                try:
                    with open(cand, 'rb') as f:
                        mime = 'image/png' if name.endswith('.png') else 'image/jpeg'
                        return f.read(), mime
                except Exception:
                    pass

    # 4. Video poster frame cached in THUMBNAIL_DIR/.poster_cache
    if ext in _VIDEO_EXTS and check_ffmpeg():
        cache_dir = os.path.join(Config.THUMBNAIL_DIR, '.poster_cache')
        os.makedirs(cache_dir, exist_ok=True)
        hkey = hashlib.md5(f"{os.path.abspath(fp)}|{os.path.getmtime(fp)}".encode('utf-8')).hexdigest()
        poster_path = os.path.join(cache_dir, f"{hkey}.jpg")
        if not os.path.isfile(poster_path):
            for seek in ('00:00:05', '00:00:00'):
                try:
                    subprocess.run(
                        ['ffmpeg', '-y', '-ss', seek, '-i', fp, '-vframes', '1', '-q:v', '4', poster_path],
                        capture_output=True, timeout=12, check=False
                    )
                    if os.path.isfile(poster_path) and os.path.getsize(poster_path) > 512:
                        break
                except Exception:
                    pass
        if os.path.isfile(poster_path) and os.path.getsize(poster_path) > 0:
            try:
                with open(poster_path, 'rb') as f:
                    return f.read(), 'image/jpeg'
            except Exception:
                pass

    return None, None


def _parse_srt_or_vtt_to_synced_lines(text: str) -> list:
    """Parse SRT/VTT cue blocks into [{time, end, text}] for the iframe player."""
    cues = []
    if not text:
        return cues
    blocks = re.split(r'\r?\n\r?\n+', text.strip())
    ts_re = re.compile(r'(\d{1,2}:)?(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}:)?(\d{2}):(\d{2})[,.](\d{3})')
    for blk in blocks:
        lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
        if not lines:
            continue
        ts_idx = -1
        m = None
        for idx, ln in enumerate(lines):
            m = ts_re.search(ln)
            if m:
                ts_idx = idx
                break
        if not m:
            continue
        def _to_sec(h_g, m_g, s_g, ms_g):
            h = int((h_g or '0:').rstrip(':'))
            return h * 3600 + int(m_g) * 60 + int(s_g) + int(ms_g) / 1000.0
        t_start = _to_sec(m.group(1), m.group(2), m.group(3), m.group(4))
        t_end = _to_sec(m.group(5), m.group(6), m.group(7), m.group(8))
        cue_text = '\n'.join(re.sub(r'<[^>]+>', '', ln) for ln in lines[ts_idx + 1:]).strip()
        if cue_text:
            cues.append({'time': round(t_start, 3), 'end': round(t_end, 3), 'text': cue_text})
    return cues


def _subtitle_lang_label(filename: str, stem: str) -> tuple:
    """Infer (lang_code, display_label) from filename like 'Title.en.srt'."""
    base = os.path.splitext(filename)[0]
    ext = os.path.splitext(filename)[1].lower().lstrip('.').upper()
    lang_map = {
        'en': 'English', 'eng': 'English', 'en-us': 'English (US)', 'en-gb': 'English (UK)',
        'es': 'Spanish', 'spa': 'Spanish', 'fr': 'French', 'fre': 'French', 'fra': 'French',
        'de': 'German', 'ger': 'German', 'deu': 'German', 'hi': 'Hindi', 'hin': 'Hindi',
        'ja': 'Japanese', 'jpn': 'Japanese', 'ko': 'Korean', 'kor': 'Korean',
        'pt': 'Portuguese', 'ru': 'Russian', 'zh': 'Chinese', 'ar': 'Arabic',
        'it': 'Italian', 'cleaned': 'Cleaned',
    }
    if base.lower() == stem.lower():
        return 'default', f'Subtitles ({ext})'
    suffix = base[len(stem):].lstrip('._- ').lower()
    if suffix:
        code = suffix.split('.')[0]
        pretty = lang_map.get(code, code.upper())
        return code, f'{pretty} ({ext})'
    return 'other', f'{base} ({ext})'


def _probe_embedded_subtitles(fp: str) -> list:
    """Use ffprobe to discover embedded text subtitle streams inside mkv/mp4/webm."""
    if not check_ffmpeg():
        return []
    ffprobe_bin = shutil.which('ffprobe')
    if not ffprobe_bin:
        ffmpeg_bin = shutil.which('ffmpeg') or ''
        cand = os.path.join(os.path.dirname(ffmpeg_bin), 'ffprobe.exe' if os.name == 'nt' else 'ffprobe')
        if os.path.isfile(cand):
            ffprobe_bin = cand
    if not ffprobe_bin:
        return []
    try:
        res = subprocess.run(
            [ffprobe_bin, '-v', 'quiet', '-select_streams', 's',
             '-show_entries', 'stream=index,codec_name:stream_tags=language,title',
             '-of', 'json', fp],
            capture_output=True, text=True, timeout=5, check=False
        )
        if res.returncode != 0 or not res.stdout.strip():
            return []
        streams = json.loads(res.stdout).get('streams', [])
        out = []
        skip_codecs = {'hdmv_pgs_subtitle', 'dvd_subtitle', 'dvb_subtitle', 'xsub'}
        for pos, st in enumerate(streams):
            codec = (st.get('codec_name') or '').lower()
            if codec in skip_codecs:
                continue
            tags = st.get('tags') or {}
            lang = (tags.get('language') or f's{pos}').strip()
            title = (tags.get('title') or '').strip()
            lbl = f"Embedded: {title or lang.upper()}"
            if title and lang and lang.lower() not in title.lower():
                lbl = f"Embedded: {title} ({lang})"
            out.append({
                'stream_pos': pos,
                'lang': lang,
                'label': lbl,
            })
        return out
    except Exception:
        return []


def _discover_video_subtitles(fp: str) -> tuple:
    """Return (matched_tracks, library_subtitles) for a local video file."""
    from urllib.parse import quote
    folder = os.path.dirname(fp)
    stem = os.path.splitext(os.path.basename(fp))[0]
    sub_exts = ('.srt', '.vtt')

    matched = []
    seen_paths = set()

    # 1. Exact/language-suffixed sidecars in same folder & Config.SUBTITLE_DIR
    search_dirs = [folder]
    if Config.SUBTITLE_DIR and os.path.isdir(Config.SUBTITLE_DIR):
        search_dirs.append(Config.SUBTITLE_DIR)

    other_subs = []
    for sdir in search_dirs:
        if not sdir or not os.path.isdir(sdir):
            continue
        for cur, _, names in os.walk(sdir):
            for fn in sorted(names):
                if not fn.lower().endswith(sub_exts):
                    continue
                sub_fp = os.path.join(cur, fn)
                norm = os.path.normcase(os.path.abspath(sub_fp))
                if norm in seen_paths:
                    continue
                seen_paths.add(norm)
                sub_base = os.path.splitext(fn)[0]
                is_match = (
                    sub_base.lower() == stem.lower()
                    or sub_base.lower().startswith(stem.lower() + '.')
                    or sub_base.lower().startswith(stem.lower() + '_')
                )
                if is_match:
                    lang, label = _subtitle_lang_label(fn, stem)
                    matched.append({
                        'id': f'sidecar_{len(matched)}',
                        'lang': lang,
                        'label': label,
                        'source': 'sidecar',
                        'sub_path': sub_fp,
                        'cues_url': f"/api/media/subtitles/cues?sub_path={quote(sub_fp, safe='')}",
                    })
                elif len(other_subs) < 25:
                    other_subs.append({
                        'name': fn,
                        'sub_path': sub_fp,
                        'cues_url': f"/api/media/subtitles/cues?sub_path={quote(sub_fp, safe='')}",
                    })

    # Prioritize English or Cleaned match first
    matched.sort(key=lambda t: (
        0 if t['lang'].startswith('en') else (1 if t['lang'] == 'default' else 2),
        t['label']
    ))

    # 2. Embedded container text subtitle streams via ffprobe
    for emb in _probe_embedded_subtitles(fp):
        pos = emb['stream_pos']
        matched.append({
            'id': f'emb_{pos}',
            'lang': emb['lang'],
            'label': emb['label'],
            'source': 'embedded',
            'cues_url': f"/api/media/subtitles/cues?path={quote(fp, safe='')}&stream_idx={pos}",
        })

    return matched, other_subs


@app.route('/api/media/stream')
def api_media_stream():
    fp = (request.args.get('path') or '').strip()
    if not fp or not os.path.isfile(fp) or not _is_safe_media_path(fp):
        return jsonify({'error': 'File not found or inaccessible'}), 404
    return send_file(fp, conditional=True)


@app.route('/api/media/artwork')
def api_media_artwork():
    fp = (request.args.get('path') or '').strip()
    if not fp or not os.path.isfile(fp) or not _is_safe_media_path(fp):
        return jsonify({'error': 'File not found'}), 404
    data, mime = _extract_media_artwork_bytes(fp)
    if data:
        return Response(data, mimetype=mime or 'image/jpeg', headers={'Cache-Control': 'public, max-age=3600'})
    return jsonify({'error': 'No artwork found'}), 404


@app.route('/api/media/subtitles/cues')
def api_media_subtitle_cues():
    """Return parsed [{time, end, text}] cues from a local .srt/.vtt file or embedded video subtitle stream."""
    sub_path = (request.args.get('sub_path') or '').strip()
    if sub_path:
        if not os.path.isfile(sub_path) or not _is_safe_media_path(sub_path):
            return jsonify({'error': 'Subtitle file not found or inaccessible'}), 404
        with open(sub_path, 'r', encoding='utf-8', errors='replace') as sf:
            raw_txt = sf.read()
        return jsonify({
            'cues': _parse_srt_or_vtt_to_synced_lines(raw_txt),
            'label': os.path.basename(sub_path),
            'source': 'sidecar',
        })

    vid_path = (request.args.get('path') or '').strip()
    stream_idx = (request.args.get('stream_idx') or '0').strip()
    if not vid_path or not os.path.isfile(vid_path) or not _is_safe_media_path(vid_path):
        return jsonify({'error': 'Video file not found or inaccessible'}), 404
    if not stream_idx.isdigit():
        return jsonify({'error': 'Invalid subtitle stream index'}), 400
    if not check_ffmpeg():
        return jsonify({'error': 'FFmpeg is required to extract embedded subtitles'}), 400

    cache_dir = os.path.join(Config.SUBTITLE_DIR, '.embedded_cache')
    os.makedirs(cache_dir, exist_ok=True)
    hkey = hashlib.md5(f"{os.path.abspath(vid_path)}|{stream_idx}|{os.path.getmtime(vid_path)}".encode('utf-8')).hexdigest()
    cached_vtt = os.path.join(cache_dir, f"{hkey}.vtt")

    if not os.path.isfile(cached_vtt):
        try:
            subprocess.run(
                ['ffmpeg', '-y', '-i', vid_path, '-map', f'0:s:{stream_idx}', '-f', 'webvtt', cached_vtt],
                capture_output=True, timeout=20, check=False
            )
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    if not os.path.isfile(cached_vtt):
        return jsonify({'cues': [], 'error': 'Unable to extract subtitle track'}), 404

    with open(cached_vtt, 'r', encoding='utf-8', errors='replace') as sf:
        raw_txt = sf.read()
    return jsonify({
        'cues': _parse_srt_or_vtt_to_synced_lines(raw_txt),
        'label': f'Embedded Track #{int(stream_idx) + 1}',
        'source': 'embedded',
    })


@app.route('/api/media/metadata')
def api_media_metadata():
    fp = (request.args.get('path') or '').strip()
    if not fp or not os.path.isfile(fp) or not _is_safe_media_path(fp):
        return jsonify({'error': 'File not found or inaccessible'}), 404

    ext = os.path.splitext(fp)[1].lower()
    stem = os.path.splitext(os.path.basename(fp))[0]
    folder = os.path.dirname(fp)
    is_audio = ext in _AUDIO_EXTS
    is_video = ext in _VIDEO_EXTS
    media_type = 'audio' if is_audio else ('subtitle' if ext in ('.srt', '.vtt', '.lrc') else 'video')

    title = stem
    artist = ''
    album = ''
    year = ''
    duration = 0
    embedded_lyrics = ''

    # Parse fallback "Artist - Title" from filename
    cleaned_stem = re.sub(r'^\d{1,3}\s*-\s*', '', stem)
    if ' - ' in stem:
        parts = stem.split(' - ', 1)
        if not re.match(r'^\d{1,3}$', parts[0].strip()):
            artist = parts[0].strip()
            title = parts[1].strip()
        else:
            title = cleaned_stem

    # Extract rich tags via mutagen
    if MUTAGEN_AVAILABLE:
        try:
            mf = mutagen.File(fp, easy=True)
            if mf:
                if getattr(mf, 'info', None) and getattr(mf.info, 'length', None):
                    duration = round(float(mf.info.length), 2)
                t_val = mf.get('title')
                a_val = mf.get('artist') or mf.get('albumartist')
                al_val = mf.get('album')
                d_val = mf.get('date') or mf.get('year')
                if t_val:
                    title = str(t_val[0]).strip() or title
                if a_val:
                    artist = str(a_val[0]).strip() or artist
                if al_val:
                    album = str(al_val[0]).strip() or album
                if d_val:
                    year = str(d_val[0]).strip()[:4]

            raw_mf = mutagen.File(fp)
            if raw_mf and getattr(raw_mf, 'tags', None):
                tags = raw_mf.tags
                if ext == '.mp3':
                    for k, v in tags.items():
                        if k.startswith('SYLT') or k.startswith('USLT'):
                            embedded_lyrics = getattr(v, 'text', str(v))
                            if embedded_lyrics:
                                break
                elif ext == '.flac':
                    for k in ('SYNCEDLYRICS', 'LYRICS', 'UNSYNCEDLYRICS'):
                        val = tags.get(k)
                        if val:
                            embedded_lyrics = val[0] if isinstance(val, list) else str(val)
                            break
                elif ext in ('.m4a', '.mp4'):
                    val = tags.get('\xa9lyr')
                    if val:
                        embedded_lyrics = val[0] if isinstance(val, list) else str(val)
                else:
                    for k in ('lyrics', 'LYRICS', 'syncedlyrics', 'SYNCEDLYRICS', 'unsyncedlyrics'):
                        val = tags.get(k)
                        if val:
                            embedded_lyrics = val[0] if isinstance(val, list) else str(val)
                            break
        except Exception:
            pass

    synced_lyrics = ''
    plain_lyrics = ''
    cues = []
    lyrics_source = ''
    subtitle_tracks = []
    library_subtitles = []
    active_subtitle_id = ''

    # 1. For videos, discover ALL matching multi-language sidecars + embedded subtitle streams + library subs
    if is_video:
        subtitle_tracks, library_subtitles = _discover_video_subtitles(fp)
        for trk in subtitle_tracks:
            if trk.get('sub_path') and os.path.isfile(trk['sub_path']):
                try:
                    with open(trk['sub_path'], 'r', encoding='utf-8', errors='replace') as sf:
                        raw_txt = sf.read()
                    cues = _parse_srt_or_vtt_to_synced_lines(raw_txt)
                    active_subtitle_id = trk['id']
                    lyrics_source = 'local_srt'
                    break
                except Exception:
                    pass
    else:
        # Check matching .lrc / .srt / .vtt sidecar in folder or SUBTITLE_DIR
        sidecar_cands = [
            os.path.join(folder, stem + '.lrc'),
            os.path.join(folder, stem + '.srt'),
            os.path.join(folder, stem + '.en.srt'),
            os.path.join(folder, stem + '.vtt'),
            os.path.join(folder, stem + '.en.vtt'),
            os.path.join(Config.SUBTITLE_DIR, stem + '.lrc'),
            os.path.join(Config.SUBTITLE_DIR, stem + '.srt'),
            os.path.join(Config.SUBTITLE_DIR, stem + '.en.srt'),
        ]
        for cand in sidecar_cands:
            if os.path.isfile(cand):
                try:
                    with open(cand, 'r', encoding='utf-8', errors='replace') as sf:
                        raw_txt = sf.read()
                    if cand.lower().endswith('.lrc'):
                        synced_lyrics = raw_txt
                        lyrics_source = 'local_lrc'
                    else:
                        cues = _parse_srt_or_vtt_to_synced_lines(raw_txt)
                        plain_lyrics = raw_txt
                        lyrics_source = 'local_srt'
                    break
                except Exception:
                    pass

    # 2. Fall back to embedded tag lyrics
    if not synced_lyrics and not cues and embedded_lyrics:
        if re.search(r'\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\]', embedded_lyrics):
            synced_lyrics = embedded_lyrics
            lyrics_source = 'embedded_lrc'
        else:
            plain_lyrics = embedded_lyrics
            lyrics_source = 'embedded_plain'

    # 3. For audio tracks lacking lyrics, look up LRCLIB on-the-fly (cached in memory)
    if is_audio and not synced_lyrics and not plain_lyrics and artist and title and LRCLIBLyricsFetcher:
        cache_key = os.path.normcase(os.path.abspath(fp))
        if cache_key in _lyrics_cache:
            synced_lyrics, plain_lyrics, lyrics_source = _lyrics_cache[cache_key]
        else:
            try:
                s_lrc, p_lrc = LRCLIBLyricsFetcher.fetch_lyrics(title, artist, album, int(duration or 0))
                if s_lrc:
                    synced_lyrics = s_lrc
                    lyrics_source = 'lrclib_synced'
                elif p_lrc:
                    plain_lyrics = p_lrc
                    lyrics_source = 'lrclib_plain'
                _lyrics_cache[cache_key] = (synced_lyrics, plain_lyrics, lyrics_source)
            except Exception:
                _lyrics_cache[cache_key] = ('', '', '')

    artwork_data, _ = _extract_media_artwork_bytes(fp)
    from urllib.parse import quote
    artwork_url = f"/api/media/artwork?path={quote(fp, safe='')}" if artwork_data else ''

    return jsonify({
        'filepath': fp,
        'filename': os.path.basename(fp),
        'media_type': media_type,
        'ext': ext.lstrip('.'),
        'title': title,
        'artist': artist,
        'album': album,
        'year': year,
        'duration': duration,
        'filesize_str': format_size(os.path.getsize(fp)),
        'has_artwork': bool(artwork_data),
        'artwork_url': artwork_url,
        'synced_lyrics': synced_lyrics,
        'plain_lyrics': plain_lyrics,
        'cues': cues,
        'lyrics_source': lyrics_source,
        'subtitle_tracks': subtitle_tracks,
        'library_subtitles': library_subtitles,
        'active_subtitle_id': active_subtitle_id,
    })


@app.route('/api/media/queue')
def api_media_queue():
    """Return playable downloaded audio and video files for the player Up Next queue."""
    from urllib.parse import quote
    media_type_filter = (request.args.get('type') or 'all').lower()
    roots = [
        ('audio', Config.MUSIC_DIR),
        ('audio', Config.AUDIO_DIR),
        ('video', Config.VIDEO_DIR),
        ('video', getattr(Config, 'UNKNOWN_DIR', os.path.join(Config.BASE_DIR, 'unknown'))),
    ]
    seen = set()
    items = []
    for default_cat, root_dir in roots:
        if not root_dir or not os.path.isdir(root_dir):
            continue
        for cur, _, names in os.walk(root_dir):
            for fn in names:
                ext = os.path.splitext(fn)[1].lower()
                if ext not in _AUDIO_EXTS and ext not in _VIDEO_EXTS:
                    continue
                fp = os.path.join(cur, fn)
                norm = os.path.normcase(os.path.abspath(fp))
                if norm in seen:
                    continue
                seen.add(norm)
                mtype = 'audio' if ext in _AUDIO_EXTS else 'video'
                if media_type_filter in ('audio', 'video') and mtype != media_type_filter:
                    continue
                stem = os.path.splitext(fn)[0]
                artist = ''
                title = stem
                if ' - ' in stem:
                    parts = stem.split(' - ', 1)
                    if not re.match(r'^\d{1,3}$', parts[0].strip()):
                        artist = parts[0].strip()
                        title = parts[1].strip()
                    else:
                        title = parts[1].strip()
                try:
                    st = os.stat(fp)
                    items.append({
                        'filepath': fp,
                        'filename': fn,
                        'title': title,
                        'artist': artist,
                        'media_type': mtype,
                        'ext': ext.lstrip('.'),
                        'filesize_str': format_size(st.st_size),
                        'artwork_url': f"/api/media/artwork?path={quote(fp, safe='')}",
                        'mtime': st.st_mtime,
                    })
                except Exception:
                    pass
    items.sort(key=lambda x: x['mtime'], reverse=True)
    return jsonify({'items': items[:200]})


@app.route('/api/tools/process', methods=['POST'])
def api_tools_process():
    data = request.get_json(force=True, silent=True) or {}
    src = (data.get('filepath') or '').strip()
    action = (data.get('action') or '').strip().lower()
    if not src or not os.path.isfile(src) or not _is_safe_media_path(src):
        return jsonify({'error': 'Valid local media file inside downloader directory is required'}), 400

    base, src_ext = os.path.splitext(src)
    if action == 'clean_subtitles':
        if not SUBTITLE_AI_AVAILABLE:
            return jsonify({'error': 'subtitle_ai module unavailable'}), 500
        if not src.lower().endswith('.srt'):
            return jsonify({'error': 'Subtitle AI requires an .srt file'}), 400
        with open(src, 'r', encoding='utf-8', errors='replace') as sf:
            before = analyze_subtitle_quality(parse_srt(sf.read()))
        out_srt = f"{base}.cleaned.srt"
        stats = clean_subtitle_file(src, out_srt)
        with open(out_srt, 'r', encoding='utf-8', errors='replace') as sf:
            after = analyze_subtitle_quality(parse_srt(sf.read()))
        return jsonify({
            'success': True,
            'output_path': out_srt,
            'filename': os.path.basename(out_srt),
            'filesize_str': format_size(os.path.getsize(out_srt)),
            'detail': f"Quality {before['score']}/100 -> {after['score']}/100 ({stats.get('total_entries', 0)} -> {stats.get('final_entries', 0)} lines)",
        })

    if not check_ffmpeg():
        return jsonify({'error': 'FFmpeg is not installed. Install it from Settings -> System Tools.'}), 400

    cmd = None
    out_path = ''
    if action == 'convert':
        fmt = (data.get('target_format') or 'mp4').lower()
        if fmt not in ('mp4', 'mkv', 'webm'):
            return jsonify({'error': 'Unsupported container format'}), 400
        out_path = f"{base}_converted.{fmt}"
        if fmt == 'webm':
            cmd = ['ffmpeg', '-y', '-i', src, '-c:v', 'libvpx-vp9', '-crf', '30', '-b:v', '0', '-c:a', 'libopus', out_path]
        else:
            cmd = ['ffmpeg', '-y', '-i', src, '-c', 'copy', out_path]
    elif action == 'extract_audio':
        fmt = (data.get('target_format') or 'mp3').lower()
        codec_map = {
            'mp3': ['-c:a', 'libmp3lame', '-b:a', '320k'],
            'flac': ['-c:a', 'flac'],
            'm4a': ['-c:a', 'aac', '-b:a', '256k'],
            'opus': ['-c:a', 'libopus', '-b:a', '192k'],
        }
        if fmt not in codec_map:
            return jsonify({'error': 'Unsupported audio format'}), 400
        out_path = f"{base}.{fmt}"
        cmd = ['ffmpeg', '-y', '-i', src, '-vn', *codec_map[fmt], out_path]
    elif action == 'trim':
        rng = parse_clip_range(data.get('clip_range') or '')
        if not rng:
            return jsonify({'error': 'Invalid clip range (expected e.g. 00:30-01:45)'}), 400
        start_s, end_s = rng
        tag = f"{format_timestamp_tag(start_s)}-{format_timestamp_tag(end_s)}"
        out_path = f"{base}_[{tag}]{src_ext}"
        if data.get('reencode'):
            cmd = ['ffmpeg', '-y', '-ss', str(start_s), '-to', str(end_s), '-i', src, out_path]
        else:
            cmd = ['ffmpeg', '-y', '-ss', str(start_s), '-to', str(end_s), '-i', src, '-c', 'copy', out_path]
    elif action == 'loudnorm':
        out_path = f"{base}_normalized{src_ext}"
        if src_ext.lower() in ('.mp4', '.mkv', '.mov', '.webm'):
            cmd = ['ffmpeg', '-y', '-i', src, '-c:v', 'copy', '-af', 'loudnorm', out_path]
        else:
            cmd = ['ffmpeg', '-y', '-i', src, '-af', 'loudnorm', out_path]
    else:
        return jsonify({'error': 'Unsupported tool action'}), 400

    res = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=300)
    if res.returncode == 0 and os.path.isfile(out_path):
        return jsonify({
            'success': True,
            'output_path': out_path,
            'filename': os.path.basename(out_path),
            'filesize_str': format_size(os.path.getsize(out_path)),
            'detail': f'Saved {os.path.basename(out_path)}',
        })
    err_tail = (res.stderr or '').strip().splitlines()[-2:]
    return jsonify({'error': 'FFmpeg failed: ' + (' | '.join(err_tail) or 'Unknown error')}), 500


@app.route('/api/system/ffmpeg/install', methods=['POST'])
def api_install_ffmpeg():
    job_id = str(uuid.uuid4())[:8]
    q = Queue()
    target_dir = get_local_ffmpeg_dir()

    def _worker():
        try:
            ver, _ = get_latest_ffmpeg_release()
            q.put({'type': 'status', 'message': f'Downloading FFmpeg {ver} into {target_dir}...'})

            def _prog(dl, total):
                pct = round((dl / total * 100), 1) if total > 0 else 0.0
                q.put({
                    'type': 'progress',
                    'percent': pct,
                    'downloaded_str': format_size(dl),
                    'total_str': format_size(total) if total else '---',
                    'speed_str': 'GitHub CDN',
                    'eta': 0,
                })

            ok, msg = install_ffmpeg(target_dir=target_dir, progress_callback=_prog)
            if ok:
                res = {
                    'status': 'complete',
                    'title': f'FFmpeg {ver} installed',
                    'filepath': target_dir,
                    'filesize_str': f'v{ver}',
                    'message': 'Restart recommended to reload all components.',
                }
                q.put({'type': 'complete', **res})
                q.put({'type': 'done', **res})
            else:
                q.put({'type': 'error', 'message': msg})
        except Exception as e:
            q.put({'type': 'error', 'message': str(e)[:200]})

    t = threading.Thread(target=_worker, daemon=True)
    with _jobs_lock:
        _jobs[job_id] = {'queue': q, 'thread': t, 'url': 'ffmpeg-install', 'mode': 'system', 'started': time.time()}
    t.start()
    return jsonify({'job_id': job_id, 'target_dir': target_dir})


@app.route('/api/system/ytdlp/update', methods=['POST'])
def api_update_ytdlp():
    try:
        res = subprocess.run(
            [sys.executable, '-m', 'pip', 'install', '-U', '--pre', 'yt-dlp[default]'],
            capture_output=True, text=True, timeout=180
        )
        if res.returncode == 0:
            v = subprocess.run([sys.executable, '-c', 'import yt_dlp; print(yt_dlp.version.__version__)'], capture_output=True, text=True, timeout=10)
            new_ver = v.stdout.strip() if v.returncode == 0 else YTDLP_VERSION
            return jsonify({'success': True, 'previous_version': YTDLP_VERSION, 'version': new_ver})
        return jsonify({'success': False, 'error': (res.stderr or 'pip update failed')[-300:]}), 500
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/system/clear-temp', methods=['POST'])
def api_clear_temp():
    temp_dir = Config.TEMP_DIR
    removed = 0
    freed = 0
    if os.path.isdir(temp_dir):
        for fn in os.listdir(temp_dir):
            fp = os.path.join(temp_dir, fn)
            try:
                if os.path.isfile(fp):
                    freed += os.path.getsize(fp)
                    os.remove(fp)
                    removed += 1
                elif os.path.isdir(fp):
                    for r, _, fs in os.walk(fp):
                        freed += sum(os.path.getsize(os.path.join(r, x)) for x in fs if os.path.exists(os.path.join(r, x)))
                    shutil.rmtree(fp, ignore_errors=True)
                    removed += 1
            except Exception:
                pass
    return jsonify({'success': True, 'removed': removed, 'freed_str': format_size(freed)})


@app.route('/api/system/verify-dirs', methods=['GET', 'POST'])
def api_verify_dirs():
    if request.method == 'POST':
        Config.init_directories()
    return jsonify({'directories': Config.verify_directories()})


@app.route('/api/recipes', methods=['GET'])
def api_get_recipes():
    if not os.path.isfile(RECIPES_STORAGE_PATH):
        return jsonify({'recipes': []})
    try:
        with open(RECIPES_STORAGE_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
        recipes = [{
            'domain': dom,
            'stream_type': info.get('stream_type', 'hls'),
            'last_seen': info.get('last_seen', 0),
        } for dom, info in data.items()]
        return jsonify({'recipes': recipes})
    except Exception as e:
        return jsonify({'recipes': [], 'error': str(e)})


@app.route('/api/recipes/<path:domain>', methods=['DELETE'])
def api_delete_recipe(domain):
    if not os.path.isfile(RECIPES_STORAGE_PATH):
        return jsonify({'success': False}), 404
    try:
        with open(RECIPES_STORAGE_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if domain in data:
            del data[domain]
            with open(RECIPES_STORAGE_PATH, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2)
            return jsonify({'success': True})
        return jsonify({'success': False, 'error': 'Domain not found'}), 404
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/search/online', methods=['GET', 'POST'])
def api_search_online():
    if request.method == 'POST':
        data = request.get_json(force=True, silent=True) or {}
        query = (data.get('q') or data.get('query') or '').strip()
        search_type = (data.get('type') or data.get('platform') or 'all').strip()
        limit = int(data.get('limit', 20))
    else:
        query = request.args.get('q', '').strip()
        search_type = request.args.get('type', 'all').strip()
        limit = request.args.get('limit', 20, type=int)
    if not query:
        return jsonify({'results': []})
    if not SEARCH_ENGINE_AVAILABLE:
        return jsonify({'error': 'Search engine module not available'}), 500
    try:
        results = MediaSearchEngine.search(query, search_type=search_type, limit=limit)
        return jsonify({'results': [r.to_dict() for r in results]})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/inspect')
def api_inspect():
    url = request.args.get('url', '').strip()
    if not url:
        return jsonify({'error': 'No URL provided'}), 400
    if not SEARCH_ENGINE_AVAILABLE:
        return jsonify({'error': 'Search engine module not available'}), 500
    try:
        data = MediaSearchEngine.inspect_metadata(url)
        return jsonify(data)
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/playlist/tracks')
def api_playlist_tracks():
    url = request.args.get('url', '').strip()
    if not url:
        return jsonify({'error': 'No URL provided'}), 400
    if not SEARCH_ENGINE_AVAILABLE:
        return jsonify({'error': 'Search engine module not available'}), 500
    try:
        tracks = MediaSearchEngine.fetch_playlist_tracks(url)
        return jsonify({'tracks': tracks, 'total': len(tracks)})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/playlist/download-selected', methods=['POST'])
def api_download_selected():
    data = request.get_json(force=True, silent=True) or {}
    items = data.get('items', [])
    quality = data.get('quality', 'flac')
    if not items:
        return jsonify({'error': 'No items selected'}), 400

    job_id = str(uuid.uuid4())[:8]
    q = Queue()
    cancel_event = threading.Event()

    def _worker():
        try:
            total = len(items)
            q.put({'type': 'status', 'message': f'Starting batch download of {total} track(s)...'})
            downloader = SpotiFLACDownloader() if SPOTIFLAC_AVAILABLE else None

            downloaded_count = 0
            for idx, item in enumerate(items, 1):
                if cancel_event.is_set():
                    return
                track_url = item.get('url')
                track_title = item.get('title', f'Track {idx}')
                q.put({
                    'type': 'progress',
                    'percent': round((idx - 1) / total * 100, 1),
                    'status': 'downloading',
                    'message': f'[{idx}/{total}] Downloading: {track_title}...',
                })

                if downloader and (SpotiFLACDownloader.is_spotify_url(track_url) or (track_url or '').startswith('track:')):
                    res = downloader.download_url(track_url, quality=quality)
                    if res:
                        downloaded_count += 1
                        if db:
                            for r in res:
                                try:
                                    db.add_download(
                                        url=track_url, platform='Spotify',
                                        title=r.get('title', track_title),
                                        filesize=r.get('filesize', 0),
                                        filepath=r.get('filepath', ''),
                                        media_type='audio', status='complete'
                                    )
                                except Exception:
                                    pass
                else:
                    # Fallback to standard yt-dlp download
                    dl_res = do_download(
                        track_url,
                        {'mode': 'audio', 'audio_format': 'flac' if quality == 'flac' else 'mp3'},
                        cancel_event=cancel_event,
                    )
                    if dl_res.get('status') == 'complete':
                        downloaded_count += 1

            if cancel_event.is_set():
                return

            q.put({
                'type': 'complete',
                'title': f'{downloaded_count}/{total} Tracks Downloaded',
                'filesize': 0,
                'filesize_str': f'{downloaded_count} track(s)',
                'filepath': Config.MUSIC_DIR,
            })
            q.put({'type': 'done', 'status': 'complete', 'downloaded_count': downloaded_count})
        except Exception as e:
            if not cancel_event.is_set():
                q.put({'type': 'error', 'message': str(e)[:200]})

    t = threading.Thread(target=_worker, daemon=True)
    with _jobs_lock:
        _jobs[job_id] = {'queue': q, 'thread': t, 'url': 'batch-playlist', 'started': time.time(), 'cancel_event': cancel_event}
    t.start()
    return jsonify({'job_id': job_id})


@app.route('/api/search')
def api_search():
    query = request.args.get('q', '').strip()
    if not query or not db:
        return jsonify({'results': []})
    try:
        results = db.search_downloads(query)
        return jsonify({'results': [{
            'title': getattr(r, 'title', 'Unknown'),
            'platform': getattr(r, 'platform', ''),
            'url': getattr(r, 'url', ''),
            'filesize_str': format_size(getattr(r, 'filesize', 0) or 0),
        } for r in results]})
    except Exception:
        return jsonify({'results': []})


# ============================================================================
# UNIVERSAL MEDIA DOWNLOADER & STREAM SNIFFER ROUTES
# ============================================================================

@app.route('/api/universal/status')
def api_universal_status():
    return jsonify({
        'available': UNIVERSAL_AVAILABLE,
        'playwright': PLAYWRIGHT_AVAILABLE,
        'ffmpeg': check_ffmpeg(),
        'default_dir': getattr(Config, 'UNKNOWN_DIR', os.path.join(Config.BASE_DIR, 'unknown')),
    })


@app.route('/api/universal/sniff', methods=['POST'])
def api_universal_sniff():
    if not UNIVERSAL_AVAILABLE:
        return jsonify({'error': 'Universal Downloader module not available on server.'}), 503
    data = request.get_json(force=True, silent=True) or {}
    url = data.get('url', '').strip()
    if not url:
        return jsonify({'error': 'No webpage or stream URL provided.'}), 400

    timeout_s = int(data.get('timeout', 25))
    downloader = UniversalMediaDownloader()

    try:
        candidates = downloader.analyze_url(url, timeout_s=timeout_s)
        return jsonify({
            'success': True,
            'url': url,
            'count': len(candidates),
            'candidates': [c.to_dict() for c in candidates],
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/universal/download', methods=['POST'])
def api_universal_download():
    if not UNIVERSAL_AVAILABLE:
        return jsonify({'error': 'Universal Downloader module not available.'}), 503
    data = request.get_json(force=True, silent=True) or {}
    stream_url = (data.get('url') or data.get('stream_url') or '').strip()
    if not stream_url:
        return jsonify({'error': 'Stream URL is required.'}), 400

    job_id = str(uuid.uuid4())[:8]
    q = Queue()
    cancel_event = threading.Event()

    def _uni_worker():
        try:
            downloader = UniversalMediaDownloader()
            from universal_downloader import StreamCandidate, SubtitleTrackOption
            subtitles = []
            for s in data.get('subtitles_info', []):
                subtitles.append(SubtitleTrackOption(
                    language=s.get('language', 'und'),
                    name=s.get('name', ''),
                    url=s.get('url', ''),
                    ext=s.get('ext', 'vtt'),
                    is_external=s.get('is_external', False),
                    headers=data.get('headers', {})
                ))

            candidate = StreamCandidate(
                url=stream_url,
                type=data.get('type', 'hls'),
                headers=data.get('headers', {}),
                title=data.get('title', 'Unknown Media Stream'),
                page_url=data.get('page_url', stream_url),
                is_drm=data.get('is_drm', False),
                drm_notice=data.get('drm_notice', ''),
                duration_s=float(data.get('duration_s', 0.0)),
                thumbnail=data.get('thumbnail', ''),
                subtitles=subtitles,
                local_manifest_path=data.get('local_manifest_path', ''),
            )

            res_val = data.get('resolution')
            sel_res = int(res_val) if (res_val and str(res_val).isdigit()) else None

            def _uni_prog(p):
                if cancel_event.is_set():
                    return
                status = p.get('status')
                pct = p.get('percent', 0.0)
                if status == 'downloading':
                    q.put({
                        'type': 'progress',
                        'percent': pct,
                        'speed_str': p.get('speed_str', ''),
                        'downloaded_str': p.get('downloaded_str', ''),
                        'total_str': p.get('total_str', ''),
                        'eta_str': p.get('eta_str', ''),
                    })
                elif status == 'muxing':
                    q.put({
                        'type': 'progress',
                        'percent': pct,
                        'speed_str': 'FFmpeg muxing...',
                        'downloaded_str': p.get('message', 'Muxing tracks...'),
                        'total_str': 'Muxing',
                        'eta_str': '--:--',
                    })

            success, res = downloader.download_candidate(
                candidate=candidate,
                selected_resolution=sel_res,
                selected_format_id=data.get('format_id'),
                selected_audio_id=data.get('audio_id'),
                audio_only=bool(data.get('audio_only', False)),
                selected_subtitles=data.get('selected_subtitles'),
                output_format=data.get('output_format', 'mkv'),
                progress_cb=_uni_prog,
                cancel_check=cancel_event.is_set,
            )

            if cancel_event.is_set():
                return

            if success and os.path.exists(res):
                filesize = os.path.getsize(res)
                q.put({
                    'type': 'done',
                    'status': 'complete',
                    'filepath': res,
                    'filesize': filesize,
                    'filesize_str': format_size(filesize),
                    'title': os.path.basename(res),
                })
            else:
                q.put({'type': 'error', 'message': res or 'Universal download failed'})
        except Exception as e:
            if not cancel_event.is_set():
                q.put({'type': 'error', 'message': str(e)})

    t = threading.Thread(target=_uni_worker, daemon=True)
    with _jobs_lock:
        _jobs[job_id] = {'queue': q, 'thread': t, 'url': stream_url, 'started': time.time(), 'cancel_event': cancel_event}
    t.start()
    return jsonify({'job_id': job_id})


# ============================================================================
# MAIN
# ============================================================================

if __name__ == '__main__':
    from utils import safe_print
    safe_print("\n  ==========================================")
    safe_print("       VAULT - Media Downloader Web UI")
    safe_print(f"    yt-dlp: {'[OK] ' + YTDLP_VERSION if YTDLP_OK else '[X] NOT FOUND':>24}")
    safe_print(f"    FFmpeg: {'[OK] Available' if check_ffmpeg() else '[X] Not found':>24}")
    safe_print("          http://localhost:5000")
    safe_print("  ==========================================\n")

    if not YTDLP_OK:
        print("  [!] yt-dlp not found. Install: pip install yt-dlp")
        print("  [!] Downloads will NOT work without yt-dlp.\n")

    app.run(host='0.0.0.0', port=5000, debug=True, threaded=True)
