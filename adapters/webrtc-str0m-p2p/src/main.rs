mod media;
use anyhow::{bail, ensure, Context, Result};
use clap::Parser;
use serde_json::json;
use std::{
    io::{self, Write},
    net::SocketAddr,
    path::PathBuf,
    sync::Arc,
    time::{Duration, Instant},
};
use str0m::{
    bwe::{Bitrate, BweKind},
    format::Codec,
    media::{Direction, Frequency, KeyframeRequestKind, MediaKind, MediaTime, Mid},
    net::{Protocol, Receive},
    Candidate, Event, Input, Output, Rtc, RtcConfig,
};
use tokio::net::UdpSocket;

// Upper calibration point from runner.calibrate, including 64 kb/s Opus.
const INITIAL: i32 = 4064;
#[derive(Parser)]
struct Args {
    #[arg(long,value_parser=["sender","receiver"])]
    mode: String,
    #[arg(long)]
    input_video: PathBuf,
    #[arg(long)]
    input_audio: PathBuf,
    #[arg(long)]
    output_video: PathBuf,
    #[arg(long)]
    output_audio: PathBuf,
    #[arg(long)]
    timestamps_out: PathBuf,
    #[arg(long)]
    manifest_out: PathBuf,
    #[arg(long)]
    shaper_addr: String,
}
fn duration(sample: usize) -> Duration {
    Duration::from_secs_f64(sample as f64 / 48000.)
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let args = Args::parse();
    ensure!(args.shaper_addr == "-");
    let mut media = media::Media::open(&args)?;
    let target = UdpSocket::bind("127.0.0.1:0").await?;
    let client = UdpSocket::bind("127.0.0.1:0").await?;
    let local = client.local_addr()?;
    println!("{}", target.local_addr()?);
    io::stdout().flush()?;
    let mut line = String::new();
    io::stdin().read_line(&mut line)?;
    let shaper: SocketAddr = line.trim().parse()?;
    ensure!(shaper.ip() == std::net::Ipv4Addr::new(127, 0, 0, 2) && shaper.port() != 0);
    client.connect(shaper).await?;
    let sender = usize::from(args.mode == "receiver");
    let start = Instant::now();
    let desired = Bitrate::kbps(INITIAL as u64);
    let config = RtcConfig::new()
        .set_crypto_provider(Arc::new(rind_str0m::default_provider()))
        .set_stats_interval(Some(Duration::from_secs(1)))
        .clear_codecs()
        .enable_opus(true, false)
        .enable_h264(true);
    let mut peers = [0, 1].map(|i| {
        config
            .clone()
            .enable_bwe((i == sender).then_some(desired))
            .build(start)
    });
    peers[sender].bwe().set_bitrate(Bitrate::ZERO, desired);
    peers[1]
        .add_local_candidate(Candidate::host(shaper, "udp")?)
        .context("target ICE")?;
    let mut api = peers[0].sdp_api();
    let dir = if sender == 0 {
        Direction::SendOnly
    } else {
        Direction::RecvOnly
    };
    let mids =
        [MediaKind::Audio, MediaKind::Video].map(|k| api.add_media(k, dir, None, None, None));
    let (offer, pending) = api.apply().context("offer")?;
    // Withhold the client candidate so the target learns only the proxy's socket.
    peers[0]
        .add_local_candidate(Candidate::host(local, "udp")?)
        .context("client ICE")?;
    let answer = peers[1].sdp_api().accept_offer(offer)?;
    peers[0].sdp_api().accept_answer(pending, answer)?;
    let sockets = [client, target];
    let mut connected = [false; 2];
    let mut pair = None;
    let mut proxy = None;
    let mut origin = None;
    let mut end = None;
    let mut keyframe_requests = 0;
    let mut estimates = Vec::new();
    let mut left = [0; 65536];
    let mut right = [0; 65536];
    loop {
        let now = Instant::now();
        let mut wake = end.unwrap_or(now + Duration::from_secs(30));
        if let Some(until) = end {
            if now >= until {
                break;
            }
        }
        if origin.is_none() {
            ensure!(
                now - start < Duration::from_secs(30),
                "ICE/DTLS startup deadline"
            );
            if connected == [true, true] {
                origin = Some(now);
            }
        }
        for rtc in &mut peers {
            rtc.handle_input(Input::Timeout(now))?;
        }
        if let Some(t) = origin {
            media.send(&mut peers[sender], mids, t)?;
            if let Some(next) = media.next() {
                wake = wake.min(t + duration(next));
            } else {
                // Deepest epoch-1 queue plus the upstream shaper test's retransmit tail.
                wake = wake.min(*end.get_or_insert(now + Duration::from_secs(3)));
            }
        }
        for (i, rtc) in peers.iter_mut().enumerate() {
            loop {
                match rtc.poll_output()? {
                    Output::Timeout(at) => {
                        wake = wake.min(at);
                        break;
                    }
                    Output::Transmit(tx) => {
                        ensure!(tx.proto == Protocol::Udp);
                        if i == 0 {
                            ensure!(tx.destination == shaper);
                            sockets[i].send(&tx.contents).await?;
                        } else {
                            ensure!(Some(tx.destination) == proxy);
                            sockets[i].send_to(&tx.contents, tx.destination).await?;
                        }
                    }
                    Output::Event(Event::Connected) => connected[i] = true,
                    Output::Event(Event::PeerStats(s)) if i == 0 => {
                        if let Some(p) = s.selected_candidate_pair {
                            ensure!(
                                p.local.addr == local
                                    && p.remote.addr == shaper
                                    && p.protocol == Protocol::Udp
                            );
                            pair = Some(p);
                        }
                    }
                    Output::Event(Event::MediaData(d)) => {
                        ensure!(i != sender);
                        if d.mid == mids[1] && !d.contiguous && !d.is_keyframe() {
                            rtc.writer(d.mid)
                                .context("video feedback")?
                                .request_keyframe(None, KeyframeRequestKind::Pli)?;
                        }
                        media.receive(d, mids, origin.context("early media")?)?;
                    }
                    Output::Event(Event::KeyframeRequest(request)) => {
                        ensure!(i == sender && request.mid == mids[1]);
                        keyframe_requests += 1;
                        media.force_idr = true;
                    }
                    Output::Event(Event::EgressBitrateEstimate(BweKind::Twcc {
                        estimate, ..
                    })) if i == sender => {
                        let kbps = (estimate.as_u64() / 1000).min(INITIAL as u64) as i32;
                        media.rate = (kbps - 64).max(1);
                        estimates.push(kbps);
                    }
                    Output::Event(_) => {}
                }
            }
        }
        let (idx, src, data) = tokio::select! {
            r = sockets[0].recv_from(&mut left) => {
                let (n, src) = r?;
                (0, src, &left[..n])
            }
            r = sockets[1].recv_from(&mut right) => {
                let (n, src) = r?;
                (1, src, &right[..n])
            }
            _ = tokio::time::sleep_until(wake.into()) => continue,
        };
        if idx == 1 {
            ensure!(src.ip().is_loopback() && src != local && src == *proxy.get_or_insert(src));
        }
        let rx = Receive::new(Protocol::Udp, src, [local, shaper][idx], data)?;
        peers[idx].handle_input(Input::Receive(Instant::now(), rx))?;
    }
    let p = pair.context("missing ICE stats")?;
    ensure!(!estimates.is_empty(), "missing sender TWCC estimate");
    ensure!(
        media.codecs.iter().all(Option::is_some),
        "missing received media {:?}",
        media.codecs
    );
    let direction = if sender == 0 { "up" } else { "down" };
    let manifest = json!({
        "adapter": env!("CARGO_PKG_NAME"),
        "mode": args.mode,
        "topology": "p2p",
        "transport": format!("webrtc-{:?}", p.protocol).to_lowercase(),
        "ice_pair": {"local": p.local.addr, "remote": p.remote.addr},
        "video_codec": media.codecs[1],
        "audio_codec": media.codecs[0],
        "encoder": media.encoder,
        "decoder": format!("libavcodec/{}", media.decoder),
        "versions": {"str0m": env!("STR0M_VERSION")},
        "encoded_bytes": {(direction): media.bytes},
        "received_bytes": media.received,
        "keyframe_requests": keyframe_requests,
        "twcc_kbps": estimates
    });
    media.finish(&args)?;
    std::fs::write(args.manifest_out, serde_json::to_vec_pretty(&manifest)?)?;
    Ok(())
}
