use super::*;
use crate::api::models::{
    GardenProposalCountsView, GardenSweepsView, RoutineRunResponse, RoutineView, TrendView,
};
use chrono::{DateTime, Local, NaiveDate, NaiveDateTime, SecondsFormat, Utc};

pub(super) fn request(i: &Input, c: &Port, verb: &str) -> Response {
    let id = arg(i, "routine_id");
    let path = || segment(id).map(|id| format!("/api/routines/{id}"));
    match verb {
        "create" => {
            let mut body = json!({
                "slug":i.arg("name"),
                "graph_name":i.arg("graph_name"),
                "default_scope_slug":i.arg("default_scope_slug"),
                "default_model":i.many("model"),
                "default_harnesses":i.many("harnesses"),
                "default_effort":i.arg("effort")
            });
            if let Some(name) = i.arg("display_name") {
                body["name"] = json!(name);
            }
            if let Some(u) = i.arg("default-urgency") {
                body["default_urgency"] = json!(u);
            }
            let answer = c
                .request("POST", project_path(i, c, "routines")?)
                .header(DOOR, "cli")
                .json(body)
                .decode::<RoutineView>()?;
            Ok(show(i, answer, |v| {
                format!("minted routine {}", v.routine_id)
            }))
        }
        "list" => {
            let answer = get_list(c, "routines", i.has("include-retired"), i.arg("project"))
                .decode::<Vec<RoutineView>>()?;
            Ok(show(i, answer, |rows| {
                list(rows, "no routines yet", |r| {
                    format!(
                        "{}  scope={}{}",
                        header(r),
                        r.default_scope_slug,
                        retired(r.retired)
                    )
                })
            }))
        }
        "get" => {
            let path = path()?;
            let mut data = c.request("GET", &path).decode::<RoutineView>()?;
            let scopes = c
                .request("GET", format!("{path}/scopes"))
                .decode::<Vec<String>>()?;
            if i.has("json") {
                data.raw["scopes"] = scopes.raw;
                return Ok(output(&data.raw));
            }
            Ok(detail(&data.value, &scopes.value))
        }
        "edit" => {
            let answer = c
                .request("PATCH", path()?)
                .header(DOOR, "cli")
                .json(edit(i)?)
                .decode::<RoutineView>()?;
            Ok(show(i, answer, |_| format!("routine {id} updated")))
        }
        "scope add" | "scope remove" => {
            let scope = arg(i, "scope_slug");
            let method = if verb == "scope add" { "PUT" } else { "DELETE" };
            c.request(method, format!("{}/scopes/{}", path()?, segment(scope)?))
                .header(DOOR, "cli")
                .send()?;
            if i.has("json") {
                return Ok(output(&json!({"routine_id":id,"scope_slug":scope})));
            }
            Ok(if verb == "scope add" {
                format!("linked scope '{scope}' to routine {id}")
            } else {
                format!("unlinked scope '{scope}' from routine {id}")
            })
        }
        "enable" | "retire" | "run" => {
            let path = lookup(i, c)?;
            let slug = arg(i, "name");
            if verb != "run" {
                let answer = lifecycle(c, &path, verb).decode::<RoutineView>()?;
                return Ok(show(i, answer, |v| {
                    format!("routine '{slug}' is now {}", state(v.retired))
                }));
            }
            let mut body = json!({"scope_slug":i.arg("scope"),"mode":i.arg("mode").unwrap_or("full"),"note":i.arg("note")});
            if let Some(urgency) = i.arg("urgency") {
                body["urgency"] = json!(urgency);
            }
            let answer = c
                .request("POST", format!("{path}/run"))
                .json(body)
                .decode::<RoutineRunResponse>()
                .map_err(|e| conflict(e, "pointer-already-held", "run"))?;
            Ok(show(i, answer, |v| run_text(slug, v)))
        }
        "sweeps" | "trend" | "proposal-counts" => report(i, c, verb),
        _ => Err(Failure::usage("unknown routine command")),
    }
}

