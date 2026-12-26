use crate::api::models::{
    FindingDetailView, FindingView, FindingsPageView, GardenProposalAcceptResponse,
    GardenProposalClosureView, GardenProposalView, GardenProposalsPageView, RunDeltaView,
    RunRowView,
};
use crate::api::ports::Findings as Port;
use crate::listing::nonempty;
use crate::listing::{Cursor, list, show};
use crate::project_option::project_path;
use chrono::{DateTime, Local, NaiveDate, NaiveDateTime, SecondsFormat, Utc};
use fleet_cli_core::{Failure, Input, output, segment};
use serde_json::{Value, json};
use std::{fs, io, path::Path};

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    let cmd = i.command();
    let id = |key| segment(i.arg(key).unwrap_or_default());
    Ok(match cmd {
        "run list" => {
            let mut req = c.request("GET", "/api/runs");
            for key in ["since", "until"] {
                if let Some(value) = i.arg(key) {
                    req = req.query(key, instant(value)?);
                }
            }
            if let Some(p) = i.arg("project") {
                req = req.query("project", p);
            }
            show(i, req.decode::<Vec<RunRowView>>()?, |rows| {
                list(rows, "no runs in this window", run_row)
            })
        }
        "run get" => show(
            i,
            c.request("GET", format!("/api/runs/{}", id("chunk_id")?))
                .decode::<RunDeltaView>()?,
            run_detail,
        ),
        "finding list" => pages(
            i,
            c,
            ("/api/findings", "findings"),
            &["scope", "routine", "source", "project"],
            |page: FindingsPageView| (page.findings, page.next_cursor),
            "no findings",
            finding_row,
        )?,
        "finding get" => show(
            i,
            c.request("GET", format!("/api/findings/{}", id("finding_id")?))
                .decode::<FindingDetailView>()?,
            finding_detail,
        ),
        "finding confirm-gone"
        | "finding not-a-finding"
        | "finding reopen"
        | "finding resolve"
        | "finding supersede"
        | "finding wont-fix" => {
            let mut body = json!({"finding_ids": i.many("finding_ids"), "note": i.arg("note")});
            if cmd == "finding supersede" {
                body["superseded_by"] = json!(i.arg("by"));
            }
            let answer = c
                .request(
                    "POST",
                    format!("/api/findings/{}", &cmd["finding ".len()..]),
                )
                .json(body)
                .decode::<Vec<FindingView>>()?;
            show(i, answer, |rows| list(rows, "no findings", finding_row))
        }
        "garden-proposal list" => pages(
            i,
            c,
            ("/api/garden-proposals", "proposals"),
            &["origin", "project"],
            |page: GardenProposalsPageView| (page.proposals, page.next_cursor),
            "no garden proposals",
            |r| format!("{}  {}", proposal_header(r), r.title),
        )?,
        "garden-proposal create" => {
            let mut body = proposal_fields(i)?;
            body["findings"] = json!(i.many("finding"));
            let path = project_path(i, c, "garden-proposals")?;
            show(
                i,
                c.request("POST", path)
                    .json(body)
                    .decode::<GardenProposalView>()?,
                proposal_detail,
            )
        }
        "garden-proposal accept" => {
            let path = format!("/api/garden-proposals/{}/accept", id("proposal_id")?);
            let mut body = proposal_fields(i)?;
            body["mint_work_item"] = json!(!i.has("no-work-item"));
            show(
                i,
                c.request("POST", path)
                    .json(body)
                    .decode::<GardenProposalAcceptResponse>()?,
                accepted_detail,
            )
        }
        "garden-proposal get"
        | "garden-proposal edit"
        | "garden-proposal pass"
        | "garden-proposal attach"
        | "garden-proposal detach" => {
            let path = format!("/api/garden-proposals/{}", id("proposal_id")?);
            let req = match cmd {
                "garden-proposal get" => c.request("GET", path),
                "garden-proposal edit" => c.request("PATCH", path).json(proposal_fields(i)?),
                "garden-proposal pass" => c
                    .request("POST", format!("{path}/pass"))
                    .json(json!({"reason":i.arg("reason")})),
                _ => c
                    .request(
                        "POST",
                        format!("{path}/{}", &cmd["garden-proposal ".len()..]),
                    )
                    .json(json!({"findings":i.many("finding_ids")})),
            };
            show(i, req.decode::<GardenProposalView>()?, proposal_detail)
        }
        _ => return Err(Failure::usage(format!("unknown command {cmd}"))),
    })
}

