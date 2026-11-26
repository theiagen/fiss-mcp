# FOR-DEVELOPERS

`terra-mcp` is an MCP server that lets Claude read and manage Terra.Bio workspaces through the FISS client. It exposes 21 tools (workspace and data discovery, workflow monitoring, workflow configuration, data upload, read-only GCS access) and 5 skills. Five tools write to Terra and are disabled unless the server is started with `--allow-writes`.

This file explains how the project is built. User-facing setup is in `README.md`; the detailed specification and per-tool notes are in `CLAUDE.md`.

## Technical Architecture

- **One process, one identity.** The server is a local stdio process. FISS keeps a module-global authorized session, so one process can act as only one Google account. Each user installs their own copy with their own Application Default Credentials. A hosted multi-user server was rejected for this reason.
- **Read-only by default.** Write tools call `_check_write_access` first and return an actionable error unless `--allow-writes` or `TERRA_MCP_ALLOW_WRITES=1` was set.
- **Explicit workspaces.** Every tool takes `workspace_namespace` and `workspace_name`. There is no current workspace.
- **Bounded responses.** Tools return summaries by default and need an explicit parameter for detail: `get_job_metadata` has summary and extract modes, `get_entities` is paged and refuses pages over `max_response_bytes`, logs are truncated to the first 5K and last 20K characters, `read_gcs_object` caps at 100 KB.
- **Startup sequence** (`server.py`): import, `auth.install_fiss_session_guard()`, build the FastMCP instance, register skills. `main()` parses flags, resolves settings through `config.py`, applies `root_url`, then runs the server on stdio or runs `doctor`.
- **Settings** (`config.py`): flag, then environment variable, then `.fissconfig` (`root_url` only), then default. Each value is reported with its source.
- **Credential guard** (`auth.py`): checks Application Default Credentials before FISS opens a session and turns a missing or expired credential into a `ToolError` with the command to run.
- **Two GCS backends** (`gcs.py`): the JSON API through `google-cloud-storage`, and the XML API through `requests` for sandboxes that block `storage.googleapis.com`. `auto` tries JSON, then switches to XML on a connection-level failure and keeps that choice for the process.
- **Skills**: `SKILL.md` files under `src/terra_mcp/skills/` are served as `skill://<name>/SKILL.md` resources through `SkillsDirectoryProvider`. Claude Code does not read MCP-served skills yet, so the tool docstrings carry the same guidance.

## Codebase Structure

```
src/terra_mcp/
  __init__.py     __version__ (single source of the version); imports nothing
  __main__.py     python -m terra_mcp
  server.py       FastMCP instance, 21 tools, helpers, CLI (_build_parser, main)
  config.py       flag / env / .fissconfig resolution
  auth.py         credential preflight and FISS session guard
  doctor.py       terra-mcp doctor checks
  gcs.py          JSON and XML GCS backends behind one interface
  skills/         five SKILL.md folders, shipped in the wheel
scripts/
  check_wheel_skills.py        fails if a built wheel lacks a skill
  install-claude-science.sh    macOS installer for the Claude Science sandbox
tests/            391 tests; conftest.py resets module-global state around each test
.github/workflows/
  test.yml        tests (3.11-3.13), lint, wheel smoke test
  release.yml     PyPI publish on v* tags
```

`server.py` imports `auth`, `config`, `doctor` and `gcs`. `config` imports `gcs` for the backend names and `doctor` imports `auth`. None of those four modules imports `server`.

## Technologies Used

| Technology | Use | Reason |
|---|---|---|
| FastMCP 4.2 (`>=4.2,<4.3`) | MCP server, `Context` logging, skills provider | Decorator-based tools with type-hint schemas; ships `SkillsDirectoryProvider` |
| `firecloud` (FISS) | All Terra API calls | The Broad's own client; avoids reimplementing Terra's endpoints and auth |
| `google-cloud-storage` | GCS reads (JSON backend) | Official client with retries and range reads |
| `requests` + `google-auth` | GCS XML backend | Works through `{bucket}.storage.googleapis.com`, the only GCS host some sandboxes allow |
| `google-cloud-batch` | `get_batch_job_status` | Batch job events show infrastructure failures (docker pull, preemption, OOM, quota) |
| `socksio` | httpx SOCKS support | Needed to start inside a sandbox that sets `ALL_PROXY=socks5h://...` |
| uv | Install, lock file, CI, clean-room smoke test | `uv tool install` gives users an isolated install with a `terra-mcp` executable; `uv.lock` makes CI reproducible |
| setuptools | Build backend | Dynamic version from `__version__` and package-data for skills |
| pytest, pytest-asyncio | Tests | All tools are async; FISS and GCS are mocked |
| ruff 0.16.5 | Lint and format | One pinned version in the dev extra and CI |
| PyPI trusted publishing | Release | OIDC from GitHub Actions, no stored API token |

