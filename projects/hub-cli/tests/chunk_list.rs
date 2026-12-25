//! `winter hub chunk list` against a scripted hub: the board's window by default, every chunk with
//! `--all`, small pages followed to the end of the cursor, and the left-out notice only when the hub
//! applied the window.

use serde_json::{Map, Value, json};
use std::collections::HashSet;
use std::io::{Read, Write};
use std::net::TcpListener;
use std::process::{Command, Output};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;

const SPEC: &str = include_str!("../../../openapi/hub.openapi.json");
const NOTICE: &str = "older finished chunks are left out; pass --all to list every chunk";

type Script = fn(&str) -> String;

struct Hub {
    url: String,
    seen: Arc<Mutex<Vec<String>>>,
}

fn hub(script: Script) -> Hub {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let seen = Arc::new(Mutex::new(Vec::new()));
    let log = seen.clone();
    thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else { return };
            let mut head = Vec::new();
            let mut buf = [0; 1024];
            while !head.windows(4).any(|w| w == b"\r\n\r\n") {
                match stream.read(&mut buf) {
                    Ok(0) | Err(_) => break,
                    Ok(n) => head.extend_from_slice(&buf[..n]),
                }
            }
            let head = String::from_utf8_lossy(&head).into_owned();
            let mut line = head.lines().next().unwrap_or("").split(' ');
            let request = format!(
                "{} {}",
                line.next().unwrap_or(""),
                line.next().unwrap_or("")
            );
            log.lock().unwrap().push(request.clone());
            let body = script(&request);
            let _ = write!(
                stream,
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
        }
    });
    Hub { url, seen }
}

fn run(hub: &Hub, args: &[&str]) -> Output {
    let home = std::env::temp_dir().join(format!("winter-hub-chunks-{:x}", std::process::id()));
    Command::new(env!("CARGO_BIN_EXE_winter-hub"))
        .args(args)
        .env_clear()
        .env("BZ_HUB_URL", &hub.url)
        .env("HOME", &home)
        .output()
        .unwrap()
}

/// A zero value for `schema`: every required property filled, recursively.
fn zero(doc: &Value, schema: &Value) -> Value {
    if let Some(target) = schema["$ref"].as_str() {
        let name = target.rsplit('/').next().unwrap();
        return zero(doc, &doc["components"]["schemas"][name]);
    }
    if schema.get("anyOf").is_some() {
        return Value::Null;
    }
    if let Some(values) = schema["enum"].as_array() {
        return values[0].clone();
    }
    match schema["type"].as_str() {
        Some("object") => {
            let mut object = Map::new();
            for key in schema["required"].as_array().into_iter().flatten() {
                let key = key.as_str().unwrap();
                object.insert(key.into(), zero(doc, &schema["properties"][key]));
            }
            Value::Object(object)
        }
        Some("array") => json!([]),
        Some("string") => json!(""),
        Some("integer") | Some("number") => json!(0),
        Some("boolean") => json!(false),
        _ => Value::Null,
    }
}

fn chunk(id: usize) -> Value {
    static TEMPLATE: OnceLock<Value> = OnceLock::new();
    let mut row = TEMPLATE
        .get_or_init(|| {
            let doc: Value = serde_json::from_str(SPEC).unwrap();
            zero(&doc, &doc["components"]["schemas"]["ChunkSummary"])
        })
        .clone();
    row["chunk_id"] = json!(format!("ch_{id:05}"));
    row
}

fn param<'a>(request: &'a str, key: &str) -> Option<&'a str> {
    let query = request.split_once('?')?.1;
    query
        .split('&')
        .find_map(|pair| pair.strip_prefix(key)?.strip_prefix('='))
}

const POLICY: &str = r#"{"window_seconds":172800,"floor":10,"done_since":"2026-01-01T00:00:00Z"}"#;
const TOTAL: usize = 5000;

/// A 5,000-chunk hub paged by offset. A cursor `N` opens at offset `N`; every third such page comes back
/// empty with the cursor going on as `N.r`, and the one after it half full: as a windowed page does when
/// the window drops its rows. The policy is named only when the request asks for the board window and
/// `policy` is set.
fn paged(request: &str, policy: bool) -> String {
    let cursor = param(request, "cursor").unwrap_or("0");
    let (start, resumed) = match cursor.strip_suffix(".r") {
        Some(n) => (n.parse::<usize>().unwrap(), true),
        None => (cursor.parse::<usize>().unwrap(), false),
    };
    let limit: usize = param(request, "limit").unwrap().parse().unwrap();
    let (ids, next): (Vec<usize>, Option<String>) = if !resumed && (start / limit) % 3 == 1 {
        (vec![], Some(format!("{start}.r")))
    } else {
        let take = if resumed { limit / 2 } else { limit };
        let end = (start + take).min(TOTAL);
        (
            (start..end).collect(),
            (end < TOTAL).then(|| end.to_string()),
        )
    };
    let windowed = policy && param(request, "board_window") == Some("true");
    json!({
        "chunks": ids.into_iter().map(chunk).collect::<Vec<_>>(),
        "next_cursor": next,
        "board_done_policy": if windowed { serde_json::from_str(POLICY).unwrap() } else { Value::Null },
    })
    .to_string()
}

