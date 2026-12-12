use super::gateway::{ApplyAnswer, Page};
use crate::api::models::FieldChangeView;
use crate::listing::render;
use fleet_cli_core::{Answer, Document, Failure, Input, output, pretty};
use fleet_cli_domain::config::{Export, History};
use serde_json::{Value, json};

fn diff(changes: &[FieldChangeView]) -> String {
    let fields = changes
        .iter()
        .map(|d| d.field.as_str())
        .collect::<Vec<_>>()
        .join(",");
    if fields.is_empty() {
        fields
    } else {
        format!("  {fields}")
    }
}

#[derive(Default)]
pub(super) struct Changes {
    lines: Vec<String>,
    raw_rows: Vec<Value>,
}

impl Changes {
    pub(super) fn append(&mut self, page: Page, json: bool) {
        let mut raw = match page {
            Page::Admin(page) => {
                if !json {
                    self.lines.extend(page.value.changes.iter().map(|r| {
                        format!(
                            "#{}  {}  {}  {}  r{}  {}",
                            r.id, r.recorded_at, r.actor, r.door, r.revision, r.op
                        )
                    }));
                }
                page.raw
            }
            Page::Config(page) => {
                if !json {
                    self.lines.extend(page.value.changes.iter().map(|r| {
                        let record = r
                            .record_label
                            .as_deref()
                            .filter(|s| !s.is_empty())
                            .unwrap_or(&r.record_key);
                        format!(
                            "#{}  {}  {}  {}  {} {record}  r{}  {}{}",
                            r.id,
                            r.recorded_at,
                            r.actor,
                            r.door,
                            r.record_kind,
                            r.revision,
                            r.op,
                            diff(&r.diff)
                        )
                    }));
                }
                page.raw
            }
        };
        if json && let Value::Array(rows) = &mut raw["changes"] {
            self.raw_rows.append(rows);
        }
    }

    pub(super) fn finish(self, history: History<'_>, json: bool) -> String {
        if json {
            output(&json!({"changes":self.raw_rows}))
        } else if !self.lines.is_empty() {
            self.lines.join("\n")
        } else if history == History::AdminSettings {
            "no settings changes yet".into()
        } else {
            "no configuration changes yet".into()
        }
    }
}

pub(super) fn export(i: &Input, source: Export<'_>, doc: Value) -> Result<String, Failure> {
    let encoded = if source == Export::AdminSettings {
        if i.has("json") {
            return Ok(output(&doc));
        }
        toml::to_string(&Document(&doc)).map_err(|e| Failure::local(e.to_string()))?
    } else {
        if i.arg("format") == Some("json") {
            return Ok(pretty(&doc));
        }
        serde_yaml::to_string(&Document(&doc)).map_err(|e| Failure::local(e.to_string()))?
    };
    Ok(encoded.strip_suffix('\n').unwrap_or(&encoded).to_owned())
}

pub(super) fn applied(i: &Input, v: Answer<ApplyAnswer>) -> String {
    for warning in v.value.warnings.into_iter().flatten() {
        match warning {
            Value::String(message) => eprintln!("warning: {message}"),
            other => eprintln!("warning: {other}"),
        }
    }
    render(
        i,
        &v.raw,
        &v.value.applied.outcomes,
        "nothing named in the document",
        |r| format!("{:<9}  {} {}{}", r.op, r.kind, r.key, diff(&r.diff)),
    )
}
