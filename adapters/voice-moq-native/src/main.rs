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

#[derive(Parser)]
struct Args {
    #[arg(long)]
    role: Role,
    #[arg(long)]
    adapter: Adapter,
    #[arg(long)]
    scenario: String,
    #[arg(long, default_value_t = 0)]
    min_latency_ms: u64,
    #[arg(long)]
    max_latency_ms: u64,
    /// How many times faster than it plays the reply is synthesized.
    #[arg(long)]
    tts_speed: f64,
    #[arg(long)]
    input_dir: PathBuf,
    #[arg(long)]
    output_dir: PathBuf,
    /// Out-of-band signaling between the endpoints, never media.
    #[arg(long)]
    control_dir: PathBuf,
    #[arg(long)]
    uplink_asset: String,
    #[arg(long)]
    downlink_asset: String,
    #[arg(long)]
    bind_ip: IpAddr,
    #[arg(long)]
    impairment_endpoint: SocketAddr,
    #[arg(long)]
    manifest_out: PathBuf,
    #[arg(long)]
    events_out: PathBuf,
}

impl Args {
    /// The kind of impairment the epoch policy gives this scenario.
    fn scenario_kind(&self) -> anyhow::Result<String> {
        let policy: toml::Table =
            include_str!("../../../profiles/voice-epoch-1/policy.toml").parse()?;
        let kind = policy["scenarios"]
            .get(&self.scenario)
            .and_then(|scenario| scenario["kind"].as_str());
        Ok(kind
            .with_context(|| format!("unknown scenario {}", self.scenario))?
            .to_owned())
    }

    fn wav(&self, id: &str) -> anyhow::Result<Vec<i16>> {
        let corpus: Value = read_json(&self.input_dir.join("corpus.json"))?;
        let assets = corpus["assets"]
            .as_array()
            .context("corpus without assets")?;
        let asset = assets
            .iter()
            .find(|asset| asset["id"] == id)
            .with_context(|| format!("corpus has no {id}"))?;
        media::read_wav(
            &self
                .input_dir
                .join(asset["path"].as_str().context("asset without a path")?),
        )
    }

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
        args.scenario_kind()? != "aec",
        "this row plays into no room, so it cancels no echo"
    );
    match args.role {
        Role::Agent => agent::run(args).await,
        Role::Caller => caller::run(args).await,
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
}
