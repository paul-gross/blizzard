use super::*;
use crate::api::models::{CadenceErrandView, CadenceView, Selection};

pub(super) fn request(i: &Input, c: &Port, verb: &str) -> Response {
    let answer = match verb {
        "list" => {
            let answer = get_list(c, "cadences", i.has("include-retired"), i.arg("project"))
                .decode::<Vec<CadenceView>>()?;
            return Ok(show(i, answer, |rows| {
                list(rows, "no cadences yet", summary)
            }));
        }
        "create" => {
            let body = cadence_fields(i, None)?;
            let project = project(i, c, true)?;
            c.request("POST", project_path(project.as_deref(), "cadences")?)
                .header(DOOR, "cli")
                .json(body)
                .decode::<CadenceView>()?
        }
        "edit" => {
            check_clear(i)?;
            let (current, _) = resolve(i, c)?;
            patch(c, &current, cadence_fields(i, Some(&current))?)?
        }
        "chore add" | "chore edit" | "chore remove" => {
            let changes = chore_fields(i, verb)?;
            let (current, _) = resolve(i, c)?;
            let chores = rewrite(&current, verb, i, changes)?;
            patch(c, &current, json!({"chores":chores}))?
        }
        "get" => {
            let (current, raw) = resolve(i, c)?;
            return Ok(if i.has("json") {
                output(&raw)
            } else {
                detail(&current)
            });
        }
        "errands" | "retire" | "enable" => {
            let (current, _) = resolve(i, c)?;
            let path = format!("/api/cadences/{}", segment(&current.cadence_id)?);
            if verb == "errands" {
                let answer = c
                    .request("GET", format!("{path}/errands"))
                    .decode::<Vec<CadenceErrandView>>()?;
                return Ok(show(i, answer, |rows| list(rows, "no errands", errand)));
            }
            lifecycle(c, &path, verb).decode()?
        }
        _ => return Err(Failure::usage("unknown cadence command")),
    };
    Ok(show(i, answer, |v| render(i, verb, v)))
}

fn resolve(i: &Input, c: &Port) -> Result<(CadenceView, Value), Failure> {
    let slug = arg(i, "slug");
    let project = project(i, c, true)?;
    let mut answer =
        get_list(c, "cadences", true, project.as_deref()).decode::<Vec<CadenceView>>()?;
    let index = answer
        .value
        .iter()
        .position(|v| v.slug == slug)
        .ok_or_else(|| Failure::local(format!("unknown cadence '{slug}'")))?;
    // Keep the selected row's original fields and order for `get --json`.
    Ok((answer.value.swap_remove(index), answer.raw[index].take()))
}

fn patch(c: &Port, current: &CadenceView, body: Value) -> Result<Answer<CadenceView>, Failure> {
    let path = format!("/api/cadences/{}", segment(&current.cadence_id)?);
    let revision =
        u64::try_from(current.revision).map_err(|_| Failure::local("missing cadence revision"))?;
    c.request("PATCH", path)
        .header(DOOR, "cli")
        .header("If-Match", revision)
        .json(body)
        .decode()
        .map_err(|e| conflict(e, "revision-conflict", "cadence edit"))
}

fn check_clear(i: &Input) -> Result<(), Failure> {
    if i.has("no-schedule") && (i.given("cron") || i.given("zone")) {
        return Err(Failure::usage(
            "--no-schedule contradicts --cron and --zone",
        ));
    }
    if i.has("no-spacing") && (i.given("spacing") || i.given("anchor")) {
        return Err(Failure::usage(
            "--no-spacing contradicts --spacing and --anchor",
        ));
    }
    Ok(())
}

fn cadence_fields(i: &Input, current: Option<&CadenceView>) -> Result<Value, Failure> {
    let mut body = fields(i, &["name", "spacing", "anchor"]);
    if i.given("cron") || i.given("zone") {
        let schedule = current.and_then(|v| v.schedule.as_ref());
        let missing = || Failure::usage("--cron and --zone are given together");
        let cron = i
            .arg("cron")
            .or_else(|| schedule.map(|s| s.cron.as_str()))
            .ok_or_else(missing)?;
        let zone = i
            .arg("zone")
            .or_else(|| schedule.map(|s| s.zone.as_str()))
            .ok_or_else(missing)?;
        body["schedule"] = json!({"cron":cron,"zone":zone});
    }
    if current.is_none() {
        body["slug"] = json!(arg(i, "slug"));
    }
    if i.has("no-schedule") {
        body["schedule"] = Value::Null;
    }
    if i.has("no-spacing") {
        body["spacing"] = Value::Null;
        body["anchor"] = Value::Null;
    }
    if body == json!({}) {
        return Err(Failure::usage(
            "nothing to change — give a field to set or clear",
        ));
    }
    Ok(body)
}

fn chore_fields(i: &Input, verb: &str) -> Result<Value, Failure> {
    let adding = verb == "chore add";
    let mut doc = fields(i, &["routine", "mode", "note", "urgency"]);
    let scopes = i.many("scope");
    let choices = [
        i.has("all-scopes"),
        !scopes.is_empty(),
        i.has("default-scope"),
    ]
    .into_iter()
    .filter(|v| *v)
    .count();
    if choices > 1 {
        return Err(Failure::usage(
            "give one of --all-scopes, --scope, and --default-scope",
        ));
    }
    if adding || choices == 1 {
        doc["scopes"] = if i.has("all-scopes") {
            json!("all")
        } else if !scopes.is_empty() {
            json!(scopes)
        } else {
            Value::Null
        };
    }
    if adding || i.given("hold") || i.given("promote") {
        doc["promote"] = json!(!i.has("hold"));
    }
    Ok(doc)
}

