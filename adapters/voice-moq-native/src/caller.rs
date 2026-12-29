//! The caller speaks in real time and plays the agent's reply.

use std::future::pending;
use std::net::{IpAddr, SocketAddr};
use std::sync::Arc;
use std::time::Duration;

use anyhow::Context;
use moq_net::origin;
use serde_json::{Value, json};
use tokio::sync::{oneshot, watch};

use crate::media::{self, Capture, Negotiated, Speech, TICK, Traffic};
use crate::{Adapter, Args};

/// How far ahead of playback the reply may arrive, as moq recommends for synthesized speech.
const LOOKAHEAD: Duration = Duration::from_secs(30);

/// How long the speaker keeps being recorded after the reply's track retires, for what it still
/// holds to sound.
const TAIL: Duration = Duration::from_secs(1);

/// Dial `peer` from `bind`.
pub async fn dial(
    bind: IpAddr,
    peer: SocketAddr,
    traffic: &Traffic,
    outgoing: &origin::Producer,
    incoming: &origin::Producer,
) -> anyhow::Result<(moq_tokio::Client, moq_tokio::Connection)> {
    let mut config = moq_tokio::connect::Config::default();
    config.bind = Some((bind, 0).into());
    // The peer's certificate is generated for this run.
    config.tls.insecure = Some(true);
    let client = config
        .init(Default::default())?
        .with_publisher(outgoing)
        .with_subscriber(incoming.clone())
        .with_stats(traffic.session());
    let connection = client
        .connect(format!("moqt://{peer}").parse::<url::Url>()?)
        .await?;
    Ok((client, connection))
}

/// The interface holding `ip`.
fn interface(ip: IpAddr) -> anyhow::Result<String> {
    let found = if_addrs::get_if_addrs()?
        .into_iter()
        .find(|held| held.ip() == ip);
    Ok(found
        .with_context(|| format!("no interface holds {ip}"))?
        .name)
}

/// The addresses `interface` holds in `like`'s family.
fn addresses(interface: &str, like: IpAddr) -> anyhow::Result<Vec<IpAddr>> {
    Ok(if_addrs::get_if_addrs()?
        .into_iter()
        .filter(|held| held.name == interface && held.ip().is_ipv4() == like.is_ipv4())
        .map(|held| held.ip())
        .collect())
}

/// Stay connected from whichever address the media interface holds, migrating when it changes.
async fn connected(
    args: Arc<Args>,
    interface: String,
    traffic: Arc<Traffic>,
    outgoing: origin::Producer,
    incoming: origin::Producer,
    current: watch::Sender<Option<moq_tokio::Connection>>,
) -> anyhow::Result<()> {
    let mut bound = args.bind_ip;
    loop {
        let (client, connection) = dial(
            bound,
            args.impairment_endpoint,
            &traffic,
            &outgoing,
            &incoming,
        )
        .await?;
        eprintln!("connected from {:?}", connection.observed_address());
        // The replaced connection is dropped only now, so the broadcasts never go offline between.
        current.send_replace(Some(connection));
        if args.epoch >= 4 {
            pending::<()>().await;
        }
        loop {
            tokio::time::sleep(TICK).await;
            let held = addresses(&interface, bound)?;
            if let Some(rotated) = held.first()
                && !held.contains(&bound)
            {
                client.rebind((*rotated, 0).into())?;
                eprintln!("rebound from {bound} to {rotated}");
                bound = *rotated;
            }
        }
    }
}

