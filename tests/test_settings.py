import pytest

from src import settings
from src.settings import SettingsError, load_proxy_url


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


def config_text(**options):
    values = {"use_proxy": "on", "type": "socks5", "host": "127.0.0.1", "port": "1080", "username": "", "password": ""}
    values.update(options)
    return "[proxy]\n" + "".join(f"{k} = {v}\n" for k, v in values.items() if v is not None)


@pytest.fixture
def cfg(tmp_path):
    return tmp_path / "config.ini"


class TestDefaultFile:
    def test_created_when_missing_and_proxy_is_off(self, cfg):
        assert load_proxy_url(cfg) is None
        assert cfg.exists()
        assert "use_proxy = off" in cfg.read_text(encoding="utf-8")

    def test_default_file_is_valid_and_contains_all_documented_options(self, cfg):
        settings.ensure_config_file(cfg)
        text = cfg.read_text(encoding="utf-8")
        for option in settings.PROXY_OPTIONS:
            assert f"{option} =" in text
        assert load_proxy_url(cfg) is None

    def test_default_file_works_when_switched_on(self, cfg):
        settings.ensure_config_file(cfg)
        write(cfg, cfg.read_text(encoding="utf-8").replace("use_proxy = off", "use_proxy = on"))
        assert load_proxy_url(cfg) == "http://127.0.0.1:8080"

    def test_existing_file_is_not_overwritten(self, cfg):
        write(cfg, config_text(use_proxy="off", host="my.host"))
        assert settings.ensure_config_file(cfg) is False
        assert "my.host" in cfg.read_text(encoding="utf-8")

    def test_ensure_reports_creation(self, cfg):
        assert settings.ensure_config_file(cfg) is True

    def test_unwritable_location_does_not_raise(self, tmp_path):
        missing_dir = tmp_path / "no" / "such" / "dir" / "config.ini"
        assert settings.ensure_config_file(missing_dir) is False
        assert load_proxy_url(missing_dir) is None

    def test_default_path_is_next_to_the_script(self):
        assert settings.CONFIG_PATH.name == "config.ini"
        assert (settings.CONFIG_PATH.parent / "YaBooks_downloader.py").exists()


class TestSwitch:
    @pytest.mark.parametrize("value", ["on", "ON", "On", " on ", '"on"', "'on'", "true", "yes", "1"])
    def test_enabled(self, cfg, value):
        write(cfg, config_text(use_proxy=value))
        assert load_proxy_url(cfg) == "socks5://127.0.0.1:1080"

    @pytest.mark.parametrize("value", ["off", "OFF", '"off"', "false", "no", "0"])
    def test_disabled(self, cfg, value):
        write(cfg, config_text(use_proxy=value))
        assert load_proxy_url(cfg) is None

    @pytest.mark.parametrize("value", ["maybe", "enabled", "onn", "2", ""])
    def test_invalid_value_is_an_error_not_silently_off(self, cfg, value):
        write(cfg, config_text(use_proxy=value))
        with pytest.raises(SettingsError, match="use_proxy"):
            load_proxy_url(cfg)

    def test_missing_use_proxy_means_off(self, cfg):
        write(cfg, config_text(use_proxy=None))
        assert load_proxy_url(cfg) is None

    def test_file_without_proxy_section_means_off(self, cfg):
        write(cfg, "; пустой файл\n")
        assert load_proxy_url(cfg) is None

    def test_other_options_are_not_validated_when_off(self, cfg):
        write(cfg, config_text(use_proxy="off", type="ftp", host="", port="abc"))
        assert load_proxy_url(cfg) is None


