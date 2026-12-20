"""Select a single applied revision below a migration tree's head."""

from alembic.script import ScriptDirectory

from winter_fleet.foundation.store.migrations import MigrationRunner


def revision_before_head(runner: MigrationRunner) -> str:
    """Find the nearest common ancestor of the head's parents, including across a merge."""
    script = ScriptDirectory(str(runner.script_location))
    head = script.get_revision("head")
    parents = head.down_revision
    assert parents is not None
    if isinstance(parents, str):
        parents = (parents,)
    ancestors = [[revision.revision for revision in script.iterate_revisions(parent, "base")] for parent in parents]
    return next(revision for revision in ancestors[0] if all(revision in branch for branch in ancestors[1:]))
