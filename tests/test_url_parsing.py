import pytest

import YaBooks_downloader as yb

extract = yb.YaBooksApp._extract_uuid_from_slug


@pytest.mark.parametrize("raw, expected", [
    ("vadim-panov-Cz3QRdNl", "Cz3QRdNl"),
    ("kafedra-strannikov-dhXMR0gt", "dhXMR0gt"),
    ("dhXMR0gt", "dhXMR0gt"),
    ("a-b", "a-b"),
    ("name-abcde", "name-abcde"),
    ("name-abcdef", "abcdef"),
    ("name-abcdefghijkl", "abcdefghijkl"),
    ("name-abcdefghijklm", "name-abcdefghijklm"),
])
def test_extract_uuid_from_slug(raw, expected):
    assert extract(raw) == expected


@pytest.mark.parametrize("url, expected", [
    ("https://books.yandex.ru/authors/vadim-panov-Cz3QRdNl", ("authors", "Cz3QRdNl")),
    ("https://books.yandex.ru/authors/vadim-panov-Cz3QRdNl/author/series", ("authors", "Cz3QRdNl")),
    ("https://books.yandex.ru/authors/vadim-panov-Cz3QRdNl?utm_source=x", ("authors", "Cz3QRdNl")),
    ("https://books.yandex.ru/authors/vadim-panov-Cz3QRdNl/", ("authors", "Cz3QRdNl")),
    ("  https://books.yandex.ru/series/taynyy-gorod-p0bIr3WQ  ", ("series", "p0bIr3WQ")),
    ("https://books.yandex.ru/books/kafedra-strannikov-dhXMR0gt", ("book", "dhXMR0gt")),
    ("https://books.yandex.ru/audiobooks/AbCd1234", ("audiobook", "AbCd1234")),
    ("https://books.yandex.ru/comicbooks/AbCd1234", ("comicbook", "AbCd1234")),
    ("AbCd1234", (None, "AbCd1234")),
    ("kafedra-strannikov-dhXMR0gt", (None, "dhXMR0gt")),
    ("hello world!", (None, None)),
    ("https://example.com/books/abc", (None, None)),
    ("", (None, None)),
])
def test_parse_input_url(app, url, expected):
    assert app.parse_input_url(url) == expected
