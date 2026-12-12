//! A project can be looked up by slug. Its links must still belong to the
//! resolved project, even if the slug changes hands during the read.
use crate::ProjectId;

pub trait ProjectSource {
    type Error;
    type Project;
    type Sources;
    type Repositories;

    fn project(&self) -> Result<(Self::Project, ProjectId), Self::Error>;
    fn sources(&self, owner: &ProjectId) -> Result<Self::Sources, Self::Error>;
    fn repositories(&self, owner: &ProjectId) -> Result<Self::Repositories, Self::Error>;
}

pub struct Detail<P: ProjectSource> {
    pub project: P::Project,
    pub sources: P::Sources,
    pub repositories: P::Repositories,
}

pub fn read<P: ProjectSource>(source: &P) -> Result<Detail<P>, P::Error> {
    let (project, owner) = source.project()?;
    Ok(Detail {
        project,
        sources: source.sources(&owner)?,
        repositories: source.repositories(&owner)?,
    })
}

impl ProjectId {
    pub fn owns_all<'a>(&self, mut owners: impl Iterator<Item = &'a str>) -> bool {
        owners.all(|id| id == self.as_str())
    }
}

#[test]
fn reject_a_mixed_snapshot() {
    let owner = ProjectId::new("p").unwrap();
    assert!(owner.owns_all(core::iter::empty()));
    assert!(!owner.owns_all(["p", "other"].into_iter()));
}
