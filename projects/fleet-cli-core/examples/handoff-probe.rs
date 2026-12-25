//! A test-only leaf reached through exactly the same invocation boundary as either package.
use fleet_cli_core::{Failure, Input};
use std::{
    os::unix::ffi::OsStrExt,
    process::{Command, ExitCode},
};
fn probe(input: &Input) -> Result<String, Failure> {
    assert!(input.os_var("WINTER_INVOKED_AS").is_none());
    assert_eq!(input.native("dir").unwrap().as_bytes(), b"a \xff");
    let status = Command::new("/bin/sh")
        .args([
            "-c",
            r#"test -z "${WINTER_INVOKED_AS+x}" && test "$TEST_VALUE" = held"#,
        ])
        .status()
        .unwrap();
    assert!(status.success());
    Ok("clean".into())
}
fn main() -> ExitCode {
    // SAFETY: the probe starts no threads before the shared entry point.
    unsafe {
        fleet_cli_core::run(
            "probe",
            "0",
            r#"{
                "groups": {"": {"summary": "Probe the shared entry point",
                                "headings": [{"name": "Probing", "commands": ["probe"]}]}},
                "commands": {"probe": {"summary": "Print clean when the handoff held",
                                       "params": [{"key": "dir", "help": "A directory"}]}}
            }"#,
            probe,
        )
    }
}
