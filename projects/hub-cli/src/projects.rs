use crate::api::models::{
    ProjectView, ProjectsListView, RepositoriesListView, RepositoryLinkView, RepositoryLinksView,
    RepositorySummary, SourceLinkView, SourceLinksView, WorkSourceSummary, WorkSourcesListView,
};
use crate::api::ports::Projects as Port;
use crate::listing::render;
use fleet_cli_core::{Answer, Failure, Input, output, segment};
use fleet_cli_domain::{
    ProjectId,
    project::{self, ProjectSource, ReadError},
};
use serde_json::{Value, json};

struct ProjectReader<'a> {
    port: &'a Port,
    path: &'a str,
}

impl ProjectReader<'_> {
    fn sub(&self, child: &str) -> String {
        format!("{}/{child}", self.path)
    }
    fn inconsistent(&self, path: &str) -> Failure {
        self.port.unreadable("GET", path)
    }
}

impl ProjectSource for ProjectReader<'_> {
    type Error = Failure;
    type Project = Answer<ProjectView>;
    type Sources = Answer<SourceLinksView>;
    type Repositories = Answer<RepositoryLinksView>;

    fn project(&self) -> Result<(Self::Project, ProjectId), Failure> {
        let answer = self
            .port
            .request("GET", self.path)
            .decode::<ProjectView>()?;
        let owner =
            ProjectId::new(&answer.value.project_id).ok_or_else(|| self.inconsistent(self.path))?;
        Ok((answer, owner))
    }

    fn sources(&self, _: &ProjectId) -> Result<(Self::Sources, Vec<String>), Failure> {
        let answer = self
            .port
            .request("GET", self.sub("source-links"))
            .decode::<SourceLinksView>()?;
        let owners = answer
            .value
            .source_links
            .iter()
            .map(|row| row.project_id.clone())
            .collect();
        Ok((answer, owners))
    }

    fn repositories(&self, _: &ProjectId) -> Result<(Self::Repositories, Vec<String>), Failure> {
        let answer = self
            .port
            .request("GET", self.sub("repository-links"))
            .decode::<RepositoryLinksView>()?;
        let owners = answer
            .value
            .repository_links
            .iter()
            .map(|row| row.project_id.clone())
            .collect();
        Ok((answer, owners))
    }
}

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    let (kind, verb) = i
        .command()
        .split_once(' ')
        .ok_or_else(|| Failure::usage("missing verb"))?;
    if let Some(verb) = verb.strip_prefix("check ") {
        return crate::checks::run(i, c, kind, verb);
    }
    let (root, key, argument, label, empty) = match kind {
        "project" => (
            "/api/projects",
            "projects",
            "project",
            "project",
            "no projects",
        ),
        "source" => (
            "/api/work-sources",
            "sources",
            "source",
            "work source",
            "no work sources yet",
        ),
        "repo" => (
            "/api/repositories",
            "repositories",
            "repository",
            "repository",
            "no repositories yet",
        ),
        _ => return Err(Failure::usage("unknown record kind")),
    };
    if verb == "list" {
        let mut req = c.request("GET", root);
        if i.has("include-retired") {
            req = req.query("include_retired", true);
        }
        return Ok(match kind {
            "project" => {
                let page = req.decode::<ProjectsListView>()?;
                render(i, &page.raw[key], &page.value.projects, empty, |r| {
                    format!(
                        "{}  {}  {}  {}  r{}",
                        r.slug, r.name, r.color, r.project_id, r.revision
                    )
                })
            }
            "source" => {
                let page = req.decode::<WorkSourcesListView>()?;
                render(i, &page.raw[key], &page.value.sources, empty, |r| {
                    if r.built_in {
                        return format!("{}  built-in", r.name);
                    }
                    format!(
                        "{}  {}  {}  r{}  {}  {}  {}",
                        text(&r.slug),
                        r.name,
                        text(&r.work_source_id),
                        revision(r.revision),
                        state(r.retired),
                        text(&r.provider),
                        text(&r.locator)
                    )
                })
            }
            _ => {
                let page = req.decode::<RepositoriesListView>()?;
                render(i, &page.raw[key], &page.value.repositories, empty, |r| {
                    format!(
                        "{}  {}  {}  r{}  {}  {}/{}  {}  history {}",
                        r.slug,
                        r.name,
                        r.repository_id,
                        r.revision,
                        state(r.retired),
                        r.owner,
                        r.repo,
                        r.base_branch,
                        r.history
                    )
                })
            }
        });
    }
    let target = i.arg(argument).unwrap_or_default();
    let path = if verb == "create" {
        root.to_owned()
    } else {
        format!("{root}/{}", segment(target)?)
    };
    if verb == "get" && kind == "project" {
        let reader = ProjectReader {
            port: c,
            path: &path,
        };
        let project::Detail {
            mut project,
            mut sources,
            mut repositories,
        } = project::read(&reader).map_err(|e| match e {
            ReadError::Source(failure) => failure,
            ReadError::MixedSources => reader.inconsistent(&reader.sub("source-links")),
            ReadError::MixedRepositories => reader.inconsistent(&reader.sub("repository-links")),
        })?;
        return Ok(if i.has("json") {
            project.raw["source_links"] = sources.raw["source_links"].take();
            project.raw["repository_links"] = repositories.raw["repository_links"].take();
            output(&project.raw)
        } else {
            project_detail(&project.value, &sources.value, &repositories.value)
        });
    }

    let mut link = String::new();
    let req = match verb {
        "get" => c.request("GET", path),
        "create" | "edit" => c
            .request(if verb == "create" { "POST" } else { "PATCH" }, path)
            .json(fields(i, kind, verb == "create")?),
        "enable" | "retire" => c.request("POST", format!("{path}/{verb}")),
        "link" | "unlink" => {
            let (collection, noun, record) = match (i.arg("source"), i.arg("repository")) {
                (Some(s), None) => ("source-links", "work source", s),
                (None, Some(r)) => ("repository-links", "repository", r),
                _ => {
                    return Err(Failure::usage(
                        "name exactly one of --source or --repository",
                    ));
                }
            };
            link = format!("{noun} {record}");
            let url = format!("{path}/{collection}/{}", segment(record)?);
            if verb == "link" {
                c.request("PUT", url)
            } else {
                c.request("POST", format!("{url}/retire"))
            }
        }
        "base" => {
            let branch = i.arg("branch");
            if branch.is_some() == i.has("inherit") {
                return Err(Failure::usage("give exactly one of --branch or --inherit"));
            }
            let repo = segment(i.arg("repository").unwrap_or_default())?;
            c.request("PATCH", format!("{path}/repository-links/{repo}"))
                .json(json!({"base_branch":branch}))
        }
        "order" => c
            .request("PUT", format!("{path}/landing-order"))
            .json(json!({"repositories":i.many("repositories")})),
        "position" => {
            let after = i.arg("after");
            let unranked = i.has("unranked");
            if after.is_some() as u8 + i.has("first") as u8 + unranked as u8 != 1 {
                return Err(Failure::usage(
                    "give exactly one of --after, --first or --unranked",
                ));
            }
            c.request("POST", format!("{path}/landing-order/position"))
                .json(json!({
                    "repository":i.arg("repository"), "after_repository":after, "unranked":unranked
                }))
        }
        _ => return Err(Failure::usage("unknown project operation")),
    };
    let mut req = if verb == "get" {
        req
    } else {
        req.header(fleet_cli_core::DOOR_HEADER, "cli")
    };
    if let Some(rev) = i.arg("if-match") {
        req = req.header("If-Match", rev);
    }
    let change = |slug: &str, id: &str, revision: String, status: &str| match verb {
        "create" => format!("{label} {slug} created at revision 1 — id {id}"),
        "edit" => format!("{label} {slug} is at revision {revision}"),
        _ => format!("{label} {slug} is now {status} at revision {revision}"),
    };
    let show = |raw: &Value, line: String| if i.has("json") { output(raw) } else { line };
    Ok(match (kind, verb) {
        (_, "link" | "unlink") => {
            let raw = if i.arg("source").is_some() {
                req.decode::<SourceLinkView>()?.raw
            } else {
                req.decode::<RepositoryLinkView>()?.raw
            };
            let action = if verb == "link" {
                "linked to"
            } else {
                "unlinked from"
            };
            show(&raw, format!("project {target} is {action} {link}"))
        }
        (_, "base") => {
            let answer = req.decode::<RepositoryLinkView>()?;
            let r = &answer.value;
            show(
                &answer.raw,
                format!(
                    "project {target} lands in {} on {}, at revision {}",
                    r.slug,
                    branch(r),
                    r.revision
                ),
            )
        }
        (_, "order" | "position") => {
            let answer = req.decode::<RepositoryLinksView>()?;
            show(
                &answer.raw,
                format!("project {target}\n{}", landing(&answer.value)),
            )
        }
        ("project", _) => {
            let answer = req.decode::<ProjectView>()?;
            let r = &answer.value;
            show(
                &answer.raw,
                change(&r.slug, &r.project_id, r.revision.to_string(), "enabled"),
            )
        }
        ("source", _) => {
            let answer = req.decode::<WorkSourceSummary>()?;
            let r = &answer.value;
            if i.given("secret") {
                warnings(&r.warnings);
            }
            show(
                &answer.raw,
                if verb == "get" {
                    source_detail(r)
                } else {
                    change(
                        text(&r.slug),
                        text(&r.work_source_id),
                        revision(r.revision),
                        if r.built_in {
                            "built-in"
                        } else {
                            state(r.retired)
                        },
                    )
                },
            )
        }
        _ => {
            let answer = req.decode::<RepositorySummary>()?;
            let r = &answer.value;
            if i.given("secret") {
                warnings(&r.warnings);
            }
            show(
                &answer.raw,
                if verb == "get" {
                    repo_detail(r)
                } else {
                    change(
                        &r.slug,
                        &r.repository_id,
                        r.revision.to_string(),
                        state(r.retired),
                    )
                },
            )
        }
    })
}

