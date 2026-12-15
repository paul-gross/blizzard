//! Host runner selection and local pause control.
use crate::RunnerId;
use alloc::{string::String, vec::Vec};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Registration {
    Missing,
    Registered(RunnerId),
    // Keep malformed records visible for disambiguation, but never target them.
    Invalid(String),
}

impl Registration {
    pub fn from_id(id: Option<String>) -> Self {
        match id {
            None => Self::Missing,
            Some(id) => RunnerId::new(&id).map_or(Self::Invalid(id), Self::Registered),
        }
    }

    pub fn reported_id(&self) -> Option<&str> {
        match self {
            Self::Missing => None,
            Self::Registered(id) => Some(id.as_str()),
            Self::Invalid(id) => Some(id),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Runner {
    pub registration: Registration,
    pub name: String,
    pub state: String,
    pub served: bool,
    pub halted_reasons: Vec<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Policy {
    Served,
    Retire,
    TokenSet,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Target {
    pub name: String,
    pub id: RunnerId,
    pub halted: bool,
}

#[derive(Debug, PartialEq, Eq)]
pub enum SelectionError {
    NotFound(Vec<Runner>),
    Ambiguous {
        inventory: Vec<Runner>,
        matches: Vec<Runner>,
    },
    Unserved {
        runner: Runner,
        serves_others: bool,
    },
    MissingId(String),
    InvalidId,
}

/// The one match rule: a selector names a runner by its name or its id.
pub fn names_selector(name: Option<&str>, id: Option<&str>, selector: Option<&str>) -> bool {
    selector.is_none_or(|s| name == Some(s) || id == Some(s))
}

#[derive(Debug, PartialEq, Eq)]
pub enum EntryError {
    NoMatch,
    Several,
}

/// Pick the one runner entry of a host file a selector names. An entry needs
/// no registered id: a runner that has not joined its hub yet is still a
/// runner of the file.
pub fn select_entry<'a, T>(
    entries: &'a [T],
    selector: Option<&str>,
    key: impl Fn(&T) -> (Option<&str>, Option<&str>),
) -> Result<&'a T, EntryError> {
    let mut found = entries.iter().filter(|e| {
        let (name, id) = key(e);
        names_selector(name, id, selector)
    });
    let entry = found.next().ok_or(EntryError::NoMatch)?;
    if found.next().is_some() {
        return Err(EntryError::Several);
    }
    Ok(entry)
}

pub fn select(
    rows: Vec<Runner>,
    selector: Option<&str>,
    policy: Policy,
) -> Result<Target, SelectionError> {
    let matches = |r: &Runner| {
        (policy != Policy::Retire || r.registration != Registration::Missing)
            && names_selector(Some(&r.name), r.registration.reported_id(), selector)
    };
    let candidates: Vec<_> = rows.iter().filter(|r| matches(r)).collect();
    let row = match candidates.as_slice() {
        [] => return Err(SelectionError::NotFound(rows)),
        [row] => *row,
        _ => {
            return Err(SelectionError::Ambiguous {
                matches: candidates.into_iter().cloned().collect(),
                inventory: rows,
            });
        }
    };
    if policy == Policy::Served && !row.served {
        return Err(SelectionError::Unserved {
            runner: row.clone(),
            serves_others: rows.iter().any(|r| r.served),
        });
    }
    let id = match &row.registration {
        Registration::Registered(id) => id.clone(),
        Registration::Missing => return Err(SelectionError::MissingId(row.name.clone())),
        Registration::Invalid(_) => return Err(SelectionError::InvalidId),
    };
    Ok(Target {
        name: row.name.clone(),
        id,
        halted: row.state == "halted",
    })
}

pub trait Discovery {
    type Error;
    fn discover(&self) -> Result<Vec<Runner>, Self::Error>;
}

#[derive(Debug, PartialEq, Eq)]
pub enum Error<E> {
    Host(E),
    Selection(SelectionError),
}

pub fn resolve<D: Discovery>(
    host: &D,
    selector: Option<&str>,
    policy: Policy,
) -> Result<Target, Error<D::Error>> {
    let rows = host.discover().map_err(Error::Host)?;
    select(rows, selector, policy).map_err(Error::Selection)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Action {
    Pause,
    Resume,
}

#[derive(Debug, PartialEq, Eq)]
pub struct ControlResult {
    pub name: String,
    pub hub_pause: Option<Registration>,
}

pub trait Control: Discovery {
    fn set_local_pause(
        &self,
        id: &RunnerId,
        action: Action,
        actor: &str,
    ) -> Result<ControlResult, Self::Error>;
}

pub fn control<C: Control>(
    host: &C,
    selector: Option<&str>,
    action: Action,
    actor: &str,
) -> Result<ControlResult, Error<C::Error>> {
    let target = resolve(host, selector, Policy::Served)?;
    host.set_local_pause(&target.id, action, actor)
        .map_err(Error::Host)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn halted(id: Option<&str>, served: bool) -> Runner {
        Runner {
            registration: Registration::from_id(id.map(String::from)),
            name: "north".into(),
            state: "halted".into(),
            served,
            halted_reasons: vec!["bad configuration".into()],
        }
    }

    type Named = (&'static str, Option<&'static str>);

    fn key(e: &Named) -> (Option<&str>, Option<&str>) {
        (Some(e.0), e.1)
    }

    #[test]
    fn a_host_file_entry_is_picked_by_name_or_id() {
        let entries: [Named; 2] = [("north", Some("r1")), ("south", None)];
        assert_eq!(select_entry(&entries, Some("north"), key), Ok(&entries[0]));
        assert_eq!(select_entry(&entries, Some("r1"), key), Ok(&entries[0]));
        assert_eq!(select_entry(&entries, Some("south"), key), Ok(&entries[1]));
        assert_eq!(select_entry(&entries[1..], None, key), Ok(&entries[1]));
    }

    #[test]
    fn a_host_file_entry_is_refused_when_none_or_several_match() {
        let entries: [Named; 2] = [("north", None), ("south", None)];
        assert_eq!(
            select_entry(&entries, Some("west"), key),
            Err(EntryError::NoMatch)
        );
        assert_eq!(select_entry(&entries, None, key), Err(EntryError::Several));
        assert_eq!(
            select_entry(&entries[..0], None, key),
            Err(EntryError::NoMatch)
        );
    }

    #[test]
    fn only_retirement_filters_before_resolving_a_name() {
        let rows = vec![halted(None, false), halted(Some("r1"), true)];
        let by_name = |policy| select(rows.clone(), Some("north"), policy);
        assert_eq!(by_name(Policy::Retire).unwrap().id.as_str(), "r1");
        for policy in [Policy::TokenSet, Policy::Served] {
            assert_eq!(
                by_name(policy),
                Err(SelectionError::Ambiguous {
                    inventory: rows.clone(),
                    matches: rows.clone()
                })
            );
        }
        assert_eq!(
            select(vec![halted(None, false)], None, Policy::TokenSet),
            Err(SelectionError::MissingId("north".into()))
        );
    }

    #[test]
    fn membership_can_repair_or_retire_an_unserved_runner() {
        let row = halted(Some("r1"), false);
        for policy in [Policy::TokenSet, Policy::Retire] {
            assert!(
                select(vec![row.clone()], Some("r1"), policy)
                    .unwrap()
                    .halted
            );
        }
        assert_eq!(
            select(vec![row.clone()], None, Policy::Served),
            Err(SelectionError::Unserved {
                runner: row,
                serves_others: false
            })
        );
    }

    #[test]
    fn invalid_ids_do_not_preempt_selection() {
        let rows = vec![halted(Some(".."), true), halted(Some("r1"), true)];
        assert_eq!(
            select(rows.clone(), Some(".."), Policy::Served),
            Err(SelectionError::InvalidId)
        );
        assert_eq!(
            select(rows, Some("r1"), Policy::Served)
                .unwrap()
                .id
                .as_str(),
            "r1"
        );
    }

    #[derive(Default)]
    struct Host {
        rows: Vec<Runner>,
        writes: core::cell::RefCell<Vec<(RunnerId, Action, String)>>,
    }

    impl Discovery for Host {
        type Error = ();
        fn discover(&self) -> Result<Vec<Runner>, ()> {
            Ok(self.rows.clone())
        }
    }

    impl Control for Host {
        fn set_local_pause(
            &self,
            id: &RunnerId,
            action: Action,
            actor: &str,
        ) -> Result<ControlResult, ()> {
            self.writes
                .borrow_mut()
                .push((id.clone(), action, actor.into()));
            Ok(ControlResult {
                name: "north".into(),
                hub_pause: Some(Registration::Missing),
            })
        }
    }

    #[test]
    fn control_requires_a_unique_served_runner_and_uses_its_id() {
        let mut host = Host::default();
        assert_eq!(
            control(&host, None, Action::Pause, "ops"),
            Err(Error::Selection(SelectionError::NotFound(vec![])))
        );
        host.rows.push(halted(Some("r1"), false));
        assert!(control(&host, None, Action::Pause, "ops").is_err());
        host.rows.push(halted(Some("r2"), true));
        assert!(control(&host, Some("north"), Action::Resume, "ops").is_err());
        assert!(host.writes.borrow().is_empty());

        // A hub-halted runner can still serve its own routes.
        host.rows.remove(0);
        for action in [Action::Pause, Action::Resume] {
            let result = control(&host, Some("north"), action, "ops").unwrap();
            assert_eq!(result.hub_pause, Some(Registration::Missing));
            assert_eq!(
                host.writes.take(),
                [(RunnerId::new("r2").unwrap(), action, "ops".into())]
            );
        }
    }
}
