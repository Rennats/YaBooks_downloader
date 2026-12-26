import sys

import pytest

import YaBooks_downloader as yb
from helpers import AUTHOR, Router, api_book, paged, run

SERIES_PAGE = (
    '<a href="/series/taynyy-gorod-p0bIr3WQ">Тайный город</a>'
    '<a href="https://books.yandex.ru/series/obshchaya-vselennaya-UNIVERS1">Общая вселенная</a>'
)


def part(uuid, title, flag=True, authors=(AUTHOR,), rtype="book"):
    return {"resource": api_book(uuid, title, flag, authors), "resource_type": rtype}


@pytest.fixture
def server(app, use_api, site):
    """API с книгами автора и двумя сериями, плюс страница автора на сайте."""
    router = Router()
    router.add("/authors/AUTH/books", paged("books", [
        api_book("LIST_OK", "Время вышло", True),
        api_book("WEQzHm9q", "Кафедра странников", False),
        api_book("IGVHargc", "Ребус Галла", False),
    ]))
    router.add("/authors/AUTH/audiobooks", paged("audiobooks", []))
    router.add("/authors/AUTH/comicbooks", paged("comicbooks", []))
    router.add("/authors/AUTH/series", {"series": []})
    router.add("/series/p0bIr3WQ/parts", paged("parts", [
        part("dhXMR0gt", "Кафедра странников"),
        part("SER_NS", "Ночь Солнца"),
        part("AUD_1", "Ночь Солнца (аудио)", rtype="audiobook"),
    ]))
    router.add("/series/UNIVERS1/parts", paged("parts", [
        part("OTHER", "Чужая книга", authors=("Другой Автор",)),
        part("MINE_U", "Мой рассказ"),
    ]))
    use_api(router)
    site.add("/author/series", SERIES_PAGE)
    return router


