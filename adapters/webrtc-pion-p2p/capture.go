package main

import (
	"errors"
	"fmt"
	"slices"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/pion/rtcp"
	"github.com/pion/rtp"
	payload "github.com/pion/rtp/codecs"
	"github.com/pion/webrtc/v4"
)

type block struct {
	Sample int     `json:"sample"`
	At     float64 `json:"capture_ms"`
}
type picture struct {
	At     float64 `json:"capture_ms"`
	Width  int     `json:"width"`
	Height int     `json:"height"`
}
type timestamps struct {
	Origin float64   `json:"origin_ms"`
	Video  []picture `json:"video"`
	Audio  []block   `json:"audio"`
}

type packet struct {
	track *webrtc.TrackRemote
	data  *rtp.Packet
	err   error
}

func receive(pc *peer, done <-chan struct{}) <-chan packet {
	incoming := make(chan packet)
	pc.OnTrack(func(t *webrtc.TrackRemote, _ *webrtc.RTPReceiver) {
		for {
			pkt, _, err := t.ReadRTP()
			select {
			case <-done:
				return
			case incoming <- packet{t, pkt, err}:
			}
			if err != nil {
				return
			}
		}
	})
	return incoming
}

func (s *stream) observe(p packet) error {
	codec := p.track.Codec()
	if codec.MimeType != s.codec.MimeType || codec.ClockRate != s.codec.ClockRate || codec.PayloadType != s.codec.PayloadType || p.data.PayloadType != uint8(codec.PayloadType) {
		return fmt.Errorf("unexpected negotiated codec: %+v", codec)
	}
	_, name, _ := strings.Cut(codec.MimeType, "/")
	s.negotiated = strings.ToLower(name)
	s.received += len(p.data.Payload)
	return nil
}

const audioPeriod = time.Second * samples / rate

// Serialize decoded PCM at 48 kHz. A late packet starts another block if
// the device ran dry. A burst waits for the already queued samples to play.
type speaker struct {
	mu       sync.Mutex
	timeline []audioBuffer
	newest   time.Duration // one past the source time of the last decoded packet
	frames   int
	end      time.Time
	pcm      [samples * 2]byte

	// Only the media-sdk row sets these. Its mixer plays on its own goroutine.
	mixed  *mixed
	played chan struct{}
	closed bool
	err    error
}

type audioBuffer struct {
	source time.Duration
	at     time.Time
}

func (a *speaker) play(r *run, p *rtp.Packet, clock func() time.Time) error {
	ticks := p.Timestamp - r.audio.start
	if ticks%samples != 0 || ticks >= 1<<31 {
		return errors.New("Opus timestamp outside source buffers")
	}
	source := time.Duration(ticks) * time.Second / rate
	if source < a.newest {
		return nil
	}
	if err := r.c.decodeAudio(p.Payload, a.pcm[:]); err != nil {
		return err
	}
	a.newest = source + 1
	a.mu.Lock()
	defer a.mu.Unlock()
	if !r.mixer {
		a.hand(r, source, true, a.pcm[:], clock())
		return nil
	}
	if a.mixed == nil {
		if err := a.startMixer(r); err != nil {
			return err
		}
	}
	return errors.Join(a.err, a.mixed.feed(source, a.pcm[:]))
}

// Log one frame as it leaves for the speaker. Silence that a mixer adds has no source time.
func (a *speaker) hand(r *run, source time.Duration, audible bool, pcm []byte, now time.Time) {
	if now.After(a.end) {
		r.times.Audio = append(r.times.Audio, block{a.frames * samples, r.clock.ms(now)})
		a.end = now
	}
	if audible {
		a.timeline = append(a.timeline, audioBuffer{source, a.end})
	}
	a.frames++
	a.end = a.end.Add(audioPeriod)
	r.audio.output.write(pcm)
}

// Use the buffer covering the picture's source time. Projecting backwards
// from the newest audio would move queued pictures whenever a packet is lost.
func (a *speaker) videoAt(ticks uint32) time.Time {
	a.mu.Lock()
	defer a.mu.Unlock()
	source := time.Duration(ticks) * time.Second / 90000
	i := sort.Search(len(a.timeline), func(i int) bool { return a.timeline[i].source > source })
	if i == 0 {
		return time.Time{}
	}
	b := a.timeline[i-1]
	at := b.at.Add(source - b.source)
	// A picture in a missing audio span cannot precede the previous buffer
	// or hold back video past the next audible buffer.
	if i < len(a.timeline) && at.After(a.timeline[i].at) {
		return a.timeline[i].at
	}
	return at
}

