use crate::api::models::{
    GraphSummaryView, HubSettingRow, HubSettingsView, SettingsView, UrgenciesListView,
    UrgencyRetireView, UrgencyView,
};
use crate::api::ports::Settings as Port;
use crate::icon;
use crate::listing::render;
use base64::{Engine, engine::general_purpose::STANDARD};
use fleet_cli_core::{Answer, Failure, Input, output, segment};
use serde_json::{Value, json};
use std::{fs, path::Path};

mod gateway;
mod presentation;
use fleet_cli_core::codec::{self, CodecError};
use fleet_cli_domain::config::{self, ConfigPort, Export, Format, History, HistoryError, Scope};
use gateway::{Gateway, validation};

const TENANT: &str = "/api/settings";
const ADMIN: &str = "/api/admin/settings";
const URGENCIES: &str = "/api/urgencies";
use fleet_cli_core::DOOR_HEADER as DOOR;

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    match i.command() {
        "settings get" | "settings set" | "settings unset" => tenant(i, c),
        "admin settings get" | "admin settings set" | "admin settings unset" => admin(i, c),
        "settings changes" | "admin settings changes" | "config changes" => changes(i, c),
        "admin settings apply" | "config apply" => apply(i, c),
        "admin settings export" | "config export" => export(i, c),
        cmd if cmd.starts_with("urgency ") => urgency(i, c),
        _ => Err(Failure::usage("unknown settings command")),
    }
}

fn read_or_write<T: serde::de::DeserializeOwned>(
    c: &Port,
    path: &str,
    body: Option<Value>,
    revision: impl FnOnce(&T) -> i64,
) -> Result<Answer<T>, Failure> {
    let current = c.request("GET", path).decode::<T>()?;
    let Some(body) = body else {
        return Ok(current);
    };
    c.request("PATCH", path)
        .header("If-Match", revision(&current.value))
        .header(DOOR, "cli")
        .json(body)
        .decode()
}
const KEYS: [&str; 2] = ["default_urgency", "default_graph"];

fn tenant(i: &Input, c: &Port) -> Result<String, Failure> {
    let key = i.arg("key");
    if let Some(k) = key
        && !KEYS.contains(&k)
    {
        return Err(Failure::usage(format!(
            "unknown setting '{k}'; the settings are: {}",
            KEYS.join(", ")
        )));
    }
    let body = match (i.command(), key) {
        ("settings unset", Some("default_graph")) => Some(json!({"default_graph":null})),
        ("settings unset", _) => {
            return Err(Failure::usage(
                "default_urgency has no default to return to: every new chunk needs a live default urgency\u{1e}use `set default_urgency SLUG`\u{1f}",
            ));
        }
        ("settings set", Some(k)) => Some(json!({(k):i.arg("value")})),
        _ => None,
    };
    let written = body.is_some();
    let Answer { value: v, raw, .. } =
        read_or_write::<SettingsView>(c, TENANT, body, |v| v.revision)?;
    let value = |k: &str| -> String {
        if k == "default_graph" {
            v.default_graph.clone().unwrap_or_else(|| "-".into())
        } else {
            v.default_urgency.slug.clone()
        }
    };
    if i.has("json") {
        return Ok(match key {
            Some(k) => output(&json!({"key":k,"value":value(k)})),
            None => output(&raw),
        });
    }
    if let Some(k) = key {
        let mut line = format!("{k} {}", value(k));
        if written
            && k == "default_graph"
            && let Some(name) = v.default_graph.as_deref()
            && let Some(note) = landing(c, name)?
        {
            line.push_str(&format!("\n{note}"));
        }
        return Ok(line);
    }
    let mut lines: Vec<String> = KEYS.iter().map(|k| format!("{k} {}", value(k))).collect();
    lines.push(format!("revision {}", v.revision));
    lines.push(format!("updated {} by {}", v.updated_at, v.updated_by));
    Ok(lines.join("\n"))
}

