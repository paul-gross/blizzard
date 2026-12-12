use crate::api::models::{
    TranscriptSegmentContentView, TranscriptSegmentIndexView, TurnSegmentViewOutput as Turn,
};
use crate::api::ports::Diagnostics as Port;
use fleet_cli_core::transcript::{self, Segment, Sidechain, Tool};
use fleet_cli_core::{Failure, Input, output, segment};
use serde_json::json;

pub(super) fn read(i: &Input, c: &Port) -> Result<String, Failure> {
    let chunk = segment(i.arg("chunk_id").unwrap_or_default())?;
    let mut path = format!("/api/chunks/{chunk}/transcripts");
    let get = i.command() == "chunk transcript get";
    if get {
        path += &format!("/{}", segment(i.arg("segment_id").unwrap_or_default())?);
    }
    let request = c.request("GET", path);
    if !get {
        let body = request.decode::<TranscriptSegmentIndexView>()?;
        if i.has("json") {
            return Ok(output(&body.raw));
        }
        return Ok(index(&body.value));
    }
    let answer = request.decode::<TranscriptSegmentContentView>()?;
    if i.has("json") {
        return Ok(output(&answer.raw));
    }
    Ok(content(&answer.value))
}
fn index(v: &TranscriptSegmentIndexView) -> String {
    transcript::index(v.segments.iter().map(|s| Segment {
        id: &s.segment_id,
        node: &s.node_id,
        epoch: s.epoch,
        generation: s.spawn_generation,
        start: s.turn_range_start,
        end: s.turn_range_end,
        done: s.r#final,
        truncated: s.truncated,
        bytes: s.byte_count,
        harness: s.harness_id.as_deref(),
        received: &s.received_at,
    }))
}
fn content(v: &TranscriptSegmentContentView) -> String {
    transcript::content(
        &v.segment_id,
        v.r#final,
        v.truncated,
        v.turns.iter().map(turn).collect(),
    )
}
fn turn(t: &Turn) -> transcript::Turn<'_> {
    transcript::Turn {
        kind: &t.kind,
        timestamp: t.timestamp.as_deref(),
        text: &t.text,
        thinking_redacted: t.thinking_redacted,
        truncated: t.truncated,
        tool: t.tool.as_ref().map(|tool| Tool {
            id: tool.tool_use_id.as_deref(),
            patch: tool.output_patch == Some(true),
            name: &tool.name,
            input: if tool.input_shape == "object" {
                output(&json!(tool.input)).into()
            } else {
                tool.input_unparsed.as_deref().unwrap_or_default().into()
            },
            output: tool.output.as_deref(),
            output_truncated: tool.output_truncated,
        }),
        sidechain: t.sidechain.as_ref().map(|side| Sidechain {
            parent: side.parent_tool_use_id.as_deref(),
            agent_id: side.agent_id.as_deref(),
            agent_type: side.agent_type.as_deref(),
            unlinked: side.link == "unlinked",
            turns: side.turns.iter().map(turn).collect(),
        }),
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use crate::api::models::ToolCallSegmentView;

    #[test]
    fn patches_preceding_the_call_fold_once_and_preserve_truncation() {
        let make = |id: &str, patch: bool, output: Option<&str>, truncated: bool| Turn {
            index: 0,
            kind: "tool".into(),
            sidechain: None,
            text: String::new(),
            thinking_redacted: false,
            timestamp: None,
            truncated: false,
            tool: Some(ToolCallSegmentView {
                input: Default::default(),
                input_shape: "object".into(),
                input_unparsed: None,
                input_truncated: None,
                name: "read".into(),
                output: output.map(str::to_owned),
                output_patch: Some(patch),
                output_truncated: truncated,
                tool_use_id: Some(id.into()),
            }),
        };
        let turns = [
            make("a", true, Some("first"), true),
            make("a", false, None, false),
            make("b", true, Some("orphan"), false),
            make("a", true, Some("latest"), false),
            make("a", false, None, false),
        ];
        let text = transcript::content("id", true, false, turns.iter().map(turn).collect());
        let lines = text.lines().skip(1).collect::<Vec<_>>();
        assert_eq!(
            lines,
            [
                "—  tool read  {}",
                "  latest",
                "  ⋯ output truncated",
                "—  tool read  {}",
                "  orphan",
                "—  tool read  {}",
                "  running…"
            ]
        );
    }
}
