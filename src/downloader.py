import asyncio
import json
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple
from urllib.parse import urljoin

import aiofiles
import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential
from rich.console import Console

from src import config
from src.config import BASE_URL, HEADERS, URLS, MYBOOKS_DIR, MAX_CONCURRENT_DOWNLOADS
from src.utils import sanitize_filename, format_series_position

console = Console()


def _should_retry_exception(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404:
        return False
    return True


class YandexBooksDownloader:
    def __init__(self):
        self.client: Optional[httpx.AsyncClient] = None
        self.download_semaphore = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)
        self.bitrate_mode = "max_bit_rate"
        self.downloaded_edition_uuids: Dict[Path, str] = {}

    async def initialize(self, token: str):
        HEADERS["auth-token"] = token
        self.client = httpx.AsyncClient(
            proxy=config.PROXY,
            headers=HEADERS,
            timeout=httpx.Timeout(120.0),
            follow_redirects=True,
            http2=True,
            verify=False,
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )

    async def close(self):
        if self.client:
            await self.client.aclose()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=5),
        retry=retry_if_exception(_should_retry_exception),
        reraise=True,
    )
    async def api_get(self, url: str) -> dict:
        response = await self.client.get(url)
        if response.status_code == 401:
            console.print("\n[yellow]Токен истёк, требуется повторная авторизация[/yellow]")
            from src.auth import get_auth_token
            token_file = Path("token.txt")
            if token_file.exists():
                token_file.unlink()
            new_token = await asyncio.to_thread(get_auth_token)
            if new_token:
                HEADERS["auth-token"] = new_token
                self.client.headers["auth-token"] = new_token
                response = await self.client.get(url)
        if response.status_code == 429:
            raise Exception("Слишком много запросов")
        response.raise_for_status()
        return response.json()

    @staticmethod
    def _extract_item_uuid(item: dict) -> str:
        res = (
            item.get("resource")
            or item.get("book")
            or item.get("audiobook")
            or item.get("comicbook")
            or item
        )
        return res.get("uuid", "") if isinstance(res, dict) else ""

    def _add_unique_items(self, items: List[dict], all_items: List[dict], seen_uuids: set) -> int:
        added = 0
        for item in items:
            item_key = self._extract_item_uuid(item) or json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
            if item_key in seen_uuids:
                continue
            seen_uuids.add(item_key)
            all_items.append(item)
            added += 1
        return added

    async def get_paginated_items(self, base_url: str, item_key: str, page_size: int = 50) -> List[dict]:
        all_items: List[dict] = []
        seen_uuids = set()
        sep = "&" if "?" in base_url else "?"

        data = await self.api_get(base_url)
        items = data.get(item_key, [])
        if not items:
            return all_items

        self._add_unique_items(items, all_items, seen_uuids)

        next_page = data.get("next_page") or data.get("next")
        if isinstance(next_page, str) and next_page:
            while next_page:
                next_url = next_page if next_page.startswith("http") else f"{BASE_URL}/{next_page.lstrip('/')}"
                try:
                    data = await self.api_get(next_url)
                except Exception:
                    break
                items = data.get(item_key, [])
                if not items:
                    break
                if self._add_unique_items(items, all_items, seen_uuids) == 0:
                    break
                next_page = data.get("next_page") or data.get("next")
            return all_items

        page = 2
        pagination_mode = "page"
        offset = page_size

        while True:
            if pagination_mode == "page":
                url = f"{base_url}{sep}page={page}"
            else:
                url = f"{base_url}{sep}offset={offset}"

            try:
                data = await self.api_get(url)
            except Exception:
                break

            items = data.get(item_key, [])
            if not items:
                break

            added = self._add_unique_items(items, all_items, seen_uuids)

            if added == 0:
                if pagination_mode == "page" and page == 2:
                    pagination_mode = "offset"
                    offset = page_size
                    continue
                break

            if pagination_mode == "page":
                page += 1
            else:
                offset += page_size

        return all_items

    async def download_file(self, url: str, filepath: Path):
        filepath.parent.mkdir(parents=True, exist_ok=True)
        if filepath.exists() and filepath.stat().st_size > 0:
            return

        temp_path = filepath.with_suffix(filepath.suffix + ".part")
        try:
            async with self.client.stream("GET", url) as response:
                response.raise_for_status()
                async with aiofiles.open(temp_path, "wb") as f:
                    async for chunk in response.aiter_bytes(1024 * 512):
                        await f.write(chunk)
            temp_path.replace(filepath)
        except Exception as e:
            if temp_path.exists():
                temp_path.unlink()
            raise e

    async def download_file_sequential(self, url: str, filepath: Path, chunk_size: int = 10 * 1024 * 1024):
        filepath.parent.mkdir(parents=True, exist_ok=True)
        if filepath.exists() and filepath.stat().st_size > 0:
            return

        temp_path = filepath.with_suffix(filepath.suffix + ".part")
        try:
            async with self.client.stream("GET", url) as response:
                response.raise_for_status()
                async with aiofiles.open(temp_path, "wb") as f:
                    async for chunk in response.aiter_bytes(chunk_size):
                        await f.write(chunk)
            temp_path.replace(filepath)
        except Exception as e:
            if temp_path.exists():
                temp_path.unlink()
            raise e

    async def download_file_content(self, url: str) -> bytes:
        response = await self.client.get(url)
        response.raise_for_status()
        return response.content

    def resolve_book_hierarchy(
        self,
        resource: dict,
        metadata: Optional[dict],
        default_author: str,
    ) -> Tuple[str, Optional[str], Optional[str], bool]:
        multi_series_title = resource.get("multi_author_series")
        multi_series_uuid = resource.get("multi_author_series_uuid")
        series_list = metadata.get("series_list", []) if metadata else []

        if multi_series_title:
            subseries = None
            main_series_entry = None
            for s in series_list:
                if not isinstance(s, dict) or not s.get("title"):
                    continue
                s_uuid = s.get("uuid")
                s_title = s.get("title", "")
                if (multi_series_uuid and s_uuid == multi_series_uuid) or s_title.strip().lower() == multi_series_title.strip().lower():
                    main_series_entry = s
                elif subseries is None:
                    subseries = s

            if subseries:
                pos = subseries.get("position_label") or "1"
                return multi_series_title, subseries.get("title"), format_series_position(pos), True

            pos = resource.get("series_position")
            if not pos and main_series_entry:
                raw_pos = main_series_entry.get("position_label") or "1"
                pos = format_series_position(raw_pos)
            return multi_series_title, None, pos, True

        series_name = None
        series_position = None
        if series_list and isinstance(series_list[0], dict):
            first_series = series_list[0]
            series_name = first_series.get("title")
            position = first_series.get("position_label", "1")
            series_position = format_series_position(position)

        return default_author, series_name, series_position, False

    def build_book_path(
        self,
        author_name: str,
        title: str,
        series_name: Optional[str] = None,
        series_position: Optional[str] = None,
        ext: str = "",
        resource_uuid: Optional[str] = None,
        is_series_root: bool = False,
    ) -> Path:
        if not is_series_root:
            author_name = self.format_author_name(author_name)
        root_folder = sanitize_filename(author_name)
        title = sanitize_filename(title)

        if series_name:
            series_name = sanitize_filename(series_name)
            base = MYBOOKS_DIR / root_folder / series_name
            base_filename = f"{series_position} - {title}" if series_position else title
        else:
            base = MYBOOKS_DIR / root_folder
            base_filename = f"{series_position} - {title}" if (is_series_root and series_position) else title

        if not ext:
            return base / base_filename

        edition = 1
        while True:
            filename = base_filename if edition == 1 else f"{base_filename} (издание {edition})"
            candidate_base = base / filename
            final_file = Path(f"{candidate_base}{ext}")

            recorded_uuid = self.downloaded_edition_uuids.get(final_file)
            if recorded_uuid == resource_uuid:
                return candidate_base

            if not final_file.exists() and recorded_uuid is None:
                if resource_uuid:
                    self.downloaded_edition_uuids[final_file] = resource_uuid
                return candidate_base

            edition += 1

    def check_availability(self, info: dict, content_type: str) -> bool:
        resource = info.get(content_type, info)
        can_be_read = resource.get("can_be_read", True)
        return can_be_read is not False

    @staticmethod
    def format_author_name(name: str) -> str:
        parts = name.strip().split()
        if len(parts) == 2:
            return f"{parts[1]} {parts[0]}"
        elif len(parts) == 3:
            return f"{parts[2]} {parts[0]} {parts[1]}"
        return name

    def extract_authors(self, data: dict) -> List[str]:
        authors = []
        for author_obj in data.get("authors_objects", []):
            if isinstance(author_obj, dict):
                name = author_obj.get("name") or author_obj.get("title", "")
                if name and name not in authors:
                    authors.append(name)

        authors_field = data.get("authors", [])
        if isinstance(authors_field, str) and authors_field:
            for author in authors_field.split(","):
                author = author.strip()
                if author and author not in authors:
                    authors.append(author)
        elif isinstance(authors_field, list):
            for author in authors_field:
                name = author.get("name") if isinstance(author, dict) else author
                if name and name not in authors:
                    authors.append(name)

        return authors

    def extract_narrators(self, data: dict) -> List[str]:
        narrators = []
        for narrator_obj in data.get("narrators_objects", []):
            if isinstance(narrator_obj, dict):
                name = narrator_obj.get("name") or narrator_obj.get("title", "")
                if name and name not in narrators:
                    narrators.append(name)

        narrators_field = data.get("narrators", [])
        if isinstance(narrators_field, str) and narrators_field:
            for narrator in narrators_field.split(","):
                narrator = narrator.strip()
                if narrator and narrator not in narrators:
                    narrators.append(narrator)
        elif isinstance(narrators_field, list):
            for narrator in narrators_field:
                name = narrator.get("name") if isinstance(narrator, dict) else narrator
                if name and name not in narrators:
                    narrators.append(name)

        return narrators

    async def get_resource_info(self, uuid: str, content_type: str) -> Tuple[dict, dict]:
        urls = {
            "book": URLS["books_info"].format(uuid=uuid),
            "audiobook": URLS["audiobooks_info"].format(uuid=uuid),
            "comicbook": URLS["comicbooks_info"].format(uuid=uuid),
        }
        url = urls.get(content_type)
        if not url:
            raise ValueError(f"Неизвестный тип содержимого: {content_type}")
        
        info = await self.api_get(url)
        metadata = self.extract_metadata(info, content_type)
        return info, metadata

    def extract_metadata(self, data: dict, content_type: str = "book") -> dict:
        book_data = data.get(content_type, data)

        uuid = book_data.get("uuid", "")
        title = book_data.get("title", "Неизвестно")
        authors = self.extract_authors(data) or self.extract_authors(book_data)
        narrators = self.extract_narrators(data) or self.extract_narrators(book_data)
        annotation = book_data.get("annotation", "")

        EXCLUDED_TOPICS = {"Виртуальный рассказчик", "Аудио"}
        topics = book_data.get("topics", [])
        genres = []
        if isinstance(topics, list):
            for topic in topics:
                if isinstance(topic, dict):
                    name = topic.get("title") or topic.get("name") or ""
                    if name and name not in EXCLUDED_TOPICS:
                        genres.append(name)
                elif isinstance(topic, str) and topic not in EXCLUDED_TOPICS:
                    genres.append(topic)

        publishers_data = book_data.get("publishers", [])
        publishers = []
        if isinstance(publishers_data, list):
            for publisher in publishers_data:
                if isinstance(publisher, dict):
                    name = publisher.get("title") or publisher.get("name") or ""
                    if name:
                        publishers.append(name)
                elif isinstance(publisher, str):
                    publishers.append(publisher)

        series_data = book_data.get("series_list") or data.get("series_list", [])
        series_list = []
        if isinstance(series_data, list):
            for series in series_data:
                if isinstance(series, dict):
                    series_info = {
                        "title": series.get("title", ""),
                        "position_label": series.get("position_label") or series.get("position", ""),
                        "uuid": series.get("uuid", ""),
                    }
                    series_list.append(series_info)

        cover_data = data.get("cover") or book_data.get("cover", {})
        cover_url = None
        if isinstance(cover_data, dict):
            cover_url = cover_data.get("large") or cover_data.get("medium") or cover_data.get("small")

        original_year = book_data.get("original_year")
        owner_catalog_title = book_data.get("owner_catalog_title")
        language = book_data.get("language")
        age_restriction = book_data.get("age_restriction")
        publication_date = book_data.get("publication_date")

        type_url_map = {"book": "books", "audiobook": "audiobooks", "comicbook": "comicbooks"}
        url_type = type_url_map.get(content_type, "books")
        source = f"https://books.yandex.ru/{url_type}/{uuid}"

        metadata = {
            "title": title,
            "authors": authors,
            "narrators": narrators,
            "annotation": annotation,
            "genres": genres,
            "publishers": publishers,
            "series_list": series_list,
            "cover_url": cover_url,
            "uuid": uuid,
            "content_type": content_type,
            "source": source,
            "original_year": original_year,
            "owner_catalog_title": owner_catalog_title,
            "language": language,
            "age_restriction": age_restriction,
            "publication_date": publication_date,
        }

        return metadata

    async def get_series_title(self, series_uuid: str, books: List[dict]) -> str:
        try:
            data = await self.api_get(f"{BASE_URL}/series/{series_uuid}")
            series_obj = data.get("series", data)
            if isinstance(series_obj, dict) and series_obj.get("title"):
                return series_obj["title"]
        except Exception:
            pass

        for b in books:
            b_uuid = b.get("uuid")
            rtype = b.get("resource_type", "book")
            if not b_uuid:
                continue
            try:
                _, meta = await self.get_resource_info(b_uuid, rtype)
                for s in meta.get("series_list", []):
                    if s.get("uuid") == series_uuid and s.get("title"):
                        return s["title"]
                if meta.get("series_list") and meta["series_list"][0].get("title"):
                    return meta["series_list"][0]["title"]
            except Exception:
                continue

        return f"Серия {series_uuid}"

    async def get_series_books(self, series_uuid: str) -> List[dict]:
        url = URLS["series_parts"].format(uuid=series_uuid)
        parts = await self.get_paginated_items(url, "parts")
        
        books = []
        for idx, part in enumerate(parts, start=1):
            resource = part.get("resource") or part.get("book") or part.get("audiobook") or part.get("comicbook")
            if not resource:
                continue
            
            position = part.get("position_label") or part.get("position") or idx
            series_position = format_series_position(position)
            
            books.append({
                "uuid": resource.get("uuid", ""),
                "title": resource.get("title", "Неизвестно"),
                "authors": self.extract_authors(resource),
                "resource_type": part.get("resource_type", "book"),
                "series_position": series_position,
                "can_be_read": resource.get("can_be_read"),
            })
        
        return books