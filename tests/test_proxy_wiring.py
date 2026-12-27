import asyncio
import base64
import struct

import httpx
import pytest

import YaBooks_downloader as yb
from helpers import REAL_ASYNC_CLIENT, run
from src import auth, config, settings
from src.downloader import YandexBooksDownloader

PROXY_URL = "http://user:secret@10.0.0.1:3128"


def write_config(path, **options):
    values = {"use_proxy": "on", "type": "http", "host": "127.0.0.1", "port": "8080", "username": "", "password": ""}
    values.update(options)
    path.write_text("[proxy]\n" + "".join(f"{k} = {v}\n" for k, v in values.items()), encoding="utf-8")
    return path


class TestConfigModule:
    def test_set_and_clear(self):
        config.set_proxy("http://h:1")
        assert config.PROXY == "http://h:1"
        config.set_proxy(None)
        assert config.PROXY is None

    def test_no_proxy_by_default(self):
        assert config.PROXY is None


class Recorder(REAL_ASYNC_CLIENT):
    created = []

    def __init__(self, *args, **kwargs):
        Recorder.created.append(dict(kwargs))
        kwargs.pop("proxy", None)
        super().__init__(*args, **kwargs)


@pytest.fixture
def recorded(monkeypatch):
    Recorder.created = []
    monkeypatch.setattr(yb.httpx, "AsyncClient", Recorder)
    return Recorder.created


class TestClientsReceiveProxy:
    def test_api_client_uses_proxy_from_config(self, recorded, monkeypatch):
        monkeypatch.setitem(config.HEADERS, "auth-token", "x")
        config.set_proxy(PROXY_URL)
        downloader = YandexBooksDownloader()
        run(downloader.initialize("tok"))
        run(downloader.close())
        assert recorded[0]["proxy"] == PROXY_URL

    def test_api_client_without_proxy(self, recorded, monkeypatch):
        monkeypatch.setitem(config.HEADERS, "auth-token", "x")
        downloader = YandexBooksDownloader()
        run(downloader.initialize("tok"))
        run(downloader.close())
        assert recorded[0]["proxy"] is None

    def test_proxy_set_after_import_is_still_used(self, recorded, monkeypatch):
        monkeypatch.setitem(config.HEADERS, "auth-token", "x")
        downloader = YandexBooksDownloader()
        config.set_proxy("socks5://h:1")
        run(downloader.initialize("tok"))
        run(downloader.close())
        assert recorded[0]["proxy"] == "socks5://h:1"

    def test_series_page_request_uses_proxy(self, app, recorded, monkeypatch):
        class Page(Recorder):
            def __init__(self, *args, **kwargs):
                kwargs["transport"] = httpx.MockTransport(lambda request: httpx.Response(200, text="<a href='/series/a-AAAAAAAA'>"))
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(yb.httpx, "AsyncClient", Page)
        config.set_proxy(PROXY_URL)
        assert run(app._fetch_series_uuids_from_site("slug")) == ["AAAAAAAA"]
        assert recorded[-1]["proxy"] == PROXY_URL

    def test_series_page_request_without_proxy(self, app, recorded, monkeypatch):
        class Page(Recorder):
            def __init__(self, *args, **kwargs):
                kwargs["transport"] = httpx.MockTransport(lambda request: httpx.Response(200, text=""))
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(yb.httpx, "AsyncClient", Page)
        run(app._fetch_series_uuids_from_site("slug"))
        assert recorded[-1]["proxy"] is None


class TestAuthWindowProxy:
    FLAG_VARS = ("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "QTWEBENGINE_CHROMIUM_FLAGS")

    def test_nothing_is_set_without_proxy(self, monkeypatch):
        auth._apply_webview_proxy()
        import os
        assert all(var not in os.environ for var in self.FLAG_VARS)

    def test_flags_are_set_for_both_webview_engines(self, monkeypatch):
        import os
        config.set_proxy("socks5://10.0.0.1:1080")
        auth._apply_webview_proxy()
        for var in self.FLAG_VARS:
            assert os.environ[var] == "--proxy-server=socks5://10.0.0.1:1080"

    def test_credentials_are_not_put_into_the_flag(self, monkeypatch, capsys):
        import os
        config.set_proxy("http://user:secret@10.0.0.1:3128")
        auth._apply_webview_proxy()
        assert os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] == "--proxy-server=http://10.0.0.1:3128"
        assert "secret" not in os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"]
        assert "не передаются" in capsys.readouterr().out

    def test_existing_flags_are_kept_and_not_duplicated(self, monkeypatch):
        import os
        monkeypatch.setenv("QTWEBENGINE_CHROMIUM_FLAGS", "--foo")
        config.set_proxy("http://10.0.0.1:3128")
        auth._apply_webview_proxy()
        auth._apply_webview_proxy()
        assert os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] == "--foo --proxy-server=http://10.0.0.1:3128"

    def test_proxy_is_applied_before_the_window_is_created(self, monkeypatch):
        import os
        import sys
        import types
        seen = {}
        fake = types.ModuleType("webview")

        def create_window(*args, **kwargs):
            seen["env"] = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS")
            raise RuntimeError("остановка")

        fake.create_window = create_window
        monkeypatch.setitem(sys.modules, "webview", fake)
        config.set_proxy("http://10.0.0.1:3128")
        assert auth.run_auth_webview() is None
        assert seen["env"] == "--proxy-server=http://10.0.0.1:3128"


