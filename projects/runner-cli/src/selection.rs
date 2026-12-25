use crate::api;
use fleet_cli_core::{Failure, Input, Port};
use fleet_cli_domain::RunnerId;
use fleet_cli_domain::selection::{
    self, Discovery, Error, Policy, Registration, Runner, SelectionError, Target,
};

pub(crate) struct Host<'a, T>(pub &'a Port<T>);

impl<T> Discovery for Host<'_, T> {
    type Error = Failure;

    fn discover(&self) -> Result<Vec<Runner>, Failure> {
        Ok(api::discover(self.0)?
            .value
            .items
            .into_iter()
            .map(|row| Runner {
                registration: Registration::from_id(row.runner_id),
                name: row.name,
                state: row.state,
                served: row.served,
                halted_reasons: row.halted_reasons,
            })
            .collect())
    }
}

pub(crate) fn runner_id(i: &Input, c: &Port<impl Sized>) -> Result<RunnerId, Failure> {
    Ok(target(i, c, Policy::Served)?.id)
}

pub(crate) fn target(i: &Input, c: &Port<impl Sized>, policy: Policy) -> Result<Target, Failure> {
    selection::resolve(&Host(c), i.arg("runner"), policy)
        .map_err(|e| failure(i, c.peer(), policy, e))
}

pub(crate) fn failure(i: &Input, peer: &str, policy: Policy, e: Error<Failure>) -> Failure {
    match e {
        Error::Host(e) => e,
        Error::Selection(e) => diagnostic(i.command(), peer, i.arg("runner"), policy, e),
    }
}

fn diagnostic(
    verb: &str,
    peer: &str,
    selector: Option<&str>,
    policy: Policy,
    e: SelectionError,
) -> Failure {
    let host = format!("{verb}: the host at {peer}");
    let missing = matches!(e, SelectionError::NotFound(_));
    let rows = match e {
        SelectionError::NotFound(rows) => rows,
        SelectionError::Ambiguous { inventory, matches } => {
            if policy == Policy::Served {
                matches
            } else {
                inventory
            }
        }
        SelectionError::Unserved {
            runner,
            serves_others,
        } => {
            let named = format!(
                "runner {} ({})",
                runner.name,
                runner.registration.reported_id().unwrap_or("no id")
            );
            let condition = if runner.state == "starting" {
                "is starting: the host serves it once its tick has started it".into()
            } else {
                format!("is halted: {}", runner.halted_reasons.join("; "))
            };
            return Failure::local(if serves_others {
                format!("{host} holds {named}, which {condition}")
            } else {
                format!("{host} serves no runner: {named} {condition}")
            });
        }
        SelectionError::MissingId(name) => {
            return Failure::local(if policy == Policy::TokenSet {
                format!("token set: runner {name} has no id, so it holds no hub token to set")
            } else {
                format!("{host} returned no runner id")
            });
        }
        SelectionError::InvalidId => return Failure::local("invalid runner id"),
    };
    if policy != Policy::Served {
        return record_error(&rows, peer, selector, missing, policy == Policy::Retire);
    }
    let choices = rows
        .iter()
        .map(|item| {
            format!(
                "{} ({}, {})",
                item.name,
                item.registration.reported_id().unwrap_or("no id"),
                item.state
            )
        })
        .collect::<Vec<_>>()
        .join(", ");
    Failure::local(match (missing, selector) {
        (true, None) => format!("{host} serves no runner: none"),
        (true, Some(s)) => format!(
            "{host} holds no runner {}: {}",
            fleet_cli_core::quote(s),
            if rows.is_empty() { "none" } else { &choices }
        ),
        (false, None) => {
            format!("{host} holds several runners\u{1e}name one with --runner: {choices}\u{1f}")
        }
        (false, Some(s)) => format!(
            "{verb}: --runner {} matches several runners on the host at {peer}\u{1e}name one by id: {choices}\u{1f}",
            fleet_cli_core::quote(s),
        ),
    })
}

fn record_error(
    rows: &[Runner],
    peer: &str,
    selector: Option<&str>,
    missing: bool,
    retire: bool,
) -> Failure {
    let names = rows
        .iter()
        .map(|r| {
            format!(
                "{} ({})",
                r.name,
                r.registration.reported_id().unwrap_or("no id")
            )
        })
        .collect::<Vec<_>>()
        .join(", ");
    let host = if retire {
        "the running host"
    } else {
        "token set: the host"
    };
    let reason = if missing {
        format!(
            "holds no runner {}",
            selector.map_or("None".into(), |s| format!("'{s}'"))
        )
    } else if retire {
        "holds several runners of that name".into()
    } else {
        "holds several runners".into()
    };
    let names = if names.is_empty() { "none" } else { &names };
    Failure::local(if missing || retire {
        format!("{host} at {peer} {reason}: {names}")
    } else {
        format!(
            "{host} at {peer} {reason}{}",
            fleet_cli_core::tip(&format!("name one: {names}"))
        )
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn selection_diagnostics_include_host_and_registration_context() {
        let message = |error| {
            diagnostic("start", "peer", None, Policy::Served, error)
                .message()
                .to_owned()
        };
        assert_eq!(
            message(SelectionError::NotFound(vec![])),
            "start: the host at peer serves no runner: none"
        );
        let runner = Runner {
            name: "north".into(),
            registration: Registration::from_id(Some("r1".into())),
            served: false,
            state: "halted".into(),
            halted_reasons: vec!["bad configuration".into()],
        };
        assert_eq!(
            message(SelectionError::Unserved {
                runner,
                serves_others: false
            }),
            "start: the host at peer serves no runner: runner north (r1) is halted: bad configuration"
        );
        assert_eq!(
            diagnostic(
                "token set",
                "peer",
                None,
                Policy::TokenSet,
                SelectionError::MissingId("north".into())
            )
            .message(),
            "token set: runner north has no id, so it holds no hub token to set"
        );
    }
}
