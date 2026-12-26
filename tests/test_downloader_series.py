import httpx
import pytest

from helpers import Router, api_book, paged, run
from src import config
from src.downloader import YandexBooksDownloader


class TestExtractAuthors:
    @pytest.fixture
    def downloader(self):
        return YandexBooksDownloader()

    @pytest.mark.parametrize("data, expected", [
        ({"authors_objects": [{"name": "Первый"}, {"title": "Второй"}]}, ["Первый", "Второй"]),
        ({"authors": "Иван Иванов,  Пётр Петров "}, ["Иван Иванов", "Пётр Петров"]),
        ({"authors": ["А", {"name": "Б"}]}, ["А", "Б"]),
        ({"authors_objects": [{"name": "А"}], "authors": "А, Б"}, ["А", "Б"]),
        ({"authors_objects": [{"name": "А"}, {"name": "А"}]}, ["А"]),
        ({"authors_objects": [{"name": ""}, "строка"], "authors": ""}, []),
        ({}, []),
    ])
    def test_extract_authors(self, downloader, data, expected):
        assert downloader.extract_authors(data) == expected


class TestApiGet:
    def test_returns_json(self, app, use_api):
        use_api(Router().add("/x", {"ok": 1}))
        assert run(app.downloader.api_get("https://api.test/x")) == {"ok": 1}

    def test_rate_limit_raises(self, app, use_api):
        use_api(Router().add("/x", {}, status=429))
        with pytest.raises(Exception, match="Слишком много запросов"):
            run(app.downloader.api_get("https://api.test/x"))

    @pytest.mark.parametrize("status", [403, 404, 500])
    def test_http_errors_raise(self, app, use_api, status):
        use_api(Router().add("/x", {}, status=status))
        with pytest.raises(httpx.HTTPStatusError):
            run(app.downloader.api_get("https://api.test/x"))


