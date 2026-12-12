use super::{Port, m, render};
use fleet_cli_core::{Failure, Input, output, segment};
use fleet_cli_domain::{
    RunnerId,
    enrollment::{self, Credential, Error, Grant, Registry, Request},
};
use serde_json::{Value, json};

// Keep the original answer local to one invocation. Even JSON output must
// wait for the use case to accept the grant.
struct Hub<'a> {
    port: &'a Port,
}

enum Summary {
    AddedHost(String, Vec<String>),
    AddedRunner(String),
    EnrolledHost,
    EnrolledRunner,
}

impl Registry for Hub<'_> {
    type Error = Failure;
    type Receipt = (Value, Summary);

    fn registration(&mut self, runner: &RunnerId) -> Result<String, Failure> {
        let path = format!("/api/runners/{}", segment(runner.as_str())?);
        let registration = self
            .port
            .request("GET", path)
            .decode::<m::RunnerRegistryView>()?;
        Ok(registration.value.runner_id)
    }

    fn issue(&mut self, request: &Request<'_>) -> Result<(Grant, Self::Receipt), Failure> {
        let (raw, summary, grant) = match request {
            Request::AddHost { name, adopt } => {
                let a = self
                    .port
                    .request("POST", "/api/hosts")
                    .json(json!({"name": name, "adopt": adopt}))
                    .decode::<m::HostAddResponse>()?;
                let h = a.value;
                (
                    a.raw,
                    Summary::AddedHost(h.host_name, h.adopted),
                    Grant::new(h.host_id, h.token),
                )
            }
            Request::AddRunner {
                name,
                projects,
                host,
            } => {
                let mut body = json!({"name": name});
                if !projects.is_empty() {
                    body["projects"] = json!(projects);
                }
                if let Some(host_id) = host {
                    body["host_id"] = json!(host_id);
                }
                let a = self
                    .port
                    .request("POST", "/api/runners")
                    .json(body)
                    .decode::<m::RunnerAddResponse>()?;
                let r = a.value;
                (
                    a.raw,
                    Summary::AddedRunner(r.runner_name),
                    Grant::new(r.runner_id, r.token),
                )
            }
            Request::EnrollHost(id) => {
                let path = format!("/api/hosts/{}/enrollments", segment(id.as_str())?);
                let a = self
                    .port
                    .request("POST", path)
                    .decode::<m::HostEnrollmentResponse>()?;
                (
                    a.raw,
                    Summary::EnrolledHost,
                    Grant::new(a.value.host_id, a.value.token),
                )
            }
            Request::EnrollRunner(id) => {
                let path = format!("/api/runners/{}/enrollments", segment(id.as_str())?);
                let a = self
                    .port
                    .request("POST", path)
                    .decode::<m::RunnerEnrollmentResponse>()?;
                (
                    a.raw,
                    Summary::EnrolledRunner,
                    Grant::new(a.value.runner_id, a.value.token),
                )
            }
        };
        Ok((grant, (raw, summary)))
    }
}

pub(super) fn run(
    i: &Input,
    port: &Port,
    request: Request<'_>,
    invalid: impl Fn() -> Failure,
) -> Result<String, Failure> {
    let mut hub = Hub { port };
    let (credential, (raw, summary)) =
        enrollment::issue(&mut hub, request).map_err(|e| match e {
            Error::Registry(failure) => failure,
            Error::WrongRegistration | Error::WrongIdentity | Error::EmptyToken => invalid(),
        })?;
    Ok(if i.has("json") {
        output(&raw)
    } else {
        describe(summary, credential)
    })
}

fn describe(summary: Summary, credential: Credential) -> String {
    let id = credential.identity();
    let token = credential.expose_token();
    let enrolled = || format!("enrolled {id} — its previous token no longer resolves");
    match summary {
        Summary::AddedHost(name, adopted) => render::host_token(
            format!(
                "added host {id} ({}) — never connected",
                render::text(&name)
            ),
            &adopted,
            token,
        ),
        Summary::AddedRunner(name) => {
            let name = render::text(&name);
            render::runner_token(
                format!("added runner {id} ({name}) — never connected"),
                name,
                token,
            )
        }
        Summary::EnrolledHost => render::host_token(enrolled(), &[], token),
        Summary::EnrolledRunner => render::runner_token(enrolled(), id, token),
    }
}
