use crate::api::models::*;
use crate::api::ports::Recovery as Port;
use chrono::{DateTime, Local, Utc};
use fleet_cli_core::clock::Clock;
use fleet_cli_core::transcript::{self, Segment, Sidechain, Tool};
use fleet_cli_core::{Failure, Input, pretty, segment};
use serde_json::{Value, json};
use std::{
    io::{self, Write},
    process::Command,
};

fn base(i: &Input, c: &Port) -> Result<String, Failure> {
    Ok(format!(
        "/runners/{}/api",
        segment(crate::runner_id(i, c)?.as_str())?
    ))
}
pub(crate) fn run(i: &Input, c: &Port, clock: &dyn Clock) -> Result<String, Failure> {
    if i.has("force") && i.has("end") {
        return Err(Failure::usage(
            "--end and --force are mutually exclusive: --end starts no session",
        ));
    }
    if i.command() == "traces replay" {
        return replay(i, c, Utc::now);
    }
    let root = base(i, c)?;
    if i.command() == "traces status" {
        let mut v = c
            .request("GET", format!("{root}/traces/status"))
            .decode::<RunnerTraceStatusResponse>()?;
        redact_endpoint(&mut v);
        return Ok(if i.has("json") {
            pretty(&v.raw)
        } else {
            trace_status(&v.value)
        });
    }
    let chunk = i.arg("chunk_id").unwrap();
    let path = format!("{root}/chunks/{}", segment(chunk)?);
    match i.command() {
        "takeover" => takeover(i, c, &root, &format!("{path}/takeovers"), chunk, || {
            Terminal::install(clock)
        }),
        "requeue" => {
            let req = c.request("POST", format!("{path}/requeues"));
            match i.arg("note") {
                Some(note) => req.json(json!({ "note": note })),
                None => req,
            }
            .send()
            .map_err(|e| match e {
                Failure::Refusal(p)
                    if matches!(
                        p.kind.as_str(),
                        "chunk-not-requeueable" | "requeue-blocked-by-takeover"
                    ) =>
                {
                    Failure::local(format!(
                        "requeue: chunk {chunk} was not requeued: {}",
                        p.words.unwrap_or_default()
                    ))
                }
                other => crate::operator::refused(c, other),
            })?;
            Ok(format!(
                "requeued chunk {chunk} — a fresh attempt will spawn at its current node"
            ))
        }
        "transcript get" | "transcript list" => {
            let mut path = format!("{path}/transcripts");
            if let Some(id) = i.arg("segment_id") {
                path += &format!("/{}", segment(id)?);
                let v = c
                    .request("GET", path)
                    .decode::<TranscriptSegmentContentView>()
                    .map_err(|e| match e {
                        Failure::Refusal(p) if p.kind == "transcript-segment-not-found" => {
                            Failure::local(format!(
                                "this runner holds no segment {id} for chunk {chunk}"
                            ))
                        }
                        Failure::Refusal(p) if p.kind == "transcript-owner-unavailable" => {
                            Failure::local(format!(
                                "segment {id} cannot be read here: {}",
                                p.words.as_deref().unwrap_or("None")
                            ))
                        }
                        other => crate::operator::refused(c, other),
                    })?;
                return Ok(if i.has("json") {
                    pretty(&v.raw)
                } else {
                    content(&v.value)
                });
            }
            let v = c
                .request("GET", path)
                .decode::<TranscriptSegmentIndexView>()?;
            Ok(if i.has("json") {
                pretty(&v.raw)
            } else {
                index(&v.value)
            })
        }
        _ => unreachable!(),
    }
}
trait Session {
    fn foreground(&self, view: &TakeoverOpenResponse, chunk: &str) -> Result<u8, Failure>;
}

