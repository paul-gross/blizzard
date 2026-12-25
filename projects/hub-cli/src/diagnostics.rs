use crate::api::models::*;
use crate::api::ports::Diagnostics as Port;
use crate::listing::{Cursor, list as listing, show};
use chrono::{DateTime, Local, NaiveDate, NaiveDateTime, SecondsFormat, Utc};
use fleet_cli_core::{Failure, Input, output};
use serde_json::{Value, json};
use std::io::{self, BufRead, BufReader, Write};

mod exports;
mod transcript;

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    match i.command() {
        "events" => feed(i, c),
        "analytics re-derive" => derive(i, c),
        "analytics events" | "analytics summary" => analytics(i, c),
        "traces replay" => exports::replay(i, c),
        "traces status" | "egress status" => exports::status(i, c),
        "egress reset" => exports::reset(i, c),
        "egress backfill" => exports::backfill(i, c),
        "chunk transcript list" | "chunk transcript get" => transcript::read(i, c),
        other => Err(Failure::usage(format!(
            "unknown diagnostics command: {other}"
        ))),
    }
}

fn label<'a>(v: &'a Option<String>, fallback: &'a str) -> &'a str {
    v.as_deref().filter(|s| !s.is_empty()).unwrap_or(fallback)
}

fn instant(value: &str) -> Result<DateTime<Utc>, Failure> {
    let utc = if let Ok(t) = DateTime::parse_from_rfc3339(value) {
        t.with_timezone(&Utc)
    } else {
        NaiveDateTime::parse_from_str(value, "%Y-%m-%dT%H:%M:%S")
            .or_else(|_| NaiveDateTime::parse_from_str(value, "%Y-%m-%d %H:%M:%S"))
            .ok()
            .or_else(|| {
                NaiveDate::parse_from_str(value, "%Y-%m-%d")
                    .ok()?
                    .and_hms_opt(0, 0, 0)
            })
            .and_then(|t| t.and_local_timezone(Local).earliest())
            .ok_or_else(|| {
                Failure::usage(format!("invalid time {}", fleet_cli_core::quote(value)))
            })?
            .with_timezone(&Utc)
    };
    DateTime::from_timestamp_micros(utc.timestamp_micros())
        .ok_or_else(|| Failure::usage(format!("invalid time {}", fleet_cli_core::quote(value))))
}

fn iso(t: DateTime<Utc>) -> String {
    let precision = if t.timestamp_subsec_micros() == 0 {
        SecondsFormat::Secs
    } else {
        SecondsFormat::Micros
    };
    t.to_rfc3339_opts(precision, false)
}

fn limit(i: &Input) -> Result<Option<i64>, Failure> {
    i.arg("limit")
        .map(str::parse)
        .transpose()
        .map_err(|_| Failure::usage("invalid --limit"))
}

fn feed(i: &Input, c: &Port) -> Result<String, Failure> {
    let all = i.has("all");
    for flag in ["cursor", "limit"] {
        if all && i.given(flag) {
            return Err(Failure::usage(format!(
                "--all is incompatible with --{flag}"
            )));
        }
    }
    let mut cursor = Cursor::new();
    let mut raw = Vec::new();
    let mut lines = Vec::new();
    loop {
        let mut request = c.request("GET", "/api/events");
        for (flag, key) in [
            ("severity", "severity"),
            ("runner", "runner_id"),
            ("chunk", "chunk_id"),
            ("kind", "kind"),
        ] {
            if let Some(value) = i.arg(flag) {
                request = request.query(key, value)
            }
        }
        for flag in ["since", "until"] {
            if let Some(value) = i.arg(flag) {
                request = request.query(flag, iso(instant(value)?));
            }
        }
        if all {
            request = request.query("limit", 1000);
            if let Some(token) = cursor.current() {
                request = request.query("cursor", token);
            }
        } else {
            if let Some(n) = limit(i)? {
                request = request.query("limit", n);
            }
            if let Some(token) = i.arg("cursor") {
                request = request.query("cursor", token);
            }
        }
        if let Some(project) = i.arg("project") {
            request = request.query("project", project);
        }
        let mut body = request.decode::<EventsResponse>()?;
        let next = body.value.next_cursor.take();
        if !all {
            if i.has("json") {
                return Ok(output(&body.raw));
            }
            let mut text = listing(&body.value.events, "no events", event_line);
            if let Some(token) = next {
                text += &format!("\nnext cursor: {token}")
            }
            return Ok(text);
        }
        let invalid = || c.unreadable("GET", "/api/events");
        if i.has("json") {
            raw.append(body.raw["events"].as_array_mut().ok_or_else(invalid)?);
        } else {
            lines.extend(body.value.events.iter().map(event_line));
        }
        if !cursor.advance(next, invalid)? {
            break;
        }
    }
    Ok(if i.has("json") {
        output(&Value::Array(raw))
    } else if lines.is_empty() {
        "no events".into()
    } else {
        lines.join("\n")
    })
}

