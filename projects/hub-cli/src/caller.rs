//! Whose credential a command may use: the person's own sign-in on an ordinary machine, or, in a session the fleet
//! launched, only the token that session was given.
use fleet_cli_core::{Failure, Input, setting_names};
use fleet_cli_domain::session::SessionToken;

pub(crate) enum Caller<'a> {
    Person,
    /// A fleet session, with the credential it was given, if any.
    Fleet(Option<Given<'a>>),
}

/// A fleet session's token, and the only hub and tenant it may be sent for.
pub(crate) struct Given<'a> {
    token: SessionToken,
    pub hub: &'a str,
    pub tenant: Option<&'a str>,
}

impl<'a> Caller<'a> {
    pub(crate) fn of(i: &'a Input) -> Result<Self, Failure> {
        if !i.sentinel() && i.os_var("WR_FLEET").is_none() {
            return Ok(Self::Person);
        }
        if matches!(i.command(), "login" | "logout") {
            return Err(Failure::local(
                "a fleet session cannot sign in or out of a hub",
            ));
        }
        let Some(token) = i.os_var("WH_TOKEN") else {
            return Ok(Self::Fleet(None));
        };
        let token = token
            .to_str()
            .and_then(|t| SessionToken::new(t.to_owned()).ok())
            .ok_or_else(|| Failure::local("WH_TOKEN does not hold a usable token"))?;
        let named = |option| i.arg(option).filter(|s| !s.is_empty());
        let hub = i
            .var(setting_names::HUB_URL.name)
            .map(|url| url.trim_end_matches('/'));
        let tenant = i.var(setting_names::HUB_TENANT.name);
        if named("hub-url").is_some_and(|url| Some(url.trim_end_matches('/')) != hub) {
            return Err(only("--hub-url", setting_names::HUB_URL.name));
        }
        if named("tenant").is_some_and(|id| Some(id) != tenant) {
            return Err(only("--tenant", setting_names::HUB_TENANT.name));
        }
        let hub =
            hub.ok_or_else(|| Failure::local("WH_TOKEN is set without WH_URL, the hub it is for"))?;
        Ok(Self::Fleet(Some(Given { token, hub, tenant })))
    }
}

impl Given<'_> {
    pub(crate) fn bearer(&self) -> String {
        self.token.expose().to_owned()
    }
}

fn only(option: &str, variable: &str) -> Failure {
    Failure::usage(format!(
        "'{option}' names something other than {variable}, the only one this session's token is for"
    ))
}
