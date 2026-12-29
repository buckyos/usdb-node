//! Local-only login. The operator obtains tickets from a private Unix socket.

use anyhow::{Context, Result, ensure};
use nix::unistd::Uid;
use std::{
    collections::HashMap,
    fs,
    os::unix::fs::{DirBuilderExt, FileTypeExt, MetadataExt, PermissionsExt},
    path::Path,
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::{UnixListener, UnixStream},
    time::timeout,
};
use tracing::{info, warn};

const TICKET_TTL: u64 = 120;
const IDLE: u64 = 900;
const MAX_SESSION: u64 = 28_800;
const LIMIT: usize = 32;
const SOCKET: &str = "ticket.sock";

fn secret() -> String {
    hex::encode(rand::random::<[u8; 32]>())
}

struct Session {
    proof: String,
    start: Instant,
    last: Instant,
}

impl Session {
    fn remaining(&self, now: Instant) -> u64 {
        IDLE.saturating_sub(now.duration_since(self.last).as_secs())
            .min(MAX_SESSION.saturating_sub(now.duration_since(self.start).as_secs()))
    }
}

#[derive(Default)]
pub(crate) struct Auth {
    tickets: HashMap<String, Instant>,
    sessions: HashMap<String, Session>,
}

pub(crate) type Shared = Arc<Mutex<Auth>>;

impl Auth {
    fn prune(&mut self, now: Instant) {
        self.tickets
            .retain(|_, start| now.duration_since(*start).as_secs() < TICKET_TTL);
        self.sessions.retain(|_, s| s.remaining(now) > 0);
    }

    fn issue(&mut self, now: Instant) -> Option<String> {
        self.prune(now);
        if self.tickets.len() >= LIMIT {
            return None;
        }
        let ticket = secret();
        self.tickets.insert(ticket.clone(), now);
        Some(ticket)
    }

    pub(crate) fn exchange(
        &mut self,
        ticket: &str,
        old: Option<&str>,
        now: Instant,
    ) -> Option<(String, String)> {
        self.prune(now);
        self.tickets.remove(ticket)?;
        if let Some(previous) = old {
            self.sessions.remove(previous);
        }
        if self.sessions.len() >= LIMIT {
            return None;
        }
        let (cookie, proof) = (secret(), secret());
        self.sessions.insert(
            cookie.clone(),
            Session {
                proof: proof.clone(),
                start: now,
                last: now,
            },
        );
        Some((cookie, proof))
    }

    // Cookies are shared across loopback ports. A second per-tab proof scopes
    // requests to this origin and doubles as a CSRF token on logout.
    pub(crate) fn check(
        &mut self,
        cookie: &str,
        proof: &str,
        now: Instant,
        logout: bool,
    ) -> Option<u64> {
        self.prune(now);
        let session = self.sessions.get_mut(cookie)?;
        if session.proof != proof {
            return None;
        }
        if logout {
            self.sessions.remove(cookie);
            return Some(0);
        }
        session.last = now;
        Some(session.remaining(now))
    }
}

fn check_directory(dir: &Path) -> Result<()> {
    let meta = fs::symlink_metadata(dir)?;
    ensure!(
        meta.is_dir() && meta.uid() == Uid::effective().as_raw() && meta.mode() & 0o077 == 0,
        "State directory must be private (0700) and owned by the service user"
    );
    Ok(())
}

pub(crate) fn listen(dir: &Path) -> Result<(UnixListener, fs::File)> {
    fs::DirBuilder::new()
        .mode(0o700)
        .recursive(true)
        .create(dir)?;
    check_directory(dir)?;
    let lock = fs::File::open(dir)?;
    lock.try_lock()
        .context("Another server owns the state directory")?;
    let path = dir.join(SOCKET);
    if let Ok(meta) = fs::symlink_metadata(&path) {
        ensure!(
            meta.file_type().is_socket(),
            "Refusing to replace non-socket file"
        );
        fs::remove_file(&path)?;
    }
    let listener = UnixListener::bind(&path)?;
    fs::set_permissions(&path, fs::Permissions::from_mode(0o600))?;
    Ok((listener, lock))
}

pub(crate) async fn issue_loop(listener: UnixListener, auth: Shared) -> Result<()> {
    loop {
        let (mut stream, _) = listener.accept().await?;
        if stream.peer_cred()?.uid() != Uid::effective().as_raw() {
            warn!("Rejected ticket request from another OS user");
            continue;
        }
        let token = auth.lock().expect("auth lock").issue(Instant::now());
        if let Some(value) = token {
            if matches!(
                timeout(Duration::from_secs(2), stream.write_all(value.as_bytes())).await,
                Ok(Ok(()))
            ) {
                info!("Issued one-time login ticket");
            }
        } else {
            warn!("Too many unredeemed tickets");
        }
    }
}

pub(crate) async fn ticket(dir: &Path) -> Result<()> {
    check_directory(dir)?;
    let stream = UnixStream::connect(dir.join(SOCKET))
        .await
        .context("Cannot reach local ticket service")?;
    ensure!(
        stream.peer_cred()?.uid() == Uid::effective().as_raw(),
        "Unexpected ticket service owner"
    );
    let mut token = String::new();
    timeout(
        Duration::from_secs(3),
        stream.take(65).read_to_string(&mut token),
    )
    .await??;
    ensure!(
        token.len() == 64 && token.bytes().all(|x| x.is_ascii_hexdigit()),
        "Cannot issue ticket, retry later"
    );
    println!("{token}");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn single_use_and_expiry() {
        let now = Instant::now();
        let mut auth = Auth::default();
        let ticket = auth.issue(now).unwrap();
        let (cookie, proof) = auth.exchange(&ticket, None, now).unwrap();
        assert!(auth.exchange(&ticket, None, now).is_none());
        assert!(auth.check(&cookie, "", now, true).is_none());
        assert_eq!(auth.check(&cookie, &proof, now, false), Some(IDLE));
        let expired = auth.issue(now).unwrap();
        assert!(
            auth.exchange(&expired, None, now + Duration::from_secs(TICKET_TTL))
                .is_none()
        );
        assert!(
            auth.check(&cookie, &proof, now + Duration::from_secs(IDLE), false)
                .is_none()
        );
    }
    #[test]
    fn absolute_lifetime_even_for_active_users() {
        let mut auth = Auth::default();
        let now = Instant::now();
        let ticket = auth.issue(now).unwrap();
        let (cookie, proof) = auth.exchange(&ticket, None, now).unwrap();
        for t in (0..MAX_SESSION).step_by(600) {
            assert!(
                auth.check(&cookie, &proof, now + Duration::from_secs(t), false)
                    .is_some()
            );
        }
        assert!(
            auth.check(
                &cookie,
                &proof,
                now + Duration::from_secs(MAX_SESSION),
                false
            )
            .is_none()
        );
    }
}
