import httpx
import pytest

import YaBooks_downloader as yb
from helpers import AUTHOR, Router, book, run

REAL_SERIES = [
    ("germetikon", "UlacJpgD"), ("taynyy-gorod", "lUQ3pzam"), ("feliks-verbin", "wWlBrVBb"),
    ("taynyy-gorod", "p0bIr3WQ"), ("neprevzoydennye", "YdA968gk"), ("feliks-verbin", "RyQD73Ws"),
    ("neprevzoydennye", "kSNM9L1I"), ("la-mystique-de-moscou", "nuAuz7BC"), ("chuzhie-igry", "HYT8Z5eR"),
    ("zandr", "q2JPYsJv"),
]
parse = yb.YaBooksApp._parse_series_links


def const(value):
    async def fn(*args, **kwargs):
        return value
    return fn


def failing(exc):
    async def fn(*args, **kwargs):
        raise exc
    return fn


class TestParseSeriesLinks:
    def test_absolute_and_relative_links_in_page_order(self):
        html = "".join(
            f'<a href="https://books.yandex.ru/series/{s}-{u}">x</a>' if i % 2 == 0 else f'<a href="/series/{s}-{u}">x</a>'
            for i, (s, u) in enumerate(REAL_SERIES)
        )
        assert parse(html) == [u for _, u in REAL_SERIES]

    def test_duplicates_are_removed_keeping_first_position(self):
        html = '<a href="/series/a-AAAAAAAA"></a><a href="/series/b-BBBBBBBB"></a><a href="/series/a-AAAAAAAA"></a>'
        assert parse(html) == ["AAAAAAAA", "BBBBBBBB"]

    def test_query_string_and_json_payload_links(self):
        assert parse('"url":"/series/zandr-q2JPYsJv?x=1"') == ["q2JPYsJv"]

    def test_link_without_slug(self):
        assert parse('href="/series/p0bIr3WQ"') == ["p0bIr3WQ"]

    def test_other_links_are_ignored(self):
        html = '<a href="/authors/sergey-lukyanenko-HvBvcEwa"></a><a href="/books/x-abcdefgh"></a>'
        assert parse(html) == []

    @pytest.mark.parametrize("html", ["", "<html></html>", "/series/"])
    def test_pages_without_series(self, html):
        assert parse(html) == []


class TestFetchFromSite:
    PAGE = '<a href="/series/taynyy-gorod-p0bIr3WQ">a</a><a href="/series/zandr-q2JPYsJv">b</a>'

    def test_requests_author_series_page_by_slug(self, app, site):
        site.add("/author/series", self.PAGE)
        assert run(app._fetch_series_uuids_from_site("vadim-panov-Cz3QRdNl")) == ["p0bIr3WQ", "q2JPYsJv"]
        assert str(site.requests[0].url) == "https://books.yandex.ru/authors/vadim-panov-Cz3QRdNl/author/series"

    def test_sends_browser_headers_without_api_token(self, app, site):
        site.add("/author/series", self.PAGE)
        run(app._fetch_series_uuids_from_site("slug"))
        headers = site.requests[0].headers
        assert headers["user-agent"].startswith("Mozilla/5.0")
        assert "ru" in headers["accept-language"]
        assert "auth-token" not in headers

    @pytest.mark.parametrize("status", [403, 404, 500])
    def test_http_errors_are_raised(self, app, site, status):
        site.add("/author/series", "captcha", status=status)
        with pytest.raises(httpx.HTTPStatusError):
            run(app._fetch_series_uuids_from_site("slug"))

    def test_page_without_series_returns_empty_list(self, app, site):
        site.add("/author/series", "<html>пусто</html>")
        assert run(app._fetch_series_uuids_from_site("slug")) == []


class TestFetchFromApi:
    def test_plain_items_wrapped_items_and_duplicates(self, app, use_api):
        router = Router().add("/authors/AUTH/series", {"series": [
            {"uuid": "S1", "title": "Первая"},
            {"series": {"uuid": "S2"}},
            {"uuid": "S1"},
            {"title": "Без uuid"},
        ]})
        use_api(router)
        assert run(app._fetch_series_uuids_from_api("AUTH")) == ["S1", "S2"]

    def test_request_parameters(self, app, use_api):
        router = Router().add("/authors/AUTH/series", {"series": [{"uuid": "S1"}]})
        use_api(router)
        run(app._fetch_series_uuids_from_api("AUTH"))
        first = router.requests[0].url
        assert first.path.endswith("/authors/AUTH/series")
        assert first.params["role"] == "author"
        assert first.params["per_page"] == "50"

    def test_empty_response(self, app, use_api):
        use_api(Router().add("/authors/AUTH/series", {"series": []}))
        assert run(app._fetch_series_uuids_from_api("AUTH")) == []

    def test_http_error_is_raised(self, app, use_api):
        use_api(Router().add("/authors/AUTH/series", {}, status=500))
        with pytest.raises(httpx.HTTPStatusError):
            run(app._fetch_series_uuids_from_api("AUTH"))


