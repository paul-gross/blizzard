use crate::api::models::CliTokenResponse;
use crate::api::ports::Access as Port;
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use fleet_cli_core::{Failure, Input, clock::Clock};
use fleet_cli_domain::session::{InvalidToken, SessionToken, SessionWriter};
use rand::RngCore;
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    io::{self, Read, Write},
    net::TcpListener,
    process::{Command, Stdio},
    thread,
    time::{Duration, Instant},
};
use url::Url;

pub(crate) struct LoginPorts<'a> {
    pub open: &'a dyn Fn(&Url) -> bool,
    pub bind: &'a dyn Fn() -> Result<Box<dyn Callback>, Failure>,
    pub rng: &'a mut dyn RngCore,
    pub clock: &'a dyn Clock,
}

pub(crate) trait Callback {
    fn redirect(&self) -> Result<String, Failure>;
    fn receive(
        self: Box<Self>,
        state: &str,
        clock: &dyn Clock,
        until: Instant,
    ) -> Result<String, Failure>;
}

pub(crate) fn run(
    i: &Input,
    c: &Port,
    session: &impl SessionWriter<Error = Failure>,
    mut ports: LoginPorts<'_>,
) -> Result<String, Failure> {
    let base = c.base_url().trim_end_matches('/');
    match i.command() {
        "login" => {
            let token = login(i, c, base, &mut ports)?;
            session.update(Some(token))?;
            Ok(format!("logged in to {base}"))
        }
        "logout" => {
            let _ = c.request("POST", "/api/auth/logout").send();
            session.update(None)?;
            Ok(format!("logged out of {base}"))
        }
        "rotate-signing-key" => {
            c.request("POST", "/api/auth/rotate-signing-key").send()?;
            Ok("signing key rotated".into())
        }
        _ => Err(Failure::usage("unknown access command")),
    }
}

fn random(rng: &mut dyn RngCore, n: usize) -> String {
    let mut bytes = vec![0; n];
    rng.fill_bytes(&mut bytes);
    URL_SAFE_NO_PAD.encode(bytes)
}

fn login_io(e: io::Error) -> Failure {
    Failure::local(format!("login failed: {e}"))
}

struct Grant {
    code: String,
    verifier: String,
    redirect: String,
}

fn authorize(
    base: &str,
    paste: bool,
    no_browser: bool,
    ports: &mut LoginPorts<'_>,
) -> Result<Grant, Failure> {
    let verifier = random(ports.rng, 48);
    let challenge = URL_SAFE_NO_PAD.encode(Sha256::digest(verifier.as_bytes()));
    let state = random(ports.rng, 18);
    let listener = if paste { None } else { Some((ports.bind)()?) };
    let redirect = match &listener {
        Some(l) => l.redirect()?,
        None => "urn:ietf:wg:oauth:2.0:oob".into(),
    };
    let mut url = Url::parse(&format!("{base}/api/auth/authorize"))
        .map_err(|_| Failure::local("invalid hub URL"))?;
    url.query_pairs_mut()
        .append_pair("client", "cli")
        .append_pair("redirect_uri", &redirect)
        .append_pair("state", &state)
        .append_pair("code_challenge", &challenge)
        .append_pair("code_challenge_method", "S256");
    let code = if let Some(l) = listener {
        if no_browser || !(ports.open)(&url) {
            println!("open this URL to log in: {url}");
            io::stdout().flush().map_err(login_io)?;
        }
        let until = ports.clock.now() + Duration::from_secs(300);
        l.receive(&state, ports.clock, until)?
    } else {
        println!("open this URL to log in, then paste the code it shows: {url}");
        loop {
            print!("Paste the code: ");
            io::stdout().flush().map_err(login_io)?;
            let mut line = String::new();
            if io::stdin().read_line(&mut line).map_err(login_io)? == 0 {
                eprintln!("Aborted!");
                return Err(Failure::exit(1));
            }
            let code = line.trim_end_matches(['\r', '\n']);
            if !code.is_empty() {
                break code.to_owned();
            }
        }
    };
    Ok(Grant {
        code,
        verifier,
        redirect,
    })
}

fn login(
    i: &Input,
    c: &Port,
    base: &str,
    ports: &mut LoginPorts<'_>,
) -> Result<SessionToken, Failure> {
    let Grant {
        code,
        verifier,
        redirect,
    } = authorize(base, i.has("paste"), i.has("no-browser"), ports)?;
    let token = c
        .request("POST", "/api/auth/cli/token")
        .anonymous()
        .timeout(15)
        .json(json!({"code":code,"code_verifier":verifier,"redirect_uri":redirect}))
        .decode::<CliTokenResponse>()
        .map_err(exchange_refused)?
        .value
        .token;
    SessionToken::new(token).map_err(|err| match err {
        InvalidToken::Missing => {
            Failure::local("login failed: the hub's login exchange response carried no token")
        }
        InvalidToken::Malformed => c.unreadable("POST", "/api/auth/cli/token"),
    })
}

