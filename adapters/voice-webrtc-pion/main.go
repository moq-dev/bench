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
	"math"
	"net"
	"net/http"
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
	Adapter       string         `json:"adapter"`
	Role          string         `json:"role"`
	BindIP        string         `json:"bind_ip"`
	Endpoint      string         `json:"impairment_endpoint"`
	MaxLatencyMS  int            `json:"max_latency_ms"`
	OutputDir     string         `json:"output_dir"`
	ControlDir    string         `json:"control_dir"`
	ManifestOut   string         `json:"manifest_out"`
	EventsOut     string         `json:"events_out"`
	Uplink        string         `json:"uplink"`
	Downlink      string         `json:"downlink"`
	ScenarioKind  string         `json:"scenario_kind"`
	MinDurationMS float64        `json:"min_duration_ms"`
	Metadata      map[string]any `json:"metadata"`
}

const (
	// Unix socket paths are limited to 108 bytes, so both roles enter the
	// control directory and use a relative name.
	socket = "signal.sock"
	// The deepest queue in voice-epoch-1 (cellular-deep) holds 2 s.
	queueTail = 2 * time.Second
	// The grader's speech floor in PCM units.
	speechRMS = 32
)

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
// while live, and nil otherwise.
func frames(pcm []int16, live bool) source {
	return func(i int) []int16 {
		if i*samples >= len(pcm) && !live {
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

// report writes the capture and everything this role observed.
func (c *config) report(p *peer, name string, origin float64, extra map[string]any) error {
	clock := map[string]string{"audio": "timestamps", "downlink": "downlink_timestamps"}[name]
	if err := writeWAV(filepath.Join(c.OutputDir, name+".wav"), p.speaker.pcm); err != nil {
		return err
	}
	if err := writeJSON(filepath.Join(c.OutputDir, clock+".json"),
		map[string]any{"origin_ms": origin, "audio": p.speaker.blocks}); err != nil {
		return err
	}
	version, err := pionVersion()
	if err != nil {
		return err
	}
	bps, hz, err := p.codec.settings()
	if err != nil {
		return err
	}
	p.Lock()
	defer p.Unlock()
	kind, name, _ := strings.Cut(p.mime, "/")
	if kind != "audio" || p.received == 0 || len(p.routes) == 0 {
		return errors.New("no media observed")
	}
	last := p.routes[len(p.routes)-1]
	host, _, err := net.SplitHostPort(last.Local)
	if err != nil {
		return err
	}
	media, err := interfaceOf(host)
	if err != nil {
		return err
	}
	manifest := map[string]any{
		"adapter": c.Adapter, "transport": "webrtc-udp", "topology": "p2p",
		"negotiated_codec": name, "codec": name, "sample_rate_hz": hz, "channels": p.codec.channels,
		"bitrate_bps": bps, "max_latency_ms": p.speaker.limit.Milliseconds(),
		"encoder_backend": opusVersion(), "decoder_backend": opusVersion(),
		"sdp_features": negotiated(p.CurrentLocalDescription().SDP, p.CurrentRemoteDescription().SDP),
		"versions":     map[string]string{"pion": version}, "media_interface": media,
		"hop": last, "ice_pairs": p.routes, "ice_restarts": p.restarts,
		"received_payload_bytes": p.received, "rtcp_packets": p.readRTCP, "dropped_packets": p.speaker.dropped,
	}
	for k, v := range extra {
		manifest[k] = v
	}
	if err := writeJSON(c.ManifestOut, manifest); err != nil {
		return err
	}
	return writeJSON(filepath.Join(c.OutputDir, c.Role+".metadata.json"), c.Metadata)
}

func (c *config) agent(ctx context.Context) error {
	reply, err := readWAV(c.Downlink)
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
	p, err := newPeer(ctx, c.BindIP, mux, c.limit())
	if err != nil {
		return err
	}
	defer p.Close()

	var began time.Time
	replied := make(chan error, 1)
	listening := make(chan error, 1)
	capture, silence := context.WithCancel(ctx)
	defer silence()
	go func() {
		listening <- p.listen(capture, func(pcm []int16) {
			// The turn is full duplex: answer as soon as the caller is audible.
			if !began.IsZero() || rms(pcm) < speechRMS {
				return
			}
			began = time.Now()
			go func() {
				replied <- p.send(ctx, began, frames(reply, false), func() {
					if err := c.emit("first_audio", time.Now()); err != nil {
						p.fail(err)
					}
				})
			}()
		})
	}()

	finished := make(chan struct{})
	routes := http.NewServeMux()
	handle := func(path string, serve func(body []byte) (any, error)) {
		routes.HandleFunc("POST "+path, func(w http.ResponseWriter, r *http.Request) {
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
	handle("/session", func(body []byte) (any, error) {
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
	handle("/finish", func(body []byte) (any, error) {
		var origin float64
		if err := json.Unmarshal(body, &origin); err != nil {
			return nil, err
		}
		if err := <-replied; err != nil {
			return nil, err
		}
		time.Sleep(queueTail + c.limit())
		silence()
		if err := <-listening; err != nil {
			return nil, err
		}
		history := []string{}
		p.Lock()
		for _, r := range p.routes {
			if len(history) == 0 || history[len(history)-1] != r.Remote {
				history = append(history, r.Remote)
			}
		}
		sent := p.sent
		p.Unlock()
		if err := c.report(p, "audio", origin, map[string]any{
			"mode": "agent", "local": conn.LocalAddr().String(), "peer_history": history,
			"encoded_bytes": map[string]int{"down": sent},
		}); err != nil {
			return nil, err
		}
		close(finished)
		return monotonicMS(began), nil
	})
	listener, err := net.Listen("unix", socket)
	if err != nil {
		return err
	}
	server := &http.Server{Handler: routes}
	go server.Serve(listener)
	if err := json.NewEncoder(os.Stdout).Encode(map[string]string{"ready": conn.LocalAddr().String()}); err != nil {
		return err
	}
	select {
	case err := <-p.failed:
		return err
	case <-finished:
		return server.Shutdown(ctx)
	}
}

func (c *config) limit() time.Duration { return time.Duration(c.MaxLatencyMS) * time.Millisecond }

func post(path string, in, out any) error {
	client := http.Client{Transport: &http.Transport{DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, "unix", socket)
	}}}
	defer client.CloseIdleConnections()
	body, err := json.Marshal(in)
	if err != nil {
		return err
	}
	response, err := client.Post("http://agent"+path, "application/json", bytes.NewReader(body))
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
	return json.Unmarshal(raw, out)
}

func (p *peer) negotiate(options *webrtc.OfferOptions) error {
	offer, err := p.CreateOffer(options)
	if err != nil {
		return err
	}
	local, err := p.describe(offer)
	if err != nil {
		return err
	}
	var answer webrtc.SessionDescription
	if err := post("/session", local, &answer); err != nil {
		return err
	}
	return p.SetRemoteDescription(answer)
}

func (c *config) caller(ctx context.Context) error {
	turn, err := readWAV(c.Uplink)
	if err != nil {
		return err
	}
	ctx, stop := context.WithCancel(ctx)
	defer stop()
	p, err := newPeer(ctx, c.BindIP, nil, c.limit())
	if err != nil {
		return err
	}
	defer p.Close()
	// The usual Pion recovery: restart ICE once the stock timeout reports a
	// disconnect. Restarts gather again and find the interface's new address.
	p.OnICEConnectionStateChange(func(s webrtc.ICEConnectionState) {
		if s != webrtc.ICEConnectionStateDisconnected {
			return
		}
		go func() {
			p.Lock()
			p.restarts++
			p.Unlock()
			// Pion lists interfaces once per connection unless told otherwise.
			err := p.net.UpdateInterfaces()
			if err == nil {
				err = p.negotiate(&webrtc.OfferOptions{ICERestart: true})
			}
			if err != nil {
				p.fail(fmt.Errorf("ICE restart: %w", err))
			}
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
			if err := p.listen(live, func([]int16) {}); err != nil {
				failures <- err
			}
		}()
		return c.emit("utterance_started", at)
	}
	dialed := time.Now()
	// A cold caller is already talking. Pion drops what a track writes before it connects.
	cold := c.ScenarioKind == "cold-connect"
	if cold {
		if err := talk(dialed); err != nil {
			return err
		}
	}
	if err := p.negotiate(nil); err != nil {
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
	if !cold {
		if err := talk(time.Now()); err != nil {
			return err
		}
	}
	var began float64
	go func() {
		seconds := max(float64(len(turn))/rate, c.MinDurationMS/1000)
		time.Sleep(time.Until(origin.Add(time.Duration(math.Ceil(seconds * float64(time.Second))))))
		// A rotated address must carry live media before the call ends.
		for {
			host, _, _ := net.SplitHostPort(p.selected().Local)
			if _, err := interfaceOf(host); err == nil {
				break
			}
			time.Sleep(50 * time.Millisecond)
		}
		failures <- post("/finish", monotonicMS(origin), &began)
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
	return c.report(p, "downlink", began, map[string]any{
		"mode": "sender", "aec_mode": "none", "connect_ms": connect,
		"encoded_bytes": map[string]int{"up": p.sent, "down": p.received},
	})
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
	if c.ScenarioKind == "aec" {
		return errors.New("Pion has no echo canceller for the aec scenario")
	}
	if err := os.Chdir(c.ControlDir); err != nil {
		return err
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
