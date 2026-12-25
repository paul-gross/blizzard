use crate::api::models::*;
use crate::api::ports::Queue as Port;
use crate::listing::{Cursor, list as listing, show};
use crate::view;
use fleet_cli_core::{Answer, Failure, Input, Request, output, segment};
use fleet_cli_domain::status::Cost;
use serde_json::{Value, json};

fn string(v: &Option<String>) -> Option<&str> {
    v.as_deref().filter(|s| !s.is_empty())
}
fn text(v: &str) -> &str {
    if v.is_empty() { "-" } else { v }
}
fn prefer<'a>(first: &'a Option<String>, second: &'a Option<String>) -> &'a str {
    string(first).or_else(|| string(second)).unwrap_or("-")
}
struct Entry {
    chunk_id: String,
    position: i64,
    graph_id: String,
    urgency: Option<UrgencyRef>,
    blocked: Option<BlockedView>,
}

impl From<QueuePeekEntry> for Entry {
    fn from(v: QueuePeekEntry) -> Self {
        Self {
            chunk_id: v.chunk_id,
            position: v.position,
            graph_id: v.graph_id,
            urgency: v.urgency,
            blocked: v.blocked,
        }
    }
}
impl From<BacklogPeekEntry> for Entry {
    fn from(v: BacklogPeekEntry) -> Self {
        Self {
            chunk_id: v.chunk_id,
            position: v.position,
            graph_id: v.graph_id,
            urgency: v.urgency,
            blocked: v.blocked,
        }
    }
}

struct Rows<T> {
    value: Vec<T>,
    raw: Value,
}

fn order(req: Request<'_>, queue: bool) -> Result<Rows<Entry>, Failure> {
    if queue {
        let Answer { value, raw, .. } = req.decode::<QueuePeekResponse>()?;
        Ok(Rows {
            value: value.entries.into_iter().map(Entry::from).collect(),
            raw,
        })
    } else {
        let Answer { value, raw, .. } = req.decode::<BacklogPeekResponse>()?;
        Ok(Rows {
            value: value.entries.into_iter().map(Entry::from).collect(),
            raw,
        })
    }
}

fn order_pages(c: &Port, path: &str, project: Option<&str>) -> Result<Rows<Entry>, Failure> {
    if path == "/api/queue" {
        pages(
            c,
            path,
            project,
            &[],
            None,
            "entries",
            |p: QueuePageView| {
                (
                    p.entries.into_iter().map(Entry::from).collect(),
                    p.next_cursor,
                )
            },
        )
    } else {
        pages(
            c,
            path,
            project,
            &[],
            None,
            "entries",
            |p: BacklogPageView| {
                (
                    p.entries.into_iter().map(Entry::from).collect(),
                    p.next_cursor,
                )
            },
        )
    }
}

/// What `chunk list` says on stderr when the hub left older finished chunks out.
const LEFT_OUT: &str = "note: older finished chunks are left out; pass --all to list every chunk";

/// Rows asked of one page of an unbounded walk. A chunk row is derived from its facts on every read, so its pages
/// stay small enough for the hub to answer well within the request limit.
fn page_size(path: &str) -> usize {
    if path == "/api/chunks" {
        crate::listing::CHUNK_PAGE
    } else {
        1000
    }
}

fn pages<P: serde::de::DeserializeOwned, T, K>(
    c: &Port,
    path: &str,
    project: Option<&str>,
    extra: &[(&str, &str)],
    record_limit: Option<usize>,
    field: &str,
    split: impl Fn(P) -> (Vec<T>, Option<K>),
) -> Result<Rows<T>, Failure>
where
    K: std::fmt::Display + Ord + Clone + serde::Serialize,
{
    let param = if record_limit.is_some() {
        "before"
    } else {
        "cursor"
    };
    let mut entries = Vec::new();
    let mut raw_rows = Vec::new();
    let mut cursor = Cursor::new();
    loop {
        let count = record_limit.map_or(page_size(path), |limit| (limit - entries.len()).min(200));
        let mut req = c.request("GET", path);
        if let Some(project) = project {
            req = req.query("project", project);
        }
        for &(key, value) in extra {
            req = req.query(key, value);
        }
        req = req.query("limit", count);
        if let Some(key) = cursor.current() {
            req = req.query(param, key);
        }
        let Answer { value, mut raw, .. } = req.decode::<P>()?;
        let (mut rows, next) = split(value);
        let bad = || c.unreadable("GET", path);
        // Preserve additional fields and key order in the combined JSON output.
        let page_rows = raw
            .get_mut(field)
            .and_then(Value::as_array_mut)
            .ok_or_else(bad)?;
        if record_limit.is_some() {
            rows.truncate(count);
            page_rows.truncate(count);
        }
        entries.append(&mut rows);
        raw_rows.append(page_rows);
        if !cursor.advance(next, bad)? || record_limit == Some(entries.len()) {
            break;
        }
    }
    let raw = match field {
        "facts" => json!({"facts":raw_rows,"next_before":cursor.current()}),
        "chunks" => Value::Array(raw_rows),
        _ => json!({"entries":raw_rows}),
    };
    Ok(Rows {
        value: entries,
        raw,
    })
}

