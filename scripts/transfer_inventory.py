"""Inventory what a repository move must preserve, and compare it before and after. Reads only; prints to stdout.

    snapshot <owner/repo>... [--sources FILE] [--repositories FILE]  > before.json
    compare <before.json> <after.json> --move <old>=<new>...
    checkouts <directory>... --move <old>=<new>...

`snapshot` records each repository's id, refs, releases, issues and pull requests, with the hub's bindings taken from
`winter hub source list --json` and `winter hub repo list --include-retired --json`. `checkouts` finds every clone under
the directories whose remotes still name an old address. `compare` and `checkouts` exit 1 when they find anything.
"""

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

Json = dict[str, Any]
Run = Callable[[list[str]], str]

_SLUG = re.compile(r"[/:]([^/:]+/[^/:]+?)(?:\.git)?/?$")
_HOSTS = ("git@github.com:", "https://github.com/", "ssh://git@github.com/")
_CHECKOUT_DEPTH = 4


def run(command: list[str]) -> str:
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout


def _pages(run: Run, path: str) -> list[Json]:
    pages: list[list[Json]] = json.loads(run(["gh", "api", "--paginate", "--slurp", path]))
    return [item for page in pages for item in page]


def repository(slug: str, run: Run = run) -> Json:
    """One repository's identity and contents, or the reason it cannot be read."""
    try:
        facts: Json = json.loads(run(["gh", "api", f"repos/{slug}"]))
        refs = run(["git", "ls-remote", f"git@github.com:{slug}.git", "refs/heads/*", "refs/tags/*"])
        releases = _pages(run, f"repos/{slug}/releases?per_page=100")
        issues = _pages(run, f"repos/{slug}/issues?state=all&per_page=100")
        pulls = _pages(run, f"repos/{slug}/pulls?state=open&per_page=100")
    except subprocess.CalledProcessError as error:
        return {"error": (error.stderr or str(error)).strip()}
    return {
        # GitHub answers an old address with the moved repository, so the name it gives back exposes a redirect.
        "name": facts["full_name"],
        "id": facts["id"],
        "visibility": facts["visibility"],
        "permissions": sorted(name for name, held in facts.get("permissions", {}).items() if held),
        "refs": {ref: sha for sha, ref in (line.split("\t") for line in refs.splitlines())},
        "releases": {
            release["tag_name"]: {asset["name"]: asset.get("digest") for asset in release["assets"]}
            for release in releases
        },
        "issues": {str(issue["number"]): f"{issue['id']} {issue['state']}" for issue in issues},
        "pull_heads": {str(pull["number"]): pull["head"]["sha"] for pull in pulls},
    }


def bindings(sources: Path | None, repositories: Path | None) -> Json:
    """The hub's records that name a repository, by record id."""
    found: Json = {}
    for path, key in ((sources, "work_source_id"), (repositories, "repository_id")):
        items: list[Json] = json.loads(path.read_text()) if path else []
        for item in items:
            if item[key] is None:  # the hub's built-in source names no repository
                continue
            address = item["locator"] if path == sources else f"{item['owner']}/{item['repo']}"
            kept = {name: item[name] for name in ("slug", "forge_id", "retired")}
            found[item[key]] = {**kept, "address": address}
    return found


def _changes(what: str, before: Json, after: Json) -> Iterator[str]:
    for key in sorted(before.keys() | after.keys()):
        if key not in after:
            yield f"{what} {key}: missing"
        elif key not in before:
            yield f"{what} {key}: not there before"
        elif before[key] != after[key]:
            yield f"{what} {key}: expected {before[key]}, found {after[key]}"


def compare(before: Json, after: Json, moves: dict[str, str]) -> list[str]:
    """Every difference beyond the moves themselves, each as a sentence."""
    problems: list[str] = []
    for old, was in before["repositories"].items():
        new = moves.get(old, old)
        now = after["repositories"].get(new)
        if now is None:
            redirect = after["repositories"].get(old, {}).get("name") == new
            read = f": it read {old}, which is a redirect" if redirect else ""
            problems.append(f"{new}: not in the later snapshot{read}")
            continue
        unreadable = [
            f"{slug}: unreadable: {side['error']}" for slug, side in ((old, was), (new, now)) if "error" in side
        ]
        if unreadable:
            problems += unreadable
            continue
        found = [f"answers as {now['name']}, so this address is a redirect"] if now["name"] != new else []
        found += [f"{fact} {was[fact]} became {now[fact]}" for fact in ("id", "visibility") if was[fact] != now[fact]]
        found += [f"permission {name} lost" for name in was["permissions"] if name not in now["permissions"]]
        for what in ("refs", "releases", "issues", "pull_heads"):
            found += _changes(what, was[what], now[what])
        problems += [f"{new}: {problem}" for problem in found]
    expected = {
        record: held | {"address": moves.get(held["address"], held["address"])}
        for record, held in before["bindings"].items()
    }
    return problems + list(_changes("binding", expected, after["bindings"]))


def _clones(root: Path, depth: int = _CHECKOUT_DEPTH) -> Iterator[Path]:
    if (root / ".git").exists():
        yield root
    if depth:
        for child in sorted(root.iterdir()):
            if child.is_dir() and not child.is_symlink() and child.name not in (".git", "node_modules", ".venv"):
                yield from _clones(child, depth - 1)


def checkouts(roots: list[Path], moves: dict[str, str], run: Run = run) -> list[str]:
    """Each remote still naming an old address, once per clone however many worktrees share it."""
    found: dict[tuple[str, str, str], str] = {}
    for clone in (clone for root in roots for clone in _clones(root)):
        git = ["git", "-C", str(clone)]
        shared = run([*git, "rev-parse", "--path-format=absolute", "--git-common-dir"]).strip()
        for line in run([*git, "remote", "-v"]).splitlines():
            remote, url, use = line.split()
            slug = _SLUG.search(url)
            if slug is None or slug[1] not in moves:
                continue
            custom = "" if url.startswith(_HOSTS) else " (custom host, keep it)"
            found.setdefault((shared, remote, use), f"{clone}: {remote} {use} {url} -> {moves[slug[1]]}{custom}")
    return list(found.values())


def _move(text: str) -> tuple[str, str]:
    old, _, new = text.partition("=")
    if not old or not new:
        raise argparse.ArgumentTypeError(f"{text!r} is not <old owner/repo>=<new owner/repo>")
    return old, new


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    snapshot = commands.add_parser("snapshot")
    snapshot.add_argument("repositories", nargs="+", metavar="owner/repo")
    snapshot.add_argument("--sources", type=Path)
    snapshot.add_argument("--repositories", dest="hub_repositories", type=Path)
    comparison = commands.add_parser("compare")
    comparison.add_argument("before", type=Path)
    comparison.add_argument("after", type=Path)
    clones = commands.add_parser("checkouts")
    clones.add_argument("roots", nargs="+", type=Path, metavar="directory")
    for command in (comparison, clones):
        command.add_argument("--move", action="append", type=_move, required=True, metavar="old=new")
    args = parser.parse_args(argv)

    if args.command == "snapshot":
        taken = {
            "repositories": {slug: repository(slug) for slug in args.repositories},
            "bindings": bindings(args.sources, args.hub_repositories),
        }
        print(json.dumps(taken, indent=2, sort_keys=True))
        return int(any("error" in facts for facts in taken["repositories"].values()))
    moves = dict(args.move)
    if args.command == "compare":
        problems = compare(json.loads(args.before.read_text()), json.loads(args.after.read_text()), moves)
    else:
        problems = checkouts(args.roots, moves)
    print("\n".join(problems) or "OK: nothing to report")
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(main())
