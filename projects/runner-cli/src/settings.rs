use crate::api::models::{
    HostSubscriptionView, HostWorkspaceListResponse, HostWorkspaceView, SettingsView,
};
use crate::api::ports::Settings as Port;
use crate::operator::probe;
use fleet_cli_core::{Failure, Input, pretty, segment};
use serde_json::{Value, json};
use std::{fs, io::Write, path::Path};

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    let (kind, action) = i.command().split_once(' ').unwrap();
    match kind {
        "settings" => settings(i, c, action),
        "prompt" => prompt(i, c, action),
        "workspace" | "subscription" => {
            let body = assignments(i, kind, action)?;
            probe(c)?;
            record(
                c,
                kind,
                action,
                i.arg("key").unwrap_or_default(),
                body,
                i.has("retired"),
            )
        }
        _ => unreachable!(),
    }
}

fn answer<T>(response: Result<T, Failure>, what: &str, host: Option<&Port>) -> Result<T, Failure> {
    let Err(Failure::Refusal(problem)) = response else {
        return response;
    };
    let reason = crate::operator::refusal_words(&problem);
    if let Some(c) = host {
        return Err(Failure::local(format!(
            "the running host at {} did not {what}: {reason}",
            c.peer()
        )));
    }
    Err(Failure::local(format!("{what}: {reason}")))
}

fn representable(v: &toml::Value) -> bool {
    match v {
        toml::Value::Datetime(_) => false,
        toml::Value::Float(n) => n.is_finite(),
        toml::Value::Array(a) => a.iter().all(representable),
        toml::Value::Table(t) => t.values().all(representable),
        _ => true,
    }
}
fn document(text: &str, hint: &str) -> Result<Value, Failure> {
    let parsed: toml::Table = toml::from_str(text)
        .map_err(|e| Failure::usage(format!("{hint}: invalid TOML: {}", e.message())))?;
    if !parsed.values().all(representable) {
        return Err(Failure::usage(format!(
            "{hint}: value cannot be represented as JSON"
        )));
    }
    serde_json::to_value(parsed).map_err(|e| Failure::usage(format!("{hint}: {e}")))
}
fn literal(text: &str) -> Result<Value, Failure> {
    let mut doc = document(&format!("value = {text}"), "VALUE")?;
    if doc.as_object().is_none_or(|m| m.len() != 1) {
        return Err(Failure::usage("VALUE must be a single TOML literal"));
    }
    Ok(doc["value"].take())
}
fn settings(i: &Input, c: &Port, action: &str) -> Result<String, Failure> {
    if i.has("host") && i.arg("runner").is_some() {
        return Err(Failure::usage(
            "--host and --runner are mutually exclusive: --host names the host's own record",
        ));
    }
    let key = i.arg("key");
    let verb = i.command();
    let body = match action {
        "apply" => {
            let path = Path::new(i.native("file").unwrap());
            let text = fs::read_to_string(path)
                .map_err(|e| Failure::usage(format!("{}: {e}", path.display())))?;
            let mut req = c
                .request("POST", "/api/host/settings/apply")
                .json(document(&text, "FILE")?);
            if i.has("dry-run") {
                req = req.query("dry_run", "true")
            }
            return Ok(pretty(&answer(req.send(), verb, None)?));
        }
        "export" => {
            let v = answer(
                c.request("GET", "/api/host/settings/export").send(),
                verb,
                None,
            )?;
            print!("{}", fleet_cli_core::toml_emit::toml_document(&v));
            return Ok(String::new());
        }
        "set" => Some(json!({"set":{(key.unwrap()):literal(i.arg("value").unwrap())?},"unset":[]})),
        "unset" => Some(json!({"set":{},"unset":[key.unwrap()]})),
        _ => None,
    };
    let mut client = c.clone();
    if body.is_some() {
        client.describe_operation("settings write");
    }
    let c = &client;
    let path = if i.has("host") {
        "/api/host/settings".to_owned()
    } else {
        format!(
            "/runners/{}/api/settings",
            segment(crate::runner_id(i, c)?.as_str())?
        )
    };
    if action == "changes" {
        return Ok(pretty(&answer(
            c.request("GET", format!("{path}/changes")).send(),
            verb,
            None,
        )?));
    }
    let verb = c.operation();
    let current = answer(c.request("GET", &path).decode::<SettingsView>(), verb, None)?;
    if let Some(body) = body {
        let rev = u64::try_from(current.value.revision)
            .map_err(|_| Failure::local("settings write: missing revision"))?;
        let updated = answer(
            c.request("PATCH", path)
                .header("If-Match", rev)
                .json(body)
                .decode::<SettingsView>(),
            verb,
            None,
        )?;
        if updated.value.revision < 0 {
            return Err(Failure::local(
                "settings write: missing revision after write",
            ));
        }
        return Ok(pretty(&updated.raw));
    }
    let Some(key) = key else {
        return Ok(pretty(&current.raw));
    };
    if let Some(err) = current
        .value
        .settings_error
        .as_deref()
        .filter(|s| !s.is_empty())
    {
        return Err(Failure::local(format!(
            "settings get: settings unavailable: {err}"
        )));
    }
    current
        .value
        .settings
        .iter()
        .position(|v| v.key == key)
        .map(|index| pretty(&current.raw["settings"][index]))
        .ok_or_else(|| Failure::local(format!("settings get: unknown setting '{key}'")))
}

