"""Tests for `terra-mcp doctor`."""

import io
import subprocess
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests
from google.auth.exceptions import DefaultCredentialsError, RefreshError, TransportError

from terra_mcp import auth, doctor

SKILLS_DIR = Path(__file__).resolve().parent.parent / "src" / "terra_mcp" / "skills"


def make_skills(root: Path, count: int) -> Path:
    for i in range(count):
        (root / f"skill-{i}").mkdir(parents=True)
        (root / f"skill-{i}" / "SKILL.md").write_text("---\ndescription: x\n---\n")
    return root


class TestVersions:
    def test_reports_package_and_runtime_versions(self):
        line = doctor.versions_line()

        assert line.startswith("terra-mcp ")
        assert "fastmcp " in line
        assert "firecloud " in line
        assert "Python " in line


class TestSkillsCheck:
    def test_counts_skill_files(self, tmp_path):
        result = doctor.check_skills(make_skills(tmp_path, 2))

        assert result.status == doctor.OK
        assert "2 found" in result.detail

    def test_packaged_skills_are_found(self):
        assert doctor.check_skills(SKILLS_DIR).status == doctor.OK

    def test_empty_directory_fails(self, tmp_path):
        assert doctor.check_skills(tmp_path).status == doctor.FAIL

    def test_missing_directory_fails(self, tmp_path):
        result = doctor.check_skills(tmp_path / "absent")

        assert result.status == doctor.FAIL
        assert "not found" in result.detail


class TestRootUrlCheck:
    def test_reports_url_and_source(self):
        result = doctor.check_root_url("https://api.firecloud.org/api/", "FISS default")

        assert result.status == doctor.OK
        assert result.detail == "https://api.firecloud.org/api/ (source: FISS default)"


class TestCredentialsCheck:
    def test_success_reports_source_and_type(self, monkeypatch, tmp_path):
        key = tmp_path / "key.json"
        monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(key))
        creds = MagicMock()
        type(creds).__name__ = "Credentials"
        with patch("terra_mcp.doctor.auth.load_credentials", return_value=(creds, None)):
            result = doctor.check_credentials()

        assert result.status == doctor.OK
        assert f"GOOGLE_APPLICATION_CREDENTIALS={key}" in result.detail
        assert "refreshed" in result.detail

    @pytest.mark.parametrize(
        "error", [DefaultCredentialsError("none"), RefreshError("invalid_grant")]
    )
    def test_auth_failure_fails(self, error):
        with patch("terra_mcp.doctor.auth.load_credentials", side_effect=error):
            result = doctor.check_credentials()

        assert result.status == doctor.FAIL
        assert type(error).__name__ in result.detail
        assert result.credentials_problem is True

    def test_network_failure_fails_without_blaming_the_credentials(self):
        with patch(
            "terra_mcp.doctor.auth.load_credentials", side_effect=TransportError("no route")
        ):
            result = doctor.check_credentials()

        assert result.status == doctor.FAIL
        assert "TransportError" in result.detail
        assert result.credentials_problem is False

    def test_missing_key_file_fails_without_network(self, monkeypatch, tmp_path):
        missing = tmp_path / "missing.json"
        monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(missing))

        result = doctor.check_credentials()

        assert result.status == doctor.FAIL
        assert str(missing) in result.detail

    def test_source_names_the_gcloud_adc_file(self, monkeypatch, tmp_path):
        adc = tmp_path / "application_default_credentials.json"
        adc.write_text("{}")
        monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
        with patch(
            "terra_mcp.doctor._cloud_sdk.get_application_default_credentials_path",
            return_value=str(adc),
        ):
            assert str(adc) in doctor.describe_adc_source()

    def test_source_without_any_file(self, monkeypatch, tmp_path):
        monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
        with patch(
            "terra_mcp.doctor._cloud_sdk.get_application_default_credentials_path",
            return_value=str(tmp_path / "absent.json"),
        ):
            assert "metadata server" in doctor.describe_adc_source()


class TestStorageCheck:
    def test_any_http_response_means_reachable(self):
        with patch("terra_mcp.doctor.requests.get", return_value=MagicMock(status_code=400)) as get:
            result = doctor.check_storage("json")

        assert result.status == doctor.OK
        assert get.call_args.kwargs["timeout"] == doctor.STORAGE_TIMEOUT_SECONDS == 5

    def test_unreachable_fails_for_the_json_backend(self):
        with patch("terra_mcp.doctor.requests.get", side_effect=requests.ConnectionError("x")):
            assert doctor.check_storage("json").status == doctor.FAIL

    @pytest.mark.parametrize("backend", ["auto", "xml"])
    def test_unreachable_is_a_warning_when_xml_can_be_used(self, backend):
        with patch("terra_mcp.doctor.requests.get", side_effect=requests.Timeout("x")):
            result = doctor.check_storage(backend)

        assert result.status == doctor.WARN
        assert "XML" in result.detail


