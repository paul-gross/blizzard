use crate::api::models::{
    HostRegistryView, NextClaimEntry, NextClaimPassedEntry, NextClaimResponse, RunnerRegistryView,
    UrgencyRef,
};
use crate::{status, view};

pub(super) fn text(s: &str) -> &str {
    if s.is_empty() { "-" } else { s }
}
fn optional(s: &Option<String>) -> &str {
    s.as_deref().map(text).unwrap_or("-")
}
pub(super) fn join<'a>(entries: impl IntoIterator<Item = &'a String>) -> String {
    let items = entries.into_iter().map(|s| text(s)).collect::<Vec<_>>();
    if items.is_empty() {
        "-".into()
    } else {
        items.join(", ")
    }
}
fn boolean(v: bool) -> &'static str {
    if v { "True" } else { "False" }
}
fn connection(state: &str, online: bool) -> &'static str {
    view::connection(status::connection(state, online))
}

pub(super) fn list<T>(
    records: &[T],
    group: &str,
    plural: &str,
    name: fn(&T) -> &str,
    line: fn(&T, usize) -> String,
) -> String {
    let Some(width) = records.iter().map(|v| text(name(v)).chars().count()).max() else {
        return format!("no {plural} — add one with `winter hub {group} add <name>`");
    };
    records
        .iter()
        .map(|v| line(v, width.max(16)))
        .collect::<Vec<_>>()
        .join("\n")
}

pub(super) fn host_line(v: &HostRegistryView, width: usize) -> String {
    let state = connection(&v.connection, v.online);
    let mut line = format!(
        "{}  {:<width$} {state:<15} runners={}",
        text(&v.host_id),
        text(&v.host_name),
        v.runner_ids.len()
    );
    if v.retired {
        line += &format!(
            " [retired {} by {}]",
            optional(&v.retired_at),
            optional(&v.retired_by)
        );
    }
    line
}

pub(super) fn runner_line(v: &RunnerRegistryView, width: usize) -> String {
    view::runner_line(status::runner(v.clone()), width)
}

pub(super) fn host(v: HostRegistryView) -> String {
    [
        host_line(&v, 16),
        format!("  added={} by {}", text(&v.added_at), optional(&v.added_by)),
        format!(
            "  url={}  enrolled={}",
            optional(&v.url),
            boolean(v.enrolled)
        ),
        format!(
            "  workspaces={}",
            join(v.workspaces.iter().map(|w| &w.workspace_id))
        ),
        format!(
            "  subscriptions={}",
            join(v.subscriptions.iter().map(|s| &s.slug))
        ),
        format!("  runners={}", join(&v.runner_ids)),
    ]
    .join("\n")
}

pub(super) fn runner(v: RunnerRegistryView) -> String {
    let mut lines = vec![
        format!(
            "{}  {}  {}  ws={}",
            text(&v.runner_id),
            text(&v.runner_name),
            connection(&v.connection, v.online),
            optional(&v.workspace_id)
        ),
        format!("  added={} by {}", text(&v.added_at), optional(&v.added_by)),
        format!(
            "  hub_paused={}  locally_paused={}",
            boolean(v.hub_paused),
            boolean(v.locally_paused)
        ),
    ];
    if v.retired {
        lines.push(format!(
            "  retired={} by {}",
            optional(&v.retired_at),
            optional(&v.retired_by)
        ));
    }
    lines.join("\n")
}

fn claim(position: i64, id: &str, urgency: &Option<UrgencyRef>) -> String {
    let slug = urgency.as_ref().map(|u| text(&u.slug)).unwrap_or("-");
    format!("{position}  {}  urgency={slug}", text(id))
}

