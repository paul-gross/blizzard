//! A project can be looked up by slug. Its links must still belong to the
//! resolved project, even if the slug changes hands during the read.
use crate::ProjectId;
use alloc::{string::String, vec::Vec};

pub trait ProjectSource {
    type Error;
    type Project;
    type Sources;
    type Repositories;

    fn project(&self) -> Result<(Self::Project, ProjectId), Self::Error>;
    /// The links and the owning project id each link row names.
    fn sources(&self, owner: &ProjectId) -> Result<(Self::Sources, Vec<String>), Self::Error>;
    fn repositories(
        &self,
        owner: &ProjectId,
    ) -> Result<(Self::Repositories, Vec<String>), Self::Error>;
}

pub struct Detail<P: ProjectSource> {
    pub project: P::Project,
    pub sources: P::Sources,
    pub repositories: P::Repositories,
}

#[derive(Debug, PartialEq, Eq)]
pub enum ReadError<E> {
    Source(E),
    /// A source link belongs to another project: the slug changed hands mid-read.
    MixedSources,
    /// A repository link belongs to another project.
    MixedRepositories,
}

pub fn read<P: ProjectSource>(source: &P) -> Result<Detail<P>, ReadError<P::Error>> {
    let (project, owner) = source.project().map_err(ReadError::Source)?;
    let (sources, owners) = source.sources(&owner).map_err(ReadError::Source)?;
    if !owner.owns_all(owners.iter().map(String::as_str)) {
        return Err(ReadError::MixedSources);
    }
    let (repositories, owners) = source.repositories(&owner).map_err(ReadError::Source)?;
    if !owner.owns_all(owners.iter().map(String::as_str)) {
        return Err(ReadError::MixedRepositories);
    }
    Ok(Detail {
        project,
        sources,
        repositories,
    })
}

impl ProjectId {
    pub fn owns_all<'a>(&self, mut owners: impl Iterator<Item = &'a str>) -> bool {
        owners.all(|id| id == self.as_str())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use core::cell::RefCell;

    struct Fake {
        sources: Vec<&'static str>,
        repositories: Vec<&'static str>,
        calls: RefCell<Vec<&'static str>>,
    }

    impl Fake {
        fn new(sources: &[&'static str], repositories: &[&'static str]) -> Self {
            Self {
                sources: sources.into(),
                repositories: repositories.into(),
                calls: RefCell::default(),
            }
        }
    }

    impl ProjectSource for Fake {
        type Error = &'static str;
        type Project = ();
        type Sources = usize;
        type Repositories = usize;

        fn project(&self) -> Result<((), ProjectId), Self::Error> {
            Ok(((), ProjectId::new("p").unwrap()))
        }
        fn sources(&self, _: &ProjectId) -> Result<(usize, Vec<String>), Self::Error> {
            self.calls.borrow_mut().push("sources");
            Ok((
                self.sources.len(),
                self.sources.iter().map(|s| (*s).into()).collect(),
            ))
        }
        fn repositories(&self, _: &ProjectId) -> Result<(usize, Vec<String>), Self::Error> {
            self.calls.borrow_mut().push("repositories");
            Ok((
                self.repositories.len(),
                self.repositories.iter().map(|s| (*s).into()).collect(),
            ))
        }
    }

    #[test]
    fn reject_a_mixed_snapshot() {
        let owner = ProjectId::new("p").unwrap();
        assert!(owner.owns_all(core::iter::empty()));
        assert!(!owner.owns_all(["p", "other"].into_iter()));
    }

    #[test]
    fn a_consistent_snapshot_is_returned_whole() {
        let detail = read(&Fake::new(&["p", "p"], &["p"])).ok().unwrap();
        assert_eq!((detail.sources, detail.repositories), (2, 1));
    }

    #[test]
    fn mixed_sources_are_refused_before_repositories_are_read() {
        let fake = Fake::new(&["p", "other"], &["p"]);
        assert_eq!(read(&fake).err(), Some(ReadError::MixedSources));
        assert_eq!(*fake.calls.borrow(), ["sources"]);
    }

    #[test]
    fn mixed_repositories_are_refused() {
        let fake = Fake::new(&["p"], &["other"]);
        assert_eq!(read(&fake).err(), Some(ReadError::MixedRepositories));
        assert_eq!(*fake.calls.borrow(), ["sources", "repositories"]);
    }
}