/// What the next ingest does with the default graph `name` when no enabled graph has it; `None` when one does.
fn landing(c: &Port, name: &str) -> Result<Option<String>, Failure> {
    let graphs = c
        .request("GET", "/api/graphs")
        .decode::<Vec<GraphSummaryView>>()?
        .value;
    let named: Vec<&GraphSummaryView> = graphs.iter().filter(|g| g.name == name).collect();
    Ok(if named.is_empty() {
        Some(format!(
            "no graph is named {name} yet: the next ingest mints the packaged triage graph under that name"
        ))
    } else if named.iter().all(|g| g.retired) {
        Some(format!(
            "every graph named {name} is retired: ingest is refused until one is enabled or the setting changes"
        ))
    } else {
        None
    })
}
fn admin(i: &Input, c: &Port) -> Result<String, Failure> {
    let key = i.arg("key").unwrap_or_default();
    let body = match i.command() {
        "admin settings set" => {
            let parsed =
                codec::literal(i.arg("value").unwrap_or_default()).map_err(|e| match e {
                    CodecError::Syntax { located, .. } => {
                        Failure::local(format!("VALUE is not valid TOML: {located}"))
                    }
                    CodecError::NotSingle => {
                        Failure::local("VALUE is not valid TOML: expected a single value")
                    }
                    other => refusal("VALUE", &other),
                })?;
            Some(json!({"set":{(key):parsed},"unset":[]}))
        }
        "admin settings unset" => Some(json!({"set":{},"unset":[key]})),
        _ => None,
    };
    let view = read_or_write::<HubSettingsView>(c, ADMIN, body, |v| v.revision)?;
    let line = |r: &HubSettingRow| {
        format!(
            "{} = {}  ({}, {})",
            r.key,
            output(&r.value),
            r.source,
            r.lifetime
        )
    };
    if i.command() == "admin settings get" && i.arg("key").is_some() {
        let (index, row) = view
            .value
            .settings
            .iter()
            .enumerate()
            .find(|(_, r)| r.key == key)
            .ok_or_else(|| Failure::local(format!("no setting named {key}")))?;
        return Ok(if i.has("json") {
            output(&view.raw["settings"][index])
        } else {
            line(row)
        });
    }
    Ok(render(
        i,
        &view.raw,
        &view.value.settings,
        "no settings",
        line,
    ))
}

fn changes(i: &Input, c: &Port) -> Result<String, Failure> {
    let history = match i.command() {
        "admin settings changes" => History::AdminSettings,
        "settings changes" => History::TENANT_SETTINGS,
        _ => History::Configuration {
            kind: i.arg("kind"),
            key: i.arg("key"),
            project: i.arg("project"),
        },
    };
    let mut view = presentation::Changes::default();
    config::changes(&Gateway(c), history, i.has("all"), |page| {
        view.append(page, i.has("json"))
    })
    .map_err(|e| match e {
        HistoryError::Fetch(e) => e,
        HistoryError::InvalidCursor => Failure::local("invalid change history cursor"),
    })?;
    Ok(view.finish(history, i.has("json")))
}

fn export(i: &Input, c: &Port) -> Result<String, Failure> {
    let source = if i.command() == "admin settings export" {
        Export::AdminSettings
    } else {
        Export::configuration(i.arg("version"))
    };
    presentation::export(i, source, Gateway(c).export(source)?)
}