fn scenario(
    lines: &mut Vec<String>,
    next: Option<&NextClaimEntry>,
    passed: &[NextClaimPassedEntry],
    total: i64,
    prefix: &str,
) {
    let next = next
        .map(|e| claim(e.position, &e.chunk_id, &e.urgency))
        .unwrap_or_else(|| "- (nothing in claim order this runner can use)".to_owned());
    lines.push(format!("{prefix}next  {next}"));
    for entry in passed {
        let mut reason = text(&entry.reason).to_owned();
        if reason == "blocked"
            && let Some(id) = entry.prerequisite.as_deref().filter(|s| !s.is_empty())
        {
            reason = format!("blocked by {id}");
            if entry.prerequisite_count > 1 {
                reason += &format!(" (+{} more)", entry.prerequisite_count - 1);
            }
        }
        let item = claim(entry.position, &entry.chunk_id, &entry.urgency);
        lines.push(format!("{prefix}  passed  {item}  {reason}"));
    }
    let remainder = total.saturating_sub(passed.len() as i64);
    if remainder > 0 {
        lines.push(format!("{prefix}  ... and {remainder} more passed"));
    }
}

pub(super) fn next_claim(v: NextClaimResponse) -> String {
    let mut lines = vec!["preparing at repository targets:".to_owned()];
    scenario(&mut lines, v.next.as_ref(), &v.passed, v.passed_total, "");
    lines.push("not preparing at repository targets:".into());
    if let Some(alt) = v.without_repository_targets {
        if alt.excluded > 0 {
            lines.push(format!(
                "  {} ahead never offered at repository targets",
                alt.excluded
            ));
        }
        scenario(
            &mut lines,
            alt.next.as_ref(),
            &alt.passed,
            alt.passed_total,
            "  ",
        );
    } else {
        lines.push("  not reported by this hub".into());
    }
    lines.join("\n")
}

pub(super) fn host_token(mut line: String, adopted: &[String], token: &str) -> String {
    if !adopted.is_empty() {
        line += &format!("\nadopted: {}", join(adopted));
    }
    format!(
        "{line}\nbearer token, shown only once — put this line in the host's .env:\nBZ_HOST_TOKEN={token}"
    )
}

pub(super) fn runner_token(line: String, selector: &str, token: &str) -> String {
    format!(
        "{line}\nbearer token, shown only once — on the runner's host, pipe it on stdin to `winter runner token set --runner {selector}`:\n{token}"
    )
}

#[cfg(test)]
mod parity_tests {
    use super::*;
    use fleet_cli_domain::status::{Cost, Status};
    use serde_json::json;

    fn row(
        id: &str,
        connection: &str,
        online: bool,
        extra: serde_json::Value,
    ) -> RunnerRegistryView {
        let mut v = json!({
            "added_at": "2026-01-01T00:00:00Z", "capabilities": [], "connection": connection,
            "declining": [], "gates": [], "hub_paused": false, "locally_paused": false,
            "online": online, "projects": [], "retired": false, "runner_id": id,
            "runner_name": "builder", "subscription_unrostered": false, "subscriptions": [],
            "unenforceable_gates": [], "workspace_id": "ws",
        });
        v.as_object_mut()
            .unwrap()
            .extend(extra.as_object().unwrap().clone());
        serde_json::from_value(v).unwrap()
    }

    #[test]
    fn status_and_runner_list_mark_a_runner_row_alike() {
        let rows = vec![
            row(
                "rn_floor",
                "registered",
                true,
                json!({"declining": [{"lever_kind": "floor", "detail": "",
                    "subscription": "", "until": "2026-01-01T09:30:00Z"}]}),
            ),
            row(
                "rn_brake",
                "registered",
                true,
                json!({"hub_paused": true, "locally_paused": true,
                    "locally_paused_reason": "", "retired": true}),
            ),
            row(
                "rn_new",
                "never_connected",
                false,
                json!({"workspace_id": null}),
            ),
        ];
        let listed = list(&rows, "runner", "runners", |r| &r.runner_name, runner_line);
        let status = crate::view::lines(Status {
            chunks: vec![],
            runners: rows.into_iter().map(crate::status::runner).collect(),
            questions: vec![],
            spend: Cost::new(0.0, None, false),
        });
        let shown = status
            .lines()
            .skip_while(|l| !l.starts_with("runners"))
            .skip(1)
            .take_while(|l| !l.is_empty())
            .map(|l| l.strip_prefix("  ").unwrap())
            .collect::<Vec<_>>();
        assert_eq!(shown.len(), 3);
        assert_eq!(listed.lines().collect::<Vec<_>>(), shown);
    }
}