class TestGetPaginatedItems:
    def items(self, *uuids):
        return [{"uuid": u, "title": u} for u in uuids]

    def fetch(self, app, use_api, router, key="books"):
        use_api(router)
        return run(app.downloader.get_paginated_items("https://api.test/list?role=author", key))

    def test_empty_first_page(self, app, use_api):
        router = Router().add("/list", {"books": []})
        assert self.fetch(app, use_api, router) == []
        assert len(router.requests) == 1

    def test_missing_key_is_treated_as_empty(self, app, use_api):
        assert self.fetch(app, use_api, Router().add("/list", {"other": [1]})) == []

    def test_page_parameter_pagination(self, app, use_api):
        def respond(request):
            page = request.url.params.get("page", "1")
            return {"books": {"1": self.items("A", "B"), "2": self.items("C"), "3": []}[page]}

        router = Router().add("/list", respond)
        result = self.fetch(app, use_api, router)
        assert [i["uuid"] for i in result] == ["A", "B", "C"]
        assert [r.url.params.get("page") for r in router.requests] == [None, "2", "3"]

    def test_falls_back_to_offset_when_page_repeats_first_page(self, app, use_api):
        def respond(request):
            offset = request.url.params.get("offset")
            if offset is None:
                return {"books": self.items("A", "B")}
            return {"books": self.items("C") if offset == "50" else []}

        router = Router().add("/list", respond)
        result = self.fetch(app, use_api, router)
        assert [i["uuid"] for i in result] == ["A", "B", "C"]
        assert [r.url.params.get("offset") for r in router.requests if "offset" in r.url.params] == ["50", "100"]

    def test_next_page_link_is_followed_and_relative_links_get_base_url(self, app, use_api):
        def respond(request):
            if request.url.params.get("cursor") == "2":
                return {"books": self.items("C")}
            return {"books": self.items("A", "B"), "next_page": "list?cursor=2"}

        router = Router().add("/list", respond)
        result = self.fetch(app, use_api, router)
        assert [i["uuid"] for i in result] == ["A", "B", "C"]
        assert str(router.requests[1].url).startswith(config.BASE_URL + "/list")

    def test_next_page_loop_stops_on_repeated_items(self, app, use_api):
        router = Router().add("/list", {"books": self.items("A"), "next_page": "list?cursor=2"})
        result = self.fetch(app, use_api, router)
        assert [i["uuid"] for i in result] == ["A"]
        assert len(router.requests) == 2

    def test_http_error_on_second_page_is_swallowed(self, app, use_api):
        calls = []

        def handler(request):
            calls.append(request)
            if "page" in request.url.params:
                return httpx.Response(500, json={})
            return httpx.Response(200, json={"books": self.items("A")})

        result = self.fetch(app, use_api, handler)
        assert [i["uuid"] for i in result] == ["A"]

    def test_duplicates_across_and_within_pages_are_removed(self, app, use_api):
        def respond(request):
            if request.url.params.get("page") == "2":
                return {"books": self.items("B", "C")}
            if "page" in request.url.params:
                return {"books": []}
            return {"books": self.items("A", "B", "A")}

        result = self.fetch(app, use_api, Router().add("/list", respond))
        assert [i["uuid"] for i in result] == ["A", "B", "C"]

    def test_uuid_is_taken_from_wrapper_keys(self, app, use_api):
        items = [{"resource": {"uuid": "R1"}}, {"book": {"uuid": "B1"}}, {"resource": {"uuid": "R1"}}]
        result = self.fetch(app, use_api, Router().add("/list", paged("books", items)))
        assert len(result) == 2

    @pytest.mark.parametrize("items", [
        [{"series": {"uuid": "S1"}}],
        [{"title": "Без uuid"}],
        [{"title": "Без uuid"}, {"series": {"uuid": "S2"}}],
    ])
    def test_items_without_top_level_uuid_do_not_loop_forever(self, app, use_api, items):
        # сервер игнорирует номер страницы и всегда возвращает один и тот же ответ
        def handler(request):
            if len(handler.requests) >= 10:
                return httpx.Response(500, json={})
            handler.requests.append(request)
            return httpx.Response(200, json={"books": items})

        handler.requests = []
        result = self.fetch(app, use_api, handler)
        assert result == items
        assert len(handler.requests) <= 4

    def test_identical_items_without_uuid_are_collapsed_but_different_ones_kept(self, app, use_api):
        items = [{"title": "Одинаковая"}, {"title": "Одинаковая"}, {"title": "Другая"}]
        result = self.fetch(app, use_api, Router().add("/list", paged("books", items)))
        assert result == [{"title": "Одинаковая"}, {"title": "Другая"}]


class TestGetSeriesBooks:
    def get(self, app, use_api, parts):
        use_api(Router().add("/series/S1/parts", paged("parts", parts)))
        return run(app.downloader.get_series_books("S1"))

    def test_fields_of_a_series_book(self, app, use_api):
        parts = [{"resource": api_book("U1", "Книга", False, ("А", "Б")), "resource_type": "audiobook", "position": 3}]
        assert self.get(app, use_api, parts) == [{
            "uuid": "U1",
            "title": "Книга",
            "authors": ["А", "Б"],
            "resource_type": "audiobook",
            "series_position": "03",
            "can_be_read": False,
        }]

    @pytest.mark.parametrize("flag, expected", [(True, True), (False, False), (None, None)])
    def test_can_be_read_is_carried(self, app, use_api, flag, expected):
        parts = [{"resource": api_book("U1", "Книга", flag)}]
        assert self.get(app, use_api, parts)[0]["can_be_read"] is expected

    @pytest.mark.parametrize("key", ["resource", "book", "audiobook", "comicbook"])
    def test_resource_wrappers(self, app, use_api, key):
        assert [b["uuid"] for b in self.get(app, use_api, [{key: api_book("U1", "Книга")}])] == ["U1"]

    def test_parts_without_resource_are_skipped(self, app, use_api):
        parts = [{"position": 1}, {"resource": api_book("U1", "Книга")}]
        assert [b["uuid"] for b in self.get(app, use_api, parts)] == ["U1"]

    def test_position_label_wins_then_position_then_index(self, app, use_api):
        parts = [
            {"resource": api_book("A", "a"), "position_label": "7", "position": 1},
            {"resource": api_book("B", "b"), "position": 120},
            {"resource": api_book("C", "c")},
        ]
        assert [b["series_position"] for b in self.get(app, use_api, parts)] == ["07", "120", "03"]

    def test_defaults(self, app, use_api):
        result = self.get(app, use_api, [{"resource": {"uuid": "U1"}}])
        assert result[0]["title"] == "Неизвестно" and result[0]["resource_type"] == "book"


