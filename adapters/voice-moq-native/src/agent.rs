//! The agent hears the caller out, then bursts its reply back.

use std::net::SocketAddr;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use anyhow::Context;
use moq_audio::{Format, decode};
use moq_net::{origin, track};
use serde_json::{Value, json};

use crate::media::{self, Capture, Negotiated, Speech, TICK, Traffic};
use crate::relay::Relay;
use crate::{Adapter, Args};

/// Each distinct address the caller's sessions arrived from, in order.
#[derive(Clone, Default)]
struct Peers(Arc<Mutex<Vec<(String, SocketAddr)>>>);

impl Peers {
    fn saw(&self, session: String, remote: SocketAddr) {
        let mut peers = self.0.lock().unwrap();
        if !peers
            .iter()
            .any(|(seen, seen_remote)| *seen == session && *seen_remote == remote)
        {
            peers.push((session, remote));
        }
    }

    fn history(&self) -> Vec<String> {
        self.0
            .lock()
            .unwrap()
            .iter()
            .map(|(_, remote)| remote.to_string())
            .collect()
    }
}

/// How callers reach the agent: its own listener, or a relay beside it.
enum Hop {
    Direct(SocketAddr),
    Relay(
        Arc<Relay>,
        #[expect(dead_code, reason = "held while the relay session runs")] moq_tokio::Client,
        #[expect(dead_code, reason = "connected while held")] moq_tokio::Connection,
    ),
}

