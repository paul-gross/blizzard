"""Move one runner between stopped stores, with one unit per file."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from winter_fleet.runner.hub.sealed_tokens import SealedHubToken
from winter_fleet.runner.transfer.rows import HostIngest, RunnerArrival
from winter_fleet.runner.transfer.runner_stores import IRunnerBoundStores, IRunnerStoreFiles, RunnerStoreView


@dataclass(frozen=True)
class RunnerMove:
    files: IRunnerStoreFiles
    runner_id: str

    def runner_view(self, url: str) -> RunnerStoreView:
        return self.files.runner_view(url)

    def latest_host_ingest(self, url: str) -> HostIngest | None:
        return self.files.latest_host_ingest(url)

    def sealed_hub_token(self, url: str) -> SealedHubToken | None:
        return self.files.sealed_hub_token(url)

    def copy_runner(
        self,
        source_url: str,
        destination_url: str,
        *,
        workspace_ids: Mapping[str, str] | None = None,
        bound_workspaces: Sequence[str] = (),
        arrival: RunnerArrival | None = None,
    ) -> None:
        with self.files.open_copy(source_url, destination_url, self.runner_id) as pair:
            src, dst = pair.source, pair.destination
            with src.units.read() as source, dst.units.begin() as locked:
                alongside = dst.names.named_runners(transaction=locked) if arrival is not None else ()
                copy, workspaces = pair.transfer.copy_runner_tables(
                    workspace_ids=workspace_ids or {},
                    bound_workspaces=bound_workspaces,
                    source=source,
                    transaction=locked,
                )
                rows = src.carried.carried_host_rows(transaction=source)
                dst.host_ingest.merge_host_rows(copy, rows, workspaces=workspaces, transaction=locked)
                if arrival is not None:
                    dst.host_ingest.record_host_ingest(arrival.ingest, transaction=locked)
                    dst.hosted.host([self.runner_id], arrival.hosting, alongside=alongside, transaction=locked)
                    if arrival.hub_token is not None:
                        dst.hub_tokens.seal_if_absent(
                            self.runner_id, arrival.hub_token, at=arrival.ingest.ingested_at, transaction=locked
                        )

    def remove_runner_rows(self, url: str, *, keep_counters: bool, drop_host: bool = False) -> None:
        with self.files.open(url, self.runner_id) as store, store.units.begin() as locked:
            store.removal.remove_runner_rows(keep_counters=keep_counters, transaction=locked)
            if drop_host:
                store.hub_tokens.drop(self.runner_id, transaction=locked)
                store.hosted.drop(self.runner_id, transaction=locked)


_runner_move_conforms: type[IRunnerBoundStores] = RunnerMove
