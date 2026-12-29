//! Audio published and captured the same way by both endpoints.

use std::path::Path;
use std::time::Duration;

use anyhow::Context;
use bytes::Bytes;
use moq_audio::{Format, Frame, Layout, encode};
use moq_mux::catalog::Stream as _;
use moq_net::{Timestamp, origin, stats};
use serde_json::{Value, json};

pub const RATE: u32 = 48_000;
/// One Opus packet, and the pace a microphone delivers samples at.
pub const TICK: Duration = Duration::from_millis(20);
pub const TICK_SAMPLES: usize = 960;
/// The agent's broadcast carries its live settings here, beside the audio.
pub const SESSION: &str = "session.json";

/// The host's `CLOCK_MONOTONIC`, which the runner, both endpoints, and `std::time::Instant` share.
pub fn monotonic_ms() -> f64 {
    let now = rustix::time::clock_gettime(rustix::time::ClockId::Monotonic);
    now.tv_sec as f64 * 1e3 + now.tv_nsec as f64 / 1e6
}

/// Where a past instant of moq's clock sits on [`monotonic_ms`].
pub fn past_ms(at: kio::clock::Instant) -> f64 {
    monotonic_ms()
        - kio::clock::now()
            .saturating_duration_since(at)
            .as_secs_f64()
            * 1e3
}

pub fn read_wav(path: &Path) -> anyhow::Result<Vec<i16>> {
    let mut reader = hound::WavReader::open(path).with_context(|| path.display().to_string())?;
    let spec = reader.spec();
    anyhow::ensure!(
        (spec.sample_rate, spec.channels, spec.bits_per_sample) == (RATE, 1, 16),
        "{} is not 48 kHz mono PCM16",
        path.display()
    );
    Ok(reader.samples().collect::<Result<_, _>>()?)
}

/// Received audio, each sample placed at the time it was handed to its output. The runner adds the
/// output device's delay.
#[derive(Default)]
pub struct Capture {
    samples: Vec<i16>,
    blocks: Vec<(usize, f64)>,
    receipts: Vec<(usize, f64)>,
    end_ms: f64,
    receipts_only: bool,
}

impl Capture {
    /// Log only when samples arrived. From Epoch 4 the harness plays the agent's speech from that.
    pub fn receipts_only() -> Self {
        Self {
            receipts_only: true,
            ..Self::default()
        }
    }

    /// Append samples available at `at_ms`. They play then, or once everything before them has,
    /// so only a real gap in delivery starts a new block.
    pub fn push(&mut self, at_ms: f64, samples: &[i16]) {
        if samples.is_empty() {
            return;
        }
        self.receipts.push((self.samples.len(), at_ms));
        if self.receipts_only {
            self.samples.extend_from_slice(samples);
            return;
        }
        // Closer than half a sample is rounding.
        if self.blocks.is_empty() || (at_ms - self.end_ms) * f64::from(RATE) / 1e3 > 0.5 {
            self.blocks.push((self.samples.len(), at_ms));
            self.end_ms = at_ms;
        }
        self.samples.extend_from_slice(samples);
        self.end_ms += samples.len() as f64 * 1e3 / f64::from(RATE);
    }

    #[cfg(test)]
    pub fn samples(&self) -> &[i16] {
        &self.samples
    }

    /// When each block of samples became available, before it waited for its turn to play.
    pub fn received(&self) -> Vec<Value> {
        self.receipts
            .iter()
            .map(|(sample, at)| json!({"sample": sample, "received_ms": at}))
            .collect()
    }

    /// Save the samples and their clock, which holds whatever else this role logs.
    pub fn write(&self, wav: &Path, timestamps: &Path, mut clock: Value) -> anyhow::Result<()> {
        let spec = hound::WavSpec {
            channels: 1,
            sample_rate: RATE,
            bits_per_sample: 16,
            sample_format: hound::SampleFormat::Int,
        };
        let mut writer = hound::WavWriter::create(wav, spec)?;
        for sample in &self.samples {
            writer.write_sample(*sample)?;
        }
        writer.finalize()?;
        if !self.receipts_only {
            clock["audio"] = self
                .blocks
                .iter()
                .map(|(sample, at)| json!({"sample": sample, "capture_ms": at}))
                .collect();
        }
        Ok(std::fs::write(timestamps, serde_json::to_vec(&clock)?)?)
    }
}

/// How both directions encode speech: moq's voice Opus, mono, at the rate the Voice rows share.
pub fn speech() -> encode::Options {
    let mut options = encode::Options::default();
    options.config = encode::Config::new(RATE, Layout::Mono);
    options.config.kind = Some(encode::Kind::Voice);
    options.config.bitrate = Some(moq_net::bandwidth::Rate::from_bps(32_000));
    options
}

/// The encoder backend moq opens on this host for [`speech`].
pub fn encoder_backend() -> anyhow::Result<String> {
    Ok(encode::Encoder::new(&speech().config)?.name().to_owned())
}

/// A broadcast carrying one speech track.
pub struct Speech {
    pub route: origin::Route,
    _catalog: moq_mux::catalog::Producer,
    audio: Option<encode::Producer>,
    finished: Option<encode::Finished>,
    written: u64,
}

