//! Keep both projections of a trace status safe for display.
use serde_json::Value;

pub fn redact(endpoint: &mut Option<String>, raw: &mut Value) {
    let Some(endpoint) = endpoint else { return };
    // Reject browser repairs that can reinterpret credentials as a hostname.
    *endpoint = endpoint
        .split_once("://")
        .filter(|(scheme, rest)| {
            (scheme.eq_ignore_ascii_case("http") || scheme.eq_ignore_ascii_case("https"))
                && !rest.starts_with('/')
                && !rest.contains(['\\', '\t', '\r', '\n'])
        })
        .and_then(|_| url::Url::parse(endpoint).ok())
        .filter(url::Url::has_host)
        .map(|u| u.origin().ascii_serialization())
        .unwrap_or_else(|| "[redacted]".into());
    raw["endpoint"] = Value::String(endpoint.clone());
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn only_http_origins_survive_in_text_and_json() {
        for (input, expected) in [
            ("https://secret\\@collector.invalid", "[redacted]"),
            ("https:///secret", "[redacted]"),
            ("ftp://secret", "[redacted]"),
            (
                "https://user:secret@collector.invalid:4318/path?secret#secret",
                "https://collector.invalid:4318",
            ),
        ] {
            let mut endpoint = Some(input.to_owned());
            let mut raw = json!({"endpoint":input,"extra":1});
            redact(&mut endpoint, &mut raw);
            assert_eq!(endpoint.as_deref(), Some(expected));
            assert_eq!(raw, json!({"endpoint":expected,"extra":1}));
        }
    }
}
