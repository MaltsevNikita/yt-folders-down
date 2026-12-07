#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Интерактивный загрузчик YouTube: одиночные видео и плейлисты.

Запуск:
    python download_playlist.py                  # спросит ссылку
    python download_playlist.py "https://..."    # сразу к делу
    python download_playlist.py "https://..." --list-only   # только показать состав

Скрипт проверяет доступ к YouTube и предупреждает, если нужен VPN,
затем качает видео по одному, показывая прогресс каждого файла.
"""

from __future__ import annotations

import argparse
import shutil
import socket
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

try:
    import yt_dlp
except ImportError:  # pragma: no cover
    sys.exit(
        "Не найден yt-dlp.\n"
        "Установите зависимости:  pip install -r requirements.txt"
    )

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT = SCRIPT_DIR / "downloads"

YOUTUBE_URL = "https://www.youtube.com/"
INTERNET_URL = "https://www.google.com/"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

BANNER = "=== YouTube Downloader ==="


# --------------------------------------------------------------------------- #
# Консоль и форматирование
# --------------------------------------------------------------------------- #
def setup_console() -> None:
    """Принудительно включаем UTF-8, чтобы русский текст не ломался в cmd."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def human_bytes(num: float | None) -> str:
    if not num:
        return "0 B"
    value = float(num)
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    index = 0
    while value >= 1024 and index < len(units) - 1:
        value /= 1024
        index += 1
    if index == 0:
        return f"{int(value)} {units[index]}"
    return f"{value:.1f} {units[index]}"


def human_clock(seconds: float | None) -> str:
    if not seconds or seconds < 0:
        return "--:--"
    seconds = int(seconds)
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def terminal_width() -> int:
    return max(60, shutil.get_terminal_size(fallback=(100, 24)).columns)


def fit(text: str, limit: int | None = None) -> str:
    width = terminal_width() - 1 if limit is None else limit
    if len(text) <= width:
        return text
    if width <= 3:
        return text[:width]
    return text[: width - 3] + "..."


# --------------------------------------------------------------------------- #
# Проверка доступа к YouTube / VPN
# --------------------------------------------------------------------------- #
def _http_ok(url: str, timeout: float = 8.0) -> bool:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= response.status < 500
    except urllib.error.HTTPError as exc:
        # 4xx — сервер ответил, значит сеть до него есть
        return 400 <= exc.code < 500
    except (urllib.error.URLError, socket.timeout, OSError):
        return False


def check_access() -> str:
    """Возвращает 'ok', 'vpn' (интернет есть, YouTube нет) или 'offline'."""
    if _http_ok(YOUTUBE_URL):
        return "ok"
    if _http_ok(INTERNET_URL):
        return "vpn"
    return "offline"


def ask(prompt: str) -> str | None:
    """input() с защитой от Ctrl+C / закрытого stdin (например, при запуске из IDE)."""
    try:
        return input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()
        return None


def ensure_youtube_access(skip_check: bool = False) -> bool:
    if skip_check:
        return True

    print()
    print("Проверяю доступ к YouTube...", end=" ", flush=True)
    status = check_access()

    if status == "ok":
        print("OK")
        return True

    print("НЕТ ДОСТУПА")
    print()
    if status == "vpn":
        print("  YouTube не отвечает, хотя остальной интернет работает.")
        print("  Скорее всего, нужен VPN: включите его и запустите скрипт снова.")
    else:
        print("  Нет связи ни с YouTube, ни с интернетом.")
        print("  Проверьте подключение к сети / включите VPN.")

    print()
    answer = ask("Продолжить всё равно? [y/N]: ")
    if answer is None:
        return False
    return answer.strip().lower() in {"y", "yes", "д", "да"}


# --------------------------------------------------------------------------- #
# Ссылка и информация о видео/плейлисте
# --------------------------------------------------------------------------- #
def _clean_host(url: str) -> tuple[urllib.parse.ParseResult, str] | None:
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urllib.parse.urlparse(url)
    host = (parsed.netloc or "").lower().split(":")[0]
    for prefix in ("www.", "m."):
        if host.startswith(prefix):
            host = host[len(prefix):]
    return parsed, host