class TestSetupProxy:
    @pytest.fixture
    def cfg(self, tmp_path, monkeypatch):
        path = tmp_path / "config.ini"
        monkeypatch.setattr(settings, "CONFIG_PATH", path)
        return path

    def test_off_keeps_proxy_disabled_and_prints_nothing(self, cfg, out):
        write_config(cfg, use_proxy="off")
        yb.setup_proxy()
        assert config.PROXY is None
        assert "Прокси" not in out.getvalue()

    def test_missing_file_is_created_and_proxy_stays_off(self, cfg, out):
        yb.setup_proxy()
        assert config.PROXY is None and cfg.exists()

    def test_on_sets_proxy_and_prints_it_without_password(self, cfg, out):
        write_config(cfg, username="user", password="secret", port="3128")
        yb.setup_proxy()
        assert config.PROXY == "http://user:secret@127.0.0.1:3128"
        text = out.getvalue()
        assert "Прокси: http://user:***@127.0.0.1:3128" in text
        assert "secret" not in text

    def test_invalid_settings_stop_the_program(self, cfg, out):
        write_config(cfg, port="abc")
        with pytest.raises(SystemExit) as exit_info:
            yb.setup_proxy()
        assert exit_info.value.code == 1
        text = out.getvalue()
        assert "Ошибка в настройках (config.ini)" in text and "port" in text
        assert config.PROXY is None

    def test_square_brackets_in_error_text_are_not_swallowed_by_console_markup(self, cfg, out):
        cfg.write_text("[proxy]\nuse_prox = on\n", encoding="utf-8")
        with pytest.raises(SystemExit):
            yb.setup_proxy()
        assert "в разделе [proxy]" in out.getvalue()

    def test_bracketed_value_from_the_file_is_shown_as_is(self, cfg, out):
        write_config(cfg, type="[bold]x[/bold]")
        with pytest.raises(SystemExit):
            yb.setup_proxy()
        assert "[bold]x[/bold]" in out.getvalue()

    def test_error_message_does_not_leak_password(self, cfg, out):
        write_config(cfg, username="u", password="topsecret", port="0")
        with pytest.raises(SystemExit):
            yb.setup_proxy()
        assert "topsecret" not in out.getvalue()

    def test_socks5_without_library_stops_the_program(self, cfg, out, monkeypatch):
        monkeypatch.setattr(settings.importlib.util, "find_spec", lambda name: None)
        write_config(cfg, type="socks5")
        with pytest.raises(SystemExit):
            yb.setup_proxy()
        assert "socksio" in out.getvalue()

    def test_switching_off_clears_a_previous_proxy(self, cfg):
        config.set_proxy("http://old:1")
        write_config(cfg, use_proxy="off")
        yb.setup_proxy()
        assert config.PROXY is None


class TestMainOrder:
    def test_proxy_is_applied_before_authorization_and_client_creation(self, tmp_path, monkeypatch, out):
        cfg = write_config(tmp_path / "config.ini", type="socks5", port="1080")
        monkeypatch.setattr(settings, "CONFIG_PATH", cfg)
        events = []

        class FakeApp:
            def __init__(self):
                events.append(("create", config.PROXY))

            async def initialize(self):
                events.append(("initialize", config.PROXY))

            async def run(self):
                events.append(("run", config.PROXY))

            async def close(self):
                events.append(("close", config.PROXY))

        monkeypatch.setattr(yb, "YaBooksApp", FakeApp)
        run(yb.main())
        assert events == [(step, "socks5://127.0.0.1:1080") for step in ("create", "initialize", "run", "close")]

    def test_invalid_settings_prevent_any_network_activity(self, tmp_path, monkeypatch, out):
        cfg = write_config(tmp_path / "config.ini", host="")
        monkeypatch.setattr(settings, "CONFIG_PATH", cfg)
        created = []
        monkeypatch.setattr(yb, "YaBooksApp", lambda: created.append(1))
        with pytest.raises(SystemExit):
            run(yb.main())
        assert created == []


