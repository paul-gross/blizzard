use fleet_cli_domain::status::{Availability, Connection, Cost, Runner, Status};
use serde_json::{Value, json};

#[derive(Default)]
pub(crate) struct RawStatus {
    pub chunks: Vec<Value>,
    pub runners: Value,
    pub questions: Value,
    pub spend: Value,
}

pub(crate) fn json(raw: RawStatus) -> String {
    fleet_cli_core::output(&json!({
        "chunks": raw.chunks,
        "runners": raw.runners,
        "questions": raw.questions,
        "spend": raw.spend,
    }))
}

pub(crate) fn cost(cost: Cost) -> String {
    format!(
        "{}${:.2}{}",
        if cost.estimated { "~" } else { "" },
        cost.total,
        if cost.partial { "+" } else { "" }
    )
}

fn label(s: Option<&str>) -> &str {
    s.filter(|s| !s.is_empty()).unwrap_or("-")
}

pub(crate) fn connection(c: Connection) -> &'static str {
    match c {
        Connection::NeverConnected => "never-connected",
        Connection::Online => "online",
        Connection::Offline => "offline",
    }
}

/// One runner row as both `status` and `runner list` show it; `width` is the name column's.
pub(crate) fn runner_line(r: Runner, width: usize) -> String {
    let mut line = format!(
        "{}  {:<width$} {:<15} ws={}",
        r.id,
        label(Some(&r.name)),
        connection(r.connection),
        label(r.workspace.as_deref())
    );
    match r.availability {
        Availability::Unmarked => {}
        Availability::Paused { hub, local, reason } => {
            let mut brakes = Vec::new();
            if hub {
                brakes.push("hub".to_owned())
            }
            if local {
                brakes.push(reason.map_or("local".into(), |s| format!("local — {s}")))
            }
            line += &format!(" [paused: {}]", brakes.join("+"))
        }
        Availability::Declining(d) => {
            let floor = d.is_floor();
            let sub = d
                .subscription
                .as_ref()
                .filter(|s| floor && !s.is_empty())
                .map(|s| format!("{s} "))
                .unwrap_or_default();
            let clock = d
                .until
                .as_ref()
                .and_then(|v| v.get(11..16))
                .map(|s| format!(", {} {s}Z", if floor { "resets" } else { "until" }))
                .unwrap_or_default();
            line += &format!(" [declining: {} — {sub}{}{clock}]", d.kind, d.detail)
        }
    }
    if let Some(retirement) = r.retirement {
        line += &format!(
            " [retired {} by {}]",
            label(retirement.at.as_deref()),
            label(retirement.by.as_deref())
        )
    }
    line
}

pub(crate) fn lines(status: Status) -> String {
    let mut result = vec![format!("chunks ({}):", status.chunks.len())];
    for c in status.chunks {
        let marker = c
            .blocked_on
            .map(|id| format!("  [blocked on {id}]"))
            .unwrap_or_default();
        result.push(format!(
            "  {}  {:<16} @ {}  {:>10}{marker}",
            c.id,
            c.status,
            label(c.node.as_deref()),
            cost(c.cost)
        ))
    }
    result.push(format!("\nrunners ({}):", status.runners.len()));
    result.extend(
        status
            .runners
            .into_iter()
            .map(|r| format!("  {}", runner_line(r, 16))),
    );
    result.push(format!("\nopen questions ({}):", status.questions.len()));
    for q in status.questions {
        let offered = if q.options.is_empty() {
            String::new()
        } else {
            format!("  [{}]", q.options.join("|"))
        };
        result.push(format!(
            "  {}  (chunk {}): {}{offered}",
            q.id, q.chunk_id, q.text
        ))
    }
    result.push(format!("\nfleet spend (all time): {}", cost(status.spend)));
    result.join("\n")
}

#[test]
fn zero_estimate_is_still_an_estimate() {
    assert_eq!(cost(Cost::new(4.0, Some(0.0), true)), "~$4.00+")
}

#[test]
fn machine_output_retains_unknown_fields_and_row_order() {
    let output = json(RawStatus {
        chunks: vec![json!({"id":"z","future":[1,2]}), json!({"id":"a"})],
        runners: json!({"runners":[],"future":true}),
        questions: json!([{"future":null}]),
        spend: json!({"future":{"total":1}}),
    });
    assert_eq!(
        serde_json::from_str::<Value>(&output).unwrap(),
        json!({
            "chunks":[{"id":"z","future":[1,2]},{"id":"a"}],
            "runners":{"runners":[],"future":true},
            "questions":[{"future":null}],
            "spend":{"future":{"total":1}},
        })
    );
}
