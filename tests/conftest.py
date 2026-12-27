import asyncio
import io
import sys
from pathlib import Path

import httpx
import pytest
from rich.console import Console

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import YaBooks_downloader as yb  # noqa: E402
from helpers import REAL_ASYNC_CLIENT, Router, run  # noqa: E402


@pytest.fixture(autouse=True)
def instant_sleep(monkeypatch):
    """Паузы повторных попыток (tenacity, задержки загрузки) в тестах не нужны."""
    async def fast_sleep(delay=0, result=None):
        return result

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)


@pytest.fixture(autouse=True)
def clean_proxy_state(monkeypatch):
    """Прокси - глобальное состояние: каждый тест начинает без него и не оставляет следов."""
    from src import config

    monkeypatch.setattr(config, "PROXY", None)
    monkeypatch.delenv("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", raising=False)
    monkeypatch.delenv("QTWEBENGINE_CHROMIUM_FLAGS", raising=False)


@pytest.fixture
def out(monkeypatch):
    buf = io.StringIO()
    monkeypatch.setattr(yb, "console", Console(file=buf, width=240, force_terminal=False, highlight=False))
    return buf


@pytest.fixture
def app(tmp_path, monkeypatch, out):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["YaBooks_downloader.py"])
    return yb.YaBooksApp()


class RunawayRequests(BaseException):
    """Не наследуется от Exception, чтобы код с except Exception не скрыл зацикливание."""


MAX_REQUESTS = 100


def guarded(handler):
    count = {"n": 0}

    def wrapper(request):
        count["n"] += 1
        if count["n"] > MAX_REQUESTS:
            raise RunawayRequests(f"больше {MAX_REQUESTS} запросов: цикл не завершается")
        return handler(request)

    return wrapper


@pytest.fixture
def use_api(app):
    clients = []

    def install(handler):
        client = REAL_ASYNC_CLIENT(transport=httpx.MockTransport(guarded(handler)))
        app.downloader.client = client
        clients.append(client)
        return client

    yield install
    for client in clients:
        run(client.aclose())


@pytest.fixture
def answers(monkeypatch):
    queue = []

    def fake_ask(*args, **kwargs):
        return queue.pop(0)

    monkeypatch.setattr(yb.Prompt, "ask", staticmethod(fake_ask))
    return queue


@pytest.fixture
def site(monkeypatch):
    router = Router()

    class SiteClient(REAL_ASYNC_CLIENT):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(router)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(yb.httpx, "AsyncClient", SiteClient)
    return router


@pytest.fixture
def downloads(app, monkeypatch):
    """Подменяет скачивание: запоминает вызовы, результат задаётся словарём outcomes (по uuid)."""
    class Recorder:
        calls = []
        outcomes = {}

    async def fake_download(resource, content_type):
        Recorder.calls.append((resource["uuid"], content_type))
        return Recorder.outcomes.get(resource["uuid"], True)

    Recorder.calls = []
    Recorder.outcomes = {}
    monkeypatch.setattr(app, "download_resource", fake_download)
    return Recorder
