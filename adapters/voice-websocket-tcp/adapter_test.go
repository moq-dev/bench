package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"slices"
	"testing"
	"time"
)

func tone(hz float64, count int) []int16 {
	pcm := make([]int16, count)
	for i := range pcm {
		pcm[i] = int16(10000 * math.Sin(2*math.Pi*hz*float64(i)/rate))
	}
	return pcm
}

func rms(pcm []int16) float64 {
	var sum float64
	for _, x := range pcm {
		sum += float64(x) * float64(x)
	}
	return math.Sqrt(sum / float64(len(pcm)))
}

// roundtrip returns the decoded utterance and its payload size.
func roundtrip(t *testing.T, protocol string, pcm []int16) (out []int16, size int) {
	t.Helper()
	c, err := newCodec(protocol)
	if err != nil {
		t.Fatal(err)
	}
	if err := utterance(c, pcm, func() {}, func(_ int, data []byte) error {
		size += len(data)
		frame, err := c.decode(data)
		out = append(out, frame...)
		return err
	}); err != nil {
		t.Fatal(err)
	}
	delay := c.describe().Delay
	if len(out) < len(pcm)+delay {
		t.Fatalf("%s: lost the tail: %d of %d samples", protocol, len(out)-delay, len(pcm))
	}
	return out[delay:][:len(pcm)], size
}

func TestCodecs(t *testing.T) {
	// One sample past two seconds exercises the padded tail.
	in := tone(1000, 2*rate+1)
	for protocol, bps := range map[string]int{opusProtocol: 32000, pcmProtocol: 384000} {
		out, size := roundtrip(t, protocol, in)
		// The tone repeats every 48 samples, so search under half a cycle either way. Opus filters
		// speech, which turns a tone's phase by up to 2 samples.
		best, at := 0.0, 0
		for lag := -23; lag <= 23; lag++ {
			var dot float64
			for i := 23; i < len(in)-23; i++ {
				dot += float64(in[i]) * float64(out[i+lag])
			}
			if match := dot / (rms(in) * rms(out) * float64(len(in)-46)); match > best {
				best, at = match, lag
			}
		}
		if best < 0.98 || at < -2 || at > 2 {
			t.Errorf("%s: correlation peaks at %f, %d samples off the declared delay", protocol, best, at)
		}
		if got := size * 8 / 2; math.Abs(float64(got-bps)) > 0.15*float64(bps) {
			t.Errorf("%s: %d bps, want about %d", protocol, got, bps)
		}
	}
}

func TestResamplerRejectsAliases(t *testing.T) {
	speech, _ := roundtrip(t, pcmProtocol, tone(8000, rate))
	if loss := rms(speech) / rms(tone(8000, rate)); loss < 0.98 {
		t.Errorf("8 kHz attenuated to %f", loss)
	}
	// 15 kHz would fold to 9 kHz at a 24 kHz sample rate. Skip the onset transient.
	alias, _ := roundtrip(t, pcmProtocol, tone(15000, rate))
	if leak := rms(alias[taps : len(alias)-taps]); leak > 10 {
		t.Errorf("15 kHz leaked %f RMS", leak)
	}
}

func TestSpeaker(t *testing.T) {
	var s speaker
	frame := make([]int16, samples)
	// A burst waits its turn. The queue runs dry before the last frame, which goes out as it arrives.
	for _, at := range []float64{100, 105, 106, 190} {
		s.play(frame, at)
	}
	if want := []block{{0, 100}, {3 * samples, 190}}; !slices.Equal(s.blocks, want) || s.end != 210 {
		t.Fatalf("%v until %v, want %v until 210", s.blocks, s.end, want)
	}
	// Waiting its turn doesn't change when a frame got here.
	if want := []receipt{{0, 100}, {samples, 105}, {2 * samples, 106}, {3 * samples, 190}}; !slices.Equal(s.receipts, want) {
		t.Fatalf("received %v, want %v", s.receipts, want)
	}
}

func TestReceiptsOnly(t *testing.T) {
	s := speaker{receiptsOnly: true}
	for _, at := range []float64{100, 105, 190} {
		s.play(make([]int16, samples), at)
	}
	if want := []receipt{{0, 100}, {samples, 105}, {2 * samples, 190}}; !slices.Equal(s.receipts, want) {
		t.Fatalf("received %v, want %v", s.receipts, want)
	}
	clock, dir := map[string]any{"received": s.receipts}, t.TempDir()
	if err := s.write(filepath.Join(dir, "audio.wav"), filepath.Join(dir, "timestamps.json"), clock); err != nil {
		t.Fatal(err)
	}
	if _, found := clock["audio"]; found {
		t.Fatal("logged a playout clock")
	}
	if pcm, err := readWAV(filepath.Join(dir, "audio.wav")); err != nil || len(pcm) != 3*samples {
		t.Fatal(len(pcm), err)
	}
}