func (a *speaker) finish(r *run) error {
	a.mu.Lock()
	wait := time.Until(a.end)
	a.mu.Unlock()
	time.Sleep(wait)
	a.mu.Lock()
	a.closed = true
	mixed := a.mixed
	a.mu.Unlock()
	if mixed != nil {
		// Stop the mixer goroutine without holding a.mu, since WriteSample acquires it.
		mixed.mixer.Stop()
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	if mixed != nil {
		r.playout = mixed.manifest()
	}
	err := r.audio.output.drain()
	_, sized := r.audio.output.file.WriteAt(wavHeader(a.frames*samples*2), 0)
	return errors.Join(a.err, err, sized)
}

// Pion asks for a missing packet every 100 ms, by default.
const (
	nackInterval = 100 * time.Millisecond
	maxNacks     = 3
)

// Only gaps wait, and only while a repair can still come: until the answer to
// Pion's last request has had one round trip to arrive.
func patience(rtt time.Duration) time.Duration { return maxNacks*nackInterval + rtt }

type fragment struct {
	*rtp.Packet
	arrived time.Time
}

type pictures struct {
	queue   []fragment
	next    uint16
	started bool
}

func (v *pictures) push(p *rtp.Packet, now time.Time) {
	if !v.started {
		v.next = p.SequenceNumber
		v.started = true
	}
	if int16(p.SequenceNumber-v.next) < 0 {
		return
	}
	i, found := slices.BinarySearchFunc(v.queue, p.SequenceNumber, func(f fragment, seq uint16) int {
		return int(int16(f.SequenceNumber - seq))
	})
	if !found {
		v.queue = slices.Insert(v.queue, i, fragment{p, now})
	}
}

// RFC 6184 section 5.1 marks the last packet in an access unit. Pion
// SampleBuilder normally waits for the following timestamp to infer duration,
// which would add a frame of delay even when every fragment is present.
func (v *pictures) pop(now time.Time, sink *speaker, patience time.Duration) (data []byte, lost bool, wait <-chan time.Time, err error) {
	if len(v.queue) == 0 {
		return
	}
	first := v.queue[0]
	for i, f := range v.queue {
		// Pion's NACK generator tracks 512 packets. A lost marker
		// also becomes apparent when the timestamp changes.
		changed := f.Timestamp != first.Timestamp
		if f.SequenceNumber != v.next+uint16(i) || changed {
			// A partial repair can come before the packets that revealed the gap. It does not
			// restart the wait.
			seen := f.arrived
			for _, later := range v.queue[i+1:] {
				if later.arrived.Before(seen) {
					seen = later.arrived
				}
			}
			if left := seen.Add(patience).Sub(now); left > 0 && len(v.queue) < 512 {
				return nil, false, time.After(left), nil
			}
			if i > 0 {
				v.queue = v.queue[i:]
				v.next = f.SequenceNumber
				return nil, true, nil, nil
			}
			v.next = f.SequenceNumber
			return nil, true, nil, nil
		}
		if !f.Marker {
			if i+1 >= 512 {
				return nil, false, nil, errors.New("H.264 access unit exceeds NACK history")
			}
			continue
		}
		if delay := sink.videoAt(first.Timestamp).Sub(now); delay > 0 {
			return nil, false, time.After(delay), nil
		}
		unit := v.queue[:i+1]
		v.queue = v.queue[i+1:]
		v.next = f.SequenceNumber + 1
		var h264 payload.H264Packet
		if !h264.IsPartitionHead(first.Payload) {
			return nil, true, nil, nil
		}
		for _, part := range unit {
			nal, e := h264.Unmarshal(part.Payload)
			if e != nil {
				return nil, false, nil, e
			}
			data = append(data, nal...)
		}
		return data, false, nil, nil
	}
	return
}

// Log when a decoded picture leaves for the display. The runner adds the
// display and speaker delay to every native row.
func (r *run) show(frame []byte, clock func() time.Time) {
	at := r.clock.ms(clock())
	r.video.output.write([]byte(marker))
	r.video.output.write(frame)
	r.times.Video = append(r.times.Video, picture{at, int(r.c.decoder.width), int(r.c.decoder.height)})
}

func (r *run) capture(incoming <-chan packet, sent <-chan error) error {
	sink := speaker{played: make(chan struct{}, 1)}
	var video pictures
	frame := make([]byte, frameBytes)
	var ssrc uint32
	var lastPLI time.Time
	var wake, tail <-chan time.Time
	finished := false
	drained := false
	var rtt time.Duration
	var measured time.Time
	for {
		// ICE measures the round trip only every few seconds.
		if time.Since(measured) >= time.Second {
			rtt, measured = r.roundTrip(), time.Now()
		}
		// Allow the deepest epoch queue and propagation after the last packet.
		gapWait := patience(rtt)
		if r.maxLatencyMs >= 0 {
			gapWait = time.Duration(r.maxLatencyMs) * time.Millisecond
		}
		if finished && tail == nil && !drained {
			tail = time.After(max(6*time.Second, 2*time.Second+gapWait))
		}
		select {
		case err := <-sent:
			if err != nil {
				return err
			}
			finished = true
			continue
		case p := <-incoming:
			if p.err != nil {
				return p.err
			}
			drained = false
			tail = nil
			if p.track.Kind() == webrtc.RTPCodecTypeAudio {
				if err := r.audio.observe(p); err != nil {
					return err
				}
				if err := sink.play(r, p.data, time.Now); err != nil {
					return err
				}
			} else {
				if err := r.video.observe(p); err != nil {
					return err
				}
				ssrc = p.data.SSRC
				p.data.Timestamp -= r.video.start
				if p.data.Timestamp >= 1<<31 {
					return errors.New("H.264 timestamp before clip")
				}
				video.push(p.data, time.Now())
			}
		case <-wake:
		case <-sink.played:
		case <-tail:
			drained = true
			tail = nil
		}
		for {
			data, lost, wait, err := video.pop(time.Now(), &sink, gapWait)
			if err != nil {
				return err
			}
			wake = wait
			if !lost && data == nil {
				break
			}
			decoded, err := r.c.decodeVideo(data, frame)
			if err != nil {
				return err
			}
			if (!decoded || lost) && time.Since(lastPLI) >= 250*time.Millisecond {
				if err = r.WriteRTCP([]rtcp.Packet{&rtcp.PictureLossIndication{MediaSSRC: ssrc}}); err != nil {
					return err
				}
				lastPLI = time.Now()
			}
			if decoded {
				r.show(frame, time.Now)
			}
		}
		if drained && wake == nil {
			if r.video.received == 0 || r.audio.received == 0 {
				return errors.New("missing negotiated RTP track")
			}
			return errors.Join(sink.finish(r), r.video.output.drain())
		}
	}
}
