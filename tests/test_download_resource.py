import httpx
import pytest

import YaBooks_downloader as yb
from helpers import run


@pytest.fixture
def no_sleep(monkeypatch):
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(yb.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(yb, "DOWNLOAD_RETRY_ATTEMPTS", 3)
    monkeypatch.setattr(yb, "DOWNLOAD_RETRY_DELAY", 7)
    return sleeps


def status_error(code):
    request = httpx.Request("GET", "https://example.test")
    return httpx.HTTPStatusError("boom", request=request, response=httpx.Response(code, request=request))


def script(app, monkeypatch, *results):
    """Подменяет _download_once последовательностью результатов или исключений."""
    queue = list(results)
    calls = []

    async def fake_once(resource, content_type):
        calls.append(content_type)
        result = queue.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(app, "_download_once", fake_once)
    return calls


RESOURCE = {"uuid": "A", "title": "Книга"}


def test_success_on_first_attempt(app, monkeypatch, no_sleep):
    calls = script(app, monkeypatch, True)
    assert run(app.download_resource(RESOURCE, "book")) is True
    assert calls == ["book"] and no_sleep == []


def test_false_result_is_retried_then_fails_without_error_line(app, out, monkeypatch, no_sleep):
    calls = script(app, monkeypatch, False, False, False)
    assert run(app.download_resource(RESOURCE, "book")) is False
    assert len(calls) == 3
    assert no_sleep == [7, 7]
    assert "Ошибка:" not in out.getvalue()


def test_retry_messages(app, out, monkeypatch, no_sleep):
    script(app, monkeypatch, False, False, False)
    run(app.download_resource(RESOURCE, "book"))
    text = out.getvalue()
    assert 'Повтор попытки 2/3 для "Книга"' in text
    assert 'Повтор попытки 3/3 для "Книга"' in text


def test_success_after_retry(app, monkeypatch, no_sleep):
    calls = script(app, monkeypatch, RuntimeError("сбой"), True)
    assert run(app.download_resource(RESOURCE, "book")) is True
    assert len(calls) == 2


def test_404_is_not_retried(app, out, monkeypatch, no_sleep):
    calls = script(app, monkeypatch, status_error(404))
    assert run(app.download_resource(RESOURCE, "book")) is False
    assert len(calls) == 1 and no_sleep == []
    assert "недоступна: 404" in out.getvalue()


def test_other_http_error_is_retried_and_reported(app, out, monkeypatch, no_sleep):
    calls = script(app, monkeypatch, status_error(500), status_error(500), status_error(500))
    assert run(app.download_resource(RESOURCE, "book")) is False
    assert len(calls) == 3
    assert "Ошибка:" in out.getvalue()


def test_generic_exception_is_reported_after_last_attempt(app, out, monkeypatch, no_sleep):
    script(app, monkeypatch, ValueError("плохо"), ValueError("плохо"), ValueError("плохо"))
    assert run(app.download_resource(RESOURCE, "book")) is False
    assert "Ошибка: плохо" in out.getvalue()


def test_single_attempt_configuration(app, monkeypatch, no_sleep):
    monkeypatch.setattr(yb, "DOWNLOAD_RETRY_ATTEMPTS", 1)
    calls = script(app, monkeypatch, False)
    assert run(app.download_resource(RESOURCE, "book")) is False
    assert len(calls) == 1 and no_sleep == []


class Stub:
    def __init__(self, result):
        self.result = result
        self.received = []

    async def download(self, resource):
        self.received.append(resource)
        return self.result


@pytest.mark.parametrize("content_type, attribute", [("book", "books"), ("audiobook", "audiobooks"), ("comicbook", "comics")])
def test_download_once_dispatches_by_type(app, monkeypatch, content_type, attribute):
    stub = Stub(True)
    monkeypatch.setattr(app, attribute, stub)
    assert run(app._download_once(RESOURCE, content_type)) is True
    assert stub.received == [RESOURCE]


def test_download_once_unknown_type(app, out):
    assert run(app._download_once(RESOURCE, "podcast")) is False
    assert "Неизвестный тип: podcast" in out.getvalue()