fn warnings(warnings: &[crate::api::models::OldFieldWarning]) {
    for warning in warnings {
        eprintln!("warning: {}", warning.message);
    }
}

fn fields(i: &Input, kind: &str, create: bool) -> Result<Value, Failure> {
    let mut body = json!({});
    let keys: &[&str] = match kind {
        "project" => &["slug", "name", "description", "color"],
        "source" => &[
            "slug",
            "name",
            "provider",
            "locator",
            "credential",
            "forge",
            "secret",
        ],
        _ => &[
            "slug",
            "name",
            "forge",
            "owner",
            "repo",
            "base-branch",
            "credential",
            "secret",
            "policy",
            "history",
        ],
    };
    for &flag in keys {
        if let Some(value) = i.arg(flag) {
            let key = match flag {
                "secret" if kind == "repo" => "secret_name",
                "policy" => "landing_policy",
                "base-branch" => "base_branch",
                _ => flag,
            };
            body[key] = json!(value);
        }
    }
    match kind {
        "project" if create => {
            body["description"] = json!(i.arg("description").unwrap_or_default())
        }
        "source" => {
            if create || i.given("annotate") || i.given("no-annotate") {
                body["annotate"] = json!(i.has("annotate"));
            }
            if let Some(seconds) = i.arg("held-for") {
                body["held_for_seconds"] = json!(
                    seconds
                        .parse::<i64>()
                        .map_err(|_| Failure::usage("--held-for must be an integer"))?
                );
            }
            if let Some(seconds) = i.arg("timeout") {
                body["timeout_seconds"] = json!(seconds_value(seconds)?);
            }
        }
        "repo" => {
            if let Some(hours) = i.arg("park-timeout") {
                body["park_timeout_hours"] = json!(
                    hours
                        .parse::<i64>()
                        .map_err(|_| Failure::usage("--park-timeout must be an integer"))?
                );
            }
            if let Some(seconds) = i.arg("no-ci-grace") {
                body["no_ci_grace_seconds"] = json!(
                    seconds
                        .parse::<i64>()
                        .map_err(|_| Failure::usage("--no-ci-grace must be an integer"))?
                );
            }
            if i.given("allow-no-ci") || i.given("no-allow-no-ci") {
                body["allow_no_ci"] = json!(i.has("allow-no-ci"));
            }
        }
        _ => {}
    }
    for field in i.many("clear") {
        let key = match (kind, field) {
            ("source", "held-for") => "held_for_seconds",
            ("source", "timeout") => "timeout_seconds",
            ("repo", "park-timeout") => "park_timeout_hours",
            ("repo", "no-ci-grace") => "no_ci_grace_seconds",
            _ => return Err(Failure::usage(format!("cannot clear {field}"))),
        };
        if body.get(key).is_some() {
            return Err(Failure::usage(format!(
                "--{field} and --clear {field} contradict each other"
            )));
        }
        body[key] = Value::Null;
    }
    if body == json!({}) {
        return Err(Failure::usage(if kind == "project" {
            "nothing to change — give a field to set"
        } else {
            "nothing to change — give a field to set or --clear"
        }));
    }
    Ok(body)
}

