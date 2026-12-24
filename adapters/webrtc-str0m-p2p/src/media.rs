use super::*;
use std::{
    ffi::{c_char, CStr},
    fs::File,
    io::{BufRead, BufReader, BufWriter, Read, Write},
    os::{fd::RawFd, unix::net::UnixStream},
    path::Path,
    sync::{
        mpsc::{channel, Receiver, Sender, TryRecvError},
        Condvar, Mutex,
    },
    thread::{self, JoinHandle},
};

const FRAME: usize = 1280 * 720 * 3 / 2;
const SPEC: hound::WavSpec = hound::WavSpec {
    channels: 1,
    sample_rate: 48000,
    bits_per_sample: 16,
    sample_format: hound::SampleFormat::Int,
};
const HEADER: &str = "YUV4MPEG2 W1280 H720 F30:1 Ip A1:1 C420jpeg\n";
extern "C" {
    fn start_encoders(rate: i32) -> bool;
    fn start_decoders() -> *const c_char;
    fn encoder_build() -> i32;
    fn encode_video(raw: *mut u8, pts: i64, rate: i32, force_idr: bool, out: *mut *const u8)
        -> i32;
    fn encode_audio(pcm: *const i16, out: *mut u8, len: i32) -> i32;
    fn decode_video(
        data: *const u8,
        len: i32,
        out: *mut u8,
        capacity: i32,
        size: *mut [i32; 2],
    ) -> i32;
    fn decode_audio(data: *const u8, len: i32, out: *mut i16) -> i32;
    fn close_encoders();
    fn close_decoders();
}

/// Encoder settings for the next frame, read when it is due.
struct Job {
    rate: i32,
    force_idr: bool,
}