fn rewrite(
    current: &CadenceView,
    verb: &str,
    i: &Input,
    mut changes: Value,
) -> Result<Vec<Value>, Failure> {
    let key = arg(i, "key");
    let mut chores = current
        .chores
        .iter()
        .map(|row| {
            json!({
                "key":row.key,"routine":row.routine,"scopes":row.scopes,"mode":row.mode,
                "note":row.note,"promote":row.promote,"urgency":row.urgency
            })
        })
        .collect::<Vec<_>>();
    if verb == "chore add" {
        changes["key"] = json!(key);
        chores.push(changes);
    } else {
        let index = current
            .chores
            .iter()
            .position(|ch| ch.key == key)
            .ok_or_else(|| {
                Failure::local(format!("cadence '{}' has no chore '{key}'", current.slug))
            })?;
        if verb == "chore remove" {
            chores.remove(index);
        } else if let Value::Object(fields) = changes {
            if i.has("clear-urgency") {
                if fields.contains_key("urgency") {
                    return Err(Failure::usage(
                        "--urgency and --clear-urgency contradict each other",
                    ));
                }
                chores[index]["urgency"] = Value::Null;
            } else if fields.is_empty() {
                return Err(Failure::usage("nothing to change — give a field to set"));
            }
            for (k, value) in fields {
                chores[index][k] = value;
            }
        }
    }
    Ok(chores)
}

fn summary(r: &CadenceView) -> String {
    let count = r.attention.len();
    let attention = if count == 0 {
        String::new()
    } else {
        format!("  attention={count}")
    };
    format!(
        "{}  {}  chores={}{attention}{}",
        header(r),
        rhythm(r),
        r.chores.len(),
        retired(r.retired)
    )
}
fn render(i: &Input, verb: &str, v: &CadenceView) -> String {
    let slug = arg(i, "slug");
    let key = arg(i, "key");
    match verb {
        "create" => format!("created cadence '{}' {}", v.slug, v.cadence_id),
        "edit" => format!("cadence '{slug}' updated"),
        "chore add" => format!("added chore '{key}' to cadence '{slug}'"),
        "chore edit" => format!("chore '{key}' of cadence '{slug}' updated"),
        "chore remove" => format!("removed chore '{key}' from cadence '{slug}'"),
        _ => format!("cadence '{slug}' is now {}", state(v.retired)),
    }
}

fn header(v: &CadenceView) -> String {
    format!("{}  slug={}  name={}", v.cadence_id, v.slug, v.name)
}
fn rhythm(v: &CadenceView) -> String {
    let mut parts = Vec::new();
    if let Some(schedule) = &v.schedule {
        parts.push(format!("cron='{}' zone={}", schedule.cron, schedule.zone));
    }
    if let Some(minutes) = v.spacing_minutes {
        parts.push(format!(
            "spacing={}m anchor={}",
            minutes,
            v.anchor.as_deref().unwrap_or("None")
        ));
    }
    if parts.is_empty() {
        "no rhythm".into()
    } else {
        parts.join("  ")
    }
}
fn detail(v: &CadenceView) -> String {
    let mut lines = vec![
        format!(
            "{}  revision={}{}",
            header(v),
            v.revision,
            retired(v.retired)
        ),
        format!("  rhythm: {}", rhythm(v)),
    ];
    if v.chores.is_empty() {
        lines.push("  chores: none".into());
    }
    for chore in &v.chores {
        let scopes = match &chore.scopes {
            None => "default scope".into(),
            Some(Selection::All(_)) => "all scopes".into(),
            Some(Selection::Names(names)) => format!("scopes={}", names.join(",")),
        };
        let mut line = format!(
            "  chore {}  {}  routine={}  {scopes}  mode={}",
            chore.key, chore.chore_id, chore.routine, chore.mode
        );
        if !chore.promote {
            line.push_str("  held");
        }
        if let Some(u) = nonempty(&chore.urgency) {
            line.push_str(&format!("  urgency={u}"));
        }
        if let Some(n) = nonempty(&chore.note) {
            let quote = if n.contains('\'') && !n.contains('"') {
                '"'
            } else {
                '\''
            };
            let escaped = n
                .replace('\\', "\\\\")
                .replace('\n', "\\n")
                .replace('\r', "\\r")
                .replace('\t', "\\t")
                .replace(quote, &format!("\\{quote}"));
            line.push_str(&format!("  note={quote}{escaped}{quote}"));
        }
        lines.push(line);
    }
    let counts = &v.errand_counts;
    lines.push(format!(
        "  errands: due={}  running={}  waiting={}  stopped={}",
        counts.due, counts.running, counts.waiting, counts.stopped
    ));
    if v.attention.is_empty() {
        lines.push("  attention: none".into());
    }
    for a in &v.attention {
        let mut line = format!("  attention: {}", a.reason);
        for (key, field) in [("chore", &a.chore), ("scope", &a.scope)] {
            if let Some(value) = field {
                line.push_str(&format!("  {key}={value}"));
            }
        }
        lines.push(line);
    }
    lines.join("\n")
}
fn errand(r: &CadenceErrandView) -> String {
    let mut line = format!(
        "{}  scope={}  {}  due_at={}  last run: ",
        r.chore,
        r.scope,
        r.state,
        nonempty(&r.due_at).unwrap_or("-")
    );
    if let Some(run) = &r.last_run {
        line.push_str(&format!(
            "{} {} scheduled={}",
            nonempty(&run.chunk_id).unwrap_or("unresolved"),
            nonempty(&run.status).unwrap_or("unknown"),
            run.scheduled_at
        ));
        if let Some(end) = nonempty(&run.finished_at) {
            line.push_str(&format!(" finished={end}"));
        }
    } else {
        line.push_str("none");
    }
    for a in &r.attention {
        line.push_str(&format!("  {}", a.reason));
    }
    line
}