fn current(request: &str) -> String {
    paged(request, true)
}

/// A hub that answers without the board window: it ignores `board_window` and names a null policy.
fn unwindowed(request: &str) -> String {
    paged(request, false)
}

fn listed(out: &Output) -> Vec<String> {
    let rows: Vec<Value> = serde_json::from_slice(&out.stdout).unwrap();
    rows.iter()
        .map(|r| r["chunk_id"].as_str().unwrap().to_owned())
        .collect()
}

fn every_once(ids: &[String]) {
    assert_eq!(ids.len(), TOTAL);
    assert_eq!(ids.iter().collect::<HashSet<_>>().len(), TOTAL);
}

#[test]
fn the_default_asks_for_the_board_window_in_small_pages_and_follows_the_cursor_past_empty_pages() {
    let h = hub(current);
    let out = run(&h, &["chunk", "list", "--json"]);
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    every_once(&listed(&out));
    let seen = h.seen.lock().unwrap();
    assert!(seen.len() > TOTAL / 100);
    for request in seen.iter() {
        assert_eq!(param(request, "board_window"), Some("true"), "{request}");
        assert_eq!(param(request, "limit"), Some("100"), "{request}");
    }
    assert!(
        seen.iter().any(|r| r.ends_with(".r")),
        "an empty page was walked past"
    );
}

#[test]
fn all_omits_the_board_window_and_lists_every_chunk_once() {
    for project in [None, Some("alpha")] {
        let h = hub(current);
        let mut args = vec!["chunk", "list", "--all", "--json"];
        if let Some(project) = project {
            args.extend(["--project", project]);
        }
        let out = run(&h, &args);
        assert!(
            out.status.success(),
            "{}",
            String::from_utf8_lossy(&out.stderr)
        );
        every_once(&listed(&out));
        assert!(!String::from_utf8_lossy(&out.stderr).contains(NOTICE));
        for request in h.seen.lock().unwrap().iter() {
            assert_eq!(param(request, "board_window"), None, "{request}");
            assert_eq!(param(request, "project"), project, "{request}");
            assert_eq!(param(request, "limit"), Some("100"), "{request}");
        }
    }
}

#[test]
fn the_project_narrows_the_board_window_too() {
    let h = hub(current);
    let out = run(&h, &["chunk", "list", "--project", "alpha", "--json"]);
    assert!(out.status.success());
    for request in h.seen.lock().unwrap().iter() {
        assert_eq!(param(request, "board_window"), Some("true"), "{request}");
        assert_eq!(param(request, "project"), Some("alpha"), "{request}");
    }
}

#[test]
fn the_notice_follows_a_windowed_list_on_stderr_and_only_without_json_or_all() {
    let h = hub(current);
    let home = std::env::temp_dir().join(format!("winter-hub-chunks-{:x}", std::process::id()));
    let both = Command::new("sh")
        .args([
            "-c",
            "\"$0\" chunk list 2>&1",
            env!("CARGO_BIN_EXE_winter-hub"),
        ])
        .env_clear()
        .env("BZ_HUB_URL", &h.url)
        .env("HOME", &home)
        .output()
        .unwrap();
    assert!(both.status.success());
    let shared = String::from_utf8_lossy(&both.stdout);
    assert!(
        shared.lines().last().is_some_and(|l| l.ends_with(NOTICE)),
        "{shared}"
    );
    assert_eq!(shared.lines().count(), TOTAL + 1, "{shared}");

    let h = hub(current);
    let out = run(&h, &["chunk", "list"]);
    assert!(out.status.success());
    let err = String::from_utf8_lossy(&out.stderr);
    assert_eq!(err.matches(NOTICE).count(), 1, "{err}");
    let stdout = String::from_utf8_lossy(&out.stdout);
    assert!(!stdout.contains(NOTICE));
    assert_eq!(stdout.lines().count(), TOTAL);

    let h = hub(current);
    let out = run(&h, &["chunk", "list", "--json"]);
    assert!(out.status.success());
    assert!(!String::from_utf8_lossy(&out.stderr).contains(NOTICE));

    let h = hub(current);
    let out = run(&h, &["chunk", "list", "--all"]);
    assert!(out.status.success());
    assert!(!String::from_utf8_lossy(&out.stderr).contains(NOTICE));
}

#[test]
fn a_hub_that_names_no_policy_lists_everything_and_gets_no_notice() {
    let h = hub(unwindowed);
    let out = run(&h, &["chunk", "list"]);
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    assert!(!String::from_utf8_lossy(&out.stderr).contains(NOTICE));
    assert_eq!(String::from_utf8_lossy(&out.stdout).lines().count(), TOTAL);

    let h = hub(unwindowed);
    let out = run(&h, &["chunk", "list", "--json"]);
    every_once(&listed(&out));
}