class TestGetAuthorSeriesUuids:
    def patch(self, app, monkeypatch, site_result, api_result):
        monkeypatch.setattr(app, "_fetch_series_uuids_from_site", site_result)
        monkeypatch.setattr(app, "_fetch_series_uuids_from_api", api_result)

    def test_union_keeps_site_order_then_api_extras(self, app, out, monkeypatch):
        self.patch(app, monkeypatch, const(["A", "B"]), const(["B", "C"]))
        assert run(app._get_author_series_uuids("uuid", "slug")) == ["A", "B", "C"]
        assert "Серий автора: 3 (сайт: 2, API: 2)" in out.getvalue()

    def test_site_failure_falls_back_to_api(self, app, out, monkeypatch):
        self.patch(app, monkeypatch, failing(httpx.ConnectError("нет сети")), const(["X"]))
        assert run(app._get_author_series_uuids("uuid", "slug")) == ["X"]
        assert "сайт: ошибка (ConnectError), API: 1" in out.getvalue()

    def test_api_failure_falls_back_to_site(self, app, out, monkeypatch):
        self.patch(app, monkeypatch, const(["X"]), failing(RuntimeError("boom")))
        assert run(app._get_author_series_uuids("uuid", "slug")) == ["X"]
        assert "сайт: 1, API: ошибка (RuntimeError)" in out.getvalue()

    def test_both_failures(self, app, out, monkeypatch):
        self.patch(app, monkeypatch, failing(ValueError("a")), failing(KeyError("b")))
        assert run(app._get_author_series_uuids("uuid", "slug")) == []
        assert "Серий автора: 0 (сайт: ошибка (ValueError), API: ошибка (KeyError))" in out.getvalue()

    def test_slug_and_uuid_are_passed_to_the_right_source(self, app, monkeypatch):
        seen = {}

        async def from_site(slug):
            seen["slug"] = slug
            return []

        async def from_api(uuid):
            seen["uuid"] = uuid
            return []

        self.patch(app, monkeypatch, from_site, from_api)
        run(app._get_author_series_uuids("Cz3QRdNl", "vadim-panov-Cz3QRdNl"))
        assert seen == {"slug": "vadim-panov-Cz3QRdNl", "uuid": "Cz3QRdNl"}


class TestGetAuthorSeriesBooks:
    def setup(self, app, monkeypatch, series_uuids, parts):
        monkeypatch.setattr(app, "_get_author_series_uuids", const(series_uuids))
        requested = []

        async def get_series_books(uuid):
            requested.append(uuid)
            result = parts[uuid]
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(app.downloader, "get_series_books", get_series_books)
        return requested

    def part(self, uuid, title, flag=True, authors=(AUTHOR,), rtype="book", position="01"):
        data = book(uuid, title, flag, authors, rtype)
        data["series_position"] = position
        return data

    def test_only_books_of_the_author_are_taken(self, app, monkeypatch):
        parts = {"S": [
            self.part("MINE", "Моя", authors=(AUTHOR,)),
            self.part("CO", "Соавторская", authors=("Другой", AUTHOR)),
            self.part("OTHER", "Чужая", authors=("Другой",)),
            self.part("CASE", "Другой регистр", authors=("ВАДИМ  панов",)),
        ]}
        self.setup(app, monkeypatch, ["S"], parts)
        found = run(app._get_author_series_books("A", "slug", "вадим панов"))
        assert [b["uuid"] for b in found] == ["MINE", "CO", "CASE"]

    def test_result_has_only_listing_fields(self, app, monkeypatch):
        self.setup(app, monkeypatch, ["S"], {"S": [self.part("A", "Книга", flag=False)]})
        found = run(app._get_author_series_books("A", "slug", "вадим панов"))
        assert found == [{"uuid": "A", "title": "Книга", "authors": [AUTHOR], "resource_type": "book", "can_be_read": False}]

    def test_unknown_types_and_missing_uuid_are_skipped(self, app, monkeypatch):
        parts = {"S": [
            self.part("OK", "Книга"),
            self.part("POD", "Подкаст", rtype="podcast"),
            self.part("", "Без uuid"),
            self.part("AUD", "Аудио", rtype="audiobook"),
            self.part("COM", "Комикс", rtype="comicbook"),
        ]}
        self.setup(app, monkeypatch, ["S"], parts)
        found = run(app._get_author_series_books("A", "slug", "вадим панов"))
        assert [b["uuid"] for b in found] == ["OK", "AUD", "COM"]

    def test_all_series_are_requested_in_order(self, app, monkeypatch):
        parts = {"S1": [self.part("A", "a")], "S2": [self.part("B", "b")], "S3": [self.part("C", "c")]}
        requested = self.setup(app, monkeypatch, ["S1", "S2", "S3"], parts)
        found = run(app._get_author_series_books("A", "slug", "вадим панов"))
        assert requested == ["S1", "S2", "S3"]
        assert [b["uuid"] for b in found] == ["A", "B", "C"]

    def test_failing_series_does_not_stop_the_others(self, app, out, monkeypatch):
        parts = {"S1": RuntimeError("нет"), "S2": [self.part("B", "b")]}
        self.setup(app, monkeypatch, ["S1", "S2"], parts)
        found = run(app._get_author_series_books("A", "slug", "вадим панов"))
        assert [b["uuid"] for b in found] == ["B"]
        assert "Серия 1/2: не удалось получить состав" in out.getvalue()

    def test_progress_line_per_series(self, app, out, monkeypatch):
        parts = {"S": [
            self.part("A", "a", flag=True), self.part("B", "b", flag=False),
            self.part("C", "c", authors=("Чужой",)),
        ]}
        self.setup(app, monkeypatch, ["S"], parts)
        run(app._get_author_series_books("A", "slug", "вадим панов"))
        assert "Серия 1/1: книг 3, книг автора 2, доступно 1" in out.getvalue()

    def test_no_series(self, app, monkeypatch):
        self.setup(app, monkeypatch, [], {})
        assert run(app._get_author_series_books("A", "slug", "вадим панов")) == []


