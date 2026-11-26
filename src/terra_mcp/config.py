"""Server settings from command-line flags, environment variables and .fissconfig.

Precedence for each setting: flag, then environment variable, then .fissconfig
(root_url only), then the built-in default. Each resolver returns the value and
the name of the place it came from, for the startup log and `terra-mcp doctor`.
"""

import configparser
import os
from collections.abc import Mapping
from urllib.parse import urlparse

from firecloud import fccore

from terra_mcp import gcs

ENV_ROOT_URL = "TERRA_ROOT_URL"
ENV_ALLOW_WRITES = "TERRA_MCP_ALLOW_WRITES"
ENV_GCS_BACKEND = "TERRA_MCP_GCS_BACKEND"

FISSCONFIG_NAME = ".fissconfig"
DEFAULT_SOURCE = "default"
FISS_DEFAULT_SOURCE = "FISS default"

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off", ""})


class ConfigError(ValueError):
    """A flag, environment variable or .fissconfig value cannot be used."""


def resolve_allow_writes(flag: bool, environ: Mapping[str, str]) -> tuple[bool, str]:
    if flag:
        return True, "--allow-writes"
    raw = environ.get(ENV_ALLOW_WRITES)
    if raw is None:
        return False, DEFAULT_SOURCE
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True, ENV_ALLOW_WRITES
    if value in _FALSE_VALUES:
        return False, ENV_ALLOW_WRITES
    raise ConfigError(
        f"{ENV_ALLOW_WRITES}={raw!r} is not recognised. Use one of 1, true, yes, on "
        "to enable writes, or 0, false, no, off to keep the server read-only."
    )


def resolve_gcs_backend(flag: str | None, environ: Mapping[str, str]) -> tuple[str, str]:
    if flag is not None:
        return flag, "--gcs-backend"
    raw = environ.get(ENV_GCS_BACKEND)
    if raw is None or not raw.strip():
        return "auto", DEFAULT_SOURCE
    value = raw.strip().lower()
    if value not in gcs.BACKENDS:
        raise ConfigError(
            f"{ENV_GCS_BACKEND}={raw!r} is not recognised. Use one of: {', '.join(gcs.BACKENDS)}."
        )
    return value, ENV_GCS_BACKEND


def _normalize_root_url(url: str, source: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme != "https" or not parsed.netloc:
        raise ConfigError(
            f"root_url from {source} must be an https:// URL such as "
            f"https://api.firecloud.org/api/, got {url!r}."
        )
    return url.strip().rstrip("/") + "/"


def _fissconfig_paths() -> list[str]:
    """The files FISS reads, in the order it reads them (later files win)."""
    return [
        os.path.join(os.path.expanduser("~"), FISSCONFIG_NAME),
        os.path.join(os.getcwd(), FISSCONFIG_NAME),
    ]


def _fissconfig_root_url_source() -> str | None:
    """Path of the .fissconfig whose root_url FISS uses, or None."""
    source = None
    for path in _fissconfig_paths():
        parser = configparser.ConfigParser()
        if parser.read(path) and parser.has_option(parser.default_section, "root_url"):
            source = path
    return source


def apply_root_url(flag: str | None, environ: Mapping[str, str]) -> tuple[str, str]:
    """Load .fissconfig into FISS, then apply a root_url override if one is set.

    Returns the root_url FISS will use and where it came from. Other .fissconfig
    keys (including `credentials`, which sets GOOGLE_APPLICATION_CREDENTIALS)
    apply whichever root_url wins.
    """
    try:
        fccore.config_parse()
    except (configparser.Error, ValueError) as exc:
        raise ConfigError(f"Cannot read {FISSCONFIG_NAME}: {exc}") from exc

    if flag is not None:
        url = _normalize_root_url(flag, "--root-url")
        source = "--root-url"
    elif environ.get(ENV_ROOT_URL, "").strip():
        url = _normalize_root_url(environ[ENV_ROOT_URL], ENV_ROOT_URL)
        source = ENV_ROOT_URL
    else:
        url = fccore.config_get("root_url")
        return url, _fissconfig_root_url_source() or FISS_DEFAULT_SOURCE

    fccore.config_set("root_url", url)
    return url, source
