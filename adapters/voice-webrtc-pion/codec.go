package main

/*
#cgo pkg-config: opus
#include <opus.h>

static int set_bitrate(OpusEncoder *e, int bps) { return opus_encoder_ctl(e, OPUS_SET_BITRATE(bps)); }
static int get_bitrate(OpusEncoder *e, opus_int32 *bps) { return opus_encoder_ctl(e, OPUS_GET_BITRATE(bps)); }
static int get_rate(OpusEncoder *e, opus_int32 *hz) { return opus_encoder_ctl(e, OPUS_GET_SAMPLE_RATE(hz)); }
static int get_application(OpusEncoder *e, opus_int32 *mode) { return opus_encoder_ctl(e, OPUS_GET_APPLICATION(mode)); }
*/
import "C"

import (
	"errors"
	"fmt"
)

const (
	rate    = 48000
	samples = 960 // One 20 ms frame, the RFC 7587 default packet time.
	// RFC 7587 section 3.1.1 recommends 28 to 40 kbit/s for full-band speech.
	// libwebrtc also defaults to 32 kbit/s for mono Opus.
	opusRate = 32000
)

// Speech uses the voip application, like github.com/pion/mediadevices, LiveKit's Go SDK
// and libwebrtc for mono tracks.
type codec struct {
	enc      *C.OpusEncoder
	dec      *C.OpusDecoder
	// Encoding and decoding run in separate goroutines. Keep their observations
	// separate so concurrent media cannot race on the manifest value.
	encoderChannels int
	channels        int
}

func newCodec() (*codec, error) {
	c := &codec{
		enc: C.opus_encoder_create(rate, 1, C.OPUS_APPLICATION_VOIP, nil),
		dec: C.opus_decoder_create(rate, 1, nil),
	}
	if c.enc == nil || c.dec == nil || C.set_bitrate(c.enc, opusRate) != C.OPUS_OK {
		return nil, errors.New("cannot open Opus")
	}
	return c, nil
}

func (c *codec) encode(pcm []int16) ([]byte, error) {
	// RFC 6716 section 3.2.1 limits a single Opus frame to 1275 bytes.
	out := make([]byte, 1276)
	n := C.opus_encode(c.enc, (*C.opus_int16)(&pcm[0]), samples, (*C.uchar)(&out[0]), C.opus_int32(len(out)))
	if n <= 0 {
		return nil, fmt.Errorf("opus encode failed: %d", n)
	}
	c.encoderChannels = int(C.opus_packet_get_nb_channels((*C.uchar)(&out[0])))
	return out[:n], nil
}

func (c *codec) observedChannels() int {
	if c.channels > 0 {
		return c.channels
	}
	return c.encoderChannels
}

func (c *codec) decode(data []byte) ([]int16, error) {
	if len(data) == 0 {
		return nil, errors.New("empty Opus packet")
	}
	pcm := make([]int16, samples)
	in := (*C.uchar)(&data[0])
	if n := C.opus_decode(c.dec, in, C.opus_int32(len(data)), (*C.opus_int16)(&pcm[0]), samples, 0); n != samples {
		return nil, fmt.Errorf("unexpected Opus decode result: %d", n)
	}
	c.channels = int(C.opus_packet_get_nb_channels(in))
	return pcm, nil
}

// settings reads the running encoder instead of repeating the constants above.
func (c *codec) settings() (bps, hz int, mode string, err error) {
	var b, r, application C.opus_int32
	if C.get_bitrate(c.enc, &b) != C.OPUS_OK || C.get_rate(c.enc, &r) != C.OPUS_OK ||
		C.get_application(c.enc, &application) != C.OPUS_OK {
		return 0, 0, "", errors.New("cannot read Opus settings")
	}
	mode = map[C.opus_int32]string{C.OPUS_APPLICATION_VOIP: "voip", C.OPUS_APPLICATION_AUDIO: "audio"}[application]
	if mode == "" {
		return 0, 0, "", fmt.Errorf("unexpected Opus application %d", application)
	}
	return int(b), int(r), mode, nil
}

func opusVersion() string { return C.GoString(C.opus_get_version_string()) }
