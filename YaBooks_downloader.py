#!/usr/bin/env python3
"""Загрузчик книг с Яндекс.Книги"""
import asyncio
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Optional, List, Tuple

sys.path.insert(0, str(Path(__file__).parent))

import httpx
from rich.console import Console
from rich.markup import escape
from rich.prompt import Prompt
from rich.table import Table

from src import config, settings
from src.config import URLS, HEADERS, TITLE_MAX_LENGTH, MYBOOKS_DIR, DOWNLOAD_RETRY_ATTEMPTS, DOWNLOAD_RETRY_DELAY, SITE_URL, WEB_USER_AGENT
from src.auth import get_auth_token
from src.downloader import YandexBooksDownloader
from src.books import BooksDownloader
from src.audiobooks import AudiobooksDownloader
from src.comics import ComicsDownloader
from src.utils import SystemExitException

console = Console()

TYPE_NAMES_ICON = {"book": "📚 EPUB", "audiobook": "🎧 Аудиокниги", "comicbook": "🎨 Комиксы"}
CONTENT_TYPE_LABELS = {"book": "Книга", "audiobook": "Аудиокнига", "comicbook": "Комикс"}
CONTENT_TYPE_PLURAL = {"book": "книг", "audiobook": "аудиокниг", "comicbook": "комиксов"}
DOWNLOAD_TYPE_NAMES = {"audiobook": "аудиокниги", "book": "книги", "comicbook": "комикса"}
RESOURCE_TYPE_NAMES_RU = {"book": "книга", "audiobook": "аудиокнига", "comicbook": "комикс", "series": "серия", "authors": "автор"}


def pad_title(title: str) -> str:
    if len(title) > TITLE_MAX_LENGTH:
        title = title[:TITLE_MAX_LENGTH-3] + "..."
    return title.ljust(TITLE_MAX_LENGTH)


def pad_number(num: int, total: int) -> str:
    width = len(str(total))
    return f"{num:0{width}d}"