fn takeover<S: Session>(
    i: &Input,
    c: &Port,
    root: &str,
    path: &str,
    chunk: &str,
    install: impl FnOnce() -> Result<S, Failure>,
) -> Result<String, Failure> {
    if i.has("end") {
        let list = c
            .request("GET", format!("{root}/takeovers"))
            .decode::<OpenTakeoverListResponse>()?
            .value;
        let Some(t) = list.items.iter().find(|t| t.chunk_id == chunk) else {
            return Ok(format!("no open takeover for chunk {chunk}"));
        };
        let id = &t.takeover_id;
        return match c
            .request("PATCH", format!("{path}/{}", segment(id)?))
            .send()
        {
            Err(Failure::Refusal(p)) if p.kind == "takeover-ended" => Ok(format!(
                "takeover {id} on chunk {chunk} was already ended elsewhere"
            )),
            Err(Failure::Refusal(p)) if p.kind == "takeover-not-found" => {
                Err(Failure::local(format!(
                    "takeover: chunk {chunk} has no takeover {id}: {}",
                    p.words.unwrap_or_default()
                )))
            }
            Err(e) => Err(crate::operator::refused(c, e)),
            Ok(_) => Ok(format!("ended takeover {id} on chunk {chunk}")),
        };
    }
    let terminal = install()?;
    let view = c
        .request("POST", path)
        .json(json!({"force":i.has("force")}))
        .decode::<TakeoverOpenResponse>()
        .map_err(|e| match e {
            Failure::Refusal(p)
                if matches!(
                    p.kind.as_str(),
                    "chunk-not-takeable"
                        | "live-worker-conflict"
                        | "submission-pending"
                        | "takeover-owner-unavailable"
                ) =>
            {
                Failure::local(format!(
                    "takeover: chunk {chunk} was not taken over: {}",
                    p.words.unwrap_or_default()
                ))
            }
            other @ Failure::Refusal(_) => crate::operator::refused(c, other),
            other => Failure::local(format!(
                "{}\u{1e}if a takeover was opened, recover with `winter runner takeover {chunk} --end`\u{1f}",
                other.message()
            )),
        })?;
    let id = &view.value.takeover_id;
    let release = Release {
        client: c,
        path: Some(format!(
            "{path}/{}",
            segment(id).map_err(|_| Failure::local(format!(
                "invalid takeover id\u{1e}recover with `winter runner takeover {chunk} --end`\u{1f}"
            )))?
        )),
        id,
        chunk,
    };
    let session = terminal.foreground(&view.value, chunk);
    release.finish()?;
    match session? {
        0 => Ok(String::new()),
        code => Err(Failure::exit(code)),
    }
}

// Arm immediately after acquisition, before writing to the terminal or spawning.
// Report errors on the normal path; unwinding still makes one best-effort PATCH.
struct Release<'a> {
    client: &'a Port,
    path: Option<String>,
    id: &'a str,
    chunk: &'a str,
}
impl Release<'_> {
    fn finish(mut self) -> Result<(), Failure> {
        self.close()
    }
    fn close(&mut self) -> Result<(), Failure> {
        let Some(path) = self.path.take() else {
            return Ok(());
        };
        match self.client.request("PATCH", path).send() {
            Ok(_) => Ok(()),
            Err(Failure::Refusal(p)) if p.kind == "takeover-ended" => Ok(()),
            Err(e) => Err(Failure::local(format!(
                "could not end takeover {} on chunk {}: {}\u{1e}recover with `winter runner takeover {} --end`\u{1f}",
                self.id,
                self.chunk,
                e.message(),
                self.chunk
            ))),
        }
    }
}
impl Drop for Release<'_> {
    fn drop(&mut self) {
        let _ = self.close();
    }
}

