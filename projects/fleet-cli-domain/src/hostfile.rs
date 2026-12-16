//! The checks a `[[runner]]` entry of the host file owes before a client acts
//! on it. The file's reader builds these values; this module judges them.
use alloc::{collections::BTreeSet, string::String, vec::Vec};

/// How a runner entry spelled `agents`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Agents {
    Absent,
    Count(i64),
    /// Present but not an integer.
    Other,
}

/// One `[[runner]].projects` entry. A field that is absent or not a string is `None`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Binding {
    pub project: Option<String>,
    pub workspace: Option<String>,
    pub names_agents: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Entry {
    pub name: Option<String>,
    pub id: Option<String>,
    pub agents: Agents,
    pub projects: Option<Vec<Binding>>,
}

#[derive(Debug, PartialEq, Eq)]
pub enum EntryError {
    NoProjects,
    IncompleteBinding,
    BindingAgents { project: String },
    ProjectRepeated { project: String },
    NoAgents,
    BadAgents,
}

fn named(field: &Option<String>) -> Option<&str> {
    field.as_deref().map(str::trim).filter(|s| !s.is_empty())
}

/// The workspace each of the entry's project bindings names, in order.
pub fn bound_workspaces(entry: &Entry) -> Result<Vec<String>, EntryError> {
    let projects = entry.projects.as_ref().ok_or(EntryError::NoProjects)?;
    let mut seen = BTreeSet::new();
    let mut bound = Vec::new();
    for binding in projects {
        let project = named(&binding.project).ok_or(EntryError::IncompleteBinding)?;
        let workspace = named(&binding.workspace).ok_or(EntryError::IncompleteBinding)?;
        if binding.names_agents {
            return Err(EntryError::BindingAgents {
                project: project.into(),
            });
        }
        if !seen.insert(project) {
            return Err(EntryError::ProjectRepeated {
                project: project.into(),
            });
        }
        bound.push(workspace.into());
    }
    match entry.agents {
        Agents::Absent if !bound.is_empty() => Err(EntryError::NoAgents),
        Agents::Other => Err(EntryError::BadAgents),
        Agents::Count(n) if n < 1 => Err(EntryError::BadAgents),
        _ => Ok(bound),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn binding(project: &str, workspace: &str) -> Binding {
        Binding {
            project: Some(project.into()),
            workspace: Some(workspace.into()),
            names_agents: false,
        }
    }

    fn entry(agents: Agents, projects: Option<Vec<Binding>>) -> Entry {
        Entry {
            name: Some("north".into()),
            id: None,
            agents,
            projects,
        }
    }

    #[test]
    fn a_valid_entry_yields_its_workspaces_in_order() {
        let e = entry(
            Agents::Count(2),
            Some(vec![binding("a", "w1"), binding(" b ", " w2 ")]),
        );
        assert_eq!(bound_workspaces(&e), Ok(vec!["w1".into(), "w2".into()]));
        assert_eq!(
            bound_workspaces(&entry(Agents::Absent, Some(vec![]))),
            Ok(vec![])
        );
    }

    #[test]
    fn an_entry_is_refused_for_each_malformed_part() {
        let ok = || vec![binding("a", "w")];
        assert_eq!(
            bound_workspaces(&entry(Agents::Count(1), None)),
            Err(EntryError::NoProjects)
        );
        for broken in [
            Binding {
                project: None,
                ..binding("a", "w")
            },
            Binding {
                workspace: Some("  ".into()),
                ..binding("a", "w")
            },
        ] {
            assert_eq!(
                bound_workspaces(&entry(Agents::Count(1), Some(vec![broken]))),
                Err(EntryError::IncompleteBinding)
            );
        }
        let with_agents = Binding {
            names_agents: true,
            ..binding("a", "w")
        };
        assert_eq!(
            bound_workspaces(&entry(Agents::Count(1), Some(vec![with_agents]))),
            Err(EntryError::BindingAgents {
                project: "a".into()
            })
        );
        assert_eq!(
            bound_workspaces(&entry(
                Agents::Count(1),
                Some(vec![binding("a", "w"), binding("a", "x")])
            )),
            Err(EntryError::ProjectRepeated {
                project: "a".into()
            })
        );
        assert_eq!(
            bound_workspaces(&entry(Agents::Absent, Some(ok()))),
            Err(EntryError::NoAgents)
        );
        for agents in [Agents::Other, Agents::Count(0), Agents::Count(-3)] {
            assert_eq!(
                bound_workspaces(&entry(agents, Some(ok()))),
                Err(EntryError::BadAgents)
            );
        }
    }
}
