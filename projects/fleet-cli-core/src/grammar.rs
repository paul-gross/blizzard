use super::{Failure, Input, context, quote, setting_names, trace};
use serde::Deserialize;
use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::ffi::{OsStr, OsString};
use std::io::{self, Write};
use std::ops::Deref;
use std::os::unix::ffi::OsStrExt;
use std::process::ExitCode;

/// The commands a role registers, by path, and the groups that list them.
pub(crate) struct Catalog {
    commands: BTreeMap<String, Command>,
    groups: BTreeMap<String, Group>,
}

impl Deref for Catalog {
    type Target = BTreeMap<String, Command>;
    fn deref(&self) -> &Self::Target {
        &self.commands
    }
}

/// A root or group: the line that describes it and how its listing places each command.
#[derive(Deserialize, Default)]
#[serde(default, deny_unknown_fields)]
pub(crate) struct Group {
    summary: String,
    headings: Vec<Heading>,
    commands: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Heading {
    name: String,
    commands: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CatalogFile {
    groups: BTreeMap<String, Group>,
    commands: BTreeMap<String, Command>,
}

/// The client-local commands both roles register; they never reach a role handler.
pub(crate) const CONTEXT: &str = "context";
const HELP: &str = "help";
const CONTEXT_GRAMMAR: &str = r#"{
  "summary": "Read built-in guides by topic",
  "area": "context",
  "help": "Print a guide from this client's offline usage guide as Markdown. Without a topic, print the guide's index; with 'topics', list every guide and when to read it.",
  "params": [{"key": "topic", "meta": "TOPIC", "argument": true, "help": "The guide to print, such as variables or work/prepare, or topics to list them all"}],
  "examples": ["winter hub context topics", "winter hub context work/prepare"]
}"#;
const HELP_GRAMMAR: &str = r#"{
  "summary": "Show the help of a command",
  "area": "help",
  "help": "Print the help of COMMAND; without COMMAND, this client's help.",
  "params": [{"key": "command", "meta": "COMMAND", "argument": true, "nargs": -1, "help": "The words of the command, such as chunk ingest"}],
  "examples": ["winter hub help"]
}"#;
/// The widest a line of a group's listing may be.
const LISTING_COLUMNS: usize = 80;
/// The widest a line of a command's help may be, whatever the terminal.
const HELP_COLUMNS: usize = 100;
/// The description column past which a table prints each description under its label.
const NEXT_LINE_COLUMN: usize = 40;
/// Options whose description is fixed across every Winter tool.
const FIXED_DESCRIPTIONS: [(&str, &[&str]); 3] = [
    (
        "json",
        &[
            "Print the result as one JSON document",
            "Print each event as one line of JSON",
        ],
    ),
    ("dry-run", &["Report what would change, and change nothing"]),
    ("yes", &["Skip the confirmation prompt"]),
];

/// A role's exported command metadata plus the shared local commands.
pub(crate) fn load(grammar: &str) -> Catalog {
    try_load(grammar).unwrap_or_else(|why| panic!("invalid embedded command catalog: {why}"))
}

pub(crate) fn try_load(grammar: &str) -> Result<Catalog, String> {
    let file: CatalogFile = serde_json::from_str(grammar).map_err(|e| e.to_string())?;
    let mut catalog = Catalog {
        commands: file.commands,
        groups: file.groups,
    };
    for (name, local) in [(HELP, HELP_GRAMMAR), (CONTEXT, CONTEXT_GRAMMAR)] {
        let local = serde_json::from_str(local).expect("local command grammar");
        if catalog.commands.insert(name.into(), local).is_some() {
            return Err(format!("a role command shadows the local {name} command"));
        }
    }
    let root = catalog
        .groups
        .get_mut("")
        .ok_or("the root has no group entry")?;
    if root.headings.is_empty() {
        return Err("the root lists its commands under no heading".into());
    }
    root.headings.push(Heading {
        name: "Help".into(),
        commands: vec![HELP.into(), CONTEXT.into()],
    });
    catalog.validate()?;
    Ok(catalog)
}

impl Catalog {
    /// The visible commands and groups directly under `group`, `""` being the root.
    fn children(&self, group: &str) -> BTreeSet<&str> {
        let prefix = if group.is_empty() {
            String::new()
        } else {
            format!("{group} ")
        };
        self.commands
            .iter()
            .filter(|(_, c)| !c.hidden)
            .filter_map(|(k, _)| k.strip_prefix(&prefix)?.split_whitespace().next())
            .collect()
    }

    fn path(group: &str, name: &str) -> String {
        if group.is_empty() {
            name.into()
        } else {
            format!("{group} {name}")
        }
    }

    /// The line a listing shows for `path`: a command's summary, else its group's.
    fn summary(&self, path: &str) -> &str {
        match self.commands.get(path) {
            Some(c) => &c.summary,
            None => self.groups.get(path).map_or("", |g| &g.summary),
        }
    }

    fn validate(&self) -> Result<(), String> {
        for (path, command) in &self.commands {
            if !command.hidden {
                check_summary(&format!("command '{path}'"), &command.summary)?;
                command.validate(path)?;
            }
        }
        let mut groups = BTreeSet::from([String::new()]);
        for path in self
            .commands
            .iter()
            .filter(|(_, c)| !c.hidden)
            .map(|(k, _)| k)
        {
            let words: Vec<_> = path.split(' ').collect();
            for end in 1..words.len() {
                groups.insert(words[..end].join(" "));
            }
        }
        for path in self.groups.keys() {
            if !groups.contains(path) {
                return Err(format!("group '{path}' has no visible command"));
            }
        }
        for group in &groups {
            let label = if group.is_empty() {
                "the root".to_owned()
            } else {
                format!("group '{group}'")
            };
            let entry = self
                .groups
                .get(group)
                .ok_or_else(|| format!("{label} has no group entry"))?;
            check_summary(&label, &entry.summary)?;
            if entry.headings.is_empty() == entry.commands.is_empty() {
                return Err(format!("{label} needs either headings or commands"));
            }
            let mut placed = BTreeSet::new();
            for heading in &entry.headings {
                if heading.name.is_empty() || heading.commands.is_empty() {
                    return Err(format!("{label} has an unnamed or empty heading"));
                }
            }
            let names = entry
                .headings
                .iter()
                .flat_map(|h| &h.commands)
                .chain(&entry.commands);
            let children = self.children(group);
            for name in names {
                if !children.contains(name.as_str()) {
                    return Err(format!(
                        "{label} lists '{name}', which names no visible command"
                    ));
                }
                if !placed.insert(name.as_str()) {
                    return Err(format!("{label} lists '{name}' twice"));
                }
            }
            if let Some(name) = children.difference(&placed).next() {
                return Err(format!("{label} does not place its command '{name}'"));
            }
            let width = placed.iter().map(|n| n.chars().count()).max().unwrap_or(0);
            for name in placed {
                let path = Self::path(group, name);
                let columns = 2 + width + 2 + self.summary(&path).chars().count();
                if columns > LISTING_COLUMNS {
                    return Err(format!(
                        "the listing line of '{path}' is {columns} columns, over {LISTING_COLUMNS}"
                    ));
                }
            }
        }
        Ok(())
    }