// Keep the CLI alive for the release PATCH on terminal Ctrl-C. A caught signal
// resets to its default disposition on exec, so the child still gets Ctrl-C.
#[cfg(unix)]
mod interrupt {
    use fleet_cli_core::Failure;
    use fleet_cli_core::clock::Clock;
    use std::{
        io::IsTerminal,
        os::unix::process::CommandExt,
        process::{Command, ExitStatus},
        sync::atomic::{AtomicI32, Ordering},
        time::Duration,
    };
    static INTERRUPTED: AtomicI32 = AtomicI32::new(0);
    const SIGNALS: [i32; 3] = [2, 15, 1]; // SIGINT, SIGTERM, SIGHUP
    unsafe extern "C" {
        fn signal(sig: i32, handler: usize) -> usize;
        fn kill(pid: i32, sig: i32) -> i32;
    }
    extern "C" fn note(sig: i32) {
        INTERRUPTED.store(sig, Ordering::Relaxed)
    }
    pub fn interrupted() -> Option<u8> {
        let sig = INTERRUPTED.load(Ordering::Relaxed);
        (sig != 0).then_some(128 + sig as u8)
    }
    pub struct Guard(Vec<(i32, usize)>);
    impl Guard {
        pub fn install() -> Result<Self, Failure> {
            INTERRUPTED.store(0, Ordering::Relaxed);
            let mut guard = Self(Vec::with_capacity(SIGNALS.len()));
            for sig in SIGNALS {
                // SAFETY: note has the POSIX signal handler ABI, static lifetime
                // and performs only a lock-free atomic store.
                let old = unsafe { signal(sig, note as *const () as usize) };
                if old == usize::MAX {
                    return Err(Failure::local("cannot install takeover interrupt handler"));
                }
                guard.0.push((sig, old));
            }
            Ok(guard)
        }
    }
    impl Drop for Guard {
        fn drop(&mut self) {
            // SAFETY: restore the disposition returned by signal on installation.
            for &(sig, old) in self.0.iter().rev() {
                unsafe {
                    signal(sig, old);
                }
            }
        }
    }
    pub fn run(shell: &mut Command, clock: &dyn Clock) -> std::io::Result<ExitStatus> {
        // Terminal jobs must remain foreground for reads and already receive
        // terminal interrupts. With pipes, isolate and signal the entire job.
        let isolated = !std::io::stdin().is_terminal();
        if isolated {
            shell.process_group(0);
        }
        let mut child = shell.spawn()?;
        let pid = child.id() as i32;
        let mut deadline = None;
        loop {
            match child.try_wait() {
                Ok(Some(status)) => return Ok(status),
                Err(e) => {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(e);
                }
                Ok(None) => {}
            }
            let sig = INTERRUPTED.swap(0, Ordering::Relaxed);
            let expired = deadline.is_some_and(|at| clock.now() >= at);
            if sig != 0 || expired {
                // SAFETY: this child has not been reaped, so its PID cannot
                // be reused. Never target the operator's process group.
                unsafe {
                    kill(
                        if isolated { -pid } else { pid },
                        if expired { 9 } else { sig },
                    );
                }
                if expired {
                    return child.wait();
                }
                deadline.get_or_insert_with(|| clock.now() + Duration::from_secs(2));
            }
            clock.sleep(Duration::from_millis(30));
        }
    }
}
// Install before acquisition and retain the signal guard through release.
struct Terminal<'a> {
    #[cfg(unix)]
    _guard: interrupt::Guard,
    #[cfg_attr(not(unix), allow(dead_code))]
    clock: &'a dyn Clock,
}
impl<'a> Terminal<'a> {
    fn install(clock: &'a dyn Clock) -> Result<Self, Failure> {
        Ok(Self {
            #[cfg(unix)]
            _guard: interrupt::Guard::install()?,
            clock,
        })
    }
}
impl Session for Terminal<'_> {
    fn foreground(&self, v: &TakeoverOpenResponse, chunk: &str) -> Result<u8, Failure> {
        let workdir = &v.workdir;
        let cmd = &v.command;
        let mut shell = Command::new("/bin/sh");
        shell.arg("-c").arg(cmd).current_dir(workdir);
        for (k, val) in &v.env {
            if k.is_empty() || k.contains(['=', '\0']) || val.contains('\0') {
                return Err(Failure::local("invalid takeover environment"));
            }
            shell.env(k, val);
        }
        let mut stdout = io::stdout().lock();
        writeln!(stdout, "taking over chunk {chunk} in {workdir}: {cmd}")
            .and_then(|_| stdout.flush())
            .map_err(|e| Failure::local(e.to_string()))?;
        drop(stdout);
        #[cfg(unix)]
        if let Some(code) = interrupt::interrupted() {
            return Ok(code);
        }
        #[cfg(unix)]
        let status = interrupt::run(&mut shell, self.clock);
        #[cfg(not(unix))]
        let status = shell.status();
        let status = status.map_err(|e| {
            Failure::local(format!("takeover: cannot run session in {workdir}: {e}"))
        })?;
        #[cfg(unix)]
        if let Some(sig) = std::os::unix::process::ExitStatusExt::signal(&status) {
            return Ok((128 + sig) as u8);
        }
        Ok(status.code().unwrap_or(1) as u8)
    }
}

