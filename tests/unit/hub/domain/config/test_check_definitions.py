"""Local definitions, link inheritance and edit identity."""

import pytest

from winter_fleet.hub.domain.config.check_definitions import CheckEdit, Definition, Effective, InvalidCheck, collection


@pytest.mark.parametrize("slug", ["", "_lint", "-lint", "lint:test", "lint/test", "test\n", "A", "é", "a.b", "x y"])
def test_invalid_slugs(slug: str) -> None:
    with pytest.raises(InvalidCheck, match="slug"):
        Definition(slug, "echo ok")


@pytest.mark.parametrize("command", ["", " \t\n", "echo\0ok"])
def test_invalid_commands(command: str) -> None:
    with pytest.raises(InvalidCheck, match="command"):
        Definition("test", command)


def test_whole_override_and_removal_after_a_base_edit() -> None:
    command = "  printf 'a b' \n"
    override = Definition("9_a--_", command)
    first = Definition("9_a--_", "base", "changed")
    current = collection("link", 0, (), (first,))
    rows = CheckEdit(0, definition=override).apply(current, "link")
    newer = Definition(first.slug, "updated", "changed")
    view = collection("link", 1, rows, (newer,))
    assert view.effective == (Effective(first.slug, command, "always", source="link", overrides=True),)
    removed = CheckEdit(1, slug=first.slug).apply(view, "link")
    assert collection("link", 2, removed, (newer,)).effective == (
        Effective(first.slug, "updated", "changed", source="repository", overrides=False),
    )


def test_workspace_cannot_select_by_repository_state() -> None:
    with pytest.raises(InvalidCheck, match="policy"):
        CheckEdit(0, definition=Definition("test", "test", "changed")).apply(
            collection("workspace", 0, ()), "workspace"
        )
