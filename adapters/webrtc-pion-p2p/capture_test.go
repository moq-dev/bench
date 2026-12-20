package main

import (
	"bytes"
	"os"
	"testing"
	"time"
)

func TestOpusGapDoesNotDelayPlayout(t *testing.T) {
	r := run{origin: time.Unix(0, 0)}
	defer r.c.close()
	if err := r.c.open(2500); err != nil {
		t.Fatal(err)
	}
	out, err := os.CreateTemp(t.TempDir(), "pcm")
	if err != nil {
		t.Fatal(err)
	}
	defer out.Close()
	r.audio.output = out
	var packets [][]byte
	for i := 0; i < 6; i++ {
		pcm := bytes.Repeat([]byte{0, byte(3*i + 1)}, samples)
		packet, err := r.c.encodeAudio(pcm, i)
		if err != nil {
			t.Fatal(err)
		}
		packets = append(packets, packet)
	}
	sink := speaker{slots: make([][]byte, len(packets))}
	first := ^uint32(0) - samples
	for _, i := range []int{0, 3, 2, 2, 5} {
		if err := sink.push(first+uint32(i*samples), packets[i], r.origin); err != nil {
			t.Fatal(err)
		}
	}
	// Slot 1 is missing. Slot 4 arrives after its deadline, before the
	// receiver has processed the timer. Both should use native PLC.
	if err := sink.push(first+4*samples, packets[4], sink.deadline(4).Add(time.Nanosecond)); err != nil {
		t.Fatal(err)
	}
	base := sink.base
	var reference codecs
	defer reference.close()
	if err := reference.open(2500); err != nil {
		t.Fatal(err)
	}
	pcm := make([]byte, samples*2)
	var want []byte
	for i, packet := range packets {
		if i == 1 || i == 4 {
			packet = nil
		}
		if err := reference.decodeAudio(packet, pcm); err != nil {
			t.Fatal(err)
		}
		want = append(want, pcm...)
		if err := sink.present(&r, pcm, func() time.Time { return sink.deadline(i) }); err != nil {
			t.Fatal(err)
		}
		if !sink.deadline(i + 1).Equal(base.Add(time.Duration(i) * audioPeriod)) {
			t.Fatalf("playout drift after slot %d", i)
		}
	}
	got, err := os.ReadFile(out.Name())
	if err != nil || !bytes.Equal(got, want) || len(r.times.Audio) != 1 {
		t.Fatalf("expected continuous playback with concealment only in slots 1 and 4: %v, %v", err, r.times.Audio)
	}
}