def test_author_series_url_template():
    url = config.URLS["author_series"].format(uuid="Cz3QRdNl")
    assert url == f"{config.BASE_URL}/authors/Cz3QRdNl/series?role=author&per_page=50"


def test_site_constants():
    assert config.SITE_URL == "https://books.yandex.ru"
    assert config.WEB_USER_AGENT.startswith("Mozilla/5.0")


class TestApiGetReauthorization:
    def test_expired_token_triggers_reauthorization_and_retry(self, app, use_api, monkeypatch, tmp_path):
        import src.auth

        token_file = tmp_path / "token.txt"
        token_file.write_text("old")
        monkeypatch.setattr(src.auth, "get_auth_token", lambda: "new-token")
        monkeypatch.setitem(config.HEADERS, "auth-token", "old")
        statuses = [401, 200]
        requests = []

        def handler(request):
            requests.append(request)
            code = statuses.pop(0)
            return httpx.Response(code, json={"ok": True} if code == 200 else {})

        client = use_api(handler)
        assert run(app.downloader.api_get("https://api.test/x")) == {"ok": True}
        assert len(requests) == 2
        assert not token_file.exists()
        assert client.headers["auth-token"] == "new-token"
        assert config.HEADERS["auth-token"] == "new-token"

    def test_failed_reauthorization_raises_the_401(self, app, use_api, monkeypatch):
        import src.auth

        monkeypatch.setattr(src.auth, "get_auth_token", lambda: "")
        use_api(Router().add("/x", {}, status=401))
        with pytest.raises(httpx.HTTPStatusError):
            run(app.downloader.api_get("https://api.test/x"))


class TestNextPageEdgeCases:
    def items(self, *uuids):
        return [{"uuid": u} for u in uuids]

    def fetch(self, app, use_api, handler):
        use_api(handler)
        return run(app.downloader.get_paginated_items("https://api.test/list", "books"))

    def test_error_while_following_next_page_keeps_collected_items(self, app, use_api):
        def handler(request):
            if request.url.params.get("cursor"):
                return httpx.Response(500, json={})
            return httpx.Response(200, json={"books": self.items("A"), "next_page": "list?cursor=2"})

        assert [i["uuid"] for i in self.fetch(app, use_api, handler)] == ["A"]

    def test_empty_next_page_ends_the_loop(self, app, use_api):
        def handler(request):
            if request.url.params.get("cursor"):
                return httpx.Response(200, json={"books": []})
            return httpx.Response(200, json={"books": self.items("A"), "next_page": "list?cursor=2"})

        assert [i["uuid"] for i in self.fetch(app, use_api, handler)] == ["A"]

    def test_absolute_next_page_url_is_used_as_is(self, app, use_api):
        seen = []

        def handler(request):
            seen.append(str(request.url))
            if request.url.params.get("cursor"):
                return httpx.Response(200, json={"books": self.items("B")})
            return httpx.Response(200, json={"books": self.items("A"), "next": "https://other.test/list?cursor=2"})

        assert [i["uuid"] for i in self.fetch(app, use_api, handler)] == ["A", "B"]
        assert seen[1] == "https://other.test/list?cursor=2"
