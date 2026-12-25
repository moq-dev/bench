// Command voice-websocket-tcp carries a voice conversation over WebSocket, TLS and kernel TCP.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log"
	"os"
	"os/signal"

	"github.com/BurntSushi/toml"
)

// Relative to this directory, which ./run makes current.
const policyPath = "../../profiles/voice-epoch-1/policy.toml"

// scenarioKind looks up a supported scenario in the epoch policy.
func scenarioKind(path, scenario string) (string, error) {
	var policy struct {
		Scenarios map[string]struct{ Kind string }
	}
	if _, err := toml.DecodeFile(path, &policy); err != nil {
		return "", err
	}
	kind := policy.Scenarios[scenario].Kind
	switch kind {
	case "":
		return "", fmt.Errorf("unknown scenario %q", scenario)
	case "aec":
		return "", errors.New("the aec scenario needs an echo canceller, which a raw WebSocket client lacks")
	}
	return kind, nil
}

func execute() error {
	var o options
	flag.StringVar(&o.role, "role", "", "agent or caller")
	flag.StringVar(&o.adapter, "adapter", "", "ws-opus or ws-pcm16")
	flag.StringVar(&o.scenario, "scenario", "", "epoch policy scenario")
	flag.StringVar(&o.input, "input-dir", "", "stamped corpus")
	flag.StringVar(&o.output, "output-dir", "", "captures and metadata")
	flag.StringVar(&o.control, "control-dir", "", "out-of-band certificate")
	flag.StringVar(&o.bind, "bind-ip", "", "local media address")
	flag.StringVar(&o.endpoint, "impairment-endpoint", "", "agent address")
	flag.StringVar(&o.manifest, "manifest-out", "", "session observations")
	flag.StringVar(&o.events, "events-out", "", "monotonic media events")
	flag.StringVar(&o.uplink, "uplink-asset", "", "caller utterance")
	flag.StringVar(&o.downlink, "downlink-asset", "", "agent reply")
	flag.IntVar(&o.minLatency, "min-latency-ms", 0, "playout latency floor")
	flag.IntVar(&o.latency, "max-latency-ms", 0, "latency budget")
	flag.Float64Var(&o.speed, "tts-speed", 0, "how many times faster than it plays the reply is synthesized")
	flag.Parse()
	if flag.NArg() != 0 {
		return errors.New("unexpected arguments")
	}
	if protocols[o.adapter] == "" {
		return fmt.Errorf("unknown adapter %q", o.adapter)
	}
	if !(o.speed > 0) {
		return errors.New("--tts-speed must be positive")
	}
	var err error
	if o.kind, err = scenarioKind(policyPath, o.scenario); err != nil {
		return err
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	switch o.role {
	case "agent":
		return runAgent(ctx, o, os.Stdout)
	case "caller":
		return runCaller(ctx, o)
	}
	return fmt.Errorf("unknown role %q", o.role)
}

func main() {
	if err := execute(); err != nil {
		log.Fatal(err)
	}
}
