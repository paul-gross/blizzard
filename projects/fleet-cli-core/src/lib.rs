pub mod clock;
pub mod codec;
mod document;
pub mod host;
pub use document::Document;
pub mod context;
mod contract;
pub mod endpoint;
mod grammar;
mod http;
pub mod identity;
pub mod replay;
pub mod setting_names;
pub mod toml_emit;
mod trace;
pub mod transcript;
pub mod transport;
pub use contract::{Contract, Operation, RequestShape, accepts};
mod wire;
pub use grammar::{float, run};
pub use indexmap::IndexMap;
use serde_json::Value;
use std::{
    collections::{HashMap, HashSet},
    ffi::{OsStr, OsString},
};
pub use wire::*;
pub fn pretty(value: &Value) -> String {
    serde_json::to_string_pretty(value).expect("JSON value")
}
#[derive(Default)]
pub struct Input {
    values: HashMap<String, Vec<OsString>>,
    given: HashSet<String>,
    command: String,
    area: String,
    prefix: String,
    usage: String,
    env: HashMap<OsString, OsString>,
    role: String,
    pub parent: Option<String>,
}
impl Input {
    pub fn sentinel(&self) -> bool {
        self.role == "hub" && self.has_var("WH_SENTINEL")
    }
    fn has_var(&self, key: &str) -> bool {
        self.env.contains_key(OsStr::new(key))
    }
    pub fn command(&self) -> &str {
        &self.command
    }
    pub fn area(&self) -> &str {
        &self.area
    }
    pub fn given(&self, key: &str) -> bool {
        self.given.contains(key)
    }
    pub fn has(&self, key: &str) -> bool {
        self.arg(key).is_some_and(|v| v != "false")
    }
    pub fn many(&self, key: &str) -> Vec<&str> {
        self.values
            .get(key)
            .into_iter()
            .flatten()
            .filter_map(|v| v.to_str())
            .collect()
    }
    pub fn native(&self, key: &str) -> Option<&OsStr> {
        self.values.get(key)?.last().map(OsString::as_os_str)
    }
    pub fn arg(&self, key: &str) -> Option<&str> {
        self.native(key)?.to_str()
    }
    pub fn var(&self, key: &str) -> Option<&str> {
        self.os_var(key)?.to_str()
    }
    /// This role's own spelling of a diagnostics setting: `WH_<suffix>` or `WR_<suffix>`.
    pub(crate) fn role_var(&self, suffix: &str) -> Option<&str> {
        let prefix = if self.role == "hub" { "WH" } else { "WR" };
        self.var(&format!("{prefix}_{suffix}"))
    }
    pub fn os_var(&self, key: &str) -> Option<&OsStr> {
        self.env
            .get(OsStr::new(key))
            .filter(|v| !v.is_empty())
            .map(OsString::as_os_str)
    }
}
/// Python's one-line JSON separators and ensure_ascii, preserving object order.
pub fn output(value: &Value) -> String {
    match value {
        Value::Object(o) => format!(
            "{{{}}}",
            o.iter()
                .map(|(k, v)| format!("{}: {}", output(&Value::String(k.clone())), output(v)))
                .collect::<Vec<_>>()
                .join(", ")
        ),
        Value::Array(a) => format!("[{}]", a.iter().map(output).collect::<Vec<_>>().join(", ")),
        Value::String(_) => value
            .to_string()
            .encode_utf16()
            .map(|u| {
                if u >= 127 {
                    format!("\\u{u:04x}")
                } else {
                    (u as u8 as char).to_string()
                }
            })
            .collect(),
        Value::Number(n) if n.is_f64() => {
            // Serde's shortest decimal breaks ties to even, like Python.
            // Rust's Debug can round the last digit away from zero instead.
            let x = serde_json::to_string(&n.as_f64().unwrap()).expect("finite float");
            if let Some((m, e)) = x.split_once('e') {
                format!("{m}e{:+03}", e.parse::<i32>().unwrap())
            } else if let Some(digits) = x.trim_start_matches('-').strip_prefix("0.0000") {
                // Python switches to scientific notation one decade earlier.
                let sign = if x.starts_with('-') { "-" } else { "" };
                match digits.split_at(1) {
                    (first, "") => format!("{sign}{first}e-05"),
                    (first, rest) => format!("{sign}{first}.{rest}e-05"),
                }
            } else {
                x
            }
        }
        _ => value.to_string(),
    }
}
#[test]
fn python_float_rounding_and_exponent_boundaries() {
    let values: Value =
        serde_json::from_str("[642037705864692.25, -0.0000123, 0.00001, 0.0001, 1e16, -0.0]")
            .unwrap();
    assert_eq!(
        output(&values),
        "[642037705864692.2, -1.23e-05, 1e-05, 0.0001, 1e+16, -0.0]"
    );
}
#[test]
fn framing() {
    assert_eq!(
        output(&serde_json::json!({"z":"🥶,:","a":[1e-7,null]})),
        r#"{"z": "\ud83e\udd76,:", "a": [1e-07, null]}"#
    )
}

/// Opens a tip: a next step carried inside a failure's message until it is printed.
const TIP: char = '\u{1e}';
/// Closes a tip.
const TIP_END: char = '\u{1f}';

/// `text` as a tip to carry in a message; wrapping the message keeps it whole.
pub fn tip(text: &str) -> String {
    format!("{TIP}{text}{TIP_END}")
}

/// A message as a terminal shows it: the message without its tips, then each tip on a
/// `tip:` line of its own, after anything that wrapped the message.
pub fn terminal(message: &str) -> String {
    let (mut body, mut tips) = (String::new(), Vec::new());
    let mut rest = message;
    while let Some(start) = rest.find(TIP) {
        body.push_str(&rest[..start]);
        let after = &rest[start + TIP.len_utf8()..];
        let end = after.find(TIP_END).unwrap_or(after.len());
        tips.push(after[..end].to_owned());
        rest = after.get(end + TIP_END.len_utf8()..).unwrap_or("");
    }
    body.push_str(rest);
    for tip in tips {
        body.push_str(&format!("\ntip: {tip}"));
    }
    body
}

/// A message on one line, as a JSON document carries it: each tip joined where it stands.
pub fn joined(message: &str) -> String {
    message.replace(TIP, " — ").replace(TIP_END, "")
}

#[test]
fn tips_print_last_on_a_terminal_and_join_in_place_on_one_line() {
    let message = format!(
        "could not read (GET /x: unreadable at p{} (bad))",
        tip("restart it")
    );
    assert_eq!(
        terminal(&message),
        "could not read (GET /x: unreadable at p (bad))\ntip: restart it"
    );
    assert_eq!(
        joined(&message),
        "could not read (GET /x: unreadable at p — restart it (bad))"
    );
    assert_eq!(terminal("plain"), "plain");
}

pub fn quote(s: &str) -> String {
    let delimiter = if s.contains('\'') && !s.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::from(delimiter);
    for ch in s.chars() {
        if ch == delimiter || ch == '\\' {
            out.push('\\');
        }
        match ch {
            '\n' => out.push_str("\\n"),
            '\t' => out.push_str("\\t"),
            '\r' => out.push_str("\\r"),
            ch if ch.is_control() || ch == '\u{a0}' => {
                out.push_str(&format!("\\x{:02x}", ch as u32))
            }
            ch if ch != ' ' && ch.is_whitespace() => out.push_str(&format!("\\u{:04x}", ch as u32)),
            _ => out.push(ch),
        }
    }
    out.push(delimiter);
    out
}
