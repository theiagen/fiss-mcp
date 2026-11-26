"""Tests for the command line: option and environment precedence, and main()."""

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from firecloud import fccore

from terra_mcp import config, gcs
from terra_mcp import server as terra_server

FISS_DEFAULT_ROOT_URL = "https://api.firecloud.org/api/"
REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def clean_env(tmp_path, monkeypatch):
    """Empty HOME and cwd, and none of the server's environment variables."""
    home = tmp_path / "home"
    work = tmp_path / "work"
    home.mkdir()
    work.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(work)
    for name in (config.ENV_ROOT_URL, config.ENV_ALLOW_WRITES, config.ENV_GCS_BACKEND):
        monkeypatch.delenv(name, raising=False)
    return home, work


def write_fissconfig(directory: Path, root_url: str) -> Path:
    path = directory / ".fissconfig"
    path.write_text(f"[DEFAULT]\nroot_url = {root_url}\n")
    return path


class TestAllowWrites:
    def test_defaults_to_read_only(self):
        assert config.resolve_allow_writes(False, {}) == (False, "default")

    def test_flag_enables_writes(self):
        assert config.resolve_allow_writes(True, {}) == (True, "--allow-writes")

    @pytest.mark.parametrize("value", ["1", "true", "TRUE", "Yes", "on", " on "])
    def test_truthy_env_values_enable_writes(self, value):
        env = {config.ENV_ALLOW_WRITES: value}
        assert config.resolve_allow_writes(False, env) == (True, config.ENV_ALLOW_WRITES)

    @pytest.mark.parametrize("value", ["0", "false", "No", "OFF", ""])
    def test_falsy_env_values_keep_read_only(self, value):
        env = {config.ENV_ALLOW_WRITES: value}
        assert config.resolve_allow_writes(False, env)[0] is False

    def test_unknown_env_value_is_rejected(self):
        with pytest.raises(config.ConfigError, match=config.ENV_ALLOW_WRITES):
            config.resolve_allow_writes(False, {config.ENV_ALLOW_WRITES: "maybe"})

    def test_flag_wins_over_env(self):
        env = {config.ENV_ALLOW_WRITES: "0"}
        assert config.resolve_allow_writes(True, env) == (True, "--allow-writes")


class TestGcsBackend:
    def test_defaults_to_auto(self):
        assert config.resolve_gcs_backend(None, {}) == ("auto", "default")

    def test_env_sets_the_backend(self):
        env = {config.ENV_GCS_BACKEND: "XML"}
        assert config.resolve_gcs_backend(None, env) == ("xml", config.ENV_GCS_BACKEND)

    def test_flag_wins_over_env(self):
        env = {config.ENV_GCS_BACKEND: "xml"}
        assert config.resolve_gcs_backend("json", env) == ("json", "--gcs-backend")

    def test_unknown_env_value_is_rejected(self):
        with pytest.raises(config.ConfigError, match=config.ENV_GCS_BACKEND):
            config.resolve_gcs_backend(None, {config.ENV_GCS_BACKEND: "s3"})


