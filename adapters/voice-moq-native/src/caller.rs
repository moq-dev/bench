//! The caller speaks in real time and plays the agent's reply.

use std::net::{IpAddr, SocketAddr};
use std::sync::{Arc, OnceLock};
use std::time::Duration;

use anyhow::Context;
use moq_net::origin;
use serde_json::{Value, json};
use tokio::sync::watch;

use crate::media::{self, Capture, Negotiated, Speech, TICK, Traffic};
use crate::{Adapter, Args, OUTAGE_EPOCH, Outcome};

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

/// What the live session negotiated. Offline, the connection no longer says.
struct Link {
    local: SocketAddr,
    transport: String,
    version: Option<String>,
}

impl Link {
    fn read(connection: &moq_tokio::Connection) -> anyhow::Result<Self> {
        let observation = connection.monitor().state();
        let local = observation
            .observed_address
            .context("the peer never reported our address")?;
        let (transport, version) = match observation.phase {
            moq_tokio::connection::Phase::Connected { transport, version, .. }
            | moq_tokio::connection::Phase::Migrating { transport, version, .. } => {
                (transport.as_str().to_owned(), Some(version.to_string()))
            }
            _ => anyhow::bail!("connection is not serving"),
        };
        Ok(Self { local, transport, version })
    }
}