func TestCallMode(t *testing.T) {
	for _, mode := range []string{"normal", "cold-connect"} {
		if !validCallMode(mode) {
			t.Errorf("rejected %s", mode)
		}
	}
	for _, mode := range []string{"", "aec", "nat-rebind", "cold-connect-80"} {
		if validCallMode(mode) {
			t.Errorf("accepted %s", mode)
		}
	}
}

func TestSynthesisIsPaced(t *testing.T) {
	start := now()
	var i int
	for at := range synthesize(start, 100, 6) {
		if due := start + float64(i)*frameMS/6; at < due {
			t.Fatalf("chunk %d came %f ms early", i, due-at)
		}
		i++
	}
	if i != 100 {
		t.Fatalf("%d of 100 chunks", i)
	}
}

func loopback(t *testing.T, adapter, kind string) options {
	t.Helper()
	dir := t.TempDir()
	for name, seconds := range map[string]float64{"up": 0.5, "down": 0.3} {
		pcm := tone(440, int(seconds*rate)+1)
		var s speaker
		s.play(pcm, 1)
		if err := s.write(filepath.Join(dir, name+".wav"), filepath.Join(dir, "unused.json"), map[string]any{}); err != nil {
			t.Fatal(err)
		}
	}
	return options{adapter: adapter, kind: kind, latency: 750, speed: 6, output: dir, control: dir, bind: "127.0.0.1"}
}

func (o options) as(role, endpoint string) options {
	o.role, o.endpoint = role, endpoint
	o.inputAudio = filepath.Join(o.output, map[string]string{"caller": "up.wav", "agent": "down.wav"}[role])
	o.manifest, o.events = filepath.Join(o.output, role+".json"), filepath.Join(o.output, role+".events.jsonl")
	return o
}

// converse runs both roles in this process and returns their errors.
func converse(t *testing.T, agent, caller options) (agentErr, callerErr error) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	r, w := io.Pipe()
	served := make(chan error, 1)
	go func() {
		err := runAgent(ctx, agent.as("agent", "127.0.0.1:0"), w)
		w.CloseWithError(err)
		served <- err
	}()
	var ready struct{ Ready string }
	if err := json.NewDecoder(r).Decode(&ready); err != nil {
		t.Fatal(err)
	}
	callerErr = runCaller(ctx, caller.as("caller", ready.Ready))
	if callerErr != nil {
		cancel()
	}
	return <-served, callerErr
}

func load(t *testing.T, path string, v any) {
	t.Helper()
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(b, v); err != nil {
		t.Fatal(err)
	}
}

func TestConversation(t *testing.T) {
	for adapter, codec := range map[string]string{"ws-opus": "opus", "ws-pcm16": "pcm16"} {
		for _, kind := range []string{"normal", "cold-connect"} {
			t.Run(adapter+"/"+kind, func(t *testing.T) {
				t.Parallel()
				o := loopback(t, adapter, kind)
				if a, c := converse(t, o, o); a != nil || c != nil {
					t.Fatal(a, c)
				}
				for role, capture := range map[string]string{"agent": "audio.wav", "caller": "downlink.wav"} {
					var m struct {
						Codec      string         `json:"negotiated_codec"`
						MinLatency *int           `json:"min_latency_ms"`
						Latency    *int           `json:"max_latency_ms"`
						Requested  int            `json:"requested_max_latency_ms"`
						Encoded    map[string]int `json:"encoded_bytes"`
						Peers      []string       `json:"peer_history"`
						Interface  string         `json:"media_interface"`
						Received   int            `json:"received_payload_bytes"`
					}
					load(t, filepath.Join(o.output, role+".json"), &m)
					if m.Codec != codec || m.MinLatency != nil || m.Latency != nil || m.Requested != 750 || (role == "agent" && len(m.Peers) != 1) || (role == "caller" && m.Interface != "lo") {
						t.Errorf("%s: %+v", role, m)
					}
					got, err := readWAV(filepath.Join(o.output, capture))
					if err != nil {
						t.Fatal(err)
					}
					source, err := readWAV(filepath.Join(o.output, map[string]string{"agent": "up.wav", "caller": "down.wav"}[role]))
					if err != nil {
						t.Fatal(err)
					}
					if len(got) < len(source) || rms(got) < 6000 {
						t.Errorf("%s heard %d of %d samples at %f RMS", role, len(got), len(source), rms(got))
					}
				}
			})
		}
	}
}

func TestMismatchedSessionsFail(t *testing.T) {
	for name, change := range map[string]func(*options){
		"codec":   func(o *options) { o.adapter = "ws-pcm16" },
		"latency": func(o *options) { o.latency = 1500 },
	} {
		t.Run(name, func(t *testing.T) {
			agent := loopback(t, "ws-opus", "normal")
			caller := agent
			change(&caller)
			if a, c := converse(t, agent, caller); a == nil || c == nil {
				t.Fatal("session opened", a, c)
			}
			if _, err := os.Stat(filepath.Join(agent.output, "caller.json")); err == nil {
				t.Fatal(fmt.Errorf("mismatch left a manifest"))
			}
		})
	}
}
