//! The typed `blizzard-host.toml` the Rust clients read: the keys they use, with
//! the defaults the config contract declares, read through the codec.

use crate::codec::{self, CodecError};
use fleet_cli_domain::hostfile::{Agents, Binding, Entry};
use serde_json::Value;
use std::{fmt, fs, path::Path};

pub const FILE: &str = "blizzard-host.toml";
/// `hub_url`'s default, pinned to `contracts/config/host.json` by a test.
pub const DEFAULT_HUB_URL: &str = "http://127.0.0.1:8421";
const TOKEN_VARIABLE: &str = "BZ_HOST_TOKEN";

#[derive(Debug, PartialEq, Eq)]
pub struct HostFile {
    pub hub_url: String,
    host_token: Option<String>,
    pub runners: Vec<Entry>,
}

#[derive(Debug)]
pub enum HostError {
    Unreadable { path: String, reason: String },
    Malformed { path: String, reason: String },
}

impl fmt::Display for HostError {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        let (Self::Unreadable { path, reason } | Self::Malformed { path, reason }) = self;
        write!(f, "{path}: {reason}")
    }
}

/// Read and parse the host file under `dir`.
pub fn read(dir: &Path) -> Result<HostFile, HostError> {
    let path = dir.join(FILE);
    let shown = path.display().to_string();
    let text = fs::read(&path).map_err(|e| HostError::Unreadable {
        path: shown.clone(),
        reason: e.to_string(),
    })?;
    parse(&text).map_err(|e| HostError::Malformed {
        path: shown,
        reason: match e {
            CodecError::Syntax { located, .. } => located,
            _ => "is not a TOML table".into(),
        },
    })
}

pub fn parse(bytes: &[u8]) -> Result<HostFile, CodecError> {
    let doc = codec::inspect_toml(bytes)?;
    let string = |key: &str| doc.get(key).and_then(Value::as_str);
    Ok(HostFile {
        hub_url: string("hub_url").unwrap_or(DEFAULT_HUB_URL).to_owned(),
        host_token: string("host_token").map(str::to_owned),
        runners: doc
            .get("runner")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .map(entry)
            .collect(),
    })
}

fn entry(runner: &Value) -> Entry {
    let text = |v: &Value, key: &str| v.get(key).and_then(Value::as_str).map(str::to_owned);
    Entry {
        name: text(runner, "name"),
        id: text(runner, "id"),
        agents: match runner.get("agents") {
            None => Agents::Absent,
            Some(n) => n.as_i64().map_or(Agents::Other, Agents::Count),
        },
        projects: runner
            .get("projects")
            .and_then(Value::as_array)
            .map(|rows| {
                rows.iter()
                    .map(|p| Binding {
                        project: text(p, "project"),
                        workspace: text(p, "workspace"),
                        names_agents: p.get("agents").is_some(),
                    })
                    .collect()
            }),
    }
}

impl HostFile {
    /// Whether the host holds a token: `BZ_HOST_TOKEN` in the environment
    /// (passed as `env`), the file's `host_token`, or the host directory's `.env`.
    pub fn holds_token(&self, env: Option<&str>, dir: &Path) -> bool {
        env.is_some_and(|v| !v.is_empty())
            || self.host_token.as_deref().is_some_and(|v| !v.is_empty())
            || dotenv_token(dir)
    }
}

fn dotenv_token(dir: &Path) -> bool {
    fs::read_to_string(dir.join(".env"))
        .unwrap_or_default()
        .lines()
        .filter_map(|line| {
            let line = line.trim();
            let (k, v) = line
                .strip_prefix("export ")
                .unwrap_or(line)
                .split_once('=')?;
            (k.trim() == TOKEN_VARIABLE).then(|| {
                !v.split(" #")
                    .next()
                    .unwrap_or_default()
                    .trim()
                    .trim_matches(['\'', '"'])
                    .is_empty()
            })
        })
        .next_back()
        .unwrap_or(false)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn scratch() -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("host-test-{:032x}", rand_suffix()));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn rand_suffix() -> u128 {
        let mut bytes = [0u8; 16];
        getrandom::fill(&mut bytes).unwrap();
        u128::from_le_bytes(bytes)
    }

    #[test]
    fn a_declared_default_equals_the_config_contract() {
        let contract: Value = serde_json::from_str(include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../contracts/config/host.json"
        )))
        .unwrap();
        let default = |path: &str| {
            contract["keys"]
                .as_array()
                .unwrap()
                .iter()
                .find(|k| k["path"] == path)
                .unwrap_or_else(|| panic!("the contract declares no {path}"))["default"]
                .clone()
        };
        assert_eq!(default("hub_url"), Value::from(DEFAULT_HUB_URL));
        assert_eq!(default("host_token"), Value::Null);
        assert_eq!(parse(b"").unwrap().hub_url, DEFAULT_HUB_URL);
        assert!(parse(b"").unwrap().host_token.is_none());
    }

    #[test]
    fn the_runner_entries_carry_what_the_clients_read() {
        let file = parse(
            br#"hub_url = "https://hub.example"
[[runner]]
name = "north"
id = "r1"
agents = 2
projects = [{project = "p", workspace = "w"}]

[[runner]]
name = "south"
agents = "many"
"#,
        )
        .unwrap();
        assert_eq!(file.hub_url, "https://hub.example");
        let [north, south] = file.runners.as_slice() else {
            panic!("two runners");
        };
        assert_eq!(north.id.as_deref(), Some("r1"));
        assert_eq!(north.agents, Agents::Count(2));
        assert_eq!(
            north.projects.as_ref().unwrap()[0].workspace.as_deref(),
            Some("w")
        );
        assert_eq!(south.agents, Agents::Other);
        assert!(south.projects.is_none());
    }

    #[test]
    fn the_environment_token_overrides_the_file_and_a_dotenv_token_counts() {
        let dir = scratch();
        let bare = parse(b"").unwrap();
        assert!(!bare.holds_token(None, &dir));
        assert!(!bare.holds_token(Some(""), &dir));
        assert!(bare.holds_token(Some("t"), &dir));
        let filed = parse(b"host_token = \"t\"").unwrap();
        assert!(filed.holds_token(None, &dir));
        fs::write(dir.join(".env"), "export BZ_HOST_TOKEN='tok' # c\n").unwrap();
        assert!(bare.holds_token(None, &dir));
        fs::write(dir.join(".env"), "BZ_HOST_TOKEN=\n").unwrap();
        assert!(!bare.holds_token(None, &dir));
    }

    #[test]
    fn a_date_or_nan_elsewhere_in_the_file_does_not_stop_it_reading() {
        let file = parse(b"created = 2026-01-01\nratio = nan\nhub_url = \"http://h\"\n").unwrap();
        assert_eq!(file.hub_url, "http://h");
    }

    #[test]
    fn a_malformed_file_fails_with_its_parse_message_and_path() {
        let dir = scratch();
        fs::write(dir.join(FILE), "hub_url = \n").unwrap();
        let error = read(&dir).unwrap_err().to_string();
        assert!(
            error.starts_with(&dir.join(FILE).display().to_string()),
            "{error}"
        );
        assert!(error.contains("TOML parse error"), "{error}");
        let missing = read(&scratch()).unwrap_err();
        assert!(matches!(missing, HostError::Unreadable { .. }));
    }
}
