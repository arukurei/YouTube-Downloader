import os
import getpass
import json
import time
import unicodedata

from rich import print
from rich.markup import escape as escape_markup
from rich.progress import Progress, BarColumn, TextColumn, ProgressColumn
from rich.text import Text
from rich.spinner import Spinner
from rich.cells import cell_len

import config
import core


HISTORY_MAX_ITEMS = 3


def _clear_screen():
    os.system('clear' if os.name == 'posix' else 'cls')


def _wait_input():
    try:
        getpass.getpass("\n\033[5mPress Enter to continue \033[0m")
    except (KeyboardInterrupt, EOFError):
        pass
    _clear_screen()


def _get_history_filepath() -> str:
    if os.name == 'nt':
        base = os.environ.get('APPDATA', os.path.expanduser('~'))
    else:
        base = os.path.join(os.path.expanduser('~'), '.config')

    folder = os.path.join(base, 'YTD')
    try:
        os.makedirs(folder, exist_ok=True)
    except Exception:
        folder = os.path.expanduser('~')
    return os.path.join(folder, 'history.json')


def _load_history() -> list:
    filepath = _get_history_filepath()
    if os.path.exists(filepath):
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                data = json.load(f)
                if isinstance(data, list):
                    return [str(p).strip() for p in data if p][:HISTORY_MAX_ITEMS]
        except Exception:
            pass
    return []


def _save_history(new_path: str):
    if not new_path:
        return
    new_path = os.path.abspath(new_path)
    filepath = _get_history_filepath()
    history = _load_history()

    if new_path in history:
        history.remove(new_path)

    history.insert(0, new_path)
    history = history[:HISTORY_MAX_ITEMS]

    tmp_path = filepath + ".tmp"
    try:
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump(history, f, ensure_ascii=False, indent=4)
        os.replace(tmp_path, filepath)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass


def _parse_error(error_msg: str) -> str:
    msg = error_msg or "Error: unknown failure"
    err_lower = msg.lower()

    if "ffmpeg" in err_lower or "ffprobe" in err_lower:
        return "Engine error | FFmpeg is missing"
    elif "yt-dlp is not installed" in err_lower or "yt-dlp is not available" in err_lower:
        return "Setup error | yt-dlp unavailable, check connection"
    elif "sign in" in err_lower or "confirm your age" in err_lower or "age-gated" in err_lower:
        return "Age restricted | Video requires login"
    elif "private" in err_lower:
        return "Private video | This video is private"
    elif "unavailable" in err_lower or "not exist" in err_lower or "404" in err_lower:
        return "Unavailable | Video does not exist"
    elif "country" in err_lower or "geo restriction" in err_lower or "region" in err_lower:
        return "Region locked | Blocked in your country (try VPN)"
    elif "connection" in err_lower or "network" in err_lower or "urlopen" in err_lower or "timeout" in err_lower or "timed out" in err_lower:
        return "Network error | Check connection or try VPN"
    elif "403" in err_lower:
        return "Access blocked | YouTube restricted this request (try VPN)"
    elif "permission" in err_lower or "denied" in err_lower:
        return "Folder restricted | Choose another save path"
    elif "space" in err_lower or "full" in err_lower:
        return "Disk full | Free up space and try again"

    clean_err = msg.replace("Error:", "").strip().split("\n")[0]
    if len(clean_err) > 45:
        clean_err = clean_err[:42] + "..."
    return f"{clean_err} | Try another video"


def _visible_cell_len(markup_text: str) -> int:
    """Возвращает видимую ширину строки в ячейках терминала с учётом Rich-разметки и иероглифов."""
    if not markup_text: return 0
    try:
        return cell_len(Text.from_markup(markup_text).plain)
    except Exception:
        return cell_len(markup_text)


def _draw_box(text: str, border_color: str = "white", title: str = "") -> str:
    """Рисует рамку вокруг текста с корректным выравниванием под CJK-иероглифы и эмодзи."""
    text_len = _visible_cell_len(text)
    title_len = _visible_cell_len(title)

    min_width = max(text_len, title_len + 4) if title else text_len
    padded_text = text + " " * max(0, min_width - text_len)

    if title:
        dashes = max(1, min_width - title_len - 1)
        top = f"[{border_color}]╭─[/{border_color}] {title} [{border_color}]{'─' * dashes}╮[/{border_color}]"
    else:
        top = f"[{border_color}]╭{'─' * (min_width + 2)}╮[/{border_color}]"

    middle = f"[{border_color}]│[/{border_color}] {padded_text} [{border_color}]│[/{border_color}]"
    bottom = f"[{border_color}]╰{'─' * (min_width + 2)}╯[/{border_color}]"

    return f"{top}\n{middle}\n{bottom}"


def _format_info_line(url: str, path: str, max_part_len: int = 25) -> str:
    safe_url = url if url else "..."
    safe_path = path if path else "..."

    if len(safe_url) > max_part_len:
        safe_url = safe_url[:max_part_len - 3] + "..."
    if len(safe_path) > max_part_len:
        safe_path = "..." + safe_path[-(max_part_len - 3):]

    return f"Path: {escape_markup(safe_path)} | Link: {escape_markup(safe_url)}"


