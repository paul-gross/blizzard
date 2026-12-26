use fleet_cli_core::{Failure, Input};
use fleet_cli_domain::session::{SessionToken, SessionWriter};
use serde_json::Value;
use std::{
    collections::BTreeMap,
    fs::{self, DirBuilder, OpenOptions, Permissions},
    io,
    os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
};

const FILE: &str = "winter/fleet/sessions.json";
const LEGACY_FILE: &str = "blizzard/sessions.json";

pub(crate) struct Sessions<'a> {
    // Every write goes to the file under the state home.
    path: Option<PathBuf>,
    // Files earlier releases wrote under the config home, newest first: the first existing one is read while the
    // state file is absent, and none is ever written.
    legacy: Vec<PathBuf>,
    // Keep the configured spelling, before the HTTP client normalizes the URL.
    key: &'a str,
    // Logout must only remove the session used for its remote request.
    original: Option<SessionToken>,
}

impl<'a> Sessions<'a> {
    pub(crate) fn new(i: &Input, base: &'a str) -> Self {
        let (path, legacy) = locate(|name| i.os_var(name).map(PathBuf::from));
        Self::load(path, legacy, base)
    }

    /// No sessions, and no file to look for any in.
    pub(crate) fn closed(base: &'a str) -> Self {
        Self::load(None, vec![], base)
    }

    fn load(path: Option<PathBuf>, legacy: Vec<PathBuf>, base: &'a str) -> Self {
        let key = base.trim_end_matches('/');
        let legacy = legacy
            .into_iter()
            .filter(|p| Some(p) != path.as_ref())
            .collect();
        let mut sessions = Self {
            path,
            legacy,
            key,
            original: None,
        };
        sessions.original = sessions.source().and_then(|p| {
            if !p.parent()?.symlink_metadata().ok()?.is_dir()
                || !p.symlink_metadata().ok()?.is_file()
            {
                return None;
            }
            entries(p)
                .ok()?
                .rev()
                .find_map(|(url, token)| (url == key).then_some(token))
                .and_then(|token| SessionToken::new(token).ok())
        });
        sessions
    }

    /// The file sessions are read from: the state file, or the first existing older one while it is absent.
    fn source(&self) -> Option<&Path> {
        let path = self.path.as_deref()?;
        match path.symlink_metadata() {
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                Some(self.legacy_source().unwrap_or(path))
            }
            _ => Some(path),
        }
    }

    fn legacy_source(&self) -> Option<&Path> {
        self.legacy
            .iter()
            .map(PathBuf::as_path)
            .find(|p| p.is_file())
    }

    pub(crate) fn bearer(&self) -> Option<String> {
        self.original
            .as_ref()
            .map(|token| token.expose().to_owned())
    }
}

impl Sessions<'_> {
    fn legacy_entries(&self) -> BTreeMap<String, String> {
        self.legacy_source()
            .filter(|p| p.symlink_metadata().is_ok_and(|m| m.is_file()))
            .and_then(|p| entries(p).ok())
            .map(Iterator::collect)
            .unwrap_or_default()
    }
}

/// The state file, and the older config-home files newest first, as the environment `var` locates them.
fn locate(var: impl Fn(&str) -> Option<PathBuf>) -> (Option<PathBuf>, Vec<PathBuf>) {
    let absolute = |name| var(name).filter(|p| p.is_absolute());
    let home = || absolute("HOME");
    // On macOS the state and config homes are one folder, so the file does not move there.
    let (state, config) = if cfg!(target_os = "macos") {
        let support = home().map(|p| p.join("Library/Application Support"));
        (support.clone(), support)
    } else {
        (
            absolute("XDG_STATE_HOME").or_else(|| home().map(|p| p.join(".local/state"))),
            absolute("XDG_CONFIG_HOME").or_else(|| home().map(|p| p.join(".config"))),
        )
    };
    let legacy = config
        .map(|c| vec![c.join(FILE), c.join(LEGACY_FILE)])
        .unwrap_or_default();
    (state.map(|p| p.join(FILE)), legacy)
}

fn entries(path: &Path) -> io::Result<impl DoubleEndedIterator<Item = (String, String)>> {
    let map = match serde_json::from_slice(&fs::read(path)?) {
        Ok(Value::Object(map)) => map,
        _ => Default::default(),
    };
    Ok(map.into_iter().filter_map(|(url, value)| match value {
        Value::String(token) => Some((url.trim_end_matches('/').to_owned(), token)),
        _ => None,
    }))
}

