use crate::api::ports::Registry as Port;
use crate::listing::show_owned as show;
mod issuance;
mod render;

use crate::api::models as m;
use fleet_cli_core::{Failure, Input, segment};
use fleet_cli_domain::{HostId, RunnerId, enrollment::Request};
use serde_json::json;

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    let (group, verb) = i
        .command()
        .split_once(' ')
        .ok_or_else(|| Failure::usage("expected registry command"))?;
    let host = group == "runner-host";
    let (kind, plural, id_key) = if host {
        ("host", "hosts", "host_id")
    } else {
        ("runner", "runners", "runner_id")
    };
    let id = i.arg(id_key).unwrap_or_default();
    let mut path = format!("/api/{plural}");
    if !matches!(verb, "add" | "list" | "enroll") {
        path += &format!("/{}", segment(id)?);
    }
    Ok(match verb {
        "list" => {
            let mut req = c.request("GET", path);
            if i.has("all") {
                req = req.query("include_retired", true);
            }
            if host {
                show(i, req.decode::<m::HostRegistryListResponse>()?, |v| {
                    render::list(&v.hosts, group, plural, |h| &h.host_name, render::host_line)
                })
            } else {
                show(i, req.decode::<m::RunnerRegistryListResponse>()?, |v| {
                    render::list(
                        &v.runners,
                        group,
                        plural,
                        |r| &r.runner_name,
                        render::runner_line,
                    )
                })
            }
        }
        "get" => {
            let req = c.request("GET", path);
            if host {
                show(i, req.decode()?, render::host)
            } else {
                show(i, req.decode()?, render::runner)
            }
        }
        "move" if host => {
            let body = match (i.arg("before"), i.arg("after"), i.has("front")) {
                (Some(id), None, false) => json!({"before": id}),
                (None, Some(id), false) => json!({"after": id}),
                (None, None, true) => json!({"front": true}),
                _ => {
                    return Err(Failure::usage(
                        "name exactly one of --before, --after or --front",
                    ));
                }
            };
            let req = c.request("POST", format!("{path}/move")).json(body);
            show(i, req.decode()?, render::host)
        }
        "next" => {
            let next = format!("{path}/next-claim");
            let a = c.request("GET", &next).decode::<m::NextClaimResponse>()?;
            if a.value.passed_total < 0 {
                return Err(c.unreadable("GET", &next));
            }
            show(i, a, render::next_claim)
        }
        "add" | "enroll" => {
            let bad_id = || Failure::local("invalid runner id");
            let request = match (verb, host) {
                ("add", true) => Request::AddHost {
                    name: i.arg("name"),
                    adopt: i.many("adopt"),
                },
                ("add", false) => Request::AddRunner {
                    name: i.arg("name"),
                    projects: i.many("project"),
                    host: i.arg("host"),
                },
                (_, true) => Request::EnrollHost(HostId::new(id).ok_or_else(bad_id)?),
                (_, false) => Request::EnrollRunner(RunnerId::new(id).ok_or_else(bad_id)?),
            };
            issuance::run(i, c, request)?
        }
        "adopt" | "release" => {
            let action = if verb == "adopt" {
                "adoptions"
            } else {
                "releases"
            };
            let ids = i.many("runner_ids");
            let a = c
                .request("POST", format!("{path}/{action}"))
                .json(json!({"runner_ids":ids}))
                .decode::<m::HostRegistryView>()?;
            show(i, a, |_| {
                if verb == "adopt" {
                    format!("adopted {} under host {id}", ids.join(", "))
                } else {
                    format!("released {} from host {id}", ids.join(", "))
                }
            })
        }
        "pause" | "resume" | "reinstate" => {
            let a = c
                .request("POST", format!("{path}/{verb}"))
                .json(json!({}))
                .decode::<m::RunnerRegistryView>()?;
            show(i, a, |r| {
                if verb == "reinstate" {
                    return format!("runner {id} is reinstated — enroll it to mint a fresh token");
                }
                let state = if r.hub_paused { "paused" } else { "running" };
                let mut line = format!("runner {id} is now {state} (at the hub)");
                if r.locally_paused {
                    line += &format!(
                        "\nnote: runner {id} also paused itself — clear that with `winter runner start`"
                    );
                }
                line
            })
        }
        "retire" => {
            let req = c
                .request("POST", format!("{path}/retire"))
                .json(json!({"force":i.has("force")}));
            let retired = |released: &[String]| {
                let mut line = format!("{kind} {id} is retired");
                if !released.is_empty() {
                    line += &format!("\nreleased: {}", render::join(released));
                }
                line
            };
            if host {
                show(i, req.decode::<m::HostRetireResponse>()?, |v| {
                    retired(&v.released_chunk_ids)
                })
            } else {
                show(i, req.decode::<m::RunnerRetireResponse>()?, |v| {
                    retired(&v.released_chunk_ids)
                })
            }
        }
        "revoke-token" => {
            let req = c
                .request("POST", format!("{path}/token-revocations"))
                .json(json!({}));
            let line = format!("revoked {id}'s token — enroll it to mint a fresh one");
            if host {
                show(i, req.decode::<m::HostTokenRevocationResponse>()?, |_| line)
            } else {
                show(i, req.decode::<m::RunnerTokenRevocationResponse>()?, |_| {
                    line
                })
            }
        }
        _ => return Err(Failure::usage("unknown registry command")),
    })
}
