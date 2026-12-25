use crate::api;
use fleet_cli_core::{Authority, Client, Failure, Input, setting_names};
use std::path::Path;

pub(crate) fn client(i: &Input) -> Result<Client, Failure> {
    match connect(i) {
        Err(e) if i.command() == "status" && i.has("json") && e.code() == 1 => {
            // A JSON message stays one line: its next step joins it as the Python client's does.
            let message = fleet_cli_core::joined(&e.message());
            println!("{}", serde_json::json!({"error":{"message":message}}));
            Err(Failure::exit(1))
        }
        other => other,
    }
}

fn connect(i: &Input) -> Result<Client, Failure> {
    if i.given("dir") && i.given("directory") && i.native("directory") != i.native("dir") {
        return Err(Failure::usage(
            "DIRECTORY and --dir name different directories",
        ));
    }
    let dir = i.native("directory").or_else(|| i.native("dir"));
    let url = i.arg("runner-url").filter(|_| {
        i.given("runner-url")
            || (!i.given("dir")
                && (dir.is_none() || i.os_var(setting_names::RUNNER_DIR.name).is_none()))
    });
    let (base, socket) = if let Some(base) = url {
        (base, None)
    } else {
        let dir = dir.map(Path::new).unwrap_or(Path::new("."));
        let socket = if dir == Path::new(".") {
            "host.sock".into()
        } else {
            dir.join("host.sock")
        };
        if !socket.exists() {
            return Err(Failure::local(format!(
                "no runner daemon is serving at {}\u{1e}start one with `winter-fleet runner host --dir {}`\u{1f}",
                socket.display(),
                dir.display()
            )));
        }
        ("http://runner", Some(socket))
    };
    Client::new(
        api::contract(),
        i.command(),
        base,
        Authority::Operator { socket },
        i.parent.clone(),
    )
}

pub(crate) fn http_label(status: u16) -> String {
    let phrase = match status {
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        409 => "Conflict",
        410 => "Gone",
        412 => "Precondition Failed",
        422 => "Unprocessable Entity",
        429 => "Too Many Requests",
        500 => "Internal Server Error",
        502 => "Bad Gateway",
        503 => "Service Unavailable",
        504 => "Gateway Timeout",
        _ => return status.to_string(),
    };
    format!("{status} {phrase}")
}

// Python's daemon.send() leaves refusals to the command; even flag-off carries
// the verb here. The raising GET path used by status handles flag-off directly.
pub(crate) fn refused(c: &fleet_cli_core::Port<impl Sized>, failure: Failure) -> Failure {
    let Failure::Refusal(p) = failure else {
        return failure;
    };
    Failure::local(format!("{}: {}", c.operation(), refusal_words(&p)))
}

pub(crate) fn refusal_words(p: &fleet_cli_core::Problem) -> String {
    let mut words = p
        .words
        .clone()
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| format!("HTTP {}", http_label(p.status)));
    let errors = &p.raw["errors"];
    if errors.as_object().is_some_and(|m| !m.is_empty())
        || errors.as_array().is_some_and(|a| !a.is_empty())
        || errors.as_str().is_some_and(|s| !s.is_empty())
    {
        words += &format!(": {}", fleet_cli_core::output(errors));
    }
    if let Some(kind) = p.raw["type"].as_str().filter(|s| !s.is_empty()) {
        words += &format!(" ({kind})");
    }
    words
}

pub(crate) fn probe(c: &fleet_cli_core::Port<impl Sized>) -> Result<(), Failure> {
    if c.request("GET", "/api/health").response()?.0 != 200 {
        return Err(Failure::local(format!(
            "no host is serving at {}",
            c.peer()
        )));
    }
    Ok(())
}
