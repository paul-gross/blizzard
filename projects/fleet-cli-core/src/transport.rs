//! The command layer describes one exchange. Only the HTTP adapter encodes it.
use serde_json::Value;
use std::{io::Read, time::Duration};

pub enum Body {
    Json(Value),
    Document(Vec<u8>),
}

// Deliberately no Debug: both headers and bodies may contain credentials.
pub struct Outgoing {
    pub method: String,
    pub path: String,
    pub query: Vec<(String, String)>,
    pub headers: Vec<(String, String)>,
    pub body: Option<Body>,
    pub timeout: Duration,
}
impl Outgoing {
    pub fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
    }
}
pub struct Reply {
    pub status: u16,
    pub media: Option<String>,
    pub body: Box<dyn Read>,
}
impl Reply {
    pub(crate) fn json(&self) -> bool {
        self.media
            .as_deref()
            .and_then(|m| m.split(';').next())
            .is_some_and(|m| m.trim().eq_ignore_ascii_case("application/json"))
    }
    pub(crate) fn bytes(mut self) -> std::io::Result<Vec<u8>> {
        let mut bytes = Vec::new();
        self.body.read_to_end(&mut bytes)?;
        Ok(bytes)
    }
}
/// Do not propagate a driver's error text: it can contain a URL or secret.
#[derive(Debug)]
pub struct Unreachable;
pub trait Transport: Send + Sync {
    fn send(&self, request: Outgoing) -> Result<Reply, Unreachable>;
}