    /// The names a mistyped word under `group` may have meant: its visible commands.
    fn spellings(&self, group: &str) -> Vec<String> {
        self.children(group).into_iter().map(String::from).collect()
    }

    /// The help of a root or group: its summary, usage, listing and options.
    fn group_help(&self, group: &str, prefix: &str) -> String {
        let entry = &self.groups[group];
        let mut sections = Vec::new();
        if entry.headings.is_empty() {
            sections.push(("Commands", &entry.commands));
        }
        sections.extend(
            entry
                .headings
                .iter()
                .map(|h| (h.name.as_str(), &h.commands)),
        );
        let width = sections
            .iter()
            .flat_map(|(_, names)| names.iter())
            .map(|n| n.chars().count())
            .max()
            .unwrap_or(0);
        let mut text = format!("{}\n\nUsage: {prefix} [OPTIONS] <COMMAND>\n", entry.summary);
        for (heading, names) in sections {
            text.push_str(&format!("\n{heading}:\n"));
            for name in names {
                let summary = self.summary(&Self::path(group, name));
                text.push_str(&format!("  {name:<width$}  {summary}\n"));
            }
        }
        if group.is_empty() {
            text.push_str(
                "\nOptions:\n  -h, --help     Print help\n  -V, --version  Print version\n",
            );
            text.push_str(&format!(
                "\nRun '{prefix} <COMMAND> --help' for a command's details."
            ));
        } else {
            text.push_str("\nOptions:\n  -h, --help  Print help");
        }
        text
    }
}

/// A summary is one capitalized line with no final period.
fn check_summary(label: &str, summary: &str) -> Result<(), String> {
    if summary.is_empty() {
        return Err(format!("{label} has no summary"));
    }
    if !summary.starts_with(|c: char| c.is_uppercase())
        || summary.ends_with('.')
        || summary.contains(['\n', '`', '*'])
    {
        return Err(format!(
            "{label}'s summary must be one capitalized line with no final period or markup"
        ));
    }
    Ok(())
}

/// A description is one capitalized line with no final period.
fn check_description(label: &str, text: &str) -> Result<(), String> {
    if !text.starts_with(|c: char| c.is_uppercase()) || text.ends_with('.') || text.contains('\n') {
        return Err(format!(
            "{label}'s description must be one capitalized line with no final period"
        ));
    }
    Ok(())
}

/// Wrap `text` greedily at spaces into lines of at most `width` columns; a word wider
/// than `width` is cut into pieces that fit.
fn wrap(text: &str, width: usize) -> Vec<String> {
    let mut lines = Vec::new();
    let mut line = String::new();
    let words = text.split_whitespace().flat_map(|word| {
        let chars: Vec<char> = word.chars().collect();
        chars
            .chunks(width.max(1))
            .map(|piece| piece.iter().collect::<String>())
            .collect::<Vec<_>>()
    });
    for word in words {
        let word = word.as_str();
        if !line.is_empty() && line.chars().count() + 1 + word.chars().count() > width {
            lines.push(std::mem::take(&mut line));
        }
        if !line.is_empty() {
            line.push(' ');
        }
        line.push_str(word);
    }
    if !line.is_empty() {
        lines.push(line);
    }
    lines
}

/// Stands for the space after a note's colon, so `[env: NAME]` wraps as one word.
const NOTE_SPACE: char = '\u{e000}';

/// One labelled table, as `Options:`, with each description wrapped beside its label, or
/// under it when the labels are too wide to leave the descriptions room.
fn table(heading: &str, rows: &[(String, String)]) -> String {
    let width = rows
        .iter()
        .map(|(l, _)| l.chars().count())
        .max()
        .unwrap_or(0);
    let column = 2 + width + 2;
    let mut text = format!("{heading}:");
    for (label, detail) in rows {
        if column > NEXT_LINE_COLUMN {
            text.push_str(&format!("\n  {label}"));
            for line in wrap(detail, HELP_COLUMNS - 10) {
                let line = line.replace(NOTE_SPACE, " ");
                text.push_str(&format!("\n{:10}{line}", ""));
            }
            continue;
        }
        let lines: Vec<_> = wrap(detail, HELP_COLUMNS - column)
            .iter()
            .map(|l| l.replace(NOTE_SPACE, " "))
            .collect();
        let first = lines.first().map_or("", String::as_str);
        text.push_str(format!("\n  {label:<width$}  {first}").trim_end());
        for line in lines.iter().skip(1) {
            text.push_str(&format!("\n{:column$}{line}", ""));
        }
    }
    text
}

/// Up to three of `names` close to the mistyped `given`, as a `tip:` line, or nothing.
pub(crate) fn suggest<S: AsRef<str>>(given: &str, names: impl IntoIterator<Item = S>) -> String {
    let given: Vec<char> = given.chars().collect();
    let mut close: Vec<(usize, String)> = names
        .into_iter()
        .filter_map(|name| {
            let name = name.as_ref();
            let other: Vec<char> = name.chars().collect();
            let distance = edit_distance(&given, &other);
            let allowed = given.len().max(other.len()) / 3;
            (distance > 0 && distance <= allowed).then(|| (distance, name.to_owned()))
        })
        .collect();
    close.sort();
    close.dedup_by(|a, b| a.1 == b.1);
    let names: Vec<String> = close
        .into_iter()
        .take(3)
        .map(|(_, n)| format!("'{n}'"))
        .collect();
    match names.as_slice() {
        [] => String::new(),
        [one] => format!("\u{1e}did you mean {one}?\u{1f}"),
        [init @ .., last] => format!("\u{1e}did you mean {} or {last}?\u{1f}", init.join(", ")),
    }
}

