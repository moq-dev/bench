// Voice AI over Pion WebRTC: a native caller and a single-port agent.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httptrace"
	"os"
	"path/filepath"
	"runtime/debug"
	"strings"
	"sync"
	"time"

	"github.com/pion/ice/v4"
	"github.com/pion/webrtc/v4"
	"golang.org/x/sys/unix"
)

type config struct {
	Adapter      string         `json:"adapter"`
	Role         string         `json:"role"`
	BindIP       string         `json:"bind_ip"`
	Endpoint     string         `json:"impairment_endpoint"`
	MinLatencyMS int            `json:"min_latency_ms"`
	OutputDir    string         `json:"output_dir"`
	ManifestOut  string         `json:"manifest_out"`
	EventsOut    string         `json:"events_out"`
	ControlDir   string         `json:"control_dir"`
	InputAudio   string         `json:"input_audio"`
	PeerAudioMS  float64        `json:"peer_audio_ms"`
	CallMode     string         `json:"call_mode"`
	Epoch        int            `json:"epoch"`
	RecoveryMS   int            `json:"recovery_timeout_ms"`
	Metadata     map[string]any `json:"metadata"`
}

// The deepest queue in voice-epoch-1 (cellular-deep) holds 2 s.
const queueTail = 2 * time.Second

// monotonicMS maps Go's monotonic readings onto the host's CLOCK_MONOTONIC.
var monotonicMS = func() func(time.Time) float64 {
	var ts unix.Timespec
	if err := unix.ClockGettime(unix.CLOCK_MONOTONIC, &ts); err != nil {
		panic(err)
	}
	base := time.Now()
	return func(t time.Time) float64 { return float64(ts.Nano()+t.Sub(base).Nanoseconds()) / 1e6 }
}()

func (c *config) emit(event string, at time.Time) error {
	f, err := os.OpenFile(c.EventsOut, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0644)
	if err != nil {
		return err
	}
	defer f.Close()
	line, err := json.Marshal(map[string]any{"event": event, "monotonic_ms": monotonicMS(at)})
	if err != nil {
		return err
	}
	_, err = f.Write(append(line, '\n'))
	return err
}

func writeJSON(path string, v any) error {
	raw, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(path, append(raw, '\n'), 0644)
}

