use crate::api::models::{
    CredentialCheckView, CredentialDocument, CredentialSummary, CredentialsListView, ForgeDetail,
    ForgesListView, OperationResultView, SecretView,
};
use crate::api::ports::Connections as Port;
use crate::listing::render;
use fleet_cli_core::{Failure, Input, float, output, quote, segment};
use serde_json::{Value, json};
use std::io::{self, Read};

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    let (kind, verb) = i
        .command()
        .split_once(' ')
        .ok_or_else(|| Failure::usage("missing verb"))?;
    let (collection, key) = match kind {
        "forge" => ("forges", "forge"),
        "credential" => ("credentials", "credential"),
        "secret" => ("secrets", "name"),
        _ => return Err(Failure::usage("unknown connection kind")),
    };
    let root = format!("/api/{collection}");
    if verb == "list" {
        let empty = format!("no {collection} yet");
        let mut req = c.request("GET", root);
        if i.has("include-retired") {
            req = req.query("include_retired", true);
        }
        return Ok(match kind {
            "secret" => {
                let mut page = req.decode::<Vec<SecretView>>()?;
                if i.has("json") {
                    for row in page.raw.as_array_mut().into_iter().flatten() {
                        metadata(row)?;
                    }
                }
                render(i, &page.raw, &page.value, &empty, |r| {
                    format!("{}  r{}  {}", r.name, r.revision, state(r.retired))
                })
            }
            "forge" => {
                let page = req.decode::<ForgesListView>()?;
                render(i, &page.raw["forges"], &page.value.forges, &empty, |r| {
                    format!(
                        "{}  {}  {}  r{}  {}  {}",
                        r.slug,
                        r.name,
                        r.forge_id,
                        r.revision,
                        state(r.retired),
                        r.api_base
                    )
                })
            }
            _ => {
                let page = req.decode::<CredentialsListView>()?;
                render(
                    i,
                    &page.raw["credentials"],
                    &page.value.credentials,
                    &empty,
                    |r| {
                        format!(
                            "{}  {}  {}  r{}  {}  {}  {}  {}",
                            r.slug,
                            r.name,
                            r.credential_id,
                            r.revision,
                            state(r.retired),
                            r.forge_slug,
                            r.binding,
                            r.authority
                        )
                    },
                )
            }
        });
    }
    let name = i.arg(key).unwrap_or_default();
    let path = if verb == "create" {
        root
    } else {
        format!("{root}/{}", segment(name)?)
    };
    if verb == "check" {
        return check(i, c, &path);
    }
    let mut input = String::new();
    let req = match verb {
        "get" => c.request("GET", path),
        "enable" | "retire" => c.request("POST", format!("{path}/{verb}")),
        "create" | "set" if kind == "secret" => {
            io::stdin()
                .read_to_string(&mut input)
                .map_err(|_| Failure::local("could not read the secret from stdin"))?;
            let value = input.trim_end_matches(['\r', '\n']);
            if value.is_empty() {
                return Err(Failure::local(
                    "refusing an empty secret value — pipe the value on stdin",
                ));
            }
            if verb == "create" {
                c.request("POST", path)
                    .json(json!({"name":name,"value":value}))
            } else {
                c.request("PUT", format!("{path}/value"))
                    .json(json!({"value":value}))
            }
        }
        "create" | "edit" => {
            let create = verb == "create";
            let body = fields(i, kind, create)?;
            c.request(if create { "POST" } else { "PATCH" }, path)
                .json(body)
        }
        _ => return Err(Failure::usage("unknown connection operation")),
    };
    let mut req = if verb == "get" {
        req
    } else {
        req.header("X-Blizzard-Door", "cli")
    };
    if let Some(rev) = i.arg("if-match") {
        req = req.header("If-Match", rev);
    }
    if kind == "secret" {
        let submitted = input.trim_end_matches(['\r', '\n']);
        let mut answer = req
            .decode::<SecretView>()
            .map_err(|e| secret_failure(e, verb, name, submitted))?;
        if i.has("json") {
            metadata(&mut answer.raw)?;
            return Ok(output(&answer.raw));
        }
        let row = &answer.value;
        let revision = row.revision;
        return Ok(match verb {
            "get" => secret_detail(row),
            "create" => format!("secret {name} created at revision {revision}"),
            "set" => format!("secret {name} set at revision {revision}"),
            _ => format!("secret {name} is now {}", state(row.retired)),
        });
    }
    let changed = |slug: &str, id: &str, revision: i64, retired: bool| match verb {
        "create" => format!("{kind} {slug} created at revision 1 — id {id}"),
        "edit" => format!("{kind} {slug} is at revision {revision}"),
        _ => format!(
            "{kind} {slug} is now {} at revision {revision}",
            state(retired)
        ),
    };
    Ok(if kind == "forge" {
        let answer = req.decode::<ForgeDetail>()?;
        let r = &answer.value;
        if i.has("json") {
            output(&answer.raw)
        } else if verb == "get" {
            forge_detail(r)
        } else {
            changed(&r.slug, &r.forge_id, r.revision, r.retired)
        }
    } else if verb == "get" {
        let answer = req.decode::<CredentialDocument>()?;
        if i.has("json") {
            output(&answer.raw)
        } else {
            credential_detail(&answer.value)
        }
    } else {
        let answer = req.decode::<CredentialSummary>()?;
        let r = &answer.value;
        if i.has("json") {
            output(&answer.raw)
        } else {
            changed(&r.slug, &r.credential_id, r.revision, r.retired)
        }
    })
}