/// The Levenshtein distance, counting a swap of two neighbours as one edit.
fn edit_distance(a: &[char], b: &[char]) -> usize {
    let mut rows = vec![vec![0; b.len() + 1]; a.len() + 1];
    for (i, row) in rows.iter_mut().enumerate() {
        row[0] = i;
    }
    rows[0] = (0..=b.len()).collect();
    for i in 1..=a.len() {
        for j in 1..=b.len() {
            let cost = usize::from(a[i - 1] != b[j - 1]);
            let mut best = (rows[i - 1][j] + 1)
                .min(rows[i][j - 1] + 1)
                .min(rows[i - 1][j - 1] + cost);
            if i > 1 && j > 1 && a[i - 1] == b[j - 2] && a[i - 2] == b[j - 1] {
                best = best.min(rows[i - 2][j - 2] + 1);
            }
            rows[i][j] = best;
        }
    }
    rows[a.len()][b.len()]
}

#[derive(Deserialize, Default)]
#[serde(default)]
pub(crate) struct Command {
    summary: String,
    area: String,
    help: String,
    pub(crate) hidden: bool,
    pub(crate) aliases: Vec<String>,
    pub(crate) params: Vec<Param>,
    /// Command lines that show the command in use, printed under `Examples:`. Each is
    /// spelled `winter <role> ...` and printed under the name the client was invoked by.
    pub(crate) examples: Vec<String>,
    /// The `context` topic that guides the command's use.
    guide: Option<String>,
}

impl Command {
    /// Whether `text` names a default or a variable, which the table prints instead.
    fn names_derived(&self, text: &str) -> bool {
        let lower = text.to_lowercase();
        [
            "(default",
            "default:",
            "defaults to",
            "default is",
            "by default",
        ]
        .iter()
        .any(|phrase| lower.contains(phrase))
            || ["when omitted", "when unset", "when unstated"]
                .iter()
                .any(|phrase| {
                    lower.match_indices(phrase).any(|(at, _)| {
                        lower[..at].split_whitespace().last().is_some_and(|word| {
                            word.trim_start_matches('(')
                                .starts_with(|c: char| c.is_ascii_digit())
                        })
                    })
                })
            || text
                .split(|c: char| !(c.is_alphanumeric() || c == '_' || c == '$'))
                .any(|word| {
                    word.starts_with('$')
                        || self.params.iter().any(|q| {
                            q.env.as_deref() == Some(word) || q.shown_env.as_deref() == Some(word)
                        })
                })
    }

    /// Every visible option has a description, and none repeats what the table prints.
    fn validate(&self, path: &str) -> Result<(), String> {
        if self.names_derived(&self.help) {
            return Err(format!(
                "command '{path}''s description names a default or a variable, which the table prints"
            ));
        }
        for p in self.params.iter().filter(|p| !p.hidden) {
            let label = format!("command '{path}' parameter '{}'", p.key);
            if p.help.is_empty() {
                if p.argument {
                    continue;
                }
                return Err(format!("{label} has no description"));
            }
            check_description(&label, &p.help)?;
            if let Some((_, fixed)) = FIXED_DESCRIPTIONS
                .iter()
                .find(|(key, _)| !p.argument && *key == p.key)
                && !fixed.contains(&p.help.as_str())
            {
                return Err(format!("{label} must read '{}'", fixed.join("' or '")));
            }
            if p.meta.as_deref().is_some_and(|m| {
                !m.chars()
                    .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || "_=- ".contains(c))
            }) {
                return Err(format!(
                    "{label}'s value name must be bare capitals, which the help brackets"
                ));
            }
            if p.default.is_some() && p.shown_default.is_some() {
                return Err(format!("{label} has both a default and a shown default"));
            }
            if p.env.is_some() && p.shown_env.is_some() {
                return Err(format!("{label} has both a variable and a shown variable"));
            }
            if self.names_derived(&p.help) {
                return Err(format!(
                    "{label}'s description names a default or a variable, which the table prints"
                ));
            }
        }
        for example in &self.examples {
            if 2 + example.chars().count() > HELP_COLUMNS {
                return Err(format!(
                    "command '{path}' has an example over {HELP_COLUMNS} columns"
                ));
            }
        }
        if let Some(guide) = &self.guide
            && !context::valid_topic_path(guide)
        {
            return Err(format!(
                "command '{path}' points at the guide '{guide}', no topic address"
            ));
        }
        Ok(())
    }
}

#[derive(Deserialize, Default)]
#[serde(default)]
pub(crate) struct Param {
    key: String,
    dest: Option<String>,
    kind: String,
    pub(crate) argument: bool,
    flag: bool,
    required: bool,
    multiple: bool,
    hidden: bool,
    choices: Vec<String>,
    secondary: Vec<String>,
    /// Further primary spellings of an option, as Click's `--repo, --repository`.
    aliases: Vec<String>,
    nargs: i32,
    /// Whether the option chooses where the command acts: printed under `Target options:`.
    target: bool,
    env: Option<String>,
    default: Option<String>,
    /// A default applied outside the parser — by the hub, or by the handler — printed in help
    /// and never filled in: the value stays absent unless given.
    shown_default: Option<String>,
    /// A variable the handler reads for the option, printed in help and never read by the parser.
    shown_env: Option<String>,
    meta: Option<String>,
    min: Option<i64>,
    max: Option<i64>,
    help: String,
}