// frames pads pcm to whole frames. Past its end the source yields silence
// while live, and nil otherwise. When !live, append one trailing silent frame
// so libopus flushes its 6.5 ms (312-sample) lookahead cleanly.
func frames(pcm []int16, live bool) source {
	count := (len(pcm) + samples - 1) / samples
	if !live {
		count++
	}
	return func(i int) []int16 {
		if i >= count && !live {
			return nil
		}
		frame := make([]int16, samples)
		if i*samples < len(pcm) {
			copy(frame, pcm[i*samples:])
		}
		return frame
	}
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

type signal struct {
	route
	MonotonicMS float64 `json:"monotonic_ms"`
}

// From this epoch on, Pion has to notice an address change by itself, and a call that it does not
// carry over is graded as an outage.
const outageEpoch = 4

func (p *peer) observeSignal(local net.Addr, remote string) {
	p.Lock()
	defer p.Unlock()
	p.signaling = append(p.signaling, signal{route{local.String(), remote}, monotonicMS(time.Now())})
}

// report writes the capture and everything this role observed.
func (c *config) report(p *peer, name string, origin float64, extra map[string]any) error {
	silent := extra["outage"] == true
	delete(extra, "outage")
	clock := map[string]string{"audio": "timestamps", "downlink": "downlink_timestamps"}[name]
	if err := writeWAV(filepath.Join(c.OutputDir, name+".wav"), p.speaker.pcm); err != nil {
		return err
	}
	stamps := map[string]any{"origin_ms": origin}
	if !p.speaker.receiptsOnly {
		stamps["audio"] = append([]block{}, p.speaker.blocks...)
	}
	if name == "audio" {
		stamps["received"] = p.speaker.receipts
	}
	if err := writeJSON(filepath.Join(c.OutputDir, clock+".json"), stamps); err != nil {
		return err
	}
	version, err := pionVersion()
	if err != nil {
		return err
	}
	bps, hz, mode, err := p.codec.settings()
	if err != nil {
		return err
	}
	p.Lock()
	defer p.Unlock()
	mime, channels := p.mime, p.codec.channels
	var decoder any = opusVersion()
	if silent && p.received == 0 {
		// No reply ever ran, so only the negotiation and the outgoing speech can name its format.
		var err error
		if mime, err = p.negotiatedMime(); err != nil {
			return err
		}
		channels, decoder = p.codec.sent, nil
	}
	kind, name, _ := strings.Cut(mime, "/")
	if kind != "audio" || channels == 0 || len(p.routes) == 0 {
		return errors.New("no media observed")
	}
	last := p.routes[len(p.routes)-1]
	host, _, err := net.SplitHostPort(last.Local)
	if err != nil {
		return err
	}
	media, err := interfaceOf(host)
	if err != nil && silent {
		// Nothing holds the old address anymore, only the interface that did.
		media, err = p.interfaceName, nil
	}
	if err != nil {
		return err
	}
	manifest := map[string]any{
		"adapter": c.Adapter, "transport": "webrtc-udp", "topology": "p2p",
		"negotiated_codec": name, "codec": name, "sample_rate_hz": hz, "channels": channels,
		"bitrate_bps": bps, "opus_mode": mode, "min_latency_ms": p.speaker.floor.Milliseconds(),
		"max_latency_ms":  nil,
		"encoder_backend": opusVersion(), "decoder_backend": decoder,
		"sdp_features": negotiated(p.CurrentLocalDescription().SDP, p.CurrentRemoteDescription().SDP),
		"versions":     map[string]string{"pion": version}, "media_interface": media,
		"signaling": p.signaling, "hop": last, "ice_pairs": p.routes, "ice_restarts": p.restarts,
		"received_payload_bytes": p.received, "rtcp_packets": p.readRTCP,
	}
	for k, v := range extra {
		manifest[k] = v
	}
	if err := writeJSON(c.ManifestOut, manifest); err != nil {
		return err
	}
	return writeJSON(filepath.Join(c.OutputDir, c.Role+".metadata.json"), c.Metadata)
}

// negotiatedMime names the codec both ends agreed to receive with.
func (p *peer) negotiatedMime() (string, error) {
	for _, receiver := range p.GetReceivers() {
		for _, codec := range receiver.GetParameters().Codecs {
			return strings.ToLower(codec.MimeType), nil
		}
	}
	return "", errors.New("no codec was negotiated")
}

func (c *config) agent(ctx context.Context) error {
	reply, err := readWAV(c.InputAudio)
	if err != nil {
		return err
	}
	endpoint, err := net.ResolveUDPAddr("udp4", c.Endpoint)
	if err != nil {
		return err
	}
	conn, err := net.ListenUDP("udp4", endpoint)
	if err != nil {
		return err
	}
	mux := ice.NewUDPMuxDefault(ice.UDPMuxParams{UDPConn: conn})
	defer mux.Close()
	ctx, stop := context.WithCancel(ctx)
	defer stop()
	p, err := newPeer(ctx, c.BindIP, mux, c.floor())
	if err != nil {
		return err
	}
	defer p.Close()
	p.speaker.receiptsOnly = c.Epoch >= 4

	var handoffs []float64
	replied := make(chan error, 1)
	listening := make(chan error, 1)
	capture, silence := context.WithCancel(ctx)
	defer silence()
	go func() {
		listening <- p.listen(capture)
	}()

	// Use the announced media port for TCP as well as UDP. Only SDP/ICE uses this path.
	listener, err := net.Listen("tcp4", conn.LocalAddr().String())
	if err != nil {
		return err
	}
	defer listener.Close()
	finished := make(chan struct{})
	sessionRoutes := http.NewServeMux()
	controlRoutes := http.NewServeMux()
	handle := func(routes *http.ServeMux, path string, serve func(body []byte) (any, error)) {
		routes.HandleFunc("POST "+path, func(w http.ResponseWriter, r *http.Request) {
			if path == "/session" {
				p.observeSignal(listener.Addr(), r.RemoteAddr)
			}
			body, err := io.ReadAll(r.Body)
			if err == nil {
				var result any
				if result, err = serve(body); err == nil {
					err = json.NewEncoder(w).Encode(result)
				}
			}
			if err != nil {
				p.fail(fmt.Errorf("%s: %w", path, err))
				http.Error(w, err.Error(), http.StatusInternalServerError)
			}
		})
	}
	handle(sessionRoutes, "/session", func(body []byte) (any, error) {
		var offer webrtc.SessionDescription
		if err := json.Unmarshal(body, &offer); err != nil {
			return nil, err
		}
		if p.CurrentRemoteDescription() != nil {
			p.Lock()
			p.restarts++
			p.Unlock()
		}
		if err := p.SetRemoteDescription(offer); err != nil {
			return nil, err
		}
		answer, err := p.CreateAnswer(nil)
		if err != nil {
			return nil, err
		}
		return p.describe(answer)
	})
	replyChunks := (len(reply) + samples - 1) / samples
	handle(controlRoutes, "/reply", func([]byte) (any, error) {
		go func() {
			replied <- p.send(ctx, time.Now(), frames(reply, false), func(at time.Time) error {
				if len(handoffs) >= replyChunks {
					return nil
				}
				handoffs = append(handoffs, monotonicMS(at))
				if len(handoffs) > 1 {
					return nil
				}
				return c.emit("first_audio", at)
			})
		}()
		return nil, nil
	})
	history := func() []string {
		p.Lock()
		defer p.Unlock()
		peers := []string{}
		for _, r := range p.routes {
			if len(peers) == 0 || peers[len(peers)-1] != r.Remote {
				peers = append(peers, r.Remote)
			}
		}
		return peers
	}
	// The caller asks for either a reply or this, never both.
	handle(controlRoutes, "/abort", func(body []byte) (any, error) {
		var origin float64
		if err := json.Unmarshal(body, &origin); err != nil {
			return nil, err
		}
		silence()
		if err := <-listening; err != nil {
			return nil, err
		}
		if err := c.report(p, "audio", origin, map[string]any{
			"mode": "agent", "local": conn.LocalAddr().String(), "peer_history": history(),
			"encoded_bytes": map[string]int{"down": p.sent}, "tts_handoff_ms": []float64{},
		}); err != nil {
			return nil, err
		}
		close(finished)
		return nil, nil
	})
	handle(controlRoutes, "/finish", func(body []byte) (any, error) {
		var origin float64
		if err := json.Unmarshal(body, &origin); err != nil {
			return nil, err
		}
		if err := <-replied; err != nil {
			return nil, err
		}
		time.Sleep(queueTail + c.floor())
		silence()
		if err := <-listening; err != nil {
			return nil, err
		}
		p.Lock()
		sent := p.sent
		p.Unlock()
		// Reply latency counts from the first synthesized chunk.
		c.Metadata["burst_origin_ms"] = handoffs[0]
		if err := c.report(p, "audio", origin, map[string]any{
			"mode": "agent", "local": conn.LocalAddr().String(), "peer_history": history(),
			"encoded_bytes": map[string]int{"down": sent}, "tts_handoff_ms": handoffs,
		}); err != nil {
			return nil, err
		}
		close(finished)
		return handoffs[0], nil
	})
	// Resolve through the directory descriptor because Unix socket paths are limited to 108 bytes.
	controlDir, err := os.Open(c.ControlDir)
	if err != nil {
		return err
	}
	defer controlDir.Close()
	controlSocket := fmt.Sprintf("/proc/self/fd/%d/signal.sock", controlDir.Fd())
	if err := os.Remove(controlSocket); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	controlListener, err := net.Listen("unix", controlSocket)
	if err != nil {
		return err
	}
	defer controlListener.Close()
	controlServer := &http.Server{Handler: controlRoutes}
	go controlServer.Serve(controlListener)
	server := &http.Server{Handler: sessionRoutes}
	go server.Serve(listener)
	if err := json.NewEncoder(os.Stdout).Encode(map[string]string{"ready": conn.LocalAddr().String()}); err != nil {
		return err
	}
	select {
	case err := <-p.failed:
		return err
	case <-finished:
		if err := controlServer.Shutdown(ctx); err != nil {
			return err
		}
		return server.Shutdown(ctx)
	}
}

func (c *config) floor() time.Duration { return time.Duration(c.MinLatencyMS) * time.Millisecond }

// watchAddr signals every IPv4 address change on the namespace, matching browser
// NetworkChangeNotifier and native WebSocket/MoQ rebind detection.
func watchAddr(moved chan<- struct{}) (func(), error) {
	fd, err := unix.Socket(unix.AF_NETLINK, unix.SOCK_RAW|unix.SOCK_CLOEXEC|unix.SOCK_NONBLOCK, unix.NETLINK_ROUTE)
	if err != nil {
		return nil, err
	}
	if err := unix.Bind(fd, &unix.SockaddrNetlink{Family: unix.AF_NETLINK, Groups: unix.RTMGRP_IPV4_IFADDR}); err != nil {
		return nil, errors.Join(err, unix.Close(fd))
	}
	file := os.NewFile(uintptr(fd), "netlink")
	go func() {
		buf := make([]byte, 4096)
		for {
			if _, err := file.Read(buf); err != nil {
				return
			}
			select {
			case moved <- struct{}{}:
			default:
			}
		}
	}()
	return func() { file.Close() }, nil
}

func ipv4Of(ifaceName string) (string, error) {
	iface, err := net.InterfaceByName(ifaceName)
	if err != nil {
		return "", err
	}
	addrs, err := iface.Addrs()
	if err != nil {
		return "", err
	}
	for _, a := range addrs {
		if n, ok := a.(*net.IPNet); ok {
			if ip := n.IP.To4(); ip != nil {
				return ip.String(), nil
			}
		}
	}
	return "", nil
}

func (c *config) post(p *peer, path string, in, out any) error {
	// Never reuse a TCP connection tied to a previous ICE address.
	client := http.Client{Transport: &http.Transport{DisableKeepAlives: true}}
	body, err := json.Marshal(in)
	if err != nil {
		return err
	}
	request, err := http.NewRequest("POST", "http://"+c.Endpoint+path, bytes.NewReader(body))
	if err != nil {
		return err
	}
	request.Header.Set("Content-Type", "application/json")
	request = request.WithContext(httptrace.WithClientTrace(request.Context(), &httptrace.ClientTrace{
		GotConn: func(info httptrace.GotConnInfo) {
			p.observeSignal(info.Conn.LocalAddr(), info.Conn.RemoteAddr().String())
		},
	}))
	response, err := client.Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	raw, err := io.ReadAll(response.Body)
	if err != nil {
		return err
	}
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("%s: %s", path, raw)
	}
	if out == nil {
		return nil
	}
	return json.Unmarshal(raw, out)
}