Python 3.11 or newer is required because FastMCP 4.2 requires it.

## Release

1. Raise `__version__` in `src/terra_mcp/__init__.py` and merge to `main`.
2. Tag `vX.Y.Z` and push the tag. `release.yml` checks that the tag matches `__version__`, builds, checks the skills, publishes to PyPI and creates a GitHub release.

One-time setup before the first release: the `terra-mcp` project does not exist on PyPI yet, so add a pending trusted publisher at https://pypi.org/manage/account/publishing/ with owner `broadinstitute`, repository `fiss-mcp`, workflow `release.yml` and environment `pypi`. Create the `pypi` environment in the GitHub repository. The publisher owner and repository must match the GitHub repository that runs the workflow. Until the first release is published, `uv tool install terra-mcp` has nothing to install; use a clone (`uv sync --extra dev`).

## Lessons Learned

- **`.fissconfig` was ignored.** Nothing called `fccore.config_parse()`, so `root_url` and `credentials` in the file had no effect. `config.apply_root_url` now calls it. A `.fissconfig` in the working directory overrides the one in the home directory.
- **FISS can hang the server.** With no credentials, `_set_session` runs `gcloud auth application-default login` as a child process that inherits the stdio pipes used for JSON-RPC. `auth.py` checks credentials first and stubs `fapi.subprocess`. Nothing is cached after a failure.
- **`fastmcp run` and `fastmcp dev` ignore flags.** They import the module and never call `main()`, so `--allow-writes`, `--root-url` and `--gcs-backend` have no effect. Launch with `terra-mcp` or `python -m terra_mcp`.
- **`ctx.*` calls must be awaited.** In FastMCP 3 and later they are coroutines. An unawaited call drops the message. A test walks the AST and fails on any unawaited call, so helpers that log must be `async`.
- **Measure before blaming latency.** `get_entities` was slow because the whole table was 37 MB, not because Terra was slow. Paging plus column selection reduced one page to 28 KB. `list_workspaces` fell from 20.7 MB to 0.43 MB by requesting four fields.
- **`include_key` drops nested data.** `get_workflow_metadata(include_key=["calls", ...])` returns `calls: {}`. Use `exclude_key`.
- **Bound the GCS probe.** The library's default retry policy retries a blocked proxy for 120 s, longer than a client timeout. While the backend is undecided, JSON calls use a 10 s retry deadline. Fallback detection walks `__cause__` because a bounded retry raises `RetryError`, not the connection error.
- **Packaging pitfalls.** Skills are not Python files, so they need `package-data`; a wheel built without it starts and serves no skills. `scripts/check_wheel_skills.py` guards this in CI. `uv sync` omits the dev tools because they are optional dependencies; use `uv sync --extra dev`. Keep `__init__.py` free of imports, or launching `server.py` as a script loads the module twice.
- **Pin below the next FastMCP minor.** 4.3 removes the old skills import path and has further deprecations pending.
- **`doctor` cannot detect a wrong `root_url`.** The account check calls `fapi.whoami`, which calls `health()` on the root and does not check the HTTP status. Any host that answers passes. Only connection errors fail it.
- **Verify claims before documenting them.** The README said `gcloud` is required at import; it is not. The README and the Portability notes in `CLAUDE.md` also said `root_url` in `.fissconfig` is honoured. That note had only checked that `fccore.config_parse()` reads the file, and the server never called it. Check the source or run the code.

## Known Gaps

- MCP `serverInfo.version` reports FastMCP's version, not `__version__`.
- Credential `ToolError`s are not mirrored to stderr through `_log_error`.
- `release.yml` publishes without running the tests.
- The sdist includes `tests/`.
- The workflows have not run on GitHub yet.
- Claude Science installation is macOS only; Windows needs a different connector layout.