impl Param {
    /// The value's name: `NAME` in capitals.
    fn name(&self) -> String {
        self.meta
            .clone()
            .unwrap_or_else(|| self.key.replace('-', "_").to_uppercase())
    }
    /// An option's value: `<NAME>`, or one `<NAME>` per value it takes.
    fn value(&self) -> String {
        let name = self.name();
        if self.nargs > 1 {
            let names: Vec<_> = name.split_whitespace().map(|n| format!("<{n}>")).collect();
            return names.join(" ");
        }
        format!("<{name}>")
    }
    /// How an argument shows in usage: `<NAME>`, `[NAME]` when optional, `...` when it repeats.
    fn usage(&self) -> String {
        let name = self.name();
        let mut shown = if self.required {
            format!("<{name}>")
        } else {
            format!("[{name}]")
        };
        if self.nargs == -1 {
            shown.push_str("...");
        }
        shown
    }
    /// How a refusal names the parameter: `<NAME>` for an argument, else its option.
    fn label(&self) -> String {
        if self.argument {
            format!("<{}>", self.name())
        } else {
            format!("--{}", self.key)
        }
    }
    /// Every spelling that names the option on a command line.
    fn spellings(&self) -> impl Iterator<Item = String> + '_ {
        std::iter::once(format!("--{}", self.key))
            .chain(self.aliases.iter().cloned())
            .chain(self.secondary.iter().cloned())
    }
    /// A table row: the parameter's spellings and value, and its description followed by
    /// what the program derives — its variable, default and possible values.
    fn row(&self) -> (String, String) {
        let label = if self.argument {
            self.usage()
        } else {
            let mut label = format!("    --{}", self.key);
            for alias in &self.aliases {
                label.push_str(&format!(", {alias}"))
            }
            for other in &self.secondary {
                label.push_str(&format!(" / {other}"))
            }
            if !self.flag {
                label.push_str(&format!(" {}", self.value()));
                if self.multiple {
                    label.push_str("...");
                }
            }
            label
        };
        let mut detail = vec![self.help.clone()];
        if let Some(env) = self.env.as_ref().or(self.shown_env.as_ref()) {
            detail.push(format!("[env:{NOTE_SPACE}{env}]"));
        }
        if let Some(default) = self
            .default
            .as_ref()
            .or(self.shown_default.as_ref())
            .filter(|d| !d.is_empty())
        {
            detail.push(format!("[default:{NOTE_SPACE}{default}]"));
        }
        if !self.choices.is_empty() {
            detail.push(format!("[possible values: {}]", self.choices.join(", ")));
        }
        (label, detail.join(" ").trim().to_owned())
    }
    fn check(&self, raw: &mut OsString) -> Result<(), Failure> {
        if self.kind == "file" || matches!(self.key.as_str(), "dir" | "directory") {
            return Ok(());
        }
        let label = self.label();
        let s = raw.to_str().ok_or_else(|| {
            Failure::usage(format!("invalid value for '{label}': not valid UTF-8"))
        })?;
        let bad = |why: String| {
            Failure::usage(format!("invalid value {} for '{label}': {why}", quote(s)))
        };
        if !self.choices.is_empty() && !self.choices.iter().any(|x| x == s) {
            return Err(bad(format!(
                "not one of '{}'{}",
                self.choices.join("', '"),
                suggest(s, &self.choices)
            )));
        }
        if self.kind == "float" && float(s).is_none() {
            return Err(bad("not a number".into()));
        }
        if self.kind.starts_with("integer") {
            let n = integer(s).ok_or_else(|| bad("not a whole number".into()))?;
            if self.min.is_some_and(|min| n < min) || self.max.is_some_and(|max| n > max) {
                let range = match (self.min, self.max) {
                    (Some(l), Some(h)) => format!("{l}<=x<={h}"),
                    (Some(l), None) => format!("x>={l}"),
                    (None, Some(h)) => format!("x<={h}"),
                    _ => unreachable!(),
                };
                return Err(bad(format!("not in the range {range}")));
            }
            *raw = n.to_string().into();
        }
        Ok(())
    }
}

// Click delegates to Python int(): decimal scripts may mix, and a single
// underscore may separate digits, but cannot touch the sign or either end.
fn integer(raw: &str) -> Option<i64> {
    use icu_properties::{CodePointMapData, props::GeneralCategory};
    let raw = raw.trim();
    if raw.is_ascii() && !raw.contains('_') {
        return raw.parse().ok();
    }
    let categories = CodePointMapData::<GeneralCategory>::new();
    let mut normalized = String::new();
    let mut after_digit = false;
    for (index, c) in raw.char_indices() {
        match c {
            '+' | '-' if index == 0 => normalized.push(c),
            '_' if after_digit => after_digit = false,
            _ if categories.get(c) == GeneralCategory::DecimalNumber => {
                // Unicode Nd sets are contiguous runs of 0..9; adjacent
                // mathematical alphabets share one category range.
                let mut start = c as u32;
                while categories.get32(start - 1) == GeneralCategory::DecimalNumber {
                    start -= 1;
                }
                normalized.push(char::from_digit((c as u32 - start) % 10, 10)?);
                after_digit = true;
            }
            _ => return None,
        }
    }
    after_digit.then(|| normalized.parse().ok()).flatten()
}

/// A finite plain decimal, surrounding whitespace allowed: no digit separators or base prefixes.
pub fn float(raw: &str) -> Option<f64> {
    raw.trim().parse::<f64>().ok().filter(|n| n.is_finite())
}

/// The usage line: required options and every argument, wrapped under its first word
/// when it passes the width.
fn usage(prefix: &str, command: &Command) -> String {
    let mut words = vec![format!("Usage: {prefix} [OPTIONS]")];
    for p in command
        .params
        .iter()
        .filter(|p| !p.hidden && !p.argument && p.required)
    {
        words.push(if p.flag {
            format!("--{}", p.key)
        } else {
            format!(
                "--{} {}{}",
                p.key,
                p.value(),
                if p.multiple { "..." } else { "" }
            )
        });
    }
    for p in command.params.iter().filter(|p| p.argument && !p.hidden) {
        words.push(p.usage());
    }
    let indent = " ".repeat("Usage: ".len());
    let mut lines = vec![words.remove(0)];
    for word in words {
        let line = lines.last_mut().expect("a first line");
        if line.chars().count() + 1 + word.chars().count() > HELP_COLUMNS {
            lines.push(format!("{indent}{word}"));
        } else {
            line.push(' ');
            line.push_str(&word);
        }
    }
    lines.join("\n")
}

fn emit(mut out: impl Write, text: &str) -> Result<(), Failure> {
    writeln!(out, "{text}")
        .and_then(|_| out.flush())
        .map_err(|_| Failure::exit(1))
}

/// A command's help, in its fixed order: summary, description, usage, arguments, options,
/// target options, examples and the guide to read. A part with nothing in it is left out.
fn help(prefix: &str, root: &str, command: &Command) -> String {
    let mut parts = Vec::new();
    if !command.summary.is_empty() {
        parts.push(command.summary.clone());
    }
    for paragraph in command.help.split("\n\n") {
        let lines = wrap(paragraph, HELP_COLUMNS);
        if !lines.is_empty() {
            parts.push(lines.join("\n"));
        }
    }
    parts.push(usage(prefix, command));
    let visible = || command.params.iter().filter(|p| !p.hidden);
    let arguments: Vec<_> = visible().filter(|p| p.argument).map(Param::row).collect();
    if !arguments.is_empty() {
        parts.push(table("Arguments", &arguments));
    }
    let mut options: Vec<_> = visible()
        .filter(|p| !p.argument && !p.target)
        .map(Param::row)
        .collect();
    options.push(("-h, --help".into(), "Print help".into()));
    parts.push(table("Options", &options));
    let targets: Vec<_> = visible()
        .filter(|p| !p.argument && p.target)
        .map(Param::row)
        .collect();
    if !targets.is_empty() {
        parts.push(table("Target options", &targets));
    }
    if !command.examples.is_empty() {
        // An example is spelled `winter <role> ...`; it prints under the invoking name.
        let lines: Vec<_> = command
            .examples
            .iter()
            .map(|e| match e.splitn(3, ' ').collect::<Vec<_>>()[..] {
                ["winter", _, rest] => format!("  {root} {rest}"),
                _ => format!("  {e}"),
            })
            .collect();
        parts.push(format!("Examples:\n{}", lines.join("\n")));
    }
    if let Some(guide) = &command.guide {
        parts.push(format!("For guidance, run '{root} {CONTEXT} {guide}'."));
    }
    parts.join("\n\n")
}

