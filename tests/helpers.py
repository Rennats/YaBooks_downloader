import asyncio

import httpx

REAL_ASYNC_CLIENT = httpx.AsyncClient
AUTHOR = "Вадим Панов"


def run(coro):
    return asyncio.run(coro)


def api_book(uuid, title, can_be_read=None, authors=(AUTHOR,)):
    data = {"uuid": uuid, "title": title, "authors": ", ".join(authors)}
    if can_be_read is not None:
        data["can_be_read"] = can_be_read
    return data


def book(uuid, title, can_be_read=None, authors=(AUTHOR,), resource_type="book"):
    return {
        "uuid": uuid,
        "title": title,
        "authors": list(authors),
        "resource_type": resource_type,
        "can_be_read": can_be_read,
    }


def paged(key, items):
    """Ответ для списка с пагинацией: данные только на первой странице."""
    def respond(request):
        if "page" in request.url.params or "offset" in request.url.params:
            return {key: []}
        return {key: items}
    return respond


class Router:
    """Заглушка HTTP-сервера: маршруты по окончанию пути, первое совпадение побеждает."""

    def __init__(self):
        self.routes = []
        self.requests = []

    def add(self, suffix, payload=None, status=200):
        self.routes.append((suffix, payload, status))
        return self

    def __call__(self, request):
        self.requests.append(request)
        path = request.url.path
        for suffix, payload, status in self.routes:
            if path.endswith(suffix):
                body = payload(request) if callable(payload) else payload
                if isinstance(body, str):
                    return httpx.Response(status, text=body)
                return httpx.Response(status, json=body if body is not None else {})
        return httpx.Response(404, json={})

    @property
    def paths(self):
        return [r.url.path for r in self.requests]