def normalize_url(raw: str) -> tuple[str, str] | None:
    """Возвращает (url, 'playlist'|'video') или None, если ссылка не подходит."""
    url = raw.strip().strip("\"'")
    if not url:
        return None

    cleaned = _clean_host(url)
    if cleaned is None:
        return None
    parsed, host = cleaned
    url = parsed.geturl()

    youtube_hosts = {
        "youtube.com",
        "youtu.be",
        "music.youtube.com",
        "youtube-nocookie.com",
    }
    if host not in youtube_hosts:
        return None

    path = parsed.path or "/"
    query = urllib.parse.parse_qs(parsed.query)

    if "list" in query or path.rstrip("/") == "/playlist":
        return url, "playlist"

    if host == "youtu.be":
        if len(path.strip("/")) > 1:
            return url, "video"
        return None

    segments = [segment for segment in path.split("/") if segment]
    if segments:
        head = "/" + segments[0]
        if head == "/watch" and "v" in query:
            return url, "video"
        if head in {"/shorts", "/live", "/embed", "/v"} and len(segments) >= 2:
            return url, "video"
    return None


def ask_url() -> tuple[str, str] | None:
    attempts = 0
    while attempts < 3:
        attempts += 1
        raw = ask("Введите ссылку на видео или плейлист YouTube: ")
        if raw is None:
            return None
        if raw.strip().lower() in {"q", "quit", "exit", "выход"}:
            return None
        parsed = normalize_url(raw)
        if parsed:
            return parsed
        print("  Это не похоже на ссылку YouTube.")
        print("  Видео   : https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        print("  Плейлист: https://www.youtube.com/playlist?list=PLxxxxxxxxxxxx")
    return None


class SilentLogger:
    """Заглушка для yt-dlp: сообщения не дублируются в stderr."""

    def debug(self, msg: str) -> None:
        pass

    def info(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        pass

    def error(self, msg: str) -> None:
        pass


def fetch_media(url: str, kind: str, extra: dict | None = None) -> dict:
    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": "in_playlist" if kind == "playlist" else False,
        "noplaylist": False,
        "logger": SilentLogger(),
    }
    options.update(extra or {})
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        raise yt_dlp.utils.DownloadError("не удалось получить информацию")
    return info


def is_playlist_info(info: dict) -> bool:
    return "entries" in info and info.get("_type") == "playlist"


def playlist_entries(info: dict) -> list[dict]:
    return [entry for entry in (info.get("entries") or []) if entry]


def build_media(url: str, kind: str, info: dict) -> dict:
    """Приводит ответ yt-dlp к общему виду: kind, url, info, entries."""
    if is_playlist_info(info):
        kind = "playlist"
        entries = playlist_entries(info)
    else:
        kind = "video"
        entries = [info]
    return {
        "kind": kind,
        "url": url,
        "info": info,
        "entries": entries,
        "title": info.get("title") or "Без названия",
    }


def show_media(media: dict) -> None:
    info = media["info"]
    uploader = info.get("uploader") or info.get("channel")
    print()
    if media["kind"] == "playlist":
        print("Плейлист : " + fit(media["title"], terminal_width() - 12))
        if uploader:
            print("Канал    : " + fit(str(uploader), terminal_width() - 12))
        print("Видео    : " + str(len(media["entries"])))
    else:
        print("Видео    : " + fit(media["title"], terminal_width() - 12))
        if uploader:
            print("Канал    : " + fit(str(uploader), terminal_width() - 12))
        duration = info.get("duration")
        if duration:
            print("Длина    : " + human_clock(duration))
    print()


def sanitize_folder_name(name: str, limit: int = 100) -> str:
    cleaned = "".join("_" if ch in '<>:"/\\|?*' or ord(ch) < 32 else ch for ch in name)
    cleaned = cleaned.strip(" .")
    if not cleaned:
        cleaned = "playlist"
    return cleaned[:limit].strip(" .") or "playlist"


# --------------------------------------------------------------------------- #
# Прогресс и логи
# --------------------------------------------------------------------------- #
class ProgressPanel:
    """Рисует заголовок текущего видео и строку прогресса в одной строке."""

    def __init__(self, total: int = 0) -> None:
        self.total = total
        self.errors: list[str] = []
        self.skipped = 0
        self._current_id: str | None = None
        self._counter = 0
        self._line_length = 0
        self._last_render = 0.0

    # -- служебное ---------------------------------------------------------
    def _write_line(self, text: str) -> None:
        text = fit(text)
        padding = max(0, self._line_length - len(text))
        sys.stdout.write("\r" + text + " " * padding)
        self._line_length = len(text)
        sys.stdout.flush()

    def _clear_line(self) -> None:
        if self._line_length:
            sys.stdout.write("\r" + " " * self._line_length + "\r")
            self._line_length = 0
            sys.stdout.flush()

    # -- вывод -------------------------------------------------------------
    def start_video(self, info: dict) -> None:
        self._clear_line()
        self._counter += 1
        index = info.get("playlist_index") or self._counter
        title = info.get("title") or info.get("id") or "видео"
        prefix = f"[{index}/{self.total}] " if self.total else ""
        print(fit(prefix + title))
        self._line_length = 0

    def _progress_text(self, data: dict) -> str:
        downloaded = data.get("downloaded_bytes") or 0
        total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
        parts = ["    "]

        if total:
            percent = downloaded / total * 100
            bar_width = 24
            filled = int(bar_width * percent / 100)
            bar = "[" + "=" * filled + "-" * (bar_width - filled) + "]"
            parts.append(f"{bar} {percent:5.1f}%")
            parts.append(f"{human_bytes(downloaded)}/{human_bytes(total)}")
        else:
            parts.append(f"{human_bytes(downloaded)}")

        speed = data.get("speed")
        if speed:
            parts.append(f"{human_bytes(speed)}/s")
        eta = data.get("eta")
        if eta is not None:
            parts.append(f"ETA {human_clock(eta)}")
        return "  ".join(parts)

    def hook(self, data: dict) -> None:
        info = data.get("info_dict") or {}
        video_id = info.get("id")
        if video_id and video_id != self._current_id:
            self._current_id = video_id
            self.start_video(info)

        status = data.get("status")
        if status == "downloading":
            now = time.monotonic()
            if now - self._last_render < 0.1:
                return
            self._last_render = now
            self._write_line(self._progress_text(data))
        elif status == "finished":
            self._write_line(self._progress_text(data))
            sys.stdout.write("\n")
            sys.stdout.flush()
            self._line_length = 0

    def mark_skipped(self, message: str = "") -> None:
        self.skipped += 1
        name = message.split(" has already been downloaded")[0].strip()
        name = name.replace("[download] ", "")
        if name:
            name = name.replace("\\", "/").rsplit("/", 1)[-1]
            text = "    уже скачано: " + name
        else:
            text = "    уже скачано, пропускаю"
        self._write_line(text)
        sys.stdout.write("\n")
        sys.stdout.flush()
        self._line_length = 0

    # -- сводка ------------------------------------------------------------
    def finish(self, retcode: int | None) -> None:
        self._clear_line()
        print()
        if self.errors:
            print(f"Не удалось скачать ({len(self.errors)}):")
            for error in self.errors[:15]:
                print("  - " + fit(error, terminal_width() - 5))
            if len(self.errors) > 15:
                print(f"  ... и ещё {len(self.errors) - 15}")
        elif retcode:
            print("Загрузка завершилась с ошибками (код %s)." % retcode)
        else:
            print("Все видео скачаны.")
        if self.skipped:
            print(f"Пропущено (уже были на диске): {self.skipped}")


class YdlLogger:
    """Ловит сообщения yt-dlp: ошибки складываем в панель, предупреждения — в список."""

    def __init__(self, panel: ProgressPanel) -> None:
        self.panel = panel
        self.warnings: list[str] = []

    def debug(self, msg: str) -> None:
        if "has already been downloaded" in msg:
            self.panel.mark_skipped(msg)

    def info(self, msg: str) -> None:
        if "has already been downloaded" in msg:
            self.panel.mark_skipped(msg)

    def warning(self, msg: str) -> None:
        text = msg.strip()
        if text.startswith("WARNING:"):
            text = text[len("WARNING:"):].strip()
        if text and text not in self.warnings:
            self.warnings.append(text)

    def error(self, msg: str) -> None:
        text = msg.strip()
        if text.startswith("ERROR:"):
            text = text[len("ERROR:"):].strip()
        self.panel.errors.append(text)


# --------------------------------------------------------------------------- #
# Загрузка
# --------------------------------------------------------------------------- #
def pick_format() -> str:
    if shutil.which("ffmpeg"):
        return "bv*+ba/b"
    print("! ffmpeg не найден: качаю готовый файл (качество обычно до 720p).")
    print("  Для 1080p+ установите ffmpeg и добавьте его в PATH.")
    print()
    return "b"


def build_options(
    outtmpl: str,
    panel: ProgressPanel,
    logger: "YdlLogger",
    extra: dict | None = None,
) -> dict:
    options = {
        "format": pick_format(),
        "outtmpl": outtmpl,
        "ignoreerrors": True,
        "retries": 10,
        "fragment_retries": 10,
        "concurrent_fragment_downloads": 4,
        "continuedl": True,
        "overwrites": False,
        "noprogress": True,
        "quiet": True,
        "no_warnings": False,
        "windowsfilenames": sys.platform == "win32",
        "progress_hooks": [panel.hook],
        "logger": logger,
    }
    options.update(extra or {})
    return options


def download(media: dict, output_dir: Path, extra: dict | None = None) -> int:
    is_playlist = media["kind"] == "playlist"
    if is_playlist:
        folder = sanitize_folder_name(media["title"])
        target = output_dir / folder
        outtmpl = str(target / "%(playlist_index)03d - %(title)s [%(id)s].%(ext)s")
    else:
        target = output_dir
        outtmpl = str(target / "%(title)s [%(id)s].%(ext)s")

    target.mkdir(parents=True, exist_ok=True)
    print("Папка    : " + fit(str(target)))
    print()

    panel = ProgressPanel(total=len(media["entries"]) if is_playlist else 0)
    logger = YdlLogger(panel)
    options = build_options(outtmpl, panel, logger, extra)
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            retcode = ydl.download([media["url"]]) or 0
    except KeyboardInterrupt:
        print()
        print("Остановлено пользователем. Недокачанные файлы (.part) сохранятся.")
        return 130
    panel.finish(retcode)

    if any("javascript runtime" in warning.lower() for warning in logger.warnings):
        print()
        print("Подсказка: на этой машине нет JS-рантайма для yt-dlp (Deno),")
        print("поэтому часть форматов YouTube может быть недоступна.")
        print("Поставьте Deno: https://deno.com — качество/выбор форматов станет полнее.")

    return 0 if not panel.errors else 1


# --------------------------------------------------------------------------- #
# Точка входа
# --------------------------------------------------------------------------- #
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Скачивает видео или плейлист YouTube, показывая прогресс.",
    )
    parser.add_argument(
        "url",
        nargs="?",
        help="ссылка на видео или плейлист; если не указана, скрипт спросит её",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=str(DEFAULT_OUTPUT),
        help=f"папка для загрузок (по умолчанию: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--list-only",
        action="store_true",
        help="показать состав плейлиста/ссылку видео без скачивания",
    )
    parser.add_argument(
        "--no-check",
        action="store_true",
        help="не проверять доступ к YouTube (не спрашивать про VPN)",
    )
    parser.add_argument(
        "--cookies-from-browser",
        metavar="BROWSER",
        help="брать cookies из браузера (chrome, firefox, edge...), "
        "помогает при запросе 'Sign in to confirm you're not a bot'",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    setup_console()
    args = parse_args(argv)

    print(BANNER)

    if not ensure_youtube_access(skip_check=args.no_check):
        print()
        print("Отменено. Включите VPN и запустите снова.")
        return 2

    if args.url:
        parsed = normalize_url(args.url)
        if not parsed:
            print("Это не похоже на ссылку YouTube.")
            print("Видео   : https://www.youtube.com/watch?v=dQw4w9WgXcQ")
            print("Плейлист: https://www.youtube.com/playlist?list=PLxxxxxxxxxxxx")
            return 2
        url, kind = parsed
        print()
    else:
        print()
        parsed = ask_url()
        if not parsed:
            print("Ссылка не получена. Выход.")
            return 2
        url, kind = parsed
        print()

    label = "плейлисте" if kind == "playlist" else "видео"
    extra: dict = {}
    if args.cookies_from_browser:
        extra["cookiesfrombrowser"] = (args.cookies_from_browser.strip().lower(),)
    print(f"Получаю информацию о {label}...")
    try:
        info = fetch_media(url, kind, extra)
    except yt_dlp.utils.DownloadError as exc:
        message = str(exc).strip()
        if message.startswith("ERROR:"):
            message = message[len("ERROR:"):].strip()
        print()
        print("Не удалось прочитать данные: " + fit(message, terminal_width() - 36))
        print("Проверьте ссылку, доступ к видео и подключение/VPN.")
        if "cookies" in message.lower() or "not a bot" in message.lower():
            print("Подсказка: попробуйте --cookies-from-browser chrome")
        return 1

    media = build_media(url, kind, info)
    if not media["entries"]:
        print("В плейлисте нет доступных видео.")
        return 1

    show_media(media)

    if args.list_only:
        if media["kind"] == "playlist":
            for position, entry in enumerate(media["entries"], start=1):
                index = entry.get("playlist_index") or position
                title = entry.get("title") or entry.get("id") or "?"
                print(fit(f"  {index:>3}. {title}"))
        else:
            info = media["info"]
            link = info.get("webpage_url") or media["url"]
            print("  " + fit(str(link)))
        print()
        print("Режим --list-only: ничего не скачивалось.")
        return 0

    answer = ask("Начать загрузку? [Y/n]: ")
    if answer is None:
        print("Отменено.")
        return 0
    if answer.strip().lower() not in {"", "y", "yes", "д", "да"}:
        print("Отменено.")
        return 0

    output_dir = Path(args.output).expanduser().resolve()
    print()
    return download(media, output_dir, extra)


# --------------------------------------------------------------------------- #
# Завершение работы
# --------------------------------------------------------------------------- #
def wait_any_key() -> None:
    """Ждёт любую клавишу (Windows) или Enter (остальные ОС)."""
    try:
        import msvcrt  # только Windows
    except ImportError:
        try:
            input()
        except (EOFError, KeyboardInterrupt):
            pass
        return

    try:
        msvcrt.getch()
    except (KeyboardInterrupt, OSError):
        pass


def finish_and_pause(exit_code: int) -> None:
    """Пишет итог и не даёт окну закрыться, чтобы можно было прочитать сообщение."""
    try:
        interactive = sys.stdin is not None and sys.stdin.isatty()
    except (ValueError, OSError):
        interactive = False
    if not interactive:
        return

    print()
    print("Загрузка завершена." if exit_code == 0 else "Ошибка.")
    print("Нажмите любую клавишу для выхода...", end=" ", flush=True)
    wait_any_key()
    print()


if __name__ == "__main__":
    exit_code = 0
    try:
        exit_code = main() or 0
    except KeyboardInterrupt:
        print("\nПрервано.")
        exit_code = 130
    except Exception:  # noqa: BLE001 - показываем трейсбек и не закрываем окно
        traceback.print_exc()
        exit_code = 1
    finish_and_pause(exit_code)
    sys.exit(exit_code)