pub(crate) enum Action {
    Run,
    Help,
}

pub(crate) fn parse(
    input: &mut Input,
    cmd: &Command,
    args: Vec<OsString>,
) -> Result<Action, Failure> {
    let mut args = args.into_iter();
    let mut positional = Vec::new();
    let mut show_help = false;
    while let Some(raw) = args.next() {
        if raw == "--" {
            positional.extend(args);
            break;
        }
        if raw == "--help" || raw == "-h" {
            show_help = true;
            continue;
        }
        let bytes = raw.as_bytes();
        if !bytes.starts_with(b"-")
            || raw == "-"
            || (bytes.get(1).is_some_and(u8::is_ascii_digit)
                && cmd.params.iter().any(|p| p.argument && p.kind == "integer"))
        {
            positional.push(raw);
            continue;
        }
        let mut parts = bytes.splitn(2, |b| *b == b'=');
        let name = String::from_utf8_lossy(parts.next().unwrap());
        if name == "--help" {
            return Err(Failure::usage("option '--help' takes no value"));
        }
        let Some(p) = cmd.params.iter().find(|p| {
            !p.argument
                && (name.strip_prefix("--") == Some(p.key.as_str())
                    || p.aliases.iter().any(|a| a == &name)
                    || p.secondary.iter().any(|a| a == &name))
        }) else {
            let known = cmd
                .params
                .iter()
                .filter(|p| !p.argument && !p.hidden)
                .flat_map(Param::spellings)
                .chain(["--help".to_owned()]);
            return Err(Failure::usage(format!(
                "unknown option {}{}",
                quote(&name),
                suggest(&name, known)
            )));
        };
        let inline = parts.next().map(|b| OsStr::from_bytes(b).to_owned());
        let mut vals = Vec::new();
        if p.flag {
            if inline.is_some() {
                return Err(Failure::usage(format!("option '{name}' takes no value")));
            }
            vals.push(OsString::from(if p.secondary.iter().any(|a| a == &name) {
                "false"
            } else {
                "true"
            }));
        } else {
            let mut next = inline.into_iter().chain(args.by_ref());
            for _ in 0..p.nargs.max(1) {
                let Some(v) = next.next() else {
                    return Err(Failure::usage(if p.nargs > 1 {
                        format!("option '{name}' needs {} values", p.nargs)
                    } else {
                        format!("option '{name}' needs a value")
                    }));
                };
                vals.push(v);
            }
        }
        let dest = p.dest.as_ref().unwrap_or(&p.key).clone();
        // A later stdin marker must not hide an earlier path from the sentinel check.
        if p.multiple || (input.sentinel() && p.kind == "file") {
            input.values.entry(dest).or_default().extend(vals);
        } else {
            input.values.insert(dest, vals);
        }
    }
    // Click resolves syntax first, then eager help, then converts retained values.
    if show_help {
        return Ok(Action::Help);
    }
    for p in cmd.params.iter().filter(|p| !p.argument && !p.flag) {
        if let Some(vals) = input.values.get_mut(p.dest.as_ref().unwrap_or(&p.key)) {
            for v in vals {
                p.check(v)?;
            }
        }
    }
    let mut pos = positional.into_iter();
    for p in cmd.params.iter().filter(|p| p.argument) {
        let mut vals: Vec<_> = if p.nargs == -1 {
            pos.by_ref().collect()
        } else {
            pos.next().into_iter().collect()
        };
        for v in &mut vals {
            p.check(v)?
        }
        if !vals.is_empty() {
            input.values.insert(p.key.clone(), vals);
        }
    }
    let extra: Vec<_> = pos.map(|s| s.to_string_lossy().into_owned()).collect();
    input.given = input.values.keys().cloned().collect();
    if input.given("dir") && input.given("runner-url") {
        return Err(Failure::usage(
            "'--dir' and '--runner-url' cannot be used together\u{1e}give --dir to reach the runner by its socket, or --runner-url by TCP\u{1f}",
        ));
    }
    for p in &cmd.params {
        let dest = p.dest.as_ref().unwrap_or(&p.key);
        if input.given(dest) {
            continue;
        }
        let val = p
            .env
            .as_deref()
            .and_then(|k| input.os_var(k))
            .map(OsStr::to_owned)
            .or_else(|| p.default.as_ref().map(OsString::from));
        if let Some(mut v) = val {
            p.check(&mut v)?;
            input.values.insert(dest.clone(), vec![v]);
        } else if p.required {
            let kind = if p.argument { "argument" } else { "option" };
            let mut message = format!("missing {kind} '{}'", p.label());
            if !p.choices.is_empty() {
                message.push_str(&format!(
                    "\u{1e}give one of '{}'\u{1f}",
                    p.choices.join("', '")
                ))
            }
            return Err(Failure::usage(message));
        }
    }
    if !extra.is_empty() {
        let quoted: Vec<_> = extra.iter().map(|e| quote(e)).collect();
        return Err(Failure::usage(format!(
            "unexpected argument{} {}",
            if extra.len() > 1 { "s" } else { "" },
            quoted.join(" ")
        )));
    }
    Ok(Action::Run)
}

// Context is served here, before the role's handler. Check canonical words and
// parsed native values at this boundary, before either can do any I/O.
fn check_sentinel(i: &Input, cmd: &Command) -> Result<(), Failure> {
    if matches!(
        i.command().split_whitespace().next(),
        Some("login" | "logout" | "whoami" | "key" | "connection" | CONTEXT)
    ) {
        return Err(Failure::local("a sentinel cannot run this command"));
    }
    for key in ["hub-url", "tenant", "as-key"] {
        if i.given(key) {
            return Err(Failure::local(format!("a sentinel cannot use --{key}")));
        }
    }
    for p in cmd.params.iter().filter(|p| p.kind == "file") {
        let key = p.dest.as_ref().unwrap_or(&p.key);
        let stdin = key == "body-file"
            || (i.command() == "graph mint" && key == "path")
            || (matches!(i.command(), "config apply" | "admin settings apply") && key == "file");
        if let Some(values) = i.values.get(key)
            && values.iter().any(|v| !stdin || v != "-")
        {
            return Err(Failure::local("a sentinel cannot use a local file"));
        }
    }
    Ok(())
}

