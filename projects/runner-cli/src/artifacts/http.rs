use super::Port;
use crate::api::models::{StagedAttachment, WorkerArtifact};
use crate::worker::lease_base;
use fleet_cli_core::{Answer, Failure, segment};
use fleet_cli_domain::LeaseId;
use fleet_cli_domain::artifact::{
    ArtifactCatalog, ArtifactReader, Filter, Lookup, Published, StagedError,
};
use serde_json::{Map, Value};

pub(super) struct Runner<'a>(pub &'a Port);

impl ArtifactReader for Runner<'_> {
    type Error = Failure;

    fn published(&self, lease: &LeaseId, lookup: &Lookup<'_>) -> Result<Published, Failure> {
        let path = lookup
            .name
            .as_str()
            .split('/')
            .map(|part| {
                if part.is_empty() {
                    Ok(String::new())
                } else {
                    segment(part)
                }
            })
            .collect::<Result<Vec<_>, Failure>>()?
            .join("/");
        let base = lease_base(lease)?;
        let endpoint = format!("{base}/artifacts/{path}");
        let mut request = self.0.request("GET", &endpoint);
        for (key, value) in [
            ("node", lookup.node),
            ("scope", lookup.scope),
            ("epoch", lookup.epoch),
        ] {
            if let Some(value) = value {
                request = request.query(key, value);
            }
        }
        let answer = request.decode_compatible::<WorkerArtifact>()?;
        if !answer.raw.is_object() {
            return Err(self.0.unreadable("GET", &endpoint));
        }
        Ok(Published {
            whole: answer.text,
            kind: answer.value.kind,
            content: answer.value.content,
        })
    }
}

fn staged_path(lease: &LeaseId) -> Result<String, Failure> {
    Ok(format!("{}/attachments", lease_base(lease)?))
}

pub(super) struct Row {
    pub fields: Map<String, Value>,
    pub bytes: Option<usize>,
}

impl Runner<'_> {
    pub(super) fn staged(&self, lease: &LeaseId) -> Result<Answer<Vec<StagedAttachment>>, Failure> {
        self.0.request("GET", staged_path(lease)?).decode()
    }

    fn rows<T>(
        &self,
        path: &str,
        answer: Answer<Vec<T>>,
        size: impl Fn(&T) -> Option<usize>,
    ) -> Result<Vec<Row>, Failure> {
        let Value::Array(rows) = answer.raw else {
            return Err(self.0.unreadable("GET", path));
        };
        rows.into_iter()
            .zip(answer.value)
            .map(|(row, item)| {
                // Serde can also decode a positional array as a struct.
                let Value::Object(fields) = row else {
                    return Err(self.0.unreadable("GET", path));
                };
                Ok(Row {
                    fields,
                    bytes: size(&item),
                })
            })
            .collect()
    }
}

impl ArtifactCatalog for Runner<'_> {
    type Entry = Row;
    type Error = Failure;

    fn published_entries(&self, lease: &LeaseId, filter: &Filter<'_>) -> Result<Vec<Row>, Failure> {
        let base = lease_base(lease)?;
        let path = format!("{base}/artifacts");
        let mut request = self.0.request("GET", &path);
        if let Some(scope) = filter.scope {
            request = request.query("scope", scope);
        }
        if filter.all_epochs {
            request = request.query("all_epochs", true);
        }
        let answer = request.decode_compatible::<Vec<WorkerArtifact>>()?;
        self.rows(&path, answer, |a| a.content.as_ref().map(String::len))
    }

    fn staged_entries(&self, lease: &LeaseId) -> Result<Vec<Row>, StagedError<Failure>> {
        let answer = self.staged(lease).map_err(|e| match e {
            Failure::Refusal(_) | Failure::Transport(_) => StagedError::Unavailable(e),
            _ => StagedError::Invalid(e),
        })?;
        let path = staged_path(lease).map_err(StagedError::Invalid)?;
        self.rows(&path, answer, |a| Some(a.content.len()))
            .map_err(StagedError::Invalid)
    }
}
