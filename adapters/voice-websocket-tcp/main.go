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
)

func validCallMode(mode string) bool {
	return mode == "normal" || mode == "cold-connect"
}

func execute() error {
	var o options
	flag.StringVar(&o.role, "role", "", "agent or caller")
	flag.StringVar(&o.adapter, "adapter", "", "ws-opus or ws-pcm16")
	flag.StringVar(&o.kind, "call-mode", "", "normal or cold-connect")
	flag.StringVar(&o.inputAudio, "input-audio", "", "this role's input WAV")
	flag.Float64Var(&o.peerAudioMS, "peer-audio-ms", 0, "peer audio duration in milliseconds")
	flag.StringVar(&o.output, "output-dir", "", "captures and metadata")
	flag.StringVar(&o.control, "control-dir", "", "out-of-band certificate")
	flag.StringVar(&o.bind, "bind-ip", "", "local media address")
	flag.StringVar(&o.endpoint, "impairment-endpoint", "", "agent address")
	flag.StringVar(&o.manifest, "manifest-out", "", "session observations")
	flag.StringVar(&o.events, "events-out", "", "monotonic media events")
	flag.IntVar(&o.minLatency, "min-latency-ms", 0, "playout latency floor")
	flag.IntVar(&o.latency, "max-latency-ms", 0, "latency budget")
	flag.IntVar(&o.epoch, "epoch", 3, "Voice profile epoch")
	flag.IntVar(&o.recoveryMS, "recovery-timeout-ms", 0, "how long after its turn a caller waits for the call to recover")
	flag.Float64Var(&o.speed, "tts-speed", 0, "how many times faster than it plays the reply is synthesized")
	flag.Parse()
	if flag.NArg() != 0 {
		return errors.New("unexpected arguments")
	}
	if protocols[o.adapter] == "" {
		return fmt.Errorf("unknown adapter %q", o.adapter)
	}
	if !(o.peerAudioMS > 0) {
		return errors.New("--peer-audio-ms must be positive")
	}
	if !(o.speed > 0) {
		return errors.New("--tts-speed must be positive")
	}
	if o.epoch >= outageEpoch && o.recoveryMS <= 0 {
		return errors.New("--recovery-timeout-ms must be positive")
	}
	if !validCallMode(o.kind) {
		return fmt.Errorf("unsupported call mode %q", o.kind)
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