fn assignments(i: &Input, kind: &str, action: &str) -> Result<Value, Failure> {
    let mut body = json!({});
    for pair in i.many("pairs") {
        let (k, v) = pair
            .split_once('=')
            .filter(|(k, _)| !k.trim().is_empty())
            .ok_or_else(|| Failure::usage(format!("'{pair}' is not KEY=VALUE")))?;
        body[k.trim()] = literal(v)?;
    }
    for k in i.many("unset") {
        body[k.trim()] = Value::Null
    }
    let fields = body.as_object().unwrap();
    if action == "edit" && fields.is_empty() {
        return Err(Failure::usage("give a KEY=VALUE to set or an --unset KEY"));
    }
    for (key, v) in fields {
        let valid = match (kind, key.as_str()) {
            (
                "workspace",
                "root" | "provider" | "base_branch" | "prompt" | "prompt_file" | "prompt_package",
            )
            | ("subscription", "name" | "credentials_path" | "usage_api_base") => {
                v.is_null() || v.is_string()
            }
            ("subscription", "provider") => action == "create" && v.is_string(),
            ("workspace", "max_environments") | ("subscription", "sample_interval_seconds") => {
                v.is_null() || v.is_i64()
            }
            ("workspace", "envs") => {
                v.is_null() || v.as_array().is_some_and(|a| a.iter().all(Value::is_string))
            }
            ("workspace", "repo") => {
                v.is_null()
                    || v.as_array().is_some_and(|a| {
                        a.iter().all(|r| {
                            r["name"].is_string()
                                && r["url"].is_string()
                                && r.as_object().is_some_and(|m| m.len() == 2)
                        })
                    })
            }
            _ => false,
        };
        if !valid {
            return Err(Failure::usage(format!(
                "KEY=VALUE: invalid {kind} setting or type: {key}"
            )));
        }
    }
    if action == "create" {
        if kind == "subscription" {
            for k in ["name", "provider"] {
                if !body[k].is_string() {
                    return Err(Failure::usage(format!("KEY=VALUE: {k}: Field required")));
                }
            }
            body["slug"] = json!(i.arg("key"));
        } else {
            body["id"] = json!(i.arg("key"))
        }
    }
    Ok(body)
}

