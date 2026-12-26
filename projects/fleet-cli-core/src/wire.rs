use crate::{
    contract::*,
    transport::{Body, Outgoing, Reply, Transport},
};
use serde_json::Value;
use std::sync::Arc;
use std::{
    path::{Path, PathBuf},
    time::Duration,
};
use url::Url;

/// The header naming the door a request came through; the hub records `cli`.
pub const DOOR_HEADER: &str = "X-Winter-Door";

pub struct Answer<T> {
    pub value: T,
    pub raw: Value,
    pub text: String,
}
#[derive(Debug)]
pub struct Problem {
    pub raw: Value,
    pub kind: String,
    pub detail: Value,
    pub words: Option<String>,
    pub status: u16,
    pub operation: String,
}
impl Problem {
    fn read(status: u16, operation: &str, v: Value) -> Self {
        let detail = v["detail"].clone();
        let kind = match v.get("type") {
            Some(t) => t
                .as_str()
                .and_then(|t| t.strip_prefix("urn:blizzard:problem:"))
                .unwrap_or("")
                .to_owned(),
            None => match detail["code"].as_str() {
                Some("tenant_required") => "tenant-required",
                Some("project_required") => "project-required",
                Some("flag_off") => "flag-off",
                Some("urgency_in_use") => "urgency-in-use",
                _ => "",
            }
            .into(),
        };
        let validation = |items: &Value| {
            items
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|e| {
                    Some(format!(
                        "{}: {}",
                        e["loc"].as_array()?.last()?.to_string().trim_matches('"'),
                        e["msg"].as_str()?
                    ))
                })
                .collect::<Vec<_>>()
                .join("; ")
        };
        let entries = validation(&detail);
        let extra = validation(&v["errors"]);
        let words = detail
            .as_str()
            .or_else(|| detail["message"].as_str())
            .or_else(|| (!entries.is_empty()).then_some(entries.as_str()))
            .map(str::to_owned);
        let words = match words {
            Some(message) if !extra.is_empty() && !message.is_empty() => {
                Some(format!("{message}; {extra}"))
            }
            _ if !extra.is_empty() => Some(extra),
            other => other.or_else(|| v["title"].as_str().map(str::to_owned)),
        };
        Self {
            raw: v,
            kind,
            detail,
            words,
            status,
            operation: operation.into(),
        }
    }
}
#[derive(Debug)]
pub enum Failure {
    Transport(String),
    Message(String),
    Refusal(Box<Problem>),
    Usage(String),
    Exit(u8),
}
impl Failure {
    pub fn usage(s: impl Into<String>) -> Self {
        Self::Usage(s.into())
    }
    pub fn exit(code: u8) -> Self {
        Self::Exit(code)
    }
    pub fn code(&self) -> u8 {
        match self {
            Self::Exit(code) => *code,
            Self::Usage(_) => 2,
            _ => 1,
        }
    }
    pub fn local(s: impl Into<String>) -> Self {
        Self::Message(s.into())
    }
    pub fn message(self) -> String {
        match self {
            Self::Message(s) | Self::Usage(s) | Self::Transport(s) => s,
            Self::Exit(_) => String::new(),
            Self::Refusal(p) => p
                .words
                .filter(|s| !s.is_empty() || p.kind != "flag-off")
                .unwrap_or_else(|| {
                    if p.kind == "flag-off" {
                        "not available yet: its flag is off".into()
                    } else {
                        format!("{}: HTTP {}", p.operation, p.status)
                    }
                }),
        }
    }
}
pub fn segment(s: &str) -> Result<String, Failure> {
    if matches!(s, "" | "." | "..") {
        return Err(Failure::local("invalid runner id"));
    }
    Ok(s.bytes()
        .map(|b| {
            if b.is_ascii_alphanumeric() || b"-._~".contains(&b) {
                (b as char).to_string()
            } else {
                format!("%{b:02X}")
            }
        })
        .collect())
}
/// Authority is selected once at the composition root. Worker and Hub secrets
/// cannot coexist, and only an operator can select a local socket.
#[derive(Clone)]
pub enum Authority {
    Hub {
        tenant: Option<String>,
        bearer: Option<String>,
    },
    Operator {
        socket: Option<PathBuf>,
    },
    Worker {
        lease_token: Option<String>,
    },
}
impl Authority {
    pub(crate) fn timeout(&self) -> Duration {
        Duration::from_secs(if matches!(self, Self::Hub { .. }) {
            15
        } else {
            5
        })
    }
    pub(crate) fn socket(&self) -> Option<&Path> {
        match self {
            Self::Operator { socket } => socket.as_deref(),
            _ => None,
        }
    }
}
#[derive(Clone)]
pub struct Client {
    transport: Arc<dyn Transport>,
    base: Url,
    peer: String,
    authority: Authority,
    operation: String,
    contract: &'static Contract,
    command: String,
    parent: Option<String>,
    call_id: Option<String>,
}
impl Client {
    pub fn with_transport(
        contract: &'static Contract,
        command: &str,
        base: Url,
        authority: Authority,
        parent: Option<String>,
        transport: impl Transport + 'static,
    ) -> Self {
        let peer = authority
            .socket()
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| base.origin().ascii_serialization());
        Self {
            transport: Arc::new(transport),
            base,
            peer,
            authority,
            operation: command.to_owned(),
            command: command.to_owned(),
            contract,
            parent,
            call_id: None,
        }
    }
    pub fn with_call_id(mut self, id: &str) -> Self {
        self.call_id = Some(id.to_owned());
        self
    }
    fn runner(&self) -> bool {
        !matches!(self.authority, Authority::Hub { .. })
    }
    /// A hub operation is named `METHOD /path` with the `/api` prefix dropped;
    /// a runner operation is named by its command, as the runner's own CLI does.
    fn operation_name(&self, method: &str, path: &str) -> String {
        if self.runner() {
            self.operation.clone()
        } else {
            format!("{method} {}", path.strip_prefix("/api").unwrap_or(path))
        }
    }
    /// The one unreadable-answer line, for either daemon: it names the
    /// exchange as `METHOD /path`, the `/api` prefix dropped.
    fn unreadable(&self, method: &str, path: &str, why: &str) -> Failure {
        let runner = self.runner();
        let path = path.strip_prefix("/api").unwrap_or(path);
        Failure::local(format!(
            "{method} {path}: unreadable answer from the {} at {}{} ({why})",
            if runner { "runner" } else { "hub" },
            self.peer,
            if runner {
                "\u{1e}restart it on this build\u{1f}"
            } else {
                ""
            }
        ))
    }
    pub fn tenant(&self) -> Option<&str> {
        match &self.authority {
            Authority::Hub { tenant, .. } => tenant.as_deref(),
            _ => None,
        }
    }
    pub fn base_url(&self) -> &str {
        self.base.as_str().trim_end_matches('/')
    }
    fn request(&self, method: &str, path: impl Into<String>) -> Request<'_> {
        let path = path.into();
        let worker = matches!(self.authority, Authority::Worker { .. });
        let binding = self.contract.bind(&self.command, method, &path, worker);
        let mut headers = Vec::new();
        if let Some(id) = &self.call_id {
            headers.push(("X-Winter-Call".into(), id.clone()));
        }
        if let Some(t) = self.tenant() {
            headers.push(("X-Winter-Tenant".into(), t.to_owned()));
        }
        if let Some(t) = &self.parent {
            headers.push(("traceparent".into(), t.clone()));
        }
        let timeout = if worker && method == "GET" {
            Duration::from_secs(30)
        } else {
            self.authority.timeout()
        };
        Request {
            client: self,
            binding,
            anonymous: false,
            outgoing: Outgoing {
                method: method.into(),
                path,
                query: Vec::new(),
                headers,
                body: None,
                timeout,
            },
        }
    }
    /// Bind a handler to its own catalog entry before passing it any authority.
    pub fn port<C: Concept>(&self) -> Result<Port<C>, Failure> {
        if !C::COMMANDS.contains(&self.command.as_str()) {
            return Err(Failure::local("command does not belong to this concept"));
        }
        Ok(Port {
            client: self.clone(),
            concept: std::marker::PhantomData,
        })
    }
    pub fn diagnostic_port(&self) -> Port<()> {
        let mut client = self.clone();
        client.command = "tenant choices".into();
        if let Authority::Hub { tenant, .. } = &mut client.authority {
            *tenant = None;
        }
        Port {
            client,
            concept: std::marker::PhantomData,
        }
    }
}