/// Only the hub's PKCE-mismatch refusal means the exchange's inputs did not
/// match; any other refusal is shown in the hub's own words.
fn exchange_refused(e: Failure) -> Failure {
    match e {
        Failure::Refusal(p) if p.kind == "cli-token-refused" => Failure::local(
            "login failed: the hub rejected the login exchange — the code, PKCE verifier, or redirect_uri did not match",
        ),
        refusal @ Failure::Refusal(_) => {
            Failure::local(format!("login failed: {}", refusal.message()))
        }
        other => other,
    }
}

pub(crate) fn open_browser(browser: Option<&str>, url: &Url) -> bool {
    let default = if cfg!(target_os = "macos") {
        "open"
    } else {
        "xdg-open"
    };
    let browser = browser.filter(|s| !s.is_empty()).unwrap_or(default);
    let Ok(mut child) = Command::new(browser)
        .arg(url.as_str())
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
    else {
        return false;
    };
    let url = url.clone();
    thread::spawn(move || {
        if !child.wait().is_ok_and(|s| s.success()) {
            println!("open this URL to log in: {url}");
        }
    });
    true
}

pub(crate) fn bind_loopback() -> Result<Box<dyn Callback>, Failure> {
    Ok(Box::new(
        TcpListener::bind(("127.0.0.1", 0)).map_err(login_io)?,
    ))
}

impl Callback for TcpListener {
    fn redirect(&self) -> Result<String, Failure> {
        Ok(format!(
            "http://{}/callback",
            self.local_addr().map_err(login_io)?
        ))
    }

    fn receive(
        self: Box<Self>,
        state: &str,
        clock: &dyn Clock,
        until: Instant,
    ) -> Result<String, Failure> {
        let timeout =
            || Failure::local("login failed: timed out waiting for the browser login to complete");
        self.set_nonblocking(true).map_err(login_io)?;
        let mut stream = loop {
            if clock.now() >= until {
                return Err(timeout());
            }
            match self.accept() {
                Ok((stream, _)) => break stream,
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                    clock.sleep(Duration::from_millis(25))
                }
                Err(e) => return Err(login_io(e)),
            }
        };
        stream.set_nonblocking(false).map_err(login_io)?;
        let mut request = Vec::new();
        let mut buf = [0; 2048];
        while request.len() < 16384 && !request.windows(4).any(|w| w == b"\r\n\r\n") {
            let left = until
                .checked_duration_since(clock.now())
                .ok_or_else(timeout)?;
            stream.set_read_timeout(Some(left)).map_err(login_io)?;
            let n = stream.read(&mut buf).map_err(login_io)?;
            if n == 0 {
                break;
            }
            request.extend_from_slice(&buf[..n]);
        }
        let result = callback_code(&request, state);
        let message = if result.is_ok() {
            "Login complete — you can close this tab and return to the terminal."
        } else {
            "Login failed. Return to the terminal."
        };
        let _ = stream.set_write_timeout(Some(Duration::from_secs(1)));
        let _ = write!(
            stream,
            "HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\nConnection: close\r\n\r\n{message}"
        );
        result
    }
}