class TestRootUrl:
    def test_fiss_default_when_nothing_is_set(self, clean_env):
        assert config.apply_root_url(None, {}) == (FISS_DEFAULT_ROOT_URL, "FISS default")
        assert fccore.config_get("root_url") == FISS_DEFAULT_ROOT_URL

    def test_home_fissconfig_is_read(self, clean_env):
        home, _ = clean_env
        path = write_fissconfig(home, "https://home.example/api")

        url, source = config.apply_root_url(None, {})

        assert url == "https://home.example/api/"
        assert source == str(path)
        assert fccore.config_get("root_url") == url

    def test_cwd_fissconfig_wins_over_home(self, clean_env):
        home, work = clean_env
        write_fissconfig(home, "https://home.example/api/")
        path = write_fissconfig(work, "https://cwd.example/api/")

        assert config.apply_root_url(None, {}) == ("https://cwd.example/api/", str(path))

    def test_env_wins_over_fissconfig(self, clean_env):
        home, _ = clean_env
        write_fissconfig(home, "https://home.example/api/")
        env = {config.ENV_ROOT_URL: "https://env.example/api"}

        url, source = config.apply_root_url(None, env)

        assert (url, source) == ("https://env.example/api/", config.ENV_ROOT_URL)
        assert fccore.config_get("root_url") == url

    def test_flag_wins_over_env(self, clean_env):
        env = {config.ENV_ROOT_URL: "https://env.example/api/"}

        url, source = config.apply_root_url("https://flag.example/api///", env)

        assert (url, source) == ("https://flag.example/api/", "--root-url")
        assert fccore.config_get("root_url") == url

    def test_fissconfig_is_parsed_even_when_the_flag_is_set(self, clean_env):
        """Other .fissconfig keys still apply; only root_url is overridden."""
        home, _ = clean_env
        (home / ".fissconfig").write_text("[DEFAULT]\nroot_url = https://h.example/api/\n")
        with patch("terra_mcp.config.fccore.config_parse", wraps=fccore.config_parse) as parse:
            config.apply_root_url("https://flag.example/api/", {})

        parse.assert_called_once()

    @pytest.mark.parametrize("bad", ["api.firecloud.org/api", "ftp://x.example/api", "https://"])
    def test_invalid_url_is_rejected(self, clean_env, bad):
        with pytest.raises(config.ConfigError, match="root_url"):
            config.apply_root_url(bad, {})

    def test_malformed_fissconfig_is_reported(self, clean_env):
        home, _ = clean_env
        (home / ".fissconfig").write_text("root_url = no section header\n")

        with pytest.raises(config.ConfigError, match=".fissconfig"):
            config.apply_root_url(None, {})


@pytest.fixture
def no_serve():
    with patch.object(terra_server.mcp, "run") as run:
        yield run


class TestMain:
    def test_bare_command_starts_the_server_read_only(self, clean_env, no_serve, capsys):
        terra_server.main([])

        no_serve.assert_called_once_with()
        assert terra_server.ALLOW_WRITES is False
        err = capsys.readouterr().err
        assert "Read-only mode" in err
        assert config.ENV_ALLOW_WRITES in err
        assert f"root_url: {FISS_DEFAULT_ROOT_URL} (source: FISS default)" in err
        assert "GCS backend: auto (source: default)" in err
        assert err.isascii()

    def test_allow_writes_flag(self, clean_env, no_serve, capsys):
        terra_server.main(["--allow-writes"])

        assert terra_server.ALLOW_WRITES is True
        err = capsys.readouterr().err
        assert "WARNING: Write operations ENABLED (source: --allow-writes)" in err
        assert err.isascii()

    def test_allow_writes_env_logs_the_same_warning(self, clean_env, no_serve, capsys, monkeypatch):
        monkeypatch.setenv(config.ENV_ALLOW_WRITES, "yes")

        terra_server.main([])

        assert terra_server.ALLOW_WRITES is True
        err = capsys.readouterr().err
        assert f"WARNING: Write operations ENABLED (source: {config.ENV_ALLOW_WRITES})" in err

    def test_invalid_env_value_exits_with_usage_error(self, clean_env, no_serve, monkeypatch):
        monkeypatch.setenv(config.ENV_ALLOW_WRITES, "maybe")

        with pytest.raises(SystemExit) as exc_info:
            terra_server.main([])

        assert exc_info.value.code == 2
        no_serve.assert_not_called()

    def test_gcs_backend_flag_is_applied(self, clean_env, no_serve):
        terra_server.main(["--gcs-backend", "xml"])

        assert gcs.active_backend() == "xml"

    def test_gcs_backend_env_is_applied(self, clean_env, no_serve, monkeypatch, capsys):
        monkeypatch.setenv(config.ENV_GCS_BACKEND, "json")

        terra_server.main([])

        assert gcs.active_backend() == "json"
        assert f"GCS backend: json (source: {config.ENV_GCS_BACKEND})" in capsys.readouterr().err

    def test_root_url_flag_reaches_fiss(self, clean_env, no_serve, capsys):
        terra_server.main(["--root-url", "https://terra.example/api"])

        assert fccore.config_get("root_url") == "https://terra.example/api/"
        assert "(source: --root-url)" in capsys.readouterr().err

    def test_root_url_env_reaches_fiss(self, clean_env, no_serve, monkeypatch):
        monkeypatch.setenv(config.ENV_ROOT_URL, "https://env.example/api/")

        terra_server.main([])

        assert fccore.config_get("root_url") == "https://env.example/api/"

    def test_invalid_root_url_exits_with_usage_error(self, clean_env, no_serve):
        with pytest.raises(SystemExit) as exc_info:
            terra_server.main(["--root-url", "not-a-url"])

        assert exc_info.value.code == 2
        no_serve.assert_not_called()

    def test_help_lists_the_doctor_command_and_options(self, capsys):
        with pytest.raises(SystemExit) as exc_info:
            terra_server.main(["--help"])

        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        for text in ("doctor", "--root-url", "--allow-writes", "--gcs-backend"):
            assert text in out
        for name in (config.ENV_ROOT_URL, config.ENV_ALLOW_WRITES, config.ENV_GCS_BACKEND):
            assert name in out


