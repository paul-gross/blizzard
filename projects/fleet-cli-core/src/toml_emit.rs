//! Settings export follows the table layout and quoted keys of foundation.toml_emit.
use serde_json::{Map, Value};

pub fn toml_document(document: &Value) -> String {
    let mut lines = Vec::new();
    table(
        document.as_object().expect("decoded settings document"),
        "",
        &mut lines,
    );
    lines.join("\n") + "\n"
}

fn key(name: &str) -> String {
    serde_json::to_string(name).expect("string key")
}

fn inline(value: &Value) -> String {
    match value {
        Value::Object(fields) if !fields.is_empty() => {
            let entries = fields
                .iter()
                .map(|(k, v)| format!("{} = {}", key(k), inline(v)))
                .collect::<Vec<_>>();
            format!("{{ {} }}", entries.join(", "))
        }
        Value::Array(items) => format!(
            "[{}]",
            items.iter().map(inline).collect::<Vec<_>>().join(", ")
        ),
        Value::Number(_) => crate::output(value),
        _ => value.to_string(),
    }
}

fn is_tables(value: &Value) -> bool {
    value
        .as_array()
        .is_some_and(|a| !a.is_empty() && a.iter().all(Value::is_object))
}

fn table(fields: &Map<String, Value>, prefix: &str, lines: &mut Vec<String>) {
    // TOML assignments belong to the most recent header, so write scalars first.
    for (name, value) in fields {
        if !value.is_object() && !is_tables(value) {
            lines.push(format!("{} = {}", key(name), inline(value)));
        }
    }
    for (name, value) in fields {
        let entries = match value {
            Value::Object(_) => std::slice::from_ref(value),
            Value::Array(items) if is_tables(value) => items.as_slice(),
            _ => continue,
        };
        let path = format!("{prefix}{}", key(name));
        for entry in entries {
            if !lines.is_empty() {
                lines.push(String::new());
            }
            lines.push(if value.is_array() {
                format!("[[{path}]]")
            } else {
                format!("[{path}]")
            });
            table(
                entry.as_object().expect("table entry"),
                &format!("{path}."),
                lines,
            );
        }
    }
}
