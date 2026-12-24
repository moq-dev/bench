package main

import (
	"encoding/binary"
	"errors"
	"math"
	"os"
	"testing"
	"testing/synctest"
	"time"

	media "github.com/livekit/media-sdk"
	"github.com/pion/rtp"
)

// Lose two packets, then hold ten back and release them at once, through LiveKit's real mixer on a
// fake clock. Every logged time must belong to the audio that played then, and pictures follow it.
func TestMixerPlayout(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		r := run{clock: clock{at: time.Now()}, mixer: true}
		defer r.c.close()
		if err := errors.Join(r.c.openEncoders(2500), r.c.openDecoders()); err != nil {
			t.Fatal(err)
		}
		out, err := os.CreateTemp(t.TempDir(), "audio.wav")
		if err != nil {
			t.Fatal(err)
		}
		defer out.Close()
		r.audio.output = out
		if _, err = out.Write(wavHeader(0)); err != nil {
			t.Fatal(err)
		}
		sink := speaker{played: make(chan struct{}, 1)}
		decoded := map[time.Duration][]byte{}
		start := time.Now()
		for i := range 100 {
			raw := make([]int16, samples)
			for j := range raw {
				k := float64(i*samples + j)
				raw[j] = int16(8000 * math.Sin(k*(0.02+k*1e-7)))
			}
			pcm, _ := binary.Append(nil, binary.LittleEndian, raw)
			data, err := r.c.encodeAudio(pcm, i)
			if err != nil {
				t.Fatal(err)
			}
			if i == 20 || i == 21 {
				continue
			}
			sent := i
			if i >= 50 && i < 60 {
				sent = 60
			}
			// The first packet starts the mixer. Later ones arrive between its ticks.
			at := start.Add(time.Duration(sent)*audioPeriod + 5*time.Millisecond)
			if i > 0 {
				at = at.Add(5 * time.Millisecond)
			}
			time.Sleep(time.Until(at))
			packet := &rtp.Packet{Header: rtp.Header{Timestamp: uint32(i * samples)}, Payload: data}
			if err = sink.play(&r, packet, time.Now); err != nil {
				t.Fatal(err)
			}
			decoded[time.Duration(i)*audioPeriod] = append([]byte(nil), sink.pcm[:]...)
		}
		time.Sleep(200 * time.Millisecond)
		if err := sink.finish(&r); err != nil {
			t.Fatal(err)
		}
		wav, err := os.ReadFile(out.Name())
		if err != nil {
			t.Fatal(err)
		}
		// The bubble's clock never runs late, so one block holds the whole capture.
		if len(r.times.Audio) != 1 || len(wav) != 44+sink.frames*samples*2 {
			t.Fatalf("blocks %v for %d frames in %d bytes", r.times.Audio, sink.frames, len(wav))
		}
		first := start.Add(time.Duration(r.times.Audio[0].At * float64(time.Millisecond)))
		for _, b := range sink.timeline {
			at := 44 + int(b.at.Sub(first)/audioPeriod)*samples*2
			if string(wav[at:at+samples*2]) != string(decoded[b.source]) {
				t.Fatalf("source %v did not play at %v", b.source, b.at.Sub(start))
			}
		}
		// LiveKit's defaults start with three frames and keep the newest five.
		if d := sink.timeline[0].at.Sub(start); d != 65*time.Millisecond {
			t.Fatalf("started after %v", d)
		}
		if got := r.playout["dropped_frames"].(uint64); got != 6 || len(sink.timeline) != 98-6 {
			t.Fatalf("dropped %d, played %d", got, len(sink.timeline))
		}
		if r.playout["silent_frames"].(uint64) == 0 {
			t.Fatal("the stall was silent")
		}
		// A picture in the middle of a frame shows in the middle of its playback.
		last := sink.timeline[len(sink.timeline)-1]
		if got := sink.videoAt(uint32((last.source + 10*time.Millisecond) * 90000 / time.Second)); got != last.at.Add(10*time.Millisecond) {
			t.Fatalf("picture at %v, audio at %v", got, last.at)
		}
	})
}

// The mixer picks frame 0, then a burst pushes out five more before its output is logged.
func TestMixerNamesFrameAfterBurst(t *testing.T) {
	var played time.Duration = -1
	m := &mixed{hand: func(source time.Duration, _ bool, _ []byte) error {
		played = source
		return nil
	}}
	for i := range 11 {
		pcm := make(media.PCM16Sample, samples)
		pcm[0] = int16(i + 1)
		m.pending = append(m.pending, mixedFrame{time.Duration(i) * audioPeriod, pcm})
	}
	m.stats.MixedFrames.Store(1)
	m.stats.InputFramesDropped.Store(5)
	if err := m.play(m.pending[0].pcm); err != nil || played != 0 || m.first != 1 {
		t.Fatalf("named %v as source %v: %v", m.first, played, err)
	}
}
