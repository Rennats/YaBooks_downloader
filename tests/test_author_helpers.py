import pytest

from helpers import AUTHOR, book


class TestNormalizeAuthorItems:
    def test_plain_item(self, app):
        items = [{"uuid": "A1", "title": "Книга", "authors": "Иван Иванов, Пётр Петров", "can_be_read": True}]
        assert app._normalize_author_items(items, "book") == [{
            "uuid": "A1",
            "title": "Книга",
            "authors": ["Иван Иванов", "Пётр Петров"],
            "resource_type": "book",
            "can_be_read": True,
        }]

    @pytest.mark.parametrize("key", ["book", "audiobook", "comicbook"])
    def test_wrapped_item(self, app, key):
        items = [{key: {"uuid": "W1", "title": "Обёрнутая", "authors": "Автор"}}]
        result = app._normalize_author_items(items, key)
        assert [b["uuid"] for b in result] == ["W1"]
        assert result[0]["resource_type"] == key

    def test_authors_from_authors_objects(self, app):
        items = [{"uuid": "A1", "title": "T", "authors_objects": [{"name": "Первый"}, {"title": "Второй"}]}]
        assert app._normalize_author_items(items, "book")[0]["authors"] == ["Первый", "Второй"]

    def test_duplicates_by_uuid_keep_first(self, app):
        items = [{"uuid": "A1", "title": "Первая"}, {"uuid": "A1", "title": "Вторая"}, {"uuid": "A2", "title": "Третья"}]
        result = app._normalize_author_items(items, "book")
        assert [(b["uuid"], b["title"]) for b in result] == [("A1", "Первая"), ("A2", "Третья")]

    @pytest.mark.parametrize("item", [{"title": "Без uuid"}, {"uuid": "", "title": "Пустой uuid"}])
    def test_items_without_uuid_are_skipped(self, app, item):
        assert app._normalize_author_items([item], "book") == []

    def test_defaults(self, app):
        result = app._normalize_author_items([{"uuid": "A1"}], "comicbook")
        assert result == [{"uuid": "A1", "title": "Неизвестно", "authors": [], "resource_type": "comicbook", "can_be_read": None}]

    @pytest.mark.parametrize("flag", [True, False, None])
    def test_can_be_read_is_passed_through(self, app, flag):
        item = {"uuid": "A1", "title": "T"}
        if flag is not None:
            item["can_be_read"] = flag
        assert app._normalize_author_items([item], "book")[0]["can_be_read"] is flag

    def test_empty(self, app):
        assert app._normalize_author_items([], "book") == []


@pytest.mark.parametrize("text, expected", [
    ("  Кафедра   Странников ", "кафедра странников"),
    ("ЁЖ", "ёж"),
    ("Straße", "strasse"),
    ("Много\tпробелов\nздесь", "много пробелов здесь"),
    ("", ""),
])
def test_text_key(app, text, expected):
    assert app._text_key(text) == expected


class TestCountReadable:
    def test_counts_true_and_unknown_but_not_false(self, app):
        books = [book("1", "a", True), book("2", "b", None), book("3", "c", False)]
        assert app._count_readable(books) == 2

    def test_all_unreadable(self, app):
        assert app._count_readable([book("1", "a", False), book("2", "b", False)]) == 0

    def test_empty(self, app):
        assert app._count_readable([]) == 0