/// The stamped clip, encoded as it plays. Video encodes on its own thread, so a
/// slow frame never holds up the Opus packets due meanwhile.
pub struct Source {
    pcm: Vec<i16>,
    v: usize,
    a: usize,
    written: usize,
    jobs: Sender<Job>,
    frames: Receiver<Result<Vec<u8>>>,
    ready: UnixStream,
    encoder: JoinHandle<()>,
    pub force_idr: bool,
    pub rate: i32,
    pub bytes: usize,
}
impl Source {
    pub fn open(video: &Path, audio: &Path) -> Result<Self> {
        let mut input = BufReader::new(File::open(video)?);
        let mut header = String::new();
        input.read_line(&mut header)?;
        ensure!(header == HEADER, "expected epoch 1 Y4M");
        let mut wav = hound::WavReader::open(audio)?;
        ensure!(wav.spec() == SPEC, "expected 48 kHz mono PCM16");
        let pcm = wav.samples().collect::<Result<Vec<i16>, _>>()?;
        ensure!(!pcm.is_empty() && pcm.len() % 4800 == 0);
        ensure!(
            input.get_ref().metadata()?.len() as usize
                == HEADER.len() + pcm.len() / 1600 * (FRAME + 6)
        );
        let rate = INITIAL - 64;
        ensure!(unsafe { start_encoders(rate) }, "encoder setup failed");
        let (jobs, due) = channel::<Job>();
        let (encoded, frames) = channel();
        let (ready, mut wake) = UnixStream::pair()?;
        ready.set_nonblocking(true)?;
        let encoder = thread::spawn(move || {
            let mut raw = vec![0; FRAME];
            for (pts, job) in due.iter().enumerate() {
                let frame = encode(&mut input, &mut raw, pts, job);
                // The RTC thread hung up, which it does only on its own error.
                if encoded.send(frame).is_err() || wake.write_all(&[0]).is_err() {
                    break;
                }
            }
        });
        Ok(Self {
            pcm,
            a: 0,
            v: 0,
            written: 0,
            jobs,
            frames,
            ready,
            encoder,
            force_idr: false,
            rate,
            bytes: 0,
        })
    }
    pub fn next(&self) -> Option<usize> {
        [
            (self.a < self.pcm.len()).then_some(self.a),
            (self.v * 1600 < self.pcm.len()).then_some(self.v * 1600),
        ]
        .into_iter()
        .flatten()
        .min()
    }
    /// Whether every frame has been encoded and handed to str0m.
    pub fn done(&self) -> bool {
        self.next().is_none() && self.written == self.v
    }
    /// Readable once an encoded frame is waiting for `send`.
    pub fn ready(&self) -> RawFd {
        self.ready.as_raw_fd()
    }
    pub fn send(&mut self, rtc: &mut Rtc, mids: [Mid; 2], origin: Instant) -> Result<()> {
        while let Some(sample) = self.next() {
            let at = origin + duration(sample);
            if at > Instant::now() {
                break;
            }
            if sample == self.a {
                let mut data = vec![0; 4000];
                // The input has whole 960-sample blocks, and libopus receives the output capacity.
                let len = unsafe {
                    encode_audio(
                        self.pcm[self.a..self.a + 960].as_ptr(),
                        data.as_mut_ptr(),
                        data.len() as i32,
                    )
                };
                ensure!(len > 0);
                data.truncate(len as usize);
                self.a += 960;
                let time = MediaTime::new(sample as u64, Frequency::FORTY_EIGHT_KHZ);
                self.write(rtc, mids[0], Codec::Opus, at, time, data)?;
            } else {
                self.v += 1;
                let force_idr = std::mem::take(&mut self.force_idr);
                let job = Job {
                    rate: self.rate,
                    force_idr,
                };
                self.jobs.send(job).context("video encoder stopped")?;
            }
        }
        // Clear the wakeups first, so a frame finishing now still leaves one behind.
        while matches!(self.ready.read(&mut [0; 64]), Ok(n) if n > 0) {}
        loop {
            let data = match self.frames.try_recv() {
                Ok(frame) => frame?,
                Err(TryRecvError::Empty) => return Ok(()),
                Err(TryRecvError::Disconnected) => bail!("video encoder stopped"),
            };
            let at = origin + duration(self.written * 1600);
            let time = MediaTime::new(self.written as u64 * 3000, Frequency::NINETY_KHZ);
            self.written += 1;
            self.write(rtc, mids[1], Codec::H264, at, time, data)?;
        }
    }
    fn write(
        &mut self,
        rtc: &mut Rtc,
        mid: Mid,
        codec: Codec,
        at: Instant,
        time: MediaTime,
        data: Vec<u8>,
    ) -> Result<()> {
        let writer = rtc.writer(mid).context("missing writer")?;
        let pt = writer
            .payload_params()
            .find(|p| p.spec().codec == codec)
            .context("missing codec")?
            .pt();
        self.bytes += data.len();
        writer.write(pt, at, time, data)?;
        Ok(())
    }
    /// Close the encoders and name the one that ran.
    pub fn finish(self) -> Result<String> {
        drop(self.jobs);
        ensure!(self.encoder.join().is_ok(), "video encoder panicked");
        unsafe {
            close_encoders();
            Ok(format!("x264 build {}", encoder_build()))
        }
    }
}

/// Encode the next frame of the clip into one Annex B access unit.
fn encode(input: &mut impl Read, raw: &mut [u8], pts: usize, job: Job) -> Result<Vec<u8>> {
    let mut marker = [0; 6];
    input.read_exact(&mut marker)?;
    ensure!(&marker == b"FRAME\n");
    input.read_exact(raw)?;
    let mut ptr = std::ptr::null();
    let size = unsafe {
        encode_video(
            raw.as_mut_ptr(),
            pts as i64,
            job.rate,
            job.force_idr,
            &mut ptr,
        )
    };
    ensure!(size > 0, "x264 failed");
    // x264 owns the contiguous access unit until the next encode.
    Ok(unsafe { std::slice::from_raw_parts(ptr, size as usize) }.to_vec())
}

/// One access unit and when its picture was taken, in source time.
struct Unit {
    source_ms: f64,
    data: Vec<u8>,
}

