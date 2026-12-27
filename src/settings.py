"""Пользовательские настройки из файла config.ini"""
import configparser
import importlib.util
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlsplit, urlunsplit

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.ini"

PROXY_SECTION = "proxy"
PROXY_TYPES = ("http", "https", "socks5")
PROXY_OPTIONS = ("use_proxy", "type", "host", "port", "username", "password")

DEFAULT_CONFIG = """\
; Настройки YaBooks_downloader.
; Строки, начинающиеся с ; или #, являются комментариями.
; Комментарии в конце строки с параметром не поддерживаются.

[proxy]
; Использовать прокси: on - да, off - нет
use_proxy = off

; Тип прокси: http, https или socks5
type = http

; Адрес прокси: IP-адрес или имя хоста, без http:// и без порта
host = 127.0.0.1

; Порт прокси
port = 8080

; Логин и пароль, если прокси требует авторизацию. Иначе оставьте пустыми
username =
password =
"""

_ON = {"on", "true", "yes", "1"}
_OFF = {"off", "false", "no", "0"}


class SettingsError(Exception):
    """Ошибка в файле настроек."""


def ensure_config_file(path: Optional[Path] = None) -> bool:
    """Создаёт файл настроек по умолчанию, если его нет. Возвращает True, если файл создан."""
    path = CONFIG_PATH if path is None else Path(path)
    if path.exists():
        return False
    try:
        path.write_text(DEFAULT_CONFIG, encoding="utf-8")
    except OSError:
        return False
    return True


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1251")


def _read(path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(_read_text(path))
    except (configparser.Error, UnicodeDecodeError) as e:
        raise SettingsError(f"не удалось прочитать файл: {e}") from e
    return parser


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    return value


def _parse_switch(value: str) -> bool:
    normalized = _unquote(value).lower()
    if normalized in _ON:
        return True
    if normalized in _OFF:
        return False
    raise SettingsError(f"параметр use_proxy должен быть on или off, сейчас: {value!r}")


def _check_known_names(parser: configparser.ConfigParser) -> None:
    for section in parser.sections():
        if section != PROXY_SECTION:
            raise SettingsError(f"неизвестный раздел [{section}], ожидается [{PROXY_SECTION}]")
    if parser.has_section(PROXY_SECTION):
        for option in parser[PROXY_SECTION]:
            if option not in PROXY_OPTIONS:
                raise SettingsError(
                    f"неизвестный параметр {option!r} в разделе [{PROXY_SECTION}], "
                    f"допустимые: {', '.join(PROXY_OPTIONS)}"
                )


def _build_proxy_url(section) -> str:
    proxy_type = _unquote(section.get("type", "")).lower()
    if proxy_type not in PROXY_TYPES:
        raise SettingsError(
            f"параметр type должен быть одним из: {', '.join(PROXY_TYPES)}, сейчас: {proxy_type!r}"
        )

    host = _unquote(section.get("host", ""))
    if not host:
        raise SettingsError("не указан адрес прокси (параметр host)")
    if "://" in host or any(ch in host for ch in "/@ \t"):
        raise SettingsError("в параметре host нужен только адрес без http://, логина и порта, например 127.0.0.1")
    if host.count(":") == 1:
        raise SettingsError("порт указывается отдельно, в параметре port")
    if host.count(":") > 1 and not host.startswith("["):
        host = f"[{host}]"

    port_text = _unquote(section.get("port", ""))
    if not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
        raise SettingsError(f"параметр port должен быть числом от 1 до 65535, сейчас: {port_text!r}")

    username = section.get("username", "").strip()
    password = section.get("password", "").strip()
    if password and not username:
        raise SettingsError("указан пароль (password), но не указан логин (username)")
    auth = ""
    if username:
        auth = quote(username, safe="")
        if password:
            auth += ":" + quote(password, safe="")
        auth += "@"

    return f"{proxy_type}://{auth}{host}:{int(port_text)}"


def load_proxy_url(path: Optional[Path] = None) -> Optional[str]:
    """Возвращает адрес прокси из config.ini или None, если use_proxy = off.

    Если файла нет, он создаётся с настройками по умолчанию (прокси выключен).
    При use_proxy = on ошибки в параметрах не игнорируются: бросается SettingsError,
    чтобы программа не работала без прокси, когда он нужен.
    """
    path = CONFIG_PATH if path is None else Path(path)
    ensure_config_file(path)
    if not path.exists():
        return None
    parser = _read(path)
    _check_known_names(parser)
    if not parser.has_section(PROXY_SECTION):
        return None
    section = parser[PROXY_SECTION]
    if not _parse_switch(section.get("use_proxy", "off")):
        return None
    return _build_proxy_url(section)


def check_proxy_support(proxy_url: str) -> None:
    """Проверяет, что для выбранного типа прокси установлены нужные библиотеки."""
    if urlsplit(proxy_url).scheme == "socks5" and importlib.util.find_spec("socksio") is None:
        raise SettingsError(
            "для socks5 нужна библиотека socksio, установите зависимости: uv pip install -r requirements.txt"
        )


def mask_proxy(proxy_url: str) -> str:
    """Скрывает пароль прокси для вывода в консоль."""
    parts = urlsplit(proxy_url)
    if parts.password is None:
        return proxy_url
    host = parts.netloc.rpartition("@")[2]
    return urlunsplit(parts._replace(netloc=f"{parts.username or ''}:***@{host}"))
