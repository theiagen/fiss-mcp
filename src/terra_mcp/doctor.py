"""`terra-mcp doctor`: check the installation, credentials and network.

Each check is a function that returns a CheckResult, so it can be tested on its
own. run_doctor() runs them in order, prints one line per check to stdout and
returns the process exit status. This module does not import terra_mcp.server.
"""

import os
import platform
import sys
import threading
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import TextIO

import requests
from firecloud import api as fapi
from google.auth import _cloud_sdk
from google.auth.exceptions import TransportError

from terra_mcp import __version__, auth

OK = "ok"
FAIL = "fail"
WARN = "warn"
SKIP = "skip"

_LABELS = {OK: "[ OK ]", FAIL: "[FAIL]", WARN: "[WARN]", SKIP: "[SKIP]"}

STORAGE_URL = "https://storage.googleapis.com/"
STORAGE_TIMEOUT_SECONDS = 5
TERRA_TIMEOUT_SECONDS = 12


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str
    detail: str
    credentials_problem: bool = False


def _distribution_version(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "not installed"


def versions_line() -> str:
    return (
        f"terra-mcp {__version__}, fastmcp {_distribution_version('fastmcp')}, "
        f"firecloud {_distribution_version('firecloud')}, "
        f"Python {platform.python_version()} ({sys.executable})"
    )


def check_skills(skills_dir: Path) -> CheckResult:
    if not skills_dir.is_dir():
        return CheckResult("skills", FAIL, f"skills directory not found at {skills_dir}")
    count = len(list(skills_dir.glob("*/SKILL.md")))
    if count == 0:
        return CheckResult("skills", FAIL, f"0 found in {skills_dir}")
    return CheckResult("skills", OK, f"{count} found in {skills_dir}")


def check_root_url(root_url: str, source: str) -> CheckResult:
    return CheckResult("root_url", OK, f"{root_url} (source: {source})")


def describe_adc_source() -> str:
    """Where google.auth.default() will look first, without loading anything."""
    env_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if env_path:
        return f"GOOGLE_APPLICATION_CREDENTIALS={env_path}"
    gcloud_path = _cloud_sdk.get_application_default_credentials_path()
    if os.path.isfile(gcloud_path):
        return f"gcloud application default credentials at {gcloud_path}"
    return "no credential file found; google-auth will try the GCE metadata server"


def check_credentials() -> CheckResult:
    source = describe_adc_source()
    try:
        credentials, _ = auth.load_credentials()
    except auth.AUTH_ERRORS as exc:
        return CheckResult(
            "credentials",
            FAIL,
            f"{source}; {type(exc).__name__}: {exc}",
            credentials_problem=True,
        )
    except TransportError as exc:
        return CheckResult(
            "credentials",
            FAIL,
            f"{source}; could not reach Google to refresh the token. {type(exc).__name__}: {exc}",
        )
    except Exception as exc:
        return CheckResult("credentials", FAIL, f"{source}; {type(exc).__name__}: {exc}")
    return CheckResult(
        "credentials", OK, f"{source}; {type(credentials).__name__}, token refreshed"
    )


def check_storage(gcs_backend: str) -> CheckResult:
    """Check that the GCS JSON API host answers. Required only for the json backend."""
    try:
        response = requests.get(STORAGE_URL, timeout=STORAGE_TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        problem = f"{STORAGE_URL} unreachable ({type(exc).__name__}: {exc})"
        if gcs_backend == "json":
            return CheckResult(
                "storage.googleapis.com",
                FAIL,
                f"{problem}; the json backend needs it. Use --gcs-backend auto or xml.",
            )
        return CheckResult(
            "storage.googleapis.com",
            WARN,
            f"{problem}; the {gcs_backend} backend can use the GCS XML API on "
            "{bucket}.storage.googleapis.com instead",
        )
    return CheckResult("storage.googleapis.com", OK, f"reachable (HTTP {response.status_code})")


def check_terra_account(timeout: float = TERRA_TIMEOUT_SECONDS) -> CheckResult:
    """Ask FISS which account it signs in as, giving up after `timeout` seconds."""
    outcome: dict[str, object] = {}

    def call() -> None:
        try:
            outcome["email"] = fapi.whoami()
        except Exception as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=call, name="terra-mcp-doctor-whoami", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        return CheckResult("terra account", FAIL, f"fapi.whoami() timed out after {timeout:g} s")
    if "error" in outcome:
        exc = outcome["error"]
        return CheckResult("terra account", FAIL, f"{type(exc).__name__}: {exc}")
    return CheckResult("terra account", OK, f"FISS signs in as {outcome['email']}")


def run_doctor(
    *,
    skills_dir: Path,
    root_url: str,
    root_url_source: str,
    gcs_backend: str,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Run every check, print the report, and return 0 if none failed, else 1."""
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    auth.install_fiss_session_guard()

    results: list[CheckResult] = []

    def report(result: CheckResult) -> CheckResult:
        results.append(result)
        print(f"{_LABELS[result.status]} {result.name}: {result.detail}", file=out, flush=True)
        return result

    print(versions_line(), file=out, flush=True)
    report(check_skills(skills_dir))
    report(check_root_url(root_url, root_url_source))
    credentials = report(check_credentials())
    report(check_storage(gcs_backend))
    if credentials.status == OK:
        report(check_terra_account())
    else:
        report(CheckResult("terra account", SKIP, "not checked because credentials failed"))

    if credentials.credentials_problem:
        print(auth.CREDENTIALS_HELP, file=err, flush=True)

    failed = any(result.status == FAIL for result in results)
    print(f"Result: {'FAIL' if failed else 'OK'}", file=out, flush=True)
    return 1 if failed else 0