/// When source time zero plays, for the video thread to follow. None when no audio plays.
#[derive(Default)]
struct AudioClock {
    origin: Mutex<Option<f64>>,
    moved: Condvar,
}
impl AudioClock {
    fn set(&self, origin: Option<f64>) {
        *self.origin.lock().unwrap() = origin;
        self.moved.notify_one();
    }
    /// Wait until audio of this source time plays, or no longer than there is audio.
    fn wait(&self, source_ms: f64, clock: &Clock) {
        let mut origin = self.origin.lock().unwrap();
        while let Some(at) = *origin {
            let left = at + source_ms - clock.elapsed();
            if left <= 0. {
                break;
            }
            origin = self
                .moved
                .wait_timeout(origin, Duration::from_secs_f64(left / 1000.))
                .unwrap()
                .0;
        }
    }
}

/// Everything the receiver handed to its display and speaker, on the host's monotonic
/// clock. The runner adds their delay. Video decodes on its own thread, so it never
/// holds up the arrival of Opus packets, and shows each picture with its audio.
pub struct Sink {
    units: Sender<Unit>,
    video: JoinHandle<Result<Vec<serde_json::Value>>>,
    audio: hound::WavWriter<BufWriter<File>>,
    blocks: Vec<serde_json::Value>,
    playout: Playout,
    audio_clock: Arc<AudioClock>,
    clock: Clock,
    pub received: usize,
    pub decoder: String,
    pub codecs: [Option<String>; 2],
}
impl Sink {
    pub fn create(video: &Path, audio: &Path) -> Result<Self> {
        let mut video = BufWriter::new(File::create(video)?);
        video.write_all(HEADER.as_bytes())?;
        let name = unsafe { start_decoders() };
        ensure!(!name.is_null(), "decoder setup failed");
        let decoder = unsafe { CStr::from_ptr(name) }.to_str()?.to_owned();
        let clock = Clock::now()?;
        let audio_clock = Arc::new(AudioClock::default());
        let follow = audio_clock.clone();
        let (units, arrived) = channel::<Unit>();
        let video = thread::spawn(move || {
            let mut raw = vec![0; FRAME];
            let mut shown = vec![];
            for unit in arrived {
                if let Some([width, height]) = decode(&unit.data, &mut raw)? {
                    follow.wait(unit.source_ms, &clock);
                    shown.push(json!({"capture_ms":clock.elapsed(),"width":width,"height":height}));
                    video.write_all(b"FRAME\n")?;
                    video.write_all(&raw)?;
                }
            }
            video.flush()?;
            Ok(shown)
        });
        Ok(Self {
            units,
            video,
            audio: hound::WavWriter::create(audio, SPEC)?,
            blocks: vec![],
            playout: Playout::default(),
            audio_clock,
            clock,
            received: 0,
            decoder,
            codecs: [None, None],
        })
    }
    pub fn receive(&mut self, d: str0m::media::MediaData, mids: [Option<Mid>; 2]) -> Result<()> {
        let codec = d.params.spec().codec;
        self.received += d.data.len();
        match codec {
            Codec::Opus if Some(d.mid) == mids[0] => {
                let ticks = d.time.rebase(Frequency::FORTY_EIGHT_KHZ).numer();
                ensure!(ticks % 960 == 0, "Opus timestamp outside source buffers");
                let now = self.clock.elapsed();
                self.play(now)?;
                // The decoder still needs what is not heard.
                for data in self.playout.push(ticks as i64 / 960, d.data.to_vec(), now) {
                    decode_opus(&data)?;
                }
                self.audio_clock.set(self.playout.origin());
                self.codecs[0] = Some(format!("{codec:?}").to_lowercase());
            }
            Codec::H264 if Some(d.mid) == mids[1] => {
                // Loss can remove the SPS/PPS even when RTP identifies the codec.
                self.codecs[1] = Some(format!("{codec:?}").to_lowercase());
                let source_ms = d.time.as_seconds() * 1000.;
                let data = d.data.to_vec();
                // A failed decode ends the thread. `finish` reports why.
                self.units.send(Unit { source_ms, data }).ok();
            }
            _ => bail!("unexpected received media"),
        };
        Ok(())
    }
    /// Play the audio due by now, and return when more is due.
    pub fn tick(&mut self) -> Result<Option<Instant>> {
        self.play(self.clock.elapsed())?;
        Ok(self
            .playout
            .next()
            .map(|at| self.clock.at + Duration::from_secs_f64((at - self.clock.ms) / 1000.)))
    }
    fn play(&mut self, now: f64) -> Result<()> {
        while let Some(heard) = self.playout.pop(now) {
            if heard.fresh {
                self.blocks
                    .push(json!({"sample":self.audio.duration(),"capture_ms":heard.at}));
            }
            for sample in decode_opus(&heard.data)? {
                self.audio.write_sample(sample)?;
            }
        }
        self.audio_clock.set(self.playout.origin());
        Ok(())
    }
    pub fn playout(&self) -> serde_json::Value {
        json!({
            "owner": "adapter",
            "rule": "livekit/media-sdk mixer.go@f4ff9a4 on the RTP timeline",
            "start_ms": START_FRAMES as f64 * FRAME_MS,
            "max_ms": MOST_FRAMES as f64 * FRAME_MS,
            "dropped_packets": self.playout.dropped,
            "late_packets": self.playout.late,
            "refills": self.playout.refills,
        })
    }
    /// Close the capture and return its timestamps on the sender's origin.
    pub fn finish(mut self, origin: &serde_json::Value) -> Result<String> {
        while let Some(at) = self.playout.next() {
            self.play(at)?;
        }
        drop(self.units);
        let shown = match self.video.join() {
            Ok(shown) => shown?,
            Err(_) => bail!("video decoder panicked"),
        };
        self.audio.finalize()?;
        unsafe { close_decoders() };
        Ok(json!({"origin_ms":origin,"video":shown,"audio":self.blocks}).to_string())
    }
}

