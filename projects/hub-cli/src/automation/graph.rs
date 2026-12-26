use super::*;
use crate::api::models::{AdminGraphSyncResponse, GraphSummaryView, GraphView};
use crate::icon;
use base64::{Engine, engine::general_purpose::STANDARD};
use fleet_cli_core::{
    Document,
    codec::{self, CodecError},
};
use fleet_cli_domain::config::Format;
use std::{fs, io, path::Path};

pub(super) fn request(i: &Input, c: &Port, verb: &str) -> Response {
    let path = || segment(arg(i, "graph_id")).map(|id| format!("/api/graphs/{id}"));
    let answer = match verb {
        "list" => {
            let answer = c
                .request("GET", "/api/graphs")
                .decode::<Vec<GraphSummaryView>>()?;
            return Ok(show(i, answer, |rows| {
                list(rows, "no graphs minted yet", summary)
            }));
        }
        "get" => c.request("GET", path()?).decode::<GraphView>()?,
        "retire" | "enable" => c
            .request("POST", format!("{}/{verb}", path()?))
            .json(json!({}))
            .decode()?,
        "follow-latest" => {
            let policy = match arg(i, "value") {
                "true" => json!(true),
                "false" => json!(false),
                "inherit" => Value::Null,
                _ => return Err(Failure::usage("expected true, false, or inherit")),
            };
            c.request("PATCH", path()?)
                .json(json!({"follow_latest":policy}))
                .decode()?
        }
        "sync" => return sync(i, c),
        "mint" => mint(i, c)?,
        _ => return Err(Failure::usage("unknown graph command")),
    };
    Ok(show(i, answer, |v| render(i, verb, v)))
}

fn mint(i: &Input, c: &Port) -> Result<Answer<GraphView>, Failure> {
    let path = i
        .native("path")
        .map(Path::new)
        .ok_or_else(|| Failure::usage("missing graph path"))?;
    let yaml = if path == Path::new("-") {
        io::read_to_string(io::stdin())
            .map_err(|e| Failure::local(format!("failed to read stdin: {e}")))?
    } else {
        load(path).map_err(|e| Failure::local(format!("failed to load {}: {e}", path.display())))?
    };
    match c
        .request("POST", "/api/graphs")
        .json(json!({"definition_yaml":yaml}))
        .decode()
    {
        Err(Failure::Refusal(problem)) if problem.kind == "graph-definition-invalid" => {
            let mut lines = vec!["graph definition invalid:".into()];
            for (key, label) in [("errors", "error"), ("warnings", "warning")] {
                lines.extend(
                    problem.raw[key]
                        .as_array()
                        .into_iter()
                        .flatten()
                        .map(|msg| {
                            format!(
                                "{label}: {}",
                                msg.as_str()
                                    .map(str::to_owned)
                                    .unwrap_or_else(|| msg.to_string())
                            )
                        }),
                );
            }
            Err(Failure::local(lines.join("\n")))
        }
        other => other,
    }
}

fn load(path: &Path) -> Result<String, String> {
    let extension = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or_default();
    let format = Format::from_extension(extension)
        .ok_or("unsupported extension; expected one of .yaml, .yml, .json, .toml")?;
    let source = fs::read(path).map_err(|e| e.to_string())?;
    let mut doc = codec::decode(&source, format).map_err(|e| match e {
        CodecError::Syntax { located, .. } => located,
        CodecError::Date => "unsupported TOML value: datetime".into(),
        CodecError::NonFinite => "nonfinite floats are not supported".into(),
        CodecError::NonStringKey => "contains a non-string key".into(),
        CodecError::Tagged(tag) => format!("unsupported YAML tag {tag}"),
        CodecError::NotMapping | CodecError::NotSingle => "document root must be a mapping".into(),
    })?;
    let root = doc
        .as_object_mut()
        .ok_or_else(|| "document root must be a mapping".to_owned())?;
    let base = path.parent().unwrap_or(Path::new("."));
    let artifacts = root.shift_remove("artifacts");
    inline(&mut doc, base)?;
    inline_icon(&mut doc, base, "graph")?;
    if let Some(nodes) = doc.get_mut("nodes").and_then(Value::as_object_mut) {
        for (name, node) in nodes {
            inline_icon(node, base, &format!("node `{name}`"))?;
        }
    }
    if let Some(ends) = doc.get_mut("ends") {
        for name in ["done", "stopped"] {
            if let Some(end) = ends.get_mut(name) {
                inline_icon(end, base, &format!("end `{name}`"))?;
            }
        }
    }
    if let Some(mut artifacts) = artifacts.filter(|a| !a.is_null()) {
        if let Some(entries) = artifacts.as_object_mut() {
            for (key, value) in entries {
                if let Some(reference) = value.as_str() {
                    let file = base.join(reference);
                    *value = Value::String(fs::read_to_string(&file).map_err(|_| {
                        format!("artifact `{key}`: no file at `{}`", file.display())
                    })?);
                }
            }
        }
        doc["artifacts"] = artifacts;
    }
    serde_yaml::to_string(&Document(&doc)).map_err(|e| e.to_string())
}

