import pytest

import YaBooks_downloader as yb
from helpers import AUTHOR, book, run

PANOV = "Вадим Панов"


@pytest.mark.parametrize("flag, expected", [(False, True), (True, False), (None, False)])
def test_is_unavailable(flag, expected):
    assert yb.YaBooksApp._is_unavailable({"can_be_read": flag}) is expected


def test_is_unavailable_without_field():
    assert yb.YaBooksApp._is_unavailable({}) is False


@pytest.mark.parametrize("value", [0, "", "false", []])
def test_is_unavailable_only_for_literal_false(value):
    assert yb.YaBooksApp._is_unavailable({"can_be_read": value}) is False


class TestDownloadBatch:
    def test_all_downloaded(self, app, out, downloads):
        items = [book("A", "Первая", True), book("B", "Вторая", True)]
        assert run(app._download_batch(items, "book", "книг")) == (2, [], [])
        assert downloads.calls == [("A", "book"), ("B", "book")]
        text = out.getvalue()
        assert "Скачивание книг (2 шт.)" in text
        assert "Книга 1/2: Первая   ✓" in text
        assert "Книга 2/2: Вторая   ✓" in text

    def test_unavailable_are_skipped_without_download(self, app, out, downloads):
        items = [book("A", "Читаемая", True), book("B", "Нет в каталоге", False), book("C", "Без поля", None)]
        succeeded, failed, unavailable = run(app._download_batch(items, "book", "книг"))
        assert (succeeded, failed, unavailable) == (2, [], ["Нет в каталоге"])
        assert [uuid for uuid, _ in downloads.calls] == ["A", "C"]
        assert "Нет в каталоге   — недоступна" in out.getvalue()

    def test_failed_and_unavailable_are_reported_separately(self, app, downloads):
        downloads.outcomes = {"B": False}
        items = [book("A", "Хорошая", True), book("B", "Сбойная", True), book("C", "Недоступная", False)]
        assert run(app._download_batch(items, "book", "книг")) == (1, ["Сбойная"], ["Недоступная"])

    def test_empty_batch(self, app, downloads):
        assert run(app._download_batch([], "book", "книг")) == (0, [], [])
        assert downloads.calls == []

    def test_all_unavailable_makes_no_download_calls(self, app, downloads):
        items = [book(str(i), f"Книга {i}", False) for i in range(5)]
        assert run(app._download_batch(items, "book", "книг")) == (0, [], [f"Книга {i}" for i in range(5)])
        assert downloads.calls == []

    def test_numbering_is_zero_padded_to_total_width(self, app, out, downloads):
        items = [book(str(i), f"Книга {i}", True) for i in range(1, 11)]
        run(app._download_batch(items, "book", "книг"))
        text = out.getvalue()
        assert "Книга 01/10: Книга 1" in text
        assert "Книга 10/10: Книга 10" in text

    def test_audiobook_label_and_no_check_mark(self, app, out, downloads):
        run(app._download_batch([book("A", "Аудио", True, resource_type="audiobook")], "audiobook", "аудиокниг"))
        text = out.getvalue()
        assert "Аудиокнига 1/1: Аудио" in text
        assert "✓" not in text
        assert downloads.calls == [("A", "audiobook")]

    def test_missing_title_uses_placeholder(self, app, out, downloads):
        run(app._download_batch([{"uuid": "A", "can_be_read": False}], "book", "книг"))
        assert "Неизвестно   — недоступна" in out.getvalue()


class TestPrintBatchSummary:
    def summary(self, out, *args):
        yb.YaBooksApp._print_batch_summary(*args)
        return out.getvalue()

    def test_everything_downloaded(self, out):
        text = self.summary(out, 3, 3, [], [])
        assert "Все книги скачаны" in text
        assert "Недоступны" not in text and "Не удалось" not in text

    def test_only_unavailable(self, out):
        text = self.summary(out, 1, 3, [], ["Первая", "Вторая"])
        assert "Готово: 1/3" in text
        assert "Недоступны (нет в каталоге или не входят в подписку): 2" in text
        assert "— Первая" in text and "— Вторая" in text
        assert "Не удалось скачать" not in text
        assert "Все книги скачаны" not in text

    def test_only_failed(self, out):
        text = self.summary(out, 2, 3, ["Сбойная"], [])
        assert "Готово: 2/3" in text
        assert "Не удалось скачать:" in text and "✗ Сбойная" in text
        assert "Недоступны" not in text

    def test_both(self, out):
        text = self.summary(out, 1, 4, ["Сбойная"], ["Нет"])
        assert "Готово: 1/4" in text
        assert "Недоступны (нет в каталоге или не входят в подписку): 1" in text
        assert "Не удалось скачать:" in text