fn secret_failure(error: Failure, verb: &str, name: &str, submitted: &str) -> Failure {
    let Failure::Refusal(mut p) = error else {
        return error;
    };
    // Never forward structured validation input from a secret write to the
    // shared refusal formatter. Keep typed dispatch and non-echoed prose.
    if !submitted.is_empty() {
        p.raw = Value::Null;
        p.detail = Value::Null;
        p.words = p.words.filter(|words| {
            !submitted
                .lines()
                .filter(|line| !line.is_empty())
                .any(|line| {
                    let escaped = json!(line).to_string();
                    words.contains(line) || words.contains(&escaped[1..escaped.len() - 1])
                })
        });
    }
    match (verb, p.kind.as_str()) {
        ("create", "secret-already-exists") => {
            let message = p
                .words
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| format!("secret {name} already exists"));
            Failure::local(format!("{message} — replace it with `secret set`"))
        }
        ("set", "secret-not-found") => Failure::local(format!(
            "unknown secret {name} — create it with `secret create`"
        )),
        _ => Failure::Refusal(p),
    }
}

// A secret response may only be rendered as metadata, including in JSON mode.
fn metadata(row: &mut Value) -> Result<(), Failure> {
    let fields = row
        .as_object_mut()
        .ok_or_else(|| Failure::local("expected secret metadata"))?;
    fields.remove("value");
    Ok(())
}