impl Speech {
    /// Announce `path` with its audio rendition already in the catalog.
    pub fn publish(origin: &origin::Producer, path: &str) -> anyhow::Result<Self> {
        let route = origin.route(path, origin::RouteOptions::hidden())?;
        let catalog =
            moq_mux::catalog::Producer::new(&mut route.broadcast().clone(), Default::default())?;
        let mut input = encode::Input::new(RATE, Layout::Mono);
        input.format = Format::S16;
        let audio = encode::Producer::new(route.broadcast(), catalog.clone(), input, &speech())?;
        route.announce()?;
        Ok(Self {
            route,
            _catalog: catalog,
            audio: Some(audio),
            finished: None,
            written: 0,
        })
    }

    pub fn write(&mut self, samples: &[i16]) -> anyhow::Result<()> {
        let at = Timestamp::from_micros(self.written * 1_000_000 / u64::from(RATE))?;
        let bytes: Bytes = samples
            .iter()
            .flat_map(|sample| sample.to_ne_bytes())
            .collect();
        self.audio
            .as_mut()
            .context("speech already finished")?
            .write(&Frame::new(at, bytes))?;
        self.written += samples.len() as u64;
        Ok(())
    }

    /// End the track, which stays readable until this is dropped.
    pub fn finish(&mut self) -> anyhow::Result<()> {
        let audio = self.audio.take().context("speech already finished")?;
        self.finished = Some(audio.finish()?);
        Ok(())
    }
}

/// What a received catalog negotiated for its speech track.
pub struct Negotiated {
    pub name: String,
    pub codec: String,
    pub sample_rate: u32,
    pub channels: u32,
    pub bitrate_bps: u64,
}

impl Negotiated {
    pub fn read(catalog: &moq_mux::catalog::hang::Catalog) -> anyhow::Result<Self> {
        let (name, config) = catalog
            .audio
            .enabled()
            .next()
            .context("catalog without audio")?;
        Ok(Self {
            name: name.clone(),
            codec: config.codec.to_string(),
            sample_rate: config.sample_rate,
            channels: config.channel_count,
            bitrate_bps: config.bitrate.context("catalog without a bitrate")?,
        })
    }
}

/// Wait for the broadcast at `path` and its first catalog.
pub async fn follow(
    origin: &origin::Producer,
    path: &str,
) -> anyhow::Result<(
    moq_net::broadcast::Consumer,
    moq_mux::catalog::hang::Catalog,
)> {
    let consumer = origin.consume();
    let mut following = consumer.follow(path, None)?;
    let broadcast = loop {
        if let Some(broadcast) = following.available().await? {
            break broadcast;
        }
    };
    let source = moq_mux::Source::pinned(consumer, broadcast.clone());
    let mut catalogs = source
        .catalog::<()>(moq_mux::catalog::CatalogFormat::Hang)
        .await?;
    loop {
        let catalog = catalogs
            .next()
            .await?
            .context("broadcast ended without a catalog")?
            .value;
        if !catalog.audio.is_empty() {
            return Ok((broadcast, catalog));
        }
    }
}

/// Payload moq-net counts per session, across every session of one endpoint.
pub struct Traffic(stats::Registry);

impl Traffic {
    pub fn new() -> Self {
        Self(stats::Registry::new(stats::Config::new()))
    }

    pub fn session(&self) -> stats::Session {
        self.0
            .tier(stats::Tier::default())
            .session(stats::SessionInfo::new(moq_net::Path::empty()))
    }

    /// Encoded bytes this endpoint sent that its peer acknowledged.
    pub fn sent(&self) -> u64 {
        self.0
            .snapshot()
            .traffic()
            .into_iter()
            .filter(|(_, role, _)| *role == stats::Role::Publisher)
            .map(|(_, _, traffic)| traffic.bytes)
            .sum()
    }
}

#[cfg(test)]
mod tests {
    use super::Capture;

    #[test]
    fn capture_blocks_only_at_real_gaps() {
        let mut capture = Capture::default();
        capture.push(100.0, &[1; 960]);
        // Early arrivals wait for the audio before them.
        capture.push(105.0, &[2; 960]);
        assert_eq!(capture.blocks, [(0, 100.0)]);
        // 40 ms were captured, so this one leaves 10 ms silent.
        capture.push(150.0, &[3; 960]);
        assert_eq!(capture.blocks, [(0, 100.0), (1920, 150.0)]);
        // Waiting its turn doesn't change when a block got here.
        assert_eq!(capture.receipts, [(0, 100.0), (960, 105.0), (1920, 150.0)]);
    }

    #[test]
    fn receipts_only_leaves_playout_to_the_harness() {
        let mut capture = Capture::receipts_only();
        capture.push(100.0, &[1; 960]);
        capture.push(105.0, &[2; 960]);
        assert_eq!(capture.samples().len(), 1920);
        assert_eq!(capture.receipts, [(0, 100.0), (960, 105.0)]);
        assert!(capture.blocks.is_empty());
    }
}