fn extension(path: &Path) -> String {
    path.extension()
        .and_then(|s| s.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase()
}
fn read_file(path: &Path) -> Result<Vec<u8>, Failure> {
    if !path.is_file() {
        return Err(Failure::usage(format!(
            "{}: expected an existing file",
            path.display()
        )));
    }
    fs::read(path).map_err(|e| Failure::local(format!("{}: {e}", path.display())))
}

fn apply(i: &Input, c: &Port) -> Result<String, Failure> {
    let file = Path::new(
        i.native("file")
            .ok_or_else(|| Failure::usage("missing FILE"))?,
    );
    let format = Format::from_extension(&extension(file)).ok_or_else(|| {
        Failure::usage(format!(
            "{}: unknown extension\u{1e}use one of .yaml, .yml, .json, .toml\u{1f}",
            file.file_name().unwrap_or_default().to_string_lossy()
        ))
    })?;
    let scope = if i.command() == "admin settings apply" {
        Scope::AdminSettings
    } else {
        Scope::Configuration
    };
    let answer = config::apply(
        &Gateway(c),
        scope,
        format,
        read_file(file)?,
        i.has("dry-run"),
        |format, bytes| {
            codec::decode(bytes, format).map_err(|e| refusal(&file.display().to_string(), &e))
        },
    )?;
    Ok(presentation::applied(i, answer))
}

fn fields(i: &Input, create: bool) -> Result<Value, Failure> {
    let emoji = i.arg("emoji");
    let icon = i.native("icon").map(Path::new);
    let clear = i.has("clear-mark");
    if [emoji.is_some(), icon.is_some(), clear]
        .into_iter()
        .filter(|v| *v)
        .count()
        > 1
    {
        return Err(Failure::usage(if create {
            "give at most one of --emoji or --icon"
        } else {
            "give at most one of --emoji, --icon or --clear-mark"
        }));
    }
    let mut body = json!({});
    if create {
        body["slug"] = json!(i.arg("slug"));
        if i.has("first") && i.arg("after").is_some() {
            return Err(Failure::usage("give at most one of --after or --first"));
        }
        if i.has("first") || i.arg("after").is_some() {
            body["after"] = json!(i.arg("after"));
        }
    }
    for key in ["name", "color"] {
        if let Some(s) = i.arg(key) {
            body[key] = json!(s);
        }
    }
    if !create && (clear || emoji.is_some() || icon.is_some()) {
        body["emoji"] = Value::Null;
        body["icon"] = Value::Null;
    }
    if let Some(s) = emoji {
        body["emoji"] = json!(s);
    }
    if let Some(path) = icon {
        let media = icon::media_type(path)
            .ok_or_else(|| Failure::usage("--icon: an icon is a .png or .webp file"))?;
        body["icon"] = json!({"media_type":media,"data":STANDARD.encode(read_file(path)?)});
    }
    if body == json!({}) {
        return Err(Failure::usage(
            "nothing to edit\u{1e}give --name, --color, --emoji, --icon or --clear-mark\u{1f}",
        ));
    }
    Ok(body)
}
fn urgency(i: &Input, c: &Port) -> Result<String, Failure> {
    let slug = i.arg("slug").unwrap_or_default();
    let path = || segment(slug).map(|s| format!("{URGENCIES}/{s}"));
    let cmd = i.command();
    let req = match cmd {
        "urgency list" => {
            let req = c.request("GET", URGENCIES);
            if i.has("include-retired") {
                req.query("retired", "true")
            } else {
                req
            }
        }
        "urgency get" => c.request("GET", path()?),
        "urgency create" => c.request("POST", URGENCIES).json(fields(i, true)?),
        "urgency edit" => c.request("PATCH", path()?).json(fields(i, false)?),
        "urgency enable" => c.request("POST", format!("{}/enable", path()?)),
        "urgency order" => c
            .request("PUT", "/api/urgencies/order")
            .json(json!({"urgencies":i.many("urgencies")})),
        "urgency position" => {
            let after = i.arg("after");
            if after.is_some() == i.has("first") {
                return Err(Failure::usage("give exactly one of --after or --first"));
            }
            c.request("POST", "/api/urgencies/order/position")
                .json(json!({"urgency":slug,"after":after}))
        }
        "urgency retire" => return retire(i, c, slug, &path()?),
        _ => return Err(Failure::usage("unknown urgency command")),
    };
    let req = if matches!(cmd, "urgency get" | "urgency list") {
        req
    } else {
        req.header(DOOR, "cli")
    };
    let headline = match cmd {
        "urgency get" => "urgency",
        "urgency create" => "created urgency",
        "urgency edit" => "edited urgency",
        "urgency enable" => "enabled urgency",
        _ => {
            let v = req.decode::<UrgenciesListView>()?;
            return Ok(render(i, &v.raw, &v.value.urgencies, "no urgencies", |r| {
                let mark = mark(r).map(|m| format!("  {m}")).unwrap_or_default();
                format!(
                    "{}  {}  name={}  color={}{mark}  open={}{}",
                    place(r),
                    r.slug,
                    r.name,
                    r.color,
                    r.open_chunks,
                    default_mark(r)
                )
            }));
        }
    };
    let Answer { value: v, raw, .. } = req.decode::<UrgencyView>()?;
    if i.has("json") {
        return Ok(output(&raw));
    }
    Ok(format!(
        "{headline}  {}  {}{}\nname {}\ncolor {}\nmark {}\nplace {}\nopen chunks {}\nrevision {}",
        v.slug,
        v.urgency_id,
        default_mark(&v),
        v.name,
        v.color,
        mark(&v).unwrap_or("-"),
        place(&v),
        v.open_chunks,
        v.revision
    ))
}
fn place(r: &UrgencyView) -> String {
    r.place
        .map_or_else(|| "retired".into(), |p| format!("{p}."))
}
fn default_mark(r: &UrgencyView) -> &'static str {
    if r.default { "  default" } else { "" }
}
fn mark(r: &UrgencyView) -> Option<&str> {
    r.emoji
        .as_deref()
        .filter(|s| !s.is_empty())
        .or_else(|| r.icon.as_ref().map(|_| "icon"))
}
fn retire(i: &Input, c: &Port, slug: &str, path: &str) -> Result<String, Failure> {
    let mut req = c
        .request("POST", format!("{path}/retire"))
        .header(DOOR, "cli");
    if let Some(target) = i.arg("move-to") {
        req = req.json(json!({"move_to":target}));
    }
    let v = match req.decode::<UrgencyRetireView>() {
        Ok(v) => v,
        Err(Failure::Refusal(p)) if p.kind == "urgency-in-use" => {
            let count = p.raw.get("open_chunks").unwrap_or(&p.detail["open_chunks"]);
            let tenant = c
                .tenant()
                .map(|t| format!(" --tenant {t}"))
                .unwrap_or_default();
            return Err(Failure::local(format!(
                "urgency {slug} carries {count} open chunks\u{1e}name where they go: winter hub urgency retire {slug} --move-to <SLUG>{tenant}\u{1f}"
            )));
        }
        Err(e) => return Err(validation(e)),
    };
    let moved = v.value.moved_chunks;
    Ok(if i.has("json") {
        output(&v.raw)
    } else {
        format!("retired urgency {slug}; moved {moved} open chunks")
    })
}

/// The failure for a document the codec refused, named by `file`.
fn refusal(file: &str, error: &CodecError) -> Failure {
    Failure::local(match error {
        CodecError::Syntax { located, .. } => format!("{file}: {located}"),
        CodecError::Date => {
            format!(
                "{file} contains a TOML date or time\u{1e}quote it to use a string instead\u{1f}"
            )
        }
        CodecError::NonFinite => {
            format!("{file} contains a non-finite number, which JSON cannot represent")
        }
        CodecError::NonStringKey => {
            format!("{file}: contains a non-string key, which JSON cannot represent")
        }
        CodecError::Tagged(_) => {
            format!("{file}: contains a tagged value, which JSON cannot represent")
        }
        CodecError::NotMapping | CodecError::NotSingle => {
            format!("{file}: expected a settings document object")
        }
    })
}
