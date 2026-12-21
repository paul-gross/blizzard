use super::identity::{
    CHUNK_ID, ELICITATION, LEASE_ID, LEASE_TOKEN, LEASE_TOKEN_HEADER, TRACEPARENT, WORKER_URL,
};
use super::{Input, http::builder};
use serde_json::{Value, json};
use std::time::{Duration, Instant, SystemTime};

fn pairs(s: &str) -> impl Iterator<Item = (&str, &str)> {
    s.split(',').filter_map(|e| e.trim().split_once('='))
}

fn hex_field(s: &str, width: usize) -> Option<&str> {
    (s.len() == width && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))).then_some(s)
}

struct WorkerParent {
    trace: String,
    span: String,
    flags: u8,
}

impl WorkerParent {
    fn sampled(i: &Input) -> Option<Self> {
        match i.command() {
            "heartbeat" | "opencode drive" => return None,
            "session-end" if i.identity_var(ELICITATION).is_some() => return None,
            "work-items" | "pm-items" => {}
            _ => {
                i.identity_var(LEASE_ID)?;
            }
        }
        let mut parts = i.identity_var(TRACEPARENT)?.trim().split('-');
        let version = hex_field(parts.next()?, 2)?;
        let trace = hex_field(parts.next()?, 32)?;
        let span = hex_field(parts.next()?, 16)?;
        let flags = u8::from_str_radix(hex_field(parts.next()?, 2)?, 16).ok()?;
        // Future versions may append fields after the flags.
        if version == "ff"
            || (version == "00" && parts.next().is_some())
            || trace == "00000000000000000000000000000000"
            || span == "0000000000000000"
            || flags & 1 == 0
        {
            return None;
        }
        Some(Self {
            trace: trace.to_owned(),
            span: span.to_owned(),
            flags,
        })
    }
}

fn attribute(key: &str, value: &str) -> Value {
    json!({"key":key,"value":{"stringValue":value}})
}