# ---- настоящие локальные прокси-серверы: проверяем, что трафик идёт именно через них ----

class ProxyServers:
    def __init__(self):
        self.http_requests = []
        self.socks_hosts = []
        self.socks_auth = []

    async def http_handler(self, reader, writer):
        request_line = (await reader.readline()).decode().strip()
        headers = {}
        while True:
            line = await reader.readline()
            if line in (b"\r\n", b""):
                break
            name, _, value = line.decode().partition(":")
            headers[name.strip().lower()] = value.strip()
        self.http_requests.append((request_line, headers))
        writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()

    async def socks_handler(self, reader, writer):
        try:
            _, count = struct.unpack("!BB", await reader.readexactly(2))
            methods = await reader.readexactly(count)
            if 2 in methods:
                writer.write(b"\x05\x02")
                await writer.drain()
                await reader.readexactly(1)
                user = await reader.readexactly((await reader.readexactly(1))[0])
                password = await reader.readexactly((await reader.readexactly(1))[0])
                self.socks_auth.append((user.decode(), password.decode()))
                writer.write(b"\x01\x00")
            else:
                writer.write(b"\x05\x00")
            await writer.drain()
            _, _, _, atyp = struct.unpack("!BBBB", await reader.readexactly(4))
            if atyp == 3:
                host = await reader.readexactly((await reader.readexactly(1))[0])
                self.socks_hosts.append(host.decode())
            writer.write(b"\x05\x05\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
        except Exception:
            pass
        writer.close()


async def request_through(proxy_url, monkeypatch):
    monkeypatch.setitem(config.HEADERS, "auth-token", "x")
    config.set_proxy(proxy_url)
    downloader = YandexBooksDownloader()
    await downloader.initialize("tok")
    try:
        await downloader.client.get("https://books.example.test/api/ping")
    except Exception:
        pass
    finally:
        await downloader.close()


class TestTrafficGoesThroughProxy:
    def test_http_proxy_receives_connect_with_credentials(self, monkeypatch):
        servers = ProxyServers()

        async def scenario():
            server = await asyncio.start_server(servers.http_handler, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            await request_through(f"http://user:pass@127.0.0.1:{port}", monkeypatch)
            server.close()

        run(scenario())
        request_line, headers = servers.http_requests[0]
        assert request_line == "CONNECT books.example.test:443 HTTP/1.1"
        assert headers["proxy-authorization"] == "Basic " + base64.b64encode(b"user:pass").decode()

    def test_http_proxy_without_credentials(self, monkeypatch):
        servers = ProxyServers()

        async def scenario():
            server = await asyncio.start_server(servers.http_handler, "127.0.0.1", 0)
            await request_through(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", monkeypatch)
            server.close()

        run(scenario())
        assert servers.http_requests[0][0].startswith("CONNECT books.example.test:443")
        assert "proxy-authorization" not in servers.http_requests[0][1]

    def test_socks5_proxy_receives_host_and_credentials(self, monkeypatch):
        pytest.importorskip("socksio")
        servers = ProxyServers()

        async def scenario():
            server = await asyncio.start_server(servers.socks_handler, "127.0.0.1", 0)
            await request_through(f"socks5://user:pass@127.0.0.1:{server.sockets[0].getsockname()[1]}", monkeypatch)
            server.close()

        run(scenario())
        assert servers.socks_hosts == ["books.example.test"]
        assert servers.socks_auth == [("user", "pass")]

    def test_series_page_goes_through_proxy_too(self, app, monkeypatch):
        servers = ProxyServers()

        async def scenario():
            server = await asyncio.start_server(servers.http_handler, "127.0.0.1", 0)
            config.set_proxy(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}")
            try:
                await app._fetch_series_uuids_from_site("slug")
            except Exception:
                pass
            server.close()

        run(scenario())
        assert servers.http_requests[0][0] == "CONNECT books.yandex.ru:443 HTTP/1.1"

    def test_unreachable_proxy_never_falls_back_to_a_direct_connection(self, monkeypatch):
        errors = []

        async def scenario():
            monkeypatch.setitem(config.HEADERS, "auth-token", "x")
            config.set_proxy("http://127.0.0.1:1")
            downloader = YandexBooksDownloader()
            await downloader.initialize("tok")
            try:
                await downloader.client.get("https://books.example.test/api/ping")
            except Exception as e:
                errors.append(e)
            finally:
                await downloader.close()

        run(scenario())
        assert errors and isinstance(errors[0], (httpx.ProxyError, httpx.ConnectError))
