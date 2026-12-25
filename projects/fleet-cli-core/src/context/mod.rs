//! The offline usage guide packaged into both clients: resolve a topic address in the
//! embedded catalog and render it as Markdown, with no file, service or worker access.
mod address;
#[cfg(test)]
pub(crate) mod examples;
#[cfg(test)]
mod source;
#[cfg(test)]
mod tests;

use crate::Failure;
pub use address::valid_topic_path;
use std::io::{self, Write};

pub type TopicPath = &'static str;

pub struct Topic {
    pub path: TopicPath,
    pub title: &'static str,
    pub when_to_read: &'static str,
    /// Verbatim Markdown after the frontmatter.
    pub body: &'static str,
    /// Canonical targets in authored order.
    pub links: &'static [TopicPath],
}

pub struct ContextCatalog {
    pub topics: &'static [Topic],
    /// Directory address → its `index` page.
    pub aliases: &'static [(TopicPath, TopicPath)],
}

include!(concat!(env!("OUT_DIR"), "/context.rs"));

pub struct ContextDocument<'a> {
    pub topic: &'static Topic,
    pub cli_version: &'a str,
    pub prefix: &'a str,
    pub links: Vec<ContextLink>,
}

pub struct ContextLink {
    pub target: &'static Topic,
    pub command: String,
}

#[derive(Debug, PartialEq)]
pub enum ContextError {
    Invalid(String),
    Unknown(String),
    Corrupt(String),
}

impl ContextCatalog {
    fn find(&self, path: &str) -> Option<&'static Topic> {
        self.topics.iter().find(|t| t.path == path)
    }

    /// The packaged records must form the catalog the build validated; a damaged one is
    /// a packaging error, never a reason to look elsewhere.
    pub fn verify(&'static self) -> Result<(), ContextError> {
        let corrupt = |why: String| Err(ContextError::Corrupt(why));
        if self.find("index").is_none() {
            return corrupt("the root index is missing".into());
        }
        for (i, topic) in self.topics.iter().enumerate() {
            if !valid_topic_path(topic.path)
                || self.topics[..i].iter().any(|t| t.path == topic.path)
            {
                return corrupt(format!("topic `{}` is malformed or repeated", topic.path));
            }
            if topic.title.trim().is_empty()
                || topic.when_to_read.trim().is_empty()
                || topic.body.trim().is_empty()
            {
                return corrupt(format!("topic `{}` is missing its content", topic.path));
            }
            if let Some(link) = topic.links.iter().find(|l| self.find(l).is_none()) {
                return corrupt(format!("topic `{}` links to missing `{link}`", topic.path));
            }
        }
        if let Some((alias, _)) = self
            .aliases
            .iter()
            .find(|(a, p)| self.find(p).is_none() || self.find(a).is_some())
        {
            return corrupt(format!("alias `{alias}` is unresolvable or ambiguous"));
        }
        Ok(())
    }

    pub fn resolve(&'static self, requested: Option<&str>) -> Result<&'static Topic, ContextError> {
        let key = requested.unwrap_or("index");
        if !valid_topic_path(key) {
            return Err(ContextError::Invalid(key.to_owned()));
        }
        let canonical = self
            .aliases
            .iter()
            .find_map(|&(alias, path)| (alias == key).then_some(path))
            .unwrap_or(key);
        self.find(canonical)
            .ok_or_else(|| ContextError::Unknown(key.to_owned()))
    }
}

/// The address a reader runs to reach `topic` through the invoking prefix.
fn command(prefix: &str, topic: &Topic) -> String {
    match topic.path {
        "index" => prefix.to_owned(),
        path => format!("{prefix} {}", path.strip_suffix("/index").unwrap_or(path)),
    }
}

pub fn read_context<'a>(
    requested: Option<&str>,
    catalog: &'static ContextCatalog,
    prefix: &'a str,
    cli_version: &'a str,
) -> Result<ContextDocument<'a>, ContextError> {
    catalog.verify()?;
    let topic = catalog.resolve(requested)?;
    let links = topic
        .links
        .iter()
        .map(|path| {
            let target = catalog.find(path).expect("verified link");
            ContextLink {
                target,
                command: command(prefix, target),
            }
        })
        .collect();
    Ok(ContextDocument {
        topic,
        cli_version,
        prefix,
        links,
    })
}

