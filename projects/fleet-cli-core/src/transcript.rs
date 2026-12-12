//! Borrow wire data for the text projection. Folding never mutates JSON.
use std::{borrow::Cow, collections::HashMap};

pub struct Segment<'a> {
    pub id: &'a str,
    pub node: &'a str,
    pub epoch: i64,
    pub generation: i64,
    pub start: i64,
    pub end: i64,
    pub done: bool,
    pub truncated: bool,
    pub bytes: i64,
    pub harness: Option<&'a str>,
    pub received: &'a str,
}

pub struct Turn<'a> {
    pub timestamp: Option<&'a str>,
    pub kind: &'a str,
    pub text: &'a str,
    pub thinking_redacted: bool,
    pub truncated: bool,
    pub tool: Option<Tool<'a>>,
    pub sidechain: Option<Sidechain<'a>>,
}

pub struct Tool<'a> {
    pub id: Option<&'a str>,
    pub patch: bool,
    pub name: &'a str,
    pub input: Cow<'a, str>,
    pub output: Option<&'a str>,
    pub output_truncated: bool,
}

pub struct Sidechain<'a> {
    pub parent: Option<&'a str>,
    pub agent_id: Option<&'a str>,
    pub agent_type: Option<&'a str>,
    pub unlinked: bool,
    pub turns: Vec<Turn<'a>>,
}

fn state(done: bool, truncated: bool) -> String {
    let label = if done { "final" } else { "open" };
    format!("{label}{}", if truncated { "  truncated" } else { "" })
}

pub fn index<'a>(segments: impl Iterator<Item = Segment<'a>>) -> String {
    let rows = segments
        .map(|s| {
            format!(
                "{}  {}  epoch {}  generation {}  turns {}-{}  {}  {} bytes  {}  {}",
                s.id,
                s.node,
                s.epoch,
                s.generation,
                s.start,
                s.end,
                state(s.done, s.truncated),
                s.bytes,
                s.harness.filter(|s| !s.is_empty()).unwrap_or("-"),
                s.received
            )
        })
        .collect::<Vec<_>>();
    if rows.is_empty() {
        "no transcript segments".into()
    } else {
        rows.join("\n")
    }
}

pub fn content(id: &str, done: bool, truncated: bool, turns: Vec<Turn<'_>>) -> String {
    let mut lines = vec![format!("{id}  {}", state(done, truncated))];
    if turns.is_empty() {
        lines.push("no turns".into());
    }
    render(turns, "", &mut lines);
    lines.join("\n")
}

// Index before folding: a patch can precede its call in storage order.
fn fold<'a>(mut turns: Vec<Turn<'a>>) -> impl Iterator<Item = Turn<'a>> {
    let mut calls = HashMap::new();
    for (n, t) in turns.iter().enumerate() {
        if let Some(tool) = &t.tool
            && !tool.patch
            && let Some(id) = tool.id.filter(|s| !s.is_empty())
        {
            calls.entry(id).or_insert(n);
        }
    }
    let mut keep = vec![true; turns.len()];
    for n in 0..turns.len() {
        if let Some(tool) = &turns[n].tool
            && tool.patch
            && let Some(&at) = tool.id.and_then(|id| calls.get(id))
        {
            let (output, cut) = (tool.output, tool.output_truncated);
            let call = turns[at].tool.as_mut().expect("indexed call");
            call.output = output;
            call.output_truncated |= cut;
            keep[n] = false;
            continue;
        }
        if turns[n].kind == "sidechain"
            && let Some(side) = &turns[n].sidechain
            && let Some(&at) = side.parent.and_then(|id| calls.get(id))
            && at != n
            && turns[at]
                .sidechain
                .as_ref()
                .is_none_or(|held| held.agent_id == side.agent_id)
            && let Some(late) = turns[n].sidechain.take()
        {
            match &mut turns[at].sidechain {
                Some(held) => held.turns.extend(late.turns),
                slot => *slot = Some(late),
            }
            keep[n] = false;
        }
    }
    turns
        .into_iter()
        .zip(keep)
        .filter_map(|(t, keep)| keep.then_some(t))
}