class TestProcessAuthor:
    def test_unavailable_editions_are_replaced_and_only_readable_are_downloaded(self, app, out, server, answers, downloads):
        answers.append("1")
        run(app.process_author("AUTH", "vadim-panov-AUTH"))
        assert [uuid for uuid, _ in downloads.calls] == ["LIST_OK", "dhXMR0gt", "SER_NS", "MINE_U"]
        text = out.getvalue()
        assert "Серий автора: 2 (сайт: 2, API: 0)" in text
        assert "Серия 1/2: книг 3, книг автора 3, доступно 3" in text
        assert "Серия 2/2: книг 2, книг автора 1, доступно 1" in text
        assert "1. 📚 EPUB (5 шт., доступно: 4)" in text
        assert "2. 🎧 Аудиокниги (1 шт.)" in text
        assert "Из серий автора добавлено: 4; недоступных дублей убрано: 1" in text

    def test_unavailable_without_replacement_is_listed_in_summary(self, app, out, server, answers, downloads):
        answers.append("1")
        run(app.process_author("AUTH", "vadim-panov-AUTH"))
        text = out.getvalue()
        assert "Ребус Галла   — недоступна" in text
        assert "Готово: 4/5" in text
        assert "Недоступны (нет в каталоге или не входят в подписку): 1" in text
        assert "Кафедра странников   — недоступна" not in text

    def test_series_audiobook_is_offered_in_audio_section(self, app, out, server, answers, downloads, monkeypatch):
        async def audio_ready():
            return True

        monkeypatch.setattr(app, "ensure_audio_ready", audio_ready)
        answers.append("2")
        run(app.process_author("AUTH", "vadim-panov-AUTH"))
        assert downloads.calls == [("AUD_1", "audiobook")]

    def test_audio_without_ffmpeg_downloads_nothing(self, app, server, answers, downloads, monkeypatch):
        async def audio_not_ready():
            return False

        monkeypatch.setattr(app, "ensure_audio_ready", audio_not_ready)
        answers.append("2")
        run(app.process_author("AUTH", "vadim-panov-AUTH"))
        assert downloads.calls == []

    def test_exit_choice(self, app, server, answers, downloads):
        answers.append("0")
        run(app.process_author("AUTH", "vadim-panov-AUTH"))
        assert downloads.calls == []

    def test_site_slug_is_used_for_series_page(self, app, server, site, answers, downloads):
        answers.append("0")
        run(app.process_author("AUTH", "vadim-panov-AUTH"))
        assert str(site.requests[0].url) == "https://books.yandex.ru/authors/vadim-panov-AUTH/author/series"

    def test_slug_defaults_to_uuid(self, app, server, site, answers, downloads):
        answers.append("0")
        run(app.process_author("AUTH"))
        assert str(site.requests[0].url) == "https://books.yandex.ru/authors/AUTH/author/series"

    def test_site_failure_falls_back_to_api_series(self, app, out, server, site, answers, downloads):
        site.routes.clear()
        site.add("/author/series", "captcha", status=403)
        server.routes.insert(0, ("/authors/AUTH/series", {"series": [{"uuid": "p0bIr3WQ"}]}, 200))
        answers.append("1")
        run(app.process_author("AUTH", "vadim-panov-AUTH"))
        assert "сайт: ошибка (HTTPStatusError), API: 1" in out.getvalue()
        assert [uuid for uuid, _ in downloads.calls] == ["LIST_OK", "dhXMR0gt", "SER_NS"]

    def test_both_series_sources_down_uses_plain_author_list(self, app, out, server, site, answers, downloads):
        site.routes.clear()
        site.add("/author/series", "captcha", status=403)
        server.routes.insert(0, ("/authors/AUTH/series", {}, 500))
        answers.append("1")
        run(app.process_author("AUTH", "vadim-panov-AUTH"))
        assert "Серий автора: 0" in out.getvalue()
        assert "1. 📚 EPUB (3 шт., доступно: 1)" in out.getvalue()
        assert [uuid for uuid, _ in downloads.calls] == ["LIST_OK"]

    def test_no_books_at_all(self, app, out, use_api, site, answers, downloads):
        use_api(Router()
                .add("/authors/AUTH/books", paged("books", []))
                .add("/authors/AUTH/audiobooks", paged("audiobooks", []))
                .add("/authors/AUTH/comicbooks", paged("comicbooks", [])))
        run(app.process_author("AUTH", "slug"))
        assert "Книги автора не найдены" in out.getvalue()
        assert site.requests == []

    def test_one_failing_list_does_not_hide_the_others(self, app, out, use_api, site, answers, downloads):
        use_api(Router()
                .add("/authors/AUTH/books", {}, status=500)
                .add("/authors/AUTH/audiobooks", paged("audiobooks", [api_book("AU1", "Аудио", True)]))
                .add("/authors/AUTH/comicbooks", paged("comicbooks", [])))
        site.add("/author/series", "")
        answers.append("0")
        run(app.process_author("AUTH", "slug"))
        text = out.getvalue()
        assert "Не удалось получить 📚 EPUB" in text
        assert "1. 🎧 Аудиокниги (1 шт.)" in text

    def test_readable_editions_from_different_series_are_all_offered(self, app, out, use_api, site, answers, downloads):
        use_api(Router()
                .add("/authors/AUTH/books", paged("books", [api_book("L1", "Тайный город", True)]))
                .add("/authors/AUTH/audiobooks", paged("audiobooks", []))
                .add("/authors/AUTH/comicbooks", paged("comicbooks", []))
                .add("/authors/AUTH/series", {"series": []})
                .add("/series/p0bIr3WQ/parts", paged("parts", [part("ED2", "Тайный город")]))
                .add("/series/UNIVERS1/parts", paged("parts", [part("ED3", "Тайный город")])))
        site.add("/author/series", SERIES_PAGE)
        answers.append("1")
        run(app.process_author("AUTH", "slug"))
        assert [uuid for uuid, _ in downloads.calls] == ["L1", "ED2", "ED3"]


