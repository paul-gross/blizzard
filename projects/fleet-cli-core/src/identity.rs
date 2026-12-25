//! The names a leased worker's identity travels under, in both spellings. The runner writes each under its Winter
//! name and its deprecated Blizzard name, removed in 0.9; a client reads either and refuses a pair that disagrees,
//! naming the variables and never a value.
use super::{Failure, Input};

#[derive(Clone, Copy)]
pub struct IdentityName {
    pub current: &'static str,
    pub deprecated: &'static str,
}

const fn name(current: &'static str, deprecated: &'static str) -> IdentityName {
    IdentityName {
        current,
        deprecated,
    }
}

pub const WORKER_URL: IdentityName = name("WR_WORKER_URL", "BLIZZARD_RUNNER_URL");
pub const LEASE_ID: IdentityName = name("WR_LEASE_ID", "BLIZZARD_LEASE_ID");
pub const LEASE_TOKEN: IdentityName = name("WR_LEASE_TOKEN", "BLIZZARD_LEASE_TOKEN");
pub const SESSION_ID: IdentityName = name("WR_SESSION_ID", "BLIZZARD_SESSION_ID");
pub const CHUNK_ID: IdentityName = name("WR_CHUNK_ID", "BLIZZARD_CHUNK_ID");
pub const ENV_IDS: IdentityName = name("WR_ENV_IDS", "BLIZZARD_ENV_IDS");
pub const ENV_WORKDIRS: IdentityName = name("WR_ENV_WORKDIRS", "BLIZZARD_ENV_WORKDIRS");
pub const TMPDIR: IdentityName = name("WR_TMPDIR", "BLIZZARD_TMPDIR");
pub const ELICITATION: IdentityName = name("WR_ELICITATION", "BLIZZARD_ELICITATION");
pub const ASK_CMD: IdentityName = name("WR_ASK_CMD", "BLIZZARD_RUNNER_ASK_CMD");
pub const TRACEPARENT: IdentityName = name("WR_TRACEPARENT", "BLIZZARD_TRACEPARENT");

pub const IDENTITY_NAMES: [IdentityName; 11] = [
    WORKER_URL,
    LEASE_ID,
    LEASE_TOKEN,
    SESSION_ID,
    CHUNK_ID,
    ENV_IDS,
    ENV_WORKDIRS,
    TMPDIR,
    ELICITATION,
    ASK_CMD,
    TRACEPARENT,
];

/// The header a worker presents its lease token in; servers still accept `X-Blizzard-Lease-Token`.
pub const LEASE_TOKEN_HEADER: &str = "X-Winter-Lease-Token";

impl Input {
    /// `name`'s value from whichever spelling is set and non-empty; both set and different is refused.
    pub fn identity(&self, name: IdentityName) -> Result<Option<&str>, Failure> {
        let set = |var: &str| self.var(var).filter(|value| !value.is_empty());
        match (set(name.current), set(name.deprecated)) {
            (Some(current), Some(deprecated)) if current != deprecated => {
                Err(Failure::local(format!(
                    "{} and {} are both set and differ\u{1e}set only {}\u{1f}",
                    name.current, name.deprecated, name.current
                )))
            }
            (Some(value), _) | (None, Some(value)) => Ok(Some(value)),
            (None, None) => Ok(None),
        }
    }

    /// `name`'s value, `None` when unset or when its spellings disagree — for readers the call itself refuses.
    pub fn identity_var(&self, name: IdentityName) -> Option<&str> {
        self.identity(name).ok().flatten()
    }

    /// Refuse the first identity name whose two spellings disagree.
    pub fn check_identity(&self) -> Result<(), Failure> {
        IDENTITY_NAMES
            .iter()
            .try_for_each(|name| self.identity(*name).map(|_| ()))
    }
}
