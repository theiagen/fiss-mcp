"""Tests for scripts/check_wheel_skills.py."""

import importlib.util
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_wheel_skills.py"


@pytest.fixture(scope="module")
def checker():
    spec = importlib.util.spec_from_file_location("check_wheel_skills", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def skills_dir(tmp_path):
    root = tmp_path / "skills"
    for name in ("alpha", "beta"):
        (root / name).mkdir(parents=True)
        (root / name / "SKILL.md").write_text("---\ndescription: x\n---\n")
    return root


def make_wheel(path: Path, members: list[str]) -> Path:
    with zipfile.ZipFile(path, "w") as wheel:
        wheel.writestr("terra_mcp/__init__.py", "")
        for member in members:
            wheel.writestr(member, "x")
    return path


def run(checker, *args):
    return checker.main([str(arg) for arg in args])


def test_complete_wheel_passes(checker, skills_dir, tmp_path, capsys):
    wheel = make_wheel(
        tmp_path / "ok.whl",
        ["terra_mcp/skills/alpha/SKILL.md", "terra_mcp/skills/beta/SKILL.md"],
    )

    assert run(checker, "--skills-dir", skills_dir, wheel) == 0
    assert "2 skill files" in capsys.readouterr().out


def test_missing_skill_is_listed(checker, skills_dir, tmp_path, capsys):
    wheel = make_wheel(tmp_path / "partial.whl", ["terra_mcp/skills/alpha/SKILL.md"])

    assert run(checker, "--skills-dir", skills_dir, wheel) == 1
    err = capsys.readouterr().err
    assert "terra_mcp/skills/beta/SKILL.md" in err
    assert "terra_mcp/skills/alpha/SKILL.md" not in err


def test_wheel_without_skills_fails(checker, skills_dir, tmp_path):
    wheel = make_wheel(tmp_path / "bare.whl", [])

    assert run(checker, "--skills-dir", skills_dir, wheel) == 1


def test_skill_outside_the_package_does_not_count(checker, skills_dir, tmp_path):
    wheel = make_wheel(
        tmp_path / "misplaced.whl", ["skills/alpha/SKILL.md", "skills/beta/SKILL.md"]
    )

    assert run(checker, "--skills-dir", skills_dir, wheel) == 1


def test_missing_wheel_fails(checker, skills_dir, tmp_path, capsys):
    assert run(checker, "--skills-dir", skills_dir, tmp_path / "absent.whl") == 1
    assert "absent.whl" in capsys.readouterr().err


def test_not_a_zip_fails(checker, skills_dir, tmp_path):
    bogus = tmp_path / "bogus.whl"
    bogus.write_text("not a zip")

    assert run(checker, "--skills-dir", skills_dir, bogus) == 1


def test_no_source_skills_fails(checker, tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    wheel = make_wheel(tmp_path / "ok.whl", [])

    assert run(checker, "--skills-dir", empty, wheel) == 1
    assert "no SKILL.md" in capsys.readouterr().err


def test_every_wheel_is_checked(checker, skills_dir, tmp_path):
    good = make_wheel(
        tmp_path / "good.whl",
        ["terra_mcp/skills/alpha/SKILL.md", "terra_mcp/skills/beta/SKILL.md"],
    )
    bad = make_wheel(tmp_path / "bad.whl", [])

    assert run(checker, "--skills-dir", skills_dir, good, bad) == 1


def test_default_source_is_the_repository_skills(checker):
    assert checker.DEFAULT_SKILLS_DIR == SCRIPT.parent.parent / "src" / "terra_mcp" / "skills"
    assert len(list(checker.DEFAULT_SKILLS_DIR.glob("*/SKILL.md"))) >= 1
