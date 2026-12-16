//! Compiles the authored context Markdown into validated static records.
//! Shared by the build script and the crate's tests; never linked into a client.
use super::address::valid_topic_path;
use serde::Deserialize;
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::fmt::Write as _;

/// One authored file: its path relative to the topics directory, with `.md`.
pub struct Source {
    pub file: String,
    pub text: String,
}

pub struct CompiledTopic {
    pub path: String,
    pub title: String,
    pub when_to_read: String,
    pub body: String,
    pub links: Vec<String>,
}

pub struct Compiled {
    pub topics: Vec<CompiledTopic>,
    pub aliases: Vec<(String, String)>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Frontmatter {
    title: Option<String>,
    when_to_read: Option<String>,
    #[serde(default)]
    links: Vec<String>,
}

fn split_frontmatter<'a>(file: &str, text: &'a str) -> Result<(&'a str, &'a str), String> {
    let rest = text
        .strip_prefix("---\n")
        .or_else(|| text.strip_prefix("---\r\n"))
        .ok_or_else(|| format!("{file}: missing leading frontmatter block"))?;
    let mut offset = 0;
    for line in rest.split_inclusive('\n') {
        if line.trim_end_matches(['\r', '\n']) == "---" {
            return Ok((&rest[..offset], &rest[offset + line.len()..]));
        }
        offset += line.len();
    }
    Err(format!("{file}: unterminated frontmatter block"))
}

fn field(file: &str, name: &str, value: Option<String>) -> Result<String, String> {
    let value = value.ok_or_else(|| format!("{file}: missing required field `{name}`"))?;
    if value.trim().is_empty() || value.contains(['\n', '\r']) {
        return Err(format!("{file}: field `{name}` must be one nonempty line"));
    }
    Ok(value.trim().to_owned())
}

/// Parse and validate every source; `dirs` lists each source directory relative to the
/// topics root (the root itself is `""`).
pub fn compile(sources: &[Source], dirs: &[String]) -> Result<Compiled, String> {
    let mut by_path: BTreeMap<String, (&str, Frontmatter, String)> = BTreeMap::new();
    for source in sources {
        let file = source.file.as_str();
        let path = file
            .strip_suffix(".md")
            .ok_or_else(|| format!("{file}: context sources must be .md files"))?;
        if !valid_topic_path(path) {
            return Err(format!("{file}: `{path}` is not a valid topic address"));
        }
        let (yaml, body) = split_frontmatter(file, &source.text)?;
        let meta: Frontmatter =
            serde_yaml::from_str(yaml).map_err(|e| format!("{file}: invalid frontmatter: {e}"))?;
        if body.trim().is_empty() {
            return Err(format!("{file}: field `body` must contain Markdown"));
        }
        if let Some((other, ..)) = by_path.get(path) {
            return Err(format!(
                "{file}: duplicate topic address `{path}` (also {other})"
            ));
        }
        by_path.insert(path.to_owned(), (file, meta, body.to_owned()));
    }
    if !by_path.contains_key("index") {
        return Err("index.md: the root index is missing".into());
    }
    for dir in dirs {
        let index = if dir.is_empty() {
            "index".to_owned()
        } else {
            format!("{dir}/index")
        };
        if !by_path.contains_key(&index) {
            return Err(format!("{index}.md: missing directory index for `{dir}/`"));
        }
    }
    let mut aliases = Vec::new();
    for (path, (file, ..)) in &by_path {
        if let Some(dir) = path.strip_suffix("/index") {
            if let Some((leaf, ..)) = by_path.get(dir) {
                return Err(format!(
                    "{leaf} and {file}: both answer the address `{dir}`"
                ));
            }
            aliases.push((dir.to_owned(), path.clone()));
        }
    }
    let canonical = |name: &str| {
        aliases
            .iter()
            .find_map(|(a, p)| (a == name).then(|| p.clone()))
            .or_else(|| by_path.contains_key(name).then(|| name.to_owned()))
    };
    let mut topics = Vec::new();
    for (path, (file, meta, body)) in &by_path {
        let mut links = Vec::new();
        for link in &meta.links {
            let target =
                canonical(link).ok_or_else(|| format!("{file}: link `{link}` names no topic"))?;
            if links.contains(&target) {
                return Err(format!("{file}: link `{link}` repeats target `{target}`"));
            }
            links.push(target);
        }
        topics.push(CompiledTopic {
            path: path.clone(),
            title: field(file, "title", meta.title.clone())?,
            when_to_read: field(file, "when_to_read", meta.when_to_read.clone())?,
            body: body.clone(),
            links,
        });
    }
    let mut reached = BTreeSet::from(["index".to_owned()]);
    let mut queue = VecDeque::from(["index".to_owned()]);
    while let Some(path) = queue.pop_front() {
        let topic = topics
            .iter()
            .find(|t| t.path == path)
            .expect("compiled topic");
        for link in &topic.links {
            if reached.insert(link.clone()) {
                queue.push_back(link.clone());
            }
        }
    }
    if let Some(lost) = topics.iter().find(|t| !reached.contains(&t.path)) {
        return Err(format!("{}.md: unreachable from the root index", lost.path));
    }
    Ok(Compiled { topics, aliases })
}

/// Deterministic Rust source for the static catalog.
pub fn emit(compiled: &Compiled) -> String {
    let mut out = String::from(
        "pub(crate) static CATALOG: ContextCatalog = ContextCatalog {\n    topics: &[\n",
    );
    for t in &compiled.topics {
        let _ = writeln!(
            out,
            "        Topic {{ path: {:?}, title: {:?}, when_to_read: {:?}, body: {:?}, links: &{:?} }},",
            t.path, t.title, t.when_to_read, t.body, t.links
        );
    }
    out.push_str("    ],\n    aliases: &[\n");
    for (alias, path) in &compiled.aliases {
        let _ = writeln!(out, "        ({alias:?}, {path:?}),");
    }
    out.push_str("    ],\n};\n");
    out
}
