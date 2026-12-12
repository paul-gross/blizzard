use crate::api;
use fleet_cli_core::transport::{Outgoing, Reply, Transport, Unreachable};
use fleet_cli_core::{Authority, Client};
use serde_json::json;
use std::sync::mpsc;

struct Capture(mpsc::Sender<Outgoing>);

impl Transport for Capture {
    fn send(&self, request: Outgoing) -> Result<Reply, Unreachable> {
        self.0.send(request).unwrap();
        Err(Unreachable)
    }
}

#[test]
fn login_and_diagnostics_have_distinct_authority_and_bindings() {
    let (tx, rx) = mpsc::channel();
    let client = Client::with_transport(
        api::contract(),
        "login",
        "https://hub.invalid".parse().unwrap(),
        Authority::Hub {
            tenant: Some("selected".into()),
            bearer: Some("session".into()),
        },
        None,
        Capture(tx),
    );
    let login: api::ports::Access = client.port().unwrap();
    let exchange = || login.request("POST", "/api/auth/cli/token").anonymous();
    assert!(exchange().json(json!({})).send().is_err());
    assert!(login.request("GET", "/api/me").send().is_err());
    assert!(rx.try_recv().is_err());

    let _ = exchange()
        .json(json!({"code":"c","code_verifier":"v","redirect_uri":"r"}))
        .send();
    let request = rx.try_recv().unwrap();
    assert_eq!(request.header("Authorization"), None);
    assert_eq!(request.header("X-Blizzard-Tenant"), Some("selected"));

    let _ = api::me(&client.diagnostic_port());
    let request = rx.try_recv().unwrap();
    assert_eq!(request.header("Authorization"), Some("Bearer session"));
    assert_eq!(request.header("X-Blizzard-Tenant"), None);
    assert_eq!(client.tenant(), Some("selected"));
}
