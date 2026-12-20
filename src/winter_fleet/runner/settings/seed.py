"""The whole seed of a settings record: what a file would put in it, and the write-side step that seeds one runner's."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from winter_fleet.foundation.config_keys import ConfigView
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.settings_record.decision import seed_choice
from winter_fleet.foundation.settings_record.validator import Validate
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.runner.settings.ports import IWriteRunnerSettings
from winter_fleet.runner.transactions import IRunnerTransactions, runner_lock


@domain_model
@dataclass(frozen=True)
class SeedPlan:
    """What a whole seed would take from the file: the keys still open to it, and every entry it would make."""

    keys: tuple[str, ...]
    pending: Mapping[str, Entry]


def plan_seed(
    existing: Mapping[str, Entry], keys: Sequence[str], file: ConfigView, aliases: Mapping[str, str] | None = None
) -> SeedPlan:
    """Plan the whole seed of ``keys``; ``aliases`` maps a legacy spelling to its replacement.

    An alias and its replacement are one authored setting: once either has an entry, neither spelling is seeded."""
    if aliases:
        blocked = {alias for alias, key in aliases.items() if key in existing}
        blocked.update(key for alias, key in aliases.items() if alias in existing)
        keys = [key for key in keys if key not in blocked]
    return SeedPlan(tuple(keys), {key: Entry(value) for key, value in seed_choice(existing, keys, file).items()})


class RunnerSettingsSeed:
    """Seeds one runner's record from its boot-held file entry."""

    def __init__(
        self,
        store: IWriteRunnerSettings,
        authored: ConfigView,
        keys: Sequence[str],
        aliases: Mapping[str, str],
        transactions: IRunnerTransactions,
        runner_id: str,
        *,
        validate: Validate,
    ) -> None:
        self._store = store
        self._authored = authored
        self._keys = tuple(keys)
        self._aliases = aliases
        self._transactions = transactions
        self._runner_id = runner_id
        self._validate = validate

    def run(self) -> None:
        with self._transactions.begin() as unit:
            self._store.seed(
                self._authored,
                (*self._keys, *self._aliases),
                validate=self._validate,
                aliases=self._aliases,
                transaction=unit.lock_set(keys=[runner_lock(self._runner_id)]),
            )
