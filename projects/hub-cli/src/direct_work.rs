use crate::api::models::{
    ChunkPatchResponse, ChunkSummary, DecisionResolutionResponse, OpenDecisionsResponse,
    QuestionView,
};
use crate::api::ports::DirectWork as Port;
use fleet_cli_core::{Failure, Input, output, quote, segment};
use serde_json::{Value, json};

fn text(v: &Value) -> &str {
    v.as_str().unwrap_or("-")
}

fn list(i: &Input, c: &Port, questions: bool) -> Result<String, Failure> {
    let kind = if questions { "questions" } else { "decisions" };
    let mut req = c.request("GET", format!("/api/{kind}"));
    if let Some(project) = i.arg("project") {
        req = req.query("project", project);
    }
    let mut lines = Vec::new();
    if questions {
        let answer = req.decode::<Vec<QuestionView>>()?;
        if i.has("json") {
            return Ok(output(&answer.raw));
        }
        for row in answer.value {
            let mut line = format!(
                "{}  (chunk {}): {}",
                row.question_id, row.chunk_id, row.question
            );
            if !row.options.is_empty() {
                line += &format!("  [{}]", row.options.join("|"));
            }
            lines.push(line);
        }
    } else {
        let answer = req.decode::<OpenDecisionsResponse>()?;
        if i.has("json") {
            return Ok(output(&answer.raw));
        }
        for row in answer.value.decisions {
            let choices = row
                .choices
                .iter()
                .map(|v| v.name.as_str())
                .collect::<Vec<_>>()
                .join(", ");
            let mut line = format!(
                "{}  chunk={}  node={}  choices=[{choices}]",
                row.decision_id, row.chunk_id, row.node_name
            );
            let checks = row.check_results;
            if !checks.is_empty() {
                let red = checks.iter().filter(|v| !v.passed).count();
                line += &format!("  checks={red}/{} red", checks.len());
            }
            lines.push(line);
        }
    }
    if lines.is_empty() {
        return Ok(format!("no open {kind}"));
    }
    Ok(lines.join("\n"))
}

fn duplicate(error: Failure) -> Failure {
    if let Failure::Refusal(p) = &error {
        let v = &p.raw;
        match p.kind.as_str() {
            "question-already-answered" => {
                return Failure::local(format!(
                    "already answered by {}: {}",
                    text(&v["answered_by"]),
                    quote(text(&v["answer"]))
                ));
            }
            "decision-already-resolved" => {
                return Failure::local(format!(
                    "already resolved by {}",
                    text(&v["already_resolved_by"])
                ));
            }
            _ => {}
        }
    }
    error
}