fn decode_opus(data: &[u8]) -> Result<[i16; 960]> {
    let mut pcm = [0; 960];
    // SAFETY: `data` is valid for its length, and `pcm` has room for the 20 ms frame.
    let decoded = unsafe { decode_audio(data.as_ptr(), data.len().try_into()?, pcm.as_mut_ptr()) };
    ensure!(decoded == 960, "Opus decode failed");
    Ok(pcm)
}

/// Decode one access unit into `raw` and return its size, if it shows a picture.
fn decode(unit: &[u8], raw: &mut [u8]) -> Result<Option<[i32; 2]>> {
    let len = unit.len().try_into()?;
    let mut size = [0; 2];
    let n = unsafe {
        decode_video(
            unit.as_ptr(),
            len,
            raw.as_mut_ptr(),
            FRAME as i32,
            &mut size,
        )
    };
    ensure!(n == 0 || n == FRAME as i32, "video decode failed");
    Ok((n != 0).then_some(size))
}

/// The codecs are process globals, so one test holds them at a time.
#[cfg(test)]
static CODECS: std::sync::Mutex<()> = std::sync::Mutex::new(());

/// The runner delays every native row, so a stamp must be the hand-off itself.
#[test]
fn stamps_are_the_hand_off() {
    let _codecs = CODECS.lock().unwrap();
    assert!(unsafe { start_encoders(4000) });
    let dir = std::env::temp_dir().join(format!("str0m-hand-off-{}", std::process::id()));
    std::fs::create_dir(&dir).unwrap();
    let mut sink = Sink::create(&dir.join("video.y4m"), &dir.join("audio.wav")).unwrap();
    let rtc = RtcConfig::new()
        .set_crypto_provider(Arc::new(rind_str0m::default_provider()))
        .clear_codecs()
        .enable_opus(true, false)
        .enable_h264(true)
        .build(Instant::now());
    let mids = [Mid::from("a"), Mid::from("v")];
    let media = |codec, mid, data: &[u8]| {
        let params = *rtc
            .codec_config()
            .find(|p| p.spec().codec == codec)
            .unwrap();
        str0m::media::MediaData {
            mid,
            pt: params.pt(),
            rid: None,
            params,
            time: MediaTime::ZERO,
            network_time: Instant::now(),
            seq_range: 0.into()..=0.into(),
            contiguous: true,
            data: data.into(),
            ext_vals: Default::default(),
            codec_extra: str0m::format::CodecExtra::None,
            last_sender_info: None,
            audio_start_of_talk_spurt: false,
        }
    };
    let mut packet = vec![0; 4000];
    let len = unsafe { encode_audio([0; 960].as_ptr(), packet.as_mut_ptr(), 4000) };
    let mut raw = vec![128; FRAME];
    let mut unit = std::ptr::null();
    let size = unsafe { encode_video(raw.as_mut_ptr(), 0, 4000, true, &mut unit) };
    let unit = unsafe { std::slice::from_raw_parts(unit, size as usize) };

    let clock = sink.clock;
    let before = clock.elapsed();
    let audio = media(Codec::Opus, mids[0], &packet[..len as usize]);
    sink.receive(audio, mids.map(Some)).unwrap();
    let played = clock.elapsed();
    let video = media(Codec::H264, mids[1], unit);
    sink.receive(video, mids.map(Some)).unwrap();
    while let Some(due) = sink.tick().unwrap() {
        thread::sleep(due.saturating_duration_since(Instant::now()));
    }
    let log: serde_json::Value = serde_json::from_str(&sink.finish(&json!(0)).unwrap()).unwrap();
    let shown = clock.elapsed();
    unsafe { close_encoders() };
    std::fs::remove_dir_all(dir).unwrap();
    let at = |track: &str| log[track][0]["capture_ms"].as_f64().unwrap();
    // Both are due 60 ms after the packet arrived.
    assert!((before + 60.0..=played + 60.0).contains(&at("audio")));
    assert!((at("audio")..=shown).contains(&at("video")));
}

