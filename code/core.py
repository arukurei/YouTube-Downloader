import os
import re
import sys
import time
import json
import shutil
import subprocess

from updater import get_ytdlp_binary_path

AUDIO_QUALITY = "192"
OUTPUT_FILENAME_TEMPLATE = "%(title)s.%(ext)s"
EXTRACT_INFO_TIMEOUT = 25
EXTRACT_INFO_RETRIES = 3
DOWNLOAD_RETRIES = 3


def _candidate_runtime_dirs() -> list[str]:
    dirs: list[str] = []
    for getter in (
        lambda: os.path.dirname(os.path.abspath(__file__)),
        lambda: os.path.dirname(sys.executable),
        lambda: os.path.dirname(os.path.abspath(sys.argv[0])),
    ):
        try:
            d = getter()
            if d and d not in dirs:
                dirs.append(d)
        except Exception:
            continue
    return dirs


def _find_ffmpeg() -> "str | None":
    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    for base_dir in _candidate_runtime_dirs():
        candidate = os.path.join(base_dir, exe_name)
        if os.path.isfile(candidate):
            return candidate

    try:
        from portable_ffmpeg import get_ffmpeg
        ffmpeg_path, _ = get_ffmpeg()
        if ffmpeg_path and os.path.isfile(ffmpeg_path):
            return ffmpeg_path
    except Exception:
        pass

    return shutil.which("ffmpeg")


FFMPEG_PATH = _find_ffmpeg()

RETRYABLE_MARKERS = (
    "urlopen error", "timed out", "timeout", "connection reset",
    "connection aborted", "connection refused", "temporary failure",
    "network is unreachable", "remote end closed", "reset by peer",
    "http error 500", "http error 502", "http error 503", "http error 429",
    "econnreset", "ebusy",
)

_POPEN_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
_TEMP_FILE_RE = re.compile(r"\.(?:part|ytdl|webp|jpg|jpeg|png|info\.json|f\d+\.[^.]+|temp\.[^.]+)$", re.IGNORECASE)


def _build_subprocess_env() -> dict[str, str]:
    """Собирает окружение для подпроцессов с принудительным UTF-8 и путями к утилитам."""
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    extra_dirs = [d for d in _candidate_runtime_dirs() if os.path.isdir(d)]
    if extra_dirs: env["PATH"] = os.pathsep.join(extra_dirs + [env.get("PATH", "")])
    return env


def _is_retryable(text: str) -> bool:
    low = (text or "").lower()
    return any(marker in low for marker in RETRYABLE_MARKERS)


def _last_meaningful_line(text: str) -> str:
    if not text: return "Error: unknown yt-dlp failure"
    lines = [l.strip() for l in text.strip().splitlines() if l.strip()]
    if not lines: return "Error: unknown yt-dlp failure"
    line = lines[-1]
    return line if line.lower().startswith("error") else f"Error: {line}"