fn event_line(r: &EventView) -> String {
    let mut line = format!("{}  {:<8} {}", r.recorded_at, r.severity, r.kind);
    for (key, name) in [
        (&r.runner_id, "runner"),
        (&r.chunk_id, "chunk"),
        (&r.node_name, "node"),
    ] {
        let v = label(key, "");
        if !v.is_empty() {
            line += &format!(" {name}={v}")
        }
    }
    line += &format!("  {}", r.message);
    if let Some(explanation) = r
        .detail
        .as_ref()
        .and_then(|d| d.get("detail"))
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
    {
        line += &format!(" ({explanation})")
    }
    line
}

fn derive(i: &Input, c: &Port) -> Result<String, Failure> {
    if i.arg("segment").is_some() && i.arg("chunk").is_some() {
        return Err(Failure::local(
            "--segment and --chunk are mutually exclusive",
        ));
    }
    let limit = limit(i)?.unwrap_or(50);
    let mut body = json!({"limit":limit});
    for key in ["segment", "chunk"] {
        if let Some(id) = i.arg(key) {
            body[format!("{key}_id")] = json!(id)
        }
    }
    let result = c
        .request("POST", "/api/analytics/re-derive")
        .json(body)
        .decode::<ReDeriveResponse>()?;
    Ok(if i.has("json") {
        output(&result.raw)
    } else if result.value.not_visible {
        "segment is not visible; nothing derived".into()
    } else {
        format!(
            "derived {}, {} remaining in scope",
            result.value.derived, result.value.remaining
        )
    })
}

fn applicable(dataset: &str, flag: &str) -> bool {
    match flag {
        "extractor-version" => dataset.starts_with("counts-"),
        "kind" => matches!(dataset, "counts-agent-types" | "counts-nodes"),
        "tool" | "subject-prefix" => matches!(
            dataset,
            "counts-files" | "counts-agent-types" | "counts-nodes"
        ),
        "node" => matches!(
            dataset,
            "counts-files" | "counts-skills" | "counts-agent-types"
        ),
        "cursor" | "ndjson" => dataset == "spend-chunks",
        "limit" => matches!(dataset, "spend-chunks" | "counts-files"),
        "by-name" => dataset.ends_with("-nodes") || dataset.ends_with("-graphs"),
        _ => true,
    }
}