impl SessionWriter for Sessions<'_> {
    type Error = Failure;
    fn update(&self, token: Option<SessionToken>) -> Result<(), Failure> {
        let Some(path) = &self.path else {
            return if token.is_none() {
                Ok(())
            } else {
                Err(Failure::local("cannot locate the configuration directory"))
            };
        };
        let dir = path.parent().expect("session file has a config directory");
        let error = |e: io::Error| Failure::local(format!("{}: {e}", path.display()));
        if token.is_none() && self.original.is_none() && !path.try_exists().map_err(error)? {
            return Ok(());
        }
        DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(dir)
            .map_err(error)?;
        // Don't chmod the target of a redirected session directory.
        if !dir.symlink_metadata().map_err(error)?.is_dir() {
            return Err(Failure::local(format!(
                "{}: expected a session directory",
                dir.display()
            )));
        }
        // Lock the directory, since the sessions inode is replaced on every write.
        let directory = fs::File::open(dir).map_err(error)?;
        directory.lock().map_err(error)?;
        directory
            .set_permissions(Permissions::from_mode(0o700))
            .map_err(error)?;
        let mut sessions: BTreeMap<_, _> = match path.symlink_metadata() {
            Ok(meta) if meta.is_file() => entries(path).map_err(error)?.collect(),
            Ok(_) => {
                return Err(Failure::local(format!(
                    "{}: expected a regular session file",
                    path.display()
                )));
            }
            // The first write carries the older file's sessions over.
            Err(e) if e.kind() == io::ErrorKind::NotFound => self.legacy_entries(),
            Err(e) => return Err(error(e)),
        };
        if let Some(t) = token {
            sessions.insert(self.key.to_owned(), t.expose().to_owned());
        } else {
            let Some(original) = &self.original else {
                return Ok(());
            };
            if !original.still_current(sessions.get(self.key).map(String::as_str)) {
                return Ok(());
            }
            sessions.remove(self.key);
            // An empty state file stays while an older one would otherwise resurface.
            let shadows = self.legacy.iter().any(|p| p.exists());
            if sessions.is_empty() && !shadows {
                return match fs::remove_file(path) {
                    Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
                    other => other.map_err(error),
                };
            }
        }
        // Replace the map only after the entire new session has been written.
        let tmp = dir.join(format!(".sessions-{:032x}", rand::random::<u128>()));
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&tmp)
            .map_err(error)?;
        let result = (|| -> io::Result<()> {
            file.set_permissions(Permissions::from_mode(0o600))?;
            serde_json::to_writer(&mut file, &sessions)?;
            file.sync_all()?;
            fs::rename(&tmp, path)
        })();
        if result.is_err() {
            let _ = fs::remove_file(tmp);
        }
        result.map_err(error)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;

    #[test]
    fn updates_preserve_other_hubs_and_reject_redirected_paths() {
        let root = std::env::temp_dir().join(format!("hub-test-{:032x}", rand::random::<u128>()));
        let dir = root.join("blizzard");
        let path = dir.join("sessions.json");
        let hub = |key| Sessions::load(Some(path.clone()), vec![], key);
        let a = hub("https://a.test");
        let b = hub("https://b.test");
        std::thread::scope(|s| {
            s.spawn(|| {
                a.update(Some(SessionToken::new("first".into()).unwrap()))
                    .unwrap()
            });
            s.spawn(|| {
                b.update(Some(SessionToken::new("second".into()).unwrap()))
                    .unwrap()
            });
        });
        let logout = hub(a.key);
        assert_eq!(logout.bearer().as_deref(), Some("first"));
        a.update(Some(SessionToken::new("replacement".into()).unwrap()))
            .unwrap();
        logout.update(None).unwrap();
        assert_eq!(hub(a.key).bearer().as_deref(), Some("replacement"));
        hub(a.key).update(None).unwrap();
        assert_eq!(hub(b.key).bearer().as_deref(), Some("second"));
        hub(b.key).update(None).unwrap();
        assert!(!path.exists());

        let target = root.join("target");
        fs::write(&target, r#"{"https://a.test":"redirected"}"#).unwrap();
        symlink(&target, &path).unwrap();
        assert!(hub(a.key).bearer().is_none());
        assert!(
            a.update(Some(SessionToken::new("secret".into()).unwrap()))
                .is_err()
        );
        assert!(path.is_symlink());
        fs::remove_file(&path).unwrap();
        fs::remove_dir(&dir).unwrap();
        fs::rename(&target, root.join("sessions.json")).unwrap();
        symlink(&root, &dir).unwrap();
        assert!(hub(a.key).bearer().is_none());
        assert!(
            a.update(Some(SessionToken::new("secret".into()).unwrap()))
                .is_err()
        );
        fs::remove_dir_all(root).unwrap();
    }

    fn root() -> PathBuf {
        std::env::temp_dir().join(format!("hub-test-{:032x}", rand::random::<u128>()))
    }

    // The state file and the two older config-home files, newest first.
    fn layout(root: &Path) -> (PathBuf, Vec<PathBuf>) {
        let config = root.join("config");
        (
            root.join("state").join(FILE),
            vec![config.join(FILE), config.join(LEGACY_FILE)],
        )
    }

    #[test]
    fn an_old_file_is_read_while_the_state_one_is_absent_and_never_written() {
        for which in 0..2 {
            let root = root();
            let (path, legacy) = layout(&root);
            let old_file = &legacy[which];
            fs::create_dir_all(old_file.parent().unwrap()).unwrap();
            let old = r#"{"https://a.test/":"old-a","https://b.test":"old-b"}"#;
            fs::write(old_file, old).unwrap();
            let hub = |key| Sessions::load(Some(path.clone()), legacy.clone(), key);
            assert_eq!(hub("https://a.test").bearer().as_deref(), Some("old-a"));

            // The first write lands in the state file, carrying the other hubs over.
            hub("https://a.test")
                .update(Some(SessionToken::new("new-a".into()).unwrap()))
                .unwrap();
            assert_eq!(fs::read_to_string(old_file).unwrap(), old);
            assert_eq!(
                fs::metadata(&path).unwrap().permissions().mode() & 0o777,
                0o600
            );
            assert_eq!(
                fs::metadata(path.parent().unwrap())
                    .unwrap()
                    .permissions()
                    .mode()
                    & 0o777,
                0o700
            );
            assert_eq!(hub("https://a.test").bearer().as_deref(), Some("new-a"));
            assert_eq!(hub("https://b.test").bearer().as_deref(), Some("old-b"));

            // Once present, the state file is preferred even without the hub.
            hub("https://a.test").update(None).unwrap();
            hub("https://b.test").update(None).unwrap();
            assert!(path.exists());
            assert!(hub("https://a.test").bearer().is_none());
            assert_eq!(fs::read_to_string(old_file).unwrap(), old);
            fs::remove_dir_all(root).unwrap();
        }
    }

    #[test]
    fn the_newer_old_file_wins_over_the_blizzard_one() {
        let root = root();
        let (path, legacy) = layout(&root);
        for (file, token) in legacy.iter().zip(["config", "blizzard"]) {
            fs::create_dir_all(file.parent().unwrap()).unwrap();
            fs::write(file, format!(r#"{{"https://a.test":"{token}"}}"#)).unwrap();
        }
        let hub = Sessions::load(Some(path), legacy, "https://a.test");
        assert_eq!(hub.bearer().as_deref(), Some("config"));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn logging_out_of_an_old_session_writes_the_state_file() {
        for which in 0..2 {
            let root = root();
            let (path, legacy) = layout(&root);
            fs::create_dir_all(legacy[which].parent().unwrap()).unwrap();
            fs::write(&legacy[which], r#"{"https://a.test":"old-a"}"#).unwrap();
            let hub = |key| Sessions::load(Some(path.clone()), legacy.clone(), key);
            hub("https://a.test").update(None).unwrap();
            assert_eq!(fs::read_to_string(&path).unwrap(), "{}");
            assert!(hub("https://a.test").bearer().is_none());
            assert!(legacy[which].exists());
            fs::remove_dir_all(root).unwrap();
        }
    }

    #[test]
    fn the_state_home_is_located_like_the_python_client() {
        let paths = |vars: &[(&str, &str)]| {
            let (path, legacy) = locate(|name| {
                vars.iter()
                    .find(|(k, v)| *k == name && !v.is_empty())
                    .map(|(_, v)| PathBuf::from(v))
            });
            let s = Sessions::load(path, legacy, "https://a.test");
            (s.path, s.legacy)
        };
        if cfg!(target_os = "macos") {
            let (path, legacy) = paths(&[("HOME", "/h")]);
            let support = PathBuf::from("/h/Library/Application Support");
            assert_eq!(path, Some(support.join(FILE)));
            assert_eq!(legacy, vec![support.join(LEGACY_FILE)]);
            return;
        }
        let state = |vars: &[(&str, &str)]| paths(vars).0;
        let fallback = Some(PathBuf::from("/h/.local/state").join(FILE));
        assert_eq!(state(&[("HOME", "/h")]), fallback);
        assert_eq!(state(&[("HOME", "/h"), ("XDG_STATE_HOME", "")]), fallback);
        assert_eq!(
            state(&[("HOME", "/h"), ("XDG_STATE_HOME", "relative/state")]),
            fallback
        );
        assert_eq!(
            state(&[("HOME", "/h"), ("XDG_STATE_HOME", "/s")]),
            Some(PathBuf::from("/s").join(FILE))
        );
        assert_eq!(
            paths(&[("HOME", "/h"), ("XDG_CONFIG_HOME", "/c")]).1,
            vec![
                PathBuf::from("/c").join(FILE),
                PathBuf::from("/c").join(LEGACY_FILE)
            ]
        );
    }
}
