package main

import (
	"fmt"
	"reflect"
	"testing"
	"time"

	"github.com/pion/rtp"
)

func TestSpeakerQueue(t *testing.T) {
	for _, receiptsOnly := range []bool{false, true} {
		t.Run(fmt.Sprintf("receiptsOnly=%t", receiptsOnly), func(t *testing.T) { testSpeakerQueue(t, receiptsOnly) })
	}
}

func testSpeakerQueue(t *testing.T, receiptsOnly bool) {
	start := time.Now()
	at := func(ms int) time.Time { return start.Add(time.Duration(ms) * time.Millisecond) }
	first := ^uint32(0) - samples + 1 // The second slot wraps the RTP clock.
	s := speaker{receiptsOnly: receiptsOnly}
	var played []int
	// Slots 1 and 2 arrive swapped, 3 is lost, then a stalled link releases a
	// burst of 4 to 8 with one duplicate and one packet that is already late.
	arrivals := []struct{ slot, ms int }{{0, 0}, {2, 15}, {1, 16}, {4, 100}, {5, 100}, {5, 100}, {6, 100}, {7, 100}, {2, 100}, {8, 100}}
	for ms := 0; ms <= 200; ms++ {
		for _, a := range arrivals {
			if a.ms == ms {
				s.push(&rtp.Packet{Header: rtp.Header{Timestamp: first + uint32(a.slot*samples)}}, at(ms))
			}
		}
		for {
			p, when := s.pop(at(ms))
			if p == nil {
				break
			}
			played = append(played, int(p.Timestamp-first)/samples)
			s.play(make([]int16, samples), p.at, when)
		}
	}
	// Every distinct packet in the burst plays, including the oldest.
	if want := []int{0, 1, 2, 4, 5, 6, 7, 8}; !reflect.DeepEqual(played, want) {
		t.Fatalf("played %v, want %v", played, want)
	}
	want := []block{{0, monotonicMS(at(0))}, {3 * samples, monotonicMS(at(100))}}
	if receiptsOnly {
		want = nil
	}
	if !reflect.DeepEqual(s.blocks, want) {
		t.Fatalf("blocks %v, want %v", s.blocks, want)
	}
	// Slots 1 and 2 keep the times they got here, and so does the whole burst.
	for i, ms := range []int{0, 16, 15, 100, 100, 100, 100, 100} {
		if want := (receipt{i * samples, monotonicMS(at(ms))}); s.receipts[i] != want {
			t.Fatalf("receipt %d is %v, want %v", i, s.receipts[i], want)
		}
	}
}

func TestSpeakerFloor(t *testing.T) {
	start := time.Now()
	at := func(ms int) time.Time { return start.Add(time.Duration(ms) * time.Millisecond) }
	s := speaker{floor: 60 * time.Millisecond}
	s.push(&rtp.Packet{Header: rtp.Header{Timestamp: 0}}, at(0))
	if p, _ := s.pop(at(59)); p != nil {
		t.Fatal("popped before floor elapsed")
	}
	p, when := s.pop(at(60))
	if p == nil || !when.Equal(at(60)) {
		t.Fatalf("got (%v, %v), want packet at 60 ms", p, when)
	}
}

func TestSpeakerBurstBeforeFloor(t *testing.T) {
	start := time.Now()
	at := func(ms int) time.Time { return start.Add(time.Duration(ms) * time.Millisecond) }
	s := speaker{floor: 100 * time.Millisecond}
	// A full second arrives at once, exceeding the epoch's default 750 ms budget.
	for i := range 50 {
		s.push(&rtp.Packet{Header: rtp.Header{Timestamp: uint32(i * samples)}}, at(0))
	}
	p, when := s.pop(at(100))
	if p == nil || p.Timestamp != 0 || !when.Equal(at(100)) {
		t.Fatalf("got (%v, %v), want slot 0 at 100 ms", p, when)
	}
}

func TestNegotiatedFeatures(t *testing.T) {
	rich := "a=rtpmap:63 red/48000/2\r\na=fmtp:111 minptime=10;useinbandfec=1\r\na=rtcp-fb:111 nack\r\n"
	plain := "a=rtpmap:111 opus/48000/2\r\na=rtcp-fb:111 nack pli\r\na=fmtp:111 useinbandfec=0\r\n"
	if got := negotiated(rich, rich); got != (features{RED: true, FEC: true, NACK: true}) {
		t.Fatalf("%+v", got)
	}
	if got := negotiated(rich, plain); got != (features{}) {
		t.Fatalf("one-sided offers are not negotiated: %+v", got)
	}
}

func TestOpusRoundTrip(t *testing.T) {
	c, err := newCodec()
	if err != nil {
		t.Fatal(err)
	}
	pcm := make([]int16, samples)
	for i := range pcm {
		pcm[i] = int16(8000 * (i / 60 % 2))
	}
	data, err := c.encode(pcm)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := c.decode(nil); err == nil {
		t.Fatal("decoded an empty packet")
	}
	if _, err := c.decode(data); err != nil {
		t.Fatal(err)
	}
	bps, hz, mode, err := c.settings()
	if err != nil || bps != opusRate || hz != rate || mode != "voip" || c.channels != 1 {
		t.Fatalf("%d %d %s %d %v", bps, hz, mode, c.channels, err)
	}
}
