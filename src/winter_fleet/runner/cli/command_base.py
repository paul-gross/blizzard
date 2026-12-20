"""A selected runner command's validated collaborator scope, shared by each command family."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import click

from winter_fleet.cli import command_root
from winter_fleet.cli import wiring as shared
from winter_fleet.foundation.registry.scopes import ScopeValues


class SelectedCommand(click.Command):
    """A command whose callback receives its declared ``collaborators``, resolved from one container built for this
    invocation. A family composes its areas through :meth:`areas` and borrows its values through :meth:`values`."""

    def __init__(
        self,
        *args: Any,
        collaborators: Mapping[str, type[object]],
        area: command_root.Area | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        taken = sorted({param.name for param in self.params} & set(collaborators))
        if taken:
            raise ValueError(f"{self.name}: collaborators named like parameters: {', '.join(taken)}")
        self.collaborators = dict(collaborators)
        self._area = area

    def areas(self) -> list[command_root.Area]:
        return [shared.register, *([self._area] if self._area is not None else [])]

    def values(self, ctx: click.Context) -> ScopeValues:
        raise NotImplementedError

    def invoke(self, ctx: click.Context) -> Any:
        values = self.values(ctx)
        with command_root.command_scope(
            self.areas(), owner=ctx.command_path, values=values, collaborators=self.collaborators
        ) as resolved:
            ctx.params.update(resolved)
            return super().invoke(ctx)