pub async fn run(args: Args) -> anyhow::Result<()> {
    let reply = media::read_wav(&args.input_audio)?;
    let traffic = Arc::new(Traffic::new());
    let (outgoing, incoming) = (moq_tokio::origin::spawn(), moq_tokio::origin::spawn());
    let mut speech = Speech::publish(&outgoing, "agent")?;
    let mut session = speech
        .route
        .broadcast()
        .create_track(media::SESSION, track::Info::default())
        .context("the session track is taken")?;

    let peers = Peers::default();
    // The negotiated transport of the caller's leg, as the end that accepted it saw it.
    let (observed, mut transport) = tokio::sync::watch::channel(None::<String>);
    let hop = match args.adapter {
        Adapter::MoqNativeDirect => Hop::Direct(
            listen(
                &args,
                &traffic,
                &outgoing,
                &incoming,
                peers.clone(),
                observed,
            )
            .await?,
        ),
        Adapter::MoqNativeRelay => {
            let relay = Arc::new(Relay::spawn(args.impairment_endpoint).await?);
            let (client, connection) =
                crate::caller::dial(args.bind_ip, relay.addr, &traffic, &outgoing, &incoming)
                    .await?;
            tokio::spawn(watch(
                relay.clone(),
                connection.observed_address(),
                peers.clone(),
                observed,
            ));
            Hop::Relay(relay, client, connection)
        }
    };
    let (local, topology) = match &hop {
        Hop::Direct(addr) => (*addr, "direct"),
        Hop::Relay(relay, _, _) => (relay.addr, "relay"),
    };
    println!("{}", json!({"ready": local.to_string()}));

    let (broadcast, catalog) = media::follow(&incoming, "caller").await?;
    let negotiated = Negotiated::read(&catalog)?;
    let mut options = decode::Options::default();
    options.output.format = Format::S16;
    options.delay.max = Some(Duration::from_millis(args.max_latency_ms));
    let rendition = &catalog.audio.renditions[&negotiated.name];
    let mut heard =
        decode::Consumer::new(&broadcast, rendition, negotiated.name.clone(), options).await?;
    let max_latency_ms = u64::try_from(heard.max_delay().as_millis())?;
    let settings = serde_json::to_vec(&json!({"max_latency_ms": max_latency_ms}))?;
    session.write_frame(moq_net::frame::Frame::new(
        moq_net::Timestamp::unscaled(0),
        settings,
    ))?;

    let mut capture = Capture::default();
    let recovery_deadline = if args.epoch >= 4 {
        let origin = args.signaled("utterance").await?["origin_ms"]
            .as_f64()
            .context("utterance origin")?;
        let deadline = origin + args.peer_audio_ms + args.recovery_timeout_ms as f64;
        let remaining = (deadline - media::monotonic_ms()).max(0.0);
        Some(tokio::time::Instant::now() + Duration::from_secs_f64(remaining / 1000.0))
    } else {
        None
    };
    let mut stalled = false;
    loop {
        let read = if let Some(deadline) = recovery_deadline {
            match tokio::time::timeout_at(deadline, heard.read()).await {
                Ok(read) => read?,
                Err(_) => {
                    stalled = true;
                    break;
                }
            }
        } else {
            heard.read().await?
        };
        let Some(read) = read else {
            break;
        };
        let decode::Read::Frame(frame) = read else {
            continue;
        };
        let samples: Vec<i16> = frame
            .data
            .as_chunks::<2>()
            .0
            .iter()
            .map(|pcm| i16::from_ne_bytes(*pcm))
            .collect();
        capture.push(media::monotonic_ms(), &samples);
    }

    if stalled {
        // Keep the pre-rebind prompt evidence and publish a valid empty reply
        // observation when the shipped transport never delivered the turn end.
        let origin_ms = args.signaled("utterance").await?["origin_ms"]
            .as_f64()
            .context("utterance origin")?;
        capture.write(
            &args.output_dir.join("audio.wav"),
            &args.output_dir.join("timestamps.json"),
            json!({"origin_ms": origin_ms, "received": capture.received()}),
            true,
        )?;
        let transport = transport.wait_for(Option::is_some).await?.clone();
        let mut manifest = json!({
            "adapter": args.adapter.name(), "mode": "agent", "transport": transport,
            "topology": if matches!(&hop, Hop::Relay(..)) { "relay" } else { "direct" },
            "local": local.to_string(), "peer_history": peers.history(),
            "negotiated_codec": negotiated.codec, "codec": negotiated.codec,
            "sample_rate_hz": negotiated.sample_rate,
            "channels": negotiated.channels, "bitrate_bps": negotiated.bitrate_bps,
            "opus_mode": null, "min_latency_ms": Value::Null, "max_latency_ms": max_latency_ms,
            "encoder_backend": media::encoder_backend()?, "decoder_backend": heard.name(),
            "encoded_bytes": {"down": 0}, "tts_handoff_ms": [],
            "received_bytes": heard.stats().bytes, "versions": {"moq": crate::moq_revision()?},
            "rebind_detected_ms": Value::Null,
        });
        if let Hop::Relay(relay, _, _) = &hop {
            manifest["server_pid"] = relay.child.id().context("relay exited")?.into();
            manifest["versions"]["moq-relay"] = relay.version.clone().into();
        }
        return args.report(&manifest, &json!({}));
    }

    // The caller's turn is over.
    let burst_origin_ms = args.emit("first_audio")?;
    args.signal("reply", &json!({"origin_ms": burst_origin_ms}))?;
    let mut tts_handoff_ms = vec![burst_origin_ms];
    tts_handoff_ms.extend(synthesize(&mut speech, &reply, args.tts_speed).await?);
    let origin_ms = args.signaled("utterance").await?["origin_ms"]
        .as_f64()
        .context("utterance origin")?;
    capture.write(
        &args.output_dir.join("audio.wav"),
        &args.output_dir.join("timestamps.json"),
        json!({"origin_ms": origin_ms, "received": capture.received()}),
        args.epoch >= 4,
    )?;
    args.signaled("done").await?;

    let transport = transport.wait_for(Option::is_some).await?.clone();
    let mut manifest = json!({
        "adapter": args.adapter.name(),
        "mode": "agent",
        "transport": transport,
        "topology": topology,
        "codec": negotiated.codec,
        "local": local.to_string(),
        "peer_history": peers.history(),
        "negotiated_codec": negotiated.codec,
        "sample_rate_hz": negotiated.sample_rate,
        "channels": negotiated.channels,
        "bitrate_bps": negotiated.bitrate_bps,
        "opus_mode": null,
        "min_latency_ms": Value::Null,
        "max_latency_ms": max_latency_ms,
        "encoder_backend": media::encoder_backend()?,
        "decoder_backend": heard.name(),
        "encoded_bytes": {"down": traffic.sent()},
        "tts_handoff_ms": tts_handoff_ms,
        "received_bytes": heard.stats().bytes,
        "versions": {"moq": crate::moq_revision()?},
        "rebind_detected_ms": Value::Null,
    });
    if let Hop::Relay(relay, _, _) = &hop {
        manifest["versions"]["moq-relay"] = relay.version.clone().into();
        manifest["server_pid"] = relay.child.id().context("relay exited")?.into();
    }
    args.report(&manifest, &json!({"burst_origin_ms": burst_origin_ms}))?;
    // The caller hung up. Draining the relay would wait on its reader at an address that is gone.
    Ok(())
}

