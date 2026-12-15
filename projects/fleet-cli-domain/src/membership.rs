//! A runner host's membership decisions: which workspace a new runner joins,
//! how its projects and agents are laid out, and which workspace a prompt acts on.
use alloc::{string::String, vec::Vec};

#[derive(Debug, PartialEq, Eq)]
pub enum AddError {
    /// No `--workspace` was given and the host does not declare exactly one active workspace.
    WorkspaceUnnamed { active: Vec<String> },
    /// A named workspace is not an active workspace of the host.
    WorkspaceUnknown { given: String, active: Vec<String> },
    /// `--workspace` was neither given once nor once per project.
    WorkspaceCount { projects: usize },
    /// `--agents` was neither given once nor once per project.
    AgentsCount { projects: usize },
    /// An agents count is not a positive integer, or the total overflows.
    AgentsInvalid,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Binding {
    pub project: String,
    pub workspace: String,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Addition {
    pub bindings: Vec<Binding>,
    pub agents: u64,
    /// The runner takes the anthropic subscription, because one is active.
    pub anthropic: bool,
}

/// Decide how a new runner joins the host from the host's active workspaces and
/// the flags given. Workspaces are checked before agents.
pub fn plan_add(
    active: &[&str],
    anthropic_active: bool,
    projects: &[&str],
    workspaces: &[&str],
    agents: &[&str],
) -> Result<Addition, AddError> {
    let count = projects.len();
    let owned = |names: &[&str]| names.iter().map(|s| String::from(*s)).collect::<Vec<_>>();
    let sole;
    let workspaces = if workspaces.is_empty() {
        let [only] = active else {
            return Err(AddError::WorkspaceUnnamed {
                active: owned(active),
            });
        };
        sole = [*only];
        &sole[..]
    } else {
        workspaces
    };
    if let Some(unknown) = workspaces.iter().find(|ws| !active.contains(ws)) {
        return Err(AddError::WorkspaceUnknown {
            given: (*unknown).into(),
            active: owned(active),
        });
    }
    if workspaces.len() != 1 && workspaces.len() != count {
        return Err(AddError::WorkspaceCount { projects: count });
    }
    let bindings = projects
        .iter()
        .enumerate()
        .map(|(n, project)| Binding {
            project: (*project).into(),
            workspace: workspaces[n % workspaces.len()].into(),
        })
        .collect();
    if agents.len() > 1 && agents.len() != count {
        return Err(AddError::AgentsCount { projects: count });
    }
    let total = agents
        .iter()
        .try_fold(0u64, |sum, s| {
            s.parse::<u64>()
                .ok()
                .filter(|n| *n > 0)
                .and_then(|n| sum.checked_add(n))
        })
        .ok_or(AddError::AgentsInvalid)?;
    Ok(Addition {
        bindings,
        agents: total.max(1),
        anthropic: anthropic_active,
    })
}

/// The workspace a prompt acts on: the first active workspace a runner of the
/// host file is bound to, else the first active workspace.
pub fn home_workspace<'a, T>(
    bound: &[String],
    active: &'a [T],
    id: impl Fn(&T) -> &str,
) -> Option<&'a T> {
    bound
        .iter()
        .find_map(|b| active.iter().find(|w| id(w) == b))
        .or_else(|| active.first())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn add(
        active: &[&str],
        projects: &[&str],
        workspaces: &[&str],
        agents: &[&str],
    ) -> Result<Addition, AddError> {
        plan_add(active, true, projects, workspaces, agents)
    }

    #[test]
    fn the_sole_active_workspace_is_picked() {
        let plan = add(&["w"], &["a", "b"], &[], &[]).unwrap();
        let spaces: Vec<_> = plan.bindings.iter().map(|b| b.workspace.as_str()).collect();
        assert_eq!(spaces, ["w", "w"]);
    }

    #[test]
    fn none_or_several_workspaces_need_one_named() {
        for active in [&[][..], &["w1", "w2"][..]] {
            assert_eq!(
                add(active, &["a"], &[], &[]),
                Err(AddError::WorkspaceUnnamed {
                    active: active.iter().map(|s| String::from(*s)).collect()
                })
            );
        }
    }

    #[test]
    fn a_workspace_that_is_not_active_is_refused() {
        assert_eq!(
            add(&["w1"], &["a"], &["gone"], &[]),
            Err(AddError::WorkspaceUnknown {
                given: "gone".into(),
                active: vec!["w1".into()]
            })
        );
    }

    #[test]
    fn workspaces_fan_out_across_projects() {
        let plan = add(&["w1", "w2"], &["a", "b", "c"], &["w1", "w2", "w1"], &[]).unwrap();
        let spaces: Vec<_> = plan.bindings.iter().map(|b| b.workspace.as_str()).collect();
        assert_eq!(spaces, ["w1", "w2", "w1"]);
        let one = add(&["w1", "w2"], &["a", "b"], &["w2"], &[]).unwrap();
        assert!(one.bindings.iter().all(|b| b.workspace == "w2"));
        assert_eq!(
            add(&["w1", "w2"], &["a", "b", "c"], &["w1", "w2"], &[]),
            Err(AddError::WorkspaceCount { projects: 3 })
        );
    }

    #[test]
    fn agents_sum_and_default_to_one() {
        assert_eq!(
            add(&["w"], &["a", "b"], &[], &["2", "3"]).unwrap().agents,
            5
        );
        assert_eq!(add(&["w"], &["a"], &[], &["4"]).unwrap().agents, 4);
        assert_eq!(add(&["w"], &["a"], &[], &[]).unwrap().agents, 1);
        assert_eq!(
            add(&["w"], &["a", "b", "c"], &[], &["1", "2"]),
            Err(AddError::AgentsCount { projects: 3 })
        );
    }

    #[test]
    fn zero_and_overflowing_agents_are_refused() {
        for bad in [&["0"][..], &["x"][..], &["-1"][..]] {
            assert_eq!(add(&["w"], &["a"], &[], bad), Err(AddError::AgentsInvalid));
        }
        let max = "18446744073709551615";
        assert_eq!(
            add(&["w"], &["a", "b"], &[], &[max, "1"]),
            Err(AddError::AgentsInvalid)
        );
    }

    #[test]
    fn the_anthropic_subscription_is_defaulted_only_when_active() {
        assert!(plan_add(&["w"], true, &["a"], &[], &[]).unwrap().anthropic);
        assert!(!plan_add(&["w"], false, &["a"], &[], &[]).unwrap().anthropic);
    }

    #[test]
    fn the_home_workspace_is_the_first_bound_active_else_the_first_active() {
        let names = |names: &[&str]| names.iter().map(|s| String::from(*s)).collect::<Vec<_>>();
        let active = names(&["w1", "w2", "w3"]);
        let home = |bound: &[&str], active: &[String]| {
            home_workspace(&names(bound), active, |w| w.as_str()).cloned()
        };
        assert_eq!(home(&["gone", "w3", "w2"], &active), Some("w3".into()));
        assert_eq!(home(&["gone"], &active), Some("w1".into()));
        assert_eq!(home(&[], &active), Some("w1".into()));
        assert_eq!(home(&["w1"], &[]), None);
    }
}
