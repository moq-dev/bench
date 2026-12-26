package main

/*
#cgo pkg-config: opus
#include <opus.h>

static int set_bitrate(OpusEncoder *enc, opus_int32 bps) {
    return opus_encoder_ctl(enc, OPUS_SET_BITRATE(bps));
}

static int get_bitrate(OpusEncoder *enc, opus_int32 *bps) {
    return opus_encoder_ctl(enc, OPUS_GET_BITRATE(bps));
}

static int get_application(OpusEncoder *enc, opus_int32 *mode) {
    return opus_encoder_ctl(enc, OPUS_GET_APPLICATION(mode));
}

static int get_lookahead(OpusEncoder *enc, opus_int32 *samples) {
    return opus_encoder_ctl(enc, OPUS_GET_LOOKAHEAD(samples));
}
*/
import "C"

import (
	"encoding/binary"
	"fmt"
	"math"
	"strings"
)

const (
	rate    = 48000
	samples = 960 // 20 ms
	frameMS = 1000 * samples / rate
)

// codec converts 20 ms frames between the 48 kHz WAV boundary and one WebSocket
// message. Encoding and decoding hold separate state and may run concurrently.
type codec interface {
	encode(pcm []int16) ([]byte, error)
	decode(data []byte) ([]int16, error)
	describe() format
}

// format is what the live codec reports about itself.
type format struct {
	Name             string
	Rate             int
	Bitrate          int
	OpusMode         *string // nil for PCM
	Delay            int     // Round-trip algorithmic delay in 48 kHz samples.
	Encoder, Decoder string
	Versions         map[string]string
}

// newCodec opens the codec a WebSocket subprotocol names.
func newCodec(protocol string) (codec, error) {
	switch protocol {
	case opusProtocol:
		return newOpus(32000)
	case pcmProtocol:
		return &pcm16{down: newLowpass(1), up: newLowpass(2)}, nil
	}
	return nil, fmt.Errorf("unsupported subprotocol %q", protocol)
}

type opus struct {
	enc *C.OpusEncoder
	dec *C.OpusDecoder
	fmt format
}

// The process exits after one session, so libopus state is never destroyed. libopus
// recommends the voip application for speech, and the native MoQ rows encode with it too.
func newOpus(bps int) (*opus, error) {
	var code C.int
	c := &opus{enc: C.opus_encoder_create(rate, 1, C.OPUS_APPLICATION_VOIP, &code)}
	if code != C.OPUS_OK {
		return nil, fmt.Errorf("opus encoder: %d", code)
	}
	if c.dec = C.opus_decoder_create(rate, 1, &code); code != C.OPUS_OK {
		return nil, fmt.Errorf("opus decoder: %d", code)
	}
	var bitrate, lookahead C.opus_int32
	if C.set_bitrate(c.enc, C.opus_int32(bps)) != C.OPUS_OK || C.get_bitrate(c.enc, &bitrate) != C.OPUS_OK ||
		C.get_lookahead(c.enc, &lookahead) != C.OPUS_OK {
		return nil, fmt.Errorf("opus rejected %d bps", bps)
	}
	var application C.opus_int32
	if C.get_application(c.enc, &application) != C.OPUS_OK {
		return nil, fmt.Errorf("cannot read Opus application")
	}
	mode := map[C.opus_int32]string{C.OPUS_APPLICATION_VOIP: "voip", C.OPUS_APPLICATION_AUDIO: "audio"}[application]
	if mode == "" {
		return nil, fmt.Errorf("unexpected Opus application %d", application)
	}
	name := C.GoString(C.opus_get_version_string())
	c.fmt = format{Name: "opus", Rate: rate, Bitrate: int(bitrate), OpusMode: &mode, Delay: int(lookahead), Encoder: name, Decoder: name,
		Versions: map[string]string{"libopus": strings.TrimPrefix(name, "libopus ")}}
	return c, nil
}

func (c *opus) encode(pcm []int16) ([]byte, error) {
	// RFC 6716 section 3.2.1 limits a single Opus frame to 1275 bytes.
	out := make([]byte, 1276)
	n := C.opus_encode(c.enc, (*C.opus_int16)(&pcm[0]), samples, (*C.uchar)(&out[0]), C.opus_int32(len(out)))
	if n <= 0 {
		return nil, fmt.Errorf("opus encode: %d", n)
	}
	return out[:n], nil
}

func (c *opus) decode(data []byte) ([]int16, error) {
	if len(data) == 0 {
		return nil, fmt.Errorf("empty Opus message")
	}
	pcm := make([]int16, samples)
	if n := C.opus_decode(c.dec, (*C.uchar)(&data[0]), C.opus_int32(len(data)), (*C.opus_int16)(&pcm[0]), samples, 0); n != samples {
		return nil, fmt.Errorf("opus decode: %d", n)
	}
	return pcm, nil
}

func (c *opus) describe() format { return c.fmt }

const (
	pcmRate = 24000
	taps    = 127
	// Blackman's transition band spans about 11/taps of the sample rate, so
	// 11 kHz -6 dB keeps speech flat below 9 kHz and rejects images past 13 kHz.
	cutoff = 11000
)

// lowpass is a streaming linear-phase FIR at 48 kHz.
type lowpass struct {
	kernel  [taps]float64
	history [taps]float64
}

func newLowpass(gain float64) *lowpass {
	f := &lowpass{}
	var sum float64
	for i := range f.kernel {
		x := float64(i - taps/2)
		w := 2 * math.Pi * float64(i) / (taps - 1)
		h := 2.0 * cutoff / rate
		if x != 0 {
			h = math.Sin(2*math.Pi*cutoff/rate*x) / (math.Pi * x)
		}
		f.kernel[i] = h * (0.42 - 0.5*math.Cos(w) + 0.08*math.Cos(2*w))
		sum += f.kernel[i]
	}
	for i := range f.kernel {
		f.kernel[i] *= gain / sum
	}
	return f
}

func (f *lowpass) push(x float64) (y float64) {
	copy(f.history[1:], f.history[:taps-1])
	f.history[0] = x
	for i, h := range f.kernel {
		y += h * f.history[i]
	}
	return y
}

func clip(x float64) int16 {
	return int16(math.RoundToEven(max(-32768, min(32767, x))))
}

// pcm16 carries raw little-endian 24 kHz samples, resampled only at the WAV edge.
type pcm16 struct{ down, up *lowpass }

func (c *pcm16) encode(pcm []int16) ([]byte, error) {
	out := make([]byte, 0, len(pcm))
	for i, x := range pcm {
		if y := c.down.push(float64(x)); i%2 == 0 {
			out = binary.LittleEndian.AppendUint16(out, uint16(clip(y)))
		}
	}
	return out, nil
}

func (c *pcm16) decode(data []byte) ([]int16, error) {
	if len(data) != samples {
		return nil, fmt.Errorf("expected 20 ms of 24 kHz PCM16, got %d bytes", len(data))
	}
	pcm := make([]int16, 0, samples)
	for i := 0; i < len(data); i += 2 {
		x := float64(int16(binary.LittleEndian.Uint16(data[i:])))
		pcm = append(pcm, clip(c.up.push(x)), clip(c.up.push(0)))
	}
	return pcm, nil
}

func (c *pcm16) describe() format {
	backend := fmt.Sprintf("pcm_s16le %d Hz, %d-tap FIR", pcmRate, taps)
	return format{Name: "pcm16", Rate: pcmRate, Bitrate: 16 * pcmRate, Delay: taps - 1, Encoder: backend, Decoder: backend,
		Versions: map[string]string{}}
}