/// Stay connected from whichever address the media interface holds, migrating when it changes.
/// Later epochs dial once and leave the rest to moq.
async fn connected(
    args: Arc<Args>,
    interface: String,
    traffic: Arc<Traffic>,
    outgoing: origin::Producer,
    incoming: origin::Producer,
    current: watch::Sender<Option<moq_tokio::Connection>>,
    link: Arc<OnceLock<Link>>,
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
        eprintln!("connected from {:?}", connection.monitor().observed_address());
        // The replaced connection is dropped only now, so the broadcasts never go offline between.
        current.send_replace(Some(connection.clone()));
        if args.epoch >= OUTAGE_EPOCH {
            let status = connection.monitor();
            let mut seen = status.state();
            while seen.observed_address.is_none() {
                seen = status.state_changed(seen.revision).await?;
            }
            let _ = link.set(Link::read(&connection)?);
            // Hold the client. The connection redials on its own.
            return std::future::pending().await;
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
    let prompt = media::read_wav(&args.input_audio)?;
    let interface = interface(args.bind_ip)?;
    let traffic = Arc::new(Traffic::new());
    let (outgoing, incoming) = (moq_tokio::origin::spawn(), moq_tokio::origin::spawn());

    let player = player(&incoming, LOOKAHEAD)?;
    let mut played = tokio::spawn(play(player));

    let mut speech = Speech::publish(&outgoing, "caller")?;
    let (current, mut connection) = watch::channel(None);
    let link = Arc::new(OnceLock::new());
    let settings = agent_settings(incoming.clone());
    let mut dialing = tokio::spawn(connected(
        args.clone(),
        interface.clone(),
        traffic.clone(),
        outgoing,
        incoming,
        current,
        link.clone(),
    ));

    let call = async {
        // A call is normally up before the caller speaks. In a cold connect they already are.
        let settings = match args.call_mode {
            crate::CallMode::ColdConnect => {
                let (settings, ()) =
                    tokio::try_join!(settings, speak(&args, &mut speech, &prompt))?;
                settings
            }
            crate::CallMode::Normal => {
                let settings = settings.await?;
                speak(&args, &mut speech, &prompt).await?;
                settings
            }
        };
        let recovery = args
            .recovery_timeout_ms
            .filter(|_| args.epoch >= OUTAGE_EPOCH);
        if let Some(recovery) = recovery {
            let turn = tokio::time::sleep(Duration::from_millis(recovery));
            tokio::select! {
                played = &mut played => return anyhow::Ok((settings, Some(played??))),
                () = turn => if args.settle(Outcome::Abort)? {
                    played.abort();
                    return Ok((settings, None));
                },
            }
        }
        anyhow::Ok((settings, Some(played.await??)))
    };
    let (settings, played) = tokio::select! {
        call = call => call?,
        failed = &mut dialing => return Err(match failed? {
            Err(err) => err.context("lost the agent"),
            Ok(()) => anyhow::anyhow!("stopped dialing"),
        }),
    };
    // A reply that never came has no origin of its own, so an outage counts from the turn's.
    let started = if played.is_some() {
        "reply"
    } else {
        "utterance"
    };
    let reply = args.signaled(started).await?["origin_ms"]
        .as_f64()
        .context("reply origin")?;
    let silence = Capture::default();
    let capture = played.as_ref().map_or(&silence, |played| &played.capture);
    capture.write(
        &args.output_dir.join("downlink.wav"),
        &args.output_dir.join("downlink_timestamps.json"),
        json!({"origin_ms": reply}),
    )?;
    args.signal("done", &json!({}))?;

    let connection = connection
        .wait_for(Option::is_some)
        .await?
        .clone()
        .context("never connected")?;
    let live;
    let link = match link.get() {
        Some(link) => link,
        None => {
            live = Link::read(&connection)?;
            &live
        }
    };
    // On an outage nothing holds the old address anymore, only the interface that did.
    let media_interface = match self::interface(link.local.ip()) {
        Err(_) if played.is_none() => interface,
        held => held?,
    };
    let negotiated = match &played {
        Some(played) => &played.negotiated,
        None => &settings.negotiated,
    };
    let topology = match args.adapter {
        Adapter::MoqNativeDirect => "direct",
        Adapter::MoqNativeRelay => "relay",
    };
    let mut manifest = json!({
        "adapter": args.adapter.name(),
        "mode": "sender",
        "transport": link.transport,
        "codec": negotiated.codec,
        "negotiated_codec": negotiated.codec,
        "topology": topology,
        "sample_rate_hz": negotiated.sample_rate,
        "channels": negotiated.channels,
        "bitrate_bps": negotiated.bitrate_bps,
        "opus_mode": null,
        "min_latency_ms": Value::Null,
        "max_latency_ms": settings.live["max_latency_ms"],
        "lookahead_ms": LOOKAHEAD.as_millis() as u64,
        "trimmed_ms": played.as_ref().map(|played| played.stats.trimmed.as_millis() as u64),
        "skips": played.as_ref().map(|played| played.stats.skips),
        "encoder_backend": media::encoder_backend()?,
        "decoder_backend": played.as_ref().map(|played| &played.decoder),
        "aec_mode": "none",
        "hop": {"local": link.local.to_string(), "remote": args.impairment_endpoint.to_string()},
        "media_interface": media_interface,
        "protocol": link.version,
        "connects": connection.connects(),
        "encoded_bytes": {"up": traffic.sent()},
        "versions": {"moq": crate::moq_revision()?},
    });
    if args.epoch >= OUTAGE_EPOCH {
        // moq's own notice that the session died.
        manifest["rebind_detected_monotonic_ms"] = connection
            .monitor()
            .state()
            .last_disconnected
            .map(media::past_ms)
            .into();
    }
    args.report(&manifest, &json!({}))
}

/// Speak the prompt in real time.
async fn speak(args: &Args, speech: &mut Speech, prompt: &[i16]) -> anyhow::Result<()> {
    let start = tokio::time::Instant::now();
    let origin_ms = args.emit("utterance_started")?;
    args.signal("utterance", &json!({"origin_ms": origin_ms}))?;
    for (tick, chunk) in (1..).zip(prompt.chunks(media::TICK_SAMPLES)) {
        // A microphone hands over samples once they were captured.
        tokio::time::sleep_until(start + TICK * tick).await;
        speech.write(chunk)?;
    }
    speech.finish()
}

/// What the agent announced before anyone spoke.
struct Settings {
    /// The settings it reports from its live subscription to our speech.
    live: Value,
    negotiated: Negotiated,
}

async fn agent_settings(incoming: origin::Producer) -> anyhow::Result<Settings> {
    let (broadcast, catalog) = media::follow(&incoming, "agent").await?;
    let mut track = broadcast.track(media::SESSION)?.subscribe(None).await?;
    let mut group = track.recv_group().await?.context("no agent settings")?;
    let frame = group.read_frame().await?.context("empty agent settings")?;
    Ok(Settings {
        live: serde_json::from_slice(&frame.payload)?,
        negotiated: Negotiated::read(&catalog)?,
    })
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
async fn play(player: moq_watch::Player) -> anyhow::Result<Played> {
    let mut pcm = player.pcm().context("no PCM output")?;
    let start = media::past_ms(pcm.start());
    let mut capture = Capture::default();
    let mut playing = None;
    let mut retired = None;
    while let Some(block) = pcm.read().await {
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
        let played = tokio::spawn(play(player(&origin, lookahead).unwrap()));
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