fn lookup(i: &Input, c: &Port) -> Result<String, Failure> {
    let slug = arg(i, "name");
    let project = project_filter(i, c)?;
    let routine = get_list(c, "routines", true, project.as_deref())
        .decode::<Vec<RoutineView>>()?
        .value
        .into_iter()
        .find(|r| r.slug == slug)
        .ok_or_else(|| Failure::local(format!("unknown routine '{slug}'")))?;
    Ok(format!("/api/routines/{}", segment(&routine.routine_id)?))
}

fn edit(i: &Input) -> Result<Value, Failure> {
    let mut body = fields(i, &["name"]);
    for (flag, key) in [
        ("graph", "graph_name"),
        ("scope", "default_scope_slug"),
        ("effort", "default_effort"),
        ("default-urgency", "default_urgency"),
    ] {
        if let Some(value) = i.arg(flag) {
            body[key] = json!(value);
        }
    }
    for flag in ["model", "harnesses"] {
        if i.given(flag) {
            body[format!("default_{flag}")] = json!(i.many(flag));
        }
    }
    if i.has("clear-default-urgency") {
        if i.given("default-urgency") {
            return Err(Failure::usage(
                "--default-urgency and --clear-default-urgency contradict each other",
            ));
        }
        body["default_urgency"] = Value::Null;
    }
    for field in i.many("clear") {
        let key = format!("default_{field}");
        if body.get(&key).is_some() {
            return Err(Failure::usage(format!(
                "--{field} and --clear {field} contradict each other"
            )));
        }
        body[key] = if field == "effort" {
            Value::Null
        } else {
            json!([])
        };
    }
    if body == json!({}) {
        return Err(Failure::usage(
            "nothing to change\u{1e}give a field to set or --clear\u{1f}",
        ));
    }
    Ok(body)
}

fn instant(value: &str) -> Result<String, Failure> {
    let utc = if let Ok(time) = DateTime::parse_from_rfc3339(value) {
        time.with_timezone(&Utc)
    } else {
        let local = NaiveDateTime::parse_from_str(value, "%Y-%m-%dT%H:%M:%S")
            .or_else(|_| NaiveDateTime::parse_from_str(value, "%Y-%m-%d %H:%M:%S"))
            .ok()
            .or_else(|| {
                NaiveDate::parse_from_str(value, "%Y-%m-%d")
                    .ok()?
                    .and_hms_opt(0, 0, 0)
            });
        local
            .and_then(|v| v.and_local_timezone(Local).earliest())
            .ok_or_else(|| {
                Failure::usage(format!("invalid time {}", fleet_cli_core::quote(value)))
            })?
            .with_timezone(&Utc)
    };
    let precision = if utc.timestamp_subsec_micros() == 0 {
        SecondsFormat::Secs
    } else {
        SecondsFormat::Micros
    };
    Ok(utc.to_rfc3339_opts(precision, false))
}

fn report(i: &Input, c: &Port, verb: &str) -> Response {
    let since = instant(arg(i, "since"))?;
    let until = instant(arg(i, "until"))?;
    if verb == "sweeps" {
        let answer = c
            .request("GET", format!("{}/sweeps", lookup(i, c)?))
            .query("since", since)
            .query("until", until)
            .decode::<GardenSweepsView>()?;
        return Ok(show(i, answer, sweeps));
    }
    let mut req = c.request("GET", format!("/api/routines/{verb}"));
    if verb == "trend" {
        req = req.query("routine", arg(i, "name"));
    }
    req = req.query("since", since).query("until", until);
    if verb == "trend" {
        let days = i
            .arg("period-days")
            .unwrap_or("7")
            .parse::<i64>()
            .map_err(|_| Failure::usage("invalid --period-days"))?;
        req = req
            .query(
                "introduced_boundary",
                instant(arg(i, "introduced-boundary"))?,
            )
            .query("period_days", days);
    }
    if let Some(project) = i.arg("project") {
        req = req.query("project", project);
    }
    if verb == "proposal-counts" {
        if let Some(name) = i.arg("name") {
            req = req.query("routine", name);
        }
        if let Some(origin) = i.arg("origin") {
            req = req.query("origin", origin);
        }
    }
    if verb == "trend" {
        Ok(show(i, req.decode::<TrendView>()?, trend))
    } else {
        Ok(show(i, req.decode::<GardenProposalCountsView>()?, counts))
    }
}