class TestProcessSeries:
    def prepare(self, app, monkeypatch, books, title="Тайный город"):
        async def api_get(url):
            return {"series": {"title": title}}

        async def get_series_books(uuid):
            return books

        monkeypatch.setattr(app.downloader, "api_get", api_get)
        monkeypatch.setattr(app.downloader, "get_series_books", get_series_books)

    def three_books(self):
        return [
            book("A", "Первая", True),
            book("B", "Недоступная", False),
            book("C", "Третья", None),
        ]

    def test_empty_series(self, app, out, monkeypatch):
        self.prepare(app, monkeypatch, [])
        run(app.process_series("S"))
        assert "Книги в серии не найдены" in out.getvalue()

    def test_series_title_is_shown(self, app, out, monkeypatch, answers):
        self.prepare(app, monkeypatch, self.three_books())
        answers.append("0")
        run(app.process_series("S"))
        assert 'Получение списка книг серии "Тайный город"' in out.getvalue()

    def test_exit(self, app, monkeypatch, answers, downloads):
        self.prepare(app, monkeypatch, self.three_books())
        answers.append("0")
        run(app.process_series("S"))
        assert downloads.calls == []

    def test_single_available_book_is_downloaded(self, app, out, monkeypatch, answers, downloads):
        self.prepare(app, monkeypatch, self.three_books())
        answers.append("3")
        run(app.process_series("S"))
        assert downloads.calls == [("C", "book")]
        assert "✓" in out.getvalue()

    def test_single_unavailable_book_is_not_downloaded(self, app, out, monkeypatch, answers, downloads):
        self.prepare(app, monkeypatch, self.three_books())
        answers.append("2")
        run(app.process_series("S"))
        assert downloads.calls == []
        assert "недоступна (нет в каталоге или не входит в подписку)" in out.getvalue()

    def test_failed_single_download_has_no_check_mark(self, app, out, monkeypatch, answers, downloads):
        self.prepare(app, monkeypatch, self.three_books())
        downloads.outcomes = {"A": False}
        answers.append("1")
        run(app.process_series("S"))
        assert downloads.calls == [("A", "book")]
        assert "✓" not in out.getvalue()

    @pytest.mark.parametrize("choice, message", [("99", "Неверный номер книги"), ("0.5", "Неверный выбор"), ("abc", "Неверный выбор"), ("-1", "Неверный номер книги")])
    def test_invalid_selection(self, app, out, monkeypatch, answers, downloads, choice, message):
        self.prepare(app, monkeypatch, self.three_books())
        answers.append(choice)
        run(app.process_series("S"))
        assert message in out.getvalue()
        assert downloads.calls == []

    def test_download_whole_series_skips_unavailable_and_prints_summary(self, app, out, monkeypatch, answers, downloads):
        self.prepare(app, monkeypatch, self.three_books())
        answers.append("*")
        run(app.process_series("S"))
        assert [uuid for uuid, _ in downloads.calls] == ["A", "C"]
        text = out.getvalue()
        assert "Готово: 2/3" in text
        assert "Недоступны (нет в каталоге или не входят в подписку): 1" in text

    def test_mixed_types_ask_for_type_first(self, app, out, monkeypatch, answers, downloads):
        books = [book("A", "Книга", True), book("B", "Аудио", True, resource_type="audiobook")]
        self.prepare(app, monkeypatch, books)

        async def audio_ready():
            return True

        monkeypatch.setattr(app, "ensure_audio_ready", audio_ready)
        answers.extend(["2", "*"])
        run(app.process_series("S"))
        assert downloads.calls == [("B", "audiobook")]

    def test_audio_not_ready_stops_before_download(self, app, monkeypatch, answers, downloads):
        self.prepare(app, monkeypatch, [book("B", "Аудио", True, resource_type="audiobook")])

        async def audio_not_ready():
            return False

        monkeypatch.setattr(app, "ensure_audio_ready", audio_not_ready)
        run(app.process_series("S"))
        assert downloads.calls == []

    def test_multi_author_series_marks_books(self, app, monkeypatch, answers, downloads):
        books = [book("A", "Первая", True, authors=("Автор 1",)), book("B", "Вторая", True, authors=("Автор 2",))]
        self.prepare(app, monkeypatch, books)

        async def series_title(uuid, items):
            return "Общая серия"

        monkeypatch.setattr(app.downloader, "get_series_title", series_title)
        answers.append("0")
        run(app.process_series("S"))
        assert all(b["multi_author_series"] == "Общая серия" and b["multi_author_series_uuid"] == "S" for b in books)

    def test_single_author_series_is_not_marked_multi_author(self, app, monkeypatch, answers):
        books = self.three_books()
        self.prepare(app, monkeypatch, books)
        answers.append("0")
        run(app.process_series("S"))
        assert all("multi_author_series" not in b for b in books)

    def test_series_meta_failure_is_ignored(self, app, out, monkeypatch, answers):
        async def broken(url):
            raise RuntimeError("нет сети")

        self.prepare(app, monkeypatch, self.three_books())
        monkeypatch.setattr(app.downloader, "api_get", broken)
        answers.append("0")
        run(app.process_series("S"))
        assert "Получение списка книг серии ..." in out.getvalue()


class TestProcessSeriesEdgeCases:
    def prepare(self, app, monkeypatch, books):
        async def api_get(url):
            return {"series": {"title": "S"}}

        async def get_series_books(uuid):
            return books

        monkeypatch.setattr(app.downloader, "api_get", api_get)
        monkeypatch.setattr(app.downloader, "get_series_books", get_series_books)

    def test_books_without_type_are_ignored_and_empty_result_is_reported(self, app, out, monkeypatch, downloads):
        self.prepare(app, monkeypatch, [{"uuid": "A", "title": "Без типа", "authors": ["А"]}])
        run(app.process_series("S"))
        assert "Не удалось определить типы книг" in out.getvalue()
        assert downloads.calls == []

    def test_books_without_type_do_not_hide_typed_ones(self, app, monkeypatch, answers, downloads):
        self.prepare(app, monkeypatch, [{"uuid": "X", "title": "Без типа"}, book("A", "Первая", True)])
        answers.append("*")
        run(app.process_series("S"))
        assert downloads.calls == [("A", "book")]

    def test_exit_from_type_selection(self, app, out, monkeypatch, answers, downloads):
        self.prepare(app, monkeypatch, [book("A", "Книга", True), book("B", "Аудио", True, resource_type="audiobook")])
        answers.append("0")
        run(app.process_series("S"))
        text = out.getvalue()
        assert "1. 📚 EPUB (1 шт.)" in text and "2. 🎧 Аудиокниги (1 шт.)" in text
        assert downloads.calls == []