fn migration(i: &Input) -> Result<Value, Failure> {
    if i.has("cancel") {
        if i.arg("to-graph").is_some() || i.arg("node").is_some() {
            return Err(Failure::usage(
                "--cancel cannot be combined with --to-graph/--node",
            ));
        }
        return Ok(Value::Null);
    }
    let target = i
        .arg("to-graph")
        .ok_or_else(|| Failure::usage("--to-graph is required unless --cancel"))?;
    let mut intent = json!({"to_graph":target});
    if let Some(node) = i.arg("node") {
        intent["node"] = json!(node);
    }
    Ok(intent)
}

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    let id = i
        .arg("chunk_id")
        .or_else(|| i.arg("question_id"))
        .or_else(|| i.arg("decision_id"))
        .unwrap_or_default();
    let command = i.command();
    if matches!(command, "question list" | "decision list") {
        return list(i, c, command == "question list");
    }
    let encoded = segment(id)?;
    let chunk = format!("/api/chunks/{encoded}");
    let with_note = |mut body: Value| {
        if let Some(note) = i.arg("note") {
            body["note"] = json!(note);
        }
        body
    };
    let req = match command {
        "question answer" => c
            .request("POST", format!("/api/questions/{encoded}/answers"))
            .json(json!({"answer":i.arg("answer_text")})),
        "decision resolve" => c
            .request("POST", format!("/api/decisions/{encoded}/resolutions"))
            .json(with_note(json!({"choice":i.arg("choice")}))),
        "chunk migrate" => c
            .request("PATCH", chunk)
            .json(json!({"intended_migration":migration(i)?})),
        "chunk restart" => c
            .request("POST", format!("{chunk}/restart"))
            .json(with_note(
                json!({"node":i.arg("node"),"to_graph":i.arg("to-graph")}),
            )),
        "chunk detach" => c.request("POST", format!("{chunk}/detach")),
        "chunk requeue" => {
            let req = c.request("POST", format!("{chunk}/requeues"));
            if i.arg("note").is_some() {
                req.json(with_note(json!({})))
            } else {
                req
            }
        }
        "chunk pause" | "chunk resume" | "chunk done" | "chunk stop" => {
            let verb = if command == "chunk done" {
                "complete"
            } else {
                &command[6..]
            };
            c.request("POST", format!("{chunk}/{verb}")).json(json!({}))
        }
        _ => return Err(Failure::usage("unknown direct-work command")),
    };
    match command {
        "decision resolve" => {
            let answer = req
                .decode::<DecisionResolutionResponse>()
                .map_err(duplicate)?;
            if i.has("json") {
                return Ok(output(&answer.raw));
            }
            let resolved = answer.value;
            return Ok(format!(
                "decision {id} resolved: {} (by {}){}",
                resolved.choice,
                resolved.resolved_by,
                if resolved.overrode_red_checks {
                    " — overrode red checks"
                } else {
                    ""
                }
            ));
        }
        "chunk restart" => {
            let answer = req.decode::<ChunkSummary>()?;
            if i.has("json") {
                return Ok(output(&answer.raw));
            }
            let landed = answer
                .value
                .current_node_name
                .as_deref()
                .filter(|s| !s.is_empty())
                .or(i.arg("node"))
                .unwrap_or("its current node");
            let onto = i
                .arg("to-graph")
                .map(|s| format!(" on graph `{s}`"))
                .unwrap_or_default();
            return Ok(format!(
                "restarted {id} at `{landed}`{onto} — re-entering on a fresh session"
            ));
        }
        "chunk migrate" => {
            let answer = req.decode::<ChunkPatchResponse>()?;
            if i.has("json") {
                return Ok(output(&answer.raw));
            }
            if i.has("cancel") {
                return Ok(format!("cleared {id}'s standing migration intent"));
            }
            let Some(intent) = answer.value.intended_migration else {
                return Ok(format!("{id}: migration intent not set"));
            };
            let target = intent
                .graph_name
                .as_deref()
                .filter(|s| !s.is_empty())
                .unwrap_or(&intent.graph_id);
            return Ok(if intent.mode == "forced" {
                format!(
                    "{id} will migrate to {target} node {} at its next transition",
                    intent.node_name.as_deref().unwrap_or("-")
                )
            } else {
                format!(
                    "{id} will auto-migrate to {target} at its next transition (name-matched node)"
                )
            });
        }
        "question answer" if i.has("json") => {
            let answer = req
                .decode::<crate::api::models::AnswerResult>()
                .map_err(duplicate)?;
            return Ok(output(&answer.raw));
        }
        _ if i.has("json") => return Ok(output(&req.decode::<ChunkSummary>()?.raw)),
        // Text acknowledges acceptance without relying on an answer body.
        _ => {
            req.bytes().map_err(duplicate)?;
        }
    }
    Ok(match command {
        "question answer" => format!(
            "answered {id}: {} (the runner will resume the session)",
            quote(i.arg("answer_text").unwrap_or_default())
        ),
        "chunk pause" => format!(
            "paused {id} — a runner holding it parks its worker after a brief grace period, keeping the claim; an unclaimed chunk stays out of the queue"
        ),
        "chunk resume" => format!(
            "resumed {id} — the pause is cleared; a held chunk continues from its current node, an unclaimed one rejoins the queue"
        ),
        "chunk detach" => format!(
            "detached {id} — claim removed, still at its current node; status re-derives from its remaining facts"
        ),
        "chunk requeue" => format!("requeued {id} at its current node"),
        "chunk stop" => format!("stopped {id} — terminally abandoned, its route (if any) released"),
        "chunk done" => format!("completed {id} — done, its route (if any) released"),
        _ => unreachable!(),
    })
}