fn callback_code(request: &[u8], state: &str) -> Result<String, Failure> {
    let invalid = || Failure::local("login failed: invalid callback");
    if !request.windows(4).any(|w| w == b"\r\n\r\n") {
        return Err(invalid());
    }
    let line = request.split(|b| *b == b'\n').next().ok_or_else(invalid)?;
    let target = std::str::from_utf8(line)
        .ok()
        .and_then(|s| s.strip_prefix("GET "))
        .and_then(|s| s.split_once(' '))
        .ok_or_else(invalid)?
        .0;
    let query = target.strip_prefix("/callback?").ok_or_else(invalid)?;
    let (mut returned_state, mut code, mut error) = (None, None, None);
    for (key, value) in url::form_urlencoded::parse(query.as_bytes()) {
        let field = match key.as_ref() {
            "state" => &mut returned_state,
            "code" => &mut code,
            "error" => &mut error,
            _ => continue,
        };
        if field.replace(value).is_some() {
            return Err(invalid());
        }
    }
    if returned_state.as_deref() != Some(state) {
        return Err(Failure::local("login failed: state mismatch"));
    }
    if let Some(e) = error {
        if e.contains(char::is_control) {
            return Err(invalid());
        }
        return Err(Failure::local(format!("login failed: {e}")));
    }
    code.filter(|s| !s.is_empty())
        .map(|s| s.into_owned())
        .ok_or_else(|| Failure::local("login failed: missing code"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use rand::{SeedableRng, rngs::StdRng};
    use std::{cell::RefCell, collections::BTreeMap, rc::Rc};

    fn exchange_refusal(status: u16, kind: &str, words: &str) -> String {
        let raw = if kind.is_empty() {
            json!({"detail": words})
        } else {
            json!({"type": format!("urn:blizzard:problem:{kind}"), "detail": words})
        };
        exchange_refused(Failure::Refusal(Box::new(fleet_cli_core::Problem {
            raw,
            kind: kind.into(),
            detail: json!(words),
            words: Some(words.into()),
            status,
            operation: "POST /auth/cli/token".into(),
        })))
        .message()
    }

    const MISMATCH: &str = "login failed: the hub rejected the login exchange — the code, PKCE verifier, or redirect_uri did not match";

    #[test]
    fn the_pkce_refusal_keeps_the_mismatch_wording() {
        assert_eq!(
            exchange_refusal(400, "cli-token-refused", "invalid grant"),
            MISMATCH
        );
    }

    #[test]
    fn an_untyped_refusal_is_shown_in_the_hubs_words() {
        for status in [400, 401] {
            assert_eq!(
                exchange_refusal(status, "", "invalid grant"),
                "login failed: invalid grant"
            );
        }
    }

    #[test]
    fn a_null_typed_refusal_is_shown_in_the_hubs_words() {
        let refusal = |status, words: Option<&str>| {
            exchange_refused(Failure::Refusal(Box::new(fleet_cli_core::Problem {
                raw: json!({"type": null, "detail": words}),
                kind: String::new(),
                detail: json!(words),
                words: words.map(Into::into),
                status,
                operation: "POST /auth/cli/token".into(),
            })))
            .message()
        };
        assert_eq!(refusal(400, Some("bad")), "login failed: bad");
        assert_eq!(
            refusal(401, None),
            "login failed: POST /auth/cli/token: HTTP 401"
        );
    }

    #[test]
    fn any_other_typed_refusal_is_shown_in_the_hubs_words() {
        assert_eq!(
            exchange_refusal(404, "not-found", "the identity provider is disabled"),
            "login failed: the identity provider is disabled"
        );
        assert_eq!(
            exchange_refusal(503, "unavailable", "the hub is starting"),
            "login failed: the hub is starting"
        );
        assert_eq!(
            exchange_refusal(400, "validation-failed", "redirect_uri: required"),
            "login failed: redirect_uri: required"
        );
    }

    #[test]
    fn browser_grant_binds_state_pkce_and_deadline() {
        struct Reply(Rc<RefCell<Option<Url>>>);
        impl Callback for Reply {
            fn redirect(&self) -> Result<String, Failure> {
                Ok("http://127.0.0.1:1234/callback".into())
            }
            fn receive(
                self: Box<Self>,
                state: &str,
                clock: &dyn Clock,
                until: Instant,
            ) -> Result<String, Failure> {
                assert_eq!(until - clock.now(), Duration::from_secs(300));
                let opened = self.0.borrow();
                let url = opened.as_ref().unwrap();
                assert!(url.query_pairs().any(|(k, v)| k == "state" && v == state));
                Ok("test-code".into())
            }
        }

        let opened = Rc::new(RefCell::new(None));
        let mut ports = LoginPorts {
            open: &|url| {
                opened.replace(Some(url.clone()));
                true
            },
            bind: &|| Ok(Box::new(Reply(opened.clone()))),
            rng: &mut StdRng::seed_from_u64(42),
            clock: &fleet_cli_core::clock::Frozen::new(),
        };
        let grant = authorize("https://hub.test", false, false, &mut ports).unwrap();
        let opened = opened.borrow();
        let query: BTreeMap<_, _> = opened.as_ref().unwrap().query_pairs().collect();
        assert_eq!(grant.code, "test-code");
        assert_eq!(query["redirect_uri"], grant.redirect);
        assert_eq!(query["code_challenge_method"], "S256");
        assert_eq!(
            query["code_challenge"],
            URL_SAFE_NO_PAD.encode(Sha256::digest(grant.verifier.as_bytes()))
        );
        assert!(!query.contains_key("code_verifier"));
    }

    #[test]
    fn exchange_only_an_unambiguous_callback() {
        let parse = |query: &str| {
            callback_code(
                format!("GET /callback?{query} HTTP/1.1\r\n\r\n").as_bytes(),
                "expected",
            )
        };
        assert_eq!(parse("state=expected&code=a%2Bb").unwrap(), "a+b");
        for query in [
            "state=expected&state=other&code=x",
            "state=expected&code=x&code=y",
            "state=expected&code=x&error=denied",
            "state=expected&code=",
            "code=x",
        ] {
            assert!(parse(query).is_err());
        }
    }
}
