package main

import (
	"context"
	"errors"
	"fmt"
	"net"
	"regexp"
	"strings"
	"sync"
	"time"

	"github.com/pion/ice/v4"
	"github.com/pion/interceptor"
	"github.com/pion/transport/v5/stdnet"
	"github.com/pion/webrtc/v4"
	"github.com/pion/webrtc/v4/pkg/media"
)

var opusCodec = webrtc.RTPCodecParameters{
	RTPCodecCapability: webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeOpus, ClockRate: rate, Channels: 2},
	PayloadType:        111,
}

type route struct {
	Local  string `json:"local"`
	Remote string `json:"remote"`
}

type peer struct {
	*webrtc.PeerConnection
	net       *stdnet.Net
	track     *webrtc.TrackLocalStaticSample
	codec     *codec
	speaker   speaker
	incoming  chan arrival
	connected chan struct{}
	failed    chan error

	sync.Mutex
	routes         []route
	signaling      []signal
	restarts       int
	sent           int
	received       int
	mime           string
	readRTCP       int
	mediaInterface string
	rebindDetected float64
}

// newPeer binds the agent's mux when given one. The caller gathers ordinary
// host candidates on whatever address the media interface currently has.
func newPeer(ctx context.Context, bind string, mux ice.UDPMux, floor time.Duration) (*peer, error) {
	codec, err := newCodec()
	if err != nil {
		return nil, err
	}
	m := &webrtc.MediaEngine{}
	if err := m.RegisterCodec(opusCodec, webrtc.RTPCodecTypeAudio); err != nil {
		return nil, err
	}
	reg := &interceptor.Registry{}
	if err := webrtc.RegisterDefaultInterceptors(m, reg); err != nil {
		return nil, err
	}
	interfaceName, err := interfaceOf(bind)
	if err != nil {
		return nil, err
	}
	p := &peer{codec: codec, speaker: speaker{floor: floor, blocks: make([]block, 0)}, mediaInterface: interfaceName, incoming: make(chan arrival, 1024),
		connected: make(chan struct{}, 1), failed: make(chan error, 1)}
	if p.net, err = stdnet.NewNet(); err != nil {
		return nil, err
	}
	var settings webrtc.SettingEngine
	settings.SetNet(p.net)
	settings.SetInterfaceFilter(func(name string) bool { return name == interfaceName })
	settings.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	if mux != nil {
		settings.SetICEUDPMux(mux)
	}
	api := webrtc.NewAPI(webrtc.WithMediaEngine(m), webrtc.WithInterceptorRegistry(reg), webrtc.WithSettingEngine(settings))
	if p.PeerConnection, err = api.NewPeerConnection(webrtc.Configuration{}); err != nil {
		return nil, err
	}
	if p.track, err = webrtc.NewTrackLocalStaticSample(opusCodec.RTPCodecCapability, "voice", "pion"); err != nil {
		return nil, err
	}
	sender, err := p.AddTrack(p.track)
	if err != nil {
		return nil, err
	}
	// Reading RTCP drives the default interceptors.
	go func() {
		for {
			packets, _, err := sender.ReadRTCP()
			if err != nil {
				return
			}
			p.Lock()
			p.readRTCP += len(packets)
			p.Unlock()
		}
	}()
	sender.Transport().ICETransport().OnSelectedCandidatePairChange(func(pair *webrtc.ICECandidatePair) {
		p.Lock()
		defer p.Unlock()
		p.routes = append(p.routes, route{address(pair.Local), address(pair.Remote)})
	})
	p.OnConnectionStateChange(func(s webrtc.PeerConnectionState) {
		switch s {
		case webrtc.PeerConnectionStateConnected:
			select {
			case p.connected <- struct{}{}:
			default:
			}
		case webrtc.PeerConnectionStateFailed:
			p.fail(errors.New("WebRTC connection failed"))
		}
	})
	p.OnTrack(func(t *webrtc.TrackRemote, _ *webrtc.RTPReceiver) {
		for {
			packet, _, err := t.ReadRTP()
			if err != nil {
				return
			}
			p.Lock()
			p.mime = strings.ToLower(t.Codec().MimeType)
			p.Unlock()
			select {
			case p.incoming <- arrival{packet, time.Now()}:
			case <-ctx.Done():
				return
			}
		}
	})
	return p, nil
}