class TestPrimaryAuthorKey:
    def test_most_common_first_author(self, app):
        books = [book("1", "a", authors=("Автор А",)), book("2", "b", authors=("Автор А",)), book("3", "c", authors=("Автор Б",))]
        assert app._primary_author_key(books) == "автор а"

    def test_only_first_author_is_counted(self, app):
        books = [
            book("1", "a", authors=("Б", "А")),
            book("2", "b", authors=("Б", "А")),
            book("3", "c", authors=("А",)),
        ]
        assert app._primary_author_key(books) == "б"

    def test_grouping_ignores_case_and_spaces(self, app):
        books = [book("1", "a", authors=("Вадим Панов",)), book("2", "b", authors=("вадим   панов",)), book("3", "c", authors=("Другой",))]
        assert app._primary_author_key(books) == "вадим панов"

    def test_blank_and_missing_authors_are_ignored(self, app):
        books = [book("1", "a", authors=("  ",)), book("2", "b", authors=()), book("3", "c", authors=(AUTHOR,))]
        assert app._primary_author_key(books) == "вадим панов"

    def test_no_usable_authors(self, app):
        assert app._primary_author_key([book("1", "a", authors=()), book("2", "b", authors=(" ",))]) is None

    def test_empty(self, app):
        assert app._primary_author_key([]) is None

    def test_tie_prefers_first_seen(self, app):
        books = [book("1", "a", authors=("Первый",)), book("2", "b", authors=("Второй",))]
        assert app._primary_author_key(books) == "первый"


class TestMergeAuthorBooks:
    def uuids(self, books):
        return [b["uuid"] for b in books]

    def test_duplicate_uuid_keeps_first_occurrence(self, app):
        listed = [book("A", "Книга", True)]
        series = [book("A", "Книга (из серии)", True), book("B", "Другая", True)]
        merged = app._merge_author_books(listed, series)
        assert [(b["uuid"], b["title"]) for b in merged] == [("A", "Книга"), ("B", "Другая")]

    def test_unreadable_duplicate_is_replaced_by_readable_series_edition(self, app):
        listed = [book("OLD", "Кафедра странников", False)]
        series = [book("NEW", "Кафедра странников", True)]
        assert self.uuids(app._merge_author_books(listed, series)) == ["NEW"]

    def test_title_match_ignores_case_and_spacing(self, app):
        listed = [book("OLD", "Кафедра  Странников", False)]
        series = [book("NEW", "кафедра странников ", True)]
        assert self.uuids(app._merge_author_books(listed, series)) == ["NEW"]

    def test_unreadable_without_replacement_is_kept(self, app):
        listed = [book("X", "Ребус Галла", False), book("Y", "Другая", True)]
        assert self.uuids(app._merge_author_books(listed, [])) == ["X", "Y"]

    def test_readable_duplicates_with_same_title_are_all_kept(self, app):
        listed = [book("ED1", "Тайный город", True)]
        series = [book("ED2", "Тайный город", True), book("ED3", "Тайный город", True)]
        assert self.uuids(app._merge_author_books(listed, series)) == ["ED1", "ED2", "ED3"]

    def test_readable_later_in_list_still_removes_earlier_unreadable(self, app):
        listed = [book("OLD", "Книга", False), book("NEW", "Книга", True)]
        assert self.uuids(app._merge_author_books(listed, [])) == ["NEW"]

    def test_unknown_flag_counts_as_readable(self, app):
        listed = [book("OLD", "Книга", False)]
        series = [book("NEW", "Книга", None)]
        assert self.uuids(app._merge_author_books(listed, series)) == ["NEW"]

    def test_all_unreadable_with_same_title_are_kept(self, app):
        listed = [book("A", "Книга", False), book("B", "Книга", False)]
        assert self.uuids(app._merge_author_books(listed, [])) == ["A", "B"]

    def test_different_titles_do_not_replace_each_other(self, app):
        listed = [book("OLD", "Искажение", False)]
        series = [book("NEW", "Искажение. Первая глава", True)]
        assert self.uuids(app._merge_author_books(listed, series)) == ["OLD", "NEW"]

    def test_order_is_listed_then_series(self, app):
        listed = [book("L1", "A", True), book("L2", "B", True)]
        series = [book("S1", "C", True), book("S2", "D", True)]
        assert self.uuids(app._merge_author_books(listed, series)) == ["L1", "L2", "S1", "S2"]

    def test_empty_inputs(self, app):
        assert app._merge_author_books([], []) == []
        assert self.uuids(app._merge_author_books([], [book("S", "A", True)])) == ["S"]
