//! Reading published artifacts and the current lease's staged submissions.
use crate::LeaseId;
use alloc::{string::String, vec::Vec};

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct ArtifactName(String);

impl ArtifactName {
    pub fn new(name: impl Into<String>) -> Option<Self> {
        let name = name.into();
        if name.is_empty() || name.split('/').any(|part| matches!(part, "." | "..")) {
            return None;
        }
        Some(Self(name))
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

pub struct Lookup<'a> {
    pub name: &'a ArtifactName,
    pub node: Option<&'a str>,
    pub scope: Option<&'a str>,
    pub epoch: Option<&'a str>,
}

pub struct Published {
    pub whole: String,
    pub kind: String,
    pub content: Option<String>,
}

#[derive(Debug, PartialEq)]
pub enum Retrieval {
    Whole(String),
    Content(String),
}

#[derive(Debug, PartialEq)]
pub enum GetError<E> {
    Read(E),
    GitCommit,
    UnknownWithoutContent(String),
}

impl Published {
    fn select<E>(self, content_only: bool) -> Result<Retrieval, GetError<E>> {
        if !content_only {
            return Ok(Retrieval::Whole(self.whole));
        }
        match (self.kind.as_str(), self.content) {
            ("git_commit", _) => Err(GetError::GitCommit),
            (_, Some(text)) => Ok(Retrieval::Content(text)),
            ("asset", None) => Ok(Retrieval::Content(String::new())),
            _ => Err(GetError::UnknownWithoutContent(self.kind)),
        }
    }
}

pub trait ArtifactReader {
    type Error;
    fn published(&self, lease: &LeaseId, lookup: &Lookup<'_>) -> Result<Published, Self::Error>;
}

pub fn get<R: ArtifactReader>(
    reader: &R,
    lease: &LeaseId,
    lookup: &Lookup<'_>,
    content_only: bool,
) -> Result<Retrieval, GetError<R::Error>> {
    reader
        .published(lease, lookup)
        .map_err(GetError::Read)?
        .select(content_only)
}

pub struct Filter<'a> {
    pub scope: Option<&'a str>,
    pub all_epochs: bool,
}

impl Filter<'_> {
    fn includes_staged(&self) -> bool {
        matches!(self.scope, None | Some("node"))
    }
}

#[derive(Clone, Debug, PartialEq)]
pub enum StagedError<E> {
    Unavailable(E),
    Invalid(E),
}

pub trait ArtifactCatalog {
    type Error;
    // Entries are opaque so a client can retain fields from newer artifact kinds.
    type Entry;
    fn published_entries(
        &self,
        lease: &LeaseId,
        filter: &Filter<'_>,
    ) -> Result<Vec<Self::Entry>, Self::Error>;
    fn staged_entries(&self, lease: &LeaseId)
    -> Result<Vec<Self::Entry>, StagedError<Self::Error>>;
}

#[derive(Debug, PartialEq)]
pub enum Entry<T> {
    Published(T),
    Staged(T),
}

#[derive(Debug, PartialEq)]
pub struct Listing<T, E> {
    pub entries: Vec<Entry<T>>,
    pub staged_warning: Option<E>,
}

