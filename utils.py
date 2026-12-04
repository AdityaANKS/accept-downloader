import os
import sys
import re
import shutil
import subprocess
import time
import logging
import socket
import threading
from typing import Optional, List, Tuple, Union, Callable
from urllib.parse import urlparse

# ============================================================================
# CONSTANTS
# ============================================================================

INVALID_FILENAME_CHARS = '<>:"/\\|?*'
INVALID_FILENAME_CHARS_REGEX = re.compile(r'[<>:"/\\|?*]')
EMOJI_PATTERN = re.compile(
    "["
    "\U0001F600-\U0001F64F"
    "\U0001F300-\U0001F5FF"
    "\U0001F680-\U0001F6FF"
    "\U0001F1E0-\U0001F1FF"
    "\U00002702-\U000027B0"
    "\U000024C2-\U0001F251"
    "]+",
    flags=re.UNICODE
)

SIZE_UNITS = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']

# ============================================================================
# LOGGING UTILITIES
# ============================================================================

class LoggerSetup:
    """Setup and manage logging"""
    
    _logger = None
    
    @classmethod
    def get_logger(cls, name: str = "downloader", 
                   log_file: str = None,
                   level: str = "INFO",
                   log_to_file: bool = True,
                   log_to_console: bool = False) -> logging.Logger:
        """Get or create logger instance"""
        if cls._logger is not None:
            return cls._logger
        
        logger = logging.getLogger(name)
        logger.setLevel(getattr(logging, level.upper(), logging.INFO))
        logger.handlers = []
        
        formatter = logging.Formatter(
            '%(asctime)s | %(levelname)-8s | %(funcName)s:%(lineno)d | %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        
        if log_to_file and log_file:
            try:
                log_dir = os.path.dirname(log_file)
                if log_dir:
                    os.makedirs(log_dir, exist_ok=True)
                file_handler = logging.FileHandler(log_file, encoding='utf-8')
                file_handler.setLevel(logging.DEBUG)
                file_handler.setFormatter(formatter)
                logger.addHandler(file_handler)
            except Exception as e:
                print(f"Warning: Could not create log file: {e}")
        
        if log_to_console:
            console_handler = logging.StreamHandler(sys.stdout)
            console_handler.setLevel(logging.INFO)
            console_handler.setFormatter(logging.Formatter('%(levelname)s: %(message)s'))
            logger.addHandler(console_handler)
        
        cls._logger = logger
        return logger


def get_logger() -> logging.Logger:
    """Get the default logger"""
    return LoggerSetup.get_logger()


# ============================================================================
# STRING UTILITIES
# ============================================================================

def sanitize_filename(filename: str, 
                      max_length: int = 200,
                      replace_char: str = '_',
                      remove_emojis: bool = True,
                      ascii_only: bool = True) -> str:
    """Sanitize a string for use as a filename."""
    if not filename:
        return 'untitled'
    
    result = INVALID_FILENAME_CHARS_REGEX.sub(replace_char, filename)
    result = ''.join(char for char in result if ord(char) >= 32)
    
    if remove_emojis:
        result = EMOJI_PATTERN.sub('', result)
    
    if ascii_only:
        result = result.encode('ascii', 'ignore').decode('ascii')
    
    result = re.sub(r'[_\s]+', ' ', result)
    result = result.strip(' .')
    
    reserved_names = {'CON', 'PRN', 'AUX', 'NUL', 
                      'COM1', 'COM2', 'COM3', 'COM4', 'COM5', 'COM6', 'COM7', 'COM8', 'COM9',
                      'LPT1', 'LPT2', 'LPT3', 'LPT4', 'LPT5', 'LPT6', 'LPT7', 'LPT8', 'LPT9'}
    name_upper = result.upper().split('.')[0]
    if name_upper in reserved_names:
        result = f"_{result}"
    
    if len(result) > max_length:
        name, ext = os.path.splitext(result)
        max_name_len = max_length - len(ext)
        result = name[:max_name_len].rstrip() + ext
    
    if not result or result == '.':
        result = 'untitled'
    
    return result


# ============================================================================
# SIZE & TIME FORMATTING
# ============================================================================

def format_size(size_bytes: Union[int, float], precision: int = 2) -> str:
    """Format bytes to human-readable size."""
    if size_bytes is None or size_bytes < 0:
        return "Unknown"
    
    if size_bytes == 0:
        return "0 B"
    
    size = float(size_bytes)
    for unit in SIZE_UNITS:
        if size < 1024:
            return f"{size:.{precision}f} {unit}"
        size /= 1024
    
    return f"{size:.{precision}f} PB"


def format_duration(seconds: Union[int, float], 
                    compact: bool = False,
                    include_ms: bool = False) -> str:
    """Format seconds to duration string."""
    if seconds is None or seconds < 0:
        return "00:00" if not compact else "0s"
    
    total_seconds = int(seconds)
    ms = int((seconds - total_seconds) * 1000) if include_ms else 0
    
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    secs = total_seconds % 60
    
    if compact:
        parts = []
        if hours > 0:
            parts.append(f"{hours}h")
        if minutes > 0:
            parts.append(f"{minutes}m")
        if secs > 0 or not parts:
            parts.append(f"{secs}s")
        if include_ms and ms > 0:
            parts.append(f"{ms}ms")
        return ' '.join(parts)
    else:
        if hours > 0:
            result = f"{hours:02d}:{minutes:02d}:{secs:02d}"
        else:
            result = f"{minutes:02d}:{secs:02d}"
        
        if include_ms:
            result += f".{ms:03d}"
        
        return result


# ============================================================================
# FILE SYSTEM & SYSTEM UTILITIES
# ============================================================================

def ensure_directory(path: str) -> bool:
    """Ensure a directory exists, create if necessary"""
    try:
        os.makedirs(path, exist_ok=True)
        return True
    except Exception:
        return False


def get_free_space(path: str) -> Tuple[int, int, int]:
    """Get disk space info for a path. Returns (total, used, free) in bytes."""
    try:
        total, used, free = shutil.disk_usage(path)
        return total, used, free
    except Exception:
        return 0, 0, 0


def get_free_space_mb(path: str) -> int:
    """Get free disk space in MB"""
    _, _, free = get_free_space(path)
    return free // (1024 * 1024)


def find_file(directory: str, 
              name_contains: str = None,
              extensions: List[str] = None,
              newest_first: bool = True) -> Optional[str]:
    """Find a file in a directory."""
    if not os.path.exists(directory):
        return None
    
    files = []
    for f in os.listdir(directory):
        filepath = os.path.join(directory, f)
        if not os.path.isfile(filepath):
            continue
        
        if extensions:
            _, ext = os.path.splitext(f)
            if ext.lower() not in [e.lower() for e in extensions]:
                continue
        
        if name_contains:
            if name_contains.lower() not in f.lower():
                continue
        
        files.append((filepath, os.path.getmtime(filepath)))
    
    if not files:
        return None
    
    files.sort(key=lambda x: x[1], reverse=newest_first)
    return files[0][0]


def _get_ffmpeg_search_dirs(base_dir: Optional[str] = None) -> List[str]:
    """Return candidate local bin directories that may contain bundled FFmpeg."""
    dirs: List[str] = []
    if base_dir:
        dirs.append(os.path.join(base_dir, "bin"))
    else:
        try:
            from config import Config
            if getattr(Config, "BASE_DIR", None):
                dirs.append(os.path.join(Config.BASE_DIR, "bin"))
        except Exception:
            pass
    project_bin = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin")
    dirs.append(project_bin)
    # Deduplicate while preserving order
    seen = set()
    unique: List[str] = []
    for d in dirs:
        norm = os.path.normcase(os.path.abspath(d))
        if norm not in seen:
            seen.add(norm)
            unique.append(os.path.abspath(d))
    return unique


def get_local_ffmpeg_dir(base_dir: Optional[str] = None) -> str:
    """Return the downloader's local bin directory for storing FFmpeg."""
    if base_dir:
        return os.path.join(os.path.abspath(base_dir), "bin")
    try:
        from config import Config
        if getattr(Config, "BASE_DIR", None):
            return os.path.join(os.path.abspath(Config.BASE_DIR), "bin")
    except Exception:
        pass
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin")


def ensure_ffmpeg_in_path(base_dir: Optional[str] = None) -> Optional[str]:
    """Ensure local downloader bin/ FFmpeg is prepended to PATH if present."""
    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    for d in _get_ffmpeg_search_dirs(base_dir):
        candidate = os.path.join(d, exe_name)
        if os.path.isfile(candidate):
            current_path = os.environ.get("PATH", "")
            path_parts = [os.path.normcase(os.path.abspath(p)) for p in current_path.split(os.pathsep) if p]
            if os.path.normcase(d) not in path_parts:
                os.environ["PATH"] = d + os.pathsep + current_path if current_path else d
            return candidate
    return shutil.which("ffmpeg")


def check_ffmpeg() -> bool:
    """Check if FFmpeg is available (on PATH or in downloader's local bin folder)."""
    ensure_ffmpeg_in_path()
    try:
        startupinfo = None
        if os.name == 'nt':
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

        result = subprocess.run(
            ['ffmpeg', '-version'],
            capture_output=True,
            startupinfo=startupinfo
        )
        return result.returncode == 0
    except Exception:
        return False


def get_ffmpeg_version() -> Optional[str]:
    """Return installed FFmpeg version string, or None if unavailable."""
    ensure_ffmpeg_in_path()
    try:
        startupinfo = None
        if os.name == 'nt':
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        res = subprocess.run(
            ['ffmpeg', '-version'],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            startupinfo=startupinfo,
            timeout=10,
        )
        if res.returncode == 0 and res.stdout:
            first_line = res.stdout.splitlines()[0]
            m = re.search(r'ffmpeg version\s+([^\s]+)', first_line, re.IGNORECASE)
            if m:
                return m.group(1)
            return first_line[:40]
    except Exception:
        pass
    return None


def get_latest_ffmpeg_release() -> Tuple[str, str]:
    """Resolve the latest stable FFmpeg release (version, download_url) for the current OS."""
    import platform as _plat
    import requests

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/128.0.0.0 Safari/537.36"
    }

    if sys.platform == "win32":
        # 1. Official Gyan.dev stable GitHub mirror (fast GitHub CDN)
        try:
            r = requests.get("https://api.github.com/repos/GyanD/codexffmpeg/releases/latest", headers=headers, timeout=12)
            if r.status_code == 200:
                data = r.json()
                tag = data.get("tag_name") or "latest"
                for asset in data.get("assets", []):
                    name = (asset.get("name") or "").lower()
                    if "essentials" in name and name.endswith(".zip"):
                        return tag, asset["browser_download_url"]
                for asset in data.get("assets", []):
                    name = (asset.get("name") or "").lower()
                    if "full_build.zip" in name and "shared" not in name:
                        return tag, asset["browser_download_url"]
        except Exception:
            pass

        # 2. BtbN FFmpeg-Builds GitHub release fallback (prefer versioned n* release)
        try:
            r = requests.get("https://api.github.com/repos/BtbN/FFmpeg-Builds/releases/latest", headers=headers, timeout=12)
            if r.status_code == 200:
                data = r.json()
                for asset in data.get("assets", []):
                    name = asset.get("name") or ""
                    if re.match(r"ffmpeg-n\d+\.\d+.*-win64-gpl.*\.zip$", name) and "shared" not in name:
                        m_ver = re.search(r"ffmpeg-n([\d.]+)", name)
                        return (m_ver.group(1) if m_ver else "latest"), asset["browser_download_url"]
                for asset in data.get("assets", []):
                    name = (asset.get("name") or "").lower()
                    if "win64-gpl.zip" in name and "shared" not in name:
                        return "latest", asset["browser_download_url"]
        except Exception:
            pass

        # 3. Direct gyan.dev redirect fallback
        try:
            ver_r = requests.get("https://www.gyan.dev/ffmpeg/builds/release-version", headers=headers, timeout=10)
            ver = ver_r.text.strip() if ver_r.status_code == 200 and len(ver_r.text.strip()) < 24 else "latest"
        except Exception:
            ver = "latest"
        return ver, "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"

    elif sys.platform == "darwin":
        return "latest", "https://evermeet.cx/ffmpeg/getrelease/zip"

    else:
        arch = _plat.machine().lower()
        if "arm" in arch or "aarch64" in arch:
            return "latest", "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-arm64-static.tar.xz"
        return "latest", "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz"


