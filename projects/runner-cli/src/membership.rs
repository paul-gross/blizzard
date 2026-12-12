use crate::api::models::{
    HostRunnerRetiredView, HostRunnerView, HostSubscriptionListResponse, HostWorkspaceListResponse,
};
use crate::api::ports::Membership as Port;
use crate::selection::target;
use fleet_cli_core::{Failure, Input, segment};
use fleet_cli_domain::selection::{Policy, Target};
use serde_json::json;
use std::{
    fs,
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
                "refusing an empty token — pipe the token on stdin",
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
    let path = dir.join("blizzard-host.toml");
    let text = fs::read_to_string(&path)
        .map_err(|e| Failure::local(format!("{}: {e}", path.display())))?;
    let config: toml::Table = toml::from_str(&text)
        .map_err(|_| Failure::local(format!("invalid host configuration in {}", path.display())))?;
    let hub = hub_peer(
        config
            .get("hub_url")
            .and_then(toml::Value::as_str)
            .unwrap_or("http://127.0.0.1:8421"),
    );
    if i.command() == "add"
        && i.var("BZ_HOST_TOKEN").is_none_or(str::is_empty)
        && config
            .get("host_token")
            .and_then(toml::Value::as_str)
            .is_none_or(str::is_empty)
        && !dotenv_token(dir)
    {
        return Err(Failure::local(format!(
            "this host holds no host token (BZ_HOST_TOKEN), so it cannot add or retire runners at its hub: register it with `winter runner init {}`",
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

fn dotenv_token(dir: &Path) -> bool {
    fs::read_to_string(dir.join(".env"))
        .unwrap_or_default()
        .lines()
        .filter_map(|line| {
            let line = line.trim();
            let (k, v) = line
                .strip_prefix("export ")
                .unwrap_or(line)
                .split_once('=')?;
            (k.trim() == "BZ_HOST_TOKEN").then(|| {
                !v.split(" #")
                    .next()
                    .unwrap_or_default()
                    .trim()
                    .trim_matches(['\'', '"'])
                    .is_empty()
            })
        })
        .next_back()
        .unwrap_or(false)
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
    let projects = i.many("project");
    let count = projects.len();
    let mut workspaces = i.many("workspace");
    if workspaces.is_empty() {
        if active.len() != 1 {
            return Err(Failure::local(format!(
                "this host declares {} workspaces ({}); name the one each --project runs in with --workspace",
                active.len(),
                if active.is_empty() {
                    "none".into()
                } else {
                    active.join(", ")
                }
            )));
        }
        workspaces.push(active[0])
    }
    for ws in &workspaces {
        if !active.contains(ws) {
            return Err(Failure::local(format!(
                "--workspace '{ws}' is not a workspace this host declares ({})",
                active.join(", ")
            )));
        }
    }
    if workspaces.len() != 1 && workspaces.len() != count {
        return Err(Failure::local(format!(
            "give --workspace once, or once per --project ({count})"
        )));
    }
    let bindings: Vec<_> = projects
        .iter()
        .enumerate()
        .map(|(n, p)| json!({"project":p,"workspace":workspaces[n%workspaces.len()]}))
        .collect();
    let agents = i.many("agents");
    if agents.len() > 1 && agents.len() != count {
        return Err(Failure::local(format!(
            "give --agents once, or once per --project ({count})"
        )));
    }
    let total = agents
        .iter()
        .try_fold(0u64, |sum, s| {
            s.parse::<u64>()
                .ok()
                .filter(|n| *n > 0)
                .and_then(|n| sum.checked_add(n))
        })
        .ok_or_else(|| Failure::local("invalid --agents count"))?;
    let mut settings = json!({"agents":total.max(1)});
    if subscriptions
        .iter()
        .any(|r| r.slug == "anthropic" && r.state != "retired")
    {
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
