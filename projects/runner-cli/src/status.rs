use crate::api::models::*;
use crate::api::ports::Status as Port;
use crate::operator::refused;
use fleet_cli_core::clock::Clock;
use fleet_cli_core::{Answer, Failure, Input, segment};
use fleet_cli_domain::RunnerId;
use serde_json::{Value, json};
use std::time::Duration;

pub(crate) fn run(i: &Input, c: &Port, clock: &dyn Clock) -> Result<String, Failure> {
    match i.command() {
        "tick" => tick(i, c),
        "selftest" => selftest(i, c, clock),
        "status" => match collect(i, c) {
            Ok(v) if i.has("json") => Ok(fleet_cli_core::output(&v.json())),
            Ok(v) => Ok(render(&v)),
            Err(e) if i.has("json") => {
                let code = e.code();
                println!(
                    "{}",
                    fleet_cli_core::output(
                        &json!({"error":{"message":e.message().replace("\ntip: ", " — ")}})
                    )
                );
                Err(Failure::exit(code))
            }
            Err(e) => Err(e),
        },
        _ => unreachable!(),
    }
}
fn tick(i: &Input, c: &Port) -> Result<String, Failure> {
    if i.has("host") && i.arg("runner").is_some() {
        return Err(Failure::usage(
            "--host and --runner are mutually exclusive: --host steps the host, not a runner",
        ));
    }
    crate::operator::probe(c)?;
    let path = if i.has("host") {
        "/api/host/ticks".to_owned()
    } else {
        format!(
            "/runners/{}/api/ticks",
            segment(crate::runner_id(i, c)?.as_str())?
        )
    };
    let v = c
        .request("POST", path)
        .decode::<TickPassResponse>()
        .map_err(|e| match e {
            Failure::Refusal(p) if p.kind == "tick-in-progress" => Failure::local(
                "tick: a pass is already in progress on the host, so none was started",
            ),
            other => refused(c, other),
        })?
        .value;
    if v.outcome != "completed" {
        return Err(Failure::local(format!(
            "tick {}: {}",
            v.outcome,
            or(&v.error, "no reason reported")
        )));
    }
    Ok("tick complete".into())
}
fn selftest(i: &Input, c: &Port, clock: &dyn Clock) -> Result<String, Failure> {
    let harness = i.arg("coding_harness").unwrap();
    let path = format!(
        "/runners/{}/api/selftests",
        segment(crate::runner_id(i, c)?.as_str())?
    );
    let v = c
        .request("POST", &path)
        .json(json!({"harness":harness}))
        .decode::<SelfTestView>()
        .map_err(|e| match e {
            Failure::Refusal(p) if p.kind == "unknown-harness" => Failure::local(format!(
                "selftest: no coding harness '{harness}': {}",
                p.words.unwrap_or_default()
            )),
            other => refused(c, other),
        })?
        .value;
    let id = v.id.clone();
    let v = settle(c, &path, v, clock)?;
    for row in &v.checks {
        let mark = if row.passed { "PASS" } else { "FAIL" };
        println!("[{mark}] {}: {}", row.name, row.detail);
    }
    if v.status != "passed" {
        if let Some(msg) = v.error.as_deref().filter(|x| !x.is_empty()) {
            eprintln!("selftest error: {msg}")
        }
        eprintln!("selftest {id} FAILED for {harness}");
        return Err(Failure::exit(1));
    }
    Ok(format!("selftest {id} passed for {harness}"))
}

/// An optional section's refused read: its status, problem type and words.
struct Unavailable {
    status: u16,
    kind: Option<String>,
    message: Option<String>,
}
impl Unavailable {
    fn words(&self) -> String {
        let words = self
            .message
            .clone()
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| format!("HTTP {}", self.status));
        match &self.kind {
            Some(kind) => format!("{words} ({kind})"),
            None => words,
        }
    }
    fn json(&self) -> Value {
        json!({"state":"unavailable","status":self.status,"type":self.kind,"message":self.message})
    }
}
/// Poll a running selftest until it leaves `running`, giving up after 600 s.
fn settle(
    c: &Port,
    path: &str,
    mut v: SelfTestView,
    clock: &dyn Clock,
) -> Result<SelfTestView, Failure> {
    let id = v.id.clone();
    let deadline = clock.now() + Duration::from_secs(600);
    while v.status == "running" {
        clock.sleep(Duration::from_millis(200));
        if clock.now() >= deadline {
            return Err(Failure::local(format!(
                "selftest {id} did not finish within 600s — the runner may be wedged"
            )));
        }
        v = c
            .request("GET", format!("{path}/{}", segment(&id)?))
            .decode::<SelfTestView>()?
            .value;
    }
    Ok(v)
}

