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

pub(crate) struct Sessions<'a> {
    path: Option<PathBuf>,
    // Keep the configured spelling, before the HTTP client normalizes the URL.
    key: &'a str,
    // Logout must only remove the session used for its remote request.
    original: Option<SessionToken>,
}

impl<'a> Sessions<'a> {
    pub(crate) fn new(i: &Input, base: &'a str) -> Self {
        let absolute = |name| {
            i.os_var(name)
                .map(PathBuf::from)
                .filter(|p| p.is_absolute())
        };
        let home = || absolute("HOME");
        let config = if cfg!(target_os = "macos") {
            home().map(|p| p.join("Library/Application Support"))
        } else {
            absolute("XDG_CONFIG_HOME").or_else(|| home().map(|p| p.join(".config")))
        };
        Self::load(config.map(|p| p.join("blizzard/sessions.json")), base)
    }

    fn load(path: Option<PathBuf>, base: &'a str) -> Self {
        let key = base.trim_end_matches('/');
        let original = path.as_deref().and_then(|p| {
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
        Self {
            path,
            key,
            original,
        }
    }

    pub(crate) fn bearer(&self) -> Option<String> {
        self.original
            .as_ref()
            .map(|token| token.expose().to_owned())
    }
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
        if token.is_none() && !path.try_exists().map_err(error)? {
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
            Err(e) if e.kind() == io::ErrorKind::NotFound => BTreeMap::new(),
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
            if sessions.is_empty() {
                return fs::remove_file(path).map_err(error);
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
        let hub = |key| Sessions::load(Some(path.clone()), key);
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
}