fn record(
    c: &Port,
    kind: &str,
    action: &str,
    key: &str,
    body: Value,
    retired: bool,
) -> Result<String, Failure> {
    let base = format!("/api/host/{kind}s");
    if action == "list" {
        let mut req = c.request("GET", base);
        if retired {
            req = req.query("retired", "true")
        }
        return Ok(pretty(&answer(
            req.send(),
            &format!("list {kind}s"),
            Some(c),
        )?));
    }
    let what = format!(
        "{} {kind} {key}",
        if action == "get" { "read" } else { action }
    );
    let read = |request: fleet_cli_core::Request<'_>| {
        let revision = match kind {
            "workspace" => request
                .decode::<HostWorkspaceView>()
                .map(|a| a.value.revision),
            "subscription" => request
                .decode::<HostSubscriptionView>()
                .map(|a| a.value.revision),
            _ => unreachable!(),
        };
        answer(revision, &what, Some(c)).map(|n| n.and_then(|v| u64::try_from(v).ok()))
    };
    let (prior, view, done) = if action == "create" {
        (None, read(c.request("POST", base).json(body))?, "created")
    } else {
        let path = format!("{base}/{}", segment(key)?);
        let current = c.request("GET", &path);
        if action == "get" {
            return Ok(pretty(&answer(current.send(), &what, Some(c))?));
        }
        let rev = read(current)?.ok_or_else(|| {
            Failure::local(format!(
                "the running host at {} named no revision for the record, so nothing was sent to {what}",
                c.peer()
            ))
        })?;
        let (req, done) = match action {
            "edit" => (
                c.request("PATCH", path).header("If-Match", rev).json(body),
                "edited",
            ),
            "enable" | "retire" => (
                c.request("POST", format!("{path}/{action}")),
                if action == "enable" {
                    "enabled"
                } else {
                    "retired"
                },
            ),
            _ => unreachable!(),
        };
        (Some(rev), read(req)?, done)
    };
    let rev = view.ok_or_else(|| {
        Failure::local(format!(
            "the running host at {} accepted the request to {what} but named no revision for the record",
            c.peer()
        ))
    })?;
    if prior == Some(rev) {
        let stands = if action == "edit" {
            "already stands so".into()
        } else {
            format!("is {done} already")
        };
        return Ok(format!(
            "{kind} {key} {stands} at revision {rev}; nothing was written"
        ));
    }
    Ok(format!(
        "{kind} {key} {done} at revision {rev} through the running host at {}",
        c.peer()
    ))
}

