//! Generate projection types from the transitive 2xx response graph.
use super::{list, name, resolve};
use serde_json::Value;
use std::collections::BTreeMap;
use std::fmt::Write;

pub(super) fn field_type(doc: &Value, schema: &Value) -> String {
    if let Some(reference) = schema["$ref"].as_str() {
        let model = resolve(doc, schema);
        if model["type"] == "object" {
            return reference
                .strip_prefix("#/components/schemas/")
                .unwrap()
                .replace('-', "");
        }
        return field_type(doc, model);
    }
    if let Some(options) = schema["anyOf"].as_array() {
        let mut types = options
            .iter()
            .map(|s| field_type(doc, s))
            .collect::<Vec<_>>();
        let nullable = types.iter().any(|t| t == "()");
        types.retain(|t| t != "()");
        types.sort();
        types.dedup();
        let inner = match types.as_slice() {
            [one] => one.clone(),
            [a, b] if a == "String" && b == "Vec<String>" => "Selection".to_owned(),
            _ => panic!("unsupported response union {schema}"),
        };
        return if nullable {
            format!("Option<{inner}>")
        } else {
            inner
        };
    }
    match schema["type"].as_str() {
        Some("array") => format!("Vec<{}>", field_type(doc, &schema["items"])),
        Some("string") => "String".into(),
        Some("boolean") => "bool".into(),
        Some("integer") => "i64".into(),
        Some("number") => "f64".into(),
        Some("null") => "()".into(),
        Some("object") if schema.get("properties").is_none() => {
            let value = match &schema["additionalProperties"] {
                v if v.is_object() => field_type(doc, v),
                Value::Bool(true) | Value::Null => "serde_json::Value".into(),
                _ => panic!("unsupported map {schema}"),
            };
            format!("fleet_cli_core::IndexMap<String,{value}>")
        }
        None if schema.as_object().is_some_and(|m| {
            m.keys()
                .all(|k| matches!(k.as_str(), "title" | "description" | "default"))
        }) =>
        {
            "serde_json::Value".into()
        }
        _ => panic!("unsupported response field {schema}"),
    }
}

pub(super) fn generate(doc: &Value, models: &BTreeMap<String, Value>) -> String {
    let mut code = String::from("#[allow(dead_code)] pub mod models {\n");
    if models.contains_key("ChoreView") {
        code.push_str("#[derive(Clone,Debug,serde::Deserialize,serde::Serialize)] #[serde(untagged)] pub enum Selection { All(String), Names(Vec<String>) }\n");
    }
    for (id, model) in models {
        if model["type"] != "object" {
            continue;
        }
        let rust_name = id.replace('-', "");
        let mut defaults = String::new();
        writeln!(
            code,
            "#[derive(Clone,Debug,serde::Deserialize,serde::Serialize)] pub struct {rust_name} {{"
        )
        .unwrap();
        for (key, field) in model["properties"].as_object().unwrap().iter() {
            let mut ty = field_type(doc, field);
            if !list(&model["required"]).iter().any(|k| name(k) == key)
                && !ty.starts_with("Option<")
            {
                ty = format!("Option<{ty}>");
            }
            // An older daemon omits a field added since: read its schema default.
            if field["x-blizzard-added"] == true {
                let function = format!("default_{rust_name}_{key}");
                writeln!(code, "#[serde(default=\"{function}\")]").unwrap();
                writeln!(
                    defaults,
                    "#[allow(non_snake_case)] fn {function}()->{ty} {{ serde_json::from_str({:?}).expect(\"schema default\") }}",
                    field["default"].to_string()
                )
                .unwrap();
            }
            writeln!(code, "pub r#{key}:{ty},").unwrap();
        }
        code.push_str("}\n");
        code.push_str(&defaults);
    }
    code.push_str("}\n");
    code
}