type Optional<T> = Result<Answer<T>, Unavailable>;
fn optional<T: serde::de::DeserializeOwned>(
    c: &Port,
    path: String,
) -> Result<Optional<T>, Failure> {
    match c.request("GET", path).decode::<T>() {
        Err(Failure::Refusal(p)) => Ok(Err(Unavailable {
            status: p.status,
            kind: p.raw["type"].as_str().map(str::to_owned),
            message: p.words,
        })),
        other => other.map(Ok),
    }
}
fn required_error(c: &Port, e: Failure) -> Failure {
    if let Failure::Refusal(p) = &e
        && p.kind == "flag-off"
        && let Some(words) = p.words.as_ref().filter(|w| !w.is_empty())
    {
        return Failure::local(words.clone());
    }
    refused(c, e)
}
struct Status {
    id: RunnerId,
    runner: Answer<RunnerStatusView>,
    leases: Answer<LeaseListResponse>,
    envs: Answer<HostEnvironmentListResponse>,
    asks: Answer<AskListResponse>,
    escalations: Answer<EscalationListResponse>,
    takeovers: Answer<OpenTakeoverListResponse>,
    subscriptions: Answer<HostSubscriptionListResponse>,
    health: Option<Answer<HarnessHealthListResponse>>,
    traces: Optional<RunnerTraceStatusResponse>,
    gates: Optional<OpenDecisionsResponse>,
}
fn required<T: serde::de::DeserializeOwned>(c: &Port, path: &str) -> Result<Answer<T>, Failure> {
    c.request("GET", path)
        .decode::<T>()
        .map_err(|e| required_error(c, e))
}
fn collect(i: &Input, c: &Port) -> Result<Status, Failure> {
    let id = crate::runner_id(i, c).map_err(|e| required_error(c, e))?;
    let base = format!("/runners/{}/api", segment(id.as_str())?);
    let runner = required(c, &format!("{base}/runner"))?;
    let leases = required(c, &format!("{base}/leases"))?;
    let envs = required(c, "/api/host/environments")?;
    let asks = c
        .request("GET", format!("{base}/asks"))
        .query("open", "true")
        .decode::<AskListResponse>()
        .map_err(|e| required_error(c, e))?;
    let escalations = required::<EscalationListResponse>(c, &format!("{base}/escalations"))?;
    let takeovers = required(c, &format!("{base}/takeovers"))?;
    let subscriptions = required(c, "/api/host/subscriptions")?;
    let health = if escalations
        .value
        .items
        .iter()
        .any(|e| e.cause.as_deref() == Some("no-acceptable-harness"))
    {
        Some(required(c, &format!("{base}/harness-health"))?)
    } else {
        None
    };
    let mut traces = optional(c, format!("{base}/traces/status"))?;
    if let Ok(answer) = &mut traces {
        crate::recovery::redact_endpoint(answer);
    }
    let gates = optional(c, format!("{base}/gate-decisions"))?;
    Ok(Status {
        id,
        runner,
        leases,
        envs,
        asks,
        escalations,
        takeovers,
        subscriptions,
        health,
        traces,
        gates,
    })
}

// Python emits the aggregate in model declaration order. Every status model
// field is required, so the generated schema retains that order even when
// the peer sorts its keys. Keep unrecognized wire fields after known fields.
fn order_fields(value: &mut Value, schema: &Value) {
    let schema = schema["anyOf"]
        .as_array()
        .and_then(|variants| variants.iter().find(|v| v["type"] != "null"))
        .unwrap_or(schema);
    let schema = schema["$ref"]
        .as_str()
        .and_then(|r| r.strip_prefix('#'))
        .and_then(|r| crate::api::contract().schema.pointer(r))
        .unwrap_or(schema);
    match value {
        Value::Array(items) => {
            for item in items {
                order_fields(item, schema.get("items").unwrap_or(schema));
            }
        }
        Value::Object(fields) => {
            let Some(keys) = schema["required"].as_array() else {
                return;
            };
            let mut original = std::mem::take(fields);
            for key in keys.iter().filter_map(Value::as_str) {
                if let Some(mut field) = original.shift_remove(key) {
                    order_fields(&mut field, &schema["properties"][key]);
                    fields.insert(key.into(), field);
                }
            }
            fields.extend(original);
        }
        _ => {}
    }
}