fn dispatch(
    role: &str,
    version: &str,
    catalog: &Catalog,
    i: &mut Input,
    run: fn(&Input) -> Result<String, Failure>,
) -> Result<(), Failure> {
    let mut args = env::args_os().skip(1).collect::<Vec<_>>().into_iter();
    let mut help_only = false;
    let cmd = loop {
        let root = if i.command.is_empty() {
            String::new()
        } else {
            format!("{} ", i.command)
        };
        let raw = args.next().unwrap_or_else(|| "--help".into());
        if (raw == "--version" || raw == "-V") && root.is_empty() {
            return emit(io::stdout().lock(), &format!("winter-{role} {version}"));
        }
        if raw == "--help" || raw == "-h" {
            return emit(
                io::stdout().lock(),
                &catalog.group_help(root.trim_end(), &i.prefix),
            );
        }
        // `help COMMAND...` prints the help of COMMAND, reading nothing after its words;
        // `help --help` is the help of `help` itself.
        if raw == HELP && root.is_empty() && !help_only {
            let rest: Vec<OsString> = args.collect();
            if !matches!(rest.as_slice(), [only] if only == "--help" || only == "-h") {
                help_only = true;
                args = rest.into_iter();
                continue;
            }
            args = rest.into_iter();
        }
        let name = raw.to_string_lossy();
        let group = root.trim_end();
        let unknown = |i: &mut Input| {
            i.usage = format!("Usage: {} [OPTIONS] <COMMAND>", i.prefix);
            // `help <guide>` names the command that prints the guide.
            if help_only
                && group.is_empty()
                && name != context::LISTING
                && context::CATALOG.resolve(Some(&name)).is_ok()
            {
                return Failure::usage(format!(
                    "{} is a guide, not a command\u{1e}run '{} {CONTEXT} {name}' to read it\u{1f}",
                    quote(&name),
                    i.prefix
                ));
            }
            Failure::usage(format!(
                "unknown command {}{}",
                quote(&name),
                suggest(&name, catalog.spellings(group))
            ))
        };
        if name.contains(' ') {
            return Err(unknown(i));
        }
        if name.starts_with('-') && name != "-" {
            i.usage = format!("Usage: {} [OPTIONS] <COMMAND>", i.prefix);
            let mut known = vec!["--help", "-h"];
            if root.is_empty() {
                known.extend(["--version", "-V"]);
            }
            return Err(Failure::usage(format!(
                "unknown option {}{}",
                quote(&name),
                suggest(&name, known)
            )));
        }
        let path = format!("{root}{name}");
        let canonical = format!("{root}get");
        if let Some(c) = catalog.get(&path) {
            i.command = path;
            i.prefix.push_str(&format!(" {name}"));
            break c;
        } else if let Some(c) = catalog.get(&canonical)
            && c.aliases.iter().any(|a| a == &name)
        {
            i.command = canonical;
            i.prefix.push_str(&format!(" {name}"));
            break c;
        } else if catalog.keys().any(|k| k.starts_with(&format!("{path} "))) {
            i.command = path;
            i.prefix.push_str(&format!(" {name}"));
        } else {
            return Err(unknown(i));
        }
    };
    let root = root_prefix(&i.prefix, &i.command);
    if help_only {
        return emit(io::stdout().lock(), &help(&i.prefix, &root, cmd));
    }
    i.area = cmd.area.clone();
    i.usage = usage(&i.prefix, cmd);
    // Refuse a disagreeing pair before any request, write or trace.
    setting_names::resolve(setting_names::role(role), &mut i.env)?;
    let parsed = parse(i, cmd, args.collect());
    if matches!(parsed, Ok(Action::Help)) {
        return emit(io::stdout().lock(), &help(&i.prefix, &root, cmd));
    }
    if i.sentinel() && parsed.is_ok() {
        check_sentinel(i, cmd)?;
    }
    if i.command == CONTEXT {
        return parsed.and_then(|_| context::serve_stdio(i.arg("topic"), &i.prefix, version));
    }
    let trace = trace::Trace::begin(i, format!("{role} {}", i.command));
    i.parent = trace.as_ref().map(trace::Trace::parent);
    let result = parsed.and_then(|_| run(i)).and_then(|s| {
        if s.is_empty() {
            return Ok(());
        }
        emit(io::stdout().lock(), &s)
    });
    if let Some(span) = trace {
        span.finish(i, result.as_ref().err().map_or(0, Failure::code))
    }
    result
}

/// The words that invoke the client, without the command's own words.
fn root_prefix(prefix: &str, command: &str) -> String {
    let words: Vec<&str> = prefix.split(' ').collect();
    let keep = words.len().saturating_sub(command.split(' ').count());
    words[..keep.max(1)].join(" ")
}

