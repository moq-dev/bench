package main

import (
	"errors"
	"fmt"
	"net/netip"
	"time"

	"github.com/pion/interceptor"
	"github.com/pion/interceptor/pkg/cc"
	"github.com/pion/interceptor/pkg/gcc"
	"github.com/pion/interceptor/pkg/nack"
	"github.com/pion/webrtc/v4"
)

var videoCodec = webrtc.RTPCodecParameters{
	RTPCodecCapability: webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeH264, ClockRate: 90000, SDPFmtpLine: "level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f"},
	PayloadType:        106,
}

// As in Pion's default codecs. Without RTX, a packet resent twice repeats its sequence
// number, and SRTP discards the copy before the receiver can acknowledge it to GCC.
var repairCodec = webrtc.RTPCodecParameters{
	RTPCodecCapability: webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeRTX, ClockRate: 90000, SDPFmtpLine: "apt=106"},
	PayloadType:        107,
}
var audioCodec = webrtc.RTPCodecParameters{
	RTPCodecCapability: webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeOpus, ClockRate: 48000, Channels: 2},
	PayloadType:        111,
}

// estimator is Pion's GCC. SendSideBWE gives its pacer a writer for the media SSRC only, so
// the pacer drops every retransmission: https://github.com/pion/interceptor/issues/406
type estimator struct{ *gcc.SendSideBWE }

func (e estimator) AddStream(info *interceptor.StreamInfo, writer interceptor.RTPWriter) interceptor.RTPWriter {
	if info.SSRCRetransmission != 0 {
		repair := *info
		repair.SSRC = info.SSRCRetransmission
		e.SendSideBWE.AddStream(&repair, writer)
	}
	return e.SendSideBWE.AddStream(info, writer)
}

func newEstimator() (cc.BandwidthEstimator, error) {
	// Start at the runner's middle 720p calibration point.
	// H.264 Annex A, Table A-1 caps Baseline Level 3.1 at 14 Mbit/s.
	bwe, err := gcc.NewSendSideBWE(
		gcc.SendSideBWEInitialBitrate(2500000+opusRate),
		gcc.SendSideBWEMaxBitrate(14000000+opusRate),
	)
	return estimator{bwe}, err
}

type peer struct {
	*webrtc.PeerConnection
	bwe       cc.BandwidthEstimator
	connected chan struct{}
}

func newPeer(send bool) (*peer, error) {
	p := &peer{connected: make(chan struct{}, 1)}
	m := &webrtc.MediaEngine{}
	for _, codec := range []webrtc.RTPCodecParameters{videoCodec, repairCodec} {
		if err := m.RegisterCodec(codec, webrtc.RTPCodecTypeVideo); err != nil {
			return nil, err
		}
	}
	if err := m.RegisterCodec(audioCodec, webrtc.RTPCodecTypeAudio); err != nil {
		return nil, err
	}
	reg := &interceptor.Registry{}
	if send {
		f, err := cc.NewInterceptor(newEstimator)
		if err != nil {
			return nil, err
		}
		f.OnNewPeerConnection(func(_ string, bwe cc.BandwidthEstimator) { p.bwe = bwe })
		reg.Add(f)
		if err = webrtc.ConfigureTWCCHeaderExtensionSender(m, reg); err != nil {
			return nil, err
		}
	}
	// Pion never learns that RTX filled a gap, so by default it asks until the packet leaves
	// its history: https://github.com/pion/interceptor/issues/320. Every request past the
	// first then costs a copy of a packet that mostly arrived.
	limit := webrtc.WithNackGeneratorOptions(nack.GeneratorMaxNacksPerPacket(maxNacks))
	if err := webrtc.RegisterDefaultInterceptorsWithOptions(m, reg, limit); err != nil {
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

// roundTrip is ICE's latest measurement on the path in use. A receiver has no RTCP one.
func (p *peer) roundTrip() time.Duration {
	pair, _ := p.SCTP().Transport().ICETransport().GetSelectedCandidatePairStats()
	return time.Duration(pair.CurrentRoundTripTime * float64(time.Second))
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