impl Status {
    // Keep the source indices for --json; filtering uses only decoded models.
    fn leases(&self) -> impl Iterator<Item = (usize, &LeaseView)> {
        self.leases
            .value
            .items
            .iter()
            .enumerate()
            .filter(|(_, l)| l.liveness != "ended")
    }
    fn held(&self) -> impl Iterator<Item = ((usize, usize), &HostEnvironmentView)> {
        self.envs
            .value
            .workspaces
            .iter()
            .enumerate()
            .flat_map(move |(w, ws)| {
                ws.items
                    .iter()
                    .enumerate()
                    .filter(move |(_, e)| {
                        e.held && e.runner_id.as_deref() == Some(self.id.as_str())
                    })
                    .map(move |(i, e)| ((w, i), e))
            })
    }
    fn subscriptions(&self) -> impl Iterator<Item = (usize, &HostSubscriptionView)> {
        self.subscriptions
            .value
            .items
            .iter()
            .enumerate()
            .filter(|(_, s)| s.spenders.iter().any(|id| id == self.id.as_str()))
    }
    fn json(&self) -> Value {
        fn optional_json<T>(answer: &Optional<T>, raw: impl FnOnce(&Value) -> &Value) -> Value {
            match answer {
                Ok(a) => json!({"state":"ok","answer":raw(&a.raw)}),
                Err(refused) => refused.json(),
            }
        }
        let health = match &self.health {
            Some(a) => json!({"state":"ok","answer":a.raw["items"]}),
            None => json!({"state":"not-requested"}),
        };
        let mut view = json!({
            "runner": self.runner.raw,
            "leases": self.leases().map(|(i,_)| &self.leases.raw["items"][i]).collect::<Vec<_>>(),
            "held_environments": self.held().map(|((w,i),_)| &self.envs.raw["workspaces"][w]["items"][i]).collect::<Vec<_>>(),
            "unmatched_bindings": self.runner.raw["unmatched_bindings"],
            "open_asks": self.asks.raw["items"],
            "escalations": self.escalations.raw["items"],
            "open_takeovers": self.takeovers.raw["items"],
            "subscriptions": self.subscriptions().map(|(i,_)| &self.subscriptions.raw["items"][i]).collect::<Vec<_>>(),
            "harness_health": health,
            "traces": optional_json(&self.traces, |v| v),
            "gate_decisions": optional_json(&self.gates, |v| &v["decisions"])
        });
        let schemas = &crate::api::contract().schema["components"]["schemas"];
        for (section, model) in [
            ("runner", "RunnerStatusView"),
            ("leases", "LeaseView"),
            ("held_environments", "HostEnvironmentView"),
            ("unmatched_bindings", "UnmatchedBindingView"),
            ("open_asks", "AskView"),
            ("escalations", "EscalationView"),
            ("open_takeovers", "OpenTakeoverView"),
            ("subscriptions", "HostSubscriptionView"),
        ] {
            order_fields(&mut view[section], &schemas[model]);
        }
        for (section, model) in [
            ("harness_health", "HarnessHealthView"),
            ("traces", "RunnerTraceStatusResponse"),
            ("gate_decisions", "DecisionView"),
        ] {
            if let Some(answer) = view[section].get_mut("answer") {
                order_fields(answer, &schemas[model]);
            }
        }
        view
    }
}
fn or<'a>(v: &'a Option<String>, other: &'a str) -> &'a str {
    v.as_deref().filter(|x| !x.is_empty()).unwrap_or(other)
}
fn identity(v: &IdentityVerdictView, out: &mut Vec<String>) {
    let state = v.state.as_str();
    match state{
        "matched"=>{},
        "unchecked"=>out.push("  identity: unchecked — waiting for the hub to answer which runner the token belongs to".into()),
        "mismatched"|"refused"|"not_held"|"tenant_differs"|"version_refused"=>{
            let label=if matches!(state,"not_held"|"tenant_differs"){"HALTED"}else{"REFUSING"};
            let reason=if state=="mismatched"{format!("token belongs to runner {}, not the configured {}",or(&v.token_runner_id,"None"),or(&v.store_runner_id,"None"))}else{or(&v.reason,state).to_owned()};
            let remedy=if matches!(state,"mismatched"|"refused"){format!(" — {}",v.reset_command)}else{String::new()};
            out.push(format!("  {label}: {reason}{remedy}"))
        }
        _=>out.push(format!("  identity: unknown identity state '{state}'"))
    }
}
fn throttle(t: &ThrottleStatusView, out: &mut Vec<String>) {
    let declining = t.declining.join(", ");
    out.push(format!(
        "  throttle: {} (declining: {})",
        t.state,
        if declining.is_empty() {
            "none"
        } else {
            &declining
        }
    ));
    let f = &t.floor;
    let detail = if let Some(h) = &f.hold {
        let mut line = format!(
            "{} ({}), until {}",
            h.kind,
            or(&h.window, or(&h.harness_id, "usage limit")),
            or(&h.grace_opens_at, &h.expected_reset)
        );
        if h.awaits_sample {
            line += &format!("; reset {}, awaiting sample", h.expected_reset)
        }
        line
    } else if let Some(clear) = &f.clear {
        format!("hand clear by {} at {}", clear.by, clear.cleared_at)
    } else {
        "open".into()
    };
    let admit = |admits: bool| if admits { "admit" } else { "hold" };
    out.push(format!(
        "    floor ({}): {} — {detail}",
        or(&f.subscription, "runner"),
        admit(f.admits)
    ));
    for v in &t.levers {
        out.push(format!(
            "    {} ({}): {} — {}; until {}",
            v.name,
            v.setting,
            admit(v.admits),
            v.reading,
            or(&v.until, "none")
        ))
    }
    out.push(format!(
        "    on_decline: {}; on_usage_limit: {}",
        t.on_decline, t.on_usage_limit
    ));
}
fn headline(r: &RunnerStatusView) -> Vec<String> {
    let tenant = r
        .tenant_id
        .as_deref()
        .map(|id| format!("  tenant={} ({id})", or(&r.tenant_name, id)))
        .unwrap_or_default();
    let mut out = vec![format!(
        "runner {} ({}){tenant}  workspace={}",
        or(&r.runner_name, "None"),
        or(&r.runner_id, "not registered"),
        r.workspace_id
    )];
    if let Some(v) = &r.identity {
        identity(v, &mut out)
    }
    let p = &r.pause;
    let brakes = [p.local.then_some("local"), p.hub.then_some("hub")]
        .into_iter()
        .flatten()
        .collect::<Vec<_>>()
        .join("+");
    let mut state = if p.effective {
        format!("  paused [{brakes}]")
    } else {
        "  running".into()
    };
    if let Some(reason) = p.local_reason.as_deref().filter(|x| !x.is_empty()) {
        state += &format!(" — {reason}")
    }
    out.push(state);
    if let Some(t) = &r.throttle {
        throttle(t, &mut out)
    }
    let cap = &r.capacities;
    out.push(format!("  capacity: {}/{} used", cap.used, cap.agents));
    for b in &cap.bindings {
        let suffix = if b.project_id.is_none() {
            " (unresolved)"
        } else {
            ""
        };
        out.push(format!(
            "    {}{suffix} -> {}: {} working",
            b.project, b.workspace_id, b.used
        ))
    }
    for conflict in &r.routing_conflicts {
        out.push(format!(
            "  NOT CLAIMING: {} all resolve to project {} — bind each project once",
            conflict.entries.join(", "),
            conflict.project_id
        ))
    }
    let hub = &r.hub;
    let reach = if hub.reachable {
        "reachable"
    } else {
        "unreachable"
    };
    out.push(format!(
        "  hub: {reach} (last contact {}), {} fact(s) buffered",
        or(&hub.last_contact_at, "never"),
        hub.buffer_depth
    ));
    out.push(format!("  last tick: {}", or(&r.last_tick_at, "never")));
    let gates = r
        .gates
        .iter()
        .map(|g| {
            let flag = r
                .unenforceable_gates
                .as_deref()
                .unwrap_or_default()
                .iter()
                .find(|f| &f.node == g);
            match flag {
                Some(f) => format!("{g} (not enforceable: {})", f.reason),
                None => g.clone(),
            }
        })
        .collect::<Vec<_>>()
        .join(", ");
    out.push(format!(
        "  gates: {}",
        if gates.is_empty() { "none" } else { &gates }
    ));
    if let Some(projects) = &r.served_projects {
        let (mut resolved, mut pending, mut missing) = (vec![], vec![], vec![]);
        for p in projects {
            if p.resolved {
                resolved.push(or(&p.slug, &p.entry))
            }
            if !p.answered {
                pending.push(json!(p.entry).to_string())
            } else if !p.resolved {
                missing.push(json!(p.entry).to_string())
            }
        }
        let mut parts = vec![];
        if !resolved.is_empty() {
            parts.push(resolved.join(", "))
        } else if pending.is_empty() {
            parts.push("nothing".into())
        }
        if !missing.is_empty() {
            parts.push(format!("unresolved: {}", missing.join(", ")))
        }
        if !pending.is_empty() {
            parts.push(format!("not yet answered: {}", pending.join(", ")))
        }
        out.push(format!("  serves: {}", parts.join("; ")));
    }
    out
}
fn section<'a, T>(out: &mut Vec<String>, label: &str, items: &'a [T]) -> &'a [T] {
    out.push(format!("\n{label} ({}):", items.len()));
    items
}
fn render(v: &Status) -> String {
    let mut out = headline(&v.runner.value);
    let leases = v.leases().map(|(_, l)| l).collect::<Vec<_>>();
    for l in section(&mut out, "leases", &leases) {
        out.push(format!(
            "  {}  {:<12} chunk={} node={}",
            l.lease_id, l.state, l.chunk_id, l.node_name
        ))
    }
    let held = v.held().map(|(_, e)| e).collect::<Vec<_>>();
    for e in section(&mut out, "held environments", &held) {
        out.push(format!(
            "  {}  chunk={}  held since {}",
            e.environment_id,
            or(&e.chunk_id, "None"),
            or(&e.held_since, "None")
        ))
    }
    if !v.runner.value.unmatched_bindings.is_empty() {
        for b in section(
            &mut out,
            "held bindings matching no workspace",
            &v.runner.value.unmatched_bindings,
        ) {
            out.push(format!(
                "  {}  chunk={}  workdir={}  held since {}",
                b.environment_id, b.chunk_id, b.workdir, b.held_since
            ))
        }
    }
    for a in section(&mut out, "open asks", &v.asks.value.items) {
        let choices = a.options.join("|");
        let opts = if choices.is_empty() {
            String::new()
        } else {
            format!("  [{choices}]")
        };
        out.push(format!(
            "  {}  (chunk {}): {}{opts}",
            a.question_id, a.chunk_id, a.question
        ))
    }
    match &v.gates {
        Ok(gates) => {
            for d in section(&mut out, "gate decisions", &gates.value.decisions) {
                out.push(format!(
                    "  chunk={}  node={}  parked at {}",
                    d.chunk_id, d.node_name, d.submitted_at
                ))
            }
        }
        Err(refused) => out.push(format!(
            "\ngate decisions: unavailable — {}",
            refused.words()
        )),
    }
    for e in section(&mut out, "escalations", &v.escalations.value.items) {
        let mut session = or(&e.session_name, "").to_owned();
        let config = [e.model.as_deref(), e.effort.as_deref()]
            .into_iter()
            .flatten()
            .filter(|x| !x.is_empty())
            .collect::<Vec<_>>()
            .join(", ");
        if !config.is_empty() {
            if !session.is_empty() {
                session.push(' ')
            }
            session += &format!("({config})")
        }
        if !session.is_empty() {
            session.insert_str(0, "  session=")
        }
        out.push(format!(
            "  chunk {}  node={}  since {}{session}",
            e.chunk_id, e.node_id, e.closed_at
        ));
        for (label, k) in [
            ("takeover", e.wrapped_takeover_command.as_deref()),
            ("resume", Some(e.resume_command.as_str())),
            ("cause", e.cause.as_deref()),
        ] {
            if let Some(text) = k.filter(|x| !x.is_empty()) {
                out.push(format!("    {label}: {text}"))
            }
        }
        if e.cause.as_deref() == Some("no-acceptable-harness")
            && let Some(health) = &v.health
        {
            for h in &health.value.items {
                out.push(format!(
                    "    harness {}: {}, cause={}",
                    h.harness_id,
                    if h.available {
                        "available"
                    } else {
                        "unavailable"
                    },
                    or(&h.cause, "none")
                ))
            }
        }
    }
    for t in section(&mut out, "open takeovers", &v.takeovers.value.items) {
        out.push(format!(
            "  chunk {}  takeover={}  held since {}",
            t.chunk_id, t.takeover_id, t.held_since
        ))
    }
    let subscriptions = v.subscriptions().map(|(_, s)| s).collect::<Vec<_>>();
    for sub in section(&mut out, "subscriptions", &subscriptions) {
        subscription(sub, &mut out)
    }
    match &v.traces {
        Ok(traces) => {
            if let Some(h) = &traces.value.harness_telemetry {
                out.push(String::new());
                crate::recovery::telemetry(h, &mut out);
            }
        }
        Err(refused) => out.push(format!(
            "\nharness telemetry: unavailable — {}",
            refused.words()
        )),
    }
    out.join("\n")
}
fn subscription(sub: &HostSubscriptionView, out: &mut Vec<String>) {
    let sample = match sub.sampled_at.as_deref() {
        None => "never sampled".to_owned(),
        Some(at) if sub.ok == Some(true) && sub.condition.is_none() => {
            format!("ok, sampled at {at}")
        }
        Some(at) => {
            let reason = match or(&sub.miss_reason, or(&sub.condition, "None")) {
                "credential_lapsed" => "credential lapsed: log in again",
                "credential_unreadable" => "credential unreadable",
                "endpoint_unreachable" => "endpoint unreachable",
                "response_unparseable" => "response unparseable",
                other => other,
            };
            format!("miss ({reason}), last attempt {at}")
        }
    };
    out.push(format!("  {} ({}): {sample}", sub.slug, sub.provider));
    let at = or(&sub.renewal_attempted_at, "None");
    let renewal = match sub.renewal_result.as_deref() {
        None => return,
        Some("renewed") => format!("renewed at {at}"),
        Some("failed") => {
            let reason = match or(&sub.renewal_failure_reason, "None") {
                "renewer_unavailable" => "vendor CLI unavailable",
                "timed_out" => "timed out",
                "vendor_refused" => "vendor refused",
                "protocol_error" => "unreadable vendor response",
                _ => "unknown cause",
            };
            format!("failed ({reason}) at {at}")
        }
        _ => format!("attempted at {at}, outcome not recorded"),
    };
    out.push(format!("    renewal: {renewal}"));
}