/// The address `context topics` answers instead of a guide.
pub const LISTING: &str = "topics";

/// `context topics`: every guide, one per line, as the command that prints it and when to
/// read it, in catalog order. The root index is `context` itself, and is not listed.
pub fn render_listing(catalog: &'static ContextCatalog, prefix: &str) -> String {
    let rows: Vec<_> = catalog
        .topics
        .iter()
        .filter(|t| t.path != "index")
        .map(|t| (command(prefix, t), t.when_to_read))
        .collect();
    let width = rows
        .iter()
        .map(|(c, _)| c.chars().count())
        .max()
        .unwrap_or(0);
    rows.iter()
        .map(|(c, when)| format!("{c:width$}  {when}\n"))
        .collect()
}

/// A guide opens with its own title; the provenance comment closes it.
pub fn render_markdown(document: &ContextDocument<'_>) -> String {
    let mut out = document
        .topic
        .body
        .trim_start_matches(['\r', '\n'])
        .to_owned();
    if !out.ends_with('\n') {
        out.push('\n');
    }
    if !document.links.is_empty() {
        out.push_str("\n## Next topics\n\n");
        for link in &document.links {
            out.push_str(&format!(
                "- `{}` → {}\n",
                link.command, link.target.when_to_read
            ));
        }
    }
    out.push_str(&format!(
        "\n<!-- source: builtin; cli_version: {}; topic: {} -->\n",
        document.cli_version, document.topic.path
    ));
    out
}

/// Serve `context [TOPIC]`: the whole document is built before anything is written.
pub(crate) fn serve(
    requested: Option<&str>,
    catalog: &'static ContextCatalog,
    prefix: &str,
    cli_version: &str,
    mut out: impl Write,
    mut err: impl Write,
) -> Result<(), Failure> {
    if requested == Some(LISTING) {
        if let Err(ContextError::Corrupt(why)) = catalog.verify() {
            let _ = writeln!(
                err,
                "error: the packaged context catalog is damaged: {why}\ntip: reinstall this client"
            );
            return Err(Failure::exit(1));
        }
        return out
            .write_all(render_listing(catalog, prefix).as_bytes())
            .and_then(|_| out.flush())
            .map_err(|_| Failure::exit(1));
    }
    let document = match read_context(requested, catalog, prefix, cli_version) {
        Ok(document) => document,
        Err(ContextError::Corrupt(why)) => {
            let _ = writeln!(
                err,
                "error: the packaged context catalog is damaged: {why}\ntip: reinstall this client"
            );
            return Err(Failure::exit(1));
        }
        Err(ContextError::Invalid(key)) => {
            return Err(Failure::usage(format!(
                "invalid guide {}: guides are lowercase addresses such as 'index' or 'connection'\u{1e}run '{prefix}' to list the guides\u{1f}",
                crate::quote(&key)
            )));
        }
        Err(ContextError::Unknown(key)) => {
            let names = catalog
                .topics
                .iter()
                .map(|t| t.path)
                .chain(catalog.aliases.iter().map(|(alias, _)| *alias));
            let tip = crate::grammar::suggest(&key, names);
            let tip = if tip.is_empty() {
                format!("\u{1e}run '{prefix}' to list the guides\u{1f}")
            } else {
                tip
            };
            return Err(Failure::usage(format!(
                "unknown guide {}{tip}",
                crate::quote(&key)
            )));
        }
    };
    out.write_all(render_markdown(&document).as_bytes())
        .and_then(|_| out.flush())
        .map_err(|_| Failure::exit(1))
}

pub(crate) fn serve_stdio(
    requested: Option<&str>,
    prefix: &str,
    cli_version: &str,
) -> Result<(), Failure> {
    serve(
        requested,
        &CATALOG,
        prefix,
        cli_version,
        io::stdout().lock(),
        io::stderr(),
    )
}
