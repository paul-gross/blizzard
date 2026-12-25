use crate::api::models::{
    HostRunnerRetiredView, HostRunnerView, HostSubscriptionListResponse, HostWorkspaceListResponse,
};
use crate::api::ports::Membership as Port;
use crate::selection::target;
use fleet_cli_core::{Failure, Input, host, segment, setting_names};
use fleet_cli_domain::membership::{AddError, plan_add};
use fleet_cli_domain::selection::{Policy, Target};
use serde_json::json;
use std::{
    io::{self, Read},
    path::Path,
};

const RUNNERS: &str = "/api/host/runners";

fn hub_peer(configured: &str) -> String {
    // Reject URL repairs that could reinterpret part of a credential as the host.
    configured
        .split_once("://")
        .filter(|(_, rest)| !rest.starts_with('/') && !rest.contains(['\\', '\r', '\n', '\t']))
        .and_then(|_| url::Url::parse(configured).ok())
        .filter(|url| matches!(url.scheme(), "http" | "https") && url.has_host())
        .map(|url| url.origin().ascii_serialization())
        .unwrap_or_else(|| "[redacted]".into())
}

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    if i.command() == "token set" {
        let mut input = String::new();
        io::stdin()
            .read_to_string(&mut input)
            .map_err(|_| Failure::local("cannot read token from stdin"))?;
        let token = input.trim_end_matches(['\r', '\n']);
        if token.is_empty() {
            return Err(Failure::local(
                "refusing an empty token\u{1e}pipe the token on stdin\u{1f}",
            ));
        }
        crate::operator::probe(c)?;
        return replace(i, c, token);
    }
    let root = i
        .native("dir")
        .map(Path::new)
        .unwrap_or(Path::new("."))
        .canonicalize()
        .map_err(|e| Failure::local(e.to_string()))?;
    let dir = root.as_path();
    let file = host::read(dir).map_err(|e| Failure::local(e.to_string()))?;
    let hub = hub_peer(&file.hub_url);
    if i.command() == "add" && !file.holds_token(i.var(setting_names::RUNNER_HOST_TOKEN.name), dir)
    {
        return Err(Failure::local(format!(
            "this host holds no host token (WR_HOST_TOKEN), so it cannot add or retire runners at its hub\u{1e}register it with `winter-fleet runner init {}`\u{1f}",
            dir.display()
        )));
    }
    let mut host = c.clone();
    host.describe_peer(dir.join("host.sock").display().to_string());
    let c = &host;
    crate::operator::probe(c)?;
    match i.command() {
        "add" => add(i, c, &hub),
        "retire" => retire(i, c, &hub),
        _ => unreachable!(),
    }
}