class TestProxyUrl:
    @pytest.mark.parametrize("proxy_type", ["http", "https", "socks5", "HTTP", "Socks5", '"socks5"'])
    def test_supported_types(self, cfg, proxy_type):
        write(cfg, config_text(type=proxy_type, port="3128"))
        assert load_proxy_url(cfg) == f"{proxy_type.strip(chr(34)).lower()}://127.0.0.1:3128"

    @pytest.mark.parametrize("proxy_type", ["", "ftp", "socks4", "socks5h", "https://"])
    def test_unsupported_types(self, cfg, proxy_type):
        write(cfg, config_text(type=proxy_type))
        with pytest.raises(SettingsError, match="type"):
            load_proxy_url(cfg)

    @pytest.mark.parametrize("host, expected", [
        ("127.0.0.1", "127.0.0.1"),
        ("proxy.example.com", "proxy.example.com"),
        ("::1", "[::1]"),
        ("[::1]", "[::1]"),
        ("2001:db8::1", "[2001:db8::1]"),
        ('"10.0.0.5"', "10.0.0.5"),
    ])
    def test_hosts(self, cfg, host, expected):
        write(cfg, config_text(host=host))
        assert load_proxy_url(cfg) == f"socks5://{expected}:1080"

    @pytest.mark.parametrize("host", ["", "http://1.2.3.4", "1.2.3.4:8080", "a/b", "user@host", "two words"])
    def test_invalid_hosts(self, cfg, host):
        write(cfg, config_text(host=host))
        with pytest.raises(SettingsError, match="host|адрес|порт"):
            load_proxy_url(cfg)

    def test_host_with_port_gets_a_helpful_message(self, cfg):
        write(cfg, config_text(host="1.2.3.4:8080"))
        with pytest.raises(SettingsError, match="параметре port"):
            load_proxy_url(cfg)

    @pytest.mark.parametrize("port, expected", [("1", 1), ("8080", 8080), ("65535", 65535), (' "1080" ', 1080), ("0080", 80)])
    def test_valid_ports(self, cfg, port, expected):
        write(cfg, config_text(port=port))
        assert load_proxy_url(cfg).endswith(f":{expected}")

    @pytest.mark.parametrize("port", ["", "0", "65536", "-1", "abc", "80x", "8 080", "1.5"])
    def test_invalid_ports(self, cfg, port):
        write(cfg, config_text(port=port))
        with pytest.raises(SettingsError, match="port"):
            load_proxy_url(cfg)

    def test_credentials_are_included(self, cfg):
        write(cfg, config_text(type="http", username="user", password="pass"))
        assert load_proxy_url(cfg) == "http://user:pass@127.0.0.1:1080"

    def test_username_without_password(self, cfg):
        write(cfg, config_text(username="user"))
        assert load_proxy_url(cfg) == "socks5://user@127.0.0.1:1080"

    def test_password_without_username_is_an_error(self, cfg):
        write(cfg, config_text(password="secret"))
        with pytest.raises(SettingsError, match="логин"):
            load_proxy_url(cfg)

    def test_special_characters_in_credentials_are_encoded(self, cfg):
        write(cfg, config_text(username="us@er", password="p@ss:w/rd#;%"))
        url = load_proxy_url(cfg)
        assert url == "socks5://us%40er:p%40ss%3Aw%2Frd%23%3B%25@127.0.0.1:1080"

    def test_hash_and_semicolon_inside_a_value_are_not_comments(self, cfg):
        write(cfg, "[proxy]\nuse_proxy = on\ntype = http\nhost = h\nport = 1\nusername = u\npassword = ab#cd;ef\n")
        assert load_proxy_url(cfg) == "http://u:ab%23cd%3Bef@h:1"

    def test_hash_and_semicolon_after_a_space_are_part_of_the_value(self, cfg):
        write(cfg, "[proxy]\nuse_proxy = on\ntype = http\nhost = h\nport = 1\nusername = u\npassword = ab #cd ;ef\n")
        assert load_proxy_url(cfg) == "http://u:ab%20%23cd%20%3Bef@h:1"

    def test_percent_sign_is_not_interpolated(self, cfg):
        write(cfg, config_text(username="u", password="100%real"))
        assert load_proxy_url(cfg) == "socks5://u:100%25real@127.0.0.1:1080"

    def test_non_ascii_credentials(self, cfg):
        write(cfg, config_text(username="юзер", password="пароль"))
        assert load_proxy_url(cfg) == "socks5://%D1%8E%D0%B7%D0%B5%D1%80:%D0%BF%D0%B0%D1%80%D0%BE%D0%BB%D1%8C@127.0.0.1:1080"


