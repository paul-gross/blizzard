use fleet_cli_core::{Failure, Input};
use selection::runner_id;
use std::process::ExitCode;

mod api {
    include!(concat!(env!("OUT_DIR"), "/runner.rs"));
}
mod artifacts;
mod leases;
mod membership;
mod operator;
mod pause;
mod recovery;
mod selection;
mod settings;
mod status;
mod worker;
mod worker_evidence;

fn main() -> ExitCode {
    // SAFETY: called from the single-threaded entry point.
    unsafe {
        fleet_cli_core::run(
            "runner",
            env!("CARGO_PKG_VERSION"),
            include_str!("../commands.json"),
            dispatch,
        )
    }
}

fn dispatch(i: &Input) -> Result<String, Failure> {
    match i.area() {
        "leases" => worker::run(i, leases::run),
        "artifacts" => worker::run(i, artifacts::run),
        "worker_evidence" => worker::run(i, worker_evidence::run),
        "status" => status::run(
            i,
            &operator::client(i)?.port()?,
            &fleet_cli_core::clock::Monotonic,
        ),
        "pause" => pause::run(i, &operator::client(i)?.port()?),
        "membership" => membership::run(i, &operator::client(i)?.port()?),
        "settings" => settings::run(i, &operator::client(i)?.port()?),
        "recovery" => recovery::run(
            i,
            &operator::client(i)?.port()?,
            &fleet_cli_core::clock::Monotonic,
        ),
        area => unreachable!("unknown Runner command area {area}"),
    }
}
