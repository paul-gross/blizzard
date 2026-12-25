//! The project a command acts in: the one `--project` names, or the tenant's only one.

use crate::api::models::{ProjectView, ProjectsListView};
use fleet_cli_core::{Concept, Failure, Input, Port, segment};

/// `/api/projects/{project}/{resource}` for the project the command acts in. Without `--project` it reads the
/// tenant's projects first, and refuses unless there is exactly one.
pub(crate) fn project_path<C: Concept>(
    i: &Input,
    c: &Port<C>,
    resource: &str,
) -> Result<String, Failure> {
    Ok(format!(
        "/api/projects/{}/{resource}",
        segment(&project_id(i, c)?)?
    ))
}

/// The project `--project` names, as given, or the id of the tenant's only one; refused when it holds none or
/// several.
pub(crate) fn project_id<C: Concept>(i: &Input, c: &Port<C>) -> Result<String, Failure> {
    if let Some(named) = i.arg("project") {
        return Ok(named.to_string());
    }
    let projects = tenant_projects(c)?;
    let [only] = projects.as_slice() else {
        return Err(ambiguous(&projects));
    };
    if only.project_id.is_empty() {
        return Err(Failure::local("missing project id"));
    }
    Ok(only.project_id.clone())
}

/// The project `--project` names, or `None` once the tenant is known not to hold several: a slug lookup across the
/// tenant is then unambiguous.
pub(crate) fn project_filter<C: Concept>(
    i: &Input,
    c: &Port<C>,
) -> Result<Option<String>, Failure> {
    if let Some(named) = i.arg("project") {
        return Ok(Some(named.to_string()));
    }
    let projects = tenant_projects(c)?;
    if projects.len() > 1 {
        return Err(ambiguous(&projects));
    }
    Ok(None)
}

fn tenant_projects<C: Concept>(c: &Port<C>) -> Result<Vec<ProjectView>, Failure> {
    Ok(c.request("GET", "/api/projects")
        .decode::<ProjectsListView>()?
        .value
        .projects)
}

fn ambiguous(projects: &[ProjectView]) -> Failure {
    let mut lines = vec![
        "this tenant holds several projects\u{1e}name the one to act in with --project <id|slug>\u{1f}"
            .to_string(),
    ];
    if !projects.is_empty() {
        lines.push("its projects:".into());
    }
    for p in projects {
        lines.push(format!("  {}  {}  {}", p.project_id, p.slug, p.name));
    }
    Failure::local(lines.join("\n"))
}