fn add(i: &Input, c: &Port, hub: &str) -> Result<String, Failure> {
    let name = i.arg("name").unwrap_or_default();
    let spaces = c
        .request("GET", "/api/host/workspaces")
        .decode::<HostWorkspaceListResponse>()?
        .value
        .items;
    let subscriptions = c
        .request("GET", "/api/host/subscriptions")
        .decode::<HostSubscriptionListResponse>()?
        .value
        .items;
    let active: Vec<_> = spaces
        .iter()
        .filter(|r| r.state != "retired")
        .map(|r| r.workspace_id.as_str())
        .collect();
    let anthropic = subscriptions
        .iter()
        .any(|r| r.slug == "anthropic" && r.state != "retired");
    let plan = plan_add(
        &active,
        anthropic,
        &i.many("project"),
        &i.many("workspace"),
        &i.many("agents"),
    )
    .map_err(|e| {
        let listed = |names: &[String]| {
            if names.is_empty() {
                "none".to_owned()
            } else {
                names.join(", ")
            }
        };
        Failure::local(match e {
            AddError::WorkspaceUnnamed { active } => format!(
                "this host declares {} workspaces ({})\u{1e}name the one each --project runs in with --workspace\u{1f}",
                active.len(),
                listed(&active)
            ),
            AddError::WorkspaceUnknown { given, active } => format!(
                "--workspace '{given}' is not a workspace this host declares ({})",
                active.join(", ")
            ),
            AddError::WorkspaceCount { projects } => {
                format!("give --workspace once, or once per --project ({projects})")
            }
            AddError::AgentsCount { projects } => {
                format!("give --agents once, or once per --project ({projects})")
            }
            AddError::AgentsInvalid => "invalid --agents count".to_owned(),
        })
    })?;
    let bindings: Vec<_> = plan
        .bindings
        .iter()
        .map(|b| json!({"project":b.project,"workspace":b.workspace}))
        .collect();
    let mut settings = json!({"agents":plan.agents});
    if plan.anthropic {
        settings["subscription"] = json!("anthropic")
    }
    let result = c
        .request("POST", RUNNERS)
        .json(json!({"name":name,"projects":bindings,"settings":settings}))
        .decode::<HostRunnerView>()
        .map_err(|e| refused(c, "add", name, e))?;
    let id = result
        .value
        .runner_id
        .ok_or_else(|| Failure::local("add: host returned no runner id"))?;
    Ok(format!(
        "added runner {name} ({id}) at {hub} through the running host at {}; it starts the runner at its next tick",
        c.peer()
    ))
}

fn refused(c: &Port, action: &str, name: &str, e: Failure) -> Failure {
    let Failure::Refusal(p) = e else { return e };
    Failure::local(format!(
        "the running host at {} did not {action} runner {name}: {}",
        c.peer(),
        crate::operator::refusal_words(&p)
    ))
}

fn retire(i: &Input, c: &Port, hub: &str) -> Result<String, Failure> {
    let Target { name, id, .. } = target(i, c, Policy::Retire)?;
    let v = c
        .request(
            "POST",
            format!("{RUNNERS}/{}/retire", segment(id.as_str())?),
        )
        .json(json!({"force":i.has("force")}))
        .decode::<HostRunnerRetiredView>()
        .map_err(|e| refused(c, "retire", &name, e))?
        .value;
    if v.already {
        return Ok(format!(
            "runner {name} ({id}) is already retired on the running host at {}",
            c.peer()
        ));
    }
    let released = v.released_chunk_ids.join(", ");
    let suffix = if released.is_empty() {
        String::new()
    } else {
        format!(", releasing {released}")
    };
    Ok(format!(
        "retired runner {name} ({id}) at {hub}{suffix} through the running host at {}; it drains the runner at its next tick",
        c.peer()
    ))
}

fn replace(i: &Input, c: &Port, token: &str) -> Result<String, Failure> {
    let Target { name, id, halted } = target(i, c, Policy::TokenSet)?;
    c.request("PUT", format!("{RUNNERS}/{}/token", segment(id.as_str())?))
        .json(json!({"token":token}))
        .send()
        .map_err(|e| match e {
            Failure::Refusal(p) => {
                // A write-only credential may be echoed in any problem field, even encoded or truncated.
                let reason = match p.kind.as_str() {
                    "flag-off" => ": disabled (urn:blizzard:problem:flag-off)".into(),
                    "token-blank" => ": a secret value must not be blank (urn:blizzard:problem:token-blank)".into(),
                    "runner-unknown" => format!(": this host holds no runner {id} (urn:blizzard:problem:runner-unknown)"),
                    "runner-retired" => format!(": runner {id} is retired at its hub; its token is not replaced (urn:blizzard:problem:runner-retired)"),
                    _ => String::new(),
                };
                Failure::local(format!("token set: the host refused runner {name}'s token{reason}"))
            }
            other => other,
        })?;
    let when = if halted {
        "its next start"
    } else {
        "its next check cycle"
    };
    Ok(format!(
        "runner {name} ({id}): hub token set in the host store; it takes effect at {when}"
    ))
}
