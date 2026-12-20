"""The click command classes of the hub verbs that act on local state.

A :class:`LocalCommand` reads its inputs from the carrier, runs its preconditions, and hands its callback collaborators
resolved from the one container its local root builds. What it names of the daemon — areas, collaborator types, graph
shape, preconditions and refusals — it names lazily, so a module holding client verbs beside it loads none of it."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click

from winter_fleet.foundation.roles import dto
from winter_fleet.hub.cli.local_collaborators import HubLocalCollaborators

if TYPE_CHECKING:
    from winter_fleet.cli.command_root import Area
    from winter_fleet.foundation.registry.scopes import ScopeValue
    from winter_fleet.hub.cli.local_root import GraphShape
    from winter_fleet.hub.config import HubConfig


@dto
@dataclass(frozen=True)
class LocalInputs:
    """What a verb's preconditions leave for its root: the resolved config, and the values the verb's areas borrow."""

    config: HubConfig
    values: tuple[ScopeValue[Any], ...] = ()


#: A verb's preconditions, run before its store opens; it consumes the parameters it reads out of ``params``.
type Prepare = Callable[[HubLocalCollaborators, dict[str, Any]], LocalInputs]


def load_config(inputs: HubLocalCollaborators, directory: str, *, allow_external_db: bool = False) -> HubConfig:
    """The runtime root's config, read with the carrier's inputs."""
    from winter_fleet.hub.config import HubConfig

    return HubConfig.load(
        Path(directory),
        allow_external_db=allow_external_db,
        flag_registry=inputs.flag_registry,
        strict=inputs.strict,
        environ=inputs.environ,
    )


class LocalCommand(click.Command):
    """An offline verb over one local root. ``refusals`` are the failures it answers as a ``ClickException``."""

    def __init__(
        self,
        *args: Any,
        graph: Callable[[], GraphShape],
        areas: Callable[[], Sequence[Area]],
        collaborators: Callable[[], Mapping[str, type[object]]],
        prepare: Prepare,
        refusals: Callable[[], tuple[type[Exception], ...]],
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.graph = graph
        self.areas = areas
        self.collaborators = collaborators
        self._prepare = prepare
        self._refusals = refusals

    def invoke(self, ctx: click.Context) -> Any:
        from winter_fleet.hub.cli.local_root import local_root

        carrier = HubLocalCollaborators.offline(ctx)
        try:
            prepared = self._prepare(carrier, ctx.params)
            collaborators = self.collaborators()
            taken = sorted(set(ctx.params) & set(collaborators))
            if taken:
                raise ValueError(f"{self.name}: collaborators named like parameters: {', '.join(taken)}")
            with local_root(
                prepared.config,
                carrier,
                graph=self.graph(),
                areas=self.areas(),
                values=prepared.values,
                owner=ctx.command_path,
                collaborators=collaborators,
            ) as resolved:
                ctx.params.update(resolved)
                return super().invoke(ctx)
        except self._refusals() as exc:
            raise click.ClickException(str(exc)) from exc


class StoreMoveCommand(click.Command):
    """``init`` and ``migrate``: the store moves outside any container. The callback takes the carrier as ``inputs``,
    as ``open_event_log`` the opener of the one local root a move is recorded through, and as ``stored_setting_keys``
    the reader of the settings the store holds."""

    def invoke(self, ctx: click.Context) -> Any:
        from winter_fleet.hub.cli.local_root import event_log_opener, stored_setting_keys_reader

        carrier = HubLocalCollaborators.offline(ctx)
        ctx.params.update(
            inputs=carrier,
            open_event_log=event_log_opener(carrier),
            stored_setting_keys=stored_setting_keys_reader(),
        )
        return super().invoke(ctx)