fn fields(i: &Input, kind: &str, create: bool) -> Result<Value, Failure> {
    let timing = if kind == "forge" {
        timing(i)?
    } else {
        json!({})
    };
    if kind == "forge" && create {
        let mut body = json!({"slug":i.arg("slug"),"name":i.arg("name"),"kind":i.arg("kind"),
            "api_base":i.arg("api-base"),"web_base":i.arg("web-base"),
            "rate_reserve_watching_pct":percent(i, "rate-reserve-watching")?,
            "rate_reserve_sweeping_pct":percent(i, "rate-reserve-sweeping")?});
        merge(&mut body, timing);
        return Ok(body);
    }
    let mut body = json!({});
    let keys: &[&str] = if kind == "forge" {
        &["slug", "name", "api-base", "web-base"]
    } else {
        &["slug", "name", "secret"]
    };
    for &flag in keys {
        if let Some(v) = i.arg(flag) {
            body[flag.replace('-', "_")] = json!(v);
        }
    }
    if kind == "forge" {
        for flag in ["rate-reserve-watching", "rate-reserve-sweeping"] {
            if let Some(pct) = percent(i, flag)? {
                body[format!("{}_pct", flag.replace('-', "_"))] = json!(pct);
            }
        }
        for (flag, field) in [
            ("web-base", "web_base"),
            ("rate-reserve-watching", "rate_reserve_watching_pct"),
            ("rate-reserve-sweeping", "rate_reserve_sweeping_pct"),
        ] {
            if i.has(&format!("clear-{flag}")) {
                if i.arg(flag).is_some() {
                    return Err(Failure::usage(format!(
                        "choose either --{flag} or --clear-{flag}"
                    )));
                }
                body[field] = Value::Null;
            }
        }
        merge(&mut body, timing);
        for field in i.many("clear") {
            let key = format!("{}_seconds", field.replace('-', "_"));
            if body.get(&key).is_some() {
                return Err(Failure::usage(format!(
                    "--{field} and --clear {field} contradict each other"
                )));
            }
            body[key] = Value::Null;
        }
        if body == json!({}) {
            return Err(Failure::usage(
                "nothing to change — give a field to set or --clear",
            ));
        }
    } else {
        if create {
            body["forge"] = json!(i.arg("forge"));
            body["binding"] = json!(i.arg("binding"));
        }
        let mut settings = json!({});
        if let Some(variant) = i.arg("variant") {
            settings["variant"] = json!(variant);
        }
        for flag in ["app-id", "installation-id"] {
            if let Some(id) = i.arg(flag) {
                settings[flag.replace('-', "_")] = json!(
                    id.parse::<i64>()
                        .map_err(|_| Failure::usage(format!("--{flag} must be an integer")))?
                );
            }
        }
        if create || settings != json!({}) {
            body["settings"] = settings;
        }
    }
    if body == json!({}) {
        return Err(Failure::usage("nothing to change — give a field to set"));
    }
    Ok(body)
}

fn percent(i: &Input, flag: &str) -> Result<Option<i64>, Failure> {
    i.arg(flag)
        .map(|v| {
            v.parse::<i64>()
                .map_err(|_| Failure::usage(format!("--{flag} must be an integer")))
        })
        .transpose()
}

fn merge(body: &mut Value, fields: Value) {
    if let (Some(body), Value::Object(fields)) = (body.as_object_mut(), fields) {
        body.extend(fields);
    }
}

// The call-timing fields given, by wire key.
fn timing(i: &Input) -> Result<Value, Failure> {
    let mut body = json!({});
    if let Some(raw) = i.arg("attempt-timeout") {
        body["attempt_timeout_seconds"] = json!(float(raw).expect("checked by the grammar"));
    }
    if let Some(raw) = i.arg("retry-delays") {
        body["retry_delays_seconds"] = json!(retry_delays(raw)?);
    }
    Ok(body)
}

// Retry waits as text: `none` for no retry, else comma-separated seconds.
fn retry_delays(raw: &str) -> Result<Vec<f64>, Failure> {
    let text = raw.trim();
    if text.to_lowercase() == "none" {
        return Ok(Vec::new());
    }
    text.split(',').map(float).collect::<Option<_>>().ok_or_else(|| {
        Failure::usage(format!(
            "Invalid value for '--retry-delays': {} is not 'none' or comma-separated seconds such as 1,3",
            quote(raw)
        ))
    })
}

