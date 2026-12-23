use super::*;
use std::{
    ffi::{c_char, CStr},
    fs::File,
    io::{BufRead, BufReader, BufWriter, Read},
};

const FRAME: usize = 1280 * 720 * 3 / 2;
const HEADER: &str = "YUV4MPEG2 W1280 H720 F30:1 Ip A1:1 C420jpeg\n";
extern "C" {
    fn start_codecs(rate: i32) -> *const c_char;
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
    fn close_codecs();
}

pub struct Media {
    input: BufReader<File>,
    pcm: Vec<i16>,
    raw: Vec<u8>,
    video: BufWriter<File>,
    audio: hound::WavWriter<BufWriter<File>>,
    shown: Vec<serde_json::Value>,
    blocks: Vec<serde_json::Value>,
    audio_end: f64,
    v: usize,
    a: usize,
    pub encoder: String,
    pub force_idr: bool,
    pub rate: i32,
    pub bytes: usize,
    pub received: usize,
    pub decoder: String,
    pub codecs: [Option<String>; 2],
}
impl Media {
    pub fn open(args: &Args) -> Result<Self> {
        let mut input = BufReader::new(File::open(&args.input_video)?);
        let mut header = String::new();
        input.read_line(&mut header)?;
        ensure!(header == HEADER, "expected epoch 1 Y4M");
        let mut wav = hound::WavReader::open(&args.input_audio)?;
        let spec = wav.spec();
        ensure!(
            spec.channels == 1
                && spec.sample_rate == 48000
                && spec.bits_per_sample == 16
                && spec.sample_format == hound::SampleFormat::Int
        );
        let pcm = wav.samples().collect::<Result<Vec<i16>, _>>()?;
        ensure!(!pcm.is_empty() && pcm.len() % 4800 == 0);
        ensure!(
            input.get_ref().metadata()?.len() as usize
                == HEADER.len() + pcm.len() / 1600 * (FRAME + 6)
        );
        let mut video = BufWriter::new(File::create(&args.output_video)?);
        video.write_all(HEADER.as_bytes())?;
        let audio = hound::WavWriter::create(&args.output_audio, spec)?;
        let rate = INITIAL - 64;
        let name = unsafe { start_codecs(rate) };
        ensure!(!name.is_null(), "codec setup failed");
        let decoder = unsafe { CStr::from_ptr(name) }.to_str()?.to_owned();
        Ok(Self {
            input,
            pcm,
            raw: vec![0; FRAME],
            video,
            audio,
            shown: vec![],
            blocks: vec![],
            audio_end: 0.,
            a: 0,
            v: 0,
            encoder: format!("x264 build {}", unsafe { encoder_build() }),
            force_idr: false,
            rate,
            bytes: 0,
            received: 0,
            decoder,
            codecs: [None, None],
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
    pub fn send(&mut self, rtc: &mut Rtc, mids: [Mid; 2], origin: Instant) -> Result<()> {
        while let Some(sample) = self.next() {
            let at = origin + duration(sample);
            if at > Instant::now() {
                break;
            }
            let (idx, codec, time, data) = if sample == self.a {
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
                (
                    0,
                    Codec::Opus,
                    MediaTime::new(sample as u64, Frequency::FORTY_EIGHT_KHZ),
                    data,
                )
            } else {
                let mut marker = [0; 6];
                self.input.read_exact(&mut marker)?;
                ensure!(&marker == b"FRAME\n");
                self.input.read_exact(&mut self.raw)?;
                let mut ptr = std::ptr::null();
                let size = unsafe {
                    encode_video(
                        self.raw.as_mut_ptr(),
                        self.v as i64,
                        self.rate,
                        std::mem::take(&mut self.force_idr),
                        &mut ptr,
                    )
                };
                ensure!(size > 0, "x264 failed");
                // x264 owns the contiguous access unit until the next encode.
                let data = unsafe { std::slice::from_raw_parts(ptr, size as usize) }.to_vec();
                self.v += 1;
                (
                    1,
                    Codec::H264,
                    MediaTime::new((self.v - 1) as u64 * 3000, Frequency::NINETY_KHZ),
                    data,
                )
            };
            let writer = rtc.writer(mids[idx]).context("missing writer")?;
            let pt = writer
                .payload_params()
                .find(|p| p.spec().codec == codec)
                .context("missing codec")?
                .pt();
            self.bytes += data.len();
            writer.write(pt, at, time, data)?;
        }
        Ok(())
    }
    pub fn receive(
        &mut self,
        d: str0m::media::MediaData,
        mids: [Mid; 2],
        origin: Instant,
    ) -> Result<()> {
        let codec = d.params.spec().codec;
        let len = d.data.len().try_into()?;
        self.received += d.data.len();
        let ms = || origin.elapsed().as_secs_f64() * 1000.;
        match codec {
            Codec::Opus if d.mid == mids[0] => {
                let mut pcm = [0i16; 960];
                ensure!(unsafe { decode_audio(d.data.as_ptr(), len, pcm.as_mut_ptr()) } == 960);
                let now = ms();
                // A single PCM output device serializes queued buffers at 48 kHz.
                if self.blocks.is_empty() || now > self.audio_end {
                    self.blocks
                        .push(json!({"sample":self.audio.duration(),"capture_ms":now}));
                    self.audio_end = now;
                }
                self.audio_end += 20.;
                for s in pcm {
                    self.audio.write_sample(s)?;
                }
                self.codecs[0] = Some(format!("{codec:?}").to_lowercase());
            }
            Codec::H264 if d.mid == mids[1] => {
                // Loss can remove the SPS/PPS even when RTP identifies the codec.
                self.codecs[1] = Some(format!("{codec:?}").to_lowercase());
                let mut size = [0; 2];
                let n = unsafe {
                    decode_video(
                        d.data.as_ptr(),
                        len,
                        self.raw.as_mut_ptr(),
                        FRAME as i32,
                        &mut size,
                    )
                };
                if n == 0 {
                    return Ok(());
                }
                ensure!(n == FRAME as i32, "video decode failed");
                let [width, height] = size;
                self.shown
                    .push(json!({"capture_ms":ms(),"width":width,"height":height}));
                self.video.write_all(b"FRAME\n")?;
                self.video.write_all(&self.raw)?;
            }
            _ => bail!("unexpected received media"),
        };
        Ok(())
    }
    pub fn finish(mut self, args: &Args) -> Result<()> {
        self.video.flush()?;
        self.audio.finalize()?;
        unsafe { close_codecs() };
        std::fs::write(
            &args.timestamps_out,
            json!({"origin_ms":0,"video":self.shown,"audio":self.blocks}).to_string(),
        )?;
        Ok(())
    }
}

#[test]
fn round_trip_across_live_reconfiguration() {
    // Exercise the native buffer boundary, including live bitrate changes.
    unsafe {
        assert!(!start_codecs(4000).is_null());
        let mut decoded = vec![0; FRAME];
        let mut raw = vec![128; FRAME];
        for (pts, rate) in [4000, 700, 4000].into_iter().enumerate() {
            let luma = 64;
            raw[..1280 * 720].fill(luma);
            let mut packet = std::ptr::null();
            let n = encode_video(raw.as_mut_ptr(), pts as i64, rate, pts == 2, &mut packet);
            assert!(n > 0);
            let unit = std::slice::from_raw_parts(packet, n as usize);
            assert_eq!(
                unit.windows(4)
                    .any(|w| w[..3] == [0, 0, 1] && w[3] & 31 == 5),
                pts != 1
            );
            let mut size = [0; 2];
            assert_eq!(
                decode_video(
                    packet,
                    n,
                    decoded.as_mut_ptr(),
                    FRAME as i32,
                    &mut size
                ),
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
        close_codecs();
    }
}