def _format_row(prefix: str, text: str, width: int = 40) -> str:
    """Обрезает и выравнивает строку до заданной ширины колонок терминала."""
    cleaned_chars = []
    for char in str(text):
        if char in ("\n", "\r", "\t"):
            cleaned_chars.append(" ")
        elif ord(char) < 32 or ord(char) == 127:
            continue
        else:
            cleaned_chars.append(char)
    text = " ".join("".join(cleaned_chars).split())

    prefix_width = cell_len(prefix)
    max_cell_width = max(0, width - prefix_width)

    if cell_len(text) > max_cell_width:
        target_width = max(0, max_cell_width - 3)
        current_text = ""
        for char in text:
            if cell_len(current_text + char) > target_width: break
            current_text += char
        text = current_text + ("..." if max_cell_width >= 3 else "")

    padding = max(0, max_cell_width - cell_len(text))
    return f"{prefix}{text}{' ' * padding}"


def _normalize_for_compare(name: str) -> str:
    """Приводит имя файла к форме NFC (и casefold на Windows) для точного сравнения Unicode."""
    normalized = unicodedata.normalize("NFC", name)
    return normalized.casefold() if os.name == "nt" else normalized


def _check_file_exists(output_dir: str, raw_title: str, is_audio_only: bool) -> bool:
    """Проверяет точное наличие итогового файла в папке, исключая временные и похожие имена."""
    if not os.path.isdir(output_dir): return False
    clean_title = core.sanitize_filename_basic(raw_title)
    final_ext = ".mp3" if is_audio_only else ".mp4"
    expected_name = _normalize_for_compare(f"{clean_title}{final_ext}")

    try:
        entries = os.listdir(output_dir)
    except OSError:
        return False

    for file in entries:
        if _normalize_for_compare(file) == expected_name: return os.path.isfile(os.path.join(output_dir, file))
    return False


def _validate_url(url: str):
    if url.strip().lower() == "/test":
        return {
            'title': 'System Visualization Test',
            'entries': config.MOCK_TEST_CASES,
            'is_playlist': True,
        }, None

    entries, err = core.extract_info(url)
    if err: return None, err
    if not entries: return None, "Error: No valid videos found"

    is_playlist = len(entries) > 1
    title = None
    if is_playlist: title = entries[0].get('playlist_title') or entries[0].get('playlist') or "Unknown Playlist"

    return {'entries': entries, 'title': title, 'is_playlist': is_playlist}, None


class DynamicIconColumn(ProgressColumn):
    def __init__(self, table_column=None):
        super().__init__(table_column)
        self.spinner = Spinner("dots", style="bold cyan")

    def render(self, task):
        if task.finished:
            return Text("✔ ", style="green")
        return Text.assemble(self.spinner.render(task.elapsed or 0), " ")


def create_solid_bar():
    return Progress(
        DynamicIconColumn(),
        TextColumn("{task.description}"),
        BarColumn(
            bar_width=30,
            style="#2c2a3e",
            complete_style="bold #00f0ff",
            finished_style="bold #a6e3a1"
        ),
        TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
        transient=False,
        refresh_per_second=10
    )


