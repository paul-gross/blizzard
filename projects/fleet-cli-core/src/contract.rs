use crate::transport::{Body, Outgoing};
use serde_json::Value;
/// Every bound operation has a generated status-specific decoder, including
/// commands that only forward the original JSON and never project a field.
pub struct Operation {
    pub callers: &'static [&'static str],
    pub id: &'static str,
    pub method: &'static str,
    pub path: &'static str,
    pub shape: RequestShape,
    pub decode: fn(u16, &Value) -> bool,
}
impl Operation {
    pub(crate) fn worker_artifacts(&self) -> bool {
        self.method == "GET"
            && matches!(
                self.path,
                "/runners/{runner_id}/api/leases/{lease_id}/artifacts"
                    | "/runners/{runner_id}/api/leases/{lease_id}/artifacts/{name}"
            )
    }
}
#[derive(Default)]
pub struct RequestShape {
    pub query: &'static [&'static str],
    pub headers: &'static [&'static str],
    pub required: bool,
    pub media: &'static [&'static str],
    pub fields: &'static [&'static str],
    pub empty: bool,
}
impl RequestShape {
    pub(crate) fn accepts(&self, request: &Outgoing) -> bool {
        if !self
            .query
            .iter()
            .all(|key| request.query.iter().any(|(name, _)| name == key))
            || !self.headers.iter().all(|key| request.header(key).is_some())
        {
            return false;
        }
        if self.empty {
            return matches!(&request.body,Some(Body::Json(Value::Object(o))) if o.is_empty());
        }
        let media = request.header("content-type");
        match &request.body {
            None => !self.required,
            Some(Body::Document(_)) => media.is_some_and(|m| self.media.contains(&m)),
            Some(Body::Json(v)) => {
                self.media.contains(&media.unwrap_or("application/json"))
                    && self.fields.iter().all(|k| v.get(*k).is_some())
            }
        }
    }
}
pub fn accepts<T: serde::de::DeserializeOwned>(value: &Value) -> bool {
    T::deserialize(value).is_ok()
}
pub struct Contract {
    pub schema: Value,
    pub operations: &'static [Operation],
}
impl Contract {
    pub(crate) fn bind(
        &self,
        command: &str,
        method: &str,
        path: &str,
        worker: bool,
    ) -> Option<&'static Operation> {
        self.operations
            .iter()
            .filter(|op| op.method == method && op.callers.contains(&command))
            .filter_map(|op| {
                let pattern = if worker {
                    op.path.strip_prefix("/runners/{runner_id}")?
                } else {
                    op.path
                };
                let mut parts = path.split('/');
                let mut wildcards = 0;
                for part in pattern.split('/') {
                    let actual = parts.next()?;
                    if part.starts_with('{') && !actual.is_empty() {
                        wildcards += 1;
                    } else if part != actual {
                        return None;
                    }
                }
                // The Runner's `name:path` captures a slash-separated artifact name.
                (parts.next().is_none() || op.worker_artifacts() && pattern.ends_with("/{name}"))
                    .then_some((wildcards, op))
            })
            .min_by_key(|(n, _)| *n)
            .map(|(_, op)| op)
    }
}
// Serde alone accepts missing nullable fields. Check presence and closed vocabularies on the paired wire value.
pub(crate) fn errors(g: &Value, s: &Value, v: &Value) -> usize {
    if let Some(value) = s.get("const")
        && value != v
    {
        return 1;
    }
    if let Some(opts) = s["oneOf"].as_array() {
        return usize::from(opts.iter().filter(|opt| errors(g, opt, v) == 0).count() != 1);
    }
    if let Some(opts) = s["allOf"].as_array() {
        return opts.iter().map(|opt| errors(g, opt, v)).sum();
    }
    if s["x-blizzard-open"] == true && v.is_string() {
        return 0;
    }
    if let Some(r) = s["$ref"].as_str() {
        return errors(g, g.pointer(&r[1..]).unwrap(), v);
    }
    if let Some(a) = s["anyOf"].as_array() {
        return a.iter().map(|child| errors(g, child, v)).min().unwrap_or(1);
    }
    if let Some(a) = s["enum"].as_array()
        && s["x-blizzard-open"] != true
        && !a.contains(v)
    {
        return 1;
    }
    if let Some(n) = v.as_f64()
        && (s["minimum"].as_f64().is_some_and(|min| n < min)
            || s["maximum"].as_f64().is_some_and(|max| n > max))
    {
        return 1;
    }
    match s["type"].as_str() {
        Some("object") if v.is_object() => {
            let extra = if s["additionalProperties"].is_object() {
                v.as_object()
                    .unwrap()
                    .iter()
                    .filter(|(key, _)| s["properties"].get(*key).is_none())
                    .map(|(_, value)| errors(g, &s["additionalProperties"], value))
                    .sum()
            } else {
                0usize
            };
            extra
                + s["properties"]
                    .as_object()
                    .into_iter()
                    .flatten()
                    .map(|(key, child)| {
                        v.get(key).map_or_else(
                            || {
                                // An older daemon omits a field added since.
                                usize::from(
                                    child["x-blizzard-added"] != true
                                        && s["required"].as_array().is_some_and(|a| {
                                            a.contains(&Value::String(key.clone()))
                                        }),
                                )
                            },
                            |x| errors(g, child, x),
                        )
                    })
                    .sum::<usize>()
        }
        Some("array") if v.is_array() => v
            .as_array()
            .unwrap()
            .iter()
            .map(|x| errors(g, &s["items"], x))
            .sum(),
        Some("boolean") if v.is_boolean() => 0,
        Some("integer") if v.is_i64() => 0,
        Some("number") if v.is_number() => 0,
        Some("string") if v.is_string() => 0,
        Some("null") if v.is_null() => 0,
        None => 0,
        _ => 1,
    }
}

#[test]
fn a_missing_field_is_an_error_unless_an_older_daemon_omits_it() {
    let schema = serde_json::json!({
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "items": {"type": "array", "items": {"type": "string"}, "default": []},
            "flag": {"type": "boolean", "default": false, "x-blizzard-added": true}
        },
        "required": ["id", "items", "flag"]
    });
    let count = |value: Value| errors(&schema, &schema, &value);

    assert_eq!(count(serde_json::json!({"id": "a", "items": []})), 0);
    assert_eq!(count(serde_json::json!({"id": "a", "flag": true})), 1);
    assert_eq!(
        count(serde_json::json!({"id": "a", "items": [], "flag": null})),
        1
    );
}