fn index(v: &TranscriptSegmentIndexView) -> String {
    transcript::index(v.segments.iter().map(|s| Segment {
        id: &s.segment_id,
        node: &s.node_id,
        epoch: s.epoch,
        generation: s.spawn_generation,
        start: s.turn_range_start,
        end: s.turn_range_end,
        done: s.r#final,
        truncated: s.truncated,
        bytes: s.byte_count,
        harness: s.harness_id.as_deref(),
        received: &s.received_at,
    }))
}
fn content(v: &TranscriptSegmentContentView) -> String {
    transcript::content(
        &v.segment_id,
        v.r#final,
        v.truncated,
        v.turns.iter().map(turn).collect(),
    )
}
fn turn(t: &TurnSegmentView) -> transcript::Turn<'_> {
    transcript::Turn {
        kind: &t.kind,
        timestamp: t.timestamp.as_deref(),
        text: &t.text,
        thinking_redacted: t.thinking_redacted,
        truncated: t.truncated,
        tool: t.tool.as_ref().map(|tool| Tool {
            id: tool.tool_use_id.as_deref(),
            patch: tool.output_patch == Some(true),
            name: &tool.name,
            input: if tool.input_shape == "object" {
                format!(
                    "{{{}}}",
                    tool.input
                        .iter()
                        .map(|(k, v)| format!("{}: {}", json!(k), preview_value(v)))
                        .collect::<Vec<_>>()
                        .join(", ")
                )
                .into()
            } else {
                tool.input_unparsed.as_deref().unwrap_or_default().into()
            },
            output: tool.output.as_deref(),
            output_truncated: tool.output_truncated,
        }),
        sidechain: t.sidechain.as_ref().map(|side| Sidechain {
            parent: side.parent_tool_use_id.as_deref(),
            agent_id: side.agent_id.as_deref(),
            agent_type: side.agent_type.as_deref(),
            unlinked: side.link == "unlinked",
            turns: side.turns.iter().map(turn).collect(),
        }),
    }
}
fn preview_value(v: &Value) -> String {
    match v {
        Value::Array(a) => format!(
            "[{}]",
            a.iter().map(preview_value).collect::<Vec<_>>().join(", ")
        ),
        Value::Object(m) => format!(
            "{{{}}}",
            m.iter()
                .map(|(k, v)| format!("{}: {}", json!(k), preview_value(v)))
                .collect::<Vec<_>>()
                .join(", ")
        ),
        _ => v.to_string(),
    }
}
pub(crate) fn redact_endpoint(answer: &mut fleet_cli_core::Answer<RunnerTraceStatusResponse>) {
    fleet_cli_core::endpoint::redact(&mut answer.value.endpoint, &mut answer.raw);
}

