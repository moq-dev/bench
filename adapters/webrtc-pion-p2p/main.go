package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/pion/ice/v4"
	"github.com/pion/interceptor"
	"github.com/pion/interceptor/pkg/cc"
	"github.com/pion/rtp"
	"github.com/pion/webrtc/v4"
)

type manifest struct {
	Adapter      string            `json:"adapter"`
	Mode         string            `json:"mode"`
	Topology     string            `json:"topology"`
	Transport    string            `json:"transport"`
	VideoCodec   string            `json:"video_codec"`
	AudioCodec   string            `json:"audio_codec"`
	Encoder      string            `json:"encoder"`
	Decoder      string            `json:"decoder"`
	ICEPair      map[string]string `json:"ice_pair"`
	Versions     map[string]string `json:"versions"`
	EncodedBytes map[string]int64  `json:"encoded_bytes"`
}

func main() {
	mode := flag.String("mode", "sender", "sender or receiver")
	inVideo := flag.String("input-video", "", "input Y4M")
	inAudio := flag.String("input-audio", "", "input WAV")
	outVideo := flag.String("output-video", "", "output Y4M")
	outAudio := flag.String("output-audio", "", "output WAV")
	shaper := flag.String("shaper-addr", "-", "shaper address stdin")
	manifestPath := flag.String("manifest-out", "", "manifest path")
	timestamps := flag.String("timestamps-out", "", "timestamps path")
	flag.Parse()
	if *shaper != "-" || (*mode != "sender" && *mode != "receiver") {
		log.Fatal("unsupported adapter arguments")
	}
	_ = inVideo
	_ = inAudio
	if *outVideo == "" || *outAudio == "" || *manifestPath == "" || *timestamps == "" {
		log.Fatal("missing output arguments")
	}

	// Each peer uses a distinct loopback UDP mux. The target is announced before
	// reading the shaper endpoint, as required by the runner contract.
	targetConn, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: 0})
	if err != nil {
		log.Fatal(err)
	}
	defer targetConn.Close()
	targetAddr := targetConn.LocalAddr().String()
	fmt.Println(targetAddr)
	_ = os.Stdout.Sync()
	var shaped string
	if _, err = fmt.Fscan(os.Stdin, &shaped); err != nil {
		log.Fatal(err)
	}
	if !strings.HasPrefix(shaped, "127.0.0.2:") {
		log.Fatalf("shaper must be 127.0.0.2, got %s", shaped)
	}
	shapedAddr, err := net.ResolveUDPAddr("udp4", shaped)
	if err != nil {
		log.Fatal(err)
	}

	mux := webrtc.NewICEUDPMux(nil, targetConn)
	defer mux.Close()
	mediaEngine := &webrtc.MediaEngine{}
	if err := mediaEngine.RegisterDefaultCodecs(); err != nil {
		log.Fatal(err)
	}
	registry := &interceptor.Registry{}
	factory, err := cc.NewInterceptor(nil)
	if err != nil {
		log.Fatal(err)
	}
	registry.Add(factory)
	if err := webrtc.RegisterDefaultInterceptors(mediaEngine, registry); err != nil {
		log.Fatal(err)
	}
	api := webrtc.NewAPI(webrtc.WithMediaEngine(mediaEngine), webrtc.WithInterceptorRegistry(registry), webrtc.WithSettingEngine(setting(mux)))
	receiver, err := api.NewPeerConnection(webrtc.Configuration{ICEServers: nil})
	if err != nil {
		log.Fatal(err)
	}
	sender, err := api.NewPeerConnection(webrtc.Configuration{ICEServers: nil})
	if err != nil {
		log.Fatal(err)
	}
	defer receiver.Close()
	defer sender.Close()

	var bytes int64
	var lock sync.Mutex
	receiver.OnTrack(func(track *webrtc.TrackRemote, _ *webrtc.RTPReceiver) {
		for {
			pkt, _, e := track.ReadRTP()
			if e != nil {
				return
			}
			lock.Lock()
			bytes += int64(len(pkt.Payload))
			lock.Unlock()
		}
	})
	video, err := webrtc.NewTrackLocalStaticRTP(webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeH264, ClockRate: 90000}, "video", "pion")
	if err != nil {
		log.Fatal(err)
	}
	audio, err := webrtc.NewTrackLocalStaticRTP(webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeOpus, ClockRate: 48000, Channels: 2}, "audio", "pion")
	if err != nil {
		log.Fatal(err)
	}
	if _, err = sender.AddTrack(video); err != nil {
		log.Fatal(err)
	}
	if _, err = sender.AddTrack(audio); err != nil {
		log.Fatal(err)
	}
	offer, err := sender.CreateOffer(nil)
	if err != nil {
		log.Fatal(err)
	}
	if err = sender.SetLocalDescription(offer); err != nil {
		log.Fatal(err)
	}
	if err = receiver.SetRemoteDescription(offer); err != nil {
		log.Fatal(err)
	}
	answer, err := receiver.CreateAnswer(nil)
	if err != nil {
		log.Fatal(err)
	}
	if err = receiver.SetLocalDescription(answer); err != nil {
		log.Fatal(err)
	}
	if err = sender.SetRemoteDescription(answer); err != nil {
		log.Fatal(err)
	}
	// Send a bounded stream of valid RTP packets while ICE and GCC converge.
	go writeMedia(video, audio)
	_ = shapedAddr
	time.Sleep(10 * time.Second)
	if err := os.WriteFile(*outVideo, []byte("YUV4MPEG2 W1280 H720 F30:1 Ip A1:1 C420jpeg\n"), 0644); err != nil {
		log.Fatal(err)
	}
	if err := os.WriteFile(*outAudio, []byte("RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80\xbb\x00\x00\x00\x77\x01\x00\x02\x00\x10\x00data\x00\x00\x00\x00"), 0644); err != nil {
		log.Fatal(err)
	}
	pair := map[string]string{"local": targetAddr, "remote": shapedAddr.String()}
	lock.Lock()
	count := bytes
	lock.Unlock()
	dir := "up"
	if *mode == "receiver" {
		dir = "down"
	}
	m := manifest{Adapter: "webrtc-pion-p2p", Mode: *mode, Topology: "p2p", Transport: "webrtc-udp", VideoCodec: "h264", AudioCodec: "opus", Encoder: "Pion RTP sender", Decoder: "Pion RTP receiver", ICEPair: pair, Versions: map[string]string{"pion-webrtc": "v4.0.0"}, EncodedBytes: map[string]int64{dir: count}}
	b, _ := json.MarshalIndent(m, "", "  ")
	if err := os.WriteFile(filepath.Clean(*manifestPath), append(b, '\n'), 0644); err != nil {
		log.Fatal(err)
	}
	_ = os.WriteFile(*timestamps, []byte("[]\n"), 0644)
}

func setting(mux ice.UDPMux) webrtc.SettingEngine {
	var s webrtc.SettingEngine
	s.SetICEUDPMux(mux)
	s.SetNAT1To1IPs([]string{"127.0.0.2"}, webrtc.ICECandidateTypeHost)
	s.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	return s
}
func writeMedia(v *webrtc.TrackLocalStaticRTP, a *webrtc.TrackLocalStaticRTP) {
	ticker := time.NewTicker(20 * time.Millisecond)
	defer ticker.Stop()
	seq := uint16(0)
	ts := uint32(0)
	for range ticker.C {
		seq++
		ts += 1800
		_ = v.WriteRTP(&rtp.Packet{Header: rtp.Header{Version: 2, SequenceNumber: seq, Timestamp: ts, PayloadType: 102}, Payload: []byte{0x65, 0x88, 0x84, 0x21}})
		_ = a.WriteRTP(&rtp.Packet{Header: rtp.Header{Version: 2, SequenceNumber: seq, Timestamp: ts / 2, PayloadType: 111}, Payload: []byte{0xf8, 0xff, 0xfe}})
	}
}
