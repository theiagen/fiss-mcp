"""Google credential checks that run before FISS opens its session.

FISS (`firecloud.api._set_session`) answers a missing or expired Application
Default Credential by running `gcloud auth application-default login`. Under a
stdio MCP server that command shares stdin and stdout with the protocol stream,
so this module stops it in two ways:

- `install_fiss_session_guard()` replaces `fapi._set_session` with a wrapper that
  checks the credentials first and raises a `ToolError` with instructions.
- `firecloud.api.subprocess` is replaced with a stub whose `check_call` fails, so
  a credential that passes the check and then fails inside FISS makes FISS
  re-raise its error instead of starting gcloud.

Nothing is cached after a failure, so a retry after logging in works without a
server restart.
"""

import functools
import subprocess
import types
from typing import Any

import google.auth
from fastmcp.exceptions import ToolError
from firecloud import api as fapi
from google.auth.exceptions import DefaultCredentialsError, RefreshError
from google.auth.transport.requests import Request

# The scopes firecloud.api._set_session requests.
FISS_SCOPES = (
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/userinfo.email",
)

# google-auth's Request defaults to 120 s, longer than MCP clients wait for a tool.
REFRESH_TIMEOUT_SECONDS = 10

CREDENTIALS_HELP = (
    "Google Application Default Credentials are missing or cannot be refreshed. "
    "Run `gcloud auth application-default login` on this machine as the user that "
    "runs the server, or set GOOGLE_APPLICATION_CREDENTIALS to the path of a service "
    "account key file. On Windows, gcloud must be on PATH (the Google Cloud SDK "
    "installer adds it; the Google Cloud SDK Shell also works). Then retry the "
    "request; the server does not need a restart."
)

AUTH_ERRORS = (DefaultCredentialsError, RefreshError)


def _no_interactive_login(cmd: Any, *args: Any, **kwargs: Any) -> int:
    raise subprocess.CalledProcessError(1, cmd)


# Stands in for the subprocess module inside firecloud.api, which uses it only
# to run the gcloud login command.
_FISS_SUBPROCESS_STUB = types.SimpleNamespace(
    CalledProcessError=subprocess.CalledProcessError,
    check_call=_no_interactive_login,
)


def credentials_error(exc: BaseException) -> ToolError:
    """Build the ToolError reported for a credential failure."""
    return ToolError(f"{CREDENTIALS_HELP} Underlying error: {type(exc).__name__}: {exc}")


def load_credentials() -> tuple[Any, str | None]:
    """Load ADC with the FISS scopes and refresh them once.

    Raises DefaultCredentialsError or RefreshError on a credential problem, and
    google.auth.exceptions.TransportError when Google cannot be reached.
    """
    credentials, project = google.auth.default(scopes=list(FISS_SCOPES))
    credentials.refresh(functools.partial(Request(), timeout=REFRESH_TIMEOUT_SECONDS))
    return credentials, project


def preflight_credentials() -> Any:
    """Return refreshed ADC, or raise a ToolError that says how to fix them."""
    try:
        credentials, _ = load_credentials()
    except AUTH_ERRORS as exc:
        raise credentials_error(exc) from exc
    return credentials


_original_set_session = fapi._set_session


def _guarded_set_session() -> Any:
    if vars(fapi)["__SESSION"] is not None:
        return _original_set_session()
    preflight_credentials()
    try:
        return _original_set_session()
    except AUTH_ERRORS as exc:
        # FISS assigns its session before the first request, so a refresh failure
        # there would leave a broken session cached for the process.
        vars(fapi)["__SESSION"] = None
        raise credentials_error(exc) from exc


def guard_installed() -> bool:
    return fapi._set_session is _guarded_set_session and fapi.subprocess is _FISS_SUBPROCESS_STUB


def install_fiss_session_guard() -> None:
    """Route FISS session setup through the credential preflight. Idempotent."""
    if fapi._set_session is not _guarded_set_session:
        fapi._set_session = _guarded_set_session
    fapi.subprocess = _FISS_SUBPROCESS_STUB
