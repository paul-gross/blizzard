"""One settings record's write and seed, over its rows on a transaction the caller has locked — the runner's and the
host's records alike."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from winter_fleet.foundation.config_keys import ConfigView
from winter_fleet.foundation.settings_record.decision import decide
from winter_fleet.foundation.settings_record.refusals import SettingsInvalid
from winter_fleet.foundation.settings_record.validator import Validate
from winter_fleet.foundation.settings_record.vocabulary import SEED, Change, Door, Entry, FieldChange
from winter_fleet.runner.settings.ports import IAppendSettingsChange, ISettingsRows
from winter_fleet.runner.settings.seed import plan_seed


class SettingsWrites[C]:
    """Writes one settings record through its rows and its own change-row append."""

    def __init__(self, rows: ISettingsRows[C], append_change: IAppendSettingsChange[C]) -> None:
        self._rows = rows
        self._append_change = append_change

    def apply(
        self,
        conn: C,
        change: Change,
        *,
        if_match: int | None,
        validate: Validate,
        door: Door,
        actor: str,
        apply_id: str | None,
    ) -> tuple[FieldChange, ...]:
        """Decide, validate the whole candidate, then write only a moved diff."""
        decision = decide(self._rows.revision(conn), self._rows.entries(conn), change, if_match=if_match)
        errors = validate(decision.candidate)
        if errors:
            raise SettingsInvalid(errors)
        if not decision.diff:
            return ()
        revision = self._rows.bump_revision(conn)
        self._rows.write_entries(conn, {field.key: field.new for field in decision.diff}, revision=revision)
        self._append_change(
            conn, diff=decision.diff, op=change.op, door=door, actor=actor, apply_id=apply_id, revision=revision
        )
        return decision.diff

    def seed(
        self,
        conn: C,
        file: ConfigView,
        keys: Sequence[str],
        *,
        validate: Validate,
        aliases: Mapping[str, str] | None = None,
    ) -> None:
        """Seed every key the plan takes from ``file``, one revision each."""
        plan = plan_seed(self._rows.entries(conn), keys, file, aliases)

        # Validate the complete resulting seed, not transient prefixes: related keys can be valid only together.
        def validate_seed(entries: Mapping[str, Entry]) -> Mapping[str, str]:
            return validate({**plan.pending, **entries})

        for key, entry in plan.pending.items():
            self.apply(
                conn,
                Change("seed", sets={key: entry.value}),
                if_match=self._rows.revision(conn),
                validate=validate_seed,
                door=SEED,
                actor=SEED,
                apply_id=None,
            )