class YaBooksApp:
    def __init__(self):
        MYBOOKS_DIR.mkdir(parents=True, exist_ok=True)
        self.downloader = YandexBooksDownloader()
        self.books = BooksDownloader(self.downloader)
        self.audiobooks = AudiobooksDownloader(self.downloader)
        self.comics = ComicsDownloader(self.downloader)
        self.bitrate_set = False
        self.ffmpeg_available = self._check_ffmpeg_sync()

    @staticmethod
    def _candidate_ffmpeg_dirs() -> List[Path]:
        if sys.platform != "win32":
            return []

        dirs: List[Path] = []
        local_appdata = os.environ.get("LOCALAPPDATA")
        program_data = os.environ.get("PROGRAMDATA")
        user_profile = os.environ.get("USERPROFILE")

        if local_appdata:
            dirs.append(Path(local_appdata) / "Microsoft" / "WinGet" / "Links")
            packages_dir = Path(local_appdata) / "Microsoft" / "WinGet" / "Packages"
            if packages_dir.exists():
                for pkg_dir in packages_dir.glob("Gyan.FFmpeg*"):
                    dirs.extend(pkg_dir.glob("*/bin"))
                    dirs.extend(pkg_dir.glob("bin"))

        if program_data:
            dirs.append(Path(program_data) / "chocolatey" / "bin")

        if user_profile:
            dirs.append(Path(user_profile) / "scoop" / "shims")

        return [d for d in dirs if d.exists()]

    @classmethod
    def _check_ffmpeg_sync(cls) -> bool:
        def _exists(cmd):
            try:
                subprocess.run([cmd, '-version'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                return True
            except (FileNotFoundError, subprocess.CalledProcessError):
                return False

        if _exists('ffmpeg') and _exists('ffprobe'):
            return True

        for directory in cls._candidate_ffmpeg_dirs():
            has_ffmpeg = (directory / "ffmpeg.exe").exists()
            has_ffprobe = (directory / "ffprobe.exe").exists()
            if has_ffmpeg and has_ffprobe:
                os.environ["PATH"] = str(directory) + os.pathsep + os.environ.get("PATH", "")
                if _exists('ffmpeg') and _exists('ffprobe'):
                    return True

        return False

    @staticmethod
    def _print_no_ffmpeg():
        console.print("\n[red]FFmpeg не найден.[/red]")
        console.print("[yellow]Для загрузки аудиокниг необходимо установить FFmpeg.[/yellow]")
        console.print("[yellow]Скачать можно с официального сайта:[/yellow] [link]https://www.ffmpeg.org/download.html[/link]")
        console.print("[yellow]Для Windows 10/11 удобно его установить командой в PowerShell: winget install ffmpeg[/yellow]")
        console.print("[yellow]Установите FFmpeg и повторите запуск скрипта.[/yellow]")

    async def ensure_audio_ready(self) -> bool:
        if not self.ffmpeg_available:
            self._print_no_ffmpeg()
            return False
        if not self.bitrate_set:
            try:
                self.downloader.bitrate_mode = self.audiobooks.ask_bitrate()
                self.bitrate_set = True
            except SystemExitException:
                return False
        return True

    async def initialize(self):
        token = get_auth_token()
        await self.downloader.initialize(token)

    async def close(self):
        await self.downloader.close()

    @staticmethod
    def _extract_uuid_from_slug(raw_id: str) -> str:
        if '-' in raw_id:
            candidate = raw_id.rsplit('-', 1)[-1]
            if 6 <= len(candidate) <= 12:
                return candidate
        return raw_id

    def parse_input_url(self, url: str) -> Tuple[Optional[str], Optional[str]]:
        url = url.strip()
        if '?' in url:
            url = url.split('?')[0]
        url = url.rstrip('/')
        patterns = {
            'authors': r'books\.yandex\.ru/authors/([A-Za-z0-9_-]+)',
            'series': r'books\.yandex\.ru/series/([A-Za-z0-9_-]+)',
            'book': r'books\.yandex\.ru/books/([A-Za-z0-9_-]+)',
            'audiobook': r'books\.yandex\.ru/audiobooks/([A-Za-z0-9_-]+)',
            'comicbook': r'books\.yandex\.ru/comicbooks/([A-Za-z0-9_-]+)',
        }
        for content_type, pattern in patterns.items():
            match = re.search(pattern, url)
            if match:
                return content_type, self._extract_uuid_from_slug(match.group(1))
        if re.match(r'^[A-Za-z0-9_-]+$', url):
            return None, self._extract_uuid_from_slug(url)
        return None, None

    async def determine_resource_type(self, uuid: str) -> Optional[str]:
        tests = [
            ("book", URLS["books_info"].format(uuid=uuid)),
            ("audiobook", URLS["audiobooks_info"].format(uuid=uuid)),
            ("comicbook", URLS["comicbooks_info"].format(uuid=uuid)),
            ("series", URLS["series_parts"].format(uuid=uuid)),
        ]
        for rtype, url in tests:
            try:
                info = await self.downloader.api_get(url)
                if rtype == "series" and info.get("parts") is not None:
                    return "series"
                elif info.get(rtype):
                    return rtype
            except Exception:
                continue
        return None

    async def process_single_resource(self, uuid: str, content_type: str):
        if content_type == "audiobook" and not await self.ensure_audio_ready():
            return

        info, metadata = await self.downloader.get_resource_info(uuid, content_type)
        if not self.downloader.check_availability(info, content_type):
            console.print(f"[red]Пропуск (недоступна):[/red] {metadata.get('title', 'Неизвестно')}")
            return

        resource = {
            "uuid": uuid,
            "resource_type": content_type,
            "title": metadata.get("title", ""),
            "authors": metadata.get("authors", []),
            "series_list": metadata.get("series_list", []),
        }

        series_list = metadata.get("series_list", [])
        title = metadata.get("title", "Неизвестно")
        series_info = ""
        if series_list:
            s = series_list[0]
            if s.get("title"):
                series_info = f" (серия \"{s.get('title', '')}\")"

        console.print(f"\n[cyan]Загрузка {DOWNLOAD_TYPE_NAMES.get(content_type, content_type)}: {title}{series_info}[/cyan]")

        last_exception: Optional[Exception] = None
        for attempt in range(1, DOWNLOAD_RETRY_ATTEMPTS + 1):
            last_exception = None
            try:
                if content_type == "comicbook":
                    ok = await self.comics.download(resource, verbose=True)
                elif content_type == "audiobook":
                    ok = await self.audiobooks.download(resource, metadata, verbose=True)
                else:
                    ok = await self.books.download(resource, metadata, verbose=True)
                if ok:
                    return
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    console.print(f"[red]Пропуск (недоступна: 404):[/red] {title}")
                    return
                last_exception = e
            except Exception as e:
                last_exception = e

            if attempt < DOWNLOAD_RETRY_ATTEMPTS:
                console.print(
                    f"[yellow]Повтор попытки {attempt + 1}/{DOWNLOAD_RETRY_ATTEMPTS}...[/yellow]"
                )
                await asyncio.sleep(DOWNLOAD_RETRY_DELAY)

        if last_exception:
            console.print(f"[red]Ошибка: {last_exception}[/red]")

    @staticmethod
    def _is_unavailable(book: dict) -> bool:
        return book.get("can_be_read") is False

    async def _download_batch(self, items: List[dict], content_type: str, plural: str) -> Tuple[int, List[str], List[str]]:
        label = CONTENT_TYPE_LABELS.get(content_type, "Книга")
        total = len(items)
        succeeded = 0
        failed = []
        unavailable = []

        console.print(f"\n[cyan]Скачивание {plural} ({total} шт.)...[/cyan]")
        for i, book in enumerate(items, 1):
            book_title = book.get('title', 'Неизвестно')
            console.print(f"[cyan]{label} {pad_number(i, total)}/{total}: {book_title}[/cyan]", end='')

            if self._is_unavailable(book):
                console.print("   [yellow]— недоступна[/yellow]")
                unavailable.append(book_title)
                continue

            ok = await self.download_resource(book, content_type)

            if ok:
                succeeded += 1
                if content_type != "audiobook":
                    console.print("   [green]✓[/green]")
            else:
                failed.append(book_title)
        return succeeded, failed, unavailable

    @staticmethod
    def _print_batch_summary(succeeded: int, total: int, failed: List[str], unavailable: List[str]):
        if not failed and not unavailable:
            console.print("[bold green]✓ Все книги скачаны[/bold green]")
            return
        console.print(f"\n[yellow]Готово: {succeeded}/{total}[/yellow]")
        if unavailable:
            console.print(
                f"[yellow]Недоступны (нет в каталоге или не входят в подписку): {len(unavailable)}[/yellow]"
            )
            for title in unavailable:
                console.print(f"  [yellow]—[/yellow] {title}")
        if failed:
            console.print("[yellow]Не удалось скачать:[/yellow]")
            for title in failed:
                console.print(f"  [red]✗[/red] {title}")

    async def process_series(self, series_uuid: str):
        temp_title = ""
        try:
            series_meta_data = await self.downloader.api_get(f"{BASE_URL if 'BASE_URL' in globals() else 'https://api.bookmate.yandex.net/api/v5'}/series/{series_uuid}")
            s_obj = series_meta_data.get("series", series_meta_data)
            if isinstance(s_obj, dict) and s_obj.get("title"):
                temp_title = f"\"{s_obj['title']}\" "
        except Exception:
            pass

        console.print(f"[dim]Получение списка книг серии {temp_title}...[/dim]")
        books = await self.downloader.get_series_books(series_uuid)
        if not books:
            console.print("[red]Книги в серии не найдены[/red]")
            return

        unique_authors = {
            self.downloader.format_author_name(b["authors"][0]).strip().lower()
            for b in books
            if b.get("authors") and b["authors"][0].strip()
        }
        is_multi_author = len(unique_authors) > 1
        if is_multi_author:
            series_title = await self.downloader.get_series_title(series_uuid, books)
            for b in books:
                b["multi_author_series"] = series_title
                b["multi_author_series_uuid"] = series_uuid

        books_by_type = {}
        for book in books:
            rtype = book.get("resource_type")
            if not rtype:
                continue
            books_by_type.setdefault(rtype, []).append(book)
        if not books_by_type:
            console.print("[red]Не удалось определить типы книг[/red]")
            return

        console.print("\n[bold]Состав серии:[/bold]")
        for rtype, items in books_by_type.items():
            console.print(f"  {TYPE_NAMES_ICON.get(rtype, rtype)}: {len(items)} шт.")

        if len(books_by_type) == 1:
            content_type = list(books_by_type.keys())[0]
            filtered = books_by_type[content_type]
            console.print(f"\n[cyan]В серии только {TYPE_NAMES_ICON.get(content_type, content_type)}[/cyan]")
        else:
            choices = []
            display_map = {}
            for i, (rtype, items) in enumerate(books_by_type.items(), 1):
                console.print(f"{i}. {TYPE_NAMES_ICON.get(rtype, rtype)} ({len(items)} шт.)")
                display_map[str(i)] = rtype
                choices.append(str(i))
            console.print("0. Выход")
            choices.append("0")
            selected = Prompt.ask("Выберите тип", choices=choices)
            if selected == "0":
                return
            content_type = display_map[selected]
            filtered = books_by_type[content_type]

        if content_type == "audiobook" and not await self.ensure_audio_ready():
            return

        plural = CONTENT_TYPE_PLURAL.get(content_type, "книг")

        table = Table(title=f"Книги серии ({len(filtered)} шт.)")
        table.add_column("№", justify="right", style="cyan")
        table.add_column("Название", style="green")
        for i, book in enumerate(filtered, 1):
            authors = book.get("authors", [])
            table.add_row(str(i), f"{book.get('series_position', '--')} - {book.get('title', 'Неизвестно')} ({authors[0] if authors else ''})")
        console.print(table)

        console.print("\n[bold]Опции:[/bold]")
        console.print("[yellow]*[/yellow] - скачать всю серию")
        console.print("[yellow]0[/yellow] - выход")
        console.print(f"Или введите номер книги (1-{len(filtered)})")
        selected = Prompt.ask("Выберите")
        if selected == "0":
            return

        if selected == "*":
            succeeded, failed, unavailable = await self._download_batch(filtered, content_type, plural)
            self._print_batch_summary(succeeded, len(filtered), failed, unavailable)
            return

        try:
            index = int(selected) - 1
            if 0 <= index < len(filtered):
                selected_book = filtered[index]
                label = CONTENT_TYPE_LABELS.get(content_type, "Книга")
                console.print(f"[cyan]{label}: {selected_book.get('title', 'Неизвестно')}[/cyan]", end='')
                if self._is_unavailable(selected_book):
                    console.print("   [yellow]— недоступна (нет в каталоге или не входит в подписку)[/yellow]")
                    return
                ok = await self.download_resource(selected_book, content_type)
                if ok and content_type != "audiobook":
                    console.print("   [green]✓[/green]")
            else:
                console.print("[red]Неверный номер книги[/red]")
        except ValueError:
            console.print("[red]Неверный выбор[/red]")

    def _normalize_author_items(self, items: List[dict], content_type: str) -> List[dict]:
        books = []
        seen_uuids = set()
        for item in items:
            resource = item.get("book") or item.get("audiobook") or item.get("comicbook") or item
            res_uuid = resource.get("uuid", "")
            if not res_uuid or res_uuid in seen_uuids:
                continue
            seen_uuids.add(res_uuid)
            books.append({
                "uuid": res_uuid,
                "title": resource.get("title", "Неизвестно"),
                "authors": self.downloader.extract_authors(resource),
                "resource_type": content_type,
                "can_be_read": resource.get("can_be_read"),
            })
        return books

    @staticmethod
    def _text_key(text: str) -> str:
        return " ".join(text.casefold().split())

    @staticmethod
    def _count_readable(books: List[dict]) -> int:
        return sum(1 for b in books if b.get("can_be_read") is not False)

    def _primary_author_key(self, books: List[dict]) -> Optional[str]:
        counts = Counter(self._text_key(b["authors"][0]) for b in books if b.get("authors") and b["authors"][0].strip())
        return counts.most_common(1)[0][0] if counts else None

    @classmethod
    def _parse_series_links(cls, html: str) -> List[str]:
        uuids = []
        for slug in re.findall(r"/series/([A-Za-z0-9_-]+)", html):
            series_uuid = cls._extract_uuid_from_slug(slug)
            if series_uuid not in uuids:
                uuids.append(series_uuid)
        return uuids

    async def _fetch_series_uuids_from_site(self, author_slug: str) -> List[str]:
        url = f"{SITE_URL}/authors/{author_slug}/author/series"
        async with httpx.AsyncClient(
            headers={"User-Agent": WEB_USER_AGENT, "Accept-Language": "ru-RU,ru;q=0.9"},
            timeout=30,
            follow_redirects=True,
            proxy=config.PROXY,
        ) as client:
            response = await client.get(url)
            response.raise_for_status()
        return self._parse_series_links(response.text)

    async def _fetch_series_uuids_from_api(self, author_uuid: str) -> List[str]:
        items = await self.downloader.get_paginated_items(URLS["author_series"].format(uuid=author_uuid), "series")
        uuids = []
        for item in items:
            series = (item.get("series") or item) if isinstance(item, dict) else {}
            series_uuid = series.get("uuid")
            if series_uuid and series_uuid not in uuids:
                uuids.append(series_uuid)
        return uuids

    async def _get_author_series_uuids(self, author_uuid: str, author_slug: str) -> List[str]:
        sources = (
            ("сайт", lambda: self._fetch_series_uuids_from_site(author_slug)),
            ("API", lambda: self._fetch_series_uuids_from_api(author_uuid)),
        )
        uuids = []
        status = []
        for label, fetch in sources:
            try:
                found = await fetch()
                status.append(f"{label}: {len(found)}")
            except Exception as e:
                found = []
                status.append(f"{label}: ошибка ({type(e).__name__})")
            for series_uuid in found:
                if series_uuid not in uuids:
                    uuids.append(series_uuid)
        console.print(f"[dim]Серий автора: {len(uuids)} ({', '.join(status)})[/dim]")
        return uuids

    async def _get_author_series_books(self, author_uuid: str, author_slug: str, author_key: str) -> List[dict]:
        series_uuids = await self._get_author_series_uuids(author_uuid, author_slug)
        total = len(series_uuids)
        found = []
        for i, series_uuid in enumerate(series_uuids, 1):
            try:
                parts = await self.downloader.get_series_books(series_uuid)
            except Exception:
                console.print(f"[dim]  Серия {i}/{total}: не удалось получить состав[/dim]")
                continue
            own = []
            for book in parts:
                if not book.get("uuid") or book.get("resource_type") not in CONTENT_TYPE_LABELS:
                    continue
                if author_key not in {self._text_key(a) for a in book.get("authors", [])}:
                    continue
                own.append({k: book.get(k) for k in ("uuid", "title", "authors", "resource_type", "can_be_read")})
            console.print(
                f"[dim]  Серия {i}/{total}: книг {len(parts)}, книг автора {len(own)}, "
                f"доступно {self._count_readable(own)}[/dim]"
            )
            found.extend(own)
        return found

    def _merge_author_books(self, listed: List[dict], from_series: List[dict]) -> List[dict]:
        merged = []
        seen_uuids = set()
        for book in listed + from_series:
            if book["uuid"] in seen_uuids:
                continue
            seen_uuids.add(book["uuid"])
            merged.append(book)
        readable_titles = {self._text_key(b["title"]) for b in merged if b.get("can_be_read") is not False}
        return [
            b for b in merged
            if b.get("can_be_read") is not False or self._text_key(b["title"]) not in readable_titles
        ]

    async def _add_author_series_books(self, author_uuid: str, author_slug: str, books_count: dict):
        author_key = self._primary_author_key([b for v in books_count.values() for b in v["books"]])
        if not author_key:
            console.print("[dim]Имя автора определить не удалось, серии автора пропущены[/dim]")
            return
        console.print("[dim]Получение серий автора...[/dim]")
        try:
            series_books = await self._get_author_series_books(author_uuid, author_slug, author_key)
        except Exception as e:
            console.print(f"[dim red]Не удалось получить серии автора: {e}[/dim red]")
            return
        added = removed = 0
        for rtype, info in books_count.items():
            extra = [b for b in series_books if b["resource_type"] == rtype]
            if not extra:
                continue
            before = info["books"]
            merged = self._merge_author_books(before, extra)
            added += len({b["uuid"] for b in extra} - {b["uuid"] for b in before})
            removed += len({b["uuid"] for b in before} - {b["uuid"] for b in merged})
            info["books"] = merged
            info["count"] = len(merged)
            info["readable"] = self._count_readable(merged)
        if added or removed:
            console.print(f"[dim]Из серий автора добавлено: {added}; недоступных дублей убрано: {removed}[/dim]")

    async def process_author(self, author_uuid: str, author_slug: Optional[str] = None):
        author_slug = author_slug or author_uuid
        console.print("[dim]Получение списка всех книг автора...[/dim]")
        type_config = {
            "book": ("📚 EPUB", URLS["author_books"].format(uuid=author_uuid), "books"),
            "audiobook": ("🎧 Аудиокниги", URLS["author_audiobooks"].format(uuid=author_uuid), "audiobooks"),
            "comicbook": ("🎨 Комиксы", URLS["author_comicbooks"].format(uuid=author_uuid), "comicbooks"),
        }

        books_count = {}
        for rtype, (name, url, item_key) in type_config.items():
            try:
                items = await self.downloader.get_paginated_items(url, item_key)
                listed = self._normalize_author_items(items, rtype)
                books_count[rtype] = {
                    "count": len(listed),
                    "readable": self._count_readable(listed),
                    "type_name": name,
                    "books": listed,
                }
            except Exception as e:
                console.print(f"[dim red]Не удалось получить {name}: {e}[/dim red]")
                books_count[rtype] = {"count": 0, "readable": 0, "type_name": name, "books": []}

        await self._add_author_series_books(author_uuid, author_slug, books_count)

        total = sum(v["count"] for v in books_count.values())
        if total == 0:
            console.print("[red]Книги автора не найдены[/red]")
            return

        console.print(f"\n[bold]Найдено книг автора: {total}[/bold]")
        choices = []
        display_map = {}
        for i, (rtype, info) in enumerate([(k, v) for k, v in books_count.items() if v["count"] > 0], 1):
            readable_note = f", доступно: {info['readable']}" if info["readable"] != info["count"] else ""
            console.print(f"{i}. {info['type_name']} ({info['count']} шт.{readable_note})")
            display_map[str(i)] = (rtype, info["books"])
            choices.append(str(i))
        console.print("0. Выход")
        choices.append("0")
        selected = Prompt.ask("\n[bold]Выберите тип контента[/bold]", choices=choices)
        if selected == "0":
            return
        content_type, books = display_map[selected]

        if content_type == "audiobook" and not await self.ensure_audio_ready():
            return

        plural = CONTENT_TYPE_PLURAL.get(content_type, "книг")

        succeeded, failed, unavailable = await self._download_batch(books, content_type, plural)
        self._print_batch_summary(succeeded, len(books), failed, unavailable)

    async def _download_once(self, resource: dict, content_type: str) -> bool:
        if content_type == "book":
            return await self.books.download(resource)
        elif content_type == "audiobook":
            return await self.audiobooks.download(resource)
        elif content_type == "comicbook":
            return await self.comics.download(resource)
        else:
            console.print(f"[yellow]Неизвестный тип: {content_type}[/yellow]")
            return False

    async def download_resource(self, resource: dict, content_type: str) -> bool:
        last_exception: Optional[Exception] = None
        for attempt in range(1, DOWNLOAD_RETRY_ATTEMPTS + 1):
            last_exception = None
            try:
                if await self._download_once(resource, content_type):
                    return True
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    console.print("   [red]✗ (недоступна: 404)[/red]")
                    return False
                last_exception = e
                console.print("   [red]✗   (недоступна)[/red]")
            except Exception as e:
                last_exception = e
                console.print("   [red]✗   (недоступна)[/red]")

            if attempt < DOWNLOAD_RETRY_ATTEMPTS:
                title = resource.get("title", "Неизвестно")
                console.print(
                    f"[yellow]  Повтор попытки {attempt + 1}/{DOWNLOAD_RETRY_ATTEMPTS} "
                    f"для \"{title}\"...[/yellow]",
                    end='',
                )
                await asyncio.sleep(DOWNLOAD_RETRY_DELAY)

        if last_exception:
            console.print(f"[red]Ошибка: {last_exception}[/red]")
        return False

    async def run(self, url: Optional[str] = None):
        args = sys.argv[1:]
        url_arg = None
        for arg in args:
            if arg == "--max_bitrate":
                self.downloader.bitrate_mode = "max_bit_rate"
                self.bitrate_set = True
            elif arg == "--min_bitrate":
                self.downloader.bitrate_mode = "min_bit_rate"
                self.bitrate_set = True
            elif not arg.startswith("--"):
                url_arg = arg

        if url:
            value = url
        elif url_arg:
            value = url_arg
        else:
            console.print("[bold]Использование:[/bold] python YaBooks_downloader.py [ПАРАМЕТРЫ] [UUID или ССЫЛКА]\n")
            console.print("[bold]Параметры:[/bold]")
            console.print("  --max_bitrate    Загрузка аудиокниг в максимальном качестве")
            console.print("  --min_bitrate    Загрузка аудиокниг в минимальном качестве")
            console.print("\n[bold]Ссылка может быть на:[/bold]")
            console.print("  книгу        https://books.yandex.ru/books/UUID")
            if self.ffmpeg_available:
                console.print("  аудиокнигу   https://books.yandex.ru/audiobooks/UUID")
            else:
                console.print("  аудиокнигу   https://books.yandex.ru/audiobooks/UUID [red]- требуется установка FFmpeg для загрузки аудиокниг![/red]")
            console.print("  комикс       https://books.yandex.ru/comicbooks/UUID")
            console.print("  серию        https://books.yandrех.ru/series/UUID")
            console.print("  автора       https://books.yandex.ru/authors/UUID")
            console.print("\n[bold]Примеры:[/bold]")
            console.print("  python YaBooks_downloader.py AbCd1234")
            console.print("  python YaBooks_downloader.py --min_bitrate https://books.yandex.ru/audiobooks/AbCd1234")
            console.print("  python YaBooks_downloader.py (интерактивный режим)\n")
            value = input("> ").strip()
            if not value:
                return

        content_type, uuid = self.parse_input_url(value)
        if not uuid:
            console.print("[red]Не удалось распознать ссылку или UUID[/red]")
            return
        if not content_type:
            content_type = await self.determine_resource_type(uuid)
            if not content_type:
                console.print("[red]Не удалось определить тип ресурса[/red]")
                return

        type_name_ru = RESOURCE_TYPE_NAMES_RU.get(content_type, content_type)
        console.print(f"[cyan]Определён тип: {type_name_ru}[/cyan]")
        if self.bitrate_set:
            name = "максимальное" if self.downloader.bitrate_mode == "max_bit_rate" else "минимальное"
            console.print(f"[cyan]Качество аудио: {name}[/cyan]")

        try:
            if content_type == "authors":
                slug_match = re.search(r"authors/([A-Za-z0-9_-]+)", value)
                await self.process_author(uuid, slug_match.group(1) if slug_match else uuid)
            elif content_type == "series":
                await self.process_series(uuid)
            elif content_type in ("book", "audiobook", "comicbook"):
                await self.process_single_resource(uuid, content_type)
            else:
                console.print(f"[red]Неподдерживаемый тип: {content_type}[/red]")
        except SystemExitException:
            console.print("[yellow]Выход...[/yellow]")


def setup_proxy() -> None:
    """Читает настройки прокси из config.ini и применяет их до авторизации и создания HTTP-клиента."""
    try:
        proxy = settings.load_proxy_url()
        if proxy:
            settings.check_proxy_support(proxy)
    except settings.SettingsError as e:
        console.print(f"[red]Ошибка в настройках ({settings.CONFIG_PATH.name}): {escape(str(e))}[/red]")
        sys.exit(1)
    config.set_proxy(proxy)
    if proxy:
        console.print(f"[cyan]Прокси: {settings.mask_proxy(proxy)}[/cyan]")


async def main():
    setup_proxy()
    app = YaBooksApp()
    await app.initialize()
    try:
        await app.run()
    finally:
        await app.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        console.print("\n[yellow]Остановлено пользователем[/yellow]")
    except SystemExitException:
        console.print("[yellow]Выход...[/yellow]")
    except Exception as e:
        console.print(f"\n[red]Критическая ошибка: {e}[/red]")