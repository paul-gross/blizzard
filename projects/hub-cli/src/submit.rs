use crate::api::models::{
    ChunkGroupResponse, ChunkIngestResponse, ChunkPatchResponse, WorkItemCreateResponse,
    WorkItemView,
};
use crate::api::ports::Submit as Port;
use crate::listing::show_owned as show;
use fleet_cli_core::{Failure, Input, output, quote, segment};
use serde_json::{Value, json};
use std::io::{self, Write};

fn text(v: &Value) -> &str {
    v.as_str().filter(|s| !s.is_empty()).unwrap_or("-")
}
fn display(s: &str) -> &str {
    if s.is_empty() { "-" } else { s }
}
fn joined(v: &[String], empty: &str) -> String {
    if v.is_empty() {
        empty.to_owned()
    } else {
        v.iter().map(|s| display(s)).collect::<Vec<_>>().join(", ")
    }
}

fn refusal(error: Failure) -> Failure {
    let Failure::Refusal(p) = &error else {
        return error;
    };
    let v = &p.raw;
    let id = text(&v["chunk_id"]);
    let dependent = text(&v["dependent_chunk_id"]);
    let prerequisite = text(&v["prerequisite_chunk_id"]);
    Failure::local(match p.kind.as_str() {
        "pointer-already-held" => {
            let label = v["label"]
                .as_str()
                .filter(|s| !s.is_empty())
                .map(str::to_owned)
                .unwrap_or_else(|| {
                    let source = v["slug"]
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .unwrap_or_else(|| text(&v["source"]));
                    format!("{source}#{}", text(&v["ref"]))
                });
            let holder = match text(&v["existing_chunk_id"]) {
                hidden @ "a chunk in another project" => hidden.to_owned(),
                id => format!("chunk {id}"),
            };
            format!("pointer {label} already held by {holder}")
        }
        "dependent-not-editable" => format!(
            "{id} is not editable at status {} — cannot declare a dependency",
            text(&v["status"])
        ),
        "dependency-would-close-cycle" => format!(
            "declaring {dependent} → {prerequisite} would close a cycle in the standing dependency graph"
        ),
        "prerequisite-ephemeral" => {
            format!("{id} is ephemeral and cannot be named as a prerequisite")
        }
        "no-standing-dependency" => {
            format!("no standing dependency from {dependent} to {prerequisite}")
        }
        _ => return error,
    })
}

fn confirm(i: &Input, prompt: String) -> Result<(), Failure> {
    if i.has("yes") {
        return Ok(());
    }
    loop {
        print!("{prompt} [y/N]: ");
        io::stdout()
            .flush()
            .map_err(|e| Failure::local(e.to_string()))?;
        let mut line = String::new();
        io::stdin()
            .read_line(&mut line)
            .map_err(|e| Failure::local(e.to_string()))?;
        match line.trim().to_ascii_lowercase().as_str() {
            "yes" | "y" => return Ok(()),
            "" | "n" | "no" => {
                eprintln!("Aborted!");
                return Err(Failure::exit(1));
            }
            _ => println!("Error: invalid input"),
        }
    }
}

fn optional(i: &Input, body: &mut Value, keys: &[(&str, &str)]) {
    for &(flag, key) in keys {
        if let Some(s) = i.arg(flag) {
            body[key] = json!(s);
        }
    }
}

