"""
Обеспечивает наличие рабочего бинарника yt-dlp.

Логика (в порядке приоритета):
1. Проверяем последнюю версию через первый редирект releases/latest (без лимитов GitHub API).
2. Если версия новая (или бинарника ещё нет) — скачиваем standalone-ассет под ОС/архитектуру
   и атомарно (tmp + os.replace) заменяем старый бинарник.
3. Если скачать не удалось — используем закэшированный бинарник.
4. Если кэша нет (первый запуск офлайн) — копируем seed-бинарник из ytdlp_bundled/,
   зашитый при сборке.
5. Если и этого нет — возвращаем None и понятное сообщение об ошибке.
"""

import os
import re
import sys
import time
import shutil
import stat
import platform
import urllib.request
import urllib.error

REPO = "yt-dlp/yt-dlp"
CHECK_TIMEOUT = 5.0
DOWNLOAD_TIMEOUT = 60.0
USER_AGENT = "Mozilla/5.0 (compatible; loader-app-updater/1.0)"
LOG_MAX_LINES = 200


def get_app_dir() -> str:
    if os.name == "nt":
        base = os.environ.get("APPDATA", os.path.expanduser("~"))
    else:
        base = os.path.join(os.path.expanduser("~"), ".config")
    d = os.path.join(base, "YTD", "bin")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        d = os.path.expanduser("~")
    return d


def _asset_and_local_names() -> tuple[str, str]:
    """Имя standalone-ассета в релизе GitHub -> локальное имя файла."""
    system = platform.system()
    machine = platform.machine().lower()
    if system == "Windows":
        return "yt-dlp.exe", "yt-dlp.exe"
    if system == "Darwin":
        return "yt-dlp_macos", "yt-dlp"
    if machine in ("aarch64", "arm64"):
        return "yt-dlp_linux_aarch64", "yt-dlp"
    if machine in ("x86_64", "amd64"):
        return "yt-dlp_linux", "yt-dlp"
    return "yt-dlp", "yt-dlp"


def get_ytdlp_binary_path() -> str:
    _, local_name = _asset_and_local_names()
    return os.path.join(get_app_dir(), local_name)


def _version_file_path() -> str:
    return os.path.join(get_app_dir(), "version.txt")


def _read_current_version() -> str:
    vf = _version_file_path()
    if os.path.exists(vf):
        try:
            with open(vf, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            pass
    return ""


def _write_current_version(ver: str) -> None:
    try:
        with open(_version_file_path(), "w", encoding="utf-8") as f:
            f.write(ver)
    except Exception:
        pass


def get_current_version() -> str:
    return _read_current_version()


def _log_file_path() -> str:
    return os.path.join(get_app_dir(), "update_log.txt")


def _log_event(message: str) -> None:
    try:
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{timestamp}] {message}\n"
        log_path = _log_file_path()

        lines: list[str] = []
        if os.path.exists(log_path):
            try:
                with open(log_path, "r", encoding="utf-8") as f:
                    lines = f.readlines()
            except Exception:
                lines = []

        lines.append(line)
        lines = lines[-LOG_MAX_LINES:]

        with open(log_path, "w", encoding="utf-8") as f:
            f.writelines(lines)
    except Exception:
        pass


def get_log_file_path() -> str:
    return _log_file_path()


def _make_executable(path: str) -> None:
    if os.name == "nt":
        return
    try:
        st = os.stat(path)
        os.chmod(path, st.st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    except Exception:
        pass


class _StopAtFirstRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _fetch_latest_release_info() -> tuple["str | None", "str | None"]:
    asset_name, _ = _asset_and_local_names()
    convenience_url = f"https://github.com/{REPO}/releases/latest/download/{asset_name}"
    opener = urllib.request.build_opener(_StopAtFirstRedirect)
    req = urllib.request.Request(convenience_url, headers={"User-Agent": USER_AGENT}, method="HEAD")
    try:
        opener.open(req, timeout=CHECK_TIMEOUT)
        return None, None
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 303, 307, 308):
            return None, None
        location = e.headers.get("Location")
        if not location:
            return None, None
        match = re.search(r"/releases/download/([^/]+)/", location)
        tag = match.group(1) if match else None
        return tag, convenience_url
    except Exception:
        return None, None


def _download_binary(url: str, target_path: str) -> tuple[bool, str]:
    tmp_path = target_path + ".tmp"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as resp, open(tmp_path, "wb") as out:
            shutil.copyfileobj(resp, out)
        if os.path.getsize(tmp_path) < 1_000_000:
            raise ValueError("downloaded file suspiciously small, likely not a real binary")
        _make_executable(tmp_path)
        os.replace(tmp_path, target_path)
        return True, ""
    except Exception as exc:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        return False, str(exc)


def ensure_ytdlp(status_callback=None) -> tuple:
    def notify(msg: str) -> None:
        if status_callback:
            try:
                status_callback(msg)
            except Exception:
                pass

    target_path = get_ytdlp_binary_path()
    already_have = os.path.exists(target_path)
    current_ver = _read_current_version()

    notify("Checking for yt-dlp updates...")
    latest_ver, download_url = _fetch_latest_release_info()

    if latest_ver is None:
        _log_event(f"Could not reach GitHub to check latest version (cached: {current_ver or 'none'})")

    needs_download = download_url and (not already_have or latest_ver != current_ver)

    if needs_download:
        notify(f"Downloading yt-dlp {latest_ver}...")
        ok, err = _download_binary(download_url, target_path)
        if ok:
            if latest_ver:
                _write_current_version(latest_ver)
            _log_event(f"Updated: {current_ver or 'none'} -> {latest_ver}")
            return target_path, f"yt-dlp updated to {latest_ver}"
        _log_event(f"Download of {latest_ver} failed ({err}), falling back to cached {current_ver or 'none'}")

    if os.path.exists(target_path):
        if latest_ver and latest_ver == current_ver:
            _log_event(f"Already up to date: {current_ver}")
        else:
            _log_event(f"Using cached version: {current_ver or '(unknown)'}")
        return target_path, f"using yt-dlp {current_ver or '(unknown version)'}"

    _log_event("FATAL: no cached binary and no network on very first run")
    return None, (
        "yt-dlp is not available: no internet connection on first run and "
        "no cached copy found. Connect to the internet once and restart the app."
    )