/// Replace `owner`'s string `icon` file reference with the file's media type and bytes.
fn inline_icon(table: &mut Value, base: &Path, owner: &str) -> Result<(), String> {
    let Some(icon) = table.get_mut("icon") else {
        return Ok(());
    };
    let Some(reference) = icon.as_str() else {
        return Ok(());
    };
    let path = base.join(reference);
    let media = icon::media_type(&path).ok_or_else(|| {
        format!(
            "{owner}: icon `{}`: an icon is a .png or .webp file",
            path.display()
        )
    })?;
    let data =
        fs::read(&path).map_err(|_| format!("{owner}: icon: no file at `{}`", path.display()))?;
    *icon = json!({"media_type":media,"data":STANDARD.encode(data)});
    Ok(())
}

fn inline(node: &mut Value, base: &Path) -> Result<(), String> {
    match node {
        Value::Object(map) => {
            for (key, value) in map {
                if matches!(key.as_str(), "prompt" | "prompt_addendum")
                    && let Some(text) = value.as_str()
                    && !text.contains('\n')
                    && (text.starts_with("./") || text.starts_with("../") || text.ends_with(".md"))
                {
                    let path = base.join(text);
                    *value = Value::String(
                        fs::read_to_string(&path)
                            .map_err(|e| format!("{}: {e}", path.display()))?,
                    );
                } else {
                    inline(value, base)?;
                }
            }
        }
        Value::Array(items) => {
            for item in items {
                inline(item, base)?;
            }
        }
        _ => {}
    }
    Ok(())
}

fn summary(r: &GraphSummaryView) -> String {
    let marker = if r.effective {
        "effective"
    } else if r.retired {
        "retired"
    } else {
        "superseded"
    };
    format!(
        "{}  name={}  {marker}  created_at={}",
        r.graph_id, r.name, r.created_at
    )
}

fn sync(i: &Input, c: &Port) -> Response {
    let answer = c
        .request("POST", "/api/admin/graphs/sync")
        .json(json!({}))
        .decode::<AdminGraphSyncResponse>()?;
    let ok = answer.value.ok;
    let text = show(i, answer, |v| {
        list(&v.tenants, "no open tenants", |tenant| {
            let entries = list(
                &tenant.entries,
                "  no packaged graphs to reconcile",
                |entry| {
                    let graph = nonempty(&entry.graph_id)
                        .map(|id| format!(" {id}"))
                        .unwrap_or_default();
                    let info = nonempty(&entry.detail)
                        .map(|detail| format!(" — {detail}"))
                        .unwrap_or_default();
                    format!("  {}: {}{graph}{info}", entry.name, entry.status)
                },
            );
            format!("{}  {}\n{entries}", tenant.tenant_id, tenant.name)
        })
    });
    if !ok {
        println!("{text}");
        return Err(Failure::local(
            "one or more packaged graphs failed to reconcile",
        ));
    }
    Ok(text)
}

fn render(i: &Input, verb: &str, v: &GraphView) -> String {
    let id = arg(i, "graph_id");
    match verb {
        "get" => detail(v),
        "mint" => {
            let mut lines = vec![format!("minted graph {}", v.graph_id)];
            lines.extend(v.warnings.iter().map(|w| format!("warning: {w}")));
            lines.join("\n")
        }
        "follow-latest" => {
            let policy = v
                .follow_latest
                .map(|b| b.to_string())
                .unwrap_or_else(|| "inherit (the hub default)".into());
            format!("graph {id} follow-latest is now {policy}")
        }
        _ => format!("graph {id} is now {}", state(v.retired)),
    }
}

