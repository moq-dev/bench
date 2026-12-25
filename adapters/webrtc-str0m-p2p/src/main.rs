mod budget;
mod control;
mod media;
mod player;
use anyhow::{bail, ensure, Context, Result};
use budget::Sent;
use clap::{Parser, ValueEnum};
use control::{Clock, Control, POLL};
use media::{Sink, Source};
use serde_json::json;
use std::{
    net::{IpAddr, UdpSocket},
    os::fd::{AsRawFd, RawFd},
    path::PathBuf,
    sync::Arc,
    time::{Duration, Instant},
};
use str0m::{
    bwe::{Bitrate, BweKind},
    change::{SdpAnswer, SdpOffer},
    format::Codec,
    media::{Direction, Frequency, KeyframeRequestKind, MediaKind, MediaTime, Mid},
    net::{Protocol, Receive},
    Candidate, Event, Input, Output, Rtc, RtcConfig,
};

// Upper calibration point from runner.calibrate, including 64 kb/s Opus.
const INITIAL: i32 = 4064;
const KINDS: [MediaKind; 2] = [MediaKind::Audio, MediaKind::Video];

#[derive(Clone, Copy, PartialEq, ValueEnum)]
enum Role {
    Impaired,
    Peer,
}
#[derive(Clone, Copy, PartialEq, ValueEnum)]
enum Mode {
    Sender,
    Receiver,
}
/// The rows this program runs. They differ only in what plays the audio, and in pictures waiting for it.
#[derive(Clone, Copy, PartialEq, ValueEnum)]
enum Row {
    #[value(name = "webrtc-str0m-p2p")]
    Bare,
    #[value(name = "webrtc-str0m-neteq-p2p")]
    NetEq,
}
#[derive(Parser)]
struct Args {
    #[arg(long, value_enum, default_value = "webrtc-str0m-p2p")]
    adapter: Row,
    /// Which end of the veth this process holds.
    #[arg(long)]
    role: Role,
    /// Whether the impaired role sends or receives.
    #[arg(long)]
    mode: Mode,
    #[arg(long)]
    local_ip: IpAddr,
    #[arg(long)]
    peer_ip: IpAddr,
    #[arg(long)]
    control_dir: PathBuf,
    #[arg(long, requires = "input_audio")]
    input_video: Option<PathBuf>,
    #[arg(long)]
    input_audio: Option<PathBuf>,
    #[arg(long, requires_all = ["output_audio", "timestamps_out"])]
    output_video: Option<PathBuf>,
    #[arg(long)]
    output_audio: Option<PathBuf>,
    #[arg(long)]
    timestamps_out: Option<PathBuf>,
    #[arg(long)]
    manifest_out: PathBuf,
    #[arg(long)]
    min_latency_ms: Option<u32>,
    #[arg(long)]
    max_latency_ms: Option<u32>,
}
fn duration(sample: usize) -> Duration {
    Duration::from_secs_f64(sample as f64 / 48000.)
}

/// Wait for a datagram or an encoded frame until `wake`, and report a datagram. str0m paces each packet by its own deadline,
/// so millisecond timers (tokio, epoll) would queue video behind the pacer.
fn readable(socket: &UdpSocket, frame: Option<RawFd>, wake: Instant) -> Result<bool> {
    let left = wake.saturating_duration_since(Instant::now());
    let timeout = libc::timespec {
        tv_sec: left.as_secs() as _,
        tv_nsec: left.subsec_nanos() as _,
    };
    // The kernel skips a negative descriptor.
    let mut fds = [socket.as_raw_fd(), frame.unwrap_or(-1)].map(|fd| libc::pollfd {
        fd,
        events: libc::POLLIN,
        revents: 0,
    });
    // SAFETY: two valid pollfds, a valid timespec, and no signal mask.
    match unsafe { libc::ppoll(fds.as_mut_ptr(), 2, &timeout, std::ptr::null()) } {
        -1 => Err(std::io::Error::last_os_error().into()),
        _ => Ok(fds[0].revents != 0),
    }
}

