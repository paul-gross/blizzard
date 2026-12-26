//! Build-only compiler for role operations and success models.
mod models;
mod request;
use serde_json::{Value, json};
use std::{collections::BTreeMap, env, fs, path::PathBuf};

fn read(path: &str) -> Value {
    println!("cargo:rerun-if-changed={path}");
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}
fn list(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn name(v: &Value) -> &str {
    v.as_str().expect("expected string")
}
fn resolve<'a>(doc: &'a Value, v: &'a Value) -> &'a Value {
    if let Some(r) = v["$ref"].as_str() {
        doc.pointer(r.strip_prefix('#').expect("local reference"))
            .expect("missing reference")
    } else {
        v
    }
}
struct Graph<'a> {
    doc: &'a Value,
    models: BTreeMap<String, Value>,
}
impl Graph<'_> {
    fn ty(&mut self, v: &Value) -> String {
        for k in v.as_object().unwrap().keys() {
            assert!(
                matches!(
                    k.as_str(),
                    "title"
                        | "description"
                        | "default"
                        | "type"
                        | "properties"
                        | "required"
                        | "items"
                        | "anyOf"
                        | "enum"
                        | "x-blizzard-open"
                        | "$ref"
                        | "minimum"
                        | "maximum"
                ),
                "unsupported {k}: {v}"
            );
        }
        if let Some(r) = v["$ref"].as_str() {
            let id = r.strip_prefix("#/components/schemas/").unwrap();
            let model = resolve(self.doc, v);
            if model["type"] != "object" {
                self.models.insert(id.into(), model.clone());
                return self.ty(model);
            }
            self.models.insert(id.into(), model.clone());
            return id.into();
        }
        if v.get("anyOf").is_some() {
            let [inner, null] = list(&v["anyOf"]) else {
                panic!("unsupported union: {v}")
            };
            assert_eq!(null["type"], "null");
            return format!("Option<{}>", self.ty(inner));
        }
        match v["type"].as_str() {
            Some("array") => format!("Vec<{}>", self.ty(&v["items"])),
            Some("string") => "String".into(),
            Some("boolean") => "bool".into(),
            Some("integer") => "i64".into(),
            Some("number") => "f64".into(),
            None if v == &json!({}) => "serde_json::Value".into(),
            _ => panic!("unsupported bound schema {v}"),
        }
    }
}
// Follow references once, including cycles. Only response models belong in
// the executable; a missing model must fail the build, not a user's request.
fn collect_models(doc: &Value, node: &Value, models: &mut BTreeMap<String, Value>) {
    match node {
        Value::Object(fields) => {
            if let Some(reference) = fields.get("$ref").and_then(Value::as_str) {
                let key = reference
                    .strip_prefix("#/components/schemas/")
                    .expect("local model reference");
                if !models.contains_key(key) {
                    let target = resolve(doc, node);
                    models.insert(key.to_owned(), target.clone());
                    collect_models(doc, target, models);
                }
            }
            for child in fields.values() {
                collect_models(doc, child, models);
            }
        }
        Value::Array(items) => {
            for child in items {
                collect_models(doc, child, models);
            }
        }
        _ => {}
    }
}
// The document describes the current peer, which always sends every response field. A field an older peer
// omits is named in the bindings, so its answer still decodes and the client reads the field as absent.
fn accept_omissions(doc: &mut Value, omitted: &Value) {
    for (model, fields) in omitted.as_object().into_iter().flatten() {
        let required = doc["components"]["schemas"][model]["required"]
            .as_array_mut()
            .unwrap_or_else(|| panic!("no required fields on {model}"));
        for field in list(fields) {
            let at = required
                .iter()
                .position(|k| k == field)
                .unwrap_or_else(|| panic!("{model} does not require {field}"));
            required.remove(at);
        }
    }
}
pub fn generate(role: &str) {
    println!("cargo:rerun-if-changed=../fleet-cli-core/codegen");
    let mut doc = read(&format!("../../openapi/{role}.openapi.json"));
    let manifest = read("bindings.json");
    accept_omissions(&mut doc, &manifest["older_peer_omits"]);
    let bindings = &manifest["adapters"];
    let pinned = manifest["operations"].as_object().unwrap();
    let commands = manifest["commands"].as_object().unwrap();
    let catalog = read("commands.json")["commands"].take();
    assert_eq!(catalog.as_object().unwrap().len(), commands.len());
    let mut consumers: BTreeMap<&str, Vec<&str>> = BTreeMap::new();
    for (command, routes) in commands {
        assert!(catalog.get(command).is_some(), "unknown command {command}");
        for route in routes.as_array().unwrap() {
            let key = name(route);
            assert!(
                pinned.contains_key(key),
                "unbound operation {key} for {command}"
            );
            consumers.entry(key).or_default().push(command);
        }
    }
    // The common Hub refusal handler can offer the caller's tenant choices.
    if role == "hub" {
        consumers.insert("GET /api/me", vec!["tenant choices"]);
    }
    let mut graph = Graph {
        doc: &doc,
        models: BTreeMap::new(),
    };
    let mut code = String::new();
    let mut areas: BTreeMap<&str, Vec<&str>> = BTreeMap::new();
    for (command, meta) in catalog.as_object().unwrap() {
        areas.entry(name(&meta["area"])).or_default().push(command);
    }
    code += "pub mod ports {\n";
    for (area, commands) in areas {
        let ty = area
            .split('_')
            .map(|part| part[..1].to_ascii_uppercase() + &part[1..])
            .collect::<String>();
        code += &format!(
            "#[derive(Clone)] pub struct {ty}Scope; impl fleet_cli_core::Concept for {ty}Scope {{ const COMMANDS:&'static [&'static str]=&{commands:?}; }} pub type {ty}=fleet_cli_core::Port<{ty}Scope>;\n"
        );
    }
    code += "}\n";
    let mut contracts = json!({"paths":{}});
    let mut responses_by_name = BTreeMap::new();
    let mut operations = String::new();
    let mut ids = std::collections::BTreeSet::new();
    for (path, route) in doc["paths"].as_object().unwrap() {
        for (method, op) in route.as_object().unwrap() {
            if let Some(responses) = op["responses"].as_object() {
                let id = name(&op["operationId"]);
                let key = format!("{} {path}", method.to_ascii_uppercase());
                if !pinned.contains_key(&key) {
                    continue;
                }
                let callers = &consumers[key.as_str()];
                assert_eq!(pinned[&key], id, "operation drift: {key}");
                assert!(ids.insert(id), "duplicate operation {id}");
                let mut decoders = String::new();
                for (status, response) in responses.iter().filter(|(k, _)| k.starts_with('2')) {
                    // Older export routes can omit sections defaulted by the newer reader.
                    let response = match manifest["compatible_read_schema"].get(&key) {
                        Some(source) => {
                            assert_eq!(method, "get");
                            let source = name(source);
                            assert!(pinned.contains_key(&format!("GET {source}")));
                            doc["paths"][source][method]["responses"]
                                .get(status)
                                .unwrap()
                        }
                        None => response,
                    };
                    collect_models(&doc, response, &mut responses_by_name);
                    contracts["paths"][path][method]["responses"][status] = response.clone();
                    let schema = &response["content"]["application/json"]["schema"];
                    if !schema.is_null() {
                        let ty = models::field_type(&doc, schema);
                        decoders += &format!("{status} => fleet_cli_core::accepts::<{ty}>(value),");
                    }
                }
                let method = method.to_ascii_uppercase();
                let decode = if decoders.is_empty() {
                    "|_,_|true".to_owned()
                } else {
                    format!("|status,value| match status {{ {decoders} _ => false }}")
                };
                let empty = list(&manifest["legacy_empty_object"])
                    .iter()
                    .any(|k| k == &key);
                let shape = request::shape(&doc, route, op, empty);
                operations += &format!(
                    "fleet_cli_core::Operation{{callers:&{callers:?},id:{id:?},method:{method:?},path:{path:?},shape:{shape},decode:{decode}}},\n"
                );
            }
        }
    }
    assert_eq!(ids.len(), pinned.len(), "missing bound operation");
    code += &models::generate(&doc, &responses_by_name);
    contracts["components"] = json!({"schemas":responses_by_name});
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    fs::write(out.join("responses.json"), contracts.to_string()).unwrap();
    code += r#"
    pub fn contract()->&'static fleet_cli_core::Contract{
        static DOC:std::sync::OnceLock<fleet_cli_core::Contract>=std::sync::OnceLock::new();
        DOC.get_or_init(||fleet_cli_core::Contract{
            schema:serde_json::from_str(include_str!(concat!(env!("OUT_DIR"),"/responses.json"))).unwrap(),
            operations:OPERATIONS,
        })
    }
    "#;
    code += "pub use models::*;\n";
    code += &format!("static OPERATIONS:&[fleet_cli_core::Operation]=&[{operations}];\n");
    let mut keys = std::collections::BTreeSet::new();
    for (label, binding) in bindings.as_object().unwrap() {
        let (method, path, id) = (name(&binding[0]), name(&binding[1]), name(&binding[2]));
        assert!(
            keys.insert((method, path)),
            "duplicate operation {method} {path}"
        );
        let route = &doc["paths"][path];
        let op = &route[method.to_lowercase()];
        assert_eq!(op["operationId"], id, "{method} {path}");
        assert_eq!(
            doc["paths"]
                .as_object()
                .unwrap()
                .values()
                .flat_map(|p| p.as_object().unwrap().values())
                .filter(|o| o["operationId"] == id)
                .count(),
            1,
            "ambiguous operation {id}"
        );
        let mut params = BTreeMap::new();
        for group in [&route["parameters"], &op["parameters"]] {
            let mut seen = std::collections::BTreeSet::new();
            for p in list(group) {
                let p = resolve(&doc, p);
                let key = (name(&p["in"]), name(&p["name"]));
                assert!(seen.insert(key));
                params.insert(key, p);
            }
        }
        let mut args = String::new();
        let mut queries = BTreeMap::new();
        let mut target = format!("{path:?}.to_string()");
        for ((loc, key), p) in params {
            let s = &p["schema"];
            let t = graph.ty(s);
            let ty = if t.contains("String") { "&str" } else { &t };
            let required = p["required"] == true;
            match loc {
                "path" => {
                    assert!(required && ty == "&str");
                    args += &format!(",{key}:&str");
                    target += &format!(".replace(\"{{{key}}}\",&fleet_cli_core::segment({key})?)")
                }
                "query" => {
                    let field = if required {
                        ty.to_string()
                    } else {
                        format!("Option<{ty}>")
                    };
                    args += &format!(",{key}:{field}");
                    let mut add = String::new();
                    for (bound, cmp) in [("minimum", "<"), ("maximum", ">")] {
                        if let Some(n) = s[bound].as_i64() {
                            add += &format!(
                                "if {key}{cmp}{n}{{return Err(fleet_cli_core::Failure::local(\"invalid {key}\"))}};"
                            )
                        }
                    }
                    add += &format!("pairs.push(({key:?},{key}.to_string()));");
                    if !required {
                        add = format!("\nif let Some({key})={key}{{{add}}}")
                    }
                    queries.insert(key, add);
                }
                _ => panic!("unsupported parameter {loc}"),
            }
        }
        let body = if op.get("requestBody").is_some() {
            let b = resolve(&doc, &op["requestBody"]);
            assert_eq!(b["required"], true);
            let schema = &b["content"]["application/json"]["schema"];
            args += &format!(",body:{}", graph.ty(schema));
            "Some(serde_json::to_value(body).unwrap())"
        } else {
            "None"
        };
        for status in op["responses"].as_object().unwrap().keys() {
            assert!(
                !status.starts_with('2') || status == "200",
                "unsupported success status {status} for {id}"
            );
        }
        let success = resolve(&doc, &op["responses"]["200"]);
        assert_eq!(
            success["content"].as_object().unwrap().len(),
            1,
            "unsupported success media for {id}"
        );
        let schema = &success["content"]["application/json"]["schema"];
        let ty = models::field_type(&doc, schema);
        // Parameter declaration order is not a wire contract. The adapter names its own order.
        let mut query = String::new();
        for key in list(&binding[3]) {
            query += &queries
                .remove(name(key))
                .expect("missing or duplicate query binding");
        }
        assert!(queries.is_empty(), "unbound query parameter for {id}");
        let pairs = if query.is_empty() {
            "let pairs=Vec::new();".into()
        } else {
            format!("let mut pairs=Vec::new();{query}")
        };
        code += &format!(
            "pub fn {label}(client:&fleet_cli_core::Port<impl Sized>{args})->Result<fleet_cli_core::Answer<{ty}>,fleet_cli_core::Failure>{{{pairs} client.invoke({method:?},{target},pairs,{body})}}\n"
        );
    }
    let mut done = std::collections::BTreeSet::new();
    while let Some((id, v)) = graph
        .models
        .clone()
        .into_iter()
        .find(|(k, _)| !done.contains(k))
    {
        done.insert(id.clone());
        if v["type"] != "object" {
            continue;
        }
        code += &format!("#[derive(serde::Serialize,serde::Deserialize)] pub struct {id}{{");
        for (key, schema) in v["properties"].as_object().unwrap() {
            let mut ty = graph.ty(schema);
            if !list(&v["required"]).contains(&json!(key)) {
                ty = format!("Option<{ty}>");
                code += "#[serde(skip_serializing_if=\"Option::is_none\")]"
            }
            code += &format!("pub r#{key}:{ty},");
        }
        code += "}\n";
    }
    fs::write(
        PathBuf::from(env::var_os("OUT_DIR").unwrap()).join(format!("{role}.rs")),
        code,
    )
    .unwrap();
}
