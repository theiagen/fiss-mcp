#!/usr/bin/env python3
"""Check that a built wheel contains every skill file from the source tree.

Each src/terra_mcp/skills/<name>/SKILL.md must appear in the wheel as
terra_mcp/skills/<name>/SKILL.md. Exits 0 when every wheel passes, 1 otherwise.
Standard library only.

Usage: python scripts/check_wheel_skills.py dist/terra_mcp-*.whl
"""

import argparse
import sys
import zipfile
from pathlib import Path

DEFAULT_SKILLS_DIR = Path(__file__).resolve().parent.parent / "src" / "terra_mcp" / "skills"
WHEEL_PREFIX = "terra_mcp/skills"


def expected_members(skills_dir: Path) -> list[str]:
    return sorted(
        f"{WHEEL_PREFIX}/{path.parent.name}/{path.name}" for path in skills_dir.glob("*/SKILL.md")
    )


def check_wheel(wheel: Path, expected: list[str]) -> list[str]:
    """Return the expected members missing from `wheel`."""
    with zipfile.ZipFile(wheel) as archive:
        present = set(archive.namelist())
    return [member for member in expected if member not in present]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("wheels", nargs="+", type=Path, help="wheel files to check")
    parser.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    args = parser.parse_args(argv)

    expected = expected_members(args.skills_dir)
    if not expected:
        print(f"error: no SKILL.md files under {args.skills_dir}", file=sys.stderr)
        return 1

    failed = False
    for wheel in args.wheels:
        if not wheel.is_file():
            print(f"error: wheel not found: {wheel}", file=sys.stderr)
            failed = True
            continue
        try:
            missing = check_wheel(wheel, expected)
        except zipfile.BadZipFile as exc:
            print(f"error: {wheel} is not a valid wheel: {exc}", file=sys.stderr)
            failed = True
            continue
        if missing:
            print(f"error: {wheel} is missing {len(missing)} skill file(s):", file=sys.stderr)
            for member in missing:
                print(f"  {member}", file=sys.stderr)
            failed = True
        else:
            print(f"{wheel}: all {len(expected)} skill files present")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