func (p *peer) fail(err error) {
	select {
	case p.failed <- err:
	default:
	}
}

func address(c *webrtc.ICECandidate) string { return fmt.Sprintf("%s:%d", c.Address, c.Port) }

func interfaceOf(ip string) (string, error) {
	interfaces, err := net.Interfaces()
	if err != nil {
		return "", err
	}
	for _, i := range interfaces {
		addresses, err := i.Addrs()
		if err != nil {
			return "", err
		}
		for _, a := range addresses {
			if n, ok := a.(*net.IPNet); ok && n.IP.String() == ip {
				return i.Name, nil
			}
		}
	}
	return "", fmt.Errorf("no interface holds %s", ip)
}

func (p *peer) selected() route {
	p.Lock()
	defer p.Unlock()
	if len(p.routes) == 0 {
		return route{}
	}
	return p.routes[len(p.routes)-1]
}

// describe waits for gathering, so every description carries its candidates.
func (p *peer) describe(d webrtc.SessionDescription) (*webrtc.SessionDescription, error) {
	gathered := webrtc.GatheringCompletePromise(p.PeerConnection)
	if err := p.SetLocalDescription(d); err != nil {
		return nil, err
	}
	<-gathered
	return p.LocalDescription(), nil
}

// source returns one frame of the live microphone or synthesized reply.
type source func(index int) []int16

// send encodes each frame once its last sample has been captured. It returns
// when the source ends. Callers learn when each frame enters the track through wrote.
func (p *peer) send(ctx context.Context, origin time.Time, next source, wrote func(at time.Time) error) error {
	for i := 0; ; i++ {
		select {
		case <-ctx.Done():
			return nil
		case <-time.After(time.Until(origin.Add(time.Duration(i+1) * period))):
		}
		pcm := next(i)
		if pcm == nil {
			return nil
		}
		if wrote != nil {
			if err := wrote(time.Now()); err != nil {
				return err
			}
		}
		data, err := p.codec.encode(pcm)
		if err != nil {
			return err
		}
		if err := p.track.WriteSample(media.Sample{Data: data, Duration: period}); err != nil {
			return err
		}
		p.Lock()
		p.sent += len(data)
		p.Unlock()
	}
}

// listen plays the incoming track until ctx ends.
func (p *peer) listen(ctx context.Context) error {
	for {
		var due <-chan time.Time
		if len(p.speaker.queue) > 0 {
			target := p.speaker.end
			if !p.speaker.started && p.speaker.floor > 0 {
				target = p.speaker.firstAt.Add(p.speaker.floor)
			}
			due = time.After(time.Until(target))
		}
		select {
		case <-ctx.Done():
			return nil
		case a := <-p.incoming:
			p.received += len(a.Payload)
			p.speaker.push(a.Packet, a.at)
		case <-due:
		}
		for {
			packet, at := p.speaker.pop(time.Now())
			if packet == nil {
				break
			}
			pcm, err := p.codec.decode(packet.Payload)
			if err != nil {
				return err
			}
			p.speaker.play(pcm, packet.at, at)
		}
	}
}

type features struct {
	RED  bool `json:"red"`
	FEC  bool `json:"inband_fec"`
	DRED bool `json:"dred"`
	NACK bool `json:"audio_nack"`
}

var patterns = [...]*regexp.Regexp{
	regexp.MustCompile(`(?mi)^a=rtpmap:\d+ red/48000`),
	regexp.MustCompile(`(?mi)^a=fmtp:\d+ .*\buseinbandfec=1\b`),
	regexp.MustCompile(`(?mi)^a=(fmtp|rtpmap):\d+ .*\bdred\b`),
	regexp.MustCompile(`(?mi)^a=rtcp-fb:\d+ nack\s*$`),
}

// negotiated reports what both descriptions of this audio-only session offer.
func negotiated(local, remote string) features {
	both := func(i int) bool { return patterns[i].MatchString(local) && patterns[i].MatchString(remote) }
	return features{both(0), both(1), both(2), both(3)}
}