pub async fn run(args: Args) -> anyhow::Result<()> {
    let args = Arc::new(args);
    let prompt = args.wav(&args.uplink_asset)?;
    let interface = interface(args.bind_ip)?;
    let traffic = Arc::new(Traffic::new());
    let (outgoing, incoming) = (moq_tokio::origin::spawn(), moq_tokio::origin::spawn());

    let player = player(&incoming, LOOKAHEAD)?;
    let (started, started_rx) = oneshot::channel();
    let played = tokio::spawn(play(player, Some(started)));

    let mut speech = Speech::publish(&outgoing, "caller")?;
    let (current, mut connection) = watch::channel(None);
    let settings = agent_settings(incoming.clone());
    let mut dialing = tokio::spawn(connected(
        args.clone(),
        interface.clone(),
        traffic.clone(),
        outgoing,
        incoming,
        current,
    ));

    let call = async {
        // A call is normally up before the caller speaks. In a cold connect they already are.
        let (settings, origin_ms) = match args.call_mode {
            crate::CallMode::ColdConnect => {
                let (settings, origin_ms) =
                    tokio::try_join!(settings, speak(&args, &mut speech, &prompt))?;
                (settings, origin_ms)
            }
            crate::CallMode::Normal => {
                let settings = settings.await?;
                let origin_ms = speak(&args, &mut speech, &prompt).await?;
                (settings, origin_ms)
            }
        };
        let played = if args.epoch >= 4 {
            match tokio::time::timeout(Duration::from_millis(args.recovery_timeout_ms), started_rx)
                .await
            {
                Ok(Ok(())) => played.await??,
                _ => {
                    played.abort();
                    let connection = connection
                        .wait_for(Option::is_some)
                        .await?
                        .clone()
                        .context("never connected")?;
                    let local = connection
                        .observed_address()
                        .context("the peer never reported our address")?;
                    Capture::default().write(
                        &args.output_dir.join("downlink.wav"),
                        &args.output_dir.join("downlink_timestamps.json"),
                        json!({"origin_ms": origin_ms}),
                        false,
                    )?;
                    let topology = match args.adapter {
                        Adapter::MoqNativeDirect => "direct",
                        Adapter::MoqNativeRelay => "relay",
                    };
                    let manifest = json!({
                        "adapter": args.adapter.name(), "mode": "sender",
                        "transport": connection.transport().context("no transport")?.as_str(),
                        "codec": "opus", "negotiated_codec": "opus", "topology": topology,
                        "sample_rate_hz": 48_000, "channels": 1, "bitrate_bps": 32_000,
                        "opus_mode": null, "min_latency_ms": Value::Null,
                        "max_latency_ms": settings["max_latency_ms"],
                        "lookahead_ms": LOOKAHEAD.as_millis() as u64,
                        "encoder_backend": media::encoder_backend()?, "decoder_backend": "moq-watch",
                        "aec_mode": "none",
                        "hop": {"local": local.to_string(), "remote": args.impairment_endpoint.to_string()},
                        "media_interface": interface, "connects": connection.connects(),
                        "rebind_detected_ms": Value::Null,
                        "encoded_bytes": {"up": traffic.sent(), "down": 0},
                        "versions": {"moq": crate::moq_revision()?},
                    });
                    args.report(&manifest, &json!({"uplink_asset_id": args.uplink_asset, "downlink_asset_id": args.downlink_asset}))?;
                    args.signal("done", &json!({}))?;
                    return anyhow::Ok(None);
                }
            }
        } else {
            played.await??
        };
        anyhow::Ok(Some((settings, played)))
    };
    let call = tokio::select! {
        call = call => call?,
        failed = &mut dialing => return Err(match failed? {
            Err(err) => err.context("lost the agent"),
            Ok(()) => anyhow::anyhow!("stopped dialing"),
        }),
    };
    let Some((settings, played)) = call else {
        return Ok(());
    };
    let reply = args.signaled("reply").await?["origin_ms"]
        .as_f64()
        .context("reply origin")?;
    played.capture.write(
        &args.output_dir.join("downlink.wav"),
        &args.output_dir.join("downlink_timestamps.json"),
        json!({"origin_ms": reply}),
        false,
    )?;
    args.signal("done", &json!({}))?;

    let connection = connection
        .wait_for(Option::is_some)
        .await?
        .clone()
        .context("never connected")?;
    let local = connection
        .observed_address()
        .context("the peer never reported our address")?;
    let topology = match args.adapter {
        Adapter::MoqNativeDirect => "direct",
        Adapter::MoqNativeRelay => "relay",
    };
    let manifest = json!({
        "adapter": args.adapter.name(),
        "mode": "sender",
        "transport": connection.transport().context("no transport")?.as_str(),
        "codec": played.negotiated.codec,
        "negotiated_codec": played.negotiated.codec,
        "topology": topology,
        "sample_rate_hz": played.negotiated.sample_rate,
        "channels": played.negotiated.channels,
        "bitrate_bps": played.negotiated.bitrate_bps,
        "opus_mode": null,
        "min_latency_ms": Value::Null,
        "max_latency_ms": settings["max_latency_ms"],
        "lookahead_ms": LOOKAHEAD.as_millis() as u64,
        "trimmed_ms": played.stats.trimmed.as_millis() as u64,
        "skips": played.stats.skips,
        "encoder_backend": media::encoder_backend()?,
        "decoder_backend": played.decoder,
        "aec_mode": "none",
        "hop": {"local": local.to_string(), "remote": args.impairment_endpoint.to_string()},
        "media_interface": interface,
        "protocol": connection.version().map(|version| version.to_string()),
        "connects": connection.connects(),
        "rebind_detected_ms": if connection.connects() > 1 {
            json!(media::monotonic_ms())
        } else {
            Value::Null
        },
        "encoded_bytes": {"up": traffic.sent()},
        "versions": {"moq": crate::moq_revision()?},
    });
    let metadata = json!({
        "uplink_asset_id": args.uplink_asset,
        "downlink_asset_id": args.downlink_asset,
    });
    args.report(&manifest, &metadata)
}

