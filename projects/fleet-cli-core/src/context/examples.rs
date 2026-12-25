//! Holds marked command examples in topic Markdown to a role's exported grammar.
//! Validation reads command metadata only: no handler, callback or transport is reachable.
use crate::Failure;
use crate::Input;
use crate::grammar::{Action, CONTEXT, Catalog, parse};
use std::ffi::OsString;

#[derive(Debug, PartialEq)]
pub enum ExampleMode {
    SyntaxOnly,
    ReadOnlyFixture,
}

#[derive(Debug)]
pub struct CommandExample {
    pub topic: String,
    pub argv: Vec<String>,
    pub mode: ExampleMode,
}

const MARKER: &str = "<!-- context-example: ";

/// Split one command line into argv without a shell; anything a shell would interpret
/// beyond quoting is refused.
pub fn tokenize(line: &str) -> Result<Vec<String>, String> {
    let mut argv = Vec::new();
    let mut word: Option<String> = None;
    let mut chars = line.chars();
    while let Some(c) = chars.next() {
        match c {
            ' ' | '\t' => argv.extend(word.take()),
            '\'' => {
                let w = word.get_or_insert_with(String::new);
                loop {
                    match chars.next() {
                        Some('\'') => break,
                        Some(c) => w.push(c),
                        None => return Err("unterminated single quote".into()),
                    }
                }
            }
            '"' => {
                let w = word.get_or_insert_with(String::new);
                loop {
                    match chars.next() {
                        Some('"') => break,
                        Some('$' | '`') => return Err("substitution inside double quotes".into()),
                        Some('\\') => w.push(chars.next().ok_or("dangling escape")?),
                        Some(c) => w.push(c),
                        None => return Err("unterminated double quote".into()),
                    }
                }
            }
            '\\' => word
                .get_or_insert_with(String::new)
                .push(chars.next().ok_or("dangling escape")?),
            // `<name>` is a sample value; any other angle bracket is a redirection.
            '<' => {
                let mut name = String::new();
                let closed = loop {
                    match chars.next() {
                        Some('>') => break true,
                        Some(c @ ('a'..='z' | '0'..='9' | '-')) => name.push(c),
                        _ => break false,
                    }
                };
                if !closed || !name.starts_with(|c: char| c.is_ascii_lowercase()) {
                    return Err("shell redirection is not a single command".into());
                }
                word.get_or_insert_with(String::new)
                    .push_str(&format!("<{name}>"));
            }
            // Inside a word, as `tracker#42`, a shell reads `#` as itself.
            '#' if word.is_some() => word.get_or_insert_with(String::new).push(c),
            '|' | '&' | ';' | '>' | '(' | ')' | '$' | '`' | '#' | '*' | '?' | '~' | '{' => {
                return Err(format!("shell syntax `{c}` is not a single command"));
            }
            c => word.get_or_insert_with(String::new).push(c),
        }
    }
    argv.extend(word);
    Ok(argv)
}

/// Every marked example in a topic body, in authored order. A marker must head the
/// fenced `sh` block that holds exactly one command line.
pub fn extract(topic: &str, body: &str) -> Result<Vec<CommandExample>, String> {
    let mut found = Vec::new();
    let mut lines = body.lines();
    while let Some(line) = lines.next() {
        let Some(rest) = line.trim().strip_prefix(MARKER) else {
            continue;
        };
        let mode = match rest.strip_suffix(" -->") {
            Some("syntax-only") => ExampleMode::SyntaxOnly,
            Some("read-only-fixture") => ExampleMode::ReadOnlyFixture,
            _ => return Err(format!("{topic}: unknown example marker `{line}`")),
        };
        let fence = lines.by_ref().find(|l| !l.trim().is_empty());
        if fence.map(str::trim) != Some("```sh") {
            return Err(format!(
                "{topic}: an example marker must precede a ```sh block"
            ));
        }
        let mut commands = Vec::new();
        for l in lines.by_ref() {
            if l.trim() == "```" {
                break;
            }
            if !l.trim().is_empty() {
                commands.push(l);
            }
        }
        let [command] = commands[..] else {
            return Err(format!("{topic}: a marked block holds exactly one command"));
        };
        let argv = tokenize(command).map_err(|e| format!("{topic}: `{command}`: {e}"))?;
        found.push(CommandExample {
            topic: topic.to_owned(),
            argv,
            mode,
        });
    }
    Ok(found)
}

/// The role an example names and how many leading words spell its invocation.
pub fn example_role(argv: &[String]) -> Option<(&'static str, usize)> {
    match argv {
        [w, r, ..] if w == "winter" && r == "hub" => Some(("hub", 2)),
        [w, r, ..] if w == "winter" && r == "runner" => Some(("runner", 2)),
        [w, ..] if w == "winter-hub" => Some(("hub", 1)),
        [w, ..] if w == "winter-runner" => Some(("runner", 1)),
        _ => None,
    }
}

/// Resolve the example's command path and parse its arguments against `grammar`, the
/// metadata of the role the example names.
pub fn validate_example_surface(
    example: &CommandExample,
    grammar: &Catalog,
) -> Result<(), Failure> {
    let (_, skip) = example_role(&example.argv).ok_or_else(|| {
        Failure::usage(format!(
            "{}: `{}` names no Fleet client role",
            example.topic,
            example.argv.join(" ")
        ))
    })?;
    let mut words = example.argv[skip..].iter();
    let mut path = String::new();
    let command = loop {
        let Some(word) = words.next() else {
            return Err(Failure::usage(format!("incomplete command '{path}'")));
        };
        let root = if path.is_empty() {
            String::new()
        } else {
            format!("{path} ")
        };
        path = format!("{root}{word}");
        if let Some(c) = grammar.get(&path) {
            break c;
        }
        if let Some(c) = grammar.get(&format!("{root}get"))
            && c.aliases.iter().any(|a| a == word)
        {
            break c;
        }
        if !grammar.keys().any(|k| k.starts_with(&format!("{path} "))) {
            return Err(Failure::usage(format!("unknown command '{word}'")));
        }
    };
    if path == CONTEXT && example.mode == ExampleMode::ReadOnlyFixture {
        return Err(Failure::usage("context reads need no fixture"));
    }
    let args = words.map(OsString::from).collect();
    match parse(&mut Input::default(), command, args)? {
        Action::Run | Action::Help => Ok(()),
    }
}
