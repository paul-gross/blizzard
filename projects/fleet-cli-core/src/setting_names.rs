//! The environment variables a client reads under two names: its Winter name and
//! the deprecated Blizzard name it replaces. Either alone supplies the setting;
//! both set must agree, or the client refuses naming the two variables, never a
//! value, so a refusal leaks no secret.

use crate::Failure;
use std::{
    collections::HashMap,
    ffi::{OsStr, OsString},
};

/// A setting's Winter variable `name` and the deprecated `legacy` one.
pub struct SettingName {
    pub name: &'static str,
    pub legacy: &'static str,
    /// Whether two spellings carry the same typed value.
    same: fn(&OsStr, &OsStr) -> bool,
}

fn exact(a: &OsStr, b: &OsStr) -> bool {
    a == b
}

/// A URL keeps one meaning with or without trailing slashes.
fn url(a: &OsStr, b: &OsStr) -> bool {
    let trim = |s: &OsStr| s.to_string_lossy().trim_end_matches('/').to_owned();
    a == b || trim(a) == trim(b)
}

/// A switch is on whenever it is set non-empty.
fn switch(a: &OsStr, b: &OsStr) -> bool {
    a.is_empty() == b.is_empty()
}

/// Milliseconds agree by number when both parse, else as exact strings.
fn millis(a: &OsStr, b: &OsStr) -> bool {
    let number = |s: &OsStr| s.to_str()?.parse::<u64>().ok();
    match (number(a), number(b)) {
        (Some(x), Some(y)) => x == y,
        _ => a == b,
    }
}

const fn pair(
    name: &'static str,
    legacy: &'static str,
    same: fn(&OsStr, &OsStr) -> bool,
) -> SettingName {
    SettingName { name, legacy, same }
}

pub const HUB_URL: SettingName = pair("WH_URL", "BZ_HUB_URL", url);
pub const HUB_TENANT: SettingName = pair("WH_TENANT", "BZ_HUB_TENANT", exact);
pub const HUB_TRACE_DEBUG: SettingName = pair("WH_TRACE_DEBUG", "BLIZZARD_TRACE_DEBUG", switch);
pub const HUB_TRACE_SEND_CAP_MS: SettingName =
    pair("WH_TRACE_SEND_CAP_MS", "BLIZZARD_TRACE_SEND_CAP_MS", millis);
pub const RUNNER_URL: SettingName = pair("WR_URL", "BZ_RUNNER_URL", url);
pub const RUNNER_DIR: SettingName = pair("WR_DIR", "BZ_RUNNER_DIR", exact);
pub const RUNNER_HOST_TOKEN: SettingName = pair("WR_HOST_TOKEN", "BZ_HOST_TOKEN", exact);
pub const RUNNER_TRACE_DEBUG: SettingName = pair("WR_TRACE_DEBUG", "BLIZZARD_TRACE_DEBUG", switch);
pub const RUNNER_TRACE_SEND_CAP_MS: SettingName =
    pair("WR_TRACE_SEND_CAP_MS", "BLIZZARD_TRACE_SEND_CAP_MS", millis);

/// Every pair each role's client reads.
pub fn role(role: &str) -> &'static [SettingName] {
    const HUB: &[SettingName] = &[HUB_URL, HUB_TENANT, HUB_TRACE_DEBUG, HUB_TRACE_SEND_CAP_MS];
    const RUNNER: &[SettingName] = &[
        RUNNER_URL,
        RUNNER_DIR,
        RUNNER_HOST_TOKEN,
        RUNNER_TRACE_DEBUG,
        RUNNER_TRACE_SEND_CAP_MS,
    ];
    if role == "hub" { HUB } else { RUNNER }
}

impl SettingName {
    /// The value either name carries, or `None` when neither is set.
    pub fn read<'a>(
        &self,
        env: &'a HashMap<OsString, OsString>,
    ) -> Result<Option<&'a OsString>, Failure> {
        let new = env.get(OsStr::new(self.name));
        let old = env.get(OsStr::new(self.legacy));
        match (new, old) {
            (Some(a), Some(b)) if !(self.same)(a, b) => Err(Failure::local(format!(
                "{} and {} are both set and disagree\u{1e}set only {}\u{1f}",
                self.name, self.legacy, self.name
            ))),
            _ => Ok(new.or(old)),
        }
    }
}