// Click reads --timeout with Python float(); a non-finite value has no JSON spelling.
fn seconds_value(raw: &str) -> Result<f64, Failure> {
    let invalid = || {
        Failure::usage(format!(
            "Invalid value for '--timeout': '{raw}' is not a valid float."
        ))
    };
    let seconds = raw.trim().parse::<f64>().map_err(|_| invalid())?;
    if !seconds.is_finite() {
        return Err(Failure::usage(
            "--timeout must be a finite number of seconds",
        ));
    }
    Ok(seconds)
}

fn text(value: &Option<String>) -> &str {
    value.as_deref().unwrap_or("-")
}
fn revision(value: Option<i64>) -> String {
    value
        .map(|v| v.to_string())
        .unwrap_or_else(|| "null".into())
}
fn state(retired: bool) -> &'static str {
    if retired { "retired" } else { "enabled" }
}
fn project_detail(
    r: &ProjectView,
    sources: &SourceLinksView,
    repositories: &RepositoryLinksView,
) -> String {
    let sources = sources
        .source_links
        .iter()
        .map(|s| {
            if s.built_in {
                format!("{} (built in)", s.name)
            } else {
                s.slug
                    .as_deref()
                    .filter(|s| !s.is_empty())
                    .unwrap_or(&s.name)
                    .to_owned()
            }
        })
        .collect::<Vec<_>>()
        .join(", ");
    format!(
        "{}  {}  revision {}\nid {}  created {}\ncolor {}\ndescription {}\nsources {}\n{}",
        r.slug,
        r.name,
        r.revision,
        r.project_id,
        r.created_at,
        r.color,
        if r.description.is_empty() {
            "-"
        } else {
            &r.description
        },
        if sources.is_empty() { "-" } else { &sources },
        landing(repositories)
    )
}
fn source_detail(r: &WorkSourceSummary) -> String {
    if r.built_in {
        return format!("{}  built-in  annotate={}", r.name, r.annotate);
    }
    format!(
        "{}  {}  revision {}  {}\nid {}\nprovider {}  locator {}\nforge {}  credential {}\nannotate {}{}{}\ncreated {} by {}",
        text(&r.slug),
        r.name,
        revision(r.revision),
        state(r.retired),
        text(&r.work_source_id),
        text(&r.provider),
        text(&r.locator),
        text(&r.forge_slug),
        text(&r.credential_slug),
        r.annotate,
        r.held_for_seconds
            .map(|s| format!("  held for {s}s"))
            .unwrap_or_default(),
        r.timeout_seconds
            .map(|s| format!("  timeout {s}s"))
            .unwrap_or_default(),
        text(&r.created_at),
        text(&r.created_by)
    )
}
fn repo_detail(r: &RepositorySummary) -> String {
    let timeout = r
        .park_timeout_hours
        .map(|h| format!("  park timeout {h}h"))
        .unwrap_or_default();
    let grace = r
        .no_ci_grace_seconds
        .map(|s| format!("  no-CI grace {s}s"))
        .unwrap_or_default();
    format!(
        "{}  {}  revision {}  {}\nid {}\nforge {}  {}/{}\nbase_branch {}  credential {}\npolicy {}{timeout}  allow no CI {}{grace}\nhistory {}\ncreated {} by {}",
        r.slug,
        r.name,
        r.revision,
        state(r.retired),
        r.repository_id,
        r.forge_slug,
        r.owner,
        r.repo,
        r.base_branch,
        r.credential_slug,
        r.landing_policy,
        if r.allow_no_ci { "True" } else { "False" },
        r.history,
        r.created_at,
        r.created_by
    )
}
fn branch(r: &RepositoryLinkView) -> String {
    let source = if r.base_branch.is_none() {
        "inherited"
    } else {
        "override"
    };
    format!("branch {} ({source})", r.effective_base_branch)
}
fn landing(r: &RepositoryLinksView) -> String {
    let mut lines = vec!["repositories, in landing order:".to_owned()];
    for link in &r.repository_links {
        let rank = link
            .position
            .map(position)
            .unwrap_or_else(|| "unranked".into());
        lines.push(format!("  {}  {rank}  {}", link.slug, branch(link)));
    }
    if lines.len() == 1 {
        "repositories -".into()
    } else {
        lines.join("\n")
    }
}
// The operator view shows six significant digits, using scientific notation outside [-4, 6).
pub(crate) fn position(n: f64) -> String {
    let scientific = format!("{n:.5e}");
    let (mantissa, exponent) = scientific.split_once('e').unwrap();
    let exp = exponent.parse::<i32>().unwrap();
    if !(-4..6).contains(&exp) {
        return format!(
            "{}e{exp:+03}",
            mantissa.trim_end_matches('0').trim_end_matches('.')
        );
    }
    let fixed = format!("{n:.*}", (5 - exp) as usize);
    if fixed.contains('.') {
        fixed.trim_end_matches('0').trim_end_matches('.').into()
    } else {
        fixed
    }
}