class TestAddAuthorSeriesBooks:
    def counts(self, books=None, audio=None):
        def info(items):
            return {"count": len(items), "readable": sum(1 for b in items if b["can_be_read"] is not False),
                    "type_name": "x", "books": items}
        return {"book": info(books or []), "audiobook": info(audio or [])}

    def stub(self, app, monkeypatch, result):
        seen = {}

        async def fake(author_uuid, author_slug, author_key):
            seen.update(uuid=author_uuid, slug=author_slug, key=author_key)
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(app, "_get_author_series_books", fake)
        return seen

    def test_without_author_name_series_are_skipped_with_message(self, app, out, monkeypatch):
        seen = self.stub(app, monkeypatch, [])
        counts = self.counts([book("A", "Книга", True, authors=())])
        run(app._add_author_series_books("U", "slug", counts))
        assert seen == {}
        assert "Имя автора определить не удалось" in out.getvalue()

    def test_author_key_is_taken_from_all_types(self, app, monkeypatch):
        seen = self.stub(app, monkeypatch, [])
        counts = self.counts([], [book("A", "Аудио", True, resource_type="audiobook")])
        run(app._add_author_series_books("U", "slug", counts))
        assert seen == {"uuid": "U", "slug": "slug", "key": "вадим панов"}

    def test_failure_is_reported_and_lists_stay_unchanged(self, app, out, monkeypatch):
        self.stub(app, monkeypatch, RuntimeError("boom"))
        listed = [book("A", "Книга", False)]
        counts = self.counts(listed)
        run(app._add_author_series_books("U", "slug", counts))
        assert "Не удалось получить серии автора: boom" in out.getvalue()
        assert counts["book"]["books"] == listed and counts["book"]["count"] == 1

    def test_replaces_unreadable_and_updates_counters(self, app, out, monkeypatch):
        self.stub(app, monkeypatch, [book("NEW", "Кафедра странников", True), book("EXTRA", "Ночь Солнца", True)])
        counts = self.counts([book("OLD", "Кафедра странников", False), book("KEEP", "Ребус Галла", False)])
        run(app._add_author_series_books("U", "slug", counts))
        info = counts["book"]
        assert [b["uuid"] for b in info["books"]] == ["KEEP", "NEW", "EXTRA"]
        assert info["count"] == 3 and info["readable"] == 2
        assert "Из серий автора добавлено: 2; недоступных дублей убрано: 1" in out.getvalue()

    def test_each_type_gets_only_its_own_books(self, app, monkeypatch):
        self.stub(app, monkeypatch, [
            book("B1", "Книга", True),
            book("A1", "Аудио", True, resource_type="audiobook"),
            book("C1", "Комикс", True, resource_type="comicbook"),
        ])
        counts = self.counts([book("X", "Старая", True)])
        run(app._add_author_series_books("U", "slug", counts))
        assert [b["uuid"] for b in counts["book"]["books"]] == ["X", "B1"]
        assert [b["uuid"] for b in counts["audiobook"]["books"]] == ["A1"]
        assert "comicbook" not in counts

    def test_nothing_new_prints_no_summary_line(self, app, out, monkeypatch):
        self.stub(app, monkeypatch, [book("A", "Книга", True)])
        run(app._add_author_series_books("U", "slug", self.counts([book("A", "Книга", True)])))
        assert "Из серий автора добавлено" not in out.getvalue()

    def test_readable_duplicates_from_series_are_added_for_the_reader_to_choose(self, app, monkeypatch):
        self.stub(app, monkeypatch, [book("ED2", "Тайный город", True)])
        counts = self.counts([book("ED1", "Тайный город", True)])
        run(app._add_author_series_books("U", "slug", counts))
        assert [b["uuid"] for b in counts["book"]["books"]] == ["ED1", "ED2"]