def install_ffmpeg(
    target_dir: Optional[str] = None,
    progress_callback: Optional[Callable[[int, int], None]] = None,
) -> Tuple[bool, str]:
    """
    Download and install the latest stable FFmpeg into the downloader bin folder.
    Returns (success, message_or_ffmpeg_path).
    """
    import tempfile
    import zipfile
    import tarfile
    import requests

    dest_dir = os.path.abspath(target_dir or get_local_ffmpeg_dir())
    os.makedirs(dest_dir, exist_ok=True)

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/128.0.0.0 Safari/537.36"
    }

    try:
        version, url = get_latest_ffmpeg_release()
    except Exception as e:
        return False, f"Failed to resolve latest FFmpeg release: {e}"

    suffix = ".tar.xz" if url.endswith(".tar.xz") else ".zip"
    tmp_fd, tmp_archive = tempfile.mkstemp(prefix="ffmpeg_dl_", suffix=suffix)
    os.close(tmp_fd)

    try:
        with requests.get(url, headers=headers, stream=True, timeout=30) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            with open(tmp_archive, "wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
                        if progress_callback:
                            progress_callback(downloaded, total)

        wanted_names = {"ffmpeg.exe", "ffprobe.exe"} if os.name == "nt" else {"ffmpeg", "ffprobe"}
        extracted: List[str] = []

        if suffix == ".zip":
            with zipfile.ZipFile(tmp_archive, "r") as zf:
                for member in zf.infolist():
                    if member.is_dir():
                        continue
                    base = os.path.basename(member.filename)
                    if base.lower() in wanted_names:
                        out_fp = os.path.join(dest_dir, base.lower() if os.name == "nt" else base)
                        with zf.open(member) as src, open(out_fp, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                        if os.name != "nt":
                            os.chmod(out_fp, 0o755)
                        extracted.append(out_fp)
        else:
            with tarfile.open(tmp_archive, "r:*") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    base = os.path.basename(member.name)
                    if base.lower() in wanted_names:
                        src = tf.extractfile(member)
                        if src:
                            out_fp = os.path.join(dest_dir, base)
                            with src, open(out_fp, "wb") as dst:
                                shutil.copyfileobj(src, dst)
                            os.chmod(out_fp, 0o755)
                            extracted.append(out_fp)

        # On macOS, evermeet.cx zip only has ffmpeg; grab ffprobe separately best-effort
        if sys.platform == "darwin" and not any(os.path.basename(p) == "ffprobe" for p in extracted):
            try:
                tmp_fp_fd, tmp_fp_zip = tempfile.mkstemp(prefix="ffprobe_dl_", suffix=".zip")
                os.close(tmp_fp_fd)
                try:
                    with requests.get("https://evermeet.cx/ffmpeg/getrelease/ffprobe/zip", headers=headers, stream=True, timeout=30) as r2:
                        if r2.status_code == 200:
                            with open(tmp_fp_zip, "wb") as f2:
                                for chunk in r2.iter_content(chunk_size=1024 * 256):
                                    if chunk:
                                        f2.write(chunk)
                            with zipfile.ZipFile(tmp_fp_zip, "r") as zf2:
                                for m2 in zf2.infolist():
                                    if not m2.is_dir() and os.path.basename(m2.filename) == "ffprobe":
                                        out_fp = os.path.join(dest_dir, "ffprobe")
                                        with zf2.open(m2) as s2, open(out_fp, "wb") as d2:
                                            shutil.copyfileobj(s2, d2)
                                        os.chmod(out_fp, 0o755)
                                        extracted.append(out_fp)
                finally:
                    if os.path.exists(tmp_fp_zip):
                        os.remove(tmp_fp_zip)
            except Exception:
                pass

        ffmpeg_bin = os.path.join(dest_dir, "ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        if not os.path.isfile(ffmpeg_bin):
            return False, "FFmpeg binary was not found inside downloaded archive."

        ensure_ffmpeg_in_path(os.path.dirname(dest_dir))
        startupinfo = None
        if os.name == 'nt':
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        verify = subprocess.run([ffmpeg_bin, '-version'], capture_output=True, startupinfo=startupinfo)
        if verify.returncode != 0:
            return False, "FFmpeg was extracted but failed verification (`ffmpeg -version`)."

        return True, f"{ffmpeg_bin} (v{version})"
    except Exception as e:
        return False, str(e)
    finally:
        if os.path.exists(tmp_archive):
            try:
                os.remove(tmp_archive)
            except Exception:
                pass


def clear_screen():
    """Clear the console screen"""
    os.system('cls' if os.name == 'nt' else 'clear')


def is_valid_url(url: str) -> bool:
    """Check if a string is a valid URL"""
    try:
        result = urlparse(url)
        return all([result.scheme, result.netloc])
    except Exception:
        return False


# ============================================================================
# PROGRESS UTILITIES
# ============================================================================

class ProgressTracker:
    """Track download/operation progress"""
    
    def __init__(self, total: int = 0, description: str = ""):
        self.total = total
        self.current = 0
        self.description = description
        self.start_time = time.time()
        self.last_update = 0
        self.update_interval = 0.5
    
    def update(self, amount: int = 1) -> None:
        self.current += amount
    
    def set_progress(self, current: int) -> None:
        self.current = current
    
    @property
    def percentage(self) -> float:
        if self.total <= 0:
            return 0.0
        return min(100.0, (self.current / self.total) * 100)
    
    @property
    def elapsed(self) -> float:
        return time.time() - self.start_time
    
    @property
    def speed(self) -> float:
        elapsed = self.elapsed
        if elapsed <= 0:
            return 0.0
        return self.current / elapsed
    
    @property
    def eta(self) -> float:
        if self.speed <= 0 or self.current >= self.total:
            return 0.0
        remaining = self.total - self.current
        return remaining / self.speed
    
    def get_progress_bar(self, width: int = 40) -> str:
        filled = int(width * self.percentage / 100)
        bar = '█' * filled + '░' * (width - filled)
        return f"[{bar}] {self.percentage:.1f}%"
    
    def should_update_display(self) -> bool:
        now = time.time()
        if now - self.last_update >= self.update_interval:
            self.last_update = now
            return True
        return False
    
    def get_status_line(self) -> str:
        bar = self.get_progress_bar()
        speed_str = format_size(self.speed) + "/s" if self.speed > 0 else "---"
        eta_str = format_duration(self.eta, compact=True) if self.eta > 0 else "--"
        return f"{bar} | {speed_str} | ETA: {eta_str}"


# ============================================================================
# NETWORK RESILIENCE & DISCONNECT WATCHDOG
# ============================================================================

def is_internet_available(
    hosts: Tuple[Tuple[str, int], ...] = (
        ("1.1.1.1", 53),
        ("8.8.8.8", 53),
        ("1.0.0.1", 53),
        ("8.8.4.4", 53),
    ),
    timeout: float = 1.5,
) -> bool:
    """
    Fast socket-level probe to check internet connectivity.
    Probes public Anycast DNS servers (Cloudflare / Google) on port 53 directly by IP,
    bypassing OS DNS resolution so it won't hang when local DNS is dead.
    """
    for host, port in hosts:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(timeout)
            s.connect((host, port))
            s.close()
            return True
        except (socket.timeout, OSError):
            continue
    return False


def is_network_error(exc: Optional[BaseException]) -> bool:
    """
    Determine if an exception is caused by an internet cut, socket timeout,
    connection reset, DNS lookup failure, or CDN reachability drop.
    """
    if exc is None:
        return False

    from urllib.error import URLError
    network_exc_types = (
        ConnectionError, ConnectionResetError, ConnectionAbortedError, ConnectionRefusedError,
        TimeoutError, socket.timeout, socket.gaierror, socket.herror, URLError
    )
    if isinstance(exc, network_exc_types):
        return True

    err_str = str(exc).lower()
    net_keywords = (
        "connection", "network", "offline", "socket", "timeout", "timed out",
        "name resolution", "getaddrinfo", "econnreset", "econnrefused", "enotfound",
        "winerror 10054", "winerror 10053", "winerror 10060", "winerror 10061", "winerror 10065",
        "temporary failure in name resolution", "nodename nor servname provided",
        "remote end closed connection", "curl: (28)", "curl: (7)", "curl: (6)",
        "curl: (55)", "curl: (56)", "tls connect error", "broken pipe",
        "max retries exceeded", "failed to establish a new connection",
        "read timed out", "connection reset", "network is unreachable",
        "host is unreachable", "unable to connect", "service unavailable",
    )
    return any(kw in err_str for kw in net_keywords)


def safe_print(text: str, end: str = "\n", flush: bool = True):
    """Safely print text handling Windows cp1252 / legacy console encoding."""
    try:
        print(text, end=end, flush=flush)
    except (UnicodeEncodeError, OSError):
        try:
            encoding = getattr(sys.stdout, 'encoding', None) or 'ascii'
            clean_text = text.encode(encoding, errors='replace').decode(encoding, errors='replace')
            print(clean_text, end=end, flush=flush)
        except Exception:
            pass


def wait_for_internet_connection(
    status_callback: Optional[Callable[[str], None]] = None,
    check_interval: float = 2.5,
    stop_event: Optional[threading.Event] = None,
    max_wait_seconds: Optional[int] = None,
    task_name: str = "",
) -> bool:
    """
    Monitors internet connectivity. If disconnected, pauses execution,
    periodically notifies the user/UI, and blocks until connection is restored.
    
    Returns:
        True if connection is online/restored, False if cancelled or max_wait expired.
    """
    if is_internet_available():
        return True

    task_desc = f" ({task_name})" if task_name else ""
    offline_msg = f"[⚠️ OFFLINE] Internet connection lost! Download paused{task_desc}. Waiting to reconnect..."

    logger = get_logger()
    logger.warning(offline_msg)

    if status_callback:
        try:
            status_callback(offline_msg)
        except Exception:
            pass
    else:
        safe_print(f"\n  \033[93m{offline_msg}\033[0m", flush=True)

    start_wait = time.time()
    spinner = ["|", "/", "-", "\\"]
    idx = 0

    while True:
        if stop_event and stop_event.is_set():
            logger.info("Download cancelled by user while waiting for internet reconnection.")
            return False

        if max_wait_seconds and (time.time() - start_wait) > max_wait_seconds:
            logger.error(f"Internet connection did not recover within {max_wait_seconds}s limit.")
            return False

        # Sleep in small increments for prompt cancellation responsiveness
        for _ in range(int(check_interval * 10)):
            if stop_event and stop_event.is_set():
                return False
            time.sleep(0.1)

        idx += 1
        elapsed = int(time.time() - start_wait)
        spin = spinner[idx % len(spinner)]

        if is_internet_available():
            break

        # Periodic status ping
        waiting_status = f"\r  \033[93m[⚠️ OFFLINE]\033[0m Waiting for internet connection... {spin} ({elapsed}s elapsed)"
        if status_callback:
            try:
                status_callback(waiting_status)
            except Exception:
                pass
        else:
            safe_print(waiting_status, end="", flush=True)

    online_msg = f"\n  \033[92m[🌐 ONLINE] Internet connection restored! Resuming download{task_desc}...\033[0m\n"
    logger.info(f"Internet restored after {int(time.time() - start_wait)}s. Resuming download.")

    if status_callback:
        try:
            status_callback(online_msg)
        except Exception:
            pass
    else:
        safe_print(online_msg, flush=True)

    return True


def parse_timestamp(ts: str) -> Optional[float]:
    """Parse 'SS', 'MM:SS', or 'HH:MM:SS' (with optional decimals) into seconds."""
    if not ts or not ts.strip():
        return None
    s = ts.strip()
    parts = s.split(":")
    try:
        if len(parts) == 1:
            val = float(parts[0])
        elif len(parts) == 2:
            val = int(parts[0]) * 60 + float(parts[1])
        elif len(parts) == 3:
            val = int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        else:
            return None
        return val if val >= 0 else None
    except ValueError:
        return None


def parse_clip_range(raw: str) -> Optional[Tuple[float, float]]:
    """Parse 'start-end' timestamp range (e.g. '01:15-02:40') into (start_s, end_s)."""
    if not raw or not raw.strip() or "-" not in raw:
        return None
    start_str, end_str = raw.strip().split("-", 1)
    start_s = parse_timestamp(start_str)
    end_s = parse_timestamp(end_str)
    if start_s is None or end_s is None or end_s <= start_s:
        return None
    return (start_s, end_s)


def format_timestamp_tag(seconds: float) -> str:
    """Format seconds into compact filename-safe tag like '01m15s'."""
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}h{m:02d}m{s:02d}s"
    return f"{m:02d}m{s:02d}s"


if __name__ == "__main__":
    print("Utils Module - Testing")
    print("=" * 50)
    print("Sanitize filename:", sanitize_filename("🎵 Music Video: Special Edition? 🎶.mp4"))
    print("Format size:", format_size(1073741824))
    print("Format duration:", format_duration(3665))
    print("FFmpeg available:", check_ffmpeg())
    print("Done!")
