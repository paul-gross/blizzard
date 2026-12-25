use crate::api;
use fleet_cli_core::identity::{ELICITATION, LEASE_ID, LEASE_TOKEN, WORKER_URL};
use fleet_cli_core::{Authority, Client, Concept, Failure, Input, Port, segment};
use fleet_cli_domain::LeaseId;

pub(crate) fn run<C: Concept>(
    i: &Input,
    invoke: fn(&Input, &Port<C>) -> Result<String, Failure>,
) -> Result<String, Failure> {
    // A disagreeing pair of identity spellings ends the call before any request.
    i.check_identity()?;
    if i.command() == "session-end" && i.identity(ELICITATION)?.is_some() {
        return Ok(String::new());
    }
    let best_effort = matches!(i.command(), "heartbeat" | "session-end");
    // Command-specific validation precedes missing-environment diagnostics.
    let base = i.identity(WORKER_URL)?.unwrap_or("http://missing.invalid");
    let authority = Authority::Worker {
        lease_token: i.identity(LEASE_TOKEN)?.map(str::to_owned),
    };
    let client = match Client::new(
        api::contract(),
        i.command(),
        base,
        authority,
        i.parent.clone(),
    ) {
        Err(e) if best_effort => {
            eprintln!(
                "{}",
                fleet_cli_core::terminal(&format!("{}: {}; skipping", i.command(), e.message()))
            );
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
            eprintln!(
                "{}",
                fleet_cli_core::terminal(&format!("{}; skipping", err.message()))
            );
        }
        return Ok(String::new());
    }
    result
}

// A peer may echo the presented header in its refusal detail.
pub(crate) fn diagnostic(i: &Input, message: String) -> String {
    match i.identity_var(LEASE_TOKEN) {
        Some(token) => message.replace(token, "[redacted]"),
        None => message,
    }
}

pub(crate) fn lease_base(id: &LeaseId) -> Result<String, Failure> {
    Ok(format!("/api/leases/{}", segment(id.as_str())?))
}

pub(crate) fn lease(i: &Input, verb: &str) -> Result<LeaseId, Failure> {
    let id = i.identity(LEASE_ID)?.unwrap_or_default();
    if id.is_empty() || i.identity(WORKER_URL)?.is_none() {
        return Err(Failure::local(format!(
            "{verb}: no {}/{} in the environment",
            LEASE_ID.current, WORKER_URL.current
        )));
    }
    LeaseId::new(id).ok_or_else(|| Failure::local("invalid runner id"))
}
