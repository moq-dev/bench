package main

import (
	"encoding/binary"
	"errors"
	"os"
	"slices"
	"time"

	"github.com/pion/rtp"
)

const period = time.Second * samples / rate

type block struct {
	Sample int     `json:"sample"`
	At     float64 `json:"capture_ms"`
}

// receipt dates a packet when the peer connection delivered it, before it waits for its turn to play.
type receipt struct {
	Sample int     `json:"sample"`
	At     float64 `json:"received_ms"`
}

type arrival struct {
	*rtp.Packet
	at time.Time
}

// speaker logs when each frame is handed to a 48 kHz output. An empty queue hands the
// next packet over on arrival, so the capture clock records the gap instead of
// hiding it. The runner adds the output device's delay.
type speaker struct {
	floor time.Duration
	// From Epoch 4 the harness plays the agent's speech from its receipts. The queue still
	// decides which packets are too late, because Pion has no jitter buffer of its own.
	receiptsOnly bool

	queue   []arrival
	firstAt time.Time
	end     time.Time
	next    uint32
	started bool
	pcm     []int16
	blocks  []block
	// In playing order, so a reordered packet can carry an earlier time than the one before it.
	receipts []receipt
}

func (s *speaker) push(p *rtp.Packet, now time.Time) {
	if s.started && int32(p.Timestamp-s.next) < 0 {
		return
	}
	i, found := slices.BinarySearchFunc(s.queue, p.Timestamp, func(a arrival, ts uint32) int {
		return int(int32(a.Timestamp - ts))
	})
	if found {
		return
	}
	if s.firstAt.IsZero() {
		s.firstAt = now
	}
	s.queue = slices.Insert(s.queue, i, arrival{p, now})
}

// pop returns the next due packet and the instant its first sample is handed over.
func (s *speaker) pop(now time.Time) (*arrival, time.Time) {
	if len(s.queue) == 0 || now.Before(s.end) {
		return nil, time.Time{}
	}
	p := s.queue[0]
	if !s.started && s.floor > 0 {
		ready := s.firstAt.Add(s.floor)
		if now.Before(ready) {
			return nil, time.Time{}
		}
		s.queue = s.queue[1:]
		at := ready
		if p.at.After(at) {
			at = p.at
		}
		s.next = p.Timestamp + samples
		s.started = true
		return &p, at
	}
	s.queue = s.queue[1:]
	at := s.end
	if p.at.After(at) {
		at = p.at
	}
	s.next = p.Timestamp + samples
	s.started = true
	return &p, at
}

func (s *speaker) play(pcm []int16, received, at time.Time) {
	s.receipts = append(s.receipts, receipt{len(s.pcm), monotonicMS(received)})
	if !s.receiptsOnly && (len(s.blocks) == 0 || at.After(s.end)) {
		s.blocks = append(s.blocks, block{len(s.pcm), monotonicMS(at)})
	}
	s.end = at.Add(period)
	s.pcm = append(s.pcm, pcm...)
}

func readWAV(path string) ([]int16, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	if len(raw) < 44 || string(raw[:44]) != string(wavHeader(len(raw)-44)) {
		return nil, errors.New("expected stamped 48 kHz mono PCM16 WAV")
	}
	pcm := make([]int16, (len(raw)-44)/2)
	for i := range pcm {
		pcm[i] = int16(binary.LittleEndian.Uint16(raw[44+2*i:]))
	}
	return pcm, nil
}

func writeWAV(path string, pcm []int16) error {
	raw := wavHeader(2 * len(pcm))
	for _, v := range pcm {
		raw = binary.LittleEndian.AppendUint16(raw, uint16(v))
	}
	return os.WriteFile(path, raw, 0644)
}

func wavHeader(n int) []byte {
	h := []byte("RIFF....WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80\xbb\x00\x00\x00\x77\x01\x00\x02\x00\x10\x00data....")
	binary.LittleEndian.PutUint32(h[4:], uint32(36+n))
	binary.LittleEndian.PutUint32(h[40:], uint32(n))
	return h
}
