use crate::api::models::{
    HubAdminView, InvitationCreateResponse, InvitationListResponse, InvitationView, MemberView,
    TenantDeletionResponse, TenantView,
};
use crate::api::ports::Governance as Port;
use crate::listing::{list as listing, show};
use fleet_cli_core::{Failure, Input, output, segment};
use serde_json::json;
use std::io::{self, Write};

const TENANTS: &str = "/api/admin/tenants";
const MEMBERS: &str = "/api/members";
const ADMINS: &str = "/api/admin/hub-admins";
const INVITES: &str = "/api/invitations";

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    let arg = |key: &str| {
        i.arg(key)
            .ok_or_else(|| Failure::usage(format!("missing {key}")))
    };
    let cmd = i.command();
    Ok(match cmd {
        "tenant list" => show(
            i,
            c.request("GET", TENANTS).decode::<Vec<TenantView>>()?,
            |rows| {
                listing(rows, "no tenants", |r| {
                    let id = text(&r.tenant_id);
                    let name = text(&r.name);
                    if r.state == "deleting" {
                        format!(
                            "{id}  {name}  deleting since {}",
                            text(r.closed_at.as_deref().unwrap_or_default())
                        )
                    } else {
                        format!(
                            "{id}  {name}  open  created_at={}  by {}",
                            text(&r.created_at),
                            text(&r.created_by)
                        )
                    }
                })
            },
        ),
        "tenant create" => {
            let answer = c
                .request("POST", TENANTS)
                .header(fleet_cli_core::DOOR_HEADER, "cli")
                .json(json!({"name":arg("name")?,"admin_user_id":i.arg("admin")}))
                .decode::<TenantView>()?;
            show(i, answer, |r| {
                let admin = i
                    .arg("admin")
                    .map(|a| format!(" — {a} is its admin"))
                    .unwrap_or_default();
                format!(
                    "created tenant {}  {}{admin}",
                    text(&r.tenant_id),
                    text(&r.name)
                )
            })
        }
        "tenant rename" => {
            let answer = c
                .request(
                    "PATCH",
                    format!("{TENANTS}/{}", segment(arg("tenant_id")?)?),
                )
                .json(json!({"name":arg("name")?}))
                .decode::<TenantView>()?;
            show(i, answer, |r| {
                format!(
                    "tenant {} is now named {}",
                    text(&r.tenant_id),
                    text(&r.name)
                )
            })
        }
        "tenant delete" => {
            let id = arg("tenant_id")?;
            let path = format!("{TENANTS}/{}", segment(id)?);
            if !i.has("yes") {
                confirm(id)?;
            }
            match c.request("DELETE", path).decode::<TenantDeletionResponse>() {
                Err(Failure::Refusal(p)) if p.kind == "tenant-deleted" => {
                    if i.has("json") {
                        output(&json!({"tenant_id":id,"state":"deleted","rows_removed":null}))
                    } else {
                        format!("tenant {id} was already deleted")
                    }
                }
                other => show(i, other?, |r| {
                    if r.state == "deleting" {
                        format!(
                            "tenant {id} is closed and its deletion is underway; the hub finishes it in the background — 'winter hub tenant list' shows it until it is gone"
                        )
                    } else {
                        let removed = r
                            .rows_removed
                            .map(|n| n.to_string())
                            .unwrap_or_else(|| "null".into());
                        format!("deleted tenant {id} — {removed} rows removed")
                    }
                }),
            }
        }
        "member list" => show(
            i,
            c.request("GET", MEMBERS).decode::<Vec<MemberView>>()?,
            |rows| {
                listing(rows, "no members", |r| {
                    let admin = if r.hub_admin { "  [hub admin]" } else { "" };
                    format!(
                        "{}  {}  {}  email={}{admin}",
                        text(&r.user_id),
                        text(&r.username),
                        text(&r.role),
                        text(r.email.as_deref().unwrap_or_default())
                    )
                })
            },
        ),
        "admin list" => show(
            i,
            c.request("GET", ADMINS).decode::<Vec<HubAdminView>>()?,
            |rows| {
                listing(rows, "no hub administrators", |r| {
                    format!(
                        "{}  {}  email={}",
                        text(&r.user_id),
                        text(&r.username),
                        text(r.email.as_deref().unwrap_or_default())
                    )
                })
            },
        ),
        "member grant" => {
            let answer = c
                .request("PUT", format!("{MEMBERS}/{}", segment(arg("user_id")?)?))
                .json(json!({"role":arg("role")?}))
                .decode::<MemberView>()?;
            show(i, answer, |r| {
                format!(
                    "{} ({}) is now {}",
                    text(&r.user_id),
                    text(&r.username),
                    text(&r.role)
                )
            })
        }
        "admin grant" => {
            let answer = c
                .request("PUT", format!("{ADMINS}/{}", segment(arg("user_id")?)?))
                .decode::<HubAdminView>()?;
            show(i, answer, |r| {
                format!(
                    "{} ({}) is a hub administrator",
                    text(&r.user_id),
                    text(&r.username)
                )
            })
        }
        "member revoke" | "admin revoke" => {
            let id = arg("user_id")?;
            let path = if cmd == "member revoke" {
                MEMBERS
            } else {
                ADMINS
            };
            c.request("DELETE", format!("{path}/{}", segment(id)?))
                .send()?;
            if i.has("json") {
                output(&json!({"user_id":id,"revoked":true}))
            } else if cmd == "member revoke" {
                format!("revoked {}'s membership", text(id))
            } else {
                format!("{} is not a hub administrator", text(id))
            }
        }
        "invite list" => show(
            i,
            c.request("GET", INVITES)
                .decode::<InvitationListResponse>()?,
            |page| {
                listing(&page.invitations, "no invitations", |r| {
                    let by = r
                        .accepted_by
                        .as_deref()
                        .filter(|s| !s.is_empty())
                        .map(|s| format!(" by {s}"))
                        .unwrap_or_default();
                    format!(
                        "{}  {}  {}  {}{by}  issued by {}  expires_at={}",
                        text(&r.invitation_id),
                        text(&r.email),
                        text(&r.role),
                        text(&r.state),
                        text(&r.created_by),
                        text(&r.expires_at)
                    )
                })
            },
        ),
        "invite create" => {
            let days = i
                .arg("expires")
                .unwrap_or("7")
                .parse::<u8>()
                .ok()
                .filter(|n| (1..=30).contains(n))
                .ok_or_else(|| Failure::usage("--expires must be between 1 and 30 days"))?;
            let answer = c
                .request("POST", INVITES)
                .json(json!({"email":arg("email")?,"role":arg("role")?,"expires_in":days}))
                .decode::<InvitationCreateResponse>()?;
            show(i, answer, |created| {
                let r = &created.invitation;
                format!(
                    "invited {} as {} — {}, live until {}\n{}/invite/{}\nthis link is shown once and cannot be printed again: hand it to the person it invites",
                    text(&r.email),
                    text(&r.role),
                    text(&r.invitation_id),
                    text(&r.expires_at),
                    c.base_url().trim_end_matches('/'),
                    text(&created.token)
                )
            })
        }
        "invite revoke" => {
            let answer = c
                .request(
                    "POST",
                    format!("{INVITES}/{}/revocations", segment(arg("invitation_id")?)?),
                )
                .json(json!({}))
                .decode::<InvitationView>()?;
            show(i, answer, |r| {
                format!(
                    "revoked invitation {} for {}",
                    text(&r.invitation_id),
                    text(&r.email)
                )
            })
        }
        _ => return Err(Failure::usage("unknown governance command")),
    })
}

fn confirm(id: &str) -> Result<(), Failure> {
    loop {
        print!("delete tenant {id} and every row it holds? this cannot be undone [y/N]: ");
        io::stdout()
            .flush()
            .map_err(|e| Failure::local(e.to_string()))?;
        let mut line = String::new();
        io::stdin()
            .read_line(&mut line)
            .map_err(|e| Failure::local(e.to_string()))?;
        match line.trim().to_ascii_lowercase().as_str() {
            "y" | "yes" => return Ok(()),
            "" | "n" | "no" => {
                eprintln!("Aborted!");
                return Err(Failure::exit(1));
            }
            _ => println!("Error: invalid input"),
        }
    }
}

fn text(value: &str) -> &str {
    if value.is_empty() { "-" } else { value }
}