fn item(i: &Input, c: &Port) -> Result<String, Failure> {
    let create = i.command() == "item create";
    let path = if create {
        format!(
            "/api/work-sources/{}/items",
            segment(i.arg("source").unwrap_or("hub"))?
        )
    } else {
        let token = i.arg("token").unwrap_or_default();
        let (source, reference) = [':', '#']
            .into_iter()
            .filter_map(|sep| token.split_once(sep))
            .map(|(a, b)| (a.trim(), b.trim()))
            .find(|(a, b)| !a.is_empty() && !b.is_empty())
            .ok_or_else(|| Failure::usage(format!(
                "invalid value {} for '<TOKEN>': names no work source and ref\u{1e}give <source>:<ref> or <source>#<ref>\u{1f}",
                quote(token)
            )))?;
        if i.command() == "item delete" {
            confirm(i, format!("withdraw {source}:{reference}?"))?;
        }
        format!(
            "/api/work-sources/{}/items/{}",
            segment(source)?,
            segment(reference)?
        )
    };
    let req = if i.command() == "item delete" {
        c.request("DELETE", path)
    } else {
        let mut body = json!({});
        optional(
            i,
            &mut body,
            &[
                ("title", "title"),
                ("priority", "stated_priority"),
                ("urgency", "urgency"),
            ],
        );
        if let Some(file) = i.native("body-file") {
            let content = if file == "-" {
                io::read_to_string(io::stdin())
            } else {
                std::fs::read_to_string(file)
            }
            .map_err(|e| {
                let path = file.to_string_lossy();
                let message = e.to_string();
                let detail = match e.raw_os_error() {
                    Some(n) => {
                        let reason = message.split(" (os error ").next().unwrap_or(&message);
                        format!("[Errno {n}] {reason}: {}", quote(&path))
                    }
                    None => message,
                };
                Failure::local(format!("failed to read {path}: {detail}"))
            })?;
            body["body"] = json!(content.replace("\r\n", "\n").replace('\r', "\n"));
        }
        let mut req = c
            .request(if create { "POST" } else { "PATCH" }, path)
            .json(body);
        if let Some(project) = i.arg("project") {
            req = req.query("project", project);
        }
        req
    };
    if create {
        let answer = req.decode::<WorkItemCreateResponse>().map_err(refusal)?;
        return Ok(show(i, answer, |item| {
            format!(
                "created {} → chunk {}",
                item.label.as_deref().unwrap_or("None"),
                display(&item.chunk_id)
            )
        }));
    }
    let answer = req.decode::<WorkItemView>().map_err(refusal)?;
    Ok(show(i, answer, |item| {
        let verb = if i.command() == "item edit" {
            "edited"
        } else {
            "withdrew"
        };
        format!("{verb} {}", item.label.as_deref().unwrap_or("None"))
    }))
}

fn changes(i: &Input) -> Result<Value, Failure> {
    let mut body = json!({});
    optional(
        i,
        &mut body,
        &[
            ("graph", "graph_id"),
            ("default-effort", "default_effort"),
            ("urgency", "urgency"),
        ],
    );
    for (flag, key) in [
        ("default-model", "default_model"),
        ("default-harnesses", "default_harnesses"),
    ] {
        let entries = i.many(flag);
        if !entries.is_empty() {
            body[key] = json!(entries);
        }
    }
    if let Some(count) = i.arg("environments-wanted") {
        let n = count
            .parse::<i32>()
            .ok()
            .filter(|n| *n >= 1)
            .ok_or_else(|| {
                Failure::usage(format!(
                    "invalid --environments-wanted: {count} (expected 1..2147483647)"
                ))
            })?;
        body["environments_wanted"] = json!(n);
    }
    if body == json!({}) {
        return Err(Failure::usage(
            "at least one of --graph/--default-model/--default-effort/--default-harnesses/--urgency/--environments-wanted is required",
        ));
    }
    Ok(body)
}

