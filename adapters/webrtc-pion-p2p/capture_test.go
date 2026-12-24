package main

import (
	"bytes"
	"errors"
	"io"
	"os"
	"syscall"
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
	r.audio.output = newRecorder(out)
	r.audio.output.write(wavHeader(0))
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
	if err := sink.finish(&r); err != nil {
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

// The runner delays every native row, so a stamp must be the hand-off itself.
func TestPictureHandOff(t *testing.T) {
	r := run{clock: clock{at: time.Unix(0, 0)}}
	defer r.c.close()
	if err := r.c.openDecoders(); err != nil {
		t.Fatal(err)
	}
	out, err := os.CreateTemp(t.TempDir(), "video.y4m")
	if err != nil {
		t.Fatal(err)
	}
	r.video.output = newRecorder(out)
	defer r.video.output.close()
	r.show([]byte{1, 2}, func() time.Time { return r.clock.at.Add(70 * time.Millisecond) })
	if len(r.times.Video) != 1 || r.times.Video[0].At != 70 {
		t.Fatalf("expected the hand-off time, got %v", r.times.Video)
	}
}

// Nothing reads the pipe until every picture has been shown, so a write that waited would hang.
func TestStuckDiskDoesNotHoldUpReceiver(t *testing.T) {
	disk, file, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer disk.Close()
	r := run{clock: clock{at: time.Now()}}
	defer r.c.close()
	if err = r.c.openDecoders(); err != nil {
		t.Fatal(err)
	}
	r.video.output = newRecorder(file)
	var want []byte
	frame := make([]byte, frameBytes)
	for i := range 3 {
		for j := range frame {
			frame[j] = byte(i)
		}
		r.show(frame, time.Now)
		want = append(append(want, marker...), frame...)
	}
	got := make([]byte, len(want))
	if _, err = io.ReadFull(disk, got); err != nil || !bytes.Equal(got, want) {
		t.Fatalf("wrong recording: %v", err)
	}
	if err = r.video.output.close(); err != nil {
		t.Fatal(err)
	}
}

// A picture that could not be written fails the run.
func TestFailedWriteIsReported(t *testing.T) {
	disk, file, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	disk.Close()
	w := newRecorder(file)
	w.write([]byte{1})
	if err = w.close(); !errors.Is(err, syscall.EPIPE) {
		t.Fatalf("expected a broken pipe, got %v", err)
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
