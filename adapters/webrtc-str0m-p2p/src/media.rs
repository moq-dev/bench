use super::{player::Player, *};
use neteq::RtpHeader;
use std::{
    ffi::{c_char, CStr},
    fs::File,
    io::{BufRead, BufReader, BufWriter, Read, Write},
    os::{fd::RawFd, unix::net::UnixStream},
    path::Path,
    sync::mpsc::{channel, Receiver, Sender, TryRecvError},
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

/// The audio handed to the speaker, and when. One PCM output device plays it at 48 kHz.
pub struct Speaker {
    audio: hound::WavWriter<BufWriter<File>>,
    blocks: Vec<serde_json::Value>,
    end: f64,
    clock: Clock,
}
impl Speaker {
    pub fn create(path: &Path, clock: Clock) -> Result<Self> {
        Ok(Self {
            // Room for any clip, so the disk never holds up the network thread.
            audio: hound::WavWriter::new(
                BufWriter::with_capacity(16 << 20, File::create(path)?),
                SPEC,
            )?,
            blocks: vec![],
            end: 0.,
            clock,
        })
    }
    /// Close the file, and return when each block of samples was handed over.
    pub fn close(self) -> Result<Vec<serde_json::Value>> {
        self.audio.finalize()?;
        Ok(self.blocks)
    }
    pub fn samples(&self) -> u32 {
        self.audio.duration()
    }
    /// Queue samples behind those already handed over, and return when they play.
    pub fn hand(&mut self, pcm: &[i16]) -> Result<f64> {
        let now = self.clock.elapsed();
        if self.blocks.is_empty() || now > self.end {
            self.blocks
                .push(json!({"sample":self.samples(),"capture_ms":now}));
            self.end = now;
        }
        let at = self.end;
        self.end += pcm.len() as f64 / 48.;
        for s in pcm {
            self.audio.write_sample(*s)?;
        }
        Ok(at)
    }
}

enum Audio {
    /// Plays each packet on arrival. str0m has no player.
    Direct(Speaker),
    NetEq(Player),
}

/// Writes the harness's copy of each picture on its own thread, so a slow disk never delays
/// the next picture. The queue holds at most the clip.
struct Recorder {
    pictures: Sender<Vec<u8>>,
    writer: JoinHandle<Result<()>>,
}
impl Recorder {
    fn create(path: &Path) -> Result<Self> {
        let mut file = File::create(path)?;
        let (pictures, queued) = channel::<Vec<u8>>();
        let writer = thread::spawn(move || {
            file.write_all(HEADER.as_bytes())?;
            for raw in queued {
                file.write_all(b"FRAME\n")?;
                file.write_all(&raw)?;
            }
            Ok(())
        });
        Ok(Self { pictures, writer })
    }
    /// Queue a copy without waiting for the disk. `finish` reports a failed write.
    fn write(&self, raw: &[u8]) {
        self.pictures.send(raw.to_vec()).ok();
    }
    fn finish(self) -> Result<()> {
        drop(self.pictures);
        match self.writer.join() {
            Ok(written) => written,
            Err(_) => bail!("video writer panicked"),
        }
    }
}

/// One access unit, and when its picture was taken.
struct Unit {
    source_ms: f64,
    data: Vec<u8>,
}

/// Everything the receiver handed to its display and speaker, on the host's monotonic
/// clock. The runner adds their delay. Video decodes on its own thread, so it never
/// holds up the arrival of Opus packets.
pub struct Sink {
    units: Sender<Unit>,
    video: JoinHandle<Result<Vec<serde_json::Value>>>,
    audio: Audio,
    pub received: usize,
    pub decoder: String,
    pub codecs: [Option<String>; 2],
}
impl Sink {
    pub fn create(
        video: &Path,
        audio: &Path,
        neteq: bool,
        min_latency_ms: Option<u32>,
        max_latency_ms: Option<u32>,
    ) -> Result<Self> {
        let recorder = Recorder::create(video)?;
        let name = unsafe { start_decoders() };
        ensure!(!name.is_null(), "decoder setup failed");
        let decoder = unsafe { CStr::from_ptr(name) }.to_str()?.to_owned();
        let clock = Clock::now()?;
        let speaker = Speaker::create(audio, clock)?;
        let audio = if neteq {
            Audio::NetEq(Player::new(speaker, min_latency_ms, max_latency_ms))
        } else {
            Audio::Direct(speaker)
        };
        let playing = match &audio {
            Audio::NetEq(player) => Some(player.playing()),
            Audio::Direct(_) => None,
        };
        let (units, arrived) = channel::<Unit>();
        let video = thread::spawn(move || {
            let mut raw = vec![0; FRAME];
            let mut shown = vec![];
            for unit in arrived {
                if let Some([width, height]) = decode(&unit.data, &mut raw)? {
                    if let Some(playing) = &playing {
                        playing.wait(unit.source_ms, &clock);
                    }
                    shown.push(json!({"capture_ms":clock.elapsed(),"width":width,"height":height}));
                    recorder.write(&raw);
                }
            }
            recorder.finish()?;
            Ok(shown)
        });
        Ok(Self {
            units,
            video,
            audio,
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
                match &mut self.audio {
                    Audio::Direct(speaker) => {
                        let mut pcm = [0i16; 960];
                        let len = d.data.len().try_into()?;
                        ensure!(
                            unsafe { decode_audio(d.data.as_ptr(), len, pcm.as_mut_ptr()) } == 960
                        );
                        speaker.hand(&pcm)?;
                    }
                    Audio::NetEq(player) => {
                        // An Opus frame is always one packet.
                        let header = RtpHeader {
                            payload_type: *d.pt,
                            sequence_number: **d.seq_range.start() as u16,
                            timestamp: d.time.numer() as u32,
                            ..Default::default()
                        };
                        player.insert(header, &d.data)?;
                    }
                }
                self.codecs[0] = Some(format!("{codec:?}").to_lowercase());
            }
            Codec::H264 if Some(d.mid) == mids[1] => {
                // Loss can remove the SPS/PPS even when RTP identifies the codec.
                self.codecs[1] = Some(format!("{codec:?}").to_lowercase());
                // A failed decode ends the thread. `finish` reports why.
                let unit = Unit {
                    source_ms: d.time.as_seconds() * 1000.,
                    data: d.data.to_vec(),
                };
                self.units.send(unit).ok();
            }
            _ => bail!("unexpected received media"),
        };
        Ok(())
    }
    pub fn applied_bounds(&self) -> (Option<u32>, Option<u32>) {
        match &self.audio {
            Audio::NetEq(player) => player.applied_bounds(),
            Audio::Direct(_) => (None, None),
        }
    }
    /// Close the capture. Return its timestamps on the sender's origin, and what a player reports.
    pub fn finish(self, origin: &serde_json::Value) -> Result<(String, Option<serde_json::Value>)> {
        drop(self.units);
        // Stop NetEq and unblock any video thread waiting on audio playout before joining video.
        let (speaker, playout) = match self.audio {
            Audio::Direct(speaker) => (speaker, None),
            Audio::NetEq(player) => {
                let (speaker, playout) = player.finish()?;
                (speaker, Some(playout))
            }
        };
        let shown = match self.video.join() {
            Ok(shown) => shown?,
            Err(_) => bail!("video decoder panicked"),
        };
        let blocks = speaker.close()?;
        unsafe { close_decoders() };
        let log = json!({"origin_ms":origin,"video":shown,"audio":blocks});
        Ok((log.to_string(), playout))
    }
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
pub static CODECS: std::sync::Mutex<()> = std::sync::Mutex::new(());

/// Nothing reads the pipe until every picture is queued, so a write that waited would hang.
#[test]
fn a_stuck_disk_does_not_hold_up_pictures() {
    let path = std::env::temp_dir().join(format!("str0m-stuck-disk-{}", std::process::id()));
    let name = std::ffi::CString::new(path.to_str().unwrap()).unwrap();
    // SAFETY: `name` is a valid C string.
    assert_eq!(unsafe { libc::mkfifo(name.as_ptr(), 0o600) }, 0);
    let mut pipe = File::options().read(true).write(true).open(&path).unwrap();
    let recorder = Recorder::create(&path).unwrap();
    std::fs::remove_file(&path).unwrap();
    for i in 0..3 {
        recorder.write(&vec![i; FRAME]);
    }
    let mut header = vec![0; HEADER.len()];
    pipe.read_exact(&mut header).unwrap();
    assert_eq!(header, HEADER.as_bytes());
    for i in 0..3 {
        let mut frame = vec![0; 6 + FRAME];
        pipe.read_exact(&mut frame).unwrap();
        assert!(frame[..6] == *b"FRAME\n" && frame[6..].iter().all(|b| *b == i));
    }
    recorder.finish().unwrap();
}

/// The runner delays every native row, so a stamp must be the hand-off itself.
#[test]
fn stamps_are_the_hand_off() {
    let _codecs = CODECS.lock().unwrap();
    assert!(unsafe { start_encoders(4000) });
    let dir = std::env::temp_dir().join(format!("str0m-hand-off-{}", std::process::id()));
    std::fs::create_dir(&dir).unwrap();
    let mut sink = Sink::create(
        &dir.join("video.y4m"),
        &dir.join("audio.wav"),
        false,
        None,
        None,
    )
    .unwrap();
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

    let Audio::Direct(speaker) = &sink.audio else {
        panic!("the bare row plays on arrival");
    };
    let clock = speaker.clock;
    let before = clock.elapsed();
    let audio = media(Codec::Opus, mids[0], &packet[..len as usize]);
    sink.receive(audio, mids.map(Some)).unwrap();
    let played = clock.elapsed();
    let video = media(Codec::H264, mids[1], unit);
    sink.receive(video, mids.map(Some)).unwrap();
    let log: serde_json::Value = serde_json::from_str(&sink.finish(&json!(0)).unwrap().0).unwrap();
    let shown = clock.elapsed();
    unsafe { close_encoders() };
    std::fs::remove_dir_all(dir).unwrap();
    let at = |track: &str| log[track][0]["capture_ms"].as_f64().unwrap();
    assert!((before..=played).contains(&at("audio")));
    assert!((played..=shown).contains(&at("video")));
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
