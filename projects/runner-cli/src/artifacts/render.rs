use super::{http::Row, request_failure};
use crate::api::models::StagedAttachment;
use fleet_cli_core::{Answer, Failure, output};
use fleet_cli_domain::artifact::{ArtifactName, Entry, GetError, Retrieval};
use serde_json::{Value, json};
use std::io::{self, Write};

pub(super) fn get(
    name: &ArtifactName,
    result: Result<Retrieval, GetError<Failure>>,
) -> Result<String, Failure> {
    let name = name.as_str();
    match result {
        Ok(Retrieval::Whole(text)) => Ok(text),
        Ok(Retrieval::Content(text)) => {
            io::stdout()
                .lock()
                .write_all(text.as_bytes())
                .map_err(|e| Failure::local(format!("artifact get: {e}")))?;
            Ok(String::new())
        }
        // A missing epoch and an unpublished artifact share a status. Neither
        // refusal identifies a staged submission on this route.
        Err(GetError::Read(e)) => Err(request_failure(
            "artifact get",
            &format!("could not read '{name}'"),
            e,
        )),
        Err(GetError::GitCommit) => Err(Failure::local(format!(
            "artifact get: '{name}' is a git-commit artifact — it has no content\u{1e}drop --content to read its ref\u{1f}"
        ))),
        Err(GetError::UnknownWithoutContent(kind)) => Err(Failure::local(format!(
            "artifact get: '{name}' is a '{kind}' artifact, a kind this CLI does not know, and carries no content\u{1e}drop --content to read it whole\u{1f}"
        ))),
    }
}

pub(super) fn list(entries: Vec<Entry<Row>>, content: bool) -> String {
    let rows = entries
        .into_iter()
        .map(|entry| {
            let (mut row, staged) = match entry {
                Entry::Published(row) => (row, false),
                Entry::Staged(row) => (row, true),
            };
            row.fields.insert("staged".into(), json!(staged));
            if !content {
                row.fields.shift_remove("content");
                row.fields.insert("bytes".into(), json!(row.bytes));
            }
            Value::Object(row.fields)
        })
        .collect();
    output(&Value::Array(rows))
}

pub(super) fn staged(answer: Answer<Vec<StagedAttachment>>, content: bool) -> String {
    if content {
        return answer.text;
    }
    let summary = answer
        .value
        .iter()
        .map(|row| json!({"name": row.name, "bytes": row.content.len()}))
        .collect();
    output(&Value::Array(summary))
}
