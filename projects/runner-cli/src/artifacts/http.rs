use super::Port;
use crate::api::models::{StagedAttachment, WorkerArtifact};
use crate::worker::{lease_base, unreadable};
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
        let mut request = self.0.request("GET", format!("{base}/artifacts/{path}"));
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
            return Err(unreadable(self.0));
        }
        Ok(Published {
            whole: answer.text,
            kind: answer.value.kind,
            content: answer.value.content,
        })
    }
}

pub(super) struct Row {
    pub fields: Map<String, Value>,
    pub bytes: Option<usize>,
}

impl Runner<'_> {
    pub(super) fn staged(&self, lease: &LeaseId) -> Result<Answer<Vec<StagedAttachment>>, Failure> {
        let base = lease_base(lease)?;
        self.0
            .request("GET", format!("{base}/attachments"))
            .decode()
    }

    fn rows<T>(
        &self,
        answer: Answer<Vec<T>>,
        size: impl Fn(&T) -> Option<usize>,
    ) -> Result<Vec<Row>, Failure> {
        let Value::Array(rows) = answer.raw else {
            return Err(unreadable(self.0));
        };
        rows.into_iter()
            .zip(answer.value)
            .map(|(row, item)| {
                // Serde can also decode a positional array as a struct.
                let Value::Object(fields) = row else {
                    return Err(unreadable(self.0));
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
        let mut request = self.0.request("GET", format!("{base}/artifacts"));
        if let Some(scope) = filter.scope {
            request = request.query("scope", scope);
        }
        if filter.all_epochs {
            request = request.query("all_epochs", true);
        }
        let answer = request.decode_compatible::<Vec<WorkerArtifact>>()?;
        self.rows(answer, |a| a.content.as_ref().map(String::len))
    }

    fn staged_entries(&self, lease: &LeaseId) -> Result<Vec<Row>, StagedError<Failure>> {
        let answer = self.staged(lease).map_err(|e| match e {
            Failure::Refusal(_) | Failure::Transport(_) => StagedError::Unavailable(e),
            _ => StagedError::Invalid(e),
        })?;
        self.rows(answer, |a| Some(a.content.len()))
            .map_err(StagedError::Invalid)
    }
}