/// Speak the prompt in real time.
async fn speak(args: &Args, speech: &mut Speech, prompt: &[i16]) -> anyhow::Result<f64> {
    let start = tokio::time::Instant::now();
    let origin_ms = args.emit("utterance_started")?;
    args.signal("utterance", &json!({"origin_ms": origin_ms}))?;
    for (tick, chunk) in (1..).zip(prompt.chunks(media::TICK_SAMPLES)) {
        // A microphone hands over samples once they were captured.
        tokio::time::sleep_until(start + TICK * tick).await;
        speech.write(chunk)?;
    }
    speech.finish()?;
    Ok(origin_ms)
}

/// The settings the agent reports from its live subscription to our speech.
async fn agent_settings(incoming: origin::Producer) -> anyhow::Result<Value> {
    let (broadcast, _) = media::follow(&incoming, "agent").await?;
    let mut track = broadcast.track(media::SESSION)?.subscribe(None).await?;
    let mut group = track.recv_group().await?.context("no agent settings")?;
    let frame = group.read_frame().await?.context("empty agent settings")?;
    Ok(serde_json::from_slice(&frame.payload)?)
}

/// Follow the agent's reply, playing into PCM that is pulled in real time.
fn player(incoming: &origin::Producer, lookahead: Duration) -> anyhow::Result<moq_watch::Player> {
    let mut format = moq_watch::audio::Format::default();
    format.layout = moq_audio::Layout::Mono;
    let mut config = moq_watch::Config::new(moq_watch::audio::Output::Pcm(format));
    config.lookahead = lookahead;
    let (player, driver) =
        moq_watch::Player::new(incoming.consume(), moq_net::Path::new("agent")?, config)?;
    tokio::spawn(driver.run());
    Ok(player)
}

struct Played {
    capture: Capture,
    negotiated: Negotiated,
    decoder: String,
    stats: moq_watch::Stats,
}

/// Capture what the player sounds until the reply has played out.
async fn play(
    player: moq_watch::Player,
    first: Option<oneshot::Sender<()>>,
) -> anyhow::Result<Played> {
    let mut pcm = player.pcm().context("no PCM output")?;
    let start = media::past_ms(pcm.start());
    let mut capture = Capture::default();
    let mut first = first;
    let mut playing = None;
    let mut retired = None;
    while let Some(block) = pcm.read().await {
        if let Some(sender) = first.take() {
            let _ = sender.send(());
        }
        let samples: Vec<i16> = block
            .data
            .iter()
            .map(|sample| (sample * 32768.0).round() as i16)
            .collect();
        let at_ms = start + block.position as f64 * 1e3 / f64::from(media::RATE);
        capture.push(at_ms, &samples);
        match player.stats().audio {
            Some(audio) if playing.is_none() => {
                let catalog = player.catalog().context("playing without a catalog")?;
                playing = Some((audio.decoder, Negotiated::read(&catalog)?));
            }
            // The track retires once its last sample is queued, and the speaker sounds on.
            None if playing.is_some() => {
                if at_ms > *retired.get_or_insert(at_ms) + TAIL.as_secs_f64() * 1e3 {
                    break;
                }
            }
            _ => {}
        }
    }
    let (decoder, negotiated) = playing.context("the reply never played")?;
    Ok(Played {
        capture,
        negotiated,
        decoder,
        stats: player.stats(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Burst an 8 s tone 6 times faster than it plays, and return how many 20 ms ticks of it sound and the skips.
    async fn burst(lookahead: Duration) -> (usize, u64) {
        let origin = moq_tokio::origin::spawn();
        let mut speech = Speech::publish(&origin, "agent").unwrap();
        let played = tokio::spawn(play(player(&origin, lookahead).unwrap(), None));
        let tone: Vec<i16> = (0..8 * media::RATE)
            .map(|sample| ((f64::from(sample) * 0.05).sin() * 8000.0) as i16)
            .collect();
        crate::agent::synthesize(&mut speech, &tone, 6.0)
            .await
            .unwrap();
        let played = played.await.unwrap().unwrap();
        let loud = |tick: &&[i16]| tick.iter().any(|sample| sample.abs() > 4000);
        let sounded = played
            .capture
            .samples()
            .chunks(media::TICK_SAMPLES)
            .filter(loud)
            .count();
        (sounded, played.stats.skips)
    }

    #[tokio::test(start_paused = true)]
    async fn a_burst_plays_whole_only_with_lookahead() {
        let (sounded, skips) = burst(LOOKAHEAD).await;
        // The codec's edges can blur into a neighboring tick.
        assert!(
            (399..=402).contains(&sounded),
            "{sounded} of 400 ticks sounded"
        );
        assert_eq!(skips, 0);

        let (sounded, _) = burst(Duration::ZERO).await;
        assert!(
            sounded < 300,
            "{sounded} of 400 ticks sounded without lookahead"
        );
    }
}