pub trait Concept {
    const COMMANDS: &'static [&'static str];
}

/// Role-generated concept ports expose no transport, credentials or target setters.
/// The private client further narrows the concept to the selected command's operations.
#[derive(Clone)]
pub struct Port<C> {
    client: Client,
    concept: std::marker::PhantomData<C>,
}
impl<C> Port<C> {
    pub fn peer(&self) -> &str {
        &self.client.peer
    }
    pub fn operation(&self) -> &str {
        &self.client.operation
    }
    pub fn tenant(&self) -> Option<&str> {
        self.client.tenant()
    }
    pub fn base_url(&self) -> &str {
        self.client.base_url()
    }
    pub fn describe_peer(&mut self, peer: String) {
        self.client.peer = peer;
    }
    /// The answer to `method path` decoded but broke an invariant its model
    /// cannot state: report it as the one unreadable-answer line a failed
    /// decode reports, naming the operation the same way.
    pub fn unreadable(&self, method: &str, path: &str) -> Failure {
        self.client.unreadable(method, path, "1 validation error")
    }
    pub fn describe_operation(&mut self, name: &str) {
        self.client.operation = name.to_owned();
    }
    pub fn request(&self, method: &str, path: impl Into<String>) -> Request<'_> {
        self.client.request(method, path)
    }
    pub fn invoke<T: serde::de::DeserializeOwned>(
        &self,
        method: &str,
        path: String,
        pairs: Vec<(&str, String)>,
        body: Option<Value>,
    ) -> Result<Answer<T>, Failure> {
        let mut req = self.request(method, path);
        for (k, v) in pairs {
            req = req.query(k, v);
        }
        if let Some(v) = body {
            req = req.json(v)
        }
        req.decode()
    }
}
pub struct Request<'a> {
    client: &'a Client,
    outgoing: Outgoing,
    binding: Option<&'static Operation>,
    anonymous: bool,
}
impl Request<'_> {
    pub fn query(mut self, key: impl ToString, value: impl ToString) -> Self {
        self.outgoing
            .query
            .push((key.to_string(), value.to_string()));
        self
    }
    pub fn header(mut self, key: impl ToString, value: impl ToString) -> Self {
        self.outgoing
            .headers
            .push((key.to_string(), value.to_string()));
        self
    }
    pub fn json(mut self, value: Value) -> Self {
        self.outgoing.body = Some(Body::Json(value));
        self
    }
    pub fn body(mut self, value: Vec<u8>) -> Self {
        self.outgoing.body = Some(Body::Document(value));
        self
    }
    pub fn timeout(mut self, seconds: u64) -> Self {
        self.outgoing.timeout = Duration::from_secs(seconds);
        self
    }
    pub fn anonymous(mut self) -> Self {
        self.anonymous = true;
        self
    }
    fn operation(&self) -> String {
        self.client
            .operation_name(&self.outgoing.method, &self.outgoing.path)
    }
    fn execute(mut self) -> Result<Reply, Failure> {
        let op = self.operation();
        let binding = self
            .binding
            .ok_or_else(|| Failure::local(format!("{op}: missing operation binding")))?;
        if !self.anonymous {
            match &self.client.authority {
                Authority::Hub {
                    bearer: Some(token),
                    ..
                } => self
                    .outgoing
                    .headers
                    .push(("Authorization".into(), format!("Bearer {token}"))),
                Authority::Worker {
                    lease_token: Some(token),
                } => self
                    .outgoing
                    .headers
                    .push((crate::identity::LEASE_TOKEN_HEADER.into(), token.clone())),
                _ => {}
            }
        }
        if !binding.shape.accepts(&self.outgoing) {
            return Err(Failure::local(format!(
                "{op}: request does not match the bound operation"
            )));
        }
        self.client.transport.send(self.outgoing).map_err(|_| {
            let daemon = if self.client.runner() {
                "runner"
            } else {
                "hub"
            };
            Failure::Transport(format!(
                "{op}: could not reach the {daemon} at {}",
                self.client.peer
            ))
        })
    }
    fn success(self) -> Result<Reply, Failure> {
        let op = self.operation();
        let r = self.execute()?;
        if !(200..300).contains(&r.status) {
            return Err(Failure::Refusal(Box::new(Problem::read(
                r.status,
                &op,
                serde_json::from_reader(r.body).unwrap_or_default(),
            ))));
        }
        Ok(r)
    }
    pub fn stream(self) -> Result<Box<dyn std::io::Read>, Failure> {
        Ok(self.success()?.body)
    }
    pub fn response(self) -> Result<(u16, Vec<u8>), Failure> {
        let op = self.operation();
        let r = self.execute()?;
        Ok((
            r.status,
            r.bytes()
                .map_err(|_| Failure::local(format!("{op}: response interrupted")))?,
        ))
    }
    pub fn bytes(self) -> Result<Vec<u8>, Failure> {
        self.success()?
            .bytes()
            .map_err(|_| Failure::local("response interrupted"))
    }
    pub fn text(self) -> Result<String, Failure> {
        String::from_utf8(self.bytes()?).map_err(|_| Failure::local("invalid UTF-8 response"))
    }
    pub fn send(self) -> Result<Value, Failure> {
        let binding = self.binding;
        Client::call(self, true, |status, _, raw| {
            if binding.is_some_and(|o| !(o.decode)(status, &raw)) {
                return Err(());
            }
            Ok(raw)
        })
    }
    pub fn decode<T: serde::de::DeserializeOwned>(self) -> Result<Answer<T>, Failure> {
        self.typed(true)
    }
    /// The worker wire accepts absent nullable fields on older artifacts.
    pub fn decode_compatible<T: serde::de::DeserializeOwned>(self) -> Result<Answer<T>, Failure> {
        if !self.binding.is_some_and(Operation::worker_artifacts) {
            return Err(Failure::local("unexpected artifact operation"));
        }
        self.typed(false)
    }
    fn typed<T: serde::de::DeserializeOwned>(self, strict: bool) -> Result<Answer<T>, Failure> {
        Client::call(self, strict, |_, bytes, raw| {
            let value = T::deserialize(&raw).map_err(|_| ())?;
            Ok(Answer {
                value,
                raw,
                text: String::from_utf8_lossy(bytes).into_owned(),
            })
        })
    }
}
impl Client {
    fn call<T>(
        request: Request<'_>,
        strict: bool,
        convert: impl FnOnce(u16, &[u8], Value) -> Result<T, ()>,
    ) -> Result<T, Failure> {
        let (method, path) = (
            request.outgoing.method.clone(),
            request.outgoing.path.clone(),
        );
        let client = request.client;
        let binding = request.binding;
        let route = binding.map(|operation| {
            &client.contract.schema["paths"][operation.path][operation.method.to_ascii_lowercase()]
                ["responses"]
        });
        let response = request.success()?;
        let status = response.status;
        let json = response.json();
        let bad = |why: &str| client.unreadable(&method, &path, why);
        let bytes = response.bytes().map_err(|_| bad("response interrupted"))?;
        let content = route
            .and_then(|r| r.get(status.to_string()))
            .map(|r| &r["content"]["application/json"]["schema"]);
        if route.is_some() && content.is_none() || content.is_some_and(|s| !s.is_null()) && !json {
            return Err(bad("1 validation error"));
        }
        if bytes.is_empty() && content.is_none_or(Value::is_null) {
            return convert(status, &bytes, Value::Null).map_err(|_| bad("1 validation error"));
        }
        let v: Value = serde_json::from_slice(&bytes).map_err(|_| bad("invalid JSON"))?;
        if strict
            && let Some(schema) = content
            && !schema.is_null()
        {
            let n = errors(&client.contract.schema, schema, &v);
            if n != 0 {
                return Err(bad(&format!(
                    "{n} validation error{}",
                    if n == 1 { "" } else { "s" }
                )));
            }
        }
        convert(status, &bytes, v).map_err(|_| bad("1 validation error"))
    }
}

#[test]
fn discriminator() {
    for (v, k) in [
        (
            serde_json::json!({"type":"other","detail":{"code":"flag_off"}}),
            "",
        ),
        (
            serde_json::json!({"detail":{"code":"flag_off"}}),
            "flag-off",
        ),
        (serde_json::json!({}), ""),
    ] {
        assert_eq!(Problem::read(401, "read", v).kind, k)
    }
}
#[test]
fn path() {
    assert_eq!(segment("a/b %").unwrap(), "a%2Fb%20%25");
    assert!(segment("..").is_err())
}