fn bindings(root: &Path, selector: Option<&str>) -> Result<Vec<String>, Failure> {
    let file = root.join("blizzard-host.toml");
    let text = fs::read_to_string(&file)
        .map_err(|e| Failure::local(format!("{}: {e}", file.display())))?;
    let config: toml::Table =
        toml::from_str(&text).map_err(|_| Failure::local("invalid blizzard-host.toml"))?;
    let mut runners = config
        .get("runner")
        .and_then(toml::Value::as_array)
        .into_iter()
        .flatten()
        .filter(|entry| {
            selector.is_none_or(|s| {
                ["name", "id"]
                    .iter()
                    .any(|k| entry.get(*k).and_then(toml::Value::as_str) == Some(s))
            })
        });
    let runner = runners
        .next()
        .ok_or_else(|| Failure::local("the host file holds no matching runner"))?;
    if runners.next().is_some() {
        return Err(Failure::local(
            "the host holds several runners, so name one with --runner",
        ));
    }
    let name = runner
        .get("name")
        .and_then(toml::Value::as_str)
        .unwrap_or_default();
    let invalid = |reason: &str| Failure::local(format!("runner {name}: {reason}"));
    let projects = runner
        .get("projects")
        .and_then(toml::Value::as_array)
        .ok_or_else(|| {
            invalid(
                "has no projects: list the projects it serves, or `projects = []` to serve none",
            )
        })?;
    let mut seen = std::collections::HashSet::new();
    let bound = projects
        .iter()
        .map(|p| {
            let field = |key: &str| {
                p.get(key)
                    .and_then(toml::Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .ok_or_else(|| invalid("projects entry must name a project and a workspace"))
            };
            let project = field("project")?;
            let workspace = field("workspace")?;
            if p.get("agents").is_some() {
                return Err(invalid(&format!(
                    "binding of project '{project}': `agents` has no home on a binding: it is `[[runner]] agents`"
                )));
            }
            if !seen.insert(project) {
                return Err(invalid(&format!(
                    "binding of project '{project}': project '{project}' is bound more than once"
                )));
            }
            Ok(workspace.to_owned())
        })
        .collect::<Result<Vec<_>, Failure>>()?;
    match runner.get("agents") {
        None if !bound.is_empty() => Err(invalid("has no agents: set `agents` on the runner")),
        Some(n) if n.as_integer().is_none_or(|n| n < 1) => {
            Err(invalid("agents must be a positive integer"))
        }
        _ => Ok(bound),
    }
}
fn install_sample(dest: &Path, sample: &str, force: bool) -> Result<(), Failure> {
    let fail = |e: std::io::Error| Failure::local(format!("{}: {e}", dest.display()));
    if !force {
        let mut file = fs::File::create_new(dest).map_err(|e| {
            if e.kind() == std::io::ErrorKind::AlreadyExists {
                Failure::local(format!(
                    "{} already exists — pass --force to overwrite it",
                    dest.display()
                ))
            } else {
                fail(e)
            }
        })?;
        return file.write_all(sample.as_bytes()).map_err(fail);
    }
    match fs::symlink_metadata(dest) {
        Ok(meta) if !meta.is_file() => {
            return Err(Failure::local(format!(
                "{} is not a regular file",
                dest.display()
            )));
        }
        Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(fail(e)),
        _ => {}
    }
    // Replace the directory entry rather than truncating a symlink or hard-link target.
    let temp = dest.with_file_name(format!(".workspace-prompt.{}.tmp", std::process::id()));
    let mut file = fs::File::create_new(&temp).map_err(fail)?;
    if let Err(e) = file
        .write_all(sample.as_bytes())
        .and_then(|_| fs::rename(&temp, dest))
    {
        let _ = fs::remove_file(&temp);
        return Err(fail(e));
    }
    Ok(())
}

#[cfg(test)]
#[test]
fn forced_install_does_not_write_through_links() {
    let root = std::env::temp_dir().join(format!("prompt-install-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let dest = root.join("workspace-prompt.md");
    let target = root.join("other");
    fs::write(&target, "original").unwrap();
    std::os::unix::fs::symlink(&target, &dest).unwrap();
    assert!(install_sample(&dest, "sample", true).is_err());
    assert_eq!(fs::read_to_string(&target).unwrap(), "original");
    fs::remove_file(&dest).unwrap();
    fs::hard_link(&target, &dest).unwrap();
    assert!(install_sample(&dest, "sample", false).is_err());
    install_sample(&dest, "sample", true).unwrap();
    assert_eq!(fs::read_to_string(&target).unwrap(), "original");
    assert_eq!(fs::read_to_string(&dest).unwrap(), "sample");
    fs::remove_dir_all(root).unwrap();
}

fn prompt(i: &Input, c: &Port, action: &str) -> Result<String, Failure> {
    const SAMPLE: &str = include_str!(
        "../../../src/blizzard/runner/harness/prompts/samples/winter/workspace-prompt.md"
    );
    if let Some(name) = i.arg("name").filter(|n| *n != "winter") {
        return Err(Failure::local(format!(
            "no packaged sample named {name} (packaged: winter)"
        )));
    }
    let root = i
        .native("dir")
        .map(Path::new)
        .unwrap_or(Path::new("."))
        .canonicalize()
        .map_err(|e| Failure::local(e.to_string()))?;
    let bound = bindings(&root, i.arg("runner"))?;
    let remote = action == "clear"
        && i.arg("runner-url").is_some()
        && (i.given("runner-url") || (!i.given("dir") && i.os_var("BZ_RUNNER_DIR").is_none()));
    if !remote {
        probe(c)?
    }
    let list = answer(
        c.request("GET", "/api/host/workspaces")
            .decode::<HostWorkspaceListResponse>(),
        "list workspaces",
        Some(c),
    )?;
    let active: Vec<_> = list
        .value
        .items
        .iter()
        .filter(|w| w.state != "retired")
        .collect();
    let selected = bound
        .iter()
        .find_map(|id| active.iter().find(|w| w.workspace_id == *id))
        .or_else(|| active.first())
        .ok_or_else(|| {
            Failure::local("the host holds no active workspace, so no workspace prompt is in force")
        })?;
    let key = selected.workspace_id.as_str();
    if remote {
        answer(
            c.request(
                "DELETE",
                format!("/api/host/workspaces/{}/prompt", segment(key)?),
            )
            .send(),
            &format!("clear the prompt of workspace {key}"),
            Some(c),
        )?;
        return Ok("workspace prompt cleared — from the host's next tick the workspace carries no standing prompt".into());
    }
    let edit = |text: Option<&str>, file: Option<&Path>| {
        probe(c)?;
        record(
            c,
            "workspace",
            "edit",
            key,
            json!({"prompt":text,"prompt_file":file,"prompt_package":null}),
            false,
        )
    };
    if action == "clear" {
        return edit(None, None);
    }
    let dest = root.join("workspace-prompt.md");
    install_sample(&dest, SAMPLE, i.has("force"))?;
    if selected
        .settings
        .get("prompt_file")
        .and_then(Value::as_str)
        .is_some_and(|p| root.join(p) == dest)
    {
        println!("{}", edit(Some(SAMPLE), None)?)
    }
    let report = edit(None, Some(&dest))?;
    Ok(format!(
        "{report}\ninstalled sample winter to {} and set the workspace's prompt_file",
        dest.display()
    ))
}
