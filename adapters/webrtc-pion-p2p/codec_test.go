package main

import (
	"bytes"
	"errors"
	"testing"
)

func TestLiveBitrateAndDecode(t *testing.T) {
	var c codecs
	defer c.close()
	if err := errors.Join(c.openEncoders(2500), c.openDecoders()); err != nil {
		t.Fatal(err)
	}
	frame := bytes.Repeat([]byte{128}, frameBytes)
	decoded := make([]byte, frameBytes)
	for i, kbps := range []int{2500, 700, 1500} {
		data, err := c.encodeVideo(frame, i, kbps)
		if err != nil {
			t.Fatal(err)
		}
		ok, err := c.decodeVideo(data, decoded)
		if err != nil || !ok || !bytes.Equal(frame, decoded) {
			t.Fatalf("frame %d: %v %v", i, ok, err)
		}
		if got := c.currentKbps(); got != kbps {
			t.Fatalf("expected %d kbps, got %d", kbps, got)
		}
	}
	pcm := make([]byte, samples*2)
	data, err := c.encodeAudio(pcm, 0)
	if err != nil {
		t.Fatal(err)
	}
	if err = c.decodeAudio(data, pcm); err != nil {
		t.Fatal(err)
	}
	if err = c.decodeAudio(nil, pcm); err != nil {
		t.Fatal(err)
	}
}