fn instant(value: &str) -> Result<String, Failure> {
    let utc = if let Ok(time) = DateTime::parse_from_rfc3339(value) {
        time.with_timezone(&Utc)
    } else {
        let local = NaiveDateTime::parse_from_str(value, "%Y-%m-%dT%H:%M:%S")
            .or_else(|_| NaiveDateTime::parse_from_str(value, "%Y-%m-%d %H:%M:%S"))
            .ok()
            .or_else(|| {
                NaiveDate::parse_from_str(value, "%Y-%m-%d")
                    .ok()?
                    .and_hms_opt(0, 0, 0)
            });
        local
            .and_then(|v| v.and_local_timezone(Local).earliest())
            .ok_or_else(|| {
                Failure::usage(format!("invalid time {}", fleet_cli_core::quote(value)))
            })?
            .with_timezone(&Utc)
    };
    let precision = if utc.timestamp_subsec_micros() == 0 {
        SecondsFormat::Secs
    } else {
        SecondsFormat::Micros
    };
    Ok(utc.to_rfc3339_opts(precision, false))
}

fn pages<P: serde::de::DeserializeOwned, T>(
    i: &Input,
    c: &Port,
    (path, key): (&str, &str),
    filters: &[&str],
    unpack: impl Fn(P) -> (Vec<T>, Option<String>),
    empty: &str,
    render: fn(&T) -> String,
) -> Result<String, Failure> {
    let mut cursor = Cursor::new();
    let mut raw = Vec::new();
    let mut lines = Vec::new();
    loop {
        let mut req = c.request("GET", path);
        if key == "findings" {
            req = req.query("include_gone", i.has("include-gone"));
        }
        for &k in filters {
            if let Some(value) = i.arg(k) {
                req = req.query(k, value);
            }
        }
        req = req.query("limit", 1000);
        if let Some(token) = cursor.current() {
            req = req.query("cursor", token);
        }
        let mut page = req.decode::<P>()?;
        let (rows, next) = unpack(page.value);
        let invalid = || Failure::local(format!("invalid page from {path}"));
        if i.has("json") {
            raw.append(page.raw[key].as_array_mut().ok_or_else(invalid)?);
        } else {
            lines.extend(rows.iter().map(render));
        }
        if !cursor.advance(next, invalid)? {
            break;
        }
    }
    Ok(if i.has("json") {
        output(&Value::Array(raw))
    } else if lines.is_empty() {
        empty.into()
    } else {
        lines.join("\n")
    })
}

fn proposal_fields(i: &Input) -> Result<Value, Failure> {
    let mut body = json!({});
    for key in ["title", "class", "routine", "reason", "urgency"] {
        if let Some(v) = i.arg(key) {
            body[key] = json!(v);
        }
    }
    if let Some(path) = i.native("body-file").map(Path::new) {
        let text = if path == Path::new("-") {
            io::read_to_string(io::stdin())
        } else {
            fs::read_to_string(path)
        }
        .map_err(|e| Failure::local(format!("failed to read {}: {e}", path.display())))?;
        body["body"] = Value::String(text);
    }
    Ok(body)
}

fn run_row(r: &RunRowView) -> String {
    let ids = r
        .delivered
        .iter()
        .map(|set| set.finding_set_id.as_str())
        .collect::<Vec<_>>()
        .join(", ");
    format!(
        "{}  {}  {}/{}  mode={}  outcome={}  delivered=[{}]",
        r.chunk_id,
        r.minted_at,
        r.routine_name,
        r.scope_slug,
        r.mode,
        r.outcome,
        if ids.is_empty() { "-" } else { &ids }
    )
}

fn run_detail(r: &RunDeltaView) -> String {
    let mut lines = vec![
        format!(
            "{}  {}/{}  mode={}",
            r.chunk_id, r.routine_name, r.scope_slug, r.mode
        ),
        format!("  outcome: {}", r.outcome),
    ];
    if let Some(e) = &r.escalation {
        lines.push(format!(
            "  escalated at: {}",
            nonempty(&e.node_name).unwrap_or("unknown node")
        ));
        // The hub empties both commands for a caller without the tenant-wide view.
        if !e.takeover_command.is_empty() {
            lines.push(format!("    takeover: {}", e.takeover_command));
        }
        if !e.wrapped_takeover_command.is_empty() {
            lines.push(format!(
                "    takeover (wrapped): {}",
                e.wrapped_takeover_command
            ));
        }
    }
    for set in &r.sets {
        let revs = &set.revisions;
        let revisions = if revs.is_empty() {
            "no repositories recorded".into()
        } else {
            revs.iter()
                .map(|(repo, rev)| format!("{repo}@{rev}"))
                .collect::<Vec<_>>()
                .join(", ")
        };
        lines.push(format!("  set {}  ({revisions})", set.finding_set_id));
        if let Some(m) = &set.measurement {
            lines.push(format!("    measurement: {m}"));
        }
        for f in &set.added {
            lines.push(format!(
                "    + [{}] {}  {}: {}",
                nonempty(&f.finding_id).unwrap_or("unmatched"),
                f.class,
                f.locus,
                f.summary
            ));
        }
        for f in &set.observed {
            let description = nonempty(&f.class)
                .map(|class| {
                    format!(
                        " {class}  {}: {}",
                        f.locus.as_deref().unwrap_or("None"),
                        f.summary.as_deref().unwrap_or("None")
                    )
                })
                .unwrap_or_default();
            lines.push(format!("    = {}{description}", f.finding_id));
        }
        for f in &set.gone {
            lines.push(format!("    - {}: {}", f.finding_id, f.note));
        }
    }
    lines.join("\n")
}