fn trace_status(v: &RunnerTraceStatusResponse) -> String {
    let mut lines = vec![];
    match v.state.as_str() {
        "enabled" => {
            lines.push(format!(
                "tracing: on, exporting to {}",
                v.endpoint.as_deref().unwrap_or_default()
            ));
            let lag = v
                .lag_seconds
                .map(|n| format!("{n:.0}s"))
                .unwrap_or_else(|| "none waiting".into());
            lines.push(format!(
                "cursor: {}  lag: {lag}",
                v.cursor_at.as_deref().unwrap_or("none yet")
            ));
            lines.push(match v.last_export_at.as_deref() {
                Some(at) => format!(
                    "last export: {at}  ({} spans)",
                    v.last_export_span_count
                        .map_or_else(|| "null".into(), |n| n.to_string())
                ),
                None => "last export: none".into(),
            });
            lines.push(match v.last_error_at.as_deref() {
                Some(at) => format!(
                    "last error: {at}  ({})  {}",
                    if v.last_error_ongoing {
                        "ongoing"
                    } else {
                        "recovered"
                    },
                    v.last_error_message.as_deref().unwrap_or_default()
                ),
                None => "last error: none".into(),
            });
            if let Some(r) = &v.receiver {
                lines.push(format!(
                    "worker spans: {} accepted, {} dropped",
                    r.accepted_spans, r.dropped_spans
                ))
            }
        }
        "rejected" => {
            lines.push(format!(
                "tracing: off — {}='{}' is not supported",
                v.rejected_setting.as_deref().unwrap_or_default(),
                v.rejected_value.as_deref().unwrap_or_default()
            ));
            lines.push("point the runner at an OpenTelemetry Collector that receives OTLP over HTTP, and fan out from there".into())
        }
        _ => lines.push("tracing: off".into()),
    }
    if let Some(h) = &v.harness_telemetry {
        telemetry(h, &mut lines);
    }
    lines.join("\n")
}
pub(crate) fn telemetry(h: &HarnessTelemetryStatus, lines: &mut Vec<String>) {
    let signals = [
        ("traces", "spans", &h.traces),
        ("metrics", "data points", &h.metrics),
        ("logs", "log records", &h.logs),
    ];
    if signals.iter().all(|(_, _, e)| e.outcome == "off") {
        lines.push("harness telemetry: off".into())
    } else {
        lines.push("harness telemetry:".into());
        for (k, unit, e) in signals {
            let outcome = match e.outcome.as_str() {
                "captured" => format!(
                    "captured  ({} {unit} accepted, {} dropped)",
                    e.accepted, e.dropped
                ),
                "operator_configured" => "operator-configured (not captured)".into(),
                "no_runner_destination" => "no runner destination (not captured)".into(),
                s => s.to_owned(),
            };
            lines.push(format!("  {k}: {outcome}"))
        }
    }
}
fn replay(i: &Input, c: &Port, now: impl FnOnce() -> DateTime<Utc>) -> Result<String, Failure> {
    let range = fleet_cli_core::replay::Range::new(
        i.arg("since").unwrap(),
        i.arg("until").unwrap(),
        Local,
        now,
        |s| Failure::usage(format!("'{s}' is not a valid time")),
    )?;
    let root = base(i, c)?;
    let status = c
        .request("GET", format!("{root}/traces/status"))
        .decode::<RunnerTraceStatusResponse>()?
        .value;
    let (windows, plan) = range.windows(status.replay_max_window_seconds)?;
    let dry = i.has("dry-run");
    let mut totals = [0u64; 3];
    for part in plan {
        let body = json!({"since":part.since,"until":part.until,"dry_run":dry});
        let at = &part.label;
        let tip = format!("\u{1e}resume with --since {}\u{1f}", part.resume);
        let counts = replay_window(c, &root, body).map_err(|e| {
            let Failure::Refusal(p) = e else {
                return Failure::local(format!("{} ({at}){tip}", e.message()));
            };
            let detail = p.words.as_deref().unwrap_or("replay refused");
            let v = &p.raw;
            Failure::local(format!("{}{tip}", match p.kind.as_str() {
                "trace-replay-failed"
                    if ["leases", "spans", "batches"]
                        .iter()
                        .all(|k| v[*k].is_u64()) =>
                {
                    format!(
                        "{detail} (told {} leases, {} spans in {} batches before it stopped; {at})",
                        v["leases"], v["spans"], v["batches"]
                    )
                }
                "trace-replay-failed" => format!("traces replay: invalid failure counts ({at})"),
                "trace-replay-unavailable" => format!("replay unavailable: {detail} ({at})"),
                "trace-replay-window-refused" => format!("window refused: {detail} ({at})"),
                _ => format!("traces replay: {detail} ({at})"),
            }))
        })?;
        for (total, n) in totals.iter_mut().zip(counts) {
            *total = total
                .checked_add(n)
                .ok_or_else(|| Failure::local(format!("trace replay count overflow ({at}){tip}")))?
        }
        if windows > 1 && !i.has("json") {
            eprintln!(
                "{} [{}, {}): {} leases, {} spans",
                part.label, part.since, part.until, counts[0], counts[1]
            );
        }
    }
    let [leases, spans, batches] = totals;
    if i.has("json") {
        return Ok(pretty(
            &json!({"leases":leases,"spans":spans,"batches":batches,"windows":windows,"dry_run":dry}),
        ));
    }
    Ok(format!(
        "{} {leases} leases, {spans} spans in {batches} batches",
        if dry { "would tell" } else { "told" }
    ))
}
fn replay_window(c: &Port, root: &str, body: Value) -> Result<[u64; 3], Failure> {
    let v = c
        .request("POST", format!("{root}/traces/replay"))
        .json(body)
        .timeout(600)
        .decode::<RunnerTraceReplayResponse>()?
        .value;
    let count = |k: &str, n: i64| {
        u64::try_from(n).map_err(|_| Failure::local(format!("traces replay: invalid {k} count")))
    };
    Ok([
        count("leases", v.leases)?,
        count("spans", v.spans)?,
        count("batches", v.batches)?,
    ])
}
