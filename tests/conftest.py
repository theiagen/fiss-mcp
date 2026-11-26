"""Shared test fixtures.

`terra_mcp.gcs` keeps process-lifetime state on purpose: the resolved backend,
a cached `storage.Client`, a `requests.Session` and refreshed credentials. That
is right for a long-lived server and wrong for a test suite, where almost every
test patches `storage.Client` and would otherwise inherit the previous test's
mock. The FISS configuration (root_url), the FISS session and the server's
ALLOW_WRITES flag are process-wide too. Reset all of it around every test.
"""

import pytest
from firecloud import api as fapi
from firecloud import fccore

from terra_mcp import gcs
from terra_mcp import server as terra_server

_FISS_CONFIG = dict(fccore.config_get_all())


def _reset():
    gcs.set_backend("auto")  # also clears the cached JSON client
    gcs._session = None
    gcs._credentials = None
    terra_server.ALLOW_WRITES = False
    vars(fapi)["__SESSION"] = None
    vars(fapi)["__USER_ID"] = None
    config = fccore.config_get_all()
    config.clear()
    config.update(_FISS_CONFIG)


@pytest.fixture(autouse=True)
def reset_process_state():
    _reset()
    yield
    _reset()
