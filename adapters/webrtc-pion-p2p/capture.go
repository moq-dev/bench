package main

import (
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/pion/rtcp"
	"github.com/pion/rtp"
	payload "github.com/pion/rtp/codecs"
	"github.com/pion/webrtc/v4"
	"github.com/pion/webrtc/v4/pkg/media"
	"github.com/pion/webrtc/v4/pkg/media/samplebuilder"
)

type block struct {
	Sample int     `json:"sample"`
	At     float64 `json:"capture_ms"`
}
type timestamps struct {
	Origin float64   `json:"origin_ms"`
	Video  []float64 `json:"video_ms"`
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

// Model a contiguous 48 kHz sink. A real starvation starts another block.
// Missing RTP timestamps are decoded with libopus packet loss concealment.
type speaker struct {
	next      time.Time
	timestamp uint32
	written   int
	pcm       []byte
}

func (a *speaker) present(r *run, ts uint32, data []byte) error {
	if a.next.IsZero() {
		a.timestamp = ts
		a.next = time.Now().Add(audioPeriod)
	}
	delta := int32(ts - a.timestamp)
	if delta < 0 {
		return nil // Retransmission already played.
	}
	if delta%samples != 0 || a.written+int(delta) >= r.audio.count*samples {
		return errors.New("invalid Opus timestamp jump")
	}
	for {
		var payload []byte
		if ts == a.timestamp {
			payload = data
		}
		if err := r.c.decodeAudio(payload, a.pcm); err != nil {
			return err
		}
		now := time.Now()
		if a.written == 0 || now.After(a.next) {
			if now.After(a.next) {
				a.next = now
			}
			r.times.Audio = append(r.times.Audio, block{a.written, r.ms(a.next)})
		}
		if _, err := r.audio.output.Write(a.pcm); err != nil {
			return err
		}
		a.written += samples
		a.timestamp += samples
		a.next = a.next.Add(audioPeriod)
		if payload != nil {
			return nil
		}
	}
}

func (r *run) ms(t time.Time) float64 { return float64(t.Sub(r.origin)) / float64(time.Millisecond) }

func (r *run) capture(incoming <-chan packet, sent <-chan error) error {
	// Match Pion's NACK history and allow a report interval plus a round trip
	// on epoch 1's longest propagation path (3g, 75 ms each way).
	const reorder = 100*time.Millisecond + 2*75*time.Millisecond
	video := samplebuilder.New(512, &payload.H264Packet{}, 90000, samplebuilder.WithMaxTimeDelay(reorder))
	audio := samplebuilder.New(512, &payload.OpusPacket{}, rate, samplebuilder.WithMaxTimeDelay(reorder))
	frame := make([]byte, frameBytes)
	sink := speaker{pcm: make([]byte, samples*2)}
	var ssrc uint32
	var lastPLI time.Time
	var idle, tail, display <-chan time.Time
	var pending []*media.Sample
	var firstVideo uint32
	var drained bool
	finished := 0
	for {
		if display == nil && len(pending) > 0 {
			// The audio device is the playout clock. Keep the timestamp of the first
			// video packet even if the first decodable picture comes much later.
			delay := time.Duration(0)
			if !sink.next.IsZero() {
				base := sink.next.Add(-time.Duration(sink.written) * time.Second / rate)
				offset := time.Duration(int32(pending[0].PacketTimestamp-firstVideo)) * time.Second / 90000
				delay = time.Until(base.Add(offset))
			}
			display = time.After(delay)
		}
		// Allow the deepest epoch queue and propagation after the last packet.
		if finished == 2 && tail == nil && !drained {
			tail = time.After(2*time.Second + reorder)
		}
		select {
		case err := <-r.rtcpError:
			return err
		case err := <-sent:
			if err != nil {
				return err
			}
			finished++
			if finished == 2 {
				idle = time.After(time.Second / fps)
			}
			continue
		case p := <-incoming:
			if p.err != nil {
				return p.err
			}
			if p.track.Kind() == webrtc.RTPCodecTypeVideo {
				if r.video.received == 0 {
					firstVideo = p.data.Timestamp
				}
				if err := r.video.observe(p); err != nil {
					return err
				}
				ssrc = p.data.SSRC
				video.Push(p.data)
			} else {
				if err := r.audio.observe(p); err != nil {
					return err
				}
				audio.Push(p.data)
			}
			idle = time.After(reorder)
			if finished == 2 {
				idle = time.After(time.Second / fps)
			}
			tail = nil
			drained = false
		case <-idle:
			// SampleBuilder otherwise waits for a subsequent RTP timestamp forever.
			video.Flush()
			audio.Flush()
			idle = nil
		case <-tail:
			drained = true
		case <-display:
			display = nil
			s := pending[0]
			pending = pending[1:]
			decoded, err := r.c.decodeVideo(s.Data, frame)
			if err != nil {
				return err
			}
			if (!decoded || s.PrevDroppedPackets > 0) && time.Since(lastPLI) >= reorder {
				if err = r.receiver.WriteRTCP([]rtcp.Packet{&rtcp.PictureLossIndication{MediaSSRC: ssrc}}); err != nil {
					return err
				}
				lastPLI = time.Now()
			}
			if decoded {
				at := r.ms(time.Now())
				if _, err = r.video.output.WriteString(marker); err != nil {
					return err
				}
				if _, err = r.video.output.Write(frame); err != nil {
					return err
				}
				r.times.Video = append(r.times.Video, at)
			}
		}
		for s := audio.Pop(); s != nil; s = audio.Pop() {
			if err := sink.present(r, s.PacketTimestamp, s.Data); err != nil {
				return err
			}
		}
		for s := video.Pop(); s != nil; s = video.Pop() {
			if int32(s.PacketTimestamp-firstVideo) > int32(r.video.count*(90000/fps)) {
				return errors.New("H.264 timestamp outside clip")
			}
			pending = append(pending, s)
		}
		if drained && len(pending) == 0 {
			if r.video.received == 0 || r.audio.received == 0 {
				return errors.New("missing negotiated RTP track")
			}
			if _, err := r.audio.output.WriteAt(wavHeader(sink.written*2), 0); err != nil {
				return err
			}
			time.Sleep(time.Until(sink.next))
			return nil
		}
	}
}