pub struct Trace {
    endpoint: String,
    command: String,
    trace: String,
    id: String,
    parent_span: Option<String>,
    flags: u8,
    start: u128,
    elapsed: Instant,
}
impl Trace {
    pub fn begin(i: &Input, command: String) -> Option<Self> {
        let (endpoint, trace, parent_span, flags) =
            if matches!(i.area(), "leases" | "artifacts" | "worker_evidence") {
                let runner = i.identity_var(WORKER_URL)?.trim_end_matches('/');
                let parent = WorkerParent::sampled(i)?;
                (
                    format!("{runner}/v1/traces"),
                    parent.trace,
                    Some(parent.span),
                    parent.flags,
                )
            } else {
                let endpoint = Self::operator_endpoint(i)?;
                let mut bytes = [0; 16];
                getrandom::fill(&mut bytes).ok()?;
                let trace = u128::from_be_bytes(bytes).max(1);
                (endpoint, format!("{trace:032x}"), None, 1)
            };
        let mut bytes = [0; 8];
        getrandom::fill(&mut bytes).ok()?;
        let id = u64::from_be_bytes(bytes).max(1);
        Some(Self {
            endpoint,
            command,
            trace,
            parent_span,
            flags,
            id: format!("{id:016x}"),
            start: SystemTime::now()
                .duration_since(SystemTime::UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos(),
            elapsed: Instant::now(),
        })
    }

    fn operator_endpoint(i: &Input) -> Option<String> {
        // A worker, under either spelling, traces through its runner — never to an operator endpoint.
        if [WORKER_URL, TRACEPARENT]
            .iter()
            .any(|n| i.var(n.current).is_some() || i.var(n.deprecated).is_some())
            || i.var("OTEL_TRACES_EXPORTER")
                .is_some_and(|s| s.trim().eq_ignore_ascii_case("none"))
            || i.var("OTEL_SDK_DISABLED")
                .is_some_and(|s| s.trim().eq_ignore_ascii_case("true"))
        {
            return None;
        }
        i.var("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
            .map(str::to_owned)
            .or_else(|| {
                Some(format!(
                    "{}/v1/traces",
                    i.var("OTEL_EXPORTER_OTLP_ENDPOINT")?.trim_end_matches('/')
                ))
            })
    }
    pub fn parent(&self) -> String {
        format!("00-{}-{}-{:02x}", self.trace, self.id, self.flags)
    }
    pub fn finish(self, i: &Input, code: u8) {
        let end = self.start + self.elapsed.elapsed().as_nanos();
        let mut attributes = vec![attribute("blizzard.cli.command", &self.command)];
        let service = if self.parent_span.is_some() {
            for (key, name) in [
                ("blizzard.chunk.id", CHUNK_ID),
                ("blizzard.lease.id", LEASE_ID),
            ] {
                if let Some(value) = i.identity_var(name) {
                    attributes.push(attribute(key, value));
                }
            }
            "blizzard-cli"
        } else {
            i.var("OTEL_SERVICE_NAME")
                .or_else(|| {
                    pairs(i.var("OTEL_RESOURCE_ATTRIBUTES")?)
                        .find(|(k, _)| *k == "service.name")
                        .map(|(_, v)| v)
                })
                .unwrap_or("blizzard-cli")
        };
        attributes.push(json!({"key":"process.exit.code","value":{"intValue":code.to_string()}}));
        let mut span = json!({
            "traceId":self.trace, "spanId":self.id, "name":self.command,
            "flags":self.flags, "kind":1, "startTimeUnixNano":self.start.to_string(),
            "endTimeUnixNano":end.to_string(), "attributes":attributes
        });
        if let Some(parent) = &self.parent_span {
            span["parentSpanId"] = json!(parent);
        }
        if code != 0 {
            span["status"] = json!({"code":2})
        }
        let data = json!({"resourceSpans":[{
            "resource":{"attributes":[attribute("service.name", service)]},
            "scopeSpans":[{"scope":{"name":"blizzard.cli","version":"1"},"spans":[span]}]
        }]});
        if self.parent_span.is_some() {
            send_worker(i, self.endpoint, data);
            return;
        }
        let send = || {
            let mut r = builder(Duration::from_millis(500))
                .build()?
                .post(self.endpoint)
                .json(&data);
            for (k, v) in pairs(
                i.var("OTEL_EXPORTER_OTLP_TRACES_HEADERS")
                    .or_else(|| i.var("OTEL_EXPORTER_OTLP_HEADERS"))
                    .unwrap_or(""),
            ) {
                if !k.trim().is_empty() {
                    let value = percent_encoding::percent_decode_str(v.trim()).decode_utf8_lossy();
                    r = r.header(k.trim(), value.as_ref());
                }
            }
            r.send()?.error_for_status()
        };
        if send().is_err() && i.role_var("TRACE_DEBUG").is_some() {
            eprintln!("trace send failed")
        }
    }
}

fn send_worker(i: &Input, endpoint: String, data: Value) {
    let ms = i
        .role_var("TRACE_SEND_CAP_MS")
        .filter(|s| s.bytes().all(|b| b.is_ascii_digit()))
        .and_then(|s| s.parse::<u64>().ok())
        .filter(|ms| *ms > 0)
        .unwrap_or(100);
    let cap = Duration::from_millis(ms);
    let token = i.identity_var(LEASE_TOKEN).map(str::to_owned);
    // Bound client setup and the entire post together, even if the transport stalls.
    let (tx, rx) = std::sync::mpsc::channel();
    let started = Instant::now();
    let sender = std::thread::Builder::new().spawn(move || {
        let post = || -> reqwest::Result<()> {
            let mut request = builder(cap).build()?.post(endpoint).json(&data);
            if let Some(token) = token {
                request = request.header(LEASE_TOKEN_HEADER, token);
            }
            request.send()?.error_for_status()?;
            Ok(())
        };
        let _ = tx.send(post());
    });
    if sender.is_err() {
        if i.role_var("TRACE_DEBUG").is_some() {
            eprintln!("blizzard: trace send failed (could not start sender)");
        }
        return;
    }
    let result = rx.recv_timeout(cap.saturating_sub(started.elapsed()));
    if i.role_var("TRACE_DEBUG").is_some() {
        match result {
            Ok(Ok(())) => {}
            Ok(Err(err)) => eprintln!("blizzard: trace send failed ({})", err.without_url()),
            Err(_) => eprintln!("blizzard: trace send failed (no answer within {ms} ms)"),
        }
    }
}
