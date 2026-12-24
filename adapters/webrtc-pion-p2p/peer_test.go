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
	if got := bwe.sent.packets; len(got) != 2 || got[0].resent || !got[1].resent {
		t.Fatalf("recorded %+v", got)
	}
}

// Headers and resent packets share the estimate with the encoder's output.
func TestMediaBitrate(t *testing.T) {
	start := time.Now()
	at := func(ms int) time.Time { return start.Add(time.Duration(ms) * time.Millisecond) }
	for _, c := range []struct {
		name string
		sent []spend
		now  int
		want int
	}{
		{"nothing sent", nil, 0, 1000000},
		{"headers", []spend{{at(0), 25, 1000, false}, {at(500), 25, 1000, false}}, 1000, 999600},
		{"a quarter resent", []spend{{at(0), 0, 750, false}, {at(500), 0, 250, true}}, 1000, 750000},
		{"mostly resent", []spend{{at(0), 0, 100, false}, {at(500), 0, 900, true}}, 1000, 500000},
		{"resent over a second ago", []spend{{at(0), 0, 900, true}, {at(500), 0, 100, false}}, 1001, 1000000},
	} {
		var l ledger
		for _, s := range c.sent {
			l.add(s)
		}
		if got := l.left(1000000, at(c.now)); got != c.want {
			t.Errorf("%s: %d bps left, want %d", c.name, got, c.want)
		}
	}
}
