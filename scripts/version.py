#!/usr/bin/env python3
"""Release version, kept identical in every file that declares it (git flow, CONTRIBUTING.md).

Files, when present: backend/pom.xml (project version), backend/pyproject.toml ([project] version),
frontend/package.json and frontend/package-lock.json. Same script in the three service repositories (alex-app.fr,
mcp.alex-app.fr, ocr.alex-app.fr); the Obsidian plugin has its own (scripts/version-bump.mjs, check-version.mjs).

  scripts/version.py get                                   current version
  scripts/version.py bump patch|minor|major|beta|current   new version written everywhere, printed
  scripts/version.py bump 1.2.3[-beta.4]                   explicit version
  scripts/version.py check [X.Y.Z]                         files agree (and equal X.Y.Z): exit 1 otherwise

Versions are X.Y.Z or X.Y.Z-beta.N; the git tag is vX.Y.Z (workflow release.yaml).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-beta\.(\d+))?$")


def _pom(text: str, new: str | None) -> tuple[str, str]:
    # project version: the first <version> after </parent> (or after <artifactId> without a parent)
    start = text.find("</parent>")
    start = text.find("<artifactId>") if start < 0 else start
    m = re.compile(r"<version>([^<]+)</version>").search(text, start)
    if not m:
        raise ValueError("no project <version>")
    if new is None:
        return m.group(1), text
    return new, text[: m.start(1)] + new + text[m.end(1) :]


def _pyproject(text: str, new: str | None) -> tuple[str, str]:
    m = re.search(r'(?ms)^\[project\].*?^version\s*=\s*"([^"]+)"', text)
    if not m:
        raise ValueError("no [project] version")
    if new is None:
        return m.group(1), text
    return new, text[: m.start(1)] + new + text[m.end(1) :]


def _json(count: int):
    # package.json: the top-level "version"; package-lock.json: top-level and packages[""] (the first two)
    def edit(text: str, new: str | None) -> tuple[str, str]:
        found = list(re.finditer(r'"version":\s*"([^"]+)"', text))[:count]
        if len(found) < count:
            raise ValueError('no "version"')
        if new is None:
            versions = {m.group(1) for m in found}
            return (found[0].group(1) if len(versions) == 1 else " / ".join(sorted(versions))), text
        for m in reversed(found):
            text = text[: m.start(1)] + new + text[m.end(1) :]
        return new, text

    return edit


FILES = {
    "backend/pom.xml": _pom,
    "backend/pyproject.toml": _pyproject,
    "frontend/package.json": _json(1),
    "frontend/package-lock.json": _json(2),
}


def declared() -> dict[str, str]:
    out = {}
    for name, edit in FILES.items():
        path = ROOT / name
        if path.exists():
            out[name] = edit(path.read_text(encoding="utf-8"), None)[0]
    if not out:
        raise SystemExit("no version file found")
    return out


def problems(expected: str | None = None) -> list[str]:
    found = declared()
    issues = [f"{name}: {v} is not X.Y.Z[-beta.N]" for name, v in found.items() if not SEMVER.match(v)]
    if len(set(found.values())) > 1:
        issues.append("versions differ: " + ", ".join(f"{n}={v}" for n, v in found.items()))
    if expected is not None and set(found.values()) != {expected}:
        issues.append(f"expected {expected} (release branch), found " + ", ".join(sorted(set(found.values()))))
    return issues


def next_version(current: str, bump: str) -> str:
    m = SEMVER.match(current)
    if not m:
        raise SystemExit(f"invalid current version: {current}")
    maj, mnr, pat = int(m[1]), int(m[2]), int(m[3])
    beta = None if m[4] is None else int(m[4])
    if SEMVER.match(bump):
        return bump
    if bump == "current":
        return current
    if bump == "major":
        return f"{maj + 1}.0.0"
    if bump == "minor":
        return f"{maj}.{mnr + 1}.0"
    if bump == "patch":
        return f"{maj}.{mnr}.{pat + 1}" if beta is None else f"{maj}.{mnr}.{pat}"  # 0.2.0-beta.3 -> 0.2.0
    if bump == "beta":
        return f"{maj}.{mnr}.{pat + 1}-beta.1" if beta is None else f"{maj}.{mnr}.{pat}-beta.{beta + 1}"
    raise SystemExit(f"unknown bump: {bump} (patch, minor, major, beta, current or X.Y.Z)")


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "get":
        if issues := problems():
            print("\n".join(issues), file=sys.stderr)
            return 1
        print(next(iter(declared().values())))
        return 0
    if cmd == "check":
        issues = problems(argv[2] if len(argv) > 2 else None)
        print("\n".join(issues) or f"version {next(iter(declared().values()))}", file=sys.stderr if issues else sys.stdout)
        return 1 if issues else 0
    if cmd == "bump" and len(argv) == 3:
        if SEMVER.match(argv[2]):
            new = argv[2]  # explicit: also aligns files that disagree
        elif issues := problems():
            print("\n".join(issues), file=sys.stderr)
            return 1
        else:
            new = next_version(next(iter(declared().values())), argv[2])
        for name, edit in FILES.items():
            path = ROOT / name
            if path.exists():
                path.write_text(edit(path.read_text(encoding="utf-8"), new)[1], encoding="utf-8")
        print(new)
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
