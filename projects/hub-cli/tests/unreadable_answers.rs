//! The compiled `winter-hub` against a scripted hub: a refused read or issuance
//! names the request that produced the answer, and a mismatched preflight never
//! reaches the POST.

use std::io::{Read, Write};
use std::net::TcpListener;
use std::process::{Command, Output};
use std::sync::{Arc, Mutex};
use std::thread;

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
    let home = std::env::temp_dir().join(format!("winter-hub-it-{:x}", std::process::id()));
    Command::new(env!("CARGO_BIN_EXE_winter-hub"))
        .args(args)
        // Nothing ambient: a fleet worker's own session would name its live runner and hub here.
        .env_clear()
        .env("BZ_HUB_URL", &hub.url)
        .env("HOME", &home)
        .output()
        .unwrap()
}

fn stderr(out: &Output) -> String {
    String::from_utf8_lossy(&out.stderr).into_owned()
}

fn page(request: &str) -> String {
    let _ = request;
    r#"{"events":[],"next_cursor":"same"}"#.into()
}

fn rows_not_a_list(_: &str) -> String {
    r#"{"events":{"a":1},"next_cursor":null}"#.into()
}

#[test]
fn a_repeated_events_cursor_is_an_unreadable_answer_in_both_modes() {
    for mode in [&["events", "--all"][..], &["events", "--all", "--json"][..]] {
        let h = hub(page);
        let out = run(&h, mode);
        assert!(!out.status.success());
        let err = stderr(&out);
        assert!(
            err.contains("GET /events: unreadable answer from the hub"),
            "{err}"
        );
    }
}

#[test]
fn malformed_raw_event_rows_are_an_unreadable_answer_in_json_mode() {
    let h = hub(rows_not_a_list);
    let out = run(&h, &["events", "--all", "--json"]);
    assert!(!out.status.success());
    let err = stderr(&out);
    assert!(
        err.contains("GET /events: unreadable answer from the hub"),
        "{err}"
    );
}

fn registration(id: &str) -> String {
    format!(
        r#"{{"added_at":"t","added_by":null,"agents":null,"bindings":null,"capabilities":[],"connection":"online","declared_subscriptions":null,"declining":[],"env_capacity":null,"gates":[],"host_id":null,"hub_paused":false,"last_seen_at":null,"locally_paused":false,"locally_paused_by":null,"locally_paused_reason":null,"mark":null,"online":true,"projects":[],"registered_at":null,"retired":false,"retired_at":null,"retired_by":null,"runner_id":"{id}","runner_name":"n","subscription":null,"subscription_unrostered":false,"subscriptions":[],"unenforceable_gates":[],"version":null,"version_refusal":null,"version_standing":null,"workspace_id":null}}"#
    )
}

fn mismatched_registration(request: &str) -> String {
    if request.starts_with("GET ") {
        registration("other")
    } else {
        panic!("the POST must never be sent: {request}")
    }
}

#[test]
fn a_mismatched_preflight_blames_the_registration_read_and_never_posts() {
    let h = hub(mismatched_registration);
    let out = run(&h, &["runner", "enroll", "r1"]);
    assert!(!out.status.success());
    assert!(
        stderr(&out).contains("GET /runners/r1: unreadable answer"),
        "{}",
        stderr(&out)
    );
    assert_eq!(*h.seen.lock().unwrap(), ["GET /api/runners/r1"]);
}

fn wrong_grant(request: &str) -> String {
    match request.split_once(' ').unwrap() {
        ("GET", _) => registration("r1"),
        (_, path) if path.contains("/hosts/") => {
            r#"{"host_id":"someone-else","token":"s3cret"}"#.into()
        }
        _ => r#"{"runner_id":"r1","token":""}"#.into(),
    }
}

#[test]
fn a_decoded_but_invalid_grant_blames_the_post_that_issued_it() {
    let h = hub(wrong_grant);
    let out = run(&h, &["runner", "enroll", "r1"]);
    let err = stderr(&out);
    assert!(!out.status.success());
    assert!(
        err.contains("POST /runners/r1/enrollments: unreadable answer"),
        "{err}"
    );
    assert!(!err.contains("s3cret"));

    let h = hub(wrong_grant);
    let out = run(&h, &["runner-host", "enroll", "h1"]);
    let err = stderr(&out);
    assert!(!out.status.success());
    assert!(
        err.contains("POST /hosts/h1/enrollments: unreadable answer"),
        "{err}"
    );
    assert!(!err.contains("s3cret"));
}