def handle_download(is_audio_only: bool):
    title_text = f"« {'Sound' if is_audio_only else 'Video'} Loader »"

    _clear_screen()
    print(_draw_box(title_text, border_color="blue"))
    print()

    history = _load_history()
    if history:
        print("[#6c7086]Recent paths (enter number to auto-select):[/#6c7086]")
        for idx, item in enumerate(history, 1):
            print(f" [#6c7086][{idx}] {escape_markup(item)}[/#6c7086]")
        print()

    print("[#6c7086](Press Enter on any step to cancel)[/#6c7086]")
    print()

    try:
        raw_path_input = input("Output Path: ").strip()
    except (KeyboardInterrupt, EOFError):
        _clear_screen()
        return

    valid_history_choices = tuple(str(i) for i in range(1, HISTORY_MAX_ITEMS + 1))
    if raw_path_input in valid_history_choices and len(history) >= int(raw_path_input):
        path = history[int(raw_path_input) - 1]
    else:
        path = raw_path_input

    path = path.strip("\"'")
    is_test_path = path.lower() in ("test", "virtual_test_directory")
    if is_test_path:
        path = "Virtual_Test_Directory"

    if not raw_path_input:
        _clear_screen()
        print(_draw_box(title_text, border_color="blue"))
        print()
        info_line = _format_info_line(url="", path=path)
        print(_draw_box(info_line, border_color="yellow", title="[bold yellow]Path Canceled[/bold yellow]"))
        _wait_input()
        return

    if not is_test_path:
        path = os.path.abspath(os.path.expanduser(path))
        if not os.path.isdir(path):
            _clear_screen()
            print(_draw_box(title_text, border_color="blue"))
            print()
            info_line = _format_info_line(url="", path=path)
            print(_draw_box(info_line, border_color="red", title="[bold red]Error: Invalid Path[/bold red]"))
            _wait_input()
            return

    try:
        url = input("Youtube URL: ").strip()
    except (KeyboardInterrupt, EOFError):
        _clear_screen()
        return

    if not url:
        _clear_screen()
        print(_draw_box(title_text, border_color="blue"))
        print()
        info_line = _format_info_line(url=url, path=path)
        print(_draw_box(info_line, border_color="yellow", title="[bold yellow]Link Canceled[/bold yellow]"))
        _wait_input()
        return

    is_test_url = (url.strip().lower() == "/test")
    if is_test_path and not is_test_url:
        _clear_screen()
        print(_draw_box(title_text, border_color="blue"))
        print()
        info_line = _format_info_line(url=url, path=path)
        print(_draw_box(info_line, border_color="red", title="[bold red]Error: Virtual path requires /test URL[/bold red]"))
        _wait_input()
        return

    info, err_msg = _validate_url(url)
    if info is None:
        _clear_screen()
        print(_draw_box(title_text, border_color="blue"))
        print()
        info_line = _format_info_line(url=url, path=path)
        print(_draw_box(info_line, border_color="red", title=f"[bold red]{escape_markup(err_msg or 'Error: Invalid Link')}[/bold red]"))
        _wait_input()
        return

    entries = info['entries']
    is_playlist = info['is_playlist']

    if not is_test_url:
        _save_history(path)

    _clear_screen()
    print(_draw_box(title_text, border_color="blue"))
    print()
    info_line = _format_info_line(url=url, path=path)
    print(_draw_box(info_line, border_color="#a9b2d3"))
    print()

    if is_playlist:
        playlist_title = info.get('title') or "Unknown Playlist"
        print(f"[Playlist] {escape_markup(playlist_title)}")

    s_success = 0
    s_pass = 0
    s_err = 0
    total_files = len(entries)

    icon_pass = "»  "
    icon_error = "✖  "

    for idx, entry in enumerate(entries, start=1):
        v_id = entry.get('id')
        video_url = entry.get('url') or entry.get('webpage_url') or (f"https://www.youtube.com/watch?v={v_id}" if v_id else None)
        raw_title = entry.get('title') or v_id or "Unknown Video"

        prefix = f"[{idx}/{total_files}] " if is_playlist else ""
        safe_title = _format_row(prefix, raw_title)
        escaped_title = escape_markup(safe_title)

        display_url = f"https://youtu.be/{v_id}" if v_id else (entry.get('url') or url)

        if not video_url and not is_test_url:
            print(f"[red]{icon_error}{escaped_title} [Error][/red]")
            print(f"   [#6c7086]├─ Link: {escape_markup(display_url)}[/#6c7086]")
            print("   [#6c7086]└─ Info: Missing URL | Try another video[/#6c7086]")
            s_err += 1
            continue

        if not is_test_url and _check_file_exists(path, raw_title, is_audio_only):
            s_pass += 1
            print(f"[yellow]{icon_pass}{escaped_title} [File Exist][/yellow]")
            continue

        progress = None
        task_id = None
        download_started = False

        def update_progress(status, pct):
            nonlocal progress, task_id, download_started
            if status == 'downloading':
                if not download_started:
                    download_started = True
                    progress = create_solid_bar()
                    progress.start()
                    task_id = progress.add_task(escaped_title, total=100)
                if progress:
                    progress.update(task_id, completed=pct)
            elif status == 'finished':
                if progress:
                    progress.update(task_id, completed=100)

        try:
            if is_test_url:
                mock_res = entry.get("mock_res") or "Error: missing mock_res"
                if mock_res == "Success":
                    for pct in range(0, 101, 25):
                        update_progress('downloading', pct)
                        time.sleep(0.12)
                    update_progress('finished', 100)
                    result = "Success"
                elif mock_res == "Pass":
                    time.sleep(0.15)
                    result = "Pass"
                else:
                    time.sleep(0.15)
                    result = mock_res
            else:
                result = core.process_single_item(video_url, path, is_audio_only, progress_callback=update_progress)

            if result == "Success":
                s_success += 1
                if progress:
                    progress.update(task_id, completed=100, description=f"[green]{escaped_title}[/green]")
                    progress.stop()
                    progress = None
                else:
                    print(f"[green]✔  {escaped_title}[/green]")
            elif result == "Pass":
                s_pass += 1
                if progress:
                    progress.stop()
                    progress = None
                print(f"[yellow]{icon_pass}{escaped_title} [File Exist][/yellow]")
            else:
                s_err += 1
                if progress:
                    progress.stop()
                    progress = None

                short_reason = _parse_error(result)
                print(f"[red]{icon_error}{escaped_title} [Error][/red]")
                print(f"   [#6c7086]├─ Link: {escape_markup(display_url)}[/#6c7086]")
                print(f"   [#6c7086]└─ Info: {escape_markup(short_reason)}[/#6c7086]")
        finally:
            if progress:
                try:
                    progress.stop()
                except Exception:
                    pass

    stats_text = f"[green]✔ {s_success}[/green] | [yellow]» {s_pass}[/yellow] | [red]✖ {s_err}[/red]"
    print()
    print(_draw_box(stats_text, border_color="blue"))

    _wait_input()