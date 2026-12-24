package main

import (
	"bytes"
	"errors"
	"os"
	"slices"
	"testing"
	"time"

	"github.com/pion/rtp"
)

func TestOpusPlayout(t *testing.T) {
	r := run{clock: clock{at: time.Unix(0, 0)}}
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
	data, err := r.c.encodeAudio(make([]byte, samples*2), 0)
	if err != nil {
		t.Fatal(err)
	}
	var sink speaker
	first := ^uint32(0) - samples
	r.audio.start = first
	at := func(ms int) time.Time { return r.clock.at.Add(time.Duration(ms) * time.Millisecond) }
	// Lose slot 2. A stall then releases slots 4 to 11 together, and three are dropped.
	for _, p := range []struct{ slot, ms int }{{0, 0}, {1, 20}, {3, 60}, {4, 580}, {5, 580}, {6, 580}, {7, 580}, {8, 580}, {9, 580}, {10, 580}, {11, 580}} {
		packet := &rtp.Packet{Header: rtp.Header{Timestamp: first + uint32(p.slot*samples)}, Payload: data}
		if err := sink.receive(&r, packet, at(p.ms)); err != nil {
			t.Fatal(err)
		}
	}
	// The 160 ms picture follows slot 8, the second one played after the stall.
	if got := r.clock.ms(sink.videoAt(14400)); got != 660 {
		t.Fatalf("picture due at %v ms", got)
	}
	if err := errors.Join(sink.play(&r, at(1000)), sink.finish(out)); err != nil {
		t.Fatal(err)
	}
	wav, err := os.ReadFile(out.Name())
	if err != nil || len(wav) != 44+8*samples*2 || !bytes.Equal(wav[:44], wavHeader(8*samples*2)) {
		t.Fatalf("incorrect capture length: %d %v", len(wav), err)
	}
	if want := []block{{0, 60}, {2 * samples, 120}, {3 * samples, 640}}; !slices.Equal(r.times.Audio, want) {
		t.Fatalf("unexpected playout %v", r.times.Audio)
	}
}

// The runner delays every native row, so a stamp must be the hand-off itself.
func TestPictureHandOff(t *testing.T) {
	r := run{clock: clock{at: time.Unix(0, 0)}}
	defer r.c.close()
	if err := r.c.openDecoders(); err != nil {
		t.Fatal(err)
	}
	var err error
	if r.video.output, err = os.CreateTemp(t.TempDir(), "video.y4m"); err != nil {
		t.Fatal(err)
	}
	defer r.video.output.Close()
	if err = r.show([]byte{1, 2}, func() time.Time { return r.clock.at.Add(70 * time.Millisecond) }); err != nil {
		t.Fatal(err)
	}
	if len(r.times.Video) != 1 || r.times.Video[0].At != 70 {
		t.Fatalf("expected the hand-off time, got %v", r.times.Video)
	}
}

func TestMarkerAndNACK(t *testing.T) {
	const limit = 250 * time.Millisecond
	var v pictures
	var sink speaker
	now := time.Unix(0, 0)
	push := func(seq uint16, marker bool, data ...byte) {
		v.push(&rtp.Packet{Header: rtp.Header{SequenceNumber: seq, Marker: marker}, Payload: data}, now)
	}
	push(65535, false, 0x7c, 0x85, 1)
	push(1, true, 0x7c, 0x45, 3)
	if data, lost, wait, err := v.pop(now, &sink, limit); err != nil || lost || data != nil || wait == nil {
		t.Fatal("did not wait for missing fragment")
	}
	push(0, false, 0x7c, 0x05, 2)
	push(0, false, 0x7c, 0x05, 2)
	data, lost, wait, err := v.pop(now, &sink, limit)
	if err != nil || lost || wait != nil || !bytes.Equal(data, []byte{0, 0, 0, 1, 0x65, 1, 2, 3}) {
		t.Fatalf("expected immediate complete IDR, got %x %v", data, err)
	}
	push(3, true, 0x61, 4)
	if _, lost, _, _ := v.pop(now.Add(limit), &sink, limit); !lost {
		t.Fatal("expired gap did not request repair")
	}
	if data, _, _, _ := v.pop(now.Add(limit), &sink, limit); !bytes.Equal(data, []byte{0, 0, 0, 1, 0x61, 4}) {
		t.Fatal("did not resume after loss")
	}
}

// Packets 5 and 6 are lost and only 6 is repaired. The wait for 5 still runs from packet 7.
func TestPartialRepairDoesNotResetDeadline(t *testing.T) {
	const limit = 420 * time.Millisecond
	for _, first := range []uint16{4, 5} { // The gap follows a queued packet, or opens the queue.
		start := time.Unix(0, 0)
		at := func(ms int) time.Time { return start.Add(time.Duration(ms) * time.Millisecond) }
		v := pictures{next: first, started: true}
		var sink speaker
		push := func(seq uint16, marker bool, ms int) {
			v.push(&rtp.Packet{Header: rtp.Header{SequenceNumber: seq, Timestamp: 3000, Marker: marker}, Payload: []byte{0x61, byte(seq)}}, at(ms))
		}
		if first == 4 {
			push(4, false, 0)
		}
		push(7, true, 0)
		push(6, false, 170)
		for _, ms := range []int{170, 419} {
			if _, lost, wait, err := v.pop(at(ms), &sink, limit); err != nil || lost || wait == nil {
				t.Fatalf("from %d: gave up at %d ms: %v", first, ms, err)
			}
		}
		if _, lost, wait, err := v.pop(at(420), &sink, limit); err != nil || !lost || wait != nil {
			t.Fatalf("from %d: still waiting at 420 ms: %v", first, err)
		}
	}
}