class TestTerraAccountCheck:
    def test_reports_the_account(self):
        with patch("terra_mcp.doctor.fapi.whoami", return_value="user@example.org"):
            result = doctor.check_terra_account()

        assert result.status == doctor.OK
        assert "user@example.org" in result.detail

    def test_error_fails(self):
        with patch("terra_mcp.doctor.fapi.whoami", side_effect=RuntimeError("HTTP 503")):
            result = doctor.check_terra_account()

        assert result.status == doctor.FAIL
        assert "HTTP 503" in result.detail

    def test_hang_is_bounded(self):
        release = threading.Event()
        with patch("terra_mcp.doctor.fapi.whoami", side_effect=lambda: release.wait(5)):
            result = doctor.check_terra_account(timeout=0.05)
        release.set()

        assert result.status == doctor.FAIL
        assert "timed out" in result.detail


def ok(name):
    return doctor.CheckResult(name, doctor.OK, "fine")


class TestRunDoctor:
    @staticmethod
    def _run(**kwargs):
        out, err = io.StringIO(), io.StringIO()
        code = doctor.run_doctor(
            skills_dir=SKILLS_DIR,
            root_url="https://api.firecloud.org/api/",
            root_url_source="FISS default",
            gcs_backend="auto",
            out=out,
            err=err,
            **kwargs,
        )
        return code, out.getvalue(), err.getvalue()

    def test_all_checks_pass(self):
        with (
            patch("terra_mcp.doctor.check_credentials", return_value=ok("credentials")),
            patch("terra_mcp.doctor.check_storage", return_value=ok("storage")),
            patch("terra_mcp.doctor.check_terra_account", return_value=ok("terra")),
        ):
            code, out, err = self._run()

        assert code == 0
        assert "terra-mcp " in out
        assert "5 found" in out
        assert "https://api.firecloud.org/api/ (source: FISS default)" in out
        assert out.rstrip().endswith("Result: OK")
        assert out.isascii()
        assert err == ""

    def test_a_warning_does_not_fail(self):
        warn = doctor.CheckResult("storage", doctor.WARN, "unreachable")
        with (
            patch("terra_mcp.doctor.check_credentials", return_value=ok("credentials")),
            patch("terra_mcp.doctor.check_storage", return_value=warn),
            patch("terra_mcp.doctor.check_terra_account", return_value=ok("terra")),
        ):
            code, _, _ = self._run()

        assert code == 0

    def test_credential_failure_skips_terra_and_prints_instructions(self):
        bad = doctor.CheckResult(
            "credentials", doctor.FAIL, "DefaultCredentialsError", credentials_problem=True
        )
        with (
            patch("terra_mcp.doctor.check_credentials", return_value=bad),
            patch("terra_mcp.doctor.check_storage", return_value=ok("storage")),
            patch("terra_mcp.doctor.check_terra_account") as terra,
        ):
            code, out, err = self._run()

        assert code == 1
        terra.assert_not_called()
        assert "SKIP" in out
        assert "Result: FAIL" in out
        assert "gcloud auth application-default login" in err

    def test_missing_credentials_never_run_gcloud(self, monkeypatch, tmp_path):
        monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(tmp_path / "missing.json"))
        with (
            patch("terra_mcp.doctor.check_storage", return_value=ok("storage")),
            patch("subprocess.check_call") as check_call,
            patch.object(subprocess, "Popen") as popen,
        ):
            code, _, err = self._run()

        assert code == 1
        check_call.assert_not_called()
        popen.assert_not_called()
        assert "gcloud auth application-default login" in err

    def test_installs_the_fiss_session_guard(self):
        with (
            patch("terra_mcp.doctor.check_credentials", return_value=ok("credentials")),
            patch("terra_mcp.doctor.check_storage", return_value=ok("storage")),
            patch("terra_mcp.doctor.check_terra_account", return_value=ok("terra")),
            patch("terra_mcp.doctor.auth.install_fiss_session_guard") as install,
        ):
            self._run()

        install.assert_called_once_with()
        assert auth.guard_installed()
