use crate::api::models::{
    AskResponse, ChunkAskView, ChunkNoteView, HeartbeatResponse, HistoryRowView,
    SessionEndResponse, WorkItemsView,
};
use crate::api::ports::Leases as Port;
use crate::worker::unreadable;
use fleet_cli_core::{Failure, Input, segment};
use serde_json::json;

pub(crate) fn run(i: &Input, c: &Port) -> Result<String, Failure> {
    let verb = i.command();
    if verb == "pm-items" {
        eprintln!(
            "warning: `winter runner pm-items` is deprecated — use `winter runner work-items`"
        );
    }
    if matches!(verb, "work-items" | "pm-items") {
        if i.var("BLIZZARD_RUNNER_URL").is_none_or(str::is_empty) {
            return Err(Failure::local(
                "work-items: no BLIZZARD_RUNNER_URL in the environment",
            ));
        }
        let chunk = segment(i.arg("chunk_id").unwrap_or_default())?;
        return c
            .request("GET", format!("/api/chunks/{chunk}/work-items"))
            .decode::<WorkItemsView>()
            .map(|answer| answer.text)
            .map_err(|e| {
                Failure::local(format!(
                    "work-items: could not read the work item ({})",
                    e.message()
                ))
            });
    }
    let lease = crate::worker::lease(i, verb)?;
    let base = crate::worker::lease_base(&lease)?;
    let failed = |why: &str, e: Failure| Failure::local(format!("{verb}: {why} ({})", e.message()));
    match verb {
        "heartbeat" | "session-end" => {
            let recorded = if verb == "heartbeat" {
                c.request("POST", "/api/heartbeat")
                    .json(json!({"lease_id": lease.as_str()}))
                    .decode::<HeartbeatResponse>()
                    .map(|a| a.value.recorded)
            } else {
                c.request("POST", format!("{base}/session-end"))
                    .decode::<SessionEndResponse>()
                    .map(|a| a.value.recorded)
            }
            .map_err(|e| failed("could not reach the runner", e))?;
            if !recorded {
                return Err(unreadable(c));
            }
            Ok(String::new())
        }
        "ask" => {
            let mut body = json!({"question": i.arg("prompt")});
            if let Some(options) = i.arg("options").filter(|s| !s.is_empty()) {
                body["options"] = json!(
                    options
                        .split('|')
                        .filter(|s| !s.is_empty())
                        .collect::<Vec<_>>()
                );
            }
            let response = c
                .request("POST", format!("{base}/asks"))
                .json(body)
                .decode::<AskResponse>()
                .map_err(|e| failed("could not record the question", e))?;
            if !response.value.recorded {
                return Err(unreadable(c));
            }
            println!("{}", response.value.question_id);
            Ok(String::new())
        }
        "chunk history" | "chunk notes" | "chunk asks" => {
            let resource = verb.trim_start_matches("chunk ");
            let request = c.request("GET", format!("{base}/{resource}"));
            match resource {
                "history" => request.decode::<Vec<HistoryRowView>>().map(|a| a.text),
                "notes" => request.decode::<Vec<ChunkNoteView>>().map(|a| a.text),
                "asks" => request.decode::<Vec<ChunkAskView>>().map(|a| a.text),
                _ => unreachable!(),
            }
            .map_err(|e| failed(&format!("could not read the {resource}"), e))
        }
        _ => Err(Failure::usage(format!("unknown worker command: {verb}"))),
    }
}