// Python's `{:g}`: six significant digits, trailing zeros dropped, and an
// exponent outside 1e-4..1e6.
fn general(n: f64) -> String {
    if n == 0.0 {
        return if n.is_sign_negative() { "-0" } else { "0" }.into();
    }
    let scientific = format!("{n:.5e}");
    let (mantissa, exponent) = scientific.split_once('e').expect("exponent");
    let exponent: i32 = exponent.parse().expect("exponent digits");
    let trim = |s: &str| s.trim_end_matches('0').trim_end_matches('.').to_owned();
    if (-4..6).contains(&exponent) {
        trim(&format!("{n:.*}", (5 - exponent) as usize))
    } else {
        let sign = if exponent < 0 { '-' } else { '+' };
        format!("{}e{sign}{:02}", trim(mantissa), exponent.abs())
    }
}

fn delays(values: &[f64]) -> String {
    let text = values
        .iter()
        .map(|d| general(*d))
        .collect::<Vec<_>>()
        .join(",");
    if text.is_empty() { "none".into() } else { text }
}

// The forge's call timing, `default (VALUE)` for a field it leaves to the hub.
fn timing_line(r: &ForgeDetail) -> String {
    let timeout = match r.attempt_timeout_seconds {
        Some(n) => general(n),
        None => format!("default ({})", general(DEFAULT_ATTEMPT_TIMEOUT)),
    };
    let retries = match &r.retry_delays_seconds {
        Some(values) => delays(values),
        None => format!("default ({})", delays(&DEFAULT_RETRY_DELAYS)),
    };
    format!("attempt_timeout_seconds {timeout}  retry_delays_seconds {retries}")
}

// The hub's call timing for a forge that leaves a field unset.
const DEFAULT_ATTEMPT_TIMEOUT: f64 = 30.0;
const DEFAULT_RETRY_DELAYS: [f64; 2] = [1.0, 3.0];

fn state(retired: bool) -> &'static str {
    if retired { "retired" } else { "enabled" }
}
fn secret_detail(r: &SecretView) -> String {
    let refs = r
        .references
        .iter()
        .map(|item| {
            let label = item
                .label
                .as_deref()
                .filter(|v| !v.is_empty())
                .unwrap_or(&item.key);
            format!("{} {label}", item.kind)
        })
        .collect::<Vec<_>>()
        .join(", ");
    format!(
        "{}  revision {}  {}\ncreated {}\nreplaced {} by {}\nused by {}",
        r.name,
        r.revision,
        state(r.retired),
        r.created_at,
        r.replaced_at,
        r.replaced_by,
        if refs.is_empty() { "-" } else { &refs }
    )
}
fn forge_detail(r: &ForgeDetail) -> String {
    let offers = r.offered.join(", ");
    let mut lines = vec![
        format!(
            "{}  {}  revision {}  {}",
            r.slug,
            r.name,
            r.revision,
            state(r.retired)
        ),
        format!("id {}  kind {}", r.forge_id, r.kind),
        format!(
            "api_base {}  web_base {}  web_origin {}",
            r.api_base,
            r.web_base.as_deref().unwrap_or("None"),
            r.web_origin
        ),
        timing_line(r),
        format!("created {} by {}", r.created_at, r.created_by),
        format!("offers {}", if offers.is_empty() { "-" } else { &offers }),
    ];
    for (items, label) in [
        (&r.repositories, "repository"),
        (&r.work_sources, "work source"),
    ] {
        for item in items {
            lines.push(format!(
                "{label} {}  {}",
                item.label.as_deref().unwrap_or("None"),
                item.key
            ));
        }
    }
    for budget in &r.budgets {
        let secret = budget
            .secret_name
            .as_deref()
            .filter(|s| !s.is_empty())
            .unwrap_or("(anonymous)");
        lines.push(format!(
            "budget {secret}  {}  {}/{}  resets {}",
            budget.bucket, budget.remaining, budget.limit, budget.reset
        ));
    }
    lines.join("\n")
}
fn credential_detail(r: &CredentialDocument) -> String {
    let mut lines = vec![
        format!(
            "{}  {}  revision {}  {}",
            r.slug,
            r.name,
            r.revision,
            state(r.retired)
        ),
        format!("id {}", r.credential_id),
        format!(
            "forge {}  binding {}  secret {}",
            r.forge_slug, r.binding, r.secret_name
        ),
        format!("authority {}", r.authority),
    ];
    for (key, v) in &r.settings {
        let value = v
            .as_str()
            .map(str::to_owned)
            .unwrap_or_else(|| v.to_string());
        lines.push(format!("setting {key} {value}"));
    }
    lines.push(format!("created {} by {}", r.created_at, r.created_by));
    for item in &r.referrers {
        lines.push(format!("{} {}  {}", item.kind, item.label, item.key));
    }
    lines.join("\n")
}

