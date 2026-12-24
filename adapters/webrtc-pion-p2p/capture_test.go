package main

import (
	"bytes"
	"errors"
	"os"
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
	// Lose slots 0 and 2 and replay a duplicate and stale packet. A long queue then
	// releases slots 4, 5 and 7 together. All three must be audible, in order.
	for _, p := range []struct{ slot, ms int }{{1, 20}, {3, 60}, {3, 61}, {2, 62}, {4, 580}, {5, 581}, {7, 582}} {
		packet := &rtp.Packet{Header: rtp.Header{Timestamp: first + uint32(p.slot*samples)}, Payload: data}
		if err := sink.play(&r, packet, func() time.Time { return r.clock.at.Add(time.Duration(p.ms) * time.Millisecond) }); err != nil {
			t.Fatal(err)
		}
		if r.clock.ms(sink.videoAt(1800)) != 20 {
			t.Fatal("initial loss shifted video")
		}
	}
	// Source 120 ms was lost while 80 and 100 ms were still queued. The
	// 100 ms picture belongs at 600 ms even after the 140 ms packet arrives.
	if r.clock.ms(sink.videoAt(9000)) != 600 || r.clock.ms(sink.videoAt(12600)) != 620 {
		t.Fatalf("later loss moved queued audio: %v, %v", r.clock.ms(sink.videoAt(9000)), r.clock.ms(sink.videoAt(12600)))
	}
	if err := sink.finish(out); err != nil {
		t.Fatal(err)
	}
	wav, err := os.ReadFile(out.Name())
	if err != nil || len(wav) != 44+5*samples*2 || !bytes.Equal(wav[:44], wavHeader(5*samples*2)) {
		t.Fatalf("incorrect capture length: %d %v", len(wav), err)
	}
	b := r.times.Audio
	if len(b) != 3 || b[0] != (block{0, 20}) || b[1] != (block{samples, 60}) || b[2] != (block{2 * samples, 580}) || r.clock.ms(sink.end) != 640 {
		t.Fatalf("unexpected playout %v, end %v", b, sink.end)
	}
}

// A backlog past 200 ms is dropped down to the newest buffer, not played late for good.
func TestAudioBacklog(t *testing.T) {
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
	data, err := r.c.encodeAudio(make([]byte, samples*2), 0)
	if err != nil {
		t.Fatal(err)
	}
	var sink speaker
	play := func(slot, ms int) {
		packet := &rtp.Packet{Header: rtp.Header{Timestamp: uint32(slot * samples)}, Payload: data}
		if err := sink.play(&r, packet, func() time.Time { return r.clock.at.Add(time.Duration(ms) * time.Millisecond) }); err != nil {
			t.Fatal(err)
		}
	}
	// Eleven buffers at once queue 200 ms behind the one playing. That is still allowed.
	for slot := range 11 {
		play(slot, 1000)
	}
	if got := r.clock.ms(sink.end); got != 1220 {
		t.Fatalf("queue ends at %v ms", got)
	}
	// The twelfth drops the ten that wait and plays right after the first.
	play(11, 1000)
	if got := r.clock.ms(sink.end); got != 1040 || len(sink.timeline) != 2 || r.clock.ms(sink.videoAt(11*1800)) != 1020 {
		t.Fatalf("queue ends at %v ms with %d buffers", got, len(sink.timeline))
	}
	if err := sink.finish(out); err != nil {
		t.Fatal(err)
	}
	if size, err := out.Seek(0, 2); err != nil || size != 2*samples*2 || len(r.times.Audio) != 1 {
		t.Fatalf("captured %d bytes in %v: %v", size, r.times.Audio, err)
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