fn detail(v: &GraphView) -> String {
    let mut lines = vec![format!(
        "{}  name={}  {}  entry={}",
        v.graph_id,
        v.name,
        state(v.retired),
        v.entry_node_id
    )];
    for session in &v.sessions {
        let mut parts = Vec::new();
        for (key, text) in [
            ("model", session.model.join(",")),
            ("effort", session.effort.clone().unwrap_or_default()),
            (
                "compaction_window",
                session.compaction_window.clone().unwrap_or_default(),
            ),
            ("harnesses", session.harnesses.join(",")),
        ] {
            if !text.is_empty() {
                parts.push(format!("{key}={text}"));
            }
        }
        if let Some(rotate) = &session.rotate {
            let bounds = [
                ("max_context_tokens", rotate.max_context_tokens),
                ("max_transcript_bytes", rotate.max_transcript_bytes),
                ("max_invocations", rotate.max_invocations),
            ]
            .into_iter()
            .filter_map(|(key, n)| n.map(|n| format!("{key}={n}")))
            .collect::<Vec<_>>();
            if !bounds.is_empty() {
                parts.push(format!("rotate=({})", bounds.join(", ")));
            }
        }
        if parts.is_empty() {
            parts.push("(no pinning)".into());
        }
        lines.push(format!("  session {}  {}", session.name, parts.join("  ")));
    }
    for node in &v.nodes {
        lines.push(format!(
            "  node {}  name={}  executor={}",
            node.node_id, node.name, node.executor
        ));
    }
    for edge in &v.edges {
        lines.push(format!(
            "  edge {} --[{}]--> {}",
            edge.from_node_id, edge.choice_id, edge.to_node_name
        ));
    }
    lines.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn graph_file(body: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("hub-graph-{:032x}", rand::random::<u128>()));
        fs::create_dir_all(&dir).unwrap();
        let file = dir.join("graph.json");
        fs::write(&file, body).unwrap();
        file
    }

    #[test]
    fn a_json_float_survives_into_the_minted_yaml() {
        let file = graph_file(r#"{"name":"g","ratio":0.5}"#);
        let yaml = load(&file).unwrap();
        let back: serde_yaml::Value = serde_yaml::from_str(&yaml).unwrap();
        assert_eq!(back["ratio"].as_f64(), Some(0.5));
        assert!(!yaml.contains("serde_json::private"), "{yaml}");
    }

    #[test]
    fn an_icon_reference_is_replaced_by_its_files_type_and_bytes() {
        let file = graph_file(
            r#"{"name":"g","icon":"graph.png","nodes":{"build":{"icon":"node.WEBP"},"ship":{"emoji":"🚀"}}}"#,
        );
        let dir = file.parent().unwrap();
        fs::write(dir.join("graph.png"), [1, 2, 3]).unwrap();
        fs::write(dir.join("node.WEBP"), [4, 5, 6]).unwrap();

        let back: Value = serde_yaml::from_str(&load(&file).unwrap()).unwrap();

        assert_eq!(
            back,
            json!({
                "name": "g",
                "icon": {"media_type": "image/png", "data": "AQID"},
                "nodes": {
                    "build": {"icon": {"media_type": "image/webp", "data": "BAUG"}},
                    "ship": {"emoji": "🚀"},
                },
            })
        );
    }

    #[test]
    fn end_icons_are_inlined_only_for_known_ends() {
        let file = graph_file(
            r#"{"ends":{"done":{"icon":"./done.png"},"stopped":{"icon":"stop.webp"},"other":{"icon":"missing.png"}}}"#,
        );
        let dir = file.parent().unwrap();
        fs::write(dir.join("done.png"), [1, 2, 3]).unwrap();
        fs::write(dir.join("stop.webp"), [4, 5, 6]).unwrap();

        let back: Value = serde_yaml::from_str(&load(&file).unwrap()).unwrap();
        assert_eq!(
            back["ends"],
            json!({
                "done": {"icon": {"media_type": "image/png", "data": "AQID"}},
                "stopped": {"icon": {"media_type": "image/webp", "data": "BAUG"}},
                "other": {"icon": "missing.png"},
            })
        );
    }

    #[test]
    fn an_inlined_icon_is_sent_as_it_stands() {
        let file = graph_file(r#"{"name":"g","icon":{"media_type":"image/png","data":"AQID"}}"#);
        let back: Value = serde_yaml::from_str(&load(&file).unwrap()).unwrap();
        assert_eq!(
            back["icon"],
            json!({"media_type": "image/png", "data": "AQID"})
        );
    }

    #[test]
    fn an_icon_file_that_is_missing_or_no_icon_is_refused_naming_its_owner() {
        let missing = graph_file(r#"{"name":"g","nodes":{"build":{"icon":"gone.png"}}}"#);
        let error = load(&missing).unwrap_err();
        assert!(
            error.starts_with("node `build`: icon: no file at"),
            "{error}"
        );

        let missing = graph_file(r#"{"ends":{"stopped":{"icon":"gone.png"}}}"#);
        let error = load(&missing).unwrap_err();
        assert!(
            error.starts_with("end `stopped`: icon: no file at"),
            "{error}"
        );

        let svg = graph_file(r#"{"name":"g","icon":"mark.svg"}"#);
        let error = load(&svg).unwrap_err();
        assert!(
            error.ends_with("an icon is a .png or .webp file"),
            "{error}"
        );
    }

    #[test]
    fn a_non_finite_json_number_is_refused_before_any_request() {
        let file = graph_file(r#"{"name":"g","ratio":1e999}"#);
        assert_eq!(
            load(&file).unwrap_err(),
            "nonfinite floats are not supported"
        );
    }
}