/// Refuse the first disagreeing pair, then leave each setting under its Winter
/// name alone, so readers consult one spelling.
pub fn resolve(
    pairs: &[SettingName],
    env: &mut HashMap<OsString, OsString>,
) -> Result<(), Failure> {
    for pair in pairs {
        let value = pair.read(env)?.cloned();
        env.remove(OsStr::new(pair.legacy));
        if let Some(value) = value {
            env.insert(pair.name.into(), value);
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn env(vars: &[(&str, &str)]) -> HashMap<OsString, OsString> {
        vars.iter()
            .map(|(k, v)| ((*k).into(), (*v).into()))
            .collect()
    }

    fn read(pair: &SettingName, vars: &[(&str, &str)]) -> Result<Option<String>, String> {
        pair.read(&env(vars))
            .map(|v| v.map(|v| v.to_string_lossy().into_owned()))
            .map_err(Failure::message)
    }

    #[test]
    fn either_name_alone_supplies_the_setting() {
        assert_eq!(read(&HUB_URL, &[]), Ok(None));
        assert_eq!(
            read(&HUB_URL, &[("BZ_HUB_URL", "http://old")]),
            Ok(Some("http://old".into()))
        );
        assert_eq!(
            read(&HUB_URL, &[("WH_URL", "http://new")]),
            Ok(Some("http://new".into()))
        );
    }

    #[test]
    fn matching_names_agree_by_typed_value() {
        let both = [("WH_URL", "http://h/"), ("BZ_HUB_URL", "http://h")];
        assert_eq!(read(&HUB_URL, &both), Ok(Some("http://h/".into())));
        let caps = [
            ("WR_TRACE_SEND_CAP_MS", "0250"),
            ("BLIZZARD_TRACE_SEND_CAP_MS", "250"),
        ];
        assert_eq!(
            read(&RUNNER_TRACE_SEND_CAP_MS, &caps),
            Ok(Some("0250".into()))
        );
        let debug = [("WH_TRACE_DEBUG", "1"), ("BLIZZARD_TRACE_DEBUG", "yes")];
        assert_eq!(read(&HUB_TRACE_DEBUG, &debug), Ok(Some("1".into())));
    }

    #[test]
    fn conflicting_names_refuse_naming_only_the_variables() {
        let refusal = read(
            &RUNNER_HOST_TOKEN,
            &[("WR_HOST_TOKEN", "secret-a"), ("BZ_HOST_TOKEN", "secret-b")],
        )
        .unwrap_err();
        assert_eq!(
            refusal,
            "WR_HOST_TOKEN and BZ_HOST_TOKEN are both set and disagree\u{1e}set only WR_HOST_TOKEN\u{1f}"
        );
        assert!(!refusal.contains("secret"));
        // A secret agrees only byte for byte.
        let spaced = [("WR_HOST_TOKEN", "tok"), ("BZ_HOST_TOKEN", "tok ")];
        assert!(read(&RUNNER_HOST_TOKEN, &spaced).is_err());
        let tenants = [("WH_TENANT", "a"), ("BZ_HUB_TENANT", "")];
        assert!(read(&HUB_TENANT, &tenants).is_err());
    }

    #[test]
    fn malformed_values_agree_only_as_exact_strings() {
        let caps = |a, b| {
            [
                ("WH_TRACE_SEND_CAP_MS", a),
                ("BLIZZARD_TRACE_SEND_CAP_MS", b),
            ]
        };
        assert!(read(&HUB_TRACE_SEND_CAP_MS, &caps("soon", "soon")).is_ok());
        assert!(read(&HUB_TRACE_SEND_CAP_MS, &caps("soon", "100")).is_err());
        assert!(read(&HUB_TRACE_SEND_CAP_MS, &caps("soon", "later")).is_err());
    }

    #[test]
    fn resolve_leaves_only_the_winter_name() {
        let mut vars = env(&[("BZ_RUNNER_DIR", "/srv"), ("BZ_HOST_TOKEN", "t")]);
        resolve(role("runner"), &mut vars).unwrap();
        assert_eq!(vars, env(&[("WR_DIR", "/srv"), ("WR_HOST_TOKEN", "t")]));
        let mut conflict = env(&[("WH_URL", "http://a"), ("BZ_HUB_URL", "http://b")]);
        assert!(resolve(role("hub"), &mut conflict).is_err());
        // Each role reads only its own trace names.
        let mut trace = env(&[("WR_TRACE_DEBUG", "1")]);
        resolve(role("hub"), &mut trace).unwrap();
        assert_eq!(trace, env(&[("WR_TRACE_DEBUG", "1")]));
    }
}
