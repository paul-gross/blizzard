use crate::api::ports::Pause as Port;
use crate::selection::Host;
use fleet_cli_core::{Failure, Input, segment};
use fleet_cli_domain::RunnerId;
use fleet_cli_domain::selection::{Action, Control, ControlResult, Policy, Registration, control};
use serde_json::json;

impl Control for Host<'_, crate::api::ports::PauseScope> {
    fn set_local_pause(
        &self,
        id: &RunnerId,
        action: Action,
        actor: &str,
    ) -> Result<ControlResult, Failure> {
        let patch = crate::api::RunnerControlPatch {
            paused: action == Action::Pause,
            by: Some(actor.into()),
        };
        let answer = crate::api::resume(self.0, id.as_str(), patch)?.value;
        Ok(ControlResult {
            name: answer.runner_name,
            hub_pause: answer
                .hub_paused
                .then(|| Registration::from_id(answer.runner_id)),
        })
    }
}

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    let actor = i.arg("by").unwrap_or("operator");
    match i.command() {
        "pause" | "start" => {
            let action = if i.command() == "pause" {
                Action::Pause
            } else {
                Action::Resume
            };
            let answer = control(&Host(c), i.arg("runner"), action, actor)
                .map_err(|e| crate::selection::failure(i, c.peer(), Policy::Served, e))?;
            Ok(control_message(action, &answer))
        }
        "clear-floor" => {
            let (path, target) = match (i.arg("subscription"), i.arg("runner")) {
                (Some(slug), None) => (
                    format!("/api/host/subscriptions/{}/floor/clear", segment(slug)?),
                    format!("subscription {slug}"),
                ),
                (None, Some(name)) => (
                    format!(
                        "/runners/{}/api/runner/floor/clear",
                        segment(crate::runner_id(i, c)?.as_str())?
                    ),
                    format!("runner {name}"),
                ),
                _ => {
                    return Err(Failure::usage(
                        "exactly one of --subscription and --runner is required",
                    ));
                }
            };
            match c.request("POST", path).json(json!({"by":actor})).send() {
                Err(Failure::Refusal(p))
                    if p.kind == "runner-spends-subscription" && i.arg("runner").is_some() =>
                {
                    let slug = p.detail["slug"].as_str().unwrap_or("<slug>");
                    Err(Failure::local(format!(
                        "clear-floor: {target} spends subscription '{slug}', so its floor is that subscription's\u{1e}clear it with `winter runner clear-floor --subscription {slug}`\u{1f}"
                    )))
                }
                Err(Failure::Refusal(p))
                    if p.kind == "subscription-unknown" && i.arg("subscription").is_some() =>
                {
                    Err(Failure::local(format!(
                        "clear-floor: the host declares no subscription '{}'",
                        i.arg("subscription").unwrap_or_default()
                    )))
                }
                Err(e) => Err(crate::operator::refused(c, e)),
                Ok(_) => Ok(format!(
                    "cleared the usage-limit floor of {target} — held starts go ahead on their next ask"
                )),
            }
        }
        _ => unreachable!(),
    }
}

fn control_message(action: Action, answer: &ControlResult) -> String {
    let paused = action == Action::Pause;
    let name = &answer.name;
    let mut line = if paused {
        format!("runner {name} is now locally paused — it starts no new workers")
    } else {
        format!("runner {name} is no longer locally paused")
    };
    if let Some(registration) = &answer.hub_pause {
        line += if paused {
            "\nnote: it is also paused at the hub — "
        } else {
            "\nnote: it stays paused at the hub — "
        };
        if let Some(id) = registration.reported_id() {
            line += &format!("clear that with `winter hub runner resume {id}`")
        } else {
            line += "this runner has not registered yet, so find its id in `winter hub runner list` to resume it there"
        }
    }
    line
}