fn detail(v: &RoutineView, scopes: &[String]) -> String {
    let defaults = |values: &[String]| {
        if values.is_empty() {
            "-".into()
        } else {
            values.join(", ")
        }
    };
    format!(
        "{}\n  default scope: {}\n  default model: {}   default effort: {}\n  default harnesses: {}\n  default urgency: {}\n  scopes: {}",
        header(v),
        v.default_scope_slug,
        defaults(&v.default_model),
        nonempty(&v.default_effort).unwrap_or("-"),
        defaults(&v.default_harnesses),
        nonempty(&v.default_urgency).unwrap_or("- (the tenant default)"),
        scopes.join(", ")
    )
}
fn run_text(slug: &str, v: &RoutineRunResponse) -> String {
    let chunk = &v.chunk_id;
    let mut lines = vec![format!(
        "minted {chunk} from routine '{slug}' — mode={}",
        v.effective_mode
    )];
    if v.downgraded {
        lines.push("note: requested delta downgraded to full — the routine/scope pair has recorded no baseline yet".into());
    }
    lines.push(format!(
        "not yet claimable — promote it with: winter hub chunk promote {chunk}"
    ));
    lines.join("\n")
}
fn header(v: &RoutineView) -> String {
    format!(
        "{}  slug={}  name={}  graph={}",
        v.routine_id, v.slug, v.name, v.graph_name
    )
}
fn trend(v: &TrendView) -> String {
    let mut lines = vec![format!(
        "{}  {} .. {}  period_days={}",
        v.routine_name, v.since, v.until, v.period_days
    )];
    for p in &v.periods {
        let exits = p
            .exits
            .iter()
            .map(|(k, n)| format!("{k}={n}"))
            .collect::<Vec<_>>()
            .join(", ");
        lines.push(format!(
            "  {} .. {}  created={}  outflow={}  withdrawn={}  reopened={}  ({exits})",
            p.period_start, p.period_end, p.created, p.outflow, p.withdrawn, p.reopened
        ));
    }
    let age = &v.age;
    lines.push(format!(
        "  age boundary={}  recent={}  older={}  unattributed={}",
        age.boundary, age.recent, age.older, age.unattributed
    ));
    lines.join("\n")
}
fn sweeps(v: &GardenSweepsView) -> String {
    let mut lines = vec![
        format!(
            "{}  measurement window {} .. {}",
            v.routine_name, v.since, v.until
        ),
        "  last swept:".into(),
    ];
    for row in &v.last_swept {
        let scope = &row.scope_slug;
        let Some(set) = &row.finding_set_id else {
            lines.push(format!("    {scope}: never"));
            continue;
        };
        let revs = &row.revisions;
        let revisions = if revs.is_empty() {
            "no repositories recorded".into()
        } else {
            revs.iter()
                .map(|(repo, rev)| format!("{repo}@{rev}"))
                .collect::<Vec<_>>()
                .join(", ")
        };
        lines.push(format!(
            "    {scope}: {}  {set}  ({revisions})",
            row.produced_at.as_deref().unwrap_or("None")
        ));
    }
    lines.push("  measurements:".into());
    for r in &v.measurements {
        lines.push(format!(
            "    {}  {}: {}",
            r.produced_at, r.scope_slug, r.measurement
        ));
    }
    lines.join("\n")
}
fn counts(v: &GardenProposalCountsView) -> String {
    let scope = nonempty(&v.routine)
        .map(|n| format!("  routine={n}"))
        .unwrap_or_default();
    let header = format!("{} .. {}{scope}", v.since, v.until);
    let body = list(&v.rows, "  no proposals in this window", |r| {
        let routine = r
            .routine_name
            .as_deref()
            .map(|n| format!("  routine={n}"))
            .unwrap_or_default();
        format!(
            "  {}  origin={}{routine}  created={}  open={}  passed={}  accepted(item)={}  accepted(no item)={}",
            r.class,
            r.origin,
            r.created,
            r.open,
            r.passed,
            r.accepted_with_item,
            r.accepted_without_item
        )
    });
    format!("{header}\n{body}")
}
