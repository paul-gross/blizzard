use crate::api::models::{ProjectsListView, ScopeView};
use crate::api::ports::Automation as Port;
use crate::listing::{list, nonempty, show};
use fleet_cli_core::{Answer, Failure, Input, Request, output, segment};
use serde_json::{Value, json};

mod cadence;
mod graph;
mod routine;

use fleet_cli_core::DOOR_HEADER as DOOR;
type Response = Result<String, Failure>;

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    let (kind, verb) = i
        .command()
        .split_once(' ')
        .ok_or_else(|| Failure::usage("missing command"))?;
    match kind {
        "graph" => graph::request(i, c, verb),
        "scope" => scope(i, c, verb),
        "routine" => routine::request(i, c, verb),
        "cadence" => cadence::request(i, c, verb),
        _ => Err(Failure::usage("unknown automation command")),
    }
}

fn state(is_retired: bool) -> &'static str {
    if is_retired { "retired" } else { "enabled" }
}
fn retired(is_retired: bool) -> &'static str {
    if is_retired { "  retired" } else { "" }
}
fn arg<'a>(i: &'a Input, key: &str) -> &'a str {
    i.arg(key).unwrap_or_default()
}
fn fields(i: &Input, keys: &[&str]) -> Value {
    let mut doc = json!({});
    for &k in keys {
        if let Some(value) = i.arg(k) {
            doc[k] = json!(value);
        }
    }
    doc
}
fn project_path(project: Option<&str>, resource: &str) -> Result<String, Failure> {
    Ok(match project {
        Some(p) => format!("/api/projects/{}/{resource}", segment(p)?),
        None => format!("/api/{resource}"),
    })
}
fn get_list<'a>(c: &'a Port, resource: &str, all: bool, project: Option<&str>) -> Request<'a> {
    let mut req = c.request("GET", format!("/api/{resource}"));
    if all {
        req = req.query("include_retired", true);
    }
    if let Some(p) = project {
        req = req.query("project", p);
    }
    req
}

// Routine slug lookups can omit the project once ambiguity is ruled out.
fn project(i: &Input, c: &Port, require_id: bool) -> Result<Option<String>, Failure> {
    if let Some(p) = i.arg("project") {
        return Ok(Some(p.to_string()));
    }
    let projects = c
        .request("GET", "/api/projects")
        .decode::<ProjectsListView>()?
        .value
        .projects;
    if projects.len() > 1 || (require_id && projects.is_empty()) {
        let mut lines = vec![
            "this tenant holds several projects — name the one to act in with --project <id|slug>"
                .into(),
        ];
        if !projects.is_empty() {
            lines.push("its projects:".into());
        }
        for p in projects {
            lines.push(format!("  {}  {}  {}", p.project_id, p.slug, p.name));
        }
        return Err(Failure::local(lines.join("\n")));
    }
    if !require_id {
        return Ok(None);
    }
    projects
        .into_iter()
        .next()
        .map(|p| p.project_id)
        .filter(|id| !id.is_empty())
        .map(Some)
        .ok_or_else(|| Failure::local("missing project id"))
}

fn lifecycle<'a>(c: &'a Port, path: &str, verb: &str) -> Request<'a> {
    c.request("POST", format!("{path}/{verb}"))
        .header(DOOR, "cli")
        .json(json!({}))
}
fn conflict(err: Failure, kind: &str, action: &str) -> Failure {
    match err {
        Failure::Refusal(p) if p.kind == kind => Failure::local(format!(
            "{action} refused: {}",
            p.words.as_deref().unwrap_or("conflict")
        )),
        other => other,
    }
}

fn scope(i: &Input, c: &Port, verb: &str) -> Response {
    let project = i.arg("project");
    if verb == "list" {
        let answer = get_list(c, "scopes", false, project).decode::<Vec<ScopeView>>()?;
        return Ok(show(i, answer, |rows| {
            list(rows, "no scopes yet", |r| {
                let description = if r.description.is_empty() {
                    String::new()
                } else {
                    format!("  {}", r.description)
                };
                format!("{}  {}{description}", r.slug, state(r.retired))
            })
        }));
    }
    let base = project_path(project, "scopes")?;
    let slug = arg(i, "slug");
    let description = arg(i, "description");
    let req = if verb == "create" {
        c.request("POST", base)
            .header(DOOR, "cli")
            .json(json!({"slug":slug,"description":description}))
    } else {
        let path = format!("{base}/{}", segment(slug)?);
        match verb {
            "edit" => c
                .request("PATCH", path)
                .header(DOOR, "cli")
                .json(json!({"description":description})),
            "get" => c.request("GET", path),
            "retire" | "enable" => lifecycle(c, &path, verb),
            _ => return Err(Failure::usage("unknown scope command")),
        }
    };
    Ok(show(i, req.decode::<ScopeView>()?, |v| match verb {
        "get" => format!(
            "{}  {}\ndescription {}\nrevision {}\ncreated {}",
            v.slug,
            state(v.retired),
            if v.description.is_empty() {
                "-"
            } else {
                &v.description
            },
            v.revision.map_or_else(|| "-".into(), |n| n.to_string()),
            v.created_at
        ),
        "create" => format!("scope {} ready", v.slug),
        "edit" => format!("scope {slug} updated"),
        _ => format!("scope {slug} is now {}", state(v.retired)),
    }))
}
