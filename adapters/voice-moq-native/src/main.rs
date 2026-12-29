//! Drives one endpoint of a Voice AI call through moq's shipped audio, player, and QUIC crates.
//!
//! The caller speaks its prompt in real time and plays the reply through `moq_watch::Player`.
//! The agent hears the prompt through `moq_audio::decode::Consumer` and publishes its reply
//! faster than real time. Everything between the WAVs is moq's own behavior at its defaults,
//! apart from the scenario's `max_latency` and the player's `lookahead`.

mod agent;
mod caller;
mod media;
mod relay;

use std::net::{IpAddr, SocketAddr};
use std::path::{Path, PathBuf};

use anyhow::Context;
use clap::{Parser, ValueEnum};
use serde::Serialize;
use serde_json::{Value, json};

/// From this epoch on, moq has to survive an address change by itself, and a call that it does not
/// carry over is graded as an outage.
const OUTAGE_EPOCH: u32 = 4;

/// How the caller's turn ends. Whichever endpoint settles it first decides.
#[derive(Clone, Copy, PartialEq)]
enum Outcome {
    /// The agent heard it all and answers.
    Reply,
    /// The caller gave up on reaching the agent.
    Abort,
}

impl Outcome {
    fn name(self) -> &'static str {
        match self {
            Self::Reply => "reply",
            Self::Abort => "abort",
        }
    }
}

#[derive(Clone, Copy, PartialEq, ValueEnum)]
enum Role {
    Agent,
    Caller,
}

#[derive(Clone, Copy, PartialEq, ValueEnum)]
enum Adapter {
    MoqNativeDirect,
    MoqNativeRelay,
}

impl Adapter {
    fn name(self) -> &'static str {
        match self {
            Self::MoqNativeDirect => "moq-native-direct",
            Self::MoqNativeRelay => "moq-native-relay",
        }
    }
}

#[derive(Clone, Copy, ValueEnum)]
enum CallMode {
    Normal,
    ColdConnect,
}

#[derive(Parser)]
struct Args {
    #[arg(long)]
    role: Role,
    #[arg(long)]
    adapter: Adapter,
    #[arg(long)]
    call_mode: CallMode,
    #[arg(long, default_value_t = 0)]
    min_latency_ms: u64,
    #[arg(long)]
    max_latency_ms: u64,
    /// How many times faster than it plays the reply is synthesized.
    #[arg(long)]
    tts_speed: f64,
    #[arg(long)]
    input_audio: PathBuf,
    #[arg(long)]
    peer_audio_ms: f64,
    #[arg(long)]
    output_dir: PathBuf,
    /// Out-of-band signaling between the endpoints, never media.
    #[arg(long)]
    control_dir: PathBuf,
    #[arg(long)]
    bind_ip: IpAddr,
    #[arg(long)]
    impairment_endpoint: SocketAddr,
    #[arg(long)]
    manifest_out: PathBuf,
    #[arg(long)]
    events_out: PathBuf,
    #[arg(long, default_value_t = 3)]
    epoch: u32,
    /// How long after its turn a caller waits for the call to recover.
    #[arg(long, value_parser = clap::value_parser!(u64).range(1..))]
    recovery_timeout_ms: Option<u64>,
}

impl Args {
    /// Append an event stamped on the host's monotonic clock.
    fn emit(&self, event: &str) -> anyhow::Result<f64> {
        use std::io::Write;
        let now = media::monotonic_ms();
        let mut file = std::fs::File::options()
            .create(true)
            .append(true)
            .open(&self.events_out)?;
        writeln!(file, "{}", json!({"event": event, "monotonic_ms": now}))?;
        Ok(now)
    }

    /// Publish a control message atomically, so its reader never sees part of it.
    fn signal(&self, name: &str, value: &impl Serialize) -> anyhow::Result<()> {
        let partial = self.control_dir.join(format!("{name}.partial"));
        std::fs::write(&partial, serde_json::to_vec(value)?)?;
        Ok(std::fs::rename(partial, self.control_dir.join(name))?)
    }