#[cfg(test)]
mod selftest_tests {
    use super::*;
    use fleet_cli_core::clock::Frozen;
    use fleet_cli_core::transport::{Outgoing, Reply, Transport, Unreachable};
    use fleet_cli_core::{Authority, Client};
    use std::sync::{Arc, Mutex};

    fn running() -> Value {
        json!({"id":"s1","harness":"demo","settled":false,"checks":[],"status":"running","error":null})
    }

    struct StillRunning(Arc<Mutex<usize>>);
    impl Transport for StillRunning {
        fn send(&self, request: Outgoing) -> Result<Reply, Unreachable> {
            assert_eq!(request.method, "GET");
            *self.0.lock().unwrap() += 1;
            Ok(Reply {
                status: 200,
                media: Some("application/json".into()),
                body: Box::new(std::io::Cursor::new(running().to_string().into_bytes())),
            })
        }
    }

    #[test]
    fn a_selftest_still_running_at_the_deadline_names_the_runner_wedged() {
        let polls = Arc::new(Mutex::new(0));
        let client = Client::with_transport(
            crate::api::contract(),
            "selftest",
            "http://127.0.0.1:1".parse().unwrap(),
            Authority::Operator { socket: None },
            None,
            StillRunning(polls.clone()),
        );
        let port: Port = client.port().unwrap();
        let clock = Frozen::new();
        let start = clock.now();
        let initial = serde_json::from_value::<SelfTestView>(running()).unwrap();
        let Err(failure) = settle(&port, "/runners/r1/api/selftests", initial, &clock) else {
            panic!("a selftest that never settles must fail");
        };
        assert_eq!(
            failure.message(),
            "selftest s1 did not finish within 600s — the runner may be wedged"
        );
        assert_eq!(clock.elapsed_since(start), Duration::from_secs(600));
        assert_eq!(*polls.lock().unwrap(), 2999);
    }
}
