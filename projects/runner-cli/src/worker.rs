use crate::api;
use fleet_cli_core::{Authority, Client, Concept, Failure, Input, Port, segment};
use fleet_cli_domain::LeaseId;

pub(crate) fn run<C: Concept>(
    i: &Input,
    invoke: fn(&Input, &Port<C>) -> Result<String, Failure>,
) -> Result<String, Failure> {
    if i.command() == "session-end" && i.var("BLIZZARD_ELICITATION").is_some() {
        return Ok(String::new());
    }
    let best_effort = matches!(i.command(), "heartbeat" | "session-end");
    // Command-specific validation precedes missing-environment diagnostics.
    let base = i
        .var("BLIZZARD_RUNNER_URL")
        .unwrap_or("http://missing.invalid");
    let authority = Authority::Worker {
        lease_token: i.var("BLIZZARD_LEASE_TOKEN").map(str::to_owned),
    };
    let client = match Client::new(
        api::contract(),
        i.command(),
        base,
        authority,
        i.parent.clone(),
    ) {
        Err(e) if best_effort => {
            eprintln!("{}: {}; skipping", i.command(), e.message());
            return Ok(String::new());
        }
        result => result?,
    };
    let result = invoke(i, &client.port()?).map_err(|err| match err {
        Failure::Message(message) => Failure::local(diagnostic(i, message)),
        other => other,
    });
    if best_effort {
        if let Err(err) = result {
            eprintln!("{}; skipping", err.message());
        }
        return Ok(String::new());
    }
    result
}

// A peer may echo the presented header in its refusal detail.
pub(crate) fn diagnostic(i: &Input, message: String) -> String {
    match i.var("BLIZZARD_LEASE_TOKEN").filter(|s| !s.is_empty()) {
        Some(token) => message.replace(token, "[redacted]"),
        None => message,
    }
}

pub(crate) fn unreadable<C>(c: &Port<C>) -> Failure {
    Failure::local(format!(
        "{}: unreadable answer from the runner at {} — restart it on this build (1 validation error)",
        c.operation(),
        c.peer()
    ))
}

pub(crate) fn lease_base(id: &LeaseId) -> Result<String, Failure> {
    Ok(format!("/api/leases/{}", segment(id.as_str())?))
}

pub(crate) fn lease(i: &Input, verb: &str) -> Result<LeaseId, Failure> {
    let id = i.var("BLIZZARD_LEASE_ID").unwrap_or_default();
    if id.is_empty() || i.var("BLIZZARD_RUNNER_URL").is_none_or(str::is_empty) {
        return Err(Failure::local(format!(
            "{verb}: no BLIZZARD_LEASE_ID/BLIZZARD_RUNNER_URL in the environment"
        )));
    }
    LeaseId::new(id).ok_or_else(|| Failure::local("invalid runner id"))
}