fn changed(i: &Input, id: &str, v: ChunkPatchResponse) -> String {
    let mut parts = Vec::new();
    for (flag, value) in [
        ("environments-wanted", v.environments_wanted.to_string()),
        ("graph", display(&v.graph_id).to_owned()),
        ("default-model", joined(&v.default_model, "-")),
        (
            "default-effort",
            display(v.default_effort.as_deref().unwrap_or("-")).to_owned(),
        ),
        ("default-harnesses", joined(&v.default_harnesses, "-")),
        (
            "urgency",
            v.urgency
                .map(|u| display(&u.slug).to_owned())
                .unwrap_or_else(|| "-".into()),
        ),
    ] {
        if i.given(flag) {
            let label = flag.replace('-', " ");
            parts.push(format!("{label} → {value}"));
        }
    }
    format!("{id}: {}", parts.join(", "))
}

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    let command = i.command();
    if command.starts_with("item ") {
        return item(i, c);
    }
    let id = i.arg("chunk_id").unwrap_or_default();
    let path = if command == "chunk ingest" {
        "/api/chunks".to_owned()
    } else {
        format!("/api/chunks/{}", segment(id)?)
    };
    let prereq = i.arg("prerequisite_chunk_id").unwrap_or_default();
    let req = match command {
        "chunk ingest" => {
            let tokens = i.many("pointers").into_iter().map(|s| {
                if let Some(rest) = s.strip_prefix("github:") {
                    eprintln!("warning: the 'github:' pointer prefix is deprecated (in {}) — resolving {} on its own", quote(s), quote(rest));
                    rest
                } else {
                    s
                }
            }).collect::<Vec<_>>();
            let mut body = json!({"tokens":tokens});
            optional(
                i,
                &mut body,
                &[("project", "project"), ("urgency", "urgency")],
            );
            c.request("POST", path).json(body)
        }
        "chunk group" => c
            .request("POST", format!("{path}/group"))
            .json(json!({"merge_chunk_ids":i.many("merge_ids")})),
        "chunk set" => c.request("PATCH", path).json(changes(i)?),
        "chunk depend" | "chunk release-dependency" => {
            let suffix = if command == "chunk depend" {
                ""
            } else {
                "/release"
            };
            c.request("POST", format!("{path}/dependencies{suffix}"))
                .json(json!({"prerequisite_chunk_id":prereq}))
        }
        "chunk promote" | "chunk demote" => {
            let req = c.request("POST", format!("{path}/{}", &command[6..]));
            if let Some(after) = i.arg("after") {
                req.json(json!({"after_chunk_id":after}))
            } else {
                req
            }
        }
        "chunk delete" => {
            confirm(
                i,
                format!("delete {id}? this withdraws its hub item(s) too"),
            )?;
            c.request("DELETE", path).json(json!({}))
        }
        _ => return Err(Failure::usage("unknown submission command")),
    };
    match command {
        "chunk ingest" => {
            return Ok(show(
                i,
                req.decode::<ChunkIngestResponse>().map_err(refusal)?,
                |v| {
                    format!(
                        "ingested {} pointer(s) → chunk {}",
                        i.many("pointers").len(),
                        display(&v.chunk_id)
                    )
                },
            ));
        }
        "chunk group" => {
            return Ok(show(
                i,
                req.decode::<ChunkGroupResponse>().map_err(refusal)?,
                |v| {
                    format!(
                        "grouped into {} (merged: {})",
                        display(&v.chunk_id),
                        joined(&v.merged_chunk_ids, "none")
                    )
                },
            ));
        }
        "chunk set" => {
            return Ok(show(i, req.decode().map_err(refusal)?, |v| {
                changed(i, id, v)
            }));
        }
        _ if i.has("json") => {
            use crate::api::models::{ChunkDeleteResponse, ChunkDependencyEdgeView, ChunkSummary};
            let raw = match command {
                "chunk depend" | "chunk release-dependency" => {
                    req.decode::<ChunkDependencyEdgeView>()
                        .map_err(refusal)?
                        .raw
                }
                "chunk delete" => req.decode::<ChunkDeleteResponse>().map_err(refusal)?.raw,
                _ => req.decode::<ChunkSummary>().map_err(refusal)?.raw,
            };
            return Ok(output(&raw));
        }
        // Text only acknowledges the accepted write.
        _ => {
            req.bytes().map_err(refusal)?;
        }
    }
    Ok(match command {
        "chunk depend" => format!("{id} now depends on {prereq}"),
        "chunk release-dependency" => format!("released {id}'s dependency on {prereq}"),
        "chunk promote" => format!("promoted {id} — now ready for a runner to claim"),
        "chunk demote" => format!("demoted {id} — back to not ready"),
        "chunk delete" => format!("deleted {id} — its hub item(s), if any, withdrawn"),
        _ => unreachable!(),
    })
}
