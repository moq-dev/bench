package main

import (
	"errors"
	"fmt"
	"net"
	"net/netip"
	"strings"
	"time"

	"github.com/pion/ice/v4"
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
	mux       ice.UDPMux
	addr      netip.AddrPort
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
	conn, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		return nil, err
	}
	p.addr = conn.LocalAddr().(*net.UDPAddr).AddrPort()
	p.mux = ice.NewUDPMuxDefault(ice.UDPMuxParams{UDPConn: conn})
	var settings webrtc.SettingEngine
	settings.SetIncludeLoopbackCandidate(true)
	settings.SetICEMulticastDNSMode(ice.MulticastDNSModeDisabled)
	settings.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	settings.SetICEUDPMux(p.mux)
	api := webrtc.NewAPI(webrtc.WithMediaEngine(m), webrtc.WithInterceptorRegistry(reg), webrtc.WithSettingEngine(settings))
	p.PeerConnection, err = api.NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		p.mux.Close()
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

func (p *peer) close() error { return errors.Join(p.Close(), p.mux.Close()) }

func connect(client, target *peer, shaper netip.AddrPort) error {
	if client.bwe == nil {
		for _, kind := range []webrtc.RTPCodecType{webrtc.RTPCodecTypeVideo, webrtc.RTPCodecTypeAudio} {
			if _, err := client.AddTransceiverFromKind(kind, webrtc.RTPTransceiverInit{Direction: webrtc.RTPTransceiverDirectionRecvonly}); err != nil {
				return err
			}
		}
	}
	// Signal the original descriptions, never LocalDescription after gathering.
	// The target learns its peer reflexively from the forwarded STUN check.
	offer, err := client.CreateOffer(nil)
	if err != nil {
		return err
	}
	if strings.Contains(offer.SDP, "a=candidate:") {
		return errors.New("unexpected offer candidate")
	}
	if err = client.SetLocalDescription(offer); err != nil {
		return err
	}
	if err = target.SetRemoteDescription(offer); err != nil {
		return err
	}
	answer, err := target.CreateAnswer(nil)
	if err != nil {
		return err
	}
	if strings.Contains(answer.SDP, "a=candidate:") {
		return errors.New("unexpected answer candidate")
	}
	if err = target.SetLocalDescription(answer); err != nil {
		return err
	}
	if err = client.SetRemoteDescription(answer); err != nil {
		return err
	}
	candidate, err := ice.NewCandidateHost(&ice.CandidateHostConfig{Network: "udp", Address: shaper.Addr().String(), Port: int(shaper.Port()), Component: ice.ComponentRTP})
	if err != nil {
		return err
	}
	if err = client.AddICECandidate(webrtc.ICECandidateInit{Candidate: "candidate:" + candidate.Marshal()}); err != nil {
		return err
	}
	deadline := time.After(20 * time.Second)
	for _, p := range []*peer{client, target} {
		select {
		case <-p.connected:
		case <-deadline:
			return fmt.Errorf("WebRTC startup failed: client %s, target %s", client.ConnectionState(), target.ConnectionState())
		}
	}
	return nil
}

type route struct {
	Local  netip.AddrPort `json:"local"`
	Remote netip.AddrPort `json:"remote"`
}

func (p *peer) selected(shaper netip.AddrPort) (route, string, error) {
	pair, ok := p.SCTP().Transport().ICETransport().GetSelectedCandidatePairStats()
	if !ok || !pair.Nominated || pair.State != webrtc.StatsICECandidatePairStateSucceeded || p.ConnectionState() != webrtc.PeerConnectionStateConnected {
		return route{}, "", errors.New("no nominated ICE pair")
	}
	stats := p.GetStats()
	local, lok := stats[pair.LocalCandidateID].(webrtc.ICECandidateStats)
	remote, rok := stats[pair.RemoteCandidateID].(webrtc.ICECandidateStats)
	if !lok || !rok || local.Protocol != "udp" || remote.Protocol != "udp" || local.CandidateType != webrtc.ICECandidateTypeHost || remote.CandidateType != webrtc.ICECandidateTypeHost {
		return route{}, "", fmt.Errorf("unexpected ICE candidates: %+v %+v", local, remote)
	}
	endpoint := func(c webrtc.ICECandidateStats) netip.AddrPort {
		ip, _ := netip.ParseAddr(c.IP)
		return netip.AddrPortFrom(ip, uint16(c.Port))
	}
	selected := route{endpoint(local), endpoint(remote)}
	if selected.Local != p.addr || selected.Remote != shaper {
		return route{}, "", fmt.Errorf("unexpected ICE route %+v", selected)
	}
	return selected, "webrtc-" + remote.Protocol, nil
}
