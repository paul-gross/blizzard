//! Blocking HTTP adapter shared by TCP and local Unix-socket clients.
use crate::{
    Failure,
    transport::{Body, Outgoing, Reply, Transport, Unreachable},
};
use reqwest::{Url, blocking, redirect, retry};
use std::{path::Path, time::Duration};

pub(crate) fn builder(timeout: Duration) -> blocking::ClientBuilder {
    blocking::Client::builder()
        .timeout(timeout)
        .no_proxy()
        .redirect(redirect::Policy::none())
        .retry(retry::never())
}
pub(crate) struct Http {
    client: blocking::Client,
    base: Url,
}
impl Http {
    pub(crate) fn connect(
        base: Url,
        socket: Option<&Path>,
        timeout: Duration,
    ) -> Result<Self, Failure> {
        let mut http = builder(timeout);
        if let Some(path) = socket {
            http = http.unix_socket(path.to_owned());
        }
        let client = http
            .build()
            .map_err(|_| Failure::local("cannot initialize HTTP"))?;
        Ok(Self { client, base })
    }
    fn execute(&self, request: Outgoing) -> Result<blocking::Response, reqwest::Error> {
        let mut url = self.base.clone();
        url.set_path(&format!(
            "{}{}",
            url.path().trim_end_matches('/'),
            request.path
        ));
        if !request.query.is_empty() {
            url.query_pairs_mut().extend_pairs(&request.query);
            // Match Python's quote_plus safe set, preserving duplicate keys and order.
            let encoded = url
                .query()
                .unwrap_or_default()
                .replace("%7E", "~")
                .replace('*', "%2A");
            url.set_query(Some(&encoded));
        }
        let mut req = self
            .client
            .request(request.method.parse().expect("bound HTTP method"), url)
            .timeout(request.timeout);
        for (key, value) in request.headers {
            req = req.header(key, value);
        }
        match request.body {
            Some(Body::Json(value)) => req.json(&value),
            Some(Body::Document(bytes)) => req.body(bytes),
            None => req,
        }
        .send()
    }
}
impl Transport for Http {
    fn send(&self, request: Outgoing) -> Result<Reply, Unreachable> {
        let response = self.execute(request).map_err(|_| Unreachable)?;
        Ok(Reply {
            status: response.status().as_u16(),
            media: response
                .headers()
                .get("content-type")
                .and_then(|h| h.to_str().ok())
                .map(str::to_owned),
            body: Box::new(response),
        })
    }
}

impl crate::Client {
    pub fn new(
        contract: &'static crate::Contract,
        command: &str,
        base: &str,
        authority: crate::Authority,
        parent: Option<String>,
    ) -> Result<Self, Failure> {
        let mut url = Url::parse(base).map_err(|_| Failure::local("invalid daemon URL"))?;
        if !matches!(url.scheme(), "http" | "https") {
            return Err(Failure::local("invalid daemon URL"));
        }
        url.set_query(None);
        url.set_fragment(None);
        let _ = url.set_username("");
        let _ = url.set_password(None);
        let http = Http::connect(url.clone(), authority.socket(), authority.timeout())?;
        Ok(Self::with_transport(
            contract, command, url, authority, parent, http,
        ))
    }
}
