mod http;
mod render;

use crate::api::models::{AttachmentResponse, GitCommitDeclarationResponse};
use crate::api::ports::Artifacts as Port;
use crate::worker::{diagnostic, lease_base};
use fleet_cli_core::{Failure, Input};
use fleet_cli_domain::artifact::{self, ArtifactName, Filter, Lookup};
use serde_json::json;
use std::io::{self, Read};

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    let verb = match i.command() {
        "attach" => {
            eprintln!(
                "warning: `winter runner attach` is deprecated — use `winter runner artifact create`"
            );
            "artifact create"
        }
        command => command,
    };
    if matches!(
        verb,
        "artifact create" | "artifact commit" | "artifact staged"
    ) {
        let scope = i.arg("scope").unwrap_or("node");
        let reason = match scope {
            "graph" => Some("a graph's declarations are baked at mint"),
            "system" => Some("a system artifact is published by Winter Fleet itself"),
            _ => None,
        };
        if let Some(reason) = reason {
            return Err(Failure::local(format!(
                "{verb}: {scope} scope is read-only — {reason}"
            )));
        }
    }
    let name = i
        .arg("name")
        .or_else(|| i.arg("name_arg"))
        .unwrap_or_default();
    if verb == "artifact get" {
        if i.arg("name_arg").is_some_and(|arg| arg != name) {
            return Err(Failure::local(
                "artifact get: NAME given both positionally and via --name\u{1e}pick one\u{1f}",
            ));
        }
        if name.is_empty() {
            return Err(Failure::local(
                "artifact get: NAME is required, positionally or via --name",
            ));
        }
    }
    let lease = crate::worker::lease(i, verb)?;
    let content = i.has("content");
    match verb {
        "artifact get" => {
            let name =
                ArtifactName::new(name).ok_or_else(|| Failure::local("invalid runner id"))?;
            let lookup = Lookup {
                name: &name,
                node: i.arg("node").filter(|v| !v.is_empty()),
                scope: i.arg("scope").filter(|v| !v.is_empty()),
                epoch: i.arg("epoch"),
            };
            render::get(
                &name,
                artifact::get(&http::Runner(c), &lease, &lookup, content),
            )
        }
        "artifact list" => {
            let filter = Filter {
                scope: i.arg("scope"),
                all_epochs: i.has("all-epochs"),
            };
            let listing = artifact::list(&http::Runner(c), &lease, &filter)
                .map_err(|e| request_failure("artifact list", "could not read the artifacts", e))?;
            if let Some(err) = listing.staged_warning {
                eprintln!(
                    "artifact list: artifact list: could not read the staged artifacts ({}); omitting staged entries",
                    diagnostic(i, err.message())
                );
            }
            Ok(render::list(listing.entries, content))
        }
        "artifact staged" => {
            let answer = http::Runner(c).staged(&lease).map_err(|e| {
                request_failure("artifact staged", "could not read the staged artifacts", e)
            })?;
            Ok(render::staged(answer, content))
        }
        "artifact create" => create(c, &lease_base(&lease)?, name),
        "artifact commit" => commit(i, c, &lease_base(&lease)?),
        _ => Err(Failure::usage(format!("unknown artifact command: {verb}"))),
    }
}

fn request_failure(verb: &str, reason: &str, error: Failure) -> Failure {
    if matches!(error, Failure::Refusal(_)) {
        Failure::local(format!("{verb}: {reason} ({})", error.message()))
    } else {
        error
    }
}

fn create(c: &Port, base: &str, name: &str) -> Result<String, Failure> {
    let mut content = String::new();
    io::stdin()
        .read_to_string(&mut content)
        .map_err(|e| Failure::local(format!("artifact create: {e}")))?;
    if content.is_empty() {
        return Err(Failure::local(
            "artifact create: empty stdin — refusing to submit an empty artifact (any previously staged submission for this name is untouched)",
        ));
    }
    // The deprecated attach alias reports the canonical operation on decode failures.
    let mut client = c.clone();
    client.describe_operation("artifact create");
    let path = format!("{base}/attachments");
    let response = client
        .request("POST", &path)
        .json(json!({"name": name, "content": content}))
        .decode::<AttachmentResponse>()
        .map_err(|err| {
            let suffix = if matches!(err, Failure::Refusal(_)) {
                ", nothing was stored"
            } else {
                ""
            };
            request_failure(
                "artifact create",
                &format!("could not record '{name}'{suffix}"),
                err,
            )
        })?;
    let ack = response.value;
    if !ack.recorded || ack.bytes < 0 {
        return Err(client.unreadable("POST", &path));
    }
    Ok(format!("recorded '{}' ({} bytes)", ack.name, ack.bytes))
}

fn commit(i: &Input, c: &Port, base: &str) -> Result<String, Failure> {
    let repo = i.arg("repo").unwrap_or_default();
    let branch = i.arg("branch").unwrap_or_default();
    let sha = i.arg("commit").unwrap_or_default();
    let mut body = json!({"repo": repo, "branch": branch, "commit": sha});
    if let Some(env) = i.arg("env") {
        body["environment_id"] = json!(env);
    }
    let path = format!("{base}/git-commits");
    let response = c
        .request("POST", &path)
        .json(body)
        .decode::<GitCommitDeclarationResponse>()
        .map_err(|err| {
            let reason = if matches!(err, Failure::Refusal(_)) {
                format!("'{repo}' rejected")
            } else {
                format!("could not record '{repo}'")
            };
            request_failure("artifact commit", &reason, err)
        })?;
    if !response.value.recorded {
        return Err(c.unreadable("POST", &path));
    }
    let mut output = format!("recorded '{repo}' at '{branch}' ({sha})");
    if let Some(note) = response.value.note.as_deref().filter(|s| !s.is_empty()) {
        output.push('\n');
        output.push_str(note);
    }
    Ok(output)
}