fn main() -> Result<()> {
    let args = Args::parse();
    let offering = args.role == Role::Impaired;
    let mut source = match (&args.input_video, &args.input_audio) {
        (Some(video), Some(audio)) => Some(Source::open(video, audio)?),
        _ => None,
    };
    let mut sink = match (&args.output_video, &args.output_audio) {
        (Some(video), Some(audio)) => Some(Sink::create(
            video,
            audio,
            args.adapter == Row::NetEq,
            args.min_latency_ms,
            args.max_latency_ms,
        )?),
        _ => None,
    };
    let sending = offering == (args.mode == Mode::Sender);
    ensure!(
        source.is_some() == sending && sink.is_some() != sending,
        "media paths do not match the role"
    );
    let control = Control(args.control_dir);
    let socket = UdpSocket::bind((args.local_ip, 0))?;
    let local = socket.local_addr()?;
    let start = Instant::now();
    let desired = Bitrate::kbps(INITIAL as u64);
    let mut rtc = RtcConfig::new()
        .set_crypto_provider(Arc::new(rind_str0m::default_provider()))
        .set_stats_interval(Some(Duration::from_millis(100)))
        .clear_codecs()
        .enable_opus(true, false)
        .enable_h264(true)
        // Nothing resends Opus, so holding later packets behind a lost one only delays them.
        // Zero would also play late packets out of order, but NetEq puts them back in order.
        .set_reordering_size_audio(if args.adapter == Row::NetEq { 0 } else { 1 })
        .enable_bwe(sending.then_some(desired))
        .build(start);
    if sending {
        rtc.bwe().set_bitrate(Bitrate::ZERO, desired);
    }
    rtc.add_local_candidate(Candidate::host(local, "udp")?)
        .context("local ICE candidate")?;
    // Only the answerer learns its media from events.
    let mut mids: [Option<Mid>; 2] = [None; 2];
    if offering {
        let mut api = rtc.sdp_api();
        let direction = if sending {
            Direction::SendOnly
        } else {
            Direction::RecvOnly
        };
        mids = KINDS.map(|kind| Some(api.add_media(kind, direction, None, None, None)));
        let (offer, pending) = api.apply().context("offer")?;
        control.write("offer.sdp", &offer.to_sdp_string())?;
        let answer = SdpAnswer::from_sdp_string(&control.wait("answer.sdp")?)?;
        rtc.sdp_api().accept_answer(pending, answer)?;
    } else {
        let offer = SdpOffer::from_sdp_string(&control.wait("offer.sdp")?)?;
        let answer = rtc.sdp_api().accept_offer(offer)?;
        control.write("answer.sdp", &answer.to_sdp_string())?;
    }
    let mut connected = false;
    let mut pair = None;
    let mut origin: Option<Clock> = None;
    let mut sent = false;
    let mut end = None;
    let mut keyframe_requests = 0;
    let mut estimates = Vec::new();
    let mut resends = Sent::default();
    let mut buffer = [0; 65536];
    loop {
        let now = Instant::now();
        let mut wake = now + Duration::from_secs(30);
        rtc.handle_input(Input::Timeout(now))?;
        ensure!(
            connected || now - start < Duration::from_secs(30),
            "ICE/DTLS startup deadline"
        );
        if let Some(source) = &mut source {
            // Both roles must have finished DTLS, or the receiver drops early media.
            if origin.is_none() && connected && control.read("receiving")?.is_some() {
                let clock = Clock::now()?;
                control.write("origin.json", &json!({ "origin_ms": clock.ms }).to_string())?;
                origin = Some(clock);
            }
            if let Some(origin) = origin {
                let [Some(audio), Some(video)] = mids else {
                    bail!("missing negotiated media");
                };
                let estimate = estimates.last().copied().unwrap_or(INITIAL);
                source.rate = (resends.left(estimate, now).min(INITIAL) - 64).max(1);
                source.send(&mut rtc, [audio, video], origin.at)?;
                if let Some(next) = source.next() {
                    wake = origin.at + duration(next);
                } else if !source.done() {
                    wake = now + POLL;
                } else {
                    if !sent {
                        control.write("sent", "")?;
                        sent = true;
                    }
                    // Keep pacing and answering NACKs until the receiver has drained.
                    if control.read("received")?.is_some() {
                        break;
                    }
                    wake = now + POLL;
                }
            } else {
                wake = now + POLL;
            }
        } else if connected {
            if end.is_none() && control.read("sent")?.is_some() {
                // Deepest epoch-1 queue (up to 5.2 s on cellular-deep) plus any configured floor.
                let tail_ms = 6000 + u64::from(args.min_latency_ms.unwrap_or(0));
                end = Some(now + Duration::from_millis(tail_ms));
            }
            wake = end.unwrap_or(now + POLL);
            if now >= wake {
                break;
            }
        }
        loop {
            match rtc.poll_output()? {
                Output::Timeout(at) => {
                    wake = wake.min(at);
                    break;
                }
                Output::Transmit(tx) => {
                    ensure!(tx.proto == Protocol::Udp && tx.destination.ip() == args.peer_ip);
                    socket.send_to(&tx.contents, tx.destination)?;
                    let params = rtc.codec_config().params();
                    let resend = |pt| params.iter().any(|p| p.resend().is_some_and(|r| *r == pt));
                    resends.add(Instant::now(), &tx.contents, resend);
                }
                Output::Event(Event::Connected) => {
                    connected = true;
                    if !sending {
                        control.write("receiving", "")?;
                    }
                }
                Output::Event(Event::MediaAdded(m)) => {
                    let index = KINDS.iter().position(|kind| *kind == m.kind);
                    mids[index.context("unexpected media kind")?] = Some(m.mid);
                }
                Output::Event(Event::PeerStats(s)) => {
                    if let Some(p) = s.selected_candidate_pair {
                        ensure!(
                            p.local.addr == local
                                && p.remote.addr.ip() == args.peer_ip
                                && p.protocol == Protocol::Udp,
                            "unexpected ICE route"
                        );
                        pair = Some(p);
                    }
                }
                Output::Event(Event::MediaData(d)) => {
                    let sink = sink.as_mut().context("media sent to the sender")?;
                    if Some(d.mid) == mids[1] && !d.contiguous && !d.is_keyframe() {
                        rtc.writer(d.mid)
                            .context("video feedback")?
                            .request_keyframe(None, KeyframeRequestKind::Pli)?;
                    }
                    sink.receive(d, mids)?;
                }
                Output::Event(Event::KeyframeRequest(request)) => {
                    ensure!(Some(request.mid) == mids[1]);
                    keyframe_requests += 1;
                    source.as_mut().context("request to receiver")?.force_idr = true;
                }
                Output::Event(Event::MediaEgressStats(s)) => {
                    resends.observe_nacks(Instant::now(), s.nacks);
                }
                Output::Event(Event::EgressBitrateEstimate(BweKind::Twcc { estimate, .. })) => {
                    ensure!(sending, "estimate on receiver");
                    estimates.push(i32::try_from(estimate.as_u64() / 1000)?);
                }
                Output::Event(_) => {}
            }
        }
        if !readable(&socket, source.as_ref().map(Source::ready), wake)? {
            continue;
        }
        let (size, from) = socket.recv_from(&mut buffer)?;
        let rx = Receive::new(Protocol::Udp, from, local, &buffer[..size])?;
        rtc.handle_input(Input::Receive(Instant::now(), rx))?;
    }
    let p = pair.context("missing ICE stats")?;
    let mut manifest = json!({
        "adapter": args.adapter.to_possible_value().unwrap().get_name(),
        "mode": if args.mode == Mode::Sender { "sender" } else { "receiver" },
        "topology": "p2p",
        "transport": format!("webrtc-{:?}", p.protocol).to_lowercase(),
        "ice_pair": {"local": p.local.addr, "remote": p.remote.addr},
        "versions": {"str0m": env!("STR0M_VERSION")},
    });
    if let Some(source) = source {
        ensure!(!estimates.is_empty(), "missing sender TWCC estimate");
        let direction = if offering { "up" } else { "down" };
        manifest["encoded_bytes"] = json!({ direction: source.bytes });
        manifest["encoder"] = source.finish()?.into();
        manifest["keyframe_requests"] = keyframe_requests.into();
        manifest["twcc_kbps"] = estimates.into();
    }
    if let (Some(sink), Some(path)) = (sink, args.timestamps_out) {
        ensure!(
            sink.codecs.iter().all(Option::is_some),
            "missing received media {:?}",
            sink.codecs
        );
        manifest["video_codec"] = json!(sink.codecs[1]);
        manifest["audio_codec"] = json!(sink.codecs[0]);
        manifest["decoder"] = format!("libavcodec/{}", sink.decoder).into();
        manifest["received_bytes"] = sink.received.into();
        let (applied_min_ms, applied_max_ms) = sink.applied_bounds();
        if args.min_latency_ms.is_some() || args.max_latency_ms.is_some() {
            manifest["latency_budget"] = json!({
                "requested_min_ms": args.min_latency_ms,
                "requested_max_ms": args.max_latency_ms,
                "applied_min_ms": applied_min_ms,
                "applied_max_ms": applied_max_ms,
            });
        }
        let origin: serde_json::Value = serde_json::from_str(&control.wait("origin.json")?)?;
        let (timestamps, playout) = sink.finish(&origin["origin_ms"])?;
        std::fs::write(path, timestamps)?;
        if let Some(playout) = playout {
            manifest["playout"] = playout;
            manifest["versions"]["neteq"] = env!("NETEQ_VERSION").into();
            manifest["versions"]["ropus"] = env!("ROPUS_VERSION").into();
        }
    }
    std::fs::write(args.manifest_out, serde_json::to_vec_pretty(&manifest)?)?;
    if !sending {
        control.write("received", "")?;
    }
    Ok(())
}
