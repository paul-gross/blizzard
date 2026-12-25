use super::{label, show};
use crate::api::models::*;
use crate::api::ports::Diagnostics as Port;
use chrono::{DateTime, Local, Utc};
use fleet_cli_core::{Failure, Input, output};
use fleet_cli_core::{
    endpoint,
    replay::{Range, instant, iso},
};
use serde_json::json;

fn cursor(at: &Option<String>, lag: Option<f64>) -> String {
    let at = label(at, "none yet");
    let lag = lag.map_or_else(|| "none waiting".into(), |n| format!("{n:.0}s"));
    format!("{at}  lag: {lag}")
}

fn last_error(at: &Option<String>, ongoing: bool, message: &Option<String>) -> String {
    let Some(at) = at else {
        return "last error: none".into();
    };
    let state = if ongoing { "ongoing" } else { "recovered" };
    format!("last error: {at}  ({state})  {}", label(message, ""))
}

fn rejected(setting: &Option<String>, value: &Option<String>) -> String {
    format!("{}='{}'", label(setting, ""), label(value, ""))
}

fn count(n: Option<i64>) -> String {
    n.map_or_else(|| "null".into(), |n| n.to_string())
}

pub(super) fn status(i: &Input, c: &Port) -> Result<String, Failure> {
    if i.command() == "traces status" {
        let mut answer = c
            .request("GET", "/api/traces/status")
            .decode::<TraceStatusResponse>()?;
        endpoint::redact(&mut answer.value.endpoint, &mut answer.raw);
        Ok(show(i, answer, traces))
    } else {
        Ok(show(
            i,
            c.request("GET", "/api/egress/status")
                .decode::<EgressStatusResponse>()?,
            egress,
        ))
    }
}

fn traces(s: &TraceStatusResponse) -> String {
    let mut lines = Vec::new();
    match s.state.as_str() {
        "enabled" => lines.push(format!(
            "tracing: on, exporting to {}",
            label(&s.endpoint, "")
        )),
        "rejected" => {
            lines.push(format!(
                "tracing: off — {} is not supported",
                rejected(&s.rejected_setting, &s.rejected_value)
            ));
            lines.push("point the hub at an OpenTelemetry Collector that receives OTLP over HTTP, and fan out from there".into());
        }
        _ => return "tracing: off".into(),
    }
    lines.push(format!("cursor: {}", cursor(&s.cursor_at, s.lag_seconds)));
    lines.push(match &s.last_export_at {
        Some(at) => format!(
            "last export: {at}  ({} spans)",
            count(s.last_export_span_count)
        ),
        None => "last export: none".into(),
    });
    lines.push(last_error(
        &s.last_error_at,
        s.last_error_ongoing,
        &s.last_error_message,
    ));
    lines.join("\n")
}

fn egress(s: &EgressStatusResponse) -> String {
    let mut lines = Vec::new();
    let setting = rejected(&s.rejected_setting, &s.rejected_value);
    match s.state.as_str() {
        "off" => return "egress: off".into(),
        "rejected" => return format!("egress: off — {setting} is not available"),
        _ => lines.push(format!(
            "egress: on, writing {} to {}",
            label(&s.format, ""),
            label(&s.directory, "")
        )),
    }
    if s.rejected_setting.is_some() {
        lines.push(format!("events: off — {setting} names no key"))
    }
    for d in &s.datasets {
        lines.push(format!(
            "{}: cursor {}",
            d.name,
            cursor(&d.cursor_at, d.lag_seconds)
        ))
    }
    lines.push(match &s.last_pass_at {
        Some(at) => format!(
            "last pass: {at}  ({}, {} rows)",
            label(&s.last_pass_dataset, ""),
            count(s.last_pass_row_count)
        ),
        None => "last pass: none".into(),
    });
    lines.push(format!("last file: {}", label(&s.last_file, "none")));
    lines.push(last_error(
        &s.last_error_at,
        s.last_error_ongoing,
        &s.last_error_message,
    ));
    let free = s
        .free_bytes
        .filter(|&n| n >= 0)
        .map_or_else(|| "unreadable".into(), |n| format!("{n} bytes"));
    lines.push(format!(
        "free space: {free}  (min {} bytes)",
        count(s.min_free_bytes)
    ));
    lines.join("\n")
}

pub(super) fn reset(i: &Input, c: &Port) -> Result<String, Failure> {
    let to = instant(i.arg("to").unwrap_or_default())?;
    let body = json!({"dataset":i.arg("dataset"),"to":iso(to)});
    let answer = c
        .request("POST", "/api/egress/reset")
        .json(body)
        .decode::<EgressResetResponse>()?;
    Ok(show(i, answer, |r| {
        format!(
            "{} cursor moved from {} to {}; the window was {}",
            r.dataset,
            label(&r.from_at, "no cursor yet"),
            r.to_at,
            r.direction
        )
    }))
}

