//! A login can persist only a usable credential. A later logout must not
//! invalidate a session that replaced the one used for its remote request.
use alloc::string::String;
#[derive(Debug, PartialEq, Eq)]
pub enum InvalidToken {
    Missing,
    Malformed,
}

// No Debug or Display: revealing a bearer must be explicit.
pub struct SessionToken(String);

impl SessionToken {
    pub fn new(token: String) -> Result<Self, InvalidToken> {
        if token.trim().is_empty() {
            return Err(InvalidToken::Missing);
        }
        if !token.bytes().all(|b| b.is_ascii_graphic()) {
            return Err(InvalidToken::Malformed);
        }
        Ok(Self(token))
    }

    pub fn expose(&self) -> &str {
        &self.0
    }

    pub fn still_current(&self, stored: Option<&str>) -> bool {
        stored == Some(self.expose())
    }
}

pub trait SessionWriter {
    type Error;
    fn update(&self, token: Option<SessionToken>) -> Result<(), Self::Error>;
}

#[test]
fn invalid_credentials_never_reach_storage() {
    for token in ["", " ", "a b", "x\n", "a\tb", "雪"] {
        assert!(SessionToken::new(token.into()).is_err());
    }
    let token = SessionToken::new("first".into()).unwrap();
    assert!(!token.still_current(Some("replacement")));
    assert!(!token.still_current(None));
}