/// Publish the reply as the synthesizer hands it over, `speed` times faster than it plays.
///
/// The first chunk is ready at once. Returns when each later one was handed over.
pub async fn synthesize(
    speech: &mut Speech,
    reply: &[i16],
    speed: f64,
) -> anyhow::Result<Vec<f64>> {
    let start = tokio::time::Instant::now();
    let mut handoffs = Vec::new();
    for (index, chunk) in reply.chunks(media::TICK_SAMPLES).enumerate() {
        if index > 0 {
            tokio::time::sleep_until(start + media::TICK.mul_f64(index as f64 / speed)).await;
            handoffs.push(media::monotonic_ms());
        }
        speech.write(chunk)?;
    }
    speech.finish()?;
    Ok(handoffs)
}

/// Accept the caller's sessions on the agent's own socket.
async fn listen(
    args: &Args,
    traffic: &Arc<Traffic>,
    outgoing: &origin::Producer,
    incoming: &origin::Producer,
    peers: Peers,
    observed: tokio::sync::watch::Sender<Option<String>>,
) -> anyhow::Result<SocketAddr> {
    let mut config = moq_tokio::listen::Config::default();
    config.bind = Some(moq_tokio::listen::Bind::Addr(args.impairment_endpoint));
    config.tls.generate = vec!["localhost".into()];
    let mut server = config.init(Default::default())?.listen().await?;
    let local = server.local_addr().context("no QUIC socket")?;
    let (traffic, outgoing, incoming) = (traffic.clone(), outgoing.clone(), incoming.clone());
    tokio::spawn(async move {
        for id in 0.. {
            let Ok(request) = server.accept().await else {
                return;
            };
            let remote = request.link().remote;
            let live_remote = request.remote_addr_handle();
            observed.send_replace(Some(request.transport().as_str().to_owned()));
            let request = request
                .with_publisher(&outgoing)
                .with_subscriber(incoming.clone())
                .with_stats(traffic.session());
            let peers = peers.clone();
            tokio::spawn(async move {
                match request.ok().await {
                    Ok(session) => {
                        let id = id.to_string();
                        if let Some(live_remote) = &live_remote {
                            peers.saw(id.clone(), live_remote.get());
                        }
                        let end = loop {
                            tokio::select! {
                                end = session.closed() => break end,
                                () = tokio::time::sleep(TICK) => {
                                    if let Some(live_remote) = &live_remote {
                                        peers.saw(id.clone(), live_remote.get());
                                    }
                                }
                            }
                        };
                        eprintln!("session {id} from {remote:?} ended: {end:?}");
                    }
                    Err(err) => eprintln!("session {id} from {remote:?} refused: {err}"),
                }
            });
        }
    });
    Ok(local)
}

/// Record the caller's sessions as the relay lists them, leaving out the agent's own.
async fn watch(
    relay: Arc<Relay>,
    own: Option<SocketAddr>,
    peers: Peers,
    observed: tokio::sync::watch::Sender<Option<String>>,
) {
    let own = own.map(|addr| addr.to_string());
    while !observed.is_closed() {
        // The relay stops answering only when it is going away, which its sessions report.
        for session in relay.sessions().await.unwrap_or_default() {
            let (Some(id), Some(remote)) = (session["id"].as_str(), session["remote"].as_str())
            else {
                continue;
            };
            if Some(remote) == own.as_deref() || session["stats"] == Value::Null {
                continue;
            }
            if let Ok(remote) = remote.parse() {
                peers.saw(id.to_owned(), remote);
                observed.send_replace(session["transport"].as_str().map(str::to_owned));
            }
        }
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
}