// Partial progress lives in top-level extensions on these two problem types.
fn export_error(error: Failure, window: Option<&str>) -> Failure {
    let context = match (&error, window) {
        (Failure::Refusal(p), None) if p.kind == "egress-backfill-failed" => {
            let counts = p.raw["datasets"]
                .as_array()
                .into_iter()
                .flatten()
                .map(|d| {
                    format!(
                        "{} {} rows in {} files",
                        d["rows"],
                        d["dataset"].as_str().unwrap_or_default(),
                        d["files"]
                    )
                })
                .collect::<Vec<_>>()
                .join(", ");
            let placed = if counts.is_empty() {
                "nothing"
            } else {
                &counts
            };
            format!(
                "{}; committed {placed} before it stopped",
                p.raw["cause"].as_str().unwrap_or_default()
            )
        }
        (Failure::Refusal(p), Some(w)) if p.kind == "trace-replay-failed" => {
            let r = &p.raw;
            format!(
                "told {} steps, {} chunks, {} spans in {} batches of {} before it stopped",
                r["steps"],
                r["chunks"].as_u64().unwrap_or_default(),
                r["spans"],
                r["batches"],
                w
            )
        }
        (_, Some(w)) => w.into(),
        (_, None) => return error,
    };
    Failure::local(format!("{} ({context})", error.message()))
}

pub(super) fn backfill(i: &Input, c: &Port) -> Result<String, Failure> {
    let dry = i.has("dry-run");
    let body = json!({
        "since":iso(instant(i.arg("since").unwrap_or_default())?),
        "until":iso(instant(i.arg("until").unwrap_or_default())?),
        "dataset":i.arg("dataset"),"dry_run":dry
    });
    let answer = c
        .request("POST", "/api/egress/backfill")
        .timeout(600)
        .json(body)
        .decode::<EgressBackfillResponse>()
        .map_err(|e| export_error(e, None))?;
    let verb = if dry { "would write" } else { "wrote" };
    Ok(show(i, answer, |v| {
        v.datasets
            .iter()
            .map(|d| format!("{verb} {} {} rows in {} files", d.rows, d.dataset, d.files))
            .collect::<Vec<_>>()
            .join("\n")
    }))
}

#[derive(Default)]
struct Totals {
    steps: u64,
    chunks: u64,
    spans: u64,
    batches: u64,
}
impl Totals {
    fn add(&mut self, r: &TraceReplayResponse, window: &str) -> Result<(), Failure> {
        for (total, n) in [
            (&mut self.steps, r.steps),
            (&mut self.chunks, r.chunks),
            (&mut self.spans, r.spans),
            (&mut self.batches, r.batches),
        ] {
            let n = u64::try_from(n)
                .map_err(|_| Failure::local(format!("invalid trace replay response ({window})")))?;
            *total = total
                .checked_add(n)
                .ok_or_else(|| Failure::local(format!("trace replay total overflow ({window})")))?;
        }
        Ok(())
    }
}

pub(super) fn replay(i: &Input, c: &Port) -> Result<String, Failure> {
    replay_at(i, c, Utc::now)
}

fn replay_at(i: &Input, c: &Port, now: impl FnOnce() -> DateTime<Utc>) -> Result<String, Failure> {
    let range = Range::new(
        i.arg("since").unwrap_or_default(),
        i.arg("until").unwrap_or_default(),
        Local,
        now,
        |s| Failure::usage(format!("invalid time {}", fleet_cli_core::quote(s))),
    )?;
    let status = c
        .request("GET", "/api/traces/status")
        .decode::<TraceStatusResponse>()?;
    let (windows, plan) = range.windows(status.value.replay_max_window_seconds)?;
    let dry = i.has("dry-run");
    let mut total = Totals::default();
    for part in plan {
        let window = part.label;
        let body = json!({"since":part.since,"until":part.until,"dry_run":dry});
        let result = c
            .request("POST", "/api/traces/replay")
            .timeout(600)
            .json(body)
            .decode::<TraceReplayResponse>()
            .map_err(|e| export_error(e, Some(&window)))
            .and_then(|answer| {
                total.add(&answer.value, &window)?;
                Ok(answer.value)
            })
            .map_err(|error| {
                let message = error.message();
                let resume = part.resume;
                Failure::local(format!("{message}\u{1e}resume with --since {resume}\u{1f}"))
            })?;
        if windows > 1 && !i.has("json") {
            eprintln!(
                "{window} [{}, {}): {} steps, {} chunks, {} spans",
                part.since, part.until, result.steps, result.chunks, result.spans
            );
        }
    }
    let Totals {
        steps,
        chunks,
        spans,
        batches,
    } = total;
    if i.has("json") {
        return Ok(output(
            &json!({"steps":steps,"chunks":chunks,"spans":spans,"batches":batches,"windows":windows,"dry_run":dry}),
        ));
    }
    let verb = if dry { "would tell" } else { "told" };
    Ok(format!(
        "{verb} {steps} steps, {chunks} chunks, {spans} spans in {batches} batches"
    ))
}
