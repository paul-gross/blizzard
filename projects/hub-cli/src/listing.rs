use fleet_cli_core::{Answer, Input, output};
pub(crate) use fleet_cli_domain::pagination::Cursor;
use serde_json::Value;

/// Rows asked of one page of chunks: each row is derived from the chunk's facts as the hub answers.
pub(crate) const CHUNK_PAGE: usize = 100;

pub(crate) fn show<T>(i: &Input, answer: Answer<T>, render: impl FnOnce(&T) -> String) -> String {
    show_owned(i, answer, |v| render(&v))
}

pub(crate) fn nonempty(v: &Option<String>) -> Option<&str> {
    v.as_deref().filter(|s| !s.is_empty())
}
pub(crate) fn list<T>(v: &[T], empty: &str, render: impl Fn(&T) -> String) -> String {
    if v.is_empty() {
        return empty.into();
    }
    v.iter().map(render).collect::<Vec<_>>().join("\n")
}

pub(crate) fn show_owned<T>(
    i: &Input,
    answer: Answer<T>,
    render: impl FnOnce(T) -> String,
) -> String {
    if i.has("json") {
        output(&answer.raw)
    } else {
        render(answer.value)
    }
}

pub(crate) fn render<T>(
    i: &Input,
    raw: &Value,
    rows: &[T],
    empty: &str,
    line: impl Fn(&T) -> String,
) -> String {
    if i.has("json") {
        output(raw)
    } else {
        list(rows, empty, line)
    }
}
