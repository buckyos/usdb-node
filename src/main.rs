mod auth;
mod snapshot;
mod web;

use anyhow::Result;
use clap::{Parser, Subcommand};
use std::path::PathBuf;
use tracing::error;

#[derive(Parser)]
#[command(version, about = "USDBNode private, local read-only console")]
struct Options {
    #[arg(long, global = true, default_value = ".usdbnode")]
    state_dir: PathBuf,
    #[command(subcommand)]
    action: Action,
}

#[derive(Subcommand)]
enum Action {
    /// Serve the local UI and authorized read API. Never executes node commands.
    Serve {
        #[arg(long, default_value = "observations/current.json")]
        snapshot: PathBuf,
        #[arg(long, default_value = "web/dist")]
        web_dir: PathBuf,
        #[arg(long, default_value_t=28041, value_parser=clap::value_parser!(u16).range(1..))]
        port: u16,
        /// Browser-side port if SSH forwarding uses a different port.
        #[arg(long, value_parser=clap::value_parser!(u16).range(1..))]
        browser_port: Option<u16>,
        /// Permit displaying mining status if the collector provides it.
        #[arg(long)]
        mining: bool,
    },
    /// Issue one single-use ticket via the service user's private Unix socket.
    Ticket,
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_writer(std::io::stderr)
        .init();
    let opts = Options::parse();
    let result = match opts.action {
        Action::Serve {
            snapshot,
            web_dir,
            port,
            browser_port,
            mining,
        } => {
            web::serve(
                opts.state_dir,
                snapshot,
                web_dir,
                port,
                browser_port.unwrap_or(port),
                mining,
            )
            .await
        }
        Action::Ticket => auth::ticket(&opts.state_dir).await,
    };
    if let Err(ref e) = result {
        error!(error=%e, "USDBNode exited");
    }
    result
}