/// # Safety
/// Invoke before spawning threads: launcher state is removed from the environment.
pub unsafe fn run(
    role: &str,
    version: &str,
    grammar: &str,
    handler: fn(&Input) -> Result<String, Failure>,
) -> ExitCode {
    let prefix = env::var_os("WINTER_INVOKED_AS")
        .filter(|v| !v.is_empty())
        .unwrap_or_else(|| format!("winter-{role}").into());
    // SAFETY: the caller guarantees no other threads are running.
    unsafe { env::remove_var("WINTER_INVOKED_AS") };
    let mut i = Input {
        prefix: prefix.to_string_lossy().into_owned(),
        env: env::vars_os().collect(),
        role: role.to_owned(),
        ..Default::default()
    };
    let catalog = load(grammar);
    match dispatch(role, version, &catalog, &mut i, handler) {
        Ok(()) => ExitCode::SUCCESS,
        Err(Failure::Exit(n)) => n.into(),
        Err(Failure::Usage(s)) => {
            if i.usage.is_empty() {
                i.usage = format!("Usage: {} [OPTIONS]", i.prefix)
            }
            let _ = writeln!(
                io::stderr(),
                "error: {}\n{}\nFor help, run '{} --help'.",
                super::terminal(&s),
                i.usage,
                i.prefix
            );
            2.into()
        }
        Err(e) => {
            let _ = writeln!(io::stderr(), "error: {}", super::terminal(&e.message()));
            1.into()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn click_decimal_spellings() {
        assert_eq!(integer(" +٠_２𝟛 "), Some(23));
        assert_eq!(integer("-9_223_372_036_854_775_808"), Some(i64::MIN));
        for bad in ["1__2", "+_1", "_1", "2_", "²", "1 2", "Ⅳ", "1_+2"] {
            assert_eq!(integer(bad), None, "{bad}");
        }
    }

    #[test]
    fn converts_only_retained_occurrences() {
        let mut cmd: Command =
            serde_json::from_str(r#"{"params":[{"key":"limit","kind":"integer range","min":1}]}"#)
                .unwrap();
        let args = || ["--limit=0", "--limit", "+02"].map(OsString::from).to_vec();
        let mut input = Input::default();
        parse(&mut input, &cmd, args()).unwrap();
        assert_eq!(input.arg("limit"), Some("2"));
        assert!(matches!(
            parse(
                &mut Input::default(),
                &cmd,
                vec!["--limit=bad".into(), "--help".into()]
            ),
            Ok(Action::Help)
        ));
        assert!(matches!(
            parse(
                &mut Input::default(),
                &cmd,
                vec!["--help".into(), "--unknown".into()]
            ),
            Err(Failure::Usage(_))
        ));
        cmd.params[0].multiple = true;
        assert!(matches!(
            parse(&mut Input::default(), &cmd, args()),
            Err(Failure::Usage(_))
        ));
    }

    #[test]
    fn native_paths_keep_bytes_but_text_must_be_utf8() {
        let raw = OsStr::from_bytes(b"\xff.png");
        let cmd: Command = serde_json::from_str(
            r#"{"params":[{"key":"icon","kind":"file"},{"key":"name"},{"key":"path","kind":"file","argument":true}]}"#,
        ).unwrap();
        let mut input = Input::default();
        parse(
            &mut input,
            &cmd,
            vec!["--icon".into(), raw.into(), raw.into()],
        )
        .unwrap();
        assert_eq!(input.native("icon"), Some(raw));
        assert_eq!(input.native("path"), Some(raw));
        assert!(matches!(
            parse(
                &mut Input::default(),
                &cmd,
                vec!["--name".into(), raw.into()]
            ),
            Err(Failure::Usage(_))
        ));
    }

    #[test]
    fn failed_output_is_a_local_exit() {
        let mut short = [0; 3];
        assert!(matches!(
            emit(&mut short[..], "help"),
            Err(Failure::Exit(1))
        ));
    }

    const HUB: &str = include_str!("../../hub-cli/commands.json");
    const RUNNER: &str = include_str!("../../runner-cli/commands.json");

    #[test]
    fn roots_and_chunk_print_their_screens() {
        for (grammar, group, prefix, screen) in [
            (
                HUB,
                "",
                "winter hub",
                include_str!("../help-screens/hub.txt"),
            ),
            (
                RUNNER,
                "",
                "winter runner",
                include_str!("../help-screens/runner.txt"),
            ),
            (
                HUB,
                "chunk",
                "winter hub chunk",
                include_str!("../help-screens/hub-chunk.txt"),
            ),
        ] {
            assert_eq!(
                format!("{}\n", load(grammar).group_help(group, prefix)),
                screen
            );
        }
    }

    #[test]
    fn every_group_lists_lines_within_the_width() {
        for grammar in [HUB, RUNNER] {
            let catalog = load(grammar);
            for group in catalog.groups.keys() {
                let text = catalog.group_help(group, "winter role");
                assert!(
                    text.lines().all(|l| l.chars().count() <= LISTING_COLUMNS),
                    "{text}"
                );
            }
        }
    }

    #[test]
    fn a_command_prints_its_screen() {
        let catalog = load(HUB);
        assert_eq!(
            format!(
                "{}\n",
                help(
                    "winter hub chunk ingest",
                    "winter hub",
                    &catalog["chunk ingest"]
                )
            ),
            include_str!("../help-screens/hub-chunk-ingest.txt")
        );
    }

    #[test]
    fn every_command_help_fits_the_width_in_its_order() {
        for (grammar, root) in [(HUB, "winter hub"), (RUNNER, "winter runner")] {
            for (path, command) in load(grammar).iter() {
                let text = help(&format!("{root} {path}"), root, command);
                assert!(
                    text.lines().all(|l| l.chars().count() <= HELP_COLUMNS),
                    "{text}"
                );
                let order = [
                    "\nUsage: ",
                    "\nArguments:\n",
                    "\nOptions:\n",
                    "\nTarget options:\n",
                ];
                let found: Vec<_> = order.iter().filter_map(|h| text.find(h)).collect();
                assert!(found.is_sorted(), "{path}: {text}");
                let options = text.split("\nOptions:\n").nth(1).unwrap();
                let options = options.split("\n\n").next().unwrap();
                let after = options.split("  -h, --help").nth(1).unwrap();
                assert!(
                    !after.lines().any(|l| l.starts_with("      --")),
                    "{path}: {options}"
                );
            }
        }
    }

    #[test]
    fn help_holds_examples_a_guide_and_derived_values() {
        let command: Command = serde_json::from_value(serde_json::json!({
            "summary": "Show a thing",
            "examples": ["winter role thing show a"],
            "guide": "work/prepare",
            "params": [
                {"key": "thing", "argument": true, "required": true, "help": "The thing"},
                {"key": "more", "argument": true, "nargs": -1},
                {"key": "mode", "help": "How", "choices": ["a", "b"], "default": "a"},
                {"key": "name", "required": true, "help": "A name"},
                {"key": "dir", "help": "Where", "env": "WR_DIR", "target": true}
            ]
        }))
        .unwrap();
        command.validate("thing show").unwrap();
        assert_eq!(
            help("winter role thing show", "winter role", &command),
            "Show a thing\n\n\
             Usage: winter role thing show [OPTIONS] --name <NAME> <THING> [MORE]...\n\n\
             Arguments:\n  <THING>    The thing\n  [MORE]...\n\n\
             Options:\n      --mode <MODE>  How [default: a] [possible values: a, b]\n\
             \x20     --name <NAME>  A name\n  -h, --help         Print help\n\n\
             Target options:\n      --dir <DIR>  Where [env: WR_DIR]\n\n\
             Examples:\n  winter role thing show a\n\n\
             For guidance, run 'winter role context work/prepare'."
        );
    }

    #[test]
    fn loading_refuses_a_description_that_repeats_the_table() {
        for (param, why) in [
            (
                serde_json::json!({"key": "x", "help": "Where (default $X)", "env": "X"}),
                "names a default",
            ),
            (
                serde_json::json!({"key": "x", "help": "Where, overriding X", "env": "X"}),
                "names a default",
            ),
            (
                serde_json::json!({"key": "x", "help": "Where."}),
                "no final period",
            ),
            (
                serde_json::json!({"key": "x", "help": "Where; 30 when omitted"}),
                "names a default",
            ),
            (
                serde_json::json!({"key": "x", "help": "Where (20 when unset)"}),
                "names a default",
            ),
            (
                serde_json::json!({"key": "x", "help": "Where", "default": "1", "shown_default": "2"}),
                "both a default",
            ),
            (
                serde_json::json!({"key": "x", "help": "where"}),
                "no final period",
            ),
            (serde_json::json!({"key": "x"}), "has no description"),
            (
                serde_json::json!({"key": "json", "flag": true, "help": "Print JSON"}),
                "must read",
            ),
        ] {
            let error =
                catalog(|f| f["commands"]["chunk get"]["params"] = serde_json::json!([param]))
                    .err()
                    .expect(why);
            assert!(error.contains(why), "{error}");
        }
    }

    #[test]
    fn a_given_hub_url_must_be_text_and_its_variable_is_left_to_the_handler() {
        let catalog = load(HUB);
        let cmd = &catalog["chunk list"];
        let raw = OsStr::from_bytes(b"\xff");
        assert!(matches!(
            parse(
                &mut Input::default(),
                cmd,
                vec!["--hub-url".into(), raw.into()]
            ),
            Err(Failure::Usage(_))
        ));
        let mut input = Input::default();
        input.env.insert("WH_URL".into(), raw.into());
        parse(&mut input, cmd, vec![]).unwrap();
        assert_eq!(input.native("hub-url"), None);
    }

    #[test]
    fn a_mistyped_name_gets_up_to_three_close_names() {
        assert_eq!(
            suggest("chnk", ["chunk", "item"]),
            "\u{1e}did you mean 'chunk'?\u{1f}"
        );
        assert_eq!(
            suggest("--jsn", ["--json", "--help"]),
            "\u{1e}did you mean '--json'?\u{1f}"
        );
        assert_eq!(
            suggest("lst", ["list", "get"]),
            "\u{1e}did you mean 'list'?\u{1f}"
        );
        assert_eq!(suggest("zzzz", ["list", "get"]), "");
        assert_eq!(
            suggest("abcd", ["abce", "abcf", "abcg", "abch"]),
            "\u{1e}did you mean 'abce', 'abcf' or 'abcg'?\u{1f}"
        );
        assert_eq!(suggest("-x", ["-h", "-V", "--help"]), "");
        assert_eq!(suggest("list", ["list"]), "");
    }

    #[test]
    fn refusals_take_the_shared_form() {
        let cmd: Command = serde_json::from_str(
            r#"{"params":[{"key":"mode","choices":["full","delta"]},{"key":"n","kind":"integer range","min":1},{"key":"id","argument":true,"required":true}]}"#,
        )
        .unwrap();
        for (args, expected) in [
            (
                &["--mod", "x"][..],
                "unknown option '--mod'\u{1e}did you mean '--mode'?\u{1f}",
            ),
            (
                &["--mode", "fulll", "a"],
                "invalid value 'fulll' for '--mode': not one of 'full', 'delta'\u{1e}did you mean 'full'?\u{1f}",
            ),
            (
                &["--n", "0", "a"],
                "invalid value '0' for '--n': not in the range x>=1",
            ),
            (&["--n"], "option '--n' needs a value"),
            (&[], "missing argument '<ID>'"),
            (&["a", "b"], "unexpected argument 'b'"),
        ] {
            let args = args.iter().map(OsString::from).collect();
            match parse(&mut Input::default(), &cmd, args) {
                Err(Failure::Usage(text)) => assert_eq!(text, expected),
                _ => panic!("{expected}"),
            }
        }
    }

    /// A one-group catalog: `chunk` lists `list` and `get` and holds the hidden `pm`.
    fn catalog(edit: impl FnOnce(&mut serde_json::Value)) -> Result<Catalog, String> {
        let mut file = serde_json::json!({
            "groups": {
                "": {"summary": "Steer it", "headings": [{"name": "Work", "commands": ["chunk"]}]},
                "chunk": {"summary": "Steer chunks", "commands": ["list", "get"]}
            },
            "commands": {
                "chunk list": {"summary": "List chunks"},
                "chunk get": {"summary": "Show a chunk"},
                "chunk pm": {"hidden": true}
            }
        });
        edit(&mut file);
        try_load(&file.to_string())
    }

    #[test]
    fn loading_refuses_an_unplaced_or_undescribed_command() {
        assert!(catalog(|_| ()).is_ok());
        type Edit = fn(&mut serde_json::Value);
        let refused: [(Edit, &str); 9] = [
            (
                |f| f["groups"]["chunk"]["commands"] = serde_json::json!(["list"]),
                "does not place its command 'get'",
            ),
            (
                |f| f["groups"]["chunk"]["commands"] = serde_json::json!(["list", "get", "pm"]),
                "lists 'pm', which names no visible command",
            ),
            (
                |f| f["groups"]["chunk"]["commands"] = serde_json::json!(["list", "get", "get"]),
                "lists 'get' twice",
            ),
            (
                |f| f["groups"]["stray"] = serde_json::json!({"summary": "S", "commands": ["x"]}),
                "group 'stray' has no visible command",
            ),
            (
                |f| f["commands"]["chunk get"]["summary"] = "".into(),
                "command 'chunk get' has no summary",
            ),
            (
                |f| f["commands"]["chunk get"]["summary"] = "Show a chunk.".into(),
                "no final period",
            ),
            (
                |f| {
                    f["groups"].as_object_mut().unwrap().remove("chunk");
                },
                "group 'chunk' has no group entry",
            ),
            (
                |f| f["groups"]["chunk"]["summary"] = "".into(),
                "group 'chunk' has no summary",
            ),
            (
                |f| f["commands"]["chunk get"]["summary"] = format!("S{}", "x".repeat(72)).into(),
                "the listing line of 'chunk get' is 81 columns, over 80",
            ),
        ];
        for (edit, why) in refused {
            let error = catalog(edit).err().expect(why);
            assert!(error.contains(why), "{error}");
        }
    }
}
