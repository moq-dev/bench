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

// Each Opus packet represents one 20 ms slot. The source duration bounds
// storage even if the peer sends a discontinuous timestamp. Unlike video,
// Opus has no NACK, so loss must never stall the playout clock.
type speaker struct {
	first uint32
	base  time.Time
	slots [][]byte
	index int
}

func (a *speaker) deadline(index int) time.Time {
	// Feed the device one buffer ahead of presentation.
	return a.base.Add(time.Duration(index-1) * audioPeriod)
}

func (a *speaker) push(ts uint32, data []byte, now time.Time) error {
	if a.base.IsZero() {
		a.first = ts
		// Allow one TWCC feedback interval of jitter before starting the device.
		a.base = now.Add(100*time.Millisecond + audioPeriod)
	}
	delta := int32(ts - a.first)
	i := int(delta) / samples
	if delta%samples != 0 || i >= len(a.slots) {
		return errors.New("invalid Opus timestamp jump")
	}
	if i >= a.index && !now.After(a.deadline(i)) && a.slots[i] == nil {
		a.slots[i] = data
	}
	return nil
}

func (a *speaker) present(r *run, pcm []byte, clock func() time.Time) error {
	// A nil slot invokes libopus packet loss concealment.
	if err := r.c.decodeAudio(a.slots[a.index], pcm); err != nil {
		return err
	}
	at := a.base.Add(time.Duration(a.index) * audioPeriod)
	now := clock()
	if a.index == 0 || now.After(at) {
		// Only a real device underrun can interrupt contiguous playback.
		if now.After(at) {
			a.base = a.base.Add(now.Sub(at))
			at = now
		}
		r.times.Audio = append(r.times.Audio, block{a.index * samples, r.ms(at)})
	}
	a.slots[a.index] = nil
	a.index++
	_, err := r.audio.output.Write(pcm)
	return err
}

func (r *run) ms(t time.Time) float64 { return float64(t.Sub(r.origin)) / float64(time.Millisecond) }

func (r *run) capture(incoming <-chan packet, sent <-chan error) error {
	// Match Pion's NACK history and allow a report interval plus a round trip
	// on epoch 1's longest propagation path (3g, 75 ms each way).
	const reorder = 100*time.Millisecond + 2*75*time.Millisecond
	video := samplebuilder.New(512, &payload.H264Packet{}, 90000, samplebuilder.WithMaxTimeDelay(reorder))
	frame := make([]byte, frameBytes)
	pcm := make([]byte, samples*2)
	sink := speaker{slots: make([][]byte, r.audio.count)}
	var ssrc uint32
	var lastPLI time.Time
	var idle, tail, display, audio <-chan time.Time
	var pending []*media.Sample
	var firstVideo uint32
	var drained bool
	finished := 0
	for {
		if !sink.base.IsZero() {
			if audio == nil && sink.index < len(sink.slots) {
				audio = time.After(time.Until(sink.deadline(sink.index)))
			}
			if display == nil && len(pending) > 0 {
				// Keep the first video RTP time even if the first decodable picture comes later.
				offset := time.Duration(int32(pending[0].PacketTimestamp-firstVideo)) * time.Second / 90000
				display = time.After(time.Until(sink.base.Add(offset)))
			}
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
				if err := sink.push(p.data.Timestamp, p.data.Payload, time.Now()); err != nil {
					return err
				}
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
			idle = nil
		case <-tail:
			drained = true
		case <-audio:
			audio = nil
			if err := sink.present(r, pcm, time.Now); err != nil {
				return err
			}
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
		for s := video.Pop(); s != nil; s = video.Pop() {
			if int32(s.PacketTimestamp-firstVideo) > int32(r.video.count*(90000/fps)) {
				return errors.New("H.264 timestamp outside clip")
			}
			pending = append(pending, s)
		}
		if drained && (r.video.received == 0 || r.audio.received == 0) {
			return errors.New("missing negotiated RTP track")
		}
		if drained && len(pending) == 0 && sink.index == len(sink.slots) {
			time.Sleep(time.Until(sink.base.Add(time.Duration(sink.index) * audioPeriod)))
			return nil
		}
	}
}
