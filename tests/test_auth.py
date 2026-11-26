"""Tests for the Google credential preflight and the FISS session guard."""

import inspect
import subprocess
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastmcp.exceptions import ToolError
from firecloud import api as fapi
from google.auth.exceptions import DefaultCredentialsError, RefreshError

from terra_mcp import auth
from terra_mcp import server as terra_server


@pytest.fixture
def missing_adc(tmp_path, monkeypatch):
    """Point ADC at a file that does not exist; google.auth fails without network."""
    path = tmp_path / "missing.json"
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(path))
    return path


@pytest.fixture
def real_subprocess_in_fiss(monkeypatch):
    """Give firecloud.api the real subprocess module, so only the preflight stands
    between a missing credential and FISS's interactive gcloud login."""
    monkeypatch.setattr(fapi, "subprocess", subprocess)


class TestScopes:
    def test_scopes_match_the_ones_fiss_requests(self):
        source = inspect.getsource(fapi)
        for scope in auth.FISS_SCOPES:
            assert f"'{scope}'" in source


class TestPreflight:
    def test_returns_refreshed_credentials(self):
        creds = MagicMock()
        with patch("terra_mcp.auth.google.auth.default", return_value=(creds, "p")) as default:
            assert auth.preflight_credentials() is creds

        assert default.call_args.kwargs["scopes"] == list(auth.FISS_SCOPES)
        creds.refresh.assert_called_once()

    def test_refresh_is_time_bounded(self):
        creds = MagicMock()
        with patch("terra_mcp.auth.google.auth.default", return_value=(creds, "p")):
            auth.preflight_credentials()

        request = creds.refresh.call_args.args[0]
        assert request.keywords["timeout"] == auth.REFRESH_TIMEOUT_SECONDS

    @pytest.mark.parametrize(
        "error",
        [DefaultCredentialsError("no ADC"), RefreshError("invalid_grant: token revoked")],
    )
    def test_auth_failure_is_a_tool_error_with_instructions(self, error):
        creds = MagicMock()
        creds.refresh.side_effect = error
        with patch("terra_mcp.auth.google.auth.default", return_value=(creds, "p")):
            with pytest.raises(ToolError) as exc_info:
                auth.preflight_credentials()

        message = str(exc_info.value)
        assert "gcloud auth application-default login" in message
        assert "GOOGLE_APPLICATION_CREDENTIALS" in message
        assert "Windows" in message
        assert type(error).__name__ in message

    def test_missing_credentials_file_fails_without_network(self, missing_adc):
        with pytest.raises(ToolError) as exc_info:
            auth.preflight_credentials()

        assert str(missing_adc) in str(exc_info.value)


class TestSessionGuard:
    def test_server_import_installs_the_guard(self):
        assert terra_server  # imported for its side effect
        assert auth.guard_installed()

    def test_install_is_idempotent(self):
        guard = fapi._set_session
        auth.install_fiss_session_guard()
        auth.install_fiss_session_guard()

        assert fapi._set_session is guard

    def test_preflight_runs_before_fiss_opens_a_session(self):
        calls = []
        with (
            patch("terra_mcp.auth.preflight_credentials", side_effect=lambda: calls.append("pre")),
            patch.object(auth, "_original_set_session", side_effect=lambda: calls.append("fiss")),
        ):
            fapi._set_session()

        assert calls == ["pre", "fiss"]

    def test_existing_session_skips_the_preflight(self, monkeypatch):
        monkeypatch.setitem(vars(fapi), "__SESSION", object())
        with (
            patch("terra_mcp.auth.preflight_credentials") as preflight,
            patch.object(auth, "_original_set_session") as original,
        ):
            fapi._set_session()

        preflight.assert_not_called()
        original.assert_called_once()

    def test_failed_preflight_never_reaches_fiss(self, missing_adc):
        with patch.object(auth, "_original_set_session") as original:
            with pytest.raises(ToolError):
                fapi._set_session()

        original.assert_not_called()
        assert vars(fapi)["__SESSION"] is None

    def test_fiss_never_runs_gcloud_even_when_its_own_refresh_fails(self, missing_adc):
        """Covers a credential that passes the preflight and then fails inside FISS."""
        with (
            patch("terra_mcp.auth.preflight_credentials"),
            patch("subprocess.check_call") as check_call,
        ):
            with pytest.raises(ToolError) as exc_info:
                fapi._set_session()

        check_call.assert_not_called()
        assert "gcloud auth application-default login" in str(exc_info.value)
        assert vars(fapi)["__SESSION"] is None

    def test_session_left_by_a_failed_fiss_refresh_is_cleared(self, monkeypatch):
        """FISS assigns its session before the first request; a RefreshError there
        would otherwise leave a broken session cached for the process."""

        def fiss_fails_after_assigning():
            vars(fapi)["__SESSION"] = object()
            raise RefreshError("invalid_grant")

        with (
            patch("terra_mcp.auth.preflight_credentials"),
            patch.object(auth, "_original_set_session", side_effect=fiss_fails_after_assigning),
        ):
            with pytest.raises(ToolError):
                fapi._set_session()

        assert vars(fapi)["__SESSION"] is None


class TestToolCallWithoutCredentials:
    @pytest.mark.asyncio
    async def test_tool_returns_a_tool_error_without_running_gcloud(
        self, missing_adc, real_subprocess_in_fiss
    ):
        with patch("subprocess.check_call") as check_call:
            with pytest.raises(ToolError) as exc_info:
                await terra_server.list_workspaces(AsyncMock())

        check_call.assert_not_called()
        assert "gcloud auth application-default login" in str(exc_info.value)