fn finding_row(f: &FindingView) -> String {
    let suffix = nonempty(&f.note)
        .map(|n| format!("  ({n})"))
        .unwrap_or_default();
    format!(
        "{}  {}  class={}  {}{suffix}",
        f.finding_id, f.state, f.class, f.locus
    )
}

fn finding_detail(f: &FindingDetailView) -> String {
    let source = if f.source == "review" {
        format!(
            "source=review  severity={}  raised_by={}",
            f.severity.as_deref().unwrap_or("None"),
            f.raised_by_chunk_id.as_deref().unwrap_or("None")
        )
    } else {
        format!("routine={}", f.routine_name.as_deref().unwrap_or("None"))
    };
    let mut lines = vec![
        format!(
            "{}  {}  {source}  scope={}",
            f.finding_id, f.state, f.scope_slug
        ),
        format!("  class={}  locus={}", f.class, f.locus),
        format!("  {}", f.summary),
    ];
    if let Some(v) = nonempty(&f.introduced) {
        lines.push(format!("  introduced: {v}"));
    }
    lines.push(format!(
        "  last_seen_at={}  observed_count={}",
        nonempty(&f.last_seen_at).unwrap_or("-"),
        f.observed_count
    ));
    if let Some(n) = nonempty(&f.note) {
        lines.push(format!("  note: {n}"));
    }
    lines.join("\n")
}

fn proposal_header(p: &GardenProposalView) -> String {
    header(
        &p.proposal_id,
        &p.class,
        &p.origin,
        p.routine_name.as_deref(),
        p.created_by.as_deref(),
    )
}
fn header(
    id: &str,
    class: &str,
    origin: &str,
    routine: Option<&str>,
    created_by: Option<&str>,
) -> String {
    let mut header = format!("{id}  class={class}  origin={origin}");
    if let Some(name) = routine {
        header.push_str(&format!("  routine={name}"));
    }
    if origin == "operator"
        && let Some(by) = created_by
    {
        header.push_str(&format!("  created_by={by}"));
    }
    header
}

fn proposal_detail(p: &GardenProposalView) -> String {
    detail(
        proposal_header(p),
        &p.title,
        &p.body,
        &p.findings,
        p.closure.as_ref(),
        None,
    )
}
fn accepted_detail(p: &GardenProposalAcceptResponse) -> String {
    let header = header(
        &p.proposal_id,
        &p.class,
        &p.origin,
        p.routine_name.as_deref(),
        p.created_by.as_deref(),
    );
    detail(
        header,
        &p.title,
        &p.body,
        &p.findings,
        p.closure.as_ref(),
        p.chunk_id.as_deref(),
    )
}
fn detail(
    header: String,
    title: &str,
    body: &str,
    ids: &[String],
    closure: Option<&GardenProposalClosureView>,
    chunk: Option<&str>,
) -> String {
    let mut lines = vec![header, format!("  {title}"), format!("  {body}")];
    if !ids.is_empty() {
        lines.push(format!("  findings: {}", ids.join(", ")));
    }
    if let Some(closure) = closure {
        let who = format!("by {} at {}", closure.closed_by, closure.closed_at);
        if closure.closure == "passed" {
            lines.push(format!(
                "  passed {who}: {}",
                closure.reason.as_deref().unwrap_or("None")
            ));
        } else {
            let outcome = if closure.item_outcome.as_deref() == Some("minted") {
                format!(
                    " → {}:{}",
                    closure.source.as_deref().unwrap_or("None"),
                    closure.r#ref.as_deref().unwrap_or("None")
                )
            } else {
                ", no work item minted".into()
            };
            lines.push(format!("  accepted {who}{outcome}"));
            if let Some(reason) = nonempty(&closure.reason) {
                lines.push(format!("  reason: {reason}"));
            }
        }
    }
    if let Some(chunk) = chunk {
        lines.push(format!("  → chunk {chunk}"));
    }
    lines.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn escalated(takeover: &str, wrapped: &str) -> String {
        run_detail(
            &serde_json::from_value(serde_json::json!({
                "chunk_id": "ch_1", "routine_name": "nightly", "scope_slug": "winter", "mode": "full",
                "outcome": "needs_human", "sets": [],
                "escalation": {
                    "node_name": "build",
                    "takeover_command": takeover,
                    "wrapped_takeover_command": wrapped,
                },
            }))
            .unwrap(),
        )
    }

    #[test]
    fn a_run_omits_the_takeover_commands_the_hub_leaves_empty() {
        let shown = escalated("resume", "wrapped");
        assert!(shown.contains("    takeover: resume\n    takeover (wrapped): wrapped"));

        let withheld = escalated("", "");
        assert!(withheld.contains("  escalated at: build"));
        assert!(!withheld.contains("takeover"));
    }
}
