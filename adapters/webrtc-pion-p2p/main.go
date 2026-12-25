package main

import (
	"errors"
	"flag"
	"fmt"
	"log"
	"math/rand/v2"
	"net/netip"
	"runtime/debug"
	"sync"
	"sync/atomic"

	"github.com/pion/rtcp"
	"github.com/pion/webrtc/v4"
)

type run struct {
	video, audio stream
	*peer
	c         codecs
	control   control
	clock     clock
	times     timestamps
	feedback  atomic.Uint64
	rtcpError chan error
	mixer        bool // play through LiveKit's media-sdk
	minLatencyMs int
	maxLatencyMs int
	playout      map[string]any
}

// rtpStart carries each track's randomized first timestamp, like RTSP's RTP-Info.
type rtpStart struct {
	Video uint32 `json:"video"`
	Audio uint32 `json:"audio"`
}

type origin struct {
	MS float64 `json:"origin_ms"`
}

func (r *run) add(s *stream, id string) error {
	// Preserve the randomized RTP origins so a lost first packet on either
	// track cannot change the relationship between their clocks.
	s.start = rand.Uint32()
	track, err := webrtc.NewTrackLocalStaticSample(s.codec.RTPCodecCapability, id, "pion", webrtc.WithRTPTimestamp(s.start))
	if err != nil {
		return err
	}
	s.track = track
	sender, err := r.AddTrack(track)
	if err != nil {
		return err
	}
	// Reading RTCP also drives the congestion-control and NACK interceptors.
	go func() {
		for {
			packets, _, err := sender.ReadRTCP()
			if err != nil {
				r.rtcpError <- fmt.Errorf("%s RTCP: %w", id, err)
				return
			}
			for _, p := range packets {
				switch p.(type) {
				case *rtcp.TransportLayerCC:
					r.feedback.Add(1)
				case *rtcp.PictureLossIndication, *rtcp.FullIntraRequest:
					r.c.keyframe.Store(true)
				}
			}
		}
	}()
	return nil
}

func (r *run) kbps() int {
	// x264's reconfiguration API uses whole kbit/s.
	return max(1, min(videoRate, r.bwe.mediaBitrate()-opusRate)/1000)
}

func (r *run) send(offer bool) error {
	if err := r.add(&r.video, "video"); err != nil {
		return err
	}
	if err := r.add(&r.audio, "audio"); err != nil {
		return err
	}
	if err := r.c.openEncoders(r.kbps()); err != nil {
		return err
	}
	if err := r.control.write("rtp.json", rtpStart{r.video.start, r.audio.start}); err != nil {
		return err
	}
	if err := r.connect(r.control, offer); err != nil {
		return err
	}
	// Both roles must have finished DTLS, or the receiver drops early media.
	if err := r.control.wait("receiving.json", &struct{}{}); err != nil {
		return err
	}
	var err error
	if r.clock, err = newClock(); err != nil {
		return err
	}
	if err = r.control.write("origin.json", origin{r.clock.start}); err != nil {
		return err
	}
	sent := make(chan error, 2)
	var wg sync.WaitGroup
	defer wg.Wait()
	wg.Go(func() {
		sent <- r.video.play(r.clock.at, func(raw []byte, index int) ([]byte, error) {
			return r.c.encodeVideo(raw, index, r.kbps())
		})
	})
	wg.Go(func() { sent <- r.audio.play(r.clock.at, r.c.encodeAudio) })
	for range 2 {
		select {
		case err = <-sent:
		case err = <-r.rtcpError:
		}
		if err != nil {
			return err
		}
	}
	return r.control.write("sent.json", struct{}{})
}

func (r *run) receive(offer bool) (err error) {
	if r.clock, err = newClock(); err != nil {
		return err
	}
	if err = r.c.openDecoders(); err != nil {
		return err
	}
	done := make(chan struct{})
	defer close(done)
	incoming := receive(r.peer, done)
	if err = r.connect(r.control, offer); err != nil {
		return err
	}
	var start rtpStart
	if err = r.control.wait("rtp.json", &start); err != nil {
		return err
	}
	r.video.start, r.audio.start = start.Video, start.Audio
	if err = r.control.write("receiving.json", struct{}{}); err != nil {
		return err
	}
	sent := make(chan error, 1)
	go func() { sent <- r.control.wait("sent.json", &struct{}{}) }()
	if err = r.capture(incoming, sent); err != nil {
		return err
	}
	var first origin
	if err = r.control.wait("origin.json", &first); err != nil {
		return err
	}
	r.times.Origin = first.MS
	return nil
}

// The rows this program runs, and the modules whose versions each reports.
var rows = map[string]map[string]string{
	"webrtc-pion-p2p":          {"pion": "github.com/pion/webrtc/v4"},
	"webrtc-pion-mediasdk-p2p": {"pion": "github.com/pion/webrtc/v4", "media-sdk": "github.com/livekit/media-sdk"},
}

func version(module string) (string, error) {
	if info, ok := debug.ReadBuildInfo(); ok {
		for _, d := range info.Deps {
			if d.Path == module && d.Replace == nil && d.Version != "" {
				return d.Version, nil
			}
		}
	}
	return "", fmt.Errorf("no pinned %s version in build info", module)
}