class TestRunPassesAuthorSlug:
    @pytest.fixture
    def calls(self, app, monkeypatch):
        recorded = []

        async def fake_process_author(uuid, slug=None):
            recorded.append((uuid, slug))

        monkeypatch.setattr(app, "process_author", fake_process_author)
        return recorded

    @pytest.mark.parametrize("url", [
        "https://books.yandex.ru/authors/vadim-panov-Cz3QRdNl",
        "https://books.yandex.ru/authors/vadim-panov-Cz3QRdNl/author/series",
        "https://books.yandex.ru/authors/vadim-panov-Cz3QRdNl/author/books?utm=1",
    ])
    def test_slug_and_uuid_from_author_urls(self, app, calls, out, url):
        run(app.run(url))
        assert calls == [("Cz3QRdNl", "vadim-panov-Cz3QRdNl")]
        assert "Определён тип: автор" in out.getvalue()

    def test_slug_from_command_line_argument(self, app, calls, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["x", "--min_bitrate", "https://books.yandex.ru/authors/vadim-panov-Cz3QRdNl"])
        run(app.run())
        assert calls == [("Cz3QRdNl", "vadim-panov-Cz3QRdNl")]
        assert app.downloader.bitrate_mode == "min_bit_rate"

    def test_bare_uuid_needing_type_lookup_uses_uuid_as_slug(self, app, calls, monkeypatch):
        async def determine(uuid):
            return "authors"

        monkeypatch.setattr(app, "determine_resource_type", determine)
        run(app.run("Cz3QRdNl"))
        assert calls == [("Cz3QRdNl", "Cz3QRdNl")]

    def test_unrecognised_input(self, app, calls, out):
        run(app.run("hello world!"))
        assert calls == []
        assert "Не удалось распознать ссылку или UUID" in out.getvalue()

    def test_other_content_types_are_not_routed_to_author(self, app, calls, monkeypatch):
        seen = []

        async def single(uuid, content_type):
            seen.append((uuid, content_type))

        monkeypatch.setattr(app, "process_single_resource", single)
        run(app.run("https://books.yandex.ru/books/kafedra-strannikov-dhXMR0gt"))
        assert calls == [] and seen == [("dhXMR0gt", "book")]


class TestRunModes:
    def test_interactive_mode_without_input_prints_usage_and_exits(self, app, out, monkeypatch):
        monkeypatch.setattr("builtins.input", lambda prompt="": "")
        run(app.run())
        text = out.getvalue()
        assert "Использование:" in text and "--min_bitrate" in text
        assert "Определён тип" not in text

    def test_usage_warns_when_ffmpeg_is_missing(self, app, out, monkeypatch):
        app.ffmpeg_available = False
        monkeypatch.setattr("builtins.input", lambda prompt="": "")
        run(app.run())
        assert "требуется установка FFmpeg" in out.getvalue()

    def test_interactive_input_is_processed(self, app, monkeypatch):
        seen = []

        async def single(uuid, content_type):
            seen.append((uuid, content_type))

        monkeypatch.setattr(app, "process_single_resource", single)
        monkeypatch.setattr("builtins.input", lambda prompt="": "  https://books.yandex.ru/audiobooks/AbCd1234  ")
        run(app.run())
        assert seen == [("AbCd1234", "audiobook")]

    def test_unknown_resource_type_is_reported(self, app, out, monkeypatch):
        async def determine(uuid):
            return None

        monkeypatch.setattr(app, "determine_resource_type", determine)
        run(app.run("AbCd1234"))
        assert "Не удалось определить тип ресурса" in out.getvalue()

    def test_unsupported_type_is_reported(self, app, out, monkeypatch):
        async def determine(uuid):
            return "podcast"

        monkeypatch.setattr(app, "determine_resource_type", determine)
        run(app.run("AbCd1234"))
        assert "Неподдерживаемый тип: podcast" in out.getvalue()

    def test_series_url_is_routed_to_series(self, app, monkeypatch):
        seen = []

        async def series(uuid):
            seen.append(uuid)

        monkeypatch.setattr(app, "process_series", series)
        run(app.run("https://books.yandex.ru/series/taynyy-gorod-p0bIr3WQ"))
        assert seen == ["p0bIr3WQ"]

    @pytest.mark.parametrize("flag, mode, label", [("--max_bitrate", "max_bit_rate", "максимальное"), ("--min_bitrate", "min_bit_rate", "минимальное")])
    def test_bitrate_flags(self, app, out, monkeypatch, flag, mode, label):
        async def single(uuid, content_type):
            return None

        monkeypatch.setattr(app, "process_single_resource", single)
        monkeypatch.setattr(sys, "argv", ["x", flag, "https://books.yandex.ru/audiobooks/AbCd1234"])
        run(app.run())
        assert app.downloader.bitrate_mode == mode
        assert f"Качество аудио: {label}" in out.getvalue()

    def test_exit_exception_is_handled(self, app, out, monkeypatch):
        async def single(uuid, content_type):
            raise yb.SystemExitException()

        monkeypatch.setattr(app, "process_single_resource", single)
        run(app.run("https://books.yandex.ru/books/AbCd1234"))
        assert "Выход..." in out.getvalue()
