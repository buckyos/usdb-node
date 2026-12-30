//! A bounded loopback API. The browser has no path to the node CLI or raw reports.

use crate::{auth, snapshot::Source};
use anyhow::{Context, Result};
use axum::{
    Json, Router,
    body::Bytes,
    extract::{DefaultBodyLimit, Request, State},
    http::{HeaderMap, HeaderValue, Method, StatusCode as Code, header},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use serde::Deserialize;
use serde_json::json;
use std::{collections::HashMap, net::Ipv4Addr, path::PathBuf, sync::Arc, time::Instant};
use tokio::{
    net::TcpListener,
    signal::unix::{SignalKind, signal},
};
use tracing::{info, warn};

type Assets = HashMap<String, (&'static str, Bytes)>;
struct App {
    host: String,
    origin: String,
    auth: auth::Shared,
    source: Arc<Source>,
    assets: Assets,
    mining: bool,
}
type Shared = Arc<App>;

fn failure(status: Code, code: &'static str, retryable: bool) -> Response {
    let request_id = hex::encode(rand::random::<[u8; 12]>());
    warn!(code, request_id, "Request rejected");
    (
        status,
        Json(json!({"code":code,"request_id":request_id,"retryable":retryable})),
    )
        .into_response()
}

fn unique<'a>(headers: &'a HeaderMap, key: &str) -> Option<&'a str> {
    let mut all = headers.get_all(key).iter();
    let val = all.next()?.to_str().ok()?;
    all.next().is_none().then_some(val)
}

fn session(headers: &HeaderMap) -> Option<&str> {
    let mut values = unique(headers, "cookie")?
        .split(';')
        .filter_map(|s| s.trim().strip_prefix("usdbnode="));
    let cookie = values.next()?;
    (cookie.len() == 64 && values.next().is_none()).then_some(cookie)
}

fn authenticated(app: &App, headers: &HeaderMap, logout: bool) -> Option<u64> {
    let cookie = session(headers)?;
    let proof = unique(headers, "x-usdbnode-proof")?;
    app.auth
        .lock()
        .expect("auth lock")
        .check(cookie, proof, Instant::now(), logout)
}

