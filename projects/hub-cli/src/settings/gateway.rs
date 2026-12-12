use crate::api::models::{
    ConfigApplyResponse, ConfigChangesPage, ConfigDocumentV3WithHistory, HubSettingsChanges,
};
use crate::api::ports::Settings;
use fleet_cli_core::{Answer, Failure};
use fleet_cli_domain::config::{ConfigPort, Export, Format, History, Submission};
use serde_json::Value;

// Warnings are an optional extension, not part of the served ConfigApplyResponse.
#[derive(serde::Deserialize)]
pub(super) struct ApplyAnswer {
    #[serde(flatten)]
    pub(super) applied: ConfigApplyResponse,
    pub(super) warnings: Option<Vec<Value>>,
}

pub(super) enum Page {
    Admin(Answer<HubSettingsChanges>),
    Config(Answer<ConfigChangesPage>),
}

pub(super) struct Gateway<'a>(pub(super) &'a Settings);

impl ConfigPort for Gateway<'_> {
    type Error = Failure;
    type Settings = Value;
    type Applied = Answer<ApplyAnswer>;
    type Document = Value;
    type Page = Page;

    fn submit(&self, document: Submission<Value>, dry_run: bool) -> Result<Self::Applied, Failure> {
        let mut req = match document {
            Submission::AdminSettings(doc) => self
                .0
                .request("POST", "/api/admin/settings/apply")
                .json(doc),
            Submission::Original(format, bytes) => {
                let media = match format {
                    Format::Json => "application/json",
                    Format::Toml => "application/toml",
                    Format::Yaml => "application/yaml",
                };
                self.0
                    .request("POST", "/api/config/apply")
                    .header("Content-Type", media)
                    .body(bytes)
            }
        };
        if dry_run {
            req = req.query("dry_run", "true");
        }
        req.decode::<ApplyAnswer>().map_err(validation)
    }

    fn export(&self, source: Export<'_>) -> Result<Value, Failure> {
        // Re-encoding typed fields could replace omitted values with nulls.
        Ok(match source {
            Export::AdminSettings => {
                self.0
                    .request("GET", "/api/admin/settings/export")
                    .decode::<serde_json::Map<String, Value>>()?
                    .raw
            }
            Export::Configuration { version } => {
                let read = |path: &str| {
                    self.0
                        .request("GET", path)
                        .query("version", version)
                        .decode::<ConfigDocumentV3WithHistory>()
                };
                // Older hubs lack the history-aware route. A coded refusal is final.
                match read("/api/config/export/full") {
                    Err(Failure::Refusal(p))
                        if p.status == 404
                            && !p.raw["type"].is_string()
                            && !p.detail["code"].is_string() =>
                    {
                        read("/api/config/export")
                    }
                    result => result,
                }
                .map_err(validation)?
                .raw
            }
        })
    }

    fn changes(
        &self,
        history: History<'_>,
        before: Option<i64>,
    ) -> Result<(Page, Option<i64>), Failure> {
        let mut req = match history {
            History::AdminSettings => self.0.request("GET", "/api/admin/settings/changes"),
            History::Configuration { kind, key, project } => {
                let mut req = self.0.request("GET", "/api/config/changes");
                for (param, value) in [
                    ("record_kind", kind),
                    ("record_key", key),
                    ("project", project),
                ] {
                    if let Some(value) = value {
                        req = req.query(param, value);
                    }
                }
                req
            }
        };
        if let Some(cursor) = before {
            req = req.query("before", cursor);
        }
        if history == History::AdminSettings {
            let page = req.decode::<HubSettingsChanges>()?;
            let next = page.value.next_before;
            Ok((Page::Admin(page), next))
        } else {
            let page = req.decode::<ConfigChangesPage>()?;
            let next = page.value.next_before;
            Ok((Page::Config(page), next))
        }
    }
}

pub(super) fn validation(e: Failure) -> Failure {
    let Failure::Refusal(p) = &e else {
        return e;
    };
    if p.kind != "config-document-invalid" {
        return e;
    }
    let Some(entries) = p.raw.get("errors").unwrap_or(&p.detail).as_array() else {
        return e;
    };
    let lines = entries
        .iter()
        .filter_map(|r| {
            let msg = r["msg"].as_str()?;
            let mut parts = r["loc"]
                .as_array()
                .into_iter()
                .flatten()
                .map(|part| {
                    part.as_str()
                        .map(str::to_owned)
                        .unwrap_or_else(|| part.to_string())
                })
                .collect::<Vec<_>>();
            if parts.first().is_some_and(|s| s == "body") {
                parts.remove(0);
            }
            let mut line = if parts.is_empty() {
                msg.to_owned()
            } else {
                format!("{}: {msg}", parts.join("."))
            };
            if !r["line"].is_null() {
                line.push_str(&format!(" (line {}, column {})", r["line"], r["column"]));
            }
            Some(line)
        })
        .collect::<Vec<_>>();
    if lines.is_empty() {
        e
    } else {
        Failure::local(lines.join("; "))
    }
}
