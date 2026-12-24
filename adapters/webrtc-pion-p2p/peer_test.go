package main

import (
	"testing"
	"time"

	"github.com/pion/interceptor"
	"github.com/pion/rtp"
	"github.com/pion/webrtc/v4"
)

// A NACK is only answered if the sender has an RTX stream and Pion's pacer lets it through.
func TestRetransmission(t *testing.T) {
	p, err := newPeer(true)
	if err != nil {
		t.Fatal(err)
	}
	defer p.Close()
	track, err := webrtc.NewTrackLocalStaticSample(videoCodec.RTPCodecCapability, "video", "pion")
	if err != nil {
		t.Fatal(err)
	}
	sender, err := p.AddTrack(track)
	if err != nil {
		t.Fatal(err)
	}
	coding := sender.GetParameters().Encodings[0]
	if coding.RTX.SSRC == 0 {
		t.Fatal("no RTX stream")
	}

	bwe, err := newEstimator()
	if err != nil {
		t.Fatal(err)
	}
	defer bwe.Close()
	sent := make(chan uint32, 2)
	info := &interceptor.StreamInfo{SSRC: uint32(coding.SSRC), SSRCRetransmission: uint32(coding.RTX.SSRC)}
	writer := bwe.AddStream(info, interceptor.RTPWriterFunc(func(h *rtp.Header, _ []byte, _ interceptor.Attributes) (int, error) {
		sent <- h.SSRC
		return 1, nil
	}))
	for _, want := range []uint32{info.SSRC, info.SSRCRetransmission} {
		if _, err := writer.Write(&rtp.Header{SSRC: want}, []byte{0}, interceptor.Attributes{}); err != nil {
			t.Fatal(err)
		}
		select {
		case got := <-sent:
			if got != want {
				t.Fatalf("paced SSRC %d, want %d", got, want)
			}
		case <-time.After(5 * time.Second):
			t.Fatalf("the pacer dropped SSRC %d", want)
		}
	}
}