use fleet_cli_domain::placement::{self, Location, Move, Ordering, Placement};
struct Board<'a> {
    port: &'a Port,
    path: &'a str,
}
impl Ordering for Board<'_> {
    type Error = Failure;
    type Receipt = Rows<Entry>;
    fn ordered_ids(&self) -> Result<Vec<String>, Failure> {
        Ok(order_pages(self.port, self.path, None)?
            .value
            .into_iter()
            .map(|row| row.chunk_id)
            .collect())
    }
    fn position(&self, id: &str, after: Option<&str>) -> Result<Self::Receipt, Failure> {
        order(
            self.port
                .request("POST", format!("{}/position", self.path))
                .json(json!({"chunk_id":id,"after_chunk_id":after})),
            self.path == "/api/queue",
        )
    }
    fn place(&self, id: &str, placement: Placement<'_>) -> Result<Self::Receipt, Failure> {
        let placement = match placement {
            Placement::Front => json!({"kind":"front"}),
            Placement::After(anchor) => json!({"kind":"after","anchor_chunk_id":anchor}),
            Placement::Before(anchor) => json!({"kind":"before","anchor_chunk_id":anchor}),
            Placement::Between(after, before) => {
                json!({"kind":"between","after_chunk_id":after,"before_chunk_id":before})
            }
            Placement::Gap { after, before } => {
                json!({"kind":"gap","after_chunk_id":after,"before_chunk_id":before})
            }
        };
        let endpoint = format!("{}/placement", self.path);
        order(
            self.port
                .request("POST", &endpoint)
                .json(json!({"chunk_id":id,"placement":placement})),
            self.path == "/api/queue",
        )
        .map_err(|mut error| {
            if let Failure::Refusal(p) = &mut error {
                let op = format!("POST {}", endpoint.trim_start_matches("/api"));
                let headline = p.words.take().unwrap_or_else(|| {
                    if p.kind == "flag-off" {
                        "not available yet: its flag is off".to_owned()
                    } else {
                        format!("{op}: HTTP {}", p.status)
                    }
                });
                p.words = Some(format!(
                    "{headline} ({op}: the placement options need a hub that serves it)"
                ));
            }
            error
        })
    }
}

fn move_chunk(i: &Input, c: &Port, path: &str) -> Result<String, Failure> {
    let id = i.arg("chunk_id").unwrap_or_default();
    let mut forms = ["front", "after", "before", "gap", "between", "position"]
        .into_iter()
        .filter(|key| {
            if *key == "front" {
                i.has(key)
            } else {
                i.arg(key).is_some()
            }
        });
    let usage = || {
        Failure::usage(
            "name exactly one of --front, --after, --before, --between, --gap or POSITION",
        )
    };
    let kind = forms.next().ok_or_else(usage)?;
    if forms.next().is_some() {
        return Err(usage());
    }
    let target = if kind == "position" {
        let position = i
            .arg("position")
            .and_then(|s| s.parse::<i64>().ok())
            .ok_or_else(|| Failure::usage("POSITION must be an integer"))?;
        eprintln!(
            "warning: numeric POSITION is deprecated — use --front, --after, --before, --between or --gap"
        );
        Move::Position(position)
    } else {
        Move::Relative(match kind {
            "front" => Placement::Front,
            "after" => Placement::After(i.arg(kind).ok_or_else(usage)?),
            "before" => Placement::Before(i.arg(kind).ok_or_else(usage)?),
            _ => match *i.many(kind).as_slice() {
                [a, b] if kind == "gap" => Placement::Gap {
                    after: (a != "-").then_some(a),
                    before: (b != "-").then_some(b),
                },
                [a, b] => Placement::Between(a, b),
                _ => return Err(usage()),
            },
        })
    };
    let order = placement::move_chunk(&Board { port: c, path }, id, target)?;
    let endpoint = format!(
        "{path}/{}",
        if kind == "position" {
            "position"
        } else {
            "placement"
        }
    );
    let location = Location::find(
        id,
        order
            .value
            .iter()
            .map(|v| (v.chunk_id.as_str(), v.position)),
    )
    .ok_or_else(|| c.unreadable("POST", &endpoint))?;
    if i.has("json") {
        return Ok(output(&order.raw));
    }
    let mut line = format!("moved {id} to position {}", location.position);
    if kind != "position" {
        let left = location
            .previous
            .map_or_else(|| "at the front".into(), |v| format!("after {}", text(v)));
        let right = location
            .next
            .map_or_else(|| "at the end".into(), |v| format!("before {}", text(v)));
        line += &format!(" ({left}, {right})");
    }
    Ok(line)
}