class TestFileFormat:
    def test_full_line_comments_with_both_prefixes(self, cfg):
        write(cfg, "; комментарий\n# другой комментарий\n" + config_text())
        assert load_proxy_url(cfg) == "socks5://127.0.0.1:1080"

    def test_option_names_are_case_insensitive(self, cfg):
        write(cfg, "[proxy]\nUSE_PROXY = on\nType = http\nHOST = h\nPort = 2\n")
        assert load_proxy_url(cfg) == "http://h:2"

    def test_utf8_bom_is_accepted(self, cfg):
        cfg.write_bytes(b"\xef\xbb\xbf" + config_text().encode("utf-8"))
        assert load_proxy_url(cfg) == "socks5://127.0.0.1:1080"

    def test_windows_ansi_cyrillic_file_is_accepted(self, cfg):
        cfg.write_bytes(("; Комментарий на русском\n" + config_text()).encode("cp1251"))
        assert load_proxy_url(cfg) == "socks5://127.0.0.1:1080"

    def test_crlf_line_endings(self, cfg):
        cfg.write_bytes(config_text().replace("\n", "\r\n").encode("utf-8"))
        assert load_proxy_url(cfg) == "socks5://127.0.0.1:1080"

    @pytest.mark.parametrize("text", ["use_proxy = on\n", "[proxy\nuse_proxy = on\n", "[proxy]\nuse_proxy = on\nuse_proxy = off\n"])
    def test_malformed_file(self, cfg, text):
        write(cfg, text)
        with pytest.raises(SettingsError, match="прочитать"):
            load_proxy_url(cfg)

    @pytest.mark.parametrize("typo", ["use-proxy", "useproxy", "proxy", "enable", "usr"])
    def test_misspelled_option_is_an_error(self, cfg, typo):
        write(cfg, config_text() + f"{typo} = on\n")
        with pytest.raises(SettingsError, match="неизвестный параметр"):
            load_proxy_url(cfg)

    def test_misspelled_option_is_reported_even_when_proxy_is_off(self, cfg):
        write(cfg, "[proxy]\nuse_prox = on\n")
        with pytest.raises(SettingsError, match="use_prox"):
            load_proxy_url(cfg)

    def test_misspelled_section_is_an_error(self, cfg):
        write(cfg, "[proxi]\nuse_proxy = on\n")
        with pytest.raises(SettingsError, match="неизвестный раздел"):
            load_proxy_url(cfg)


class TestHelpers:
    def test_mask_hides_password(self):
        assert settings.mask_proxy("socks5://user:secret@h:1080") == "socks5://user:***@h:1080"

    def test_mask_keeps_urls_without_password(self):
        assert settings.mask_proxy("http://h:1") == "http://h:1"
        assert settings.mask_proxy("http://user@h:1") == "http://user@h:1"

    def test_masked_value_never_contains_password(self):
        assert "secret" not in settings.mask_proxy("http://u:secret@h:1")

    def test_socks5_requires_socksio(self, monkeypatch):
        monkeypatch.setattr(settings.importlib.util, "find_spec", lambda name: None)
        with pytest.raises(SettingsError, match="socksio"):
            settings.check_proxy_support("socks5://h:1")

    def test_http_does_not_require_socksio(self, monkeypatch):
        monkeypatch.setattr(settings.importlib.util, "find_spec", lambda name: None)
        settings.check_proxy_support("http://h:1")
        settings.check_proxy_support("https://h:1")

    def test_socks5_passes_when_socksio_is_installed(self, monkeypatch):
        monkeypatch.setattr(settings.importlib.util, "find_spec", lambda name: object())
        settings.check_proxy_support("socks5://h:1")