async fn guard(State(app): State<Shared>, req: Request, next: Next) -> Response {
    let headers = req.headers();
    let write = req.method() != Method::GET && req.method() != Method::HEAD;
    let origin_ok = if write || headers.contains_key(header::ORIGIN) {
        unique(headers, "origin") == Some(app.origin.as_str())
    } else {
        true
    };
    let host_ok = unique(headers, "host") == Some(app.host.as_str())
        && req.uri().authority().is_none_or(|a| a.as_str() == app.host);
    let mut response = if !host_ok || !origin_ok || req.uri().query().is_some() {
        failure(Code::FORBIDDEN, "INVALID_ORIGIN", false)
    } else if req.uri().path().starts_with("/api/")
        && req.uri().path() != "/api/v1/login"
        && authenticated(&app, headers, false).is_none()
    {
        failure(Code::UNAUTHORIZED, "LOGIN_REQUIRED", false)
    } else {
        next.run(req).await
    };
    let h = response.headers_mut();
    h.insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    h.insert(header::CONTENT_SECURITY_POLICY,HeaderValue::from_static(
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"));
    h.insert(
        header::X_CONTENT_TYPE_OPTIONS,
        HeaderValue::from_static("nosniff"),
    );
    h.insert(
        header::REFERRER_POLICY,
        HeaderValue::from_static("no-referrer"),
    );
    response
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Login {
    ticket: String,
}

async fn login(State(app): State<Shared>, headers: HeaderMap, body: Bytes) -> Response {
    if unique(&headers, "content-type") != Some("application/json") {
        return failure(Code::UNSUPPORTED_MEDIA_TYPE, "JSON_REQUIRED", false);
    }
    let Ok(input) = serde_json::from_slice::<Login>(&body) else {
        return failure(Code::BAD_REQUEST, "INVALID_LOGIN", false);
    };
    let Some((cookie, proof)) = app.auth.lock().expect("auth lock").exchange(
        &input.ticket,
        session(&headers),
        Instant::now(),
    ) else {
        return failure(Code::UNAUTHORIZED, "INVALID_TICKET", false);
    };
    info!("Local operator signed in");
    (
        [(
            header::SET_COOKIE,
            format!("usdbnode={cookie}; HttpOnly; SameSite=Strict; Path=/api/v1; Max-Age=28800"),
        )],
        Json(json!({"proof":proof})),
    )
        .into_response()
}

async fn logout(State(app): State<Shared>, headers: HeaderMap) -> Response {
    authenticated(&app, &headers, true);
    info!("Local operator signed out");
    (
        [(
            header::SET_COOKIE,
            "usdbnode=; HttpOnly; SameSite=Strict; Path=/api/v1; Max-Age=0",
        )],
        Code::NO_CONTENT,
    )
        .into_response()
}

async fn whoami(State(app): State<Shared>, headers: HeaderMap) -> Response {
    match authenticated(&app, &headers, false) {
        Some(seconds) => Json(
            json!({"mode":"local","subject":"operator","expires_in":seconds,
            "capabilities":{"node.read":true,"mining.read":app.mining}}),
        )
        .into_response(),
        None => failure(Code::UNAUTHORIZED, "LOGIN_REQUIRED", false),
    }
}

async fn snapshot(State(app): State<Shared>, headers: HeaderMap) -> Response {
    use crate::snapshot::{V1, V2};
    let source = app.source.clone();
    match tokio::task::spawn_blocking(move || source.read()).await {
        Ok(Ok(mut value)) => {
            if value["schema_version"] == V2
                && unique(&headers, "x-usdbnode-accept-snapshot") != Some(V2)
            {
                // Old clients require the original closed schema, including on a failed probe.
                if let Some(fields) = value.as_object_mut() {
                    fields.remove("diagnostic");
                }
                value["schema_version"] = json!(V1);
            }
            Json(value).into_response()
        }
        Ok(Err(e)) => {
            let (status, code, retry) = e.response();
            failure(status, code, retry)
        }
        Err(_) => failure(Code::SERVICE_UNAVAILABLE, "OBSERVATION_UNAVAILABLE", true),
    }
}

async fn asset(State(app): State<Shared>, request: Request) -> Response {
    match app.assets.get(request.uri().path()) {
        Some((mime, bytes)) => ([(header::CONTENT_TYPE, *mime)], bytes.clone()).into_response(),
        None => Code::NOT_FOUND.into_response(),
    }
}

fn routes(app: Shared) -> Router {
    Router::new()
        .route("/", get(asset))
        .route("/console.js", get(asset))
        .route("/index.css", get(asset))
        .route("/usdb.png", get(asset))
        .route("/node.svg", get(asset))
        .route("/api/v1/login", post(login))
        .route("/api/v1/logout", post(logout))
        .route("/api/v1/session", get(whoami))
        .route(
            "/api/v1/connections",
            get(|| async {
                Json(json!({"connections":[{"id":"local","alias":"Local","mode":"local"}]}))
            }),
        )
        .route("/api/v1/connections/local/snapshot", get(snapshot))
        .fallback(|| async { Code::NOT_FOUND })
        .layer(DefaultBodyLimit::max(1024))
        .layer(middleware::from_fn_with_state(app.clone(), guard))
        .with_state(app)
}

pub(crate) async fn serve(
    dir: PathBuf,
    path: PathBuf,
    web_dir: PathBuf,
    port: u16,
    browser_port: u16,
    mining: bool,
) -> Result<()> {
    let host = if browser_port == 80 {
        String::from("127.0.0.1")
    } else {
        format!("127.0.0.1:{browser_port}")
    };
    let origin = format!("http://{host}");
    let mut assets = HashMap::new();
    for (file, mime) in [
        ("index.html", "text/html; charset=utf-8"),
        ("console.js", "text/javascript; charset=utf-8"),
        ("index.css", "text/css; charset=utf-8"),
        ("usdb.png", "image/png"),
        ("node.svg", "image/svg+xml"),
    ] {
        let bytes = std::fs::read(web_dir.join(file))
            .with_context(|| format!("Missing UI asset {file}, run npm run build in web/"))?;
        let route = if file == "index.html" {
            String::from("/")
        } else {
            format!("/{file}")
        };
        assets.insert(route, (mime, Bytes::from(bytes)));
    }
    let source = Arc::new(Source::new(path, mining)?);
    let auth = auth::Shared::default();
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, port)).await?;
    let (socket, _lock) = auth::listen(&dir)?;
    let app = Arc::new(App {
        host,
        origin: origin.clone(),
        auth: auth.clone(),
        source,
        assets,
        mining,
    });
    let mut stop = signal(SignalKind::terminate())?;
    info!(port, origin, mining, "Local read-only console listening");
    tokio::select! {
        result=axum::serve(listener,routes(app)).into_future()=>result?,
        result=auth::issue_loop(socket,auth)=>result?,
        _=stop.recv()=>{},
        _=tokio::signal::ctrl_c()=>{},
    }
    std::fs::remove_file(dir.join("ticket.sock"))?;
    Ok(())
}
