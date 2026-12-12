//! Issuing a replacement bearer invalidates the old one immediately.
use crate::{HostId, RunnerId};
use alloc::{string::String, vec::Vec};

pub enum Request<'a> {
    AddRunner {
        name: Option<&'a str>,
        projects: Vec<&'a str>,
        host: Option<&'a str>,
    },
    AddHost {
        name: Option<&'a str>,
        adopt: Vec<&'a str>,
    },
    EnrollRunner(RunnerId),
    EnrollHost(HostId),
}

#[derive(Debug, PartialEq, Eq)]
pub enum Error<E> {
    Registry(E),
    WrongRegistration,
    WrongIdentity,
    EmptyToken,
}

pub trait Registry {
    type Error;
    type Receipt;
    fn registration(&mut self, runner: &RunnerId) -> Result<String, Self::Error>;
    fn issue(&mut self, request: &Request<'_>) -> Result<(Grant, Self::Receipt), Self::Error>;
}

// Neither unchecked nor accepted secrets implement Debug, Display or Clone.
pub struct Grant {
    identity: String,
    token: String,
}

impl Grant {
    pub fn new(identity: String, token: String) -> Self {
        Self { identity, token }
    }

    fn validate<E>(self, request: &Request<'_>) -> Result<Credential, Error<E>> {
        let matches = match request {
            Request::EnrollRunner(id) => id.as_str() == self.identity,
            Request::EnrollHost(id) => id.as_str() == self.identity,
            Request::AddRunner { .. } | Request::AddHost { .. } => !self.identity.is_empty(),
        };
        if !matches {
            return Err(Error::WrongIdentity);
        }
        if self.token.is_empty() {
            return Err(Error::EmptyToken);
        }
        Ok(Credential(self))
    }
}

pub struct Credential(Grant);

impl Credential {
    pub fn identity(&self) -> &str {
        &self.0.identity
    }

    pub fn expose_token(&self) -> &str {
        &self.0.token
    }
}

pub fn issue<R: Registry>(
    registry: &mut R,
    request: Request<'_>,
) -> Result<(Credential, R::Receipt), Error<R::Error>> {
    if let Request::EnrollRunner(id) = &request {
        let registered = registry.registration(id).map_err(Error::Registry)?;
        if registered != id.as_str() {
            return Err(Error::WrongRegistration);
        }
    }
    let (grant, receipt) = registry.issue(&request).map_err(Error::Registry)?;
    Ok((grant.validate(&request)?, receipt))
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Fake {
        registration: Result<&'static str, &'static str>,
        issued: &'static str,
        token: &'static str,
        calls: Vec<&'static str>,
    }

    impl Registry for Fake {
        type Error = &'static str;
        type Receipt = ();

        fn registration(&mut self, _: &RunnerId) -> Result<String, Self::Error> {
            self.calls.push("read");
            self.registration.map(String::from)
        }

        fn issue(&mut self, _: &Request<'_>) -> Result<(Grant, Self::Receipt), Self::Error> {
            self.calls.push("issue");
            Ok((Grant::new(self.issued.into(), self.token.into()), ()))
        }
    }

    fn registry() -> Fake {
        Fake {
            registration: Ok("r"),
            issued: "r",
            token: "secret",
            calls: vec![],
        }
    }

    fn runner() -> Request<'static> {
        Request::EnrollRunner(RunnerId::new("r").unwrap())
    }

    #[test]
    fn refusal_or_wrong_registration_prevents_rotation() {
        for (registration, expected) in [
            (Err("refused"), Error::Registry("refused")),
            (Ok("other"), Error::WrongRegistration),
        ] {
            let mut fake = Fake {
                registration,
                ..registry()
            };
            assert_eq!(issue(&mut fake, runner()).err(), Some(expected));
            assert_eq!(fake.calls, ["read"]);
        }
    }

    #[test]
    fn host_rotates_without_a_read() {
        let mut fake = Fake {
            issued: "h",
            ..registry()
        };
        let (grant, ()) = issue(&mut fake, Request::EnrollHost(HostId::new("h").unwrap())).unwrap();
        assert_eq!(fake.calls, ["issue"]);
        assert_eq!(grant.identity(), "h");
        assert!(grant.expose_token() == "secret");
    }

    #[test]
    fn successful_preflight_does_not_authorize_a_bad_grant() {
        for (issued, token, expected) in [
            ("other", "secret", Error::WrongIdentity),
            ("r", "", Error::EmptyToken),
        ] {
            let mut fake = Fake {
                issued,
                token,
                ..registry()
            };
            assert_eq!(issue(&mut fake, runner()).err(), Some(expected));
            assert_eq!(fake.calls, ["read", "issue"]);
        }
    }

    #[test]
    fn new_registration_requires_an_assigned_identity() {
        let mut fake = Fake {
            issued: "",
            ..registry()
        };
        let request = Request::AddHost {
            name: Some("host"),
            adopt: vec![],
        };
        assert_eq!(issue(&mut fake, request).err(), Some(Error::WrongIdentity));
        assert_eq!(fake.calls, ["issue"]);
    }
}
