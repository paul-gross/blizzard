"""Path decisions need no filesystem and retain ordered copies."""

from pathlib import Path

from winter_fleet.runner.transfer.paths import rebase_path_keys


def test_rebase_paths_and_ordered_duplicate_copies() -> None:
    root, destination = Path("/source"), Path("/destination/r")
    nested = ("harness", "config_dir")
    paths: dict[tuple[str, ...], Path] = {
        nested: Path("ingested/rn_1/missing"),
        ("inside",): root / "shared",
        ("outside",): Path("/other/file"),
    }
    replacements, copies = rebase_path_keys(
        paths, (nested, ("absent",), ("inside",), ("outside",), nested), root, Path("ingested/rn_1"), destination
    )
    assert replacements == {nested: destination / "missing", ("inside",): destination / "shared"}
    assert copies == (
        (root / "ingested/rn_1/missing", destination / "missing"),
        (root / "shared", destination / "shared"),
        (root / "ingested/rn_1/missing", destination / "missing"),
    )


def test_only_initial_runner_prefix_is_removed() -> None:
    root = Path("/source")
    result, copies = rebase_path_keys(
        {("key",): Path("other/ingested/rn_1/file")}, (("key",),), root, Path("ingested/rn_1"), Path("/target")
    )
    assert result == {("key",): Path("/target/other/ingested/rn_1/file")}
    assert copies == ((root / "other/ingested/rn_1/file", Path("/target/other/ingested/rn_1/file")),)