fn blocked_id(v: &Option<BlockedView>) -> Option<&str> {
    v.as_ref()
        .map(|b| b.prerequisite_chunk_id.as_str())
        .filter(|s| !s.is_empty())
}
fn blocking(v: &Option<BlockedView>) -> String {
    blocked_id(v)
        .map(|id| format!("  [blocked on {id}]"))
        .unwrap_or_default()
}
fn entry(v: &Entry) -> String {
    format!(
        "{}  {}  urgency={}  graph={}{}",
        v.position,
        text(&v.chunk_id),
        v.urgency.as_ref().map_or("-", |u| text(&u.slug)),
        text(&v.graph_id),
        blocking(&v.blocked)
    )
}
fn cost(v: &ChunkUsageTotalView) -> String {
    view::cost(Cost::new(v.cost_usd, v.estimated_cost_usd, v.cost_partial))
}
/// `landed <n> of <total>` while some but not all of the chunk's repos have landed; a chunk that ended — done or
/// stopped — reads `, ended` after it, as no repo is left to land.
fn partly_landed(landed: i64, total: i64, terminal: bool) -> Option<String> {
    let ended = if terminal { ", ended" } else { "" };
    (0 < landed && landed < total).then(|| format!("landed {landed} of {total}{ended}"))
}
fn chunk(v: &ChunkSummary) -> String {
    format!(
        "{}  {:<16} {:<12} @ {}  {:>10}{}{}",
        text(&v.chunk_id),
        text(&v.status),
        v.urgency.as_ref().map_or("-", |u| text(&u.slug)),
        prefer(&v.current_node_name, &v.current_node_id),
        cost(&v.cost),
        blocking(&v.blocked),
        partly_landed(v.landed_count, v.landing_total, v.terminal)
            .map(|s| format!("  [{s}]"))
            .unwrap_or_default()
    )
}
fn pointer(v: &WorkRefView) -> String {
    string(&v.label)
        .map(str::to_owned)
        .unwrap_or_else(|| format!("{}#{}", text(&v.source), text(&v.r#ref)))
}
fn work_item(v: &WorkItemEntry) -> String {
    let label = string(&v.label).map(str::to_owned).unwrap_or_else(|| {
        format!(
            "{}#{}",
            string(&v.slug).unwrap_or_else(|| text(&v.source)),
            text(&v.r#ref)
        )
    });
    if let Some(reason) = string(&v.error) {
        format!("{label}: error — {reason}")
    } else {
        format!("{label}: {}", string(&v.title).unwrap_or("(no title)"))
    }
}
fn branch(slug: &Option<String>, resource: &str, name: &str) -> String {
    format!(
        "{}@{}",
        string(slug).unwrap_or_else(|| text(resource)),
        text(name)
    )
}
fn place(state: &str, position: i64, next: &Option<String>) -> String {
    let mut line = format!("{}  position {position}", text(state));
    if let Some(at) = string(next) {
        line += &format!("  next poll {at}");
    }
    line
}
fn fact(v: &FlowFactView) -> String {
    let id = v.id;
    let mut line = format!(
        "{id}  {}  {}  {}",
        text(&v.at),
        text(&v.kind),
        text(&v.chunk_id)
    );
    for (key, value) in [("outcome", &v.outcome), ("revision", &v.revision)] {
        if let Some(s) = string(value) {
            line += &format!("  {key}={s}");
        }
    }
    line
}
fn flow(v: &FlowView) -> String {
    let mut lines = vec![format!(
        "{}  {}  turn={}",
        text(&v.flow_id),
        branch(&v.repository_slug, &v.resource, &v.branch),
        v.turn.as_ref().map_or("-", |t| text(&t.chunk_id))
    )];
    for row in &v.line {
        lines.push(format!(
            "  {}  {}",
            text(&row.chunk_id),
            place(&row.state, row.position, &row.next_poll_at)
        ));
    }
    for (label, key) in [
        ("last verdict", &v.last_verdict),
        ("last landing", &v.last_landing),
    ] {
        if let Some(record) = key {
            lines.push(format!("  {label}: {}", fact(record)));
        }
    }
    lines.join("\n")
}
fn preferences(v: &[String]) -> String {
    if v.is_empty() {
        "-".into()
    } else {
        v.iter().map(|s| text(s)).collect::<Vec<_>>().join(", ")
    }
}
fn detail(v: &ChunkDetail) -> String {
    let status = text(&v.status);
    let mut lines = vec![format!(
        "{}  status={status}  urgency={}  graph={}",
        text(&v.chunk_id),
        v.urgency.as_ref().map_or("-", |u| text(&u.slug)),
        string(&v.graph_name).unwrap_or_else(|| text(&v.graph_id))
    )];
    if v.landed_count > 0 {
        let repos = v
            .landed_repos
            .iter()
            .map(|r| text(&r.repo))
            .collect::<Vec<_>>()
            .join(", ");
        let mut line = format!("  landed {} of {}", v.landed_count, v.landing_total);
        if !repos.is_empty() {
            line += &format!(": {repos}");
        }
        lines.push(line);
    }
    for row in &v.flow_places {
        lines.push(format!(
            "  on {} ({}): {}",
            branch(&row.repository_slug, &row.resource, &row.branch),
            text(&row.flow_id),
            place(&row.state, row.position, &row.next_poll_at)
        ));
    }
    lines.push(format!(
        "  node: {}",
        prefer(&v.current_node_name, &v.current_node_id)
    ));
    lines.push(format!(
        "  default model: {}   default effort: {}",
        preferences(&v.default_model),
        string(&v.default_effort).unwrap_or("-")
    ));
    lines.push(format!(
        "  default harnesses: {}",
        preferences(&v.default_harnesses)
    ));
    lines.push(format!("  environments wanted: {}", v.environments_wanted));
    let refs = &v.work_refs;
    if !refs.is_empty() {
        lines.push(format!(
            "  pointers: {}",
            refs.iter().map(pointer).collect::<Vec<_>>().join(", ")
        ));
    }

    if !matches!(status, "done" | "stopped")
        && let Some(route) = &v.route
        && !route.runner_id.is_empty()
    {
        lines.push(format!(
            "  runner: {}  environments: {}",
            route.runner_id,
            route.environment_ids.len()
        ));
    }
    for target in &v.repository_targets {
        let origin = if target.inherited {
            "inherited"
        } else {
            "override"
        };
        let held = string(&target.captured_at)
            .map(|s| format!("captured {s}"))
            .unwrap_or_else(|| "preview".into());
        lines.push(format!(
            "  repository {}: {} ({origin}, {held})",
            text(&target.repository_slug),
            text(&target.base_branch)
        ));
    }
    if let Some(id) = blocked_id(&v.blocked) {
        lines.push(format!("  blocked: waiting on {id}"));
    }
    for (key, neighbors) in [
        ("prerequisites", &v.neighborhood.prerequisites),
        ("dependents", &v.neighborhood.dependents),
    ] {
        if !neighbors.is_empty() {
            let labels = neighbors
                .iter()
                .map(|n| {
                    format!(
                        "{} ({})",
                        text(&n.chunk_id),
                        if n.satisfied {
                            "satisfied"
                        } else {
                            "unsatisfied"
                        }
                    )
                })
                .collect::<Vec<_>>();
            lines.push(format!("  {key}: {}", labels.join(", ")));
        }
    }
    let history = &v.history;
    if !history.is_empty() {
        lines.push("  history:".into());
    }
    for t in history {
        let reason = string(&t.reason)
            .map(|s| format!(" — {s}"))
            .unwrap_or_default();
        lines.push(format!(
            "    {} -> {}{reason}",
            prefer(&t.from_node_name, &t.from_node_id),
            string(&t.to_node_name).unwrap_or_else(|| text(&t.to_node_id))
        ));
    }
    lines.push(format!("  cost: {}", cost(&v.cost)));
    if let Some(escalation) = &v.escalation {
        lines.push(format!(
            "  escalated: {}",
            string(&escalation.cause).unwrap_or("unknown cause")
        ));
        if let Some(detail) = string(&escalation.detail) {
            lines.push(format!("    detail: {detail}"));
        }
        if let Some(cmd) = [
            &escalation.wrapped_takeover_command,
            &escalation.takeover_command,
        ]
        .into_iter()
        .find(|s| !s.is_empty())
        {
            lines.push(format!("    takeover: {cmd}"));
        }
    }
    lines.join("\n")
}

impl<T> Rows<T> {
    fn show(&self, i: &Input, render: impl FnOnce(&[T]) -> String) -> String {
        if i.has("json") {
            output(&self.raw)
        } else {
            render(&self.value)
        }
    }
}
pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    let command = i.command();
    let queue = command.starts_with("queue ");
    let name = if queue { "queue" } else { "backlog" };
    let path = format!("/api/{name}");
    Ok(match command {
        "queue move" | "backlog move" => return move_chunk(i, c, &path),
        "queue get" | "backlog get" => order_pages(c, &path, i.arg("project"))?
            .show(i, |rows| listing(rows, &format!("{name} is empty"), entry)),
        "queue set" | "backlog set" => {
            let req = c
                .request("PUT", path)
                .json(json!({"chunk_ids":i.many("chunk_ids")}));
            order(req, queue)?.show(i, |rows| {
                format!(
                    "{name} order set ({} {} chunk(s))",
                    rows.len(),
                    if queue { "ready" } else { "not-ready" }
                )
            })
        }
        "chunk list" => {
            let all = i.has("all");
            // A page naming no policy applied no window: nothing was left out.
            let windowed = std::cell::Cell::new(false);
            let listed = pages(
                c,
                "/api/chunks",
                i.arg("project"),
                if all {
                    &[]
                } else {
                    &[("board_window", "true")]
                },
                None,
                "chunks",
                |p: ChunksPageView| {
                    windowed.set(windowed.get() || p.board_done_policy.is_some());
                    (p.chunks, p.next_cursor)
                },
            )?
            .show(i, |rows| listing(rows, "no chunks", chunk));
            if !windowed.get() || i.has("json") {
                return Ok(listed);
            }
            // The notice follows the list, so the list is written here rather than by the caller.
            use std::io::Write;
            let mut out = std::io::stdout().lock();
            writeln!(out, "{listed}")
                .and_then(|_| out.flush())
                .map_err(|_| Failure::exit(1))?;
            eprintln!("{LEFT_OUT}");
            String::new()
        }
        "chunk get" | "chunk work-items" | "chunk pm" => {
            if command == "chunk pm" {
                eprintln!(
                    "warning: `winter hub chunk pm` is deprecated — use `winter hub chunk work-items`"
                );
            }
            let id = segment(i.arg("chunk_id").unwrap_or_default())?;
            if command == "chunk get" {
                show(
                    i,
                    c.request("GET", format!("/api/chunks/{id}"))
                        .decode::<ChunkDetail>()?,
                    detail,
                )
            } else {
                show(
                    i,
                    c.request("GET", format!("/api/chunks/{id}/work-items"))
                        .decode::<WorkItemsView>()?,
                    |v| listing(&v.items, "no work items", work_item),
                )
            }
        }
        "flow list" => {
            let mut req = c.request("GET", "/api/flows");
            if !i.has("all") {
                req = req.query("active", true);
            }
            show(i, req.decode::<FlowListView>()?, |v| {
                listing(&v.flows, "no flows", flow)
            })
        }
        "flow get" => {
            let id = segment(i.arg("flow_id").unwrap_or_default())?;
            if i.has("record") {
                let limit = i
                    .arg("limit")
                    .unwrap_or("50")
                    .parse::<usize>()
                    .ok()
                    .filter(|&n| n > 0)
                    .ok_or_else(|| Failure::usage("--limit must be at least 1"))?;
                pages(
                    c,
                    &format!("/api/flows/{id}/record"),
                    None,
                    &[],
                    Some(limit),
                    "facts",
                    |p: FlowRecordPage| (p.facts, p.next_before),
                )?
                .show(i, |rows| listing(rows, "no record", fact))
            } else {
                show(
                    i,
                    c.request("GET", format!("/api/flows/{id}"))
                        .decode::<FlowView>()?,
                    flow,
                )
            }
        }
        _ => return Err(Failure::usage("unknown queue command")),
    })
}

#[cfg(test)]
mod landing_tests {
    use super::*;
    use serde_json::{Map, Value, json};

    const SPEC: &str = include_str!("../../../openapi/hub.openapi.json");

    /// A zero value for `schema`: every required property filled, recursively.
    fn zero(doc: &Value, schema: &Value) -> Value {
        if let Some(target) = schema["$ref"].as_str() {
            let name = target.rsplit('/').next().unwrap();
            return zero(doc, &doc["components"]["schemas"][name]);
        }
        if schema.get("anyOf").is_some() {
            return Value::Null;
        }
        if let Some(values) = schema["enum"].as_array() {
            return values[0].clone();
        }
        match schema["type"].as_str() {
            Some("object") => {
                let mut object = Map::new();
                for key in schema["required"].as_array().into_iter().flatten() {
                    let key = key.as_str().unwrap();
                    object.insert(key.into(), zero(doc, &schema["properties"][key]));
                }
                Value::Object(object)
            }
            Some("array") => json!([]),
            Some("string") => json!(""),
            Some("integer") | Some("number") => json!(0),
            Some("boolean") => json!(false),
            _ => Value::Null,
        }
    }

    fn sample<T: serde::de::DeserializeOwned>(name: &str, fields: Value) -> T {
        let doc: Value = serde_json::from_str(SPEC).unwrap();
        let mut value = zero(&doc, &doc["components"]["schemas"][name]);
        value
            .as_object_mut()
            .unwrap()
            .extend(fields.as_object().unwrap().clone());
        serde_json::from_value(value).unwrap()
    }

    fn landed(repos: &[&str]) -> Value {
        json!(
            repos
                .iter()
                .map(|r| json!({"repo": r, "commit_hash": "abc", "url": null}))
                .collect::<Vec<_>>()
        )
    }

    #[test]
    fn chunk_list_marks_a_partly_landed_chunk_with_its_count() {
        let row: ChunkSummary = sample(
            "ChunkSummary",
            json!({"chunk_id": "ch_1", "status": "delivering", "landed": true,
                "landed_count": 2, "landing_total": 3}),
        );
        assert!(
            chunk(&row).ends_with("  [landed 2 of 3]"),
            "{}",
            chunk(&row)
        );
    }

    #[test]
    fn chunk_list_marks_a_chunk_that_ended_partly_landed_as_ended() {
        let row: ChunkSummary = sample(
            "ChunkSummary",
            json!({"chunk_id": "ch_1", "status": "stopped", "terminal": true, "landed": true,
                "landed_count": 1, "landing_total": 2}),
        );
        assert!(
            chunk(&row).ends_with("  [landed 1 of 2, ended]"),
            "{}",
            chunk(&row)
        );
    }

    #[test]
    fn chunk_list_leaves_unmarked_a_chunk_with_none_or_all_landed() {
        for (count, total) in [(0, 3), (3, 3), (0, 0)] {
            let row: ChunkSummary = sample(
                "ChunkSummary",
                json!({"chunk_id": "ch_1", "landed_count": count, "landing_total": total}),
            );
            assert!(!chunk(&row).contains("landed"), "{}", chunk(&row));
        }
    }

    #[test]
    fn chunk_get_names_the_landed_repos_under_the_count() {
        let row: ChunkDetail = sample(
            "ChunkDetail",
            json!({"chunk_id": "ch_1", "status": "delivering", "landed": true,
                "landed_count": 2, "landing_total": 3, "landed_repos": landed(&["o/a", "o/b"])}),
        );
        let lines = detail(&row);
        assert_eq!(lines.lines().nth(1), Some("  landed 2 of 3: o/a, o/b"));
    }

    #[test]
    fn chunk_get_shows_no_landing_line_before_any_repo_lands() {
        let row: ChunkDetail = sample(
            "ChunkDetail",
            json!({"chunk_id": "ch_1", "landed_count": 0, "landing_total": 3}),
        );
        assert!(!detail(&row).contains("landed"));
    }
}
