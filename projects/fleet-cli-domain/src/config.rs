//! Client-side document and change-history policies. The Hub owns document
//! validation, including whether a requested version is still supported.
use alloc::vec::Vec;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Format {
    Json,
    Yaml,
    Toml,
}

impl Format {
    pub fn from_extension(extension: &str) -> Option<Self> {
        match extension.to_ascii_lowercase().as_str() {
            "yaml" | "yml" => Some(Self::Yaml),
            "json" => Some(Self::Json),
            "toml" => Some(Self::Toml),
            _ => None,
        }
    }
}

#[derive(Clone, Copy)]
pub enum Scope {
    AdminSettings,
    Configuration,
}

pub enum Submission<Settings> {
    AdminSettings(Settings),
    Original(Format, Vec<u8>),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Export<'a> {
    AdminSettings,
    Configuration { version: &'a str },
}

impl<'a> Export<'a> {
    pub fn configuration(version: Option<&'a str>) -> Self {
        Self::Configuration {
            version: version.unwrap_or("3"),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum History<'a> {
    AdminSettings,
    Configuration {
        kind: Option<&'a str>,
        key: Option<&'a str>,
        project: Option<&'a str>,
    },
}

impl History<'_> {
    pub const TENANT_SETTINGS: Self = Self::Configuration {
        kind: Some("tenant_settings"),
        key: None,
        project: None,
    };
}

/// Results are opaque: callers can retain both the original and typed views.
pub trait ConfigPort {
    type Error;
    type Settings;
    type Applied;
    type Document;
    type Page;

    fn submit(
        &self,
        document: Submission<Self::Settings>,
        dry_run: bool,
    ) -> Result<Self::Applied, Self::Error>;
    fn export(&self, source: Export<'_>) -> Result<Self::Document, Self::Error>;
    fn changes(
        &self,
        history: History<'_>,
        before: Option<i64>,
    ) -> Result<(Self::Page, Option<i64>), Self::Error>;
}

pub fn apply<P: ConfigPort>(
    port: &P,
    scope: Scope,
    format: Format,
    bytes: Vec<u8>,
    dry_run: bool,
    decode_settings: impl FnOnce(Format, &[u8]) -> Result<P::Settings, P::Error>,
) -> Result<P::Applied, P::Error> {
    let document = match scope {
        Scope::AdminSettings => Submission::AdminSettings(decode_settings(format, &bytes)?),
        // Preserve source locations and never reinterpret configuration secrets.
        Scope::Configuration => Submission::Original(format, bytes),
    };
    port.submit(document, dry_run)
}

#[derive(Debug, PartialEq, Eq)]
pub enum HistoryError<E> {
    Fetch(E),
    InvalidCursor,
}

pub fn changes<P: ConfigPort>(
    port: &P,
    history: History<'_>,
    all: bool,
    mut collect: impl FnMut(P::Page),
) -> Result<(), HistoryError<P::Error>> {
    let mut before = None;
    loop {
        let (page, next) = port.changes(history, before).map_err(HistoryError::Fetch)?;
        collect(page);
        let Some(next) = next.filter(|_| all) else {
            return Ok(());
        };
        if before.is_some_and(|previous| next >= previous) {
            return Err(HistoryError::InvalidCursor);
        }
        before = Some(next);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Fake {
        second_cursor: Option<i64>,
    }

    impl ConfigPort for Fake {
        type Error = &'static str;
        type Settings = usize;
        type Applied = (Submission<usize>, bool);
        type Document = ();
        type Page = Option<i64>;

        fn submit(
            &self,
            doc: Submission<usize>,
            dry_run: bool,
        ) -> Result<Self::Applied, Self::Error> {
            Ok((doc, dry_run))
        }

        fn export(&self, _: Export<'_>) -> Result<(), Self::Error> {
            unreachable!()
        }

        fn changes(
            &self,
            history: History<'_>,
            before: Option<i64>,
        ) -> Result<(Self::Page, Option<i64>), Self::Error> {
            assert_eq!(history, History::TENANT_SETTINGS);
            Ok((
                before,
                match before {
                    None => Some(10),
                    Some(10) => self.second_cursor,
                    _ => None,
                },
            ))
        }
    }

    #[test]
    fn configuration_preserves_original_bytes_and_dry_run() {
        let bytes = b"\xef\xbb\xbf# comment\r\n\xff".to_vec();
        let port = Fake {
            second_cursor: None,
        };
        let format = Format::from_extension("YmL").unwrap();
        let result = apply(
            &port,
            Scope::Configuration,
            format,
            bytes.clone(),
            true,
            |_, _| panic!(),
        );
        assert!(
            matches!(result, Ok((Submission::Original(Format::Yaml, sent), true)) if sent == bytes)
        );
    }

    #[test]
    fn admin_requires_successful_conversion_before_submission() {
        let port = Fake {
            second_cursor: None,
        };
        let result = apply(
            &port,
            Scope::AdminSettings,
            Format::Toml,
            vec![],
            false,
            |_, _| Err("invalid"),
        );
        assert!(matches!(result, Err("invalid")));
    }

    #[test]
    fn export_defaults_only_when_version_is_absent() {
        assert_eq!(
            Export::configuration(None),
            Export::Configuration { version: "3" }
        );
        for version in ["1", "2"] {
            assert_eq!(
                Export::configuration(Some(version)),
                Export::Configuration { version }
            );
        }
    }

    #[test]
    fn history_follows_only_strictly_older_pages_on_request() {
        let read = |second_cursor, all| {
            let mut pages = vec![];
            changes(
                &Fake { second_cursor },
                History::TENANT_SETTINGS,
                all,
                |p| pages.push(p),
            )?;
            Ok(pages)
        };
        assert_eq!(read(Some(10), false), Ok(vec![None]));
        assert_eq!(read(Some(4), true), Ok(vec![None, Some(10), Some(4)]));
        for cursor in [10, 12] {
            assert_eq!(read(Some(cursor), true), Err(HistoryError::InvalidCursor));
        }
    }
}
