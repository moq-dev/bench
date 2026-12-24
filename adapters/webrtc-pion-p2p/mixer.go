package main

import (
	"encoding/binary"
	"errors"
	"slices"
	"time"

	media "github.com/livekit/media-sdk"
	"github.com/livekit/media-sdk/mixer"
)

// mixed is the one part of the media-sdk row that differs from the bare Pion row. LiveKit's mixer,
// unmodified and at its defaults, decides what to hold, drop or replace with silence. This feeds it
// decoded audio and logs what it hands to the speaker on its own clock.
type mixed struct {
	mixer   *mixer.Mixer
	input   *mixer.Input
	stats   mixer.Stats
	pending []mixedFrame // fed, and not yet known to be heard or dropped
	first   uint64       // the index of pending[0] among all frames fed
	heard   uint64
	hand    func(source time.Duration, audible bool, pcm []byte) error
	speaker *speaker
}

type mixedFrame struct {
	source time.Duration
	pcm    media.PCM16Sample
}

func (a *speaker) startMixer(r *run) error {
	m := &mixed{speaker: a}
	m.hand = func(source time.Duration, audible bool, pcm []byte) error {
		return a.hand(r, source, audible, pcm, time.Now())
	}
	var err error
	if m.mixer, err = mixer.NewMixer(m, audioPeriod, 1, mixer.WithStats(&m.stats)); err != nil {
		return err
	}
	m.input = m.mixer.NewInput()
	a.mixed = m
	return nil
}

// feed runs with the speaker locked, so every frame the mixer returns is already pending.
func (m *mixed) feed(source time.Duration, data []byte) error {
	pcm := make(media.PCM16Sample, samples)
	if _, err := binary.Decode(data, binary.LittleEndian, pcm); err != nil {
		return err
	}
	m.pending = append(m.pending, mixedFrame{source, pcm})
	return m.input.WriteSample(pcm)
}

func (m *mixed) String() string  { return "speaker" }
func (m *mixed) SampleRate() int { return rate }

// WriteSample is the mixer's output. Its ticker calls this once for each frame it plays.
func (m *mixed) WriteSample(pcm media.PCM16Sample) error {
	a := m.speaker
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.closed || a.err != nil {
		return a.err
	}
	// The mixer only counts a failed write.
	a.err = m.play(pcm)
	select {
	case a.played <- struct{}{}:
	default:
	}
	return a.err
}

func (m *mixed) play(pcm media.PCM16Sample) error {
	data, err := binary.Append(nil, binary.LittleEndian, pcm)
	if err != nil {
		return err
	}
	heard := m.stats.MixedFrames.Load()
	if heard == m.heard {
		return m.hand(0, false, data)
	}
	m.heard = heard
	// The mixer plays in order and drops only its oldest frames, so its counters name this one.
	index := heard - 1 + m.stats.InputFramesDropped.Load()
	// A frame fed since the mixer picked this one can already have pushed out the next.
	for _, index := range []uint64{index, index - 1} {
		i := index - m.first
		if i < uint64(len(m.pending)) && m.pending[i].sounds(pcm) {
			source := m.pending[i].source
			m.pending = m.pending[i+1:]
			m.first = index + 1
			return m.hand(source, true, data)
		}
	}
	return errors.New("the mixer played audio it was not given")
}

// The mixer limits samples to a symmetric range.
func (f mixedFrame) sounds(pcm media.PCM16Sample) bool {
	return slices.EqualFunc(f.pcm, pcm, func(a, b int16) bool { return max(a, -0x7fff) == b })
}

func (m *mixed) manifest() map[string]any {
	return map[string]any{
		"played_frames":  m.stats.MixedFrames.Load(),
		"dropped_frames": m.stats.InputFramesDropped.Load(),
		"silent_frames":  m.stats.Mixes.Load() - m.stats.MixedFrames.Load(),
		"restarts":       m.stats.Restarts.Load(),
	}
}