fn block(value: &str, indent: &str, lines: &mut Vec<String>) {
    if value.is_empty() {
        lines.push(String::new());
    }
    for line in value.lines() {
        lines.push(if line.is_empty() {
            String::new()
        } else {
            format!("{indent}{line}")
        });
    }
}

fn render(turns: Vec<Turn<'_>>, indent: &str, lines: &mut Vec<String>) {
    let inner = format!("{indent}  ");
    for t in fold(turns) {
        let stamp = t.timestamp.filter(|s| !s.is_empty()).unwrap_or("—");
        let head = format!("{indent}{stamp}  ");
        match (t.kind, t.tool) {
            ("tool", Some(tool)) => {
                let mut line = format!("{head}tool {}", tool.name);
                if !tool.input.is_empty() {
                    line += "  ";
                    if let Some((end, _)) = tool.input.char_indices().nth(300) {
                        line += &tool.input[..end];
                        line.push('…');
                    } else {
                        line += &tool.input;
                    }
                }
                lines.push(line);
                if let Some(output) = tool.output {
                    block(output, &inner, lines);
                } else {
                    lines.push(format!("{inner}running…"));
                }
                if tool.output_truncated {
                    lines.push(format!("{inner}⋯ output truncated"));
                }
                if let Some(side) = t.sidechain {
                    render_side(side, &inner, &format!("{inner}  "), lines);
                }
            }
            ("sidechain", _) => match t.sidechain {
                Some(side) => render_side(side, &head, &inner, lines),
                None => lines.push(format!("{head}sidechain")),
            },
            (kind, _) => {
                let name = if matches!(kind, "thinking" | "env") {
                    kind
                } else {
                    "assistant"
                };
                lines.push(format!("{head}{name}"));
                if kind == "thinking" && t.thinking_redacted {
                    lines.push(format!("{inner}redacted"));
                } else {
                    block(t.text, &inner, lines);
                }
            }
        }
        if t.truncated {
            lines.push(format!("{inner}⋯ truncated"));
        }
    }
}

fn render_side(side: Sidechain<'_>, head: &str, indent: &str, lines: &mut Vec<String>) {
    let who = [side.agent_type, side.agent_id]
        .into_iter()
        .flatten()
        .find(|s| !s.is_empty())
        .unwrap_or("subagent");
    let suffix = if side.unlinked { " · unlinked" } else { "" };
    lines.push(format!("{head}sidechain {who}{suffix}"));
    render(side.turns, indent, lines);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(kind: &'static str, text: &'static str) -> Turn<'static> {
        Turn {
            timestamp: None,
            kind,
            text,
            thinking_redacted: false,
            truncated: false,
            tool: None,
            sidechain: None,
        }
    }

    #[test]
    fn same_agent_appends_but_other_agent_stays_in_place() {
        let side = |agent, text| Turn {
            sidechain: Some(Sidechain {
                parent: Some("call"),
                agent_id: Some(agent),
                agent_type: None,
                unlinked: false,
                turns: vec![row("assistant", text)],
            }),
            ..row("sidechain", "")
        };
        let call = Turn {
            tool: Some(Tool {
                id: Some("call"),
                patch: false,
                name: "run",
                input: "".into(),
                output: Some("ok"),
                output_truncated: false,
            }),
            ..row("tool", "")
        };
        let turns = vec![
            side("a", "first"),
            call,
            side("b", "separate"),
            side("a", "last"),
        ];
        assert_eq!(
            content("id", false, false, turns)
                .lines()
                .collect::<Vec<_>>(),
            [
                "id  open",
                "—  tool run",
                "  ok",
                "  sidechain a",
                "    —  assistant",
                "      first",
                "    —  assistant",
                "      last",
                "—  sidechain b",
                "  —  assistant",
                "    separate",
            ]
        );
    }
}