class TestDoctorCommand:
    @pytest.mark.parametrize(
        "argv",
        [
            ["doctor", "--root-url", "https://d.example/api", "--gcs-backend", "xml"],
            ["--root-url", "https://d.example/api", "--gcs-backend", "xml", "doctor"],
        ],
    )
    def test_doctor_runs_the_checks_and_exits_with_their_status(self, clean_env, no_serve, argv):
        with patch("terra_mcp.doctor.run_doctor", return_value=1) as run_doctor:
            with pytest.raises(SystemExit) as exc_info:
                terra_server.main(argv)

        assert exc_info.value.code == 1
        no_serve.assert_not_called()
        kwargs = run_doctor.call_args.kwargs
        assert kwargs["root_url"] == "https://d.example/api/"
        assert kwargs["root_url_source"] == "--root-url"
        assert kwargs["gcs_backend"] == "xml"
        assert kwargs["skills_dir"] == terra_server.skills_dir

    def test_doctor_does_not_start_the_server(self, clean_env, no_serve):
        with patch("terra_mcp.doctor.run_doctor", return_value=0):
            with pytest.raises(SystemExit) as exc_info:
                terra_server.main(["doctor"])

        assert exc_info.value.code == 0
        no_serve.assert_not_called()


class TestSkillsRegistration:
    def test_missing_skills_directory_warns_on_stderr(self, tmp_path, capsys):
        server = terra_server.FastMCP("test")

        registered = terra_server._register_skills(server, tmp_path / "absent")

        assert registered is False
        err = capsys.readouterr().err
        assert "skills directory not found" in err
        assert err.count("\n") == 1

    def test_present_skills_directory_is_registered(self, capsys):
        server = terra_server.FastMCP("test")

        assert terra_server._register_skills(server, terra_server.skills_dir) is True
        assert capsys.readouterr().err == ""


class TestLaunchForms:
    """Each supported way of starting the server reaches main()."""

    @staticmethod
    def _help(*args):
        env = dict(os.environ, PYTHONPATH=str(REPO_ROOT / "src"))
        result = subprocess.run(
            [sys.executable, *args, "--help"],
            capture_output=True,
            text=True,
            env=env,
            cwd=REPO_ROOT,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr[-2000:]
        return result.stdout

    def test_python_dash_m_package(self):
        assert "doctor" in self._help("-m", "terra_mcp")

    def test_python_dash_m_server_module(self):
        assert "doctor" in self._help("-m", "terra_mcp.server")

    def test_script_path(self):
        assert "doctor" in self._help("src/terra_mcp/server.py")