fn analytics(i: &Input, c: &Port) -> Result<String, Failure> {
    let dataset = i.arg("dataset").unwrap_or("events");
    let stream = i.has("ndjson");
    let (measure, mut path) = match dataset.split_once('-') {
        Some((measure, dim)) => (measure, format!("/api/analytics/{measure}/{dim}")),
        None => ("events", "/api/analytics/events".into()),
    };
    if dataset != "events" {
        for flag in [
            "extractor-version",
            "kind",
            "tool",
            "subject-prefix",
            "node",
            "cursor",
            "limit",
            "ndjson",
            "by-name",
        ] {
            if i.given(flag) && !applicable(dataset, flag) {
                return Err(Failure::usage(format!(
                    "--{flag} does not apply to dataset '{dataset}'"
                )));
            }
        }
    }
    if stream {
        for flag in ["json", "cursor", "limit"] {
            if i.given(flag) || (flag == "json" && i.has(flag)) {
                return Err(Failure::usage(format!(
                    "--ndjson is incompatible with --{flag}"
                )));
            }
        }
        path += "/ndjson";
    }
    let mut request = c.request("GET", path);
    for flag in [
        "graph",
        "source",
        "since",
        "until",
        "extractor-version",
        "kind",
        "tool",
        "subject-prefix",
        "node",
        "harness-id",
        "harness-version",
        "model",
        "effort",
        "project",
        "cursor",
    ] {
        if let Some(v) = i.arg(flag) {
            request = match flag {
                "graph" | "node" => request.query(format!("{flag}_id"), v),
                "since" | "until" => request.query(flag, iso(instant(v)?)),
                _ => request.query(flag.replace('-', "_"), v),
            };
        }
    }
    if stream {
        let reader = BufReader::new(request.stream()?);
        let mut out = io::stdout().lock();
        for line in reader.lines() {
            let line = line.map_err(|e| Failure::local(format!("reading NDJSON: {e}")))?;
            writeln!(out, "{line}")
                .and_then(|_| out.flush())
                .map_err(|e| Failure::local(format!("writing NDJSON: {e}")))?;
        }
        return Ok(String::new());
    }
    let limit = limit(i)?;
    if let Some(limit) = limit {
        request = request.query("limit", limit)
    } else if matches!(dataset, "events" | "spend-chunks") {
        request = request.query("limit", 200)
    }
    if i.has("by-name") {
        request = request.query("by_name", true)
    }
    let mut lines = match measure {
        "events" => show(i, request.decode::<AnalyticsEventsResponse>()?, |v| {
            listing(&v.events, "no events", event)
        }),
        "counts" => show(i, request.decode::<AnalyticsCountsResponse>()?, |v| {
            listing(&v.counts, "no counts", |r| {
                format!(
                    "{}: {}",
                    named_key(&r.key, &r.graph_name, &r.node_name),
                    r.count
                )
            })
        }),
        "durations" => show(i, request.decode::<AnalyticsDurationsResponse>()?, |v| {
            listing(&v.durations, "no durations", |r| {
                format!(
                    "{}  steps={}  total={:.1}s  avg={:.1}s",
                    named_key(&r.key, &r.graph_name, &r.node_name),
                    r.completed_steps,
                    r.total_seconds,
                    r.avg_seconds
                )
            })
        }),
        "outcomes" => show(i, request.decode::<AnalyticsOutcomesResponse>()?, |v| {
            listing(&v.outcomes, "no outcomes", outcome)
        }),
        "spend" if dataset == "spend-chunks" => {
            show(i, request.decode::<AnalyticsChunkSpendResponse>()?, |v| {
                listing(&v.spend, "no chunk spend rollups", |r| {
                    spend(
                        &r.chunk_id,
                        r.cost_usd,
                        r.estimated_cost_usd,
                        r.cost_partial,
                        [
                            r.input_tokens,
                            r.output_tokens,
                            r.cache_read_tokens,
                            r.cache_create_tokens,
                        ],
                    )
                })
            })
        }
        "spend" => show(i, request.decode::<AnalyticsSpendResponse>()?, |v| {
            listing(&v.spend, "no spend rollups", |r| {
                spend(
                    &named_key(&r.key, &r.graph_name, &r.node_name),
                    r.cost_usd,
                    r.estimated_cost_usd,
                    r.cost_partial,
                    [
                        r.input_tokens,
                        r.output_tokens,
                        r.cache_read_tokens,
                        r.cache_create_tokens,
                    ],
                )
            })
        }),
        _ => return Err(Failure::usage(format!("unknown dataset '{dataset}'"))),
    };
    if dataset == "counts-files"
        && !i.has("json")
        && let Some(n) = limit
    {
        lines += &format!("\ntop at most {n} paths; other paths may be omitted");
    }
    Ok(lines)
}

fn named_key(key: &str, graph: &Option<String>, node: &Option<String>) -> String {
    let name = [label(graph, ""), label(node, "")]
        .into_iter()
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join("/");
    if name.is_empty() || name == key {
        key.into()
    } else {
        format!("{key} ({name})")
    }
}

fn event(r: &AnalyticsEventView) -> String {
    let mut line = format!(
        "{}  {:<16} chunk={} node={}",
        label(&r.occurred_at, "-"),
        r.kind,
        r.chunk_id,
        r.node_id
    );
    for (k, prefix) in [(&r.tool, "  tool="), (&r.subject, "  ")] {
        let value = label(k, "");
        if !value.is_empty() {
            line += prefix;
            line += value
        }
    }
    line
}
fn outcome(r: &AnalyticsOutcomeView) -> String {
    let choices = r
        .choice_counts
        .iter()
        .map(|(k, n)| format!("{k}={n}"))
        .collect::<Vec<_>>()
        .join(", ");
    format!(
        "{}  choices=[{choices}]  attempt_failures={}",
        named_key(&r.node_id, &r.graph_name, &r.node_name),
        r.attempt_failures
    )
}
fn spend(
    key: &str,
    billed: f64,
    estimate: Option<f64>,
    partial: bool,
    [input, out, read, create]: [i64; 4],
) -> String {
    format!(
        "{key}  {}  in={input} out={out} cache_read={read} cache_create={create}",
        crate::view::cost(fleet_cli_domain::status::Cost::new(
            billed, estimate, partial
        ))
    )
}
