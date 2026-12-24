package main

import (
	"bytes"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"os"
	"time"

	"github.com/pion/webrtc/v4"
	"github.com/pion/webrtc/v4/pkg/media"
)

const (
	width      = 1280
	height     = 720
	frameBytes = width * height * 3 / 2
	fps        = 30
	rate       = 48000
	samples    = 960
	// Pion has no encoder, so these are the runner's shared demand.
	videoRate = 4000000
	opusRate  = 64000
	y4m       = "YUV4MPEG2 W1280 H720 F30:1 Ip A1:1 C420jpeg\n"
	marker    = "FRAME\n"
)

// The harness stamps canonical mono PCM16 WAV and fixed-size 720p30 frames.
func wavHeader(n int) []byte {
	h := []byte("RIFF....WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80\xbb\x00\x00\x00\x77\x01\x00\x02\x00\x10\x00data....")
	binary.LittleEndian.PutUint32(h[4:], uint32(36+n))
	binary.LittleEndian.PutUint32(h[40:], uint32(n))
	return h
}

func expect(r io.Reader, want []byte) error {
	got := make([]byte, len(want))
	if _, err := io.ReadFull(r, got); err != nil {
		return err
	}
	if !bytes.Equal(got, want) {
		return errors.New("expected stamped 720p30 Y4M and 48 kHz mono PCM16 WAV")
	}
	return nil
}

type stream struct {
	input          *os.File
	output         *recorder
	track          *webrtc.TrackLocalStaticSample
	codec          webrtc.RTPCodecParameters
	count          int
	sent, received int
	negotiated     string
	start          uint32
}

func (s *stream) source(path string, codec webrtc.RTPCodecParameters) (err error) {
	s.codec = codec
	if s.input, err = os.Open(path); err != nil {
		return err
	}
	info, err := s.input.Stat()
	if err != nil {
		return err
	}
	size := int(info.Size())
	header, unit := wavHeader(size-44), samples*2
	if codec.MimeType == webrtc.MimeTypeH264 {
		header, unit = []byte(y4m), frameBytes+len(marker)
	}
	if size <= len(header) || (size-len(header))%unit != 0 {
		return fmt.Errorf("incomplete stamped input %s", path)
	}
	s.count = (size - len(header)) / unit
	return expect(s.input, header)
}

func (s *stream) sink(path string, codec webrtc.RTPCodecParameters) error {
	s.codec = codec
	file, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0644)
	if err != nil {
		return err
	}
	s.output = newRecorder(file)
	header := wavHeader(0)
	if codec.MimeType == webrtc.MimeTypeH264 {
		header = []byte(y4m)
	}
	s.output.write(header)
	return nil
}

func (s *stream) close() error {
	var err error
	if s.input != nil {
		err = s.input.Close()
	}
	if s.output != nil {
		err = errors.Join(err, s.output.close())
	}
	return err
}

func (s *stream) play(origin time.Time, encode func([]byte, int) ([]byte, error)) error {
	video := s.codec.MimeType == webrtc.MimeTypeH264
	size, hz := samples*2, rate/samples
	if video {
		size, hz = frameBytes, fps
	}
	raw := make([]byte, size)
	for i := 0; i < s.count; i++ {
		if video {
			if err := expect(s.input, []byte(marker)); err != nil {
				return err
			}
		}
		if _, err := io.ReadFull(s.input, raw); err != nil {
			return err
		}
		time.Sleep(time.Until(origin.Add(time.Duration(i) * time.Second / time.Duration(hz))))
		data, err := encode(raw, i)
		if err != nil {
			return err
		}
		// Pion truncates durations to RTP ticks. Round up so 30 fps advances exactly 3000.
		duration := (time.Second + time.Duration(hz) - 1) / time.Duration(hz)
		if err = s.track.WriteSample(media.Sample{Data: data, Duration: duration}); err != nil {
			return err
		}
		s.sent += len(data)
	}
	return nil
}