func (c *config) postControl(path string, in, out any) error {
	body, err := json.Marshal(in)
	if err != nil {
		return err
	}
	client := http.Client{Transport: &http.Transport{
		DisableKeepAlives: true,
		DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
			controlDir, err := os.Open(c.ControlDir)
			if err != nil {
				return nil, err
			}
			defer controlDir.Close()
			return (&net.Dialer{}).DialContext(ctx, "unix", fmt.Sprintf("/proc/self/fd/%d/signal.sock", controlDir.Fd()))
		},
	}}
	response, err := client.Post("http://control"+path, "application/json", bytes.NewReader(body))
	if err != nil {
		return err
	}
	defer response.Body.Close()
	raw, err := io.ReadAll(response.Body)
	if err != nil {
		return err
	}
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("%s: %s", path, raw)
	}
	if out == nil {
		return nil
	}
	return json.Unmarshal(raw, out)
}

func (c *config) negotiate(p *peer, options *webrtc.OfferOptions) error {
	offer, err := p.CreateOffer(options)
	if err != nil {
		return err
	}
	local, err := p.describe(offer)
	if err != nil {
		return err
	}
	var answer webrtc.SessionDescription
	if err := c.post(p, "/session", local, &answer); err != nil {
		return err
	}
	return p.SetRemoteDescription(answer)
}

