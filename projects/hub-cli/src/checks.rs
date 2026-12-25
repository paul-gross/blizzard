//! Named check commands on repositories, project workspaces and project repository links.
use crate::api::models::{CheckCollection, EffectiveCheck};
use crate::api::ports::Projects as Port;
use fleet_cli_core::{Answer, Failure, Input, output, quote, segment};
use serde_json::{Value, json};

use fleet_cli_core::DOOR_HEADER as DOOR;

fn key(label: &str, value: &str) -> Result<(), Failure> {
    if value.is_empty()
        || !value
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
    {
        return Err(Failure::usage(format!(
            "invalid value {} for {label}: not an id or slug",
            quote(value)
        )));
    }
    Ok(())
}

fn slug(value: &str) -> Result<(), Failure> {
    let mut chars = value.chars();
    let first = chars
        .next()
        .is_some_and(|c| c.is_ascii_lowercase() || c.is_ascii_digit());
    if !first
        || !chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_' || c == '-')
    {
        return Err(Failure::usage(format!(
            "invalid value {} for '<SLUG>': not a check slug\u{1e}a check slug reads like test or type-check\u{1f}",
            quote(value)
        )));
    }
    Ok(())
}

fn line(row: &EffectiveCheck) -> String {
    let source = if row.overrides {
        format!("{} (override)", row.source)
    } else {
        row.source.clone()
    };
    format!("{}  {}  {source}  {}", row.slug, row.policy, row.command)
}

fn read(c: &Port, path: &str) -> Result<Answer<CheckCollection>, Failure> {
    c.request("GET", path).decode::<CheckCollection>()
}

/// `kind` is `repo` or `project`; the verb follows `check `.
pub(crate) fn run(i: &Input, c: &Port, kind: &str, verb: &str) -> Result<String, Failure> {
    let project = kind == "project";
    let owner = i.arg("owner").unwrap_or_default();
    key(
        if project {
            "'<PROJECT>'"
        } else {
            "'<REPOSITORY>'"
        },
        owner,
    )?;
    if verb != "list" {
        slug(i.arg("slug").unwrap_or_default())?;
    }
    let repo = if project { i.arg("repo") } else { None };
    if let Some(repo) = repo {
        key("'--repo' / '--repository'", repo)?;
    }
    if verb == "edit" && !i.given("command") && !i.given("policy") {
        return Err(Failure::usage("provide --command or --policy"));
    }
    let path = match (project, repo) {
        (false, _) => format!("/api/repositories/{}/checks", segment(owner)?),
        (true, Some(repo)) => format!(
            "/api/projects/{}/repository-links/{}/checks",
            segment(owner)?,
            segment(repo)?
        ),
        (true, None) => format!("/api/projects/{}/checks", segment(owner)?),
    };
    let show = |raw: &Value, text: String| if i.has("json") { output(raw) } else { text };
    let target = i.arg("slug").unwrap_or_default();
    let revision = |c: &Port| -> Result<String, Failure> {
        Ok(match i.arg("if-match") {
            Some(rev) => rev.to_owned(),
            None => read(c, &path)?.value.revision.to_string(),
        })
    };
    let changed = |answer: Answer<CheckCollection>, action: &str| {
        show(
            &answer.raw,
            format!(
                "check {target} {action} at revision {}",
                answer.value.revision
            ),
        )
    };
    Ok(match verb {
        "list" => {
            let answer = read(c, &path)?;
            let mut lines = vec![format!("checks  revision {}", answer.value.revision)];
            lines.extend(answer.value.effective.iter().map(line));
            if lines.len() == 1 {
                lines.push("no checks defined".into());
            }
            show(&answer.raw, lines.join("\n"))
        }
        "get" => {
            let answer = read(c, &path)?;
            let raw = answer.raw["effective"].as_array();
            if raw.map(Vec::len) != Some(answer.value.effective.len()) {
                return Err(c.unreadable("GET", &path));
            }
            let (raw, row) = raw
                .into_iter()
                .flatten()
                .zip(&answer.value.effective)
                .find(|(_, row)| row.slug == target)
                .ok_or_else(|| {
                    Failure::local(format!("no effective check named {}", quote(target)))
                })?;
            show(raw, line(row))
        }
        "add" => {
            let body = json!({
                "slug": target,
                "command": i.arg("command"),
                "policy": i.arg("policy").unwrap_or("always"),
            });
            let rev = revision(c)?;
            let answer = c
                .request("POST", path.as_str())
                .json(body)
                .header("If-Match", rev)
                .header(DOOR, "cli")
                .decode::<CheckCollection>()?;
            changed(answer, "added")
        }
        "edit" => {
            let current = read(c, &path)?.value;
            if let Some(expected) = i.arg("if-match")
                && expected != current.revision.to_string()
            {
                return Err(Failure::local(format!(
                    "expected revision {expected}, found {}\u{1e}reload the checks\u{1f}",
                    current.revision
                )));
            }
            let local = current
                .local
                .iter()
                .find(|row| row.slug == target)
                .ok_or_else(|| {
                    Failure::local(format!(
                        "no local check named {}\u{1e}use add to create a definition or override\u{1f}",
                        quote(target)
                    ))
                })?;
            let body = json!({
                "slug": target,
                "command": i.arg("command").unwrap_or(&local.command),
                "policy": i.arg("policy").unwrap_or(&local.policy),
            });
            let answer = c
                .request("PUT", format!("{path}/{}", segment(target)?))
                .json(body)
                .header("If-Match", current.revision)
                .header(DOOR, "cli")
                .decode::<CheckCollection>()?;
            changed(answer, "edited")
        }
        "remove" => {
            let rev = revision(c)?;
            let answer = c
                .request("DELETE", format!("{path}/{}", segment(target)?))
                .header("If-Match", rev)
                .header(DOOR, "cli")
                .decode::<CheckCollection>()?;
            changed(answer, "removed")
        }
        _ => return Err(Failure::usage("unknown check operation")),
    })
}
