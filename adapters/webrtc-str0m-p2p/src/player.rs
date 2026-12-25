use super::{media::Speaker, Clock, Result};
use anyhow::{ensure, Context};
use neteq::{AudioFrame, Config, NetEq, Operation, RtpHeader, RtpPacketInfo, SdpAudioFormat};
use serde_json::json;
use std::{
    collections::BTreeMap,
    sync::{Arc, Condvar, Mutex},
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

/// NetEq hands out 10 ms at a time.
const PERIOD: Duration = Duration::from_millis(10);
const FRAME: usize = 480;

/// Which source time plays when, for the pictures to follow.
#[derive(Default)]
pub struct Playing {
    state: Mutex<(Option<(f64, f64)>, bool)>,
    moved: Condvar,
}
impl Playing {
    fn set(&self, source_ms: f64, at: f64) {
        self.state.lock().unwrap().0 = Some((source_ms, at));
        self.moved.notify_one();
    }
    /// Release any waiting video decoder thread during shutdown.
    pub fn stop(&self) {
        self.state.lock().unwrap().1 = true;
        self.moved.notify_all();
    }
    /// Wait until the audio reaches this source time. Before any audio, show at once.
    pub fn wait(&self, source_ms: f64, clock: &Clock) {
        let mut guard = self.state.lock().unwrap();
        while !guard.1 {
            let Some((heard, at)) = guard.0 else {
                break;
            };
            let left = at + source_ms - heard - clock.elapsed();
            if left <= 0. {
                break;
            }
            let left = Duration::from_secs_f64(left / 1000.);
            guard = self.moved.wait_timeout(guard, left).unwrap().0;
        }
    }
}

struct State {
    neteq: NetEq,
    stop: bool,
}

/// Audio through the `neteq` crate, unmodified and at its defaults. NetEq decides what to hold,
/// stretch, drop or make up. This passes it packets as they arrive and, like a sound card, takes
/// 10 ms every 10 ms.
pub struct Player {
    state: Arc<Mutex<State>>,
    playing: Arc<Playing>,
    idle: Option<Speaker>,
    thread: Option<JoinHandle<Result<(Speaker, Vec<serde_json::Value>)>>>,
    applied_min_ms: Option<u32>,
    applied_max_ms: Option<u32>,
}

impl Player {
    pub fn new(speaker: Speaker, min_latency_ms: Option<u32>, max_latency_ms: Option<u32>) -> Self {
        let mut config = Config::default();
        if let Some(max_ms) = max_latency_ms.filter(|&ms| ms > 0) {
            config.max_delay_ms = max_ms as i32;
        }
        if let Some(ms) = max_latency_ms.into_iter().chain(min_latency_ms).max() {
            config.max_packets_in_buffer = config
                .max_packets_in_buffer
                .max((ms as usize / 20) * 2 + 50);
        }
        let mut neteq = NetEq::builder(config).build();
        let applied_min_ms = min_latency_ms.and_then(|ms| {
            neteq
                .set_base_minimum_delay_ms(ms as i32)
                .then(|| neteq.get_base_minimum_delay_ms() as u32)
        });
        // NetEq treats 0 as "remove max delay cap", so only positive ceilings are enforced.
        let applied_max_ms = max_latency_ms
            .filter(|&ms| ms > 0)
            .and_then(|ms| neteq.set_maximum_delay(ms as i32).then_some(ms));
        Self {
            state: Arc::new(Mutex::new(State { neteq, stop: false })),
            playing: Arc::default(),
            idle: Some(speaker),
            thread: None,
            applied_min_ms,
            applied_max_ms,
        }
    }
    pub fn applied_bounds(&self) -> (Option<u32>, Option<u32>) {
        (self.applied_min_ms, self.applied_max_ms)
    }
    pub fn playing(&self) -> Arc<Playing> {
        self.playing.clone()
    }
    pub fn insert(&mut self, header: RtpHeader, payload: &[u8]) -> Result<()> {
        let info = RtpPacketInfo::new(&header, None);
        let mut state = self.state.lock().unwrap();
        if let Some(speaker) = self.idle.take() {
            let format = SdpAudioFormat::new("opus", 48000, 2);
            let codecs = BTreeMap::from([(header.payload_type.into(), format)]);
            state.neteq.set_codecs(&codecs);
            let (state, playing) = (self.state.clone(), self.playing.clone());
            self.thread = Some(thread::spawn(move || play(&state, &playing, speaker)));
        }
        Ok(state.neteq.insert_packet(&header, payload, info)?)
    }
    /// Stop playing, and return the capture with NetEq's own account of it.
    pub fn finish(self) -> Result<(Speaker, serde_json::Value)> {
        self.playing.stop();
        self.state.lock().unwrap().stop = true;
        let thread = self.thread.context("no audio to play")?;
        let Ok(played) = thread.join() else {
            anyhow::bail!("audio player panicked");
        };
        let (speaker, operations) = played?;
        let stats = self.state.lock().unwrap().neteq.lifetime_statistics();
        Ok((speaker, json!({"stats": stats, "operations": operations})))
    }
}

fn play(
    state: &Mutex<State>,
    playing: &Playing,
    mut speaker: Speaker,
) -> Result<(Speaker, Vec<serde_json::Value>)> {
    let mut operations = vec![];
    let mut last: Option<Operation> = None;
    let mut frame = AudioFrame::new();
    let mut due = Instant::now();
    loop {
        thread::sleep(due.saturating_duration_since(Instant::now()));
        due += PERIOD;
        let (operation, heard) = {
            let mut state = state.lock().unwrap();
            if state.stop {
                return Ok((speaker, operations));
            }
            state.neteq.get_audio(&mut frame, None)?;
            let heard = state.neteq.playout_timestamp();
            // The frame's own timestamp is its first sample, also while stretching or making it up.
            (state.neteq.last_operation(), heard.map(|_| frame.timestamp))
        };
        ensure!(
            (
                frame.sample_rate_hz,
                frame.num_channels,
                frame.samples_per_channel
            ) == (48000, 1, FRAME),
            "unexpected NetEq output"
        );
        if last != Some(operation) {
            operations.push(json!([speaker.samples(), format!("{operation:?}")]));
            last = Some(operation);
        }
        let at = speaker.hand(frame.data())?;
        if let Some(timestamp) = heard {
            // The source starts at RTP time zero, and stretching can reach just before it.
            playing.set(f64::from(timestamp as i32) / 48., at);
        }
    }
}

/// Pictures must follow the audio NetEq really plays, through a stall it fills and catches up from.
/// They must keep moving once no more audio comes, or the capture would never end.
#[test]
fn pictures_follow_the_audio() {
    extern "C" {
        fn start_encoders(rate: i32) -> bool;
        fn encode_audio(pcm: *const i16, out: *mut u8, len: i32) -> i32;
        fn close_encoders();
    }
    const BURST: usize = 9600;
    // A loud 2 ms burst every 200 ms marks source time inside a quiet tone.
    let packets: Vec<Vec<u8>> = {
        let _codecs = super::media::CODECS.lock().unwrap();
        assert!(unsafe { start_encoders(4000) });
        let packets = (0..120)
            .map(|packet| {
                let pcm: Vec<i16> = (packet * 960..(packet + 1) * 960)
                    .map(|i| {
                        let quiet = 600. * (i as f64 * 0.0288).sin();
                        let loud = 15000. * (i as f64 * 0.4).sin();
                        (if i % BURST < 96 { quiet + loud } else { quiet }) as i16
                    })
                    .collect();
                let mut data = vec![0; 4000];
                // SAFETY: the encoder reads 960 samples and gets the output's capacity.
                let len = unsafe { encode_audio(pcm.as_ptr(), data.as_mut_ptr(), 4000) };
                data.truncate(len as usize);
                data
            })
            .collect();
        unsafe { close_encoders() };
        packets
    };
    let path = std::env::temp_dir().join(format!("str0m-neteq-{}.wav", std::process::id()));
    let clock = Clock::now().unwrap();
    let mut player = Player::new(Speaker::create(&path, clock).unwrap(), None, None);
    let playing = player.playing();
    let start = Instant::now();
    let pictures = thread::spawn(move || {
        thread::sleep(Duration::from_millis(100));
        (1..14)
            .map(|burst| {
                playing.wait(burst as f64 * 200., &clock);
                clock.elapsed()
            })
            .collect::<Vec<_>>()
    });
    for (i, packet) in packets.iter().enumerate() {
        // Hold back 200 ms of audio, then release it at once.
        let sent = if (50..60).contains(&i) { 60 } else { i };
        let due = start + Duration::from_millis(20 * sent as u64);
        thread::sleep(due.saturating_duration_since(Instant::now()));
        let header = RtpHeader {
            payload_type: 111,
            sequence_number: i as u16,
            timestamp: i as u32 * 960,
            ..Default::default()
        };
        player.insert(header, packet).unwrap();
    }
    let shown = pictures.join().unwrap();
    let (speaker, report) = player.finish().unwrap();
    let blocks = speaker.close().unwrap();
    let pcm: Vec<i16> = hound::WavReader::open(&path)
        .unwrap()
        .samples()
        .map(Result::unwrap)
        .collect();
    std::fs::remove_file(&path).unwrap();
    let heard = |sample: usize| {
        let block = blocks
            .iter()
            .rfind(|b| b["sample"].as_u64().unwrap() <= sample as u64)
            .unwrap();
        block["capture_ms"].as_f64().unwrap()
            + (sample as f64 - block["sample"].as_f64().unwrap()) / 48.
    };
    let loud: Vec<f64> = (0..pcm.len())
        .filter(|&i| {
            pcm[i].abs() > 5000
                && pcm[i.saturating_sub(4800)..i]
                    .iter()
                    .all(|s| s.abs() <= 5000)
        })
        .map(heard)
        .collect();
    // The burst at 1000 ms is in the stall, so skip the one either side of it.
    for (burst, at) in shown
        .iter()
        .enumerate()
        .filter(|(i, _)| *i < 10 && !(3..6).contains(i))
    {
        let nearest = loud
            .iter()
            .map(|b| b - at)
            .min_by(|a, b| a.abs().total_cmp(&b.abs()));
        // Opus itself delays audio by 6.5 ms.
        assert!(
            nearest.unwrap().abs() < 20.,
            "burst {burst}: {nearest:?} {loud:?} {shown:?}"
        );
    }
    assert!(report["stats"]["concealed_samples"].as_u64().unwrap() > 0);
    let operations = report["operations"].to_string();
    assert!(
        operations.contains("Expand") && operations.contains("Accelerate"),
        "{operations}"
    );
    println!("{shown:?}\n{loud:?}\n{operations}");
}
