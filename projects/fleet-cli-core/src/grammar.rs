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
  "help": "Print a topic of this client's offline usage guide as Markdown; without TOPIC, the guide's index of topics.",
  "params": [{"key": "topic", "meta": "TOPIC", "argument": true}]
}"#;
const HELP_GRAMMAR: &str = r#"{
  "summary": "Show the help of a command",
  "area": "help",
  "help": "Print the help of COMMAND; without COMMAND, this client's help.",
  "params": [{"key": "command", "meta": "COMMAND", "argument": true, "nargs": -1}]
}"#;
/// The widest a line of a group's listing may be.
const LISTING_COLUMNS: usize = 80;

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

#[derive(Deserialize, Default)]
#[serde(default)]
pub(crate) struct Command {
    summary: String,
    area: String,
    help: String,
    pub(crate) hidden: bool,
    pub(crate) aliases: Vec<String>,
    pub(crate) params: Vec<Param>,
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
    env: Option<String>,
    default: Option<String>,
    meta: Option<String>,
    min: Option<i64>,
    max: Option<i64>,
    help: String,
}

impl Param {
    fn label(&self) -> String {
        if self.argument && !self.choices.is_empty() {
            return format!("{{{}}}", self.choices.join("|"));
        }
        self.meta
            .clone()
            .unwrap_or_else(|| self.key.replace('-', "_").to_uppercase())
    }
    fn check(&self, raw: &mut OsString) -> Result<(), Failure> {
        if self.kind == "file"
            || matches!(
                self.key.as_str(),
                "dir" | "directory" | "path" | "body-file"
            )
        {
            return Ok(());
        }
        let label = if self.argument {
            self.label()
        } else {
            format!("--{}", self.key)
        };
        let bad = |why: String| Failure::usage(format!("Invalid value for '{label}': {why}"));
        let s = raw.to_str().ok_or_else(|| bad("invalid UTF-8".into()))?;
        if !self.choices.is_empty() && !self.choices.iter().any(|x| x == s) {
            return Err(bad(format!(
                "{} is not one of '{}'.",
                quote(s),
                self.choices.join("', '")
            )));
        }
        if self.kind == "float" && float(s).is_none() {
            return Err(bad(format!("{} is not a valid float.", quote(s))));
        }
        if self.kind.starts_with("integer") {
            let n =
                integer(s).ok_or_else(|| bad(format!("{} is not a valid integer.", quote(s))))?;
            if self.min.is_some_and(|min| n < min) || self.max.is_some_and(|max| n > max) {
                let range = match (self.min, self.max) {
                    (Some(l), Some(h)) => format!("{l}<=x<={h}"),
                    (Some(l), None) => format!("x>={l}"),
                    (None, Some(h)) => format!("x<={h}"),
                    _ => unreachable!(),
                };
                return Err(bad(format!("{n} is not in the range {range}.")));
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

fn usage(prefix: &str, command: &Command) -> String {
    let mut line = format!("Usage: {prefix} [OPTIONS]");
    for p in command.params.iter().filter(|p| p.argument && !p.hidden) {
        let mut name = p.label();
        if p.nargs == -1 && !name.ends_with("...") {
            name.push_str("...")
        }
        if !p.required && !name.starts_with('[') {
            name = format!("[{name}]")
        }
        line.push(' ');
        line.push_str(&name);
    }
    line
}

fn emit(mut out: impl Write, text: &str) -> Result<(), Failure> {
    writeln!(out, "{text}")
        .and_then(|_| out.flush())
        .map_err(|_| Failure::exit(1))
}

fn help(prefix: &str, command: &Command) -> String {
    let mut text = format!(
        "{}\n\n{}\n\nOptions:\n",
        usage(prefix, command),
        command.help
    );
    for p in command.params.iter().filter(|p| !p.argument && !p.hidden) {
        let mut label = format!("--{}", p.key);
        for alias in &p.aliases {
            label.push_str(&format!(", {alias}"))
        }
        for other in &p.secondary {
            label.push_str(&format!(" / {other}"))
        }
        if !p.flag {
            label.push(' ');
            label.push_str(&p.label());
        }
        let mut detail = p.help.clone();
        if !p.choices.is_empty() {
            detail.push_str(&format!(" [{}]", p.choices.join("|")))
        }
        if p.required {
            detail.push_str(" [required]")
        }
        if p.multiple {
            detail.push_str(" [repeatable]")
        }
        if let Some(d) = &p.default {
            detail.push_str(&format!(" [default: {d}]"))
        }
        text.push_str(&format!("  {label:<25} {detail}\n"));
    }
    text.push_str("  --help");
    text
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
            let _ = writeln!(
                io::stderr(),
                "Error: Option '--help' does not take a value."
            );
            return Err(Failure::exit(2));
        }
        let Some(p) = cmd.params.iter().find(|p| {
            !p.argument
                && (name.strip_prefix("--") == Some(p.key.as_str())
                    || p.aliases.iter().any(|a| a == &name)
                    || p.secondary.iter().any(|a| a == &name))
        }) else {
            return Err(Failure::usage(format!("No such option '{name}'.")));
        };
        let inline = parts.next().map(|b| OsStr::from_bytes(b).to_owned());
        let mut vals = Vec::new();
        if p.flag {
            if inline.is_some() {
                let _ = writeln!(
                    io::stderr(),
                    "Error: Option '{name}' does not take a value."
                );
                return Err(Failure::exit(2));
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
                    if p.nargs > 1 {
                        let _ = writeln!(
                            io::stderr(),
                            "Error: Option '{name}' requires {} arguments.",
                            p.nargs
                        );
                    } else {
                        let _ =
                            writeln!(io::stderr(), "Error: Option '{name}' requires an argument.");
                    }
                    return Err(Failure::exit(2));
                };
                vals.push(v);
            }
        }
        let dest = p.dest.as_ref().unwrap_or(&p.key).clone();
        if p.multiple {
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
            "--dir and --runner-url are mutually exclusive: --dir names the socket, --runner-url TCP",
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
            let mut message = if p.argument {
                let mut label = p.label();
                if p.nargs == -1 && !label.ends_with("...") {
                    label.push_str("...")
                }
                format!("Missing argument '{label}'.")
            } else {
                format!("Missing option '--{}'.", p.key)
            };
            if !p.choices.is_empty() {
                message.push_str(&format!(" Choose from:\n\t{}", p.choices.join(",\n\t")))
            }
            return Err(Failure::usage(message));
        }
    }
    if !extra.is_empty() {
        return Err(Failure::usage(format!(
            "Got unexpected extra argument{} ({})",
            if extra.len() > 1 { "s" } else { "" },
            extra.join(" ")
        )));
    }
    Ok(Action::Run)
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
        if name.contains(' ') {
            return Err(Failure::usage(format!("No such command '{name}'.")));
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
            return Err(Failure::usage(format!("No such command '{name}'.")));
        }
    };
    if help_only {
        return emit(io::stdout().lock(), &help(&i.prefix, cmd));
    }
    i.area = cmd.area.clone();
    i.usage = usage(&i.prefix, cmd);
    // Refuse a disagreeing pair before any request, write or trace.
    setting_names::resolve(setting_names::role(role), &mut i.env)?;
    let parsed = parse(i, cmd, args.collect());
    if matches!(parsed, Ok(Action::Help)) {
        return emit(io::stdout().lock(), &help(&i.prefix, cmd));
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
                "{}\nTry '{} --help' for help.\n\nError: {s}",
                i.usage,
                i.prefix
            );
            2.into()
        }
        Err(e) => {
            let _ = writeln!(io::stderr(), "Error: {}", e.message());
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
            r#"{"params":[{"key":"icon","kind":"file"},{"key":"name"},{"key":"path","argument":true}]}"#,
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