pub fn list<C: ArtifactCatalog>(
    catalog: &C,
    lease: &LeaseId,
    filter: &Filter<'_>,
) -> Result<Listing<C::Entry, C::Error>, C::Error> {
    let published = catalog.published_entries(lease, filter)?;
    let mut listing = Listing {
        entries: published.into_iter().map(Entry::Published).collect(),
        staged_warning: None,
    };
    if filter.includes_staged() {
        match catalog.staged_entries(lease) {
            Ok(rows) => listing.entries.extend(rows.into_iter().map(Entry::Staged)),
            Err(StagedError::Unavailable(reason)) => listing.staged_warning = Some(reason),
            Err(StagedError::Invalid(reason)) => return Err(reason),
        }
    }
    Ok(listing)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_keep_literal_slashes_but_never_traverse() {
        let literal = "/docs//a b%2F/";
        assert_eq!(ArtifactName::new(literal).unwrap().as_str(), literal);
        for invalid in ["", ".", "a/../b", "a/."] {
            assert_eq!(ArtifactName::new(invalid), None);
        }
    }

    struct Reader(&'static str, Option<&'static str>);
    impl ArtifactReader for Reader {
        type Error = ();
        fn published(&self, _: &LeaseId, _: &Lookup<'_>) -> Result<Published, ()> {
            Ok(Published {
                whole: "  original\n".into(),
                kind: self.0.into(),
                content: self.1.map(String::from),
            })
        }
    }

    #[test]
    fn content_depends_on_kind_and_presence_not_truthiness() {
        let lease = LeaseId::new("lease").unwrap();
        let lookup = Lookup {
            name: &ArtifactName::new("report").unwrap(),
            node: None,
            scope: None,
            epoch: None,
        };
        let read = |kind, text| get(&Reader(kind, text), &lease, &lookup, true);
        assert_eq!(
            read("git_commit", Some("unexpected")),
            Err(GetError::GitCommit)
        );
        assert_eq!(read("asset", None), Ok(Retrieval::Content(String::new())));
        assert_eq!(
            read("future", Some("")),
            Ok(Retrieval::Content(String::new()))
        );
        assert_eq!(
            read("future", None),
            Err(GetError::UnknownWithoutContent("future".into()))
        );
        assert_eq!(
            get(&Reader("future", None), &lease, &lookup, false),
            Ok(Retrieval::Whole("  original\n".into()))
        );
    }

    struct Catalog {
        published: Result<Vec<u8>, &'static str>,
        staged: Option<Result<Vec<u8>, StagedError<&'static str>>>,
    }
    impl ArtifactCatalog for Catalog {
        type Entry = u8;
        type Error = &'static str;
        fn published_entries(&self, _: &LeaseId, _: &Filter<'_>) -> Result<Vec<u8>, Self::Error> {
            self.published.clone()
        }
        fn staged_entries(&self, _: &LeaseId) -> Result<Vec<u8>, StagedError<Self::Error>> {
            self.staged
                .as_ref()
                .expect("unexpected staged request")
                .clone()
        }
    }

    #[test]
    fn published_must_succeed_first_and_only_node_scope_adds_staged() {
        let lease = LeaseId::new("lease").unwrap();
        let mut catalog = Catalog {
            published: Err("bad published"),
            staged: None,
        };
        let read = |c: &Catalog, scope| {
            list(
                c,
                &lease,
                &Filter {
                    scope,
                    all_epochs: true,
                },
            )
        };
        assert_eq!(read(&catalog, None), Err("bad published"));
        catalog.published = Ok(vec![2, 1]);
        for scope in ["graph", "system"] {
            assert_eq!(
                read(&catalog, Some(scope)).unwrap().entries,
                [Entry::Published(2), Entry::Published(1)]
            );
        }
        catalog.staged = Some(Ok(vec![1]));
        for scope in [None, Some("node")] {
            assert_eq!(
                read(&catalog, scope).unwrap().entries,
                [Entry::Published(2), Entry::Published(1), Entry::Staged(1)]
            );
        }
    }

    #[test]
    fn only_unavailable_staged_entries_degrade_to_a_warning() {
        let lease = LeaseId::new("lease").unwrap();
        let filter = Filter {
            scope: None,
            all_epochs: false,
        };
        let mut catalog = Catalog {
            published: Ok(vec![1]),
            staged: Some(Err(StagedError::Unavailable("offline"))),
        };
        assert_eq!(
            list(&catalog, &lease, &filter),
            Ok(Listing {
                entries: vec![Entry::Published(1)],
                staged_warning: Some("offline")
            })
        );
        catalog.staged = Some(Err(StagedError::Invalid("bad staged")));
        assert_eq!(list(&catalog, &lease, &filter), Err("bad staged"));
    }
}
