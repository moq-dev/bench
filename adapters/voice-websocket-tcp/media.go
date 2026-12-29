package main

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"time"

	"golang.org/x/sys/unix"
)

// now reads the CLOCK_MONOTONIC milliseconds shared with the runner and the peer.
func now() float64 {
	var ts unix.Timespec
	if err := unix.ClockGettime(unix.CLOCK_MONOTONIC, &ts); err != nil {
		panic(err)
	}
	return float64(ts.Nano()) / 1e6
}

func sleepUntil(at float64) {
	time.Sleep(time.Duration((at - now()) * float64(time.Millisecond)))
}

// The harness stamps canonical 48 kHz mono PCM16 WAV.
func wavHeader(size int) []byte {
	h := []byte("RIFF....WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80\xbb\x00\x00\x00\x77\x01\x00\x02\x00\x10\x00data....")
	binary.LittleEndian.PutUint32(h[4:], uint32(36+size))
	binary.LittleEndian.PutUint32(h[40:], uint32(size))
	return h
}

func readWAV(path string) ([]int16, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	size := len(b) - 44
	if size <= 0 || size%2 != 0 || !bytes.Equal(b[:44], wavHeader(size)) {
		return nil, fmt.Errorf("%s: expected canonical 48 kHz mono PCM16 WAV", path)
	}
	pcm := make([]int16, size/2)
	_, err = binary.Decode(b[44:], binary.LittleEndian, pcm)
	return pcm, err
}

// utterance encodes a WAV into 20 ms messages. The zero padding completes the
// last frame and flushes the codec's algorithmic delay.
// It calls wait before encoding each one, until the audio exists.
func utterance(c codec, pcm []int16, wait func(), emit func(index int, data []byte) error) error {
	count := (len(pcm) + c.describe().Delay + samples - 1) / samples
	padded := make([]int16, count*samples)
	copy(padded, pcm)
	for i := range count {
		wait()
		data, err := c.encode(padded[i*samples : (i+1)*samples])
		if err != nil {
			return err
		}
		if err := emit(i, data); err != nil {
			return err
		}
	}
	return nil
}

type block struct {
	Sample int     `json:"sample"`
	At     float64 `json:"capture_ms"`
}

// receipt dates a frame when the connection delivered it, before it waits for its turn to play.
type receipt struct {
	Sample int     `json:"sample"`
	At     float64 `json:"received_ms"`
}

// speaker logs when each frame is handed to a 48 kHz output. Frames go in arrival order and
// a burst waits for the samples already queued. The runner adds the output device's delay.
type speaker struct {
	// From Epoch 4 the harness plays the agent's speech from its receipts.
	receiptsOnly bool

	pcm      []int16
	blocks   []block
	receipts []receipt
	end      float64
}

func (s *speaker) play(pcm []int16, at float64) {
	s.receipts = append(s.receipts, receipt{len(s.pcm), at})
	if s.receiptsOnly {
		s.pcm = append(s.pcm, pcm...)
		return
	}
	// Closer than half a sample is rounding.
	if len(s.blocks) == 0 || at-s.end > 500.0/rate {
		s.end = at
		s.blocks = append(s.blocks, block{len(s.pcm), s.end})
	}
	s.pcm = append(s.pcm, pcm...)
	s.end += float64(len(pcm)) * 1000 / rate
}

// write saves the capture and its clock, which holds whatever else this role logs.
func (s *speaker) write(wav, timestamps string, clock map[string]any) error {
	if len(s.pcm) == 0 {
		return errors.New("no audio received")
	}
	b, err := binary.Append(wavHeader(2*len(s.pcm)), binary.LittleEndian, s.pcm)
	if err != nil {
		return err
	}
	if err := os.WriteFile(wav, b, 0o644); err != nil {
		return err
	}
	if !s.receiptsOnly {
		clock["audio"] = s.blocks
	}
	return writeJSON(timestamps, clock)
}

func writeJSON(path string, v any) error {
	b, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(path, append(b, '\n'), 0o644)
}
