package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"log"
	"math/rand/v2"
	"net/netip"
	"os"
	"runtime/debug"
	"sync"
	"sync/atomic"
	"time"

	"github.com/pion/rtcp"
	"github.com/pion/webrtc/v4"
)

type run struct {
	video, audio     stream
	sender, receiver *peer
	c                codecs
	origin           time.Time
	times            timestamps
	feedback         atomic.Uint64
	rtcpError        chan error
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
	sender, err := r.sender.AddTrack(track)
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
	return max(1, (r.sender.bwe.GetTargetBitrate()-opusRate)/1000)
}

func (r *run) session(client, target *peer, shaper netip.AddrPort) error {
	if err := r.add(&r.video, "video"); err != nil {
		return err
	}
	if err := r.add(&r.audio, "audio"); err != nil {
		return err
	}
	if err := r.c.open(r.kbps()); err != nil {
		return err
	}
	done := make(chan struct{})
	defer close(done)
	incoming := receive(r.receiver, done)
	if err := connect(client, target, shaper); err != nil {
		return err
	}
	if _, _, err := client.selected(shaper); err != nil {
		return err
	}
	sent := make(chan error, 2)
	var wg sync.WaitGroup
	wg.Add(2)
	defer wg.Wait()
	r.origin = time.Now()
	go func() {
		defer wg.Done()
		sent <- r.video.play(r.origin, func(raw []byte, index int) ([]byte, error) {
			return r.c.encodeVideo(raw, index, r.kbps())
		})
	}()
	go func() {
		defer wg.Done()
		sent <- r.audio.play(r.origin, r.c.encodeAudio)
	}()
	return r.capture(incoming, sent)
}

func pionVersion() (string, error) {
	if info, ok := debug.ReadBuildInfo(); ok {
		for _, d := range info.Deps {
			if d.Path == "github.com/pion/webrtc/v4" && d.Replace == nil && d.Version != "" {
				return d.Version, nil
			}
		}
	}
	return "", errors.New("no pinned Pion version in build info")
}

func writeJSON(path string, v any) error {
	b, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(path, append(b, '\n'), 0644)
}

func execute() (err error) {
	mode := flag.String("mode", "", "initiating peer")
	iv := flag.String("input-video", "", "stamped Y4M")
	ia := flag.String("input-audio", "", "stamped WAV")
	ov := flag.String("output-video", "", "decoded Y4M")
	oa := flag.String("output-audio", "", "decoded WAV")
	sh := flag.String("shaper-addr", "", "read endpoint from stdin (-)")
	mp := flag.String("manifest-out", "", "session observations")
	tp := flag.String("timestamps-out", "", "playout clock")
	flag.Parse()
	if flag.NArg() != 0 || *sh != "-" || (*mode != "sender" && *mode != "receiver") || *mp == "" || *tp == "" {
		return errors.New("invalid runner arguments")
	}
	r := &run{rtcpError: make(chan error, 2), times: timestamps{Video: []float64{}, Audio: []block{}}}
	defer r.c.close()
	defer func() { err = errors.Join(err, r.video.close(), r.audio.close()) }()
	if err = r.video.open(*iv, *ov, videoCodec); err != nil {
		return err
	}
	if err = r.audio.open(*ia, *oa, audioCodec); err != nil {
		return err
	}
	if r.video.count*rate != r.audio.count*samples*fps {
		return errors.New("mismatched source durations")
	}
	version, err := pionVersion()
	if err != nil {
		return err
	}
	target, err := newPeer(*mode == "receiver")
	if err != nil {
		return err
	}
	defer func() { err = errors.Join(err, target.close()) }()
	client, err := newPeer(*mode == "sender")
	if err != nil {
		return err
	}
	defer func() { err = errors.Join(err, client.close()) }()
	if _, err = fmt.Println(target.addr); err != nil {
		return err
	}
	line, err := bufio.NewReader(os.Stdin).ReadSlice('\n')
	if err != nil {
		return err
	}
	shaper, err := netip.ParseAddrPort(string(line[:len(line)-1]))
	if err != nil || shaper.Addr() != netip.MustParseAddr("127.0.0.2") || shaper.Port() == 0 {
		return errors.New("expected a bound shaper on 127.0.0.2")
	}

	r.sender, r.receiver = client, target
	role, direction := "sender", "up"
	if client.bwe == nil {
		r.sender, r.receiver = target, client
		role, direction = "receiver", "down"
	}
	if err = r.session(client, target, shaper); err != nil {
		return err
	}
	pair, transport, err := client.selected(shaper)
	if err != nil {
		return err
	}
	if r.feedback.Load() == 0 {
		return errors.New("no transport-cc reports from receiver")
	}
	encoder, decoder := r.c.backends()
	if err = writeJSON(*tp, r.times); err != nil {
		return err
	}
	return writeJSON(*mp, map[string]any{
		"adapter": "webrtc-pion-p2p", "topology": "p2p", "mode": role, "transport": transport,
		"ice_pair": pair, "versions": map[string]string{"pion": version},
		"video_codec": r.video.negotiated, "audio_codec": r.audio.negotiated,
		"encoder": encoder, "decoder": decoder,
		"encoded_bytes":          map[string]int{direction: r.video.sent + r.audio.sent},
		"received_payload_bytes": r.video.received + r.audio.received,
		"twcc_reports":           r.feedback.Load(), "gcc": r.sender.bwe.GetStats(),
	})
}

func main() {
	if err := execute(); err != nil {
		log.Fatal(err)
	}
}