#[test]
fn round_trip_across_live_reconfiguration() {
    let _codecs = CODECS.lock().unwrap();
    // Exercise the native buffer boundary, including live bitrate changes.
    unsafe {
        assert!(start_encoders(4000));
        assert!(!start_decoders().is_null());
        let mut decoded = vec![0; FRAME];
        let mut raw = vec![128; FRAME];
        for (pts, rate) in [4000, 700, 4000].into_iter().enumerate() {
            let luma = 64;
            raw[..1280 * 720].fill(luma);
            let mut packet = std::ptr::null();
            let n = encode_video(raw.as_mut_ptr(), pts as i64, rate, pts == 2, &mut packet);
            assert!(n > 0);
            let unit = std::slice::from_raw_parts(packet, n as usize);
            // Slices per host core would multiply the packets each frame needs.
            let slices = unit
                .windows(4)
                .filter(|w| w[..3] == [0, 0, 1] && matches!(w[3] & 31, 1 | 5));
            assert_eq!(slices.count(), 1);
            assert_eq!(
                unit.windows(4)
                    .any(|w| w[..3] == [0, 0, 1] && w[3] & 31 == 5),
                pts != 1
            );
            let mut size = [0; 2];
            assert_eq!(
                decode_video(packet, n, decoded.as_mut_ptr(), FRAME as i32, &mut size),
                FRAME as i32
            );
            assert_eq!(size, [1280, 720]);
            assert_eq!(decoded[0], luma);
        }
        let tone = std::array::from_fn::<_, 960, _>(|i| ((i as f32 * 0.1).sin() * 10000.) as i16);
        let mut packet = [0; 4000];
        let n = encode_audio(tone.as_ptr(), packet.as_mut_ptr(), packet.len() as i32);
        assert!(n > 0);
        let mut pcm = [0; 960];
        assert_eq!(decode_audio(packet.as_ptr(), n, pcm.as_mut_ptr()), 960);
        assert!(pcm.iter().any(|v| *v != 0));
        close_encoders();
        close_decoders();
    }
}