func execute() (err error) {
	adapter := flag.String("adapter", "webrtc-pion-p2p", "row to run, which selects the audio player")
	role := flag.String("role", "", "impaired or peer end of the veth")
	mode := flag.String("mode", "", "whether the impaired role sends or receives")
	local := flag.String("local-ip", "", "this role's veth address")
	remote := flag.String("peer-ip", "", "the other role's veth address")
	cp := flag.String("control-dir", "", "out-of-band signaling")
	iv := flag.String("input-video", "", "stamped Y4M")
	ia := flag.String("input-audio", "", "stamped WAV")
	ov := flag.String("output-video", "", "decoded Y4M")
	oa := flag.String("output-audio", "", "decoded WAV")
	mp := flag.String("manifest-out", "", "session observations")
	tp := flag.String("timestamps-out", "", "playout clock")
	minLat := flag.Int("min-latency-ms", -1, "requested playout floor in ms")
	maxLat := flag.Int("max-latency-ms", -1, "requested playout ceiling in ms")
	flag.Parse()
	offer := *role == "impaired"
	send := offer == (*mode == "sender")
	near, e1 := netip.ParseAddr(*local)
	far, e2 := netip.ParseAddr(*remote)
	if flag.NArg() != 0 || rows[*adapter] == nil || (!offer && *role != "peer") || (*mode != "sender" && *mode != "receiver") ||
		errors.Join(e1, e2) != nil || *cp == "" || *mp == "" || send != (*iv != "" && *ia != "") || send == (*ov != "" && *oa != "" && *tp != "") {
		return errors.New("invalid runner arguments")
	}
	r := &run{
		control:      control(*cp),
		rtcpError:    make(chan error, 2),
		mixer:        *adapter == "webrtc-pion-mediasdk-p2p",
		minLatencyMs: *minLat,
		maxLatencyMs: *maxLat,
		times:        timestamps{Video: []picture{}, Audio: []block{}},
	}
	defer r.c.close()
	defer func() { err = errors.Join(err, r.video.close(), r.audio.close()) }()
	if send {
		if err = errors.Join(r.video.source(*iv, videoCodec), r.audio.source(*ia, audioCodec)); err != nil {
			return err
		}
		if r.video.count*rate != r.audio.count*samples*fps {
			return errors.New("mismatched source durations")
		}
	} else if err = errors.Join(r.video.sink(*ov, videoCodec), r.audio.sink(*oa, audioCodec)); err != nil {
		return err
	}
	versions := map[string]string{}
	for name, module := range rows[*adapter] {
		if versions[name], err = version(module); err != nil {
			return err
		}
	}
	if r.peer, err = newPeer(send); err != nil {
		return err
	}
	defer func() { err = errors.Join(err, r.Close()) }()
	manifest := map[string]any{
		"adapter": *adapter, "topology": "p2p", "mode": *mode,
		"versions": versions,
	}
	if send {
		err = r.send(offer)
	} else {
		err = r.receive(offer)
	}
	if err != nil {
		return err
	}
	if manifest["ice_pair"], manifest["transport"], err = r.selected(near, far); err != nil {
		return err
	}
	if send {
		// Keep pacing and answering NACKs until the receiver has drained.
		if err = r.control.wait("received.json", &struct{}{}); err != nil {
			return err
		}
		if r.feedback.Load() == 0 {
			return errors.New("no transport-cc reports from receiver")
		}
		direction := "up"
		if !offer {
			direction = "down"
		}
		manifest["encoder"] = r.c.encoderName()
		manifest["encoded_bytes"] = map[string]int{direction: r.video.sent + r.audio.sent}
		manifest["twcc_reports"] = r.feedback.Load()
		manifest["gcc"] = r.bwe.GetStats()
	} else {
		if err = writeJSON(*tp, r.times); err != nil {
			return err
		}
		manifest["video_codec"], manifest["audio_codec"] = r.video.negotiated, r.audio.negotiated
		manifest["decoder"] = r.c.decoderName()
		if r.mixer {
			manifest["playout"] = r.playout
		}
		if r.minLatencyMs >= 0 || r.maxLatencyMs >= 0 {
			var reqMin, reqMax, appMax any
			if r.minLatencyMs >= 0 {
				reqMin = r.minLatencyMs
			}
			if r.maxLatencyMs >= 0 {
				reqMax = r.maxLatencyMs
				appMax = r.maxLatencyMs
			}
			// Neither bare Pion nor media-sdk's fixed mixer enforces an arbitrary floor.
			manifest["latency_budget"] = map[string]any{
				"requested_min_ms": reqMin,
				"requested_max_ms": reqMax,
				"applied_min_ms":   nil,
				"applied_max_ms":   appMax,
			}
		}
		manifest["received_payload_bytes"] = r.video.received + r.audio.received
	}
	if err = writeJSON(*mp, manifest); err != nil {
		return err
	}
	if send {
		return nil
	}
	return r.control.write("received.json", struct{}{})
}

func main() {
	if err := execute(); err != nil {
		log.Fatal(err)
	}
}