    /// Wait for the other endpoint's control message.
    async fn signaled(&self, name: &str) -> anyhow::Result<Value> {
        let path = self.control_dir.join(name);
        while !path.exists() {
            tokio::time::sleep(media::TICK).await;
        }
        read_json(&path)
    }

    /// Settle how the turn ends, unless the other endpoint already did. A link is created whole,
    /// so a late answer can never cross a hang-up.
    fn settle(&self, outcome: Outcome) -> anyhow::Result<bool> {
        settle(&self.control_dir, self.epoch, outcome)
    }

    /// Wait until the caller gives up, which may be never.
    async fn abandoned(&self) {
        loop {
            if let Ok(outcome) = std::fs::read_link(self.control_dir.join("turn"))
                && outcome.as_os_str() == Outcome::Abort.name()
            {
                return;
            }
            tokio::time::sleep(media::TICK).await;
        }
    }

    /// Write this role's manifest and capture metadata.
    fn report(&self, manifest: &Value, metadata: &Value) -> anyhow::Result<()> {
        let role = match self.role {
            Role::Agent => "agent",
            Role::Caller => "caller",
        };
        let metadata_path = self.output_dir.join(format!("{role}.metadata.json"));
        std::fs::write(metadata_path, serde_json::to_vec_pretty(metadata)?)?;
        Ok(std::fs::write(
            &self.manifest_out,
            serde_json::to_vec_pretty(manifest)?,
        )?)
    }
}

fn read_json(path: &Path) -> anyhow::Result<Value> {
    let bytes = std::fs::read(path).with_context(|| path.display().to_string())?;
    Ok(serde_json::from_slice(&bytes)?)
}

/// The moq commit this binary was built from, as Cargo resolved it.
fn moq_revision() -> anyhow::Result<&'static str> {
    include_str!("../Cargo.lock")
        .lines()
        .find_map(|line| {
            line.strip_prefix("source = \"git+https://github.com/moq-dev/moq?")?
                .split_once('#')
        })
        .map(|(_, revision)| revision.trim_end_matches('"'))
        .context("Cargo.lock does not pin moq")
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let args = Args::parse();
    anyhow::ensure!(
        (args.epoch >= OUTAGE_EPOCH) == args.recovery_timeout_ms.is_some(),
        "--recovery-timeout-ms is for epoch {OUTAGE_EPOCH} and later, which need it"
    );
    match args.role {
        Role::Agent => agent::run(args).await,
        Role::Caller => caller::run(args).await,
    }
}

fn settle(control: &std::path::Path, epoch: u32, outcome: Outcome) -> anyhow::Result<bool> {
    if epoch < OUTAGE_EPOCH {
        return Ok(outcome == Outcome::Reply);
    }
    match std::os::unix::fs::symlink(outcome.name(), control.join("turn")) {
        Ok(()) => Ok(true),
        Err(err) if err.kind() == std::io::ErrorKind::AlreadyExists => Ok(false),
        Err(err) => Err(err.into()),
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn cargo_and_flake_pin_one_moq() {
        let flake: serde_json::Value =
            serde_json::from_str(include_str!("../../../flake.lock")).unwrap();
        assert_eq!(
            super::moq_revision().unwrap(),
            flake["nodes"]["moq"]["locked"]["rev"]
        );
    }

    #[test]
    fn the_first_to_settle_decides() {
        use super::{OUTAGE_EPOCH, Outcome, settle};
        let folder = std::env::temp_dir().join(format!("bench-settle-{}", std::process::id()));
        std::fs::create_dir(&folder).unwrap();
        // Epoch 3 waits for the agent however long that takes.
        for _ in 0..2 {
            assert!(settle(&folder, OUTAGE_EPOCH - 1, Outcome::Reply).unwrap());
            assert!(!settle(&folder, OUTAGE_EPOCH - 1, Outcome::Abort).unwrap());
        }
        assert!(settle(&folder, OUTAGE_EPOCH, Outcome::Abort).unwrap());
        for late in [Outcome::Reply, Outcome::Abort] {
            assert!(!settle(&folder, OUTAGE_EPOCH, late).unwrap());
        }
        std::fs::remove_dir_all(&folder).unwrap();
        assert!(settle(&folder, OUTAGE_EPOCH, Outcome::Abort).is_err());
    }
}
