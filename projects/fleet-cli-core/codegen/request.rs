//! Compile a request shape for every bound operation. Validate the envelope
//! here; domain validation (including old input spellings) belongs to the peer.
use super::{list, name, resolve};
use serde_json::Value;
use std::collections::BTreeMap;

pub(super) fn shape(doc: &Value, route: &Value, op: &Value, empty: bool) -> String {
    let mut parameters = BTreeMap::new();
    for parent in [route, op] {
        for parameter in list(&parent["parameters"]) {
            let p = resolve(doc, parameter);
            parameters.insert((name(&p["in"]), name(&p["name"])), p);
        }
    }
    let mut required_query = Vec::new();
    let mut required_headers = Vec::new();
    for ((location, key), p) in parameters {
        if p["required"] == true {
            match location {
                "query" => required_query.push(key),
                "header" => required_headers.push(key),
                "path" => {} // Contract::bind requires every path segment.
                _ => panic!("unsupported required parameter: {location} {key}"),
            }
        }
    }
    let body = resolve(doc, &op["requestBody"]);
    let required = body["required"] == true;
    let media: Vec<_> = body["content"]
        .as_object()
        .into_iter()
        .flat_map(|m| m.keys())
        .collect();
    let schema = resolve(doc, &body["content"]["application/json"]["schema"]);
    let fields: Vec<_> = list(&schema["required"]).iter().map(name).collect();
    assert!(
        !empty || media.is_empty(),
        "legacy empty body now has a declared schema"
    );
    format!(
        "fleet_cli_core::RequestShape{{
            query:&{required_query:?},headers:&{required_headers:?},required:{required},
            media:&{media:?},fields:&{fields:?},empty:{empty}
        }}"
    )
}