fn check(i: &Input, c: &Port, path: &str) -> Result<String, Failure> {
    let mut body = json!({});
    for (flag, key) in [("repo", "repositories"), ("source", "work_sources")] {
        let filters = i.many(flag);
        if !filters.is_empty() {
            body[key] = json!(filters);
        }
    }
    let answer = c
        .request("POST", format!("{path}/checks"))
        .timeout(75)
        .json(body)
        .decode::<CredentialCheckView>()?;
    let report = &answer.value;
    let failed = (!report.uses.is_empty() && !report.uses.iter().any(|u| u.reached))
        || report
            .mint
            .iter()
            .chain(report.uses.iter().flat_map(|u| &u.operations))
            .any(|op| matches!(op.outcome.as_str(), "refused" | "unsupported"));
    let output = if i.has("json") {
        output(&answer.raw)
    } else {
        check_lines(report)
    };
    if failed {
        println!("{output}");
        return Err(Failure::exit(1));
    }
    Ok(output)
}
fn check_lines(report: &CredentialCheckView) -> String {
    let mut lines = vec![format!(
        "credential {}  {}{}",
        report.credential,
        report.binding,
        suffix(report.variant.as_deref())
    )];
    if report.variant_contradicted {
        lines.push("warning: the declared variant contradicts the token the secret holds".into());
    }
    if let Some(mint) = &report.mint {
        lines.push(operation(mint));
    }
    for item in &report.uses {
        let reached = if item.reached { "" } else { "  (not reached)" };
        lines.push(format!("{} {}  {}{reached}", item.kind, item.slug, item.id));
        for op in &item.operations {
            lines.push(format!("  {}", operation(op)));
        }
    }
    if let Some(reason) = &report.unreached_reason {
        lines.push(format!("no use reached: {reason}"));
    }
    lines.push(report.not_evaluated.clone());
    lines.join("\n")
}
fn suffix(value: Option<&str>) -> String {
    value
        .filter(|s| !s.is_empty())
        .map(|s| format!("  {s}"))
        .unwrap_or_default()
}
fn operation(op: &OperationResultView) -> String {
    format!(
        "{}  {}{}",
        op.operation,
        op.outcome,
        suffix(op.detail.as_deref())
    )
}

#[cfg(test)]
mod tests {
    use super::{delays, general, retry_delays};

    #[test]
    fn general_matches_python_g() {
        for (n, text) in [
            (30.0, "30"),
            (0.5, "0.5"),
            (12.25, "12.25"),
            (1e-5, "1e-05"),
            (0.0001, "0.0001"),
            (123456.0, "123456"),
            (1234567.0, "1.23457e+06"),
            (2.0 / 3.0, "0.666667"),
        ] {
            assert_eq!(general(n), text);
        }
        assert_eq!(delays(&[]), "none");
        assert_eq!(delays(&[1.0, 3.5]), "1,3.5");
    }

    #[test]
    fn retry_delays_reads_none_or_seconds() {
        assert_eq!(retry_delays(" None ").ok(), Some(vec![]));
        assert_eq!(retry_delays("1, 3").ok(), Some(vec![1.0, 3.0]));
        assert!(retry_delays("1,x").is_err());
        assert!(retry_delays("").is_err());
    }
}
