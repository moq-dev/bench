package main

import (
	"bytes"
	"os"
	"testing"
	"time"

	"github.com/pion/rtp"
)

func TestOpusPlayout(t *testing.T) {
	r := run{origin: time.Unix(0, 0)}
	defer r.c.close()
	if err := r.c.open(2500); err != nil {
		t.Fatal(err)
	}
	out, err := os.CreateTemp(t.TempDir(), "audio.wav")
	if err != nil {
		t.Fatal(err)
	}
	defer out.Close()
	r.audio.output, r.audio.count = out, 6
	if _, err = out.Write(wavHeader(6 * samples * 2)); err != nil {
		t.Fatal(err)
	}
	data, err := r.c.encodeAudio(make([]byte, samples*2), 0)
	if err != nil {
		t.Fatal(err)
	}
	var sink speaker
	first := ^uint32(0) - samples
	// Lose slot 1 and replay a duplicate and stale packet. A long queue then
	// releases slots 3-5 together. All three must be audible, in order.
	for _, p := range []struct{ slot, ms int }{{0, 0}, {2, 40}, {2, 41}, {1, 42}, {3, 560}, {4, 561}, {5, 562}} {
		packet := &rtp.Packet{Header: rtp.Header{Timestamp: first + uint32(p.slot*samples)}, Payload: data}
		if err := sink.play(&r, packet, func() time.Time { return r.origin.Add(time.Duration(p.ms) * time.Millisecond) }); err != nil {
			t.Fatal(err)
		}
		if p.slot == 2 && !sink.videoAt(3600).Equal(r.origin.Add(40*time.Millisecond)) {
			t.Fatal("loss shifted video")
		}
	}
	if err := sink.finish(out); err != nil {
		t.Fatal(err)
	}
	wav, err := os.ReadFile(out.Name())
	if err != nil || len(wav) != 44+5*samples*2 || !bytes.Equal(wav[:44], wavHeader(5*samples*2)) {
		t.Fatalf("incorrect capture length: %d %v", len(wav), err)
	}
	b := r.times.Audio
	if len(b) != 3 || b[0] != (block{0, 0}) || b[1] != (block{samples, 40}) || b[2] != (block{2 * samples, 560}) || r.ms(sink.end) != 620 || r.ms(sink.videoAt(9000)) != 600 {
		t.Fatalf("unexpected playout %v, end %v", b, sink.end)
	}
}

func TestMarkerAndNACK(t *testing.T) {
	var v pictures
	var sink speaker
	now := time.Unix(0, 0)
	push := func(seq uint16, marker bool, data ...byte) {
		v.push(&rtp.Packet{Header: rtp.Header{SequenceNumber: seq, Marker: marker}, Payload: data}, now)
	}
	push(65535, false, 0x7c, 0x85, 1)
	push(1, true, 0x7c, 0x45, 3)
	if data, lost, wait, err := v.pop(now, &sink); err != nil || lost || data != nil || wait == nil {
		t.Fatal("did not wait for missing fragment")
	}
	push(0, false, 0x7c, 0x05, 2)
	push(0, false, 0x7c, 0x05, 2)
	data, lost, wait, err := v.pop(now, &sink)
	if err != nil || lost || wait != nil || !bytes.Equal(data, []byte{0, 0, 0, 1, 0x65, 1, 2, 3}) {
		t.Fatalf("expected immediate complete IDR, got %x %v", data, err)
	}
	push(3, true, 0x61, 4)
	if _, lost, _, _ := v.pop(now.Add(reorder), &sink); !lost {
		t.Fatal("expired gap did not request repair")
	}
	if data, _, _, _ := v.pop(now.Add(reorder), &sink); !bytes.Equal(data, []byte{0, 0, 0, 1, 0x61, 4}) {
		t.Fatal("did not resume after loss")
	}
}
