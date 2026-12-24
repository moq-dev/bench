package main

import (
	"errors"
	"fmt"
	"net/netip"
	"time"

	"github.com/pion/interceptor"
	"github.com/pion/interceptor/pkg/cc"
	"github.com/pion/interceptor/pkg/gcc"
	"github.com/pion/webrtc/v4"
)

var videoCodec = webrtc.RTPCodecParameters{
	RTPCodecCapability: webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeH264, ClockRate: 90000, SDPFmtpLine: "level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f"},
	PayloadType:        106,
}
var audioCodec = webrtc.RTPCodecParameters{
	RTPCodecCapability: webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeOpus, ClockRate: 48000, Channels: 2},
	PayloadType:        111,
}

type peer struct {
	*webrtc.PeerConnection
	bwe       cc.BandwidthEstimator
	connected chan struct{}
}

func newPeer(send bool) (*peer, error) {
	p := &peer{connected: make(chan struct{}, 1)}
	m := &webrtc.MediaEngine{}
	if err := m.RegisterCodec(videoCodec, webrtc.RTPCodecTypeVideo); err != nil {
		return nil, err
	}
	if err := m.RegisterCodec(audioCodec, webrtc.RTPCodecTypeAudio); err != nil {
		return nil, err
	}
	reg := &interceptor.Registry{}
	if send {
		f, err := cc.NewInterceptor(func() (cc.BandwidthEstimator, error) {
			// Start at the runner's middle 720p calibration point.
			// H.264 Annex A, Table A-1 caps Baseline Level 3.1 at 14 Mbit/s.
			return gcc.NewSendSideBWE(
				gcc.SendSideBWEInitialBitrate(2500000+opusRate),
				gcc.SendSideBWEMaxBitrate(14000000+opusRate),
			)
		})
		if err != nil {
			return nil, err
		}
		f.OnNewPeerConnection(func(_ string, bwe cc.BandwidthEstimator) { p.bwe = bwe })
		reg.Add(f)
		if err = webrtc.ConfigureTWCCHeaderExtensionSender(m, reg); err != nil {
			return nil, err
		}
	}
	if err := webrtc.RegisterDefaultInterceptors(m, reg); err != nil {
		return nil, err
	}
	var settings webrtc.SettingEngine
	settings.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	api := webrtc.NewAPI(webrtc.WithMediaEngine(m), webrtc.WithInterceptorRegistry(reg), webrtc.WithSettingEngine(settings))
	var err error
	if p.PeerConnection, err = api.NewPeerConnection(webrtc.Configuration{}); err != nil {
		return nil, err
	}
	p.OnConnectionStateChange(func(s webrtc.PeerConnectionState) {
		if s == webrtc.PeerConnectionStateConnected {
			select {
			case p.connected <- struct{}{}:
			default:
			}
		}
	})
	return p, nil
}

// describe sets a local description and publishes it with every gathered candidate.
func (p *peer) describe(c control, name string, sdp webrtc.SessionDescription) error {
	gathered := webrtc.GatheringCompletePromise(p.PeerConnection)
	if err := p.SetLocalDescription(sdp); err != nil {
		return err
	}
	<-gathered
	return c.write(name, p.LocalDescription())
}

func (p *peer) accept(c control, name string) error {
	var sdp webrtc.SessionDescription
	if err := c.wait(name, &sdp); err != nil {
		return err
	}
	return p.SetRemoteDescription(sdp)
}

func (p *peer) connect(c control, offer bool) error {
	if offer {
		if p.bwe == nil {
			for _, kind := range []webrtc.RTPCodecType{webrtc.RTPCodecTypeVideo, webrtc.RTPCodecTypeAudio} {
				if _, err := p.AddTransceiverFromKind(kind, webrtc.RTPTransceiverInit{Direction: webrtc.RTPTransceiverDirectionRecvonly}); err != nil {
					return err
				}
			}
		}
		sdp, err := p.CreateOffer(nil)
		if err != nil {
			return err
		}
		if err = p.describe(c, "offer.json", sdp); err != nil {
			return err
		}
		if err = p.accept(c, "answer.json"); err != nil {
			return err
		}
	} else {
		if err := p.accept(c, "offer.json"); err != nil {
			return err
		}
		sdp, err := p.CreateAnswer(nil)
		if err != nil {
			return err
		}
		if err = p.describe(c, "answer.json", sdp); err != nil {
			return err
		}
	}
	select {
	case <-p.connected:
		return nil
	case <-time.After(20 * time.Second):
		return fmt.Errorf("WebRTC startup failed: %s", p.ConnectionState())
	}
}

type route struct {
	Local  netip.AddrPort `json:"local"`
	Remote netip.AddrPort `json:"remote"`
}

// selected reports the nominated pair, which must join the two veth addresses.
func (p *peer) selected(near, far netip.Addr) (route, string, error) {
	pair, ok := p.SCTP().Transport().ICETransport().GetSelectedCandidatePairStats()
	if !ok || !pair.Nominated || pair.State != webrtc.StatsICECandidatePairStateSucceeded {
		return route{}, "", errors.New("no nominated ICE pair")
	}
	stats := p.GetStats()
	local, lok := stats[pair.LocalCandidateID].(webrtc.ICECandidateStats)
	remote, rok := stats[pair.RemoteCandidateID].(webrtc.ICECandidateStats)
	if !lok || !rok || local.Protocol != "udp" || remote.Protocol != "udp" {
		return route{}, "", fmt.Errorf("unexpected ICE candidates: %+v %+v", local, remote)
	}
	endpoint := func(c webrtc.ICECandidateStats) netip.AddrPort {
		ip, _ := netip.ParseAddr(c.IP)
		return netip.AddrPortFrom(ip, uint16(c.Port))
	}
	selected := route{endpoint(local), endpoint(remote)}
	if selected.Local.Addr() != near || selected.Remote.Addr() != far {
		return route{}, "", fmt.Errorf("unexpected ICE route %+v", selected)
	}
	return selected, "webrtc-" + remote.Protocol, nil
}
