use crate::api::ports::WorkerEvidence as Port;
use chrono::{DateTime, Local, NaiveDate, NaiveDateTime, SecondsFormat, Timelike, Utc};
use fleet_cli_core::{Failure, Input, segment};

fn utc(flag: &str, raw: &str) -> Result<String, Failure> {
    let zoned = raw.as_bytes().get(10) == Some(&b'T')
        && (raw.ends_with('Z') || raw.get(19..).is_some_and(|tail| tail.contains(['+', '-'])));
    let instant = if zoned {
        DateTime::parse_from_rfc3339(raw)
            .ok()
            .filter(|t| t.nanosecond() < 1_000_000_000)
            .ok_or_else(|| {
                Failure::usage(format!(
                    "invalid value {} for '--{flag}': not an RFC 3339 time",
                    fleet_cli_core::quote(raw)
                ))
            })?
            .with_timezone(&Utc)
    } else {
        let local = NaiveDate::parse_from_str(raw, "%Y-%m-%d")
            .ok()
            .and_then(|d| d.and_hms_opt(0, 0, 0))
            .or_else(|| {
                ["%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"]
                    .iter()
                    .find_map(|fmt| NaiveDateTime::parse_from_str(raw, fmt).ok())
            });
        local
            .filter(|t| t.nanosecond() < 1_000_000_000)
            .and_then(|t| t.and_local_timezone(Local).earliest())
            .ok_or_else(|| {
                Failure::usage(format!(
                    "invalid value {} for '--{flag}': not a time\u{1e}give YYYY-MM-DD, YYYY-MM-DDTHH:MM:SS or YYYY-MM-DD HH:MM:SS\u{1f}",
                    fleet_cli_core::quote(raw)
                ))
            })?
            .with_timezone(&Utc)
    };
    let precision = if instant.timestamp_subsec_micros() == 0 {
        SecondsFormat::Secs
    } else {
        SecondsFormat::Micros
    };
    Ok(instant.to_rfc3339_opts(precision, false))
}

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    let verb = i.command();
    let (path, description) = match verb {
        "scope list" => ("scopes".into(), "the scope list".into()),
        "finding get" => {
            let id = i.arg("finding_id").unwrap_or_default();
            (format!("findings/{}", segment(id)?), format!("'{id}'"))
        }
        "finding list" => ("findings".into(), "the answered findings".into()),
        "garden findings" => ("garden/findings".into(), "the finding bucket".into()),
        "garden proposals" => ("garden/proposals".into(), "the proposal docket".into()),
        "analytics counts files"
        | "analytics counts skills"
        | "analytics counts nodes"
        | "analytics counts agent-types"
        | "analytics spend graphs"
        | "analytics spend nodes" => (
            verb.replace(' ', "/"),
            verb.trim_start_matches("analytics ").replace(' ', "/"),
        ),
        _ => return Err(Failure::usage(format!("unknown worker command: {verb}"))),
    };
    let since = i.arg("since").map(|s| utc("since", s)).transpose()?;
    let until = i.arg("until").map(|s| utc("until", s)).transpose()?;
    let lease = crate::worker::lease(i, verb)?;
    let base = crate::worker::lease_base(&lease)?;
    let mut request = c.request("GET", format!("{base}/{path}"));
    if verb == "garden proposals" {
        request = request.query("state", i.arg("state").unwrap_or("open"));
    }
    if let Some(start) = since {
        request = request.query("since", start);
    }
    if let Some(end) = until {
        request = request.query("until", end);
    }
    if i.has("by-name") {
        request = request.query("by_name", true);
    }
    if let Some(limit) = i.arg("limit").and_then(|n| n.parse::<i64>().ok()) {
        request = request.query("limit", limit);
    }
    match verb {
        "scope list" => request.decode::<Vec<ScopeView>>().map(|a| a.text),
        "finding get" => request.decode::<FindingView>().map(|a| a.text),
        "finding list" | "garden findings" => request.decode::<Vec<FindingView>>().map(|a| a.text),
        "garden proposals" => request.decode::<Vec<GardenProposalView>>().map(|a| a.text),
        _ if verb.starts_with("analytics counts ") => {
            request.decode::<AnalyticsCountsResponse>().map(|a| a.text)
        }
        _ => request.decode::<AnalyticsSpendResponse>().map(|a| a.text),
    }
    .map_err(|e| {
        Failure::local(format!(
            "{verb}: could not read {description} ({})",
            e.message()
        ))
    })
}
use crate::api::models::{
    AnalyticsCountsResponse, AnalyticsSpendResponse, FindingView, GardenProposalView, ScopeView,
};
