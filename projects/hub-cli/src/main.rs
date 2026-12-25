use fleet_cli_core::{Authority, Client, Failure, Input, setting_names};
use std::process::ExitCode;
mod api {
    include!(concat!(env!("OUT_DIR"), "/hub.rs"));
}
mod access;
#[cfg(test)]
mod authority_tests;
mod automation;
mod checks;
mod connections;
mod diagnostics;
mod direct_work;
mod findings;
mod governance;
mod icon;
mod listing;
mod project_option;
mod projects;
mod queue;
mod registry;
mod sessions;
mod settings;
mod status;
mod submit;
mod view;
fn main() -> ExitCode {
    // SAFETY: no runtime or threads have been started.
    unsafe {
        fleet_cli_core::run(
            "hub",
            env!("CARGO_PKG_VERSION"),
            include_str!("../commands.json"),
            dispatch,
        )
    }
}
fn dispatch(i: &Input) -> Result<String, Failure> {
    // Supersession names a finding, not the signed-in actor.
    if i.given("by") && i.command() != "finding supersede" {
        eprintln!("warning: --by is deprecated and ignored; the hub records the signed-in caller");
    }
    let base = i
        .arg("hub-url")
        .filter(|s| !s.is_empty())
        .or_else(|| i.var(setting_names::HUB_URL.name))
        .unwrap_or("http://127.0.0.1:8421")
        .trim_end_matches('/');
    let sessions = sessions::Sessions::new(i, base);
    let client = Client::new(
        api::contract(),
        i.command(),
        base,
        Authority::Hub {
            tenant: i.arg("tenant").filter(|s| !s.is_empty()).map(str::to_owned),
            bearer: sessions.bearer(),
        },
        i.parent.clone(),
    )?;
    let result = match i.area() {
        "access" => access::run(
            i,
            &client.port()?,
            &sessions,
            access::LoginPorts {
                open: &|url| access::open_browser(i.var("BROWSER"), url),
                bind: &access::bind_loopback,
                rng: &mut rand::rng(),
                clock: &fleet_cli_core::clock::Monotonic,
            },
        ),
        "governance" => governance::run(i, &client.port()?),
        "projects" => projects::run(i, &client.port()?),
        "connections" => connections::run(i, &client.port()?),
        "settings" => settings::run(i, &client.port()?),
        "automation" => automation::run(i, &client.port()?),
        "findings" => findings::run(i, &client.port()?),
        "diagnostics" => diagnostics::run(i, &client.port()?),
        "queue" if i.command() == "status" => status::run(i, &client.port()?),
        "queue" => queue::run(i, &client.port()?),
        "registry" => registry::run(i, &client.port()?),
        "submit" => submit::run(i, &client.port()?),
        "direct_work" => direct_work::run(i, &client.port()?),
        area => unreachable!("unknown Hub command area {area}"),
    };
    result.map_err(|e| refuse(client, e))
}
fn refuse(client: Client, e: Failure) -> Failure {
    let Failure::Refusal(p) = &e else { return e };
    let mut lines = Vec::new();
    match p.kind.as_str() {
        "tenant-required" | "tenant-not-found" => {
            if p.kind == "tenant-required" {
                lines.push("you belong to several tenants\u{1e}name the one to act in with --tenant <tenant_id>\u{1f}".into())
            } else if let Some(t) = client.tenant() {
                lines.push(format!("no tenant {t} you can enter — it does not exist, it is closed, or you are not its member"))
            } else {
                return e;
            }
            if let Ok(me) = api::me(&client.diagnostic_port())
                && !me.value.tenants.is_empty()
            {
                lines.push("your tenants:".into());
                for t in me.value.tenants {
                    lines.push(format!("  {}  {}  ({})", t.tenant_id, t.name, t.role))
                }
            }
        }
        "project-required" => {
            lines.push("this tenant holds several projects\u{1e}name the one to act in with --project <id|slug>\u{1f}".into());
            for row in p.detail["projects"].as_array().into_iter().flatten() {
                if let (Some(id), Some(slug), Some(name)) = (
                    row["project_id"].as_str(),
                    row["slug"].as_str(),
                    row["name"].as_str(),
                ) {
                    if lines.len() == 1 {
                        lines.push("its projects:".into())
                    }
                    lines.push(format!("  {id}  {slug}  {name}"))
                }
            }
        }
        "authentication-required" | "authentication-revoked" | "authentication-unresolved" => {
            lines.push("not authenticated\u{1e}run `winter hub login`\u{1f}".into())
        }
        _ => return e,
    }
    Failure::local(lines.join("\n"))
}