def _run_capture(args: list[str], timeout=None):
    ytdlp_path = get_ytdlp_binary_path()
    if not ytdlp_path or not os.path.exists(ytdlp_path): return 127, "", "Error: yt-dlp is not installed or unavailable"
    try:
        proc = subprocess.run(
            [ytdlp_path] + args,
            capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=timeout, creationflags=_POPEN_FLAGS,
            env=_build_subprocess_env(),
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        return 1, "", "Error: operation timed out"
    except Exception as e:
        return 1, "", f"Error: {e}"


def _terminate_process(proc: subprocess.Popen) -> None:
    """Принудительно завершает дочерний процесс и закрывает pipe вывода."""
    try:
        if proc.poll() is None: proc.kill()
    except Exception:
        pass
    try:
        if proc.stdout: proc.stdout.close()
    except Exception:
        pass
    try:
        proc.wait(timeout=3)
    except Exception:
        pass


def _run_streaming(args: list[str], on_line, timeout=None):
    """Запускает yt-dlp с построчным чтением вывода и корректной остановкой по Ctrl+C."""
    ytdlp_path = get_ytdlp_binary_path()
    if not ytdlp_path or not os.path.exists(ytdlp_path): return 127, "Error: yt-dlp is not installed or unavailable"

    output_lines = []
    try:
        proc = subprocess.Popen(
            [ytdlp_path] + args,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            bufsize=1, creationflags=_POPEN_FLAGS, env=_build_subprocess_env(),
        )
    except Exception as e:
        return 1, f"Error: {e}"

    start = time.time()
    try:
        while True:
            line = proc.stdout.readline()
            if line:
                clean = line.rstrip("\n")
                output_lines.append(clean)
                on_line(clean)
                continue
            if proc.poll() is not None: break
            if timeout and (time.time() - start) > timeout:
                _terminate_process(proc)
                return 1, "Error: operation timed out (stalled download)"
    except KeyboardInterrupt:
        _terminate_process(proc)
        raise
    except Exception as e:
        _terminate_process(proc)
        return 1, f"Error: {e}"

    return proc.returncode, "\n".join(output_lines)


def extract_info(url: str, timeout: int = EXTRACT_INFO_TIMEOUT, retries: int = EXTRACT_INFO_RETRIES):
    args = [
        "--flat-playlist", "--dump-json", "--no-warnings",
        "--ignore-no-formats-error", "--no-check-certificates",
        "--", url,
    ]

    last_err = "Error: unknown failure"
    for attempt in range(retries):
        rc, out, err = _run_capture(args, timeout=timeout)

        if rc == 0 and out.strip():
            entries = []
            for line in out.strip().splitlines():
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            if entries:
                return entries, None
            return None, "Error: no valid videos found"

        last_err = _last_meaningful_line(err or out)
        if not _is_retryable(last_err) or attempt == retries - 1:
            break
        time.sleep(1.5 * (attempt + 1))

    return None, last_err


def process_single_item(url: str, output_dir: str, is_audio_only: bool, progress_callback=None, retries: int = DOWNLOAD_RETRIES):
    """Скачивает один ролик или аудио с повторами, страховкой от дублей и уборкой при Ctrl+C."""
    outtmpl = os.path.join(output_dir, OUTPUT_FILENAME_TEMPLATE)

    args = [
        "--newline", "--no-warnings", "--no-check-certificates",
        "--windows-filenames",
        "-o", outtmpl,
        "--embed-thumbnail", "--add-metadata",
        "--progress-template",
        "download:__PROG__ %(progress.downloaded_bytes)s %(progress.total_bytes)s",
    ]
    if FFMPEG_PATH: args += ["--ffmpeg-location", FFMPEG_PATH]

    if is_audio_only:
        args += ["-f", "bestaudio/best", "-x", "--audio-format", "mp3", "--audio-quality", AUDIO_QUALITY]
    else:
        args += ["-f", "bestvideo+bestaudio/best", "--merge-output-format", "mp4"]

    args += ["--", url]

    destination_holder = [None]
    already_downloaded_holder = [False]

    def parse_progress_line(line: str):
        if line.startswith("[download] Destination:"):
            destination_holder[0] = line.split("Destination:", 1)[1].strip()
            return
        if line.startswith("[download] ") and line.rstrip().endswith("has already been downloaded"):
            already_downloaded_holder[0] = True
            return
        if not line.startswith("__PROG__"): return
        parts = line.split()
        try:
            downloaded = float(parts[1]) if len(parts) > 1 and parts[1] != "NA" else 0.0
            total = float(parts[2]) if len(parts) > 2 and parts[2] != "NA" else 0.0
        except (ValueError, IndexError):
            downloaded, total = 0.0, 0.0
        if progress_callback:
            pct = min(100.0, (downloaded / total) * 100) if total > 0 else 0.0
            progress_callback("downloading", pct)

    last_err = "Error: unknown failure"
    try:
        for attempt in range(retries):
            already_downloaded_holder[0] = False
            rc, err_tail = _run_streaming(args, on_line=parse_progress_line, timeout=None)

            if rc == 0:
                if already_downloaded_holder[0]: return "Pass"
                if progress_callback: progress_callback("finished", 100)
                return "Success"

            last_err = _last_meaningful_line(err_tail)
            if not _is_retryable(last_err) or attempt == retries - 1: break
            time.sleep(2.0 * (attempt + 1))
    except KeyboardInterrupt:
        _cleanup_leftovers(output_dir, destination_holder[0], is_audio_only)
        raise

    _cleanup_leftovers(output_dir, destination_holder[0], is_audio_only)
    return last_err


def _cleanup_leftovers(output_dir: str, destination_path: "str | None", is_audio_only: bool):
    if not destination_path or not os.path.isdir(output_dir):
        return
    try:
        base_name, _ = os.path.splitext(os.path.basename(destination_path))
        final_ext = ".mp3" if is_audio_only else ".mp4"
        for file in os.listdir(output_dir):
            if not file.startswith(f"{base_name}."):
                continue
            if file.endswith(final_ext) and not _TEMP_FILE_RE.search(file):
                continue
            if _TEMP_FILE_RE.search(file) or ".part" in file:
                try:
                    os.remove(os.path.join(output_dir, file))
                except Exception:
                    pass
    except Exception:
        pass


_FULLWIDTH_REPLACEMENTS = {
    "/": "\u29f8",
    "\\": "\u29f9",
}
_FORBIDDEN_WIN_CHARS = set('"*:<>?|/\\')


def sanitize_filename_basic(name: str) -> str:
    """Очищает имя файла по правилам yt-dlp (--windows-filenames), сохраняя любой Unicode."""
    if not name: return "_"

    parts: list[str] = []
    for char in str(name):
        if char == "\n":
            # Маркер \0 нужен, чтобы схлопнуть подряд идущие переносы строк так же, как yt-dlp.
            parts.append("\0 ")
        elif char in _FORBIDDEN_WIN_CHARS:
            parts.append(_FULLWIDTH_REPLACEMENTS.get(char, chr(ord(char) + 0xFEE0)))
        elif ord(char) < 32 or ord(char) == 127:
            continue
        else:
            parts.append(char)

    result = "".join(parts)
    result = re.sub(r"(\0.)(?:(?=\1)..)+", r"\1", result)
    result = result.replace("\0", "").strip(". ")
    return result or "_"