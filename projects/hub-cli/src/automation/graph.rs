use super::*;
use crate::api::models::{AdminGraphSyncResponse, GraphSummaryView, GraphView};
use serde_yaml::Value as Yaml;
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

fn check_toml(v: &toml::Value) -> Result<(), String> {
    match v {
        toml::Value::Table(map) => map.values().try_for_each(check_toml),
        toml::Value::Array(items) => items.iter().try_for_each(check_toml),
        toml::Value::Datetime(_) => Err("unsupported TOML value: datetime".into()),
        toml::Value::Float(n) if !n.is_finite() => Err("nonfinite floats are not supported".into()),
        _ => Ok(()),
    }
}

fn load(path: &Path) -> Result<String, String> {
    let extension = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    if !matches!(extension.as_str(), "yaml" | "yml" | "json" | "toml") {
        return Err("unsupported extension; expected one of .yaml, .yml, .json, .toml".into());
    }
    let source = fs::read_to_string(path).map_err(|e| e.to_string())?;
    // Deserialize through YAML's duplicate-rejecting mapping for both YAML and JSON.
    let mut doc: Yaml = match extension.as_str() {
        "json" => serde_json::from_str(&source).map_err(|e| e.to_string())?,
        "toml" => {
            let parsed: toml::Value = toml::from_str(&source).map_err(|e| e.to_string())?;
            check_toml(&parsed)?;
            serde_yaml::to_value(parsed).map_err(|e| e.to_string())?
        }
        _ => serde_yaml::from_str(&source).map_err(|e| e.to_string())?,
    };
    let root = doc
        .as_mapping_mut()
        .ok_or_else(|| "document root must be a mapping".to_owned())?;
    let base = path.parent().unwrap_or(Path::new("."));
    let artifacts = root.remove("artifacts");
    inline(&mut doc, base)?;
    if let Some(mut artifacts) = artifacts.filter(|a| !a.is_null()) {
        if let Some(entries) = artifacts.as_mapping_mut() {
            for (key, value) in entries {
                if let Some(reference) = value.as_str() {
                    let file = base.join(reference);
                    *value = Yaml::String(fs::read_to_string(&file).map_err(|_| {
                        format!(
                            "artifact `{}`: no file at `{}`",
                            key.as_str().unwrap_or_default(),
                            file.display()
                        )
                    })?);
                }
            }
        }
        doc["artifacts"] = artifacts;
    }
    serde_yaml::to_string(&doc).map_err(|e| e.to_string())
}
fn inline(node: &mut Yaml, base: &Path) -> Result<(), String> {
    match node {
        Yaml::Mapping(map) => {
            for (key, value) in map {
                if matches!(key.as_str(), Some("prompt" | "prompt_addendum"))
                    && let Some(text) = value.as_str()
                    && !text.contains('\n')
                    && (text.starts_with("./") || text.starts_with("../") || text.ends_with(".md"))
                {
                    let path = base.join(text);
                    *value = Yaml::String(
                        fs::read_to_string(&path)
                            .map_err(|e| format!("{}: {e}", path.display()))?,
                    );
                } else {
                    inline(value, base)?;
                }
            }
        }
        Yaml::Sequence(items) => {
            for item in items {
                inline(item, base)?;
            }
        }
        Yaml::Tagged(tag) => return Err(format!("unsupported YAML tag {}", tag.tag)),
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