func (c *config) caller(ctx context.Context) error {
	turn, err := readWAV(c.InputAudio)
	if err != nil {
		return err
	}
	ctx, stop := context.WithCancel(ctx)
	defer stop()
	ifaceName, err := interfaceOf(c.BindIP)
	if err != nil {
		return err
	}
	p, err := newPeer(ctx, c.BindIP, nil, c.floor())
	if err != nil {
		return err
	}
	defer p.Close()
	var restartMu sync.Mutex
	var gaveUp bool
	restartICE := func() {
		restartMu.Lock()
		defer restartMu.Unlock()
		if gaveUp {
			return
		}
		p.Lock()
		p.restarts++
		p.Unlock()
		// Pion lists interfaces once per connection unless told otherwise.
		err := p.net.UpdateInterfaces()
		if err == nil {
			err = c.negotiate(p, &webrtc.OfferOptions{ICERestart: true})
		}
		if err != nil {
			p.fail(fmt.Errorf("ICE restart: %w", err))
		}
	}
	// The path is live while an interface still holds the selected address.
	reachable := func() bool {
		host, _, _ := net.SplitHostPort(p.selected().Local)
		_, err := interfaceOf(host)
		return err == nil
	}
	var detected any
	// Epoch 3 restarts ICE immediately on OS address change (parity with browser NetworkChangeNotifier),
	// keeping the stock ICE disconnect handler as a fallback. Later epochs have only what Pion reports,
	// answered with the ICE restart that WebRTC prescribes, as the Chromium rows do.
	p.OnICEConnectionStateChange(func(s webrtc.ICEConnectionState) {
		if s != webrtc.ICEConnectionStateDisconnected {
			return
		}
		if c.Epoch >= outageEpoch {
			p.Lock()
			if detected == nil {
				detected = monotonicMS(time.Now())
			}
			p.Unlock()
			go restartICE()
			return
		}
		go func() {
			host, _, _ := net.SplitHostPort(p.selected().Local)
			if host != "" {
				if _, err := interfaceOf(host); err == nil {
					return
				}
			}
			restartICE()
		}()
	})
	failures := make(chan error, 3)
	var workers sync.WaitGroup
	live, hangup := context.WithCancel(ctx)
	defer hangup()
	var origin time.Time
	talk := func(at time.Time) error {
		origin = at
		workers.Add(2)
		go func() {
			defer workers.Done()
			if err := p.send(live, at, frames(turn, true), nil); err != nil {
				failures <- err
			}
		}()
		go func() {
			defer workers.Done()
			if err := p.listen(live); err != nil {
				failures <- err
			}
		}()
		return c.emit("utterance_started", at)
	}
	dialed := time.Now()
	// A cold caller is already talking. Pion drops what a track writes before it connects.
	cold := c.CallMode == "cold-connect"
	if cold {
		if err := talk(dialed); err != nil {
			return err
		}
	}
	if err := c.negotiate(p, nil); err != nil {
		return err
	}
	select {
	case <-p.connected:
	case err := <-p.failed:
		return err
	case <-time.After(20 * time.Second):
		return errors.New("WebRTC startup timed out")
	}
	connect := float64(time.Since(dialed)) / float64(time.Millisecond)
	moved := make(chan struct{}, 1)
	if c.Epoch < outageEpoch {
		stopWatch, err := watchAddr(moved)
		if err != nil {
			return err
		}
		defer stopWatch()
	}
	go func() {
		currentIP := c.BindIP
		for {
			select {
			case <-live.Done():
				return
			case <-moved:
				ip, err := ipv4Of(ifaceName)
				if err == nil && ip != "" && ip != currentIP {
					currentIP = ip
					restartICE()
				}
			}
		}
	}()
	if !cold {
		if err := talk(time.Now()); err != nil {
			return err
		}
	}
	var began float64
	outage := false
	go func() {
		ended := origin.Add(time.Duration(len(turn)) * time.Second / rate)
		time.Sleep(time.Until(ended))
		// The agent answers once the turn ends, over whatever address the call recovered on.
		for !reachable() {
			if c.Epoch >= outageEpoch && time.Since(ended) >= time.Duration(c.RecoveryMS)*time.Millisecond {
				// Let a restart that is under way finish, so it can't fail the call that just ended.
				restartMu.Lock()
				gaveUp = !reachable()
				restartMu.Unlock()
				if gaveUp {
					outage = true
					began = monotonicMS(origin)
					failures <- c.postControl("/abort", began, nil)
					return
				}
			}
			time.Sleep(50 * time.Millisecond)
		}
		if err := c.postControl("/reply", nil, nil); err != nil {
			failures <- err
			return
		}
		failures <- c.postControl("/finish", monotonicMS(origin), &began)
	}()
	select {
	case err := <-failures:
		if err != nil {
			return err
		}
	case err := <-p.failed:
		return err
	}
	hangup()
	workers.Wait()
	extra := map[string]any{
		"mode": "sender", "aec_mode": "none", "connect_ms": connect,
		"encoded_bytes": map[string]int{"up": p.sent, "down": p.received}, "outage": outage,
	}
	if c.Epoch >= outageEpoch {
		p.Lock()
		extra["rebind_detected_monotonic_ms"] = detected
		p.Unlock()
	}
	return c.report(p, "downlink", began, extra)
}

func execute() error {
	if len(os.Args) != 2 {
		return errors.New("expected a session config")
	}
	raw, err := os.ReadFile(os.Args[1])
	if err != nil {
		return err
	}
	var c config
	if err := json.Unmarshal(raw, &c); err != nil {
		return err
	}
	if c.CallMode == "aec" {
		return errors.New("Pion has no echo canceller for the aec scenario")
	}
	if c.Role == "agent" {
		return c.agent(context.Background())
	}
	return c.caller(context.Background())
}

func main() {
	if err := execute(); err != nil {
		log.Fatal(err)
	}
}
