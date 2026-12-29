package main

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"io"
	"log"
	"math/big"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"sync"
	"time"

	"github.com/coder/websocket"
)

type connKey struct{}

// agent serves one conversation, which a caller may resume on a new connection.
type agent struct {
	options
	codec codec
	reply []int16
	done  chan error

	mu     sync.Mutex
	active *leg

	// Only the active leg's handler touches these.
	peers         []string
	protocol      string
	speaker       speaker
	origin, burst float64
	receiptLag    float64
	sent, frames  int
	received      int
	tcp           map[string]any
	handoffs      []float64
}

type leg struct {
	ws       *websocket.Conn
	replaced bool // Whoever closed this leg speaks for the call.
	finished chan struct{}
}

// certificate self-signs an identity for the bound address.
func certificate(ip net.IP) (tls.Certificate, []byte, error) {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return tls.Certificate{}, nil, err
	}
	template := &x509.Certificate{SerialNumber: big.NewInt(1), IPAddresses: []net.IP{ip},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(24 * time.Hour)}
	der, err := x509.CreateCertificate(rand.Reader, template, template, &key.PublicKey, key)
	if err != nil {
		return tls.Certificate{}, nil, err
	}
	return tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key},
		pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}), nil
}

// take makes l the active leg once the connection it replaces has stopped.
func (a *agent) take(l *leg) {
	a.mu.Lock()
	previous := a.active
	a.active = l
	if previous != nil {
		previous.replaced = true
	}
	a.mu.Unlock()
	if previous != nil {
		previous.ws.CloseNow()
		<-previous.finished
	}
}

// abandon drops the call once its caller has given up on it.
func (a *agent) abandon(ctx context.Context) {
	if !a.awaitAbandoned(ctx) {
		return
	}
	a.mu.Lock()
	l := a.active
	if l != nil {
		l.replaced = true
	}
	a.mu.Unlock()
	if l != nil {
		l.ws.CloseNow()
		<-l.finished
	}
	a.done <- errOutage
}

func (a *agent) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if latency, err := strconv.Atoi(r.URL.Query().Get("max_latency_ms")); err != nil || latency != a.latency {
		http.Error(w, "unsupported max_latency_ms", http.StatusBadRequest)
		return
	}
	w.Header().Set(latencyKey, strconv.Itoa(a.latency))
	want := protocols[a.adapter]
	ws, err := websocket.Accept(w, r, &websocket.AcceptOptions{Subprotocols: []string{want}})
	if err != nil {
		a.done <- err
		return
	}
	defer ws.CloseNow()
	if ws.Subprotocol() != want {
		a.done <- fmt.Errorf("caller offered no %s subprotocol", want)
		return
	}
	l := &leg{ws: ws, finished: make(chan struct{})}
	defer close(l.finished)
	a.take(l)
	a.protocol = ws.Subprotocol()
	a.peers = append(a.peers, r.RemoteAddr)
	err = a.serve(r.Context(), ws, r.Context().Value(connKey{}).(*tls.Conn))
	a.mu.Lock()
	replaced := l.replaced
	a.mu.Unlock()
	if a.epoch >= outageEpoch && a.burst == 0 && !replaced {
		// The caller gives up on a call that died before its answer.
		log.Print(err)
		return
	}
	if !replaced {
		a.done <- err
	}
}

func (a *agent) serve(ctx context.Context, ws *websocket.Conn, conn *tls.Conn) error {
	for {
		data, m, err := hear(ctx, ws)
		if err != nil {
			if a.tcp != nil && websocket.CloseStatus(err) == websocket.StatusNormalClosure {
				return nil
			}
			return err
		}
		switch {
		case data != nil:
			pcm, err := a.codec.decode(data)
			if err != nil {
				return err
			}
			a.speaker.play(pcm, now())
			a.received += len(data)
		case m.Type == "start" && a.origin == 0:
			a.origin = m.At
		case m.Type == "end" && a.origin != 0 && a.burst == 0:
			if mine, err := a.settle(replied); err != nil || !mine {
				return errors.Join(errOutage, err)
			}
			a.receiptLag = now() - m.At
			if err := a.speak(ctx, ws); err != nil {
				return err
			}
		case m.Type == "heard" && a.burst != 0 && a.tcp == nil:
			// Until now the end of the reply may have been waiting in the send buffer.
			if a.tcp, err = tcpStats(conn); err != nil {
				return err
			}
		default:
			return fmt.Errorf("unexpected %q message", m.Type)
		}
	}
}

// synthesize hands over the reply's 20 ms chunks at speed times real time, stamping each.
// The channel holds them all, so a stalled connection never slows the synthesizer.
func synthesize(start float64, chunks int, speed float64) <-chan float64 {
	ready := make(chan float64, chunks)
	go func() {
		defer close(ready)
		ready <- start
		for i := 1; i < chunks; i++ {
			due := start + float64(i)*frameMS/speed
			for now() < due {
				sleepUntil(due)
			}
			ready <- now()
		}
	}()
	return ready
}

// speak sends each chunk of the reply once it is synthesized, as fast as TCP accepts it.
func (a *agent) speak(ctx context.Context, ws *websocket.Conn) error {
	a.burst = now()
	if err := a.event("first_audio", a.burst); err != nil {
		return err
	}
	ready := synthesize(a.burst, (len(a.reply)+samples-1)/samples, a.speed)
	if err := say(ctx, ws, "reply", a.burst); err != nil {
		return err
	}
	synthesized := func() {
		// The codec's tail follows the last chunk at once.
		if at, ok := <-ready; ok {
			a.handoffs = append(a.handoffs, at)
		}
	}
	err := utterance(a.codec, a.reply, synthesized, func(_ int, data []byte) error {
		if err := ws.Write(ctx, websocket.MessageBinary, data); err != nil {
			return err
		}
		a.sent += len(data)
		a.frames++
		return nil
	})
	if err != nil {
		return err
	}
	return say(ctx, ws, "done", now())
}

// runAgent answers one caller, announcing its bound address on ready.
func runAgent(ctx context.Context, o options, ready io.Writer) error {
	a := &agent{options: o, done: make(chan error, 2), handoffs: []float64{}, speaker: speaker{receiptsOnly: o.epoch >= 4}}
	var err error
	if a.reply, err = readWAV(o.inputAudio); err != nil {
		return err
	}
	if a.codec, err = newCodec(protocols[o.adapter]); err != nil {
		return err
	}
	listener, err := net.Listen("tcp4", o.endpoint)
	if err != nil {
		return err
	}
	local := listener.Addr().(*net.TCPAddr)
	identity, public, err := certificate(local.IP)
	if err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(o.control, certFile), public, 0o644); err != nil {
		return err
	}
	server := &http.Server{
		Handler: a, ErrorLog: log.Default(),
		TLSConfig: &tls.Config{Certificates: []tls.Certificate{identity}, NextProtos: []string{"http/1.1"}},
		ConnContext: func(ctx context.Context, c net.Conn) context.Context {
			return context.WithValue(ctx, connKey{}, c)
		},
	}
	defer server.Close()
	if o.epoch >= outageEpoch {
		go a.abandon(ctx)
	}
	served := make(chan error, 1)
	go func() { served <- server.ServeTLS(listener, "", "") }()
	if err := json.NewEncoder(ready).Encode(map[string]string{"ready": local.String()}); err != nil {
		return err
	}
	select {
	case err = <-a.done:
	case err = <-served:
	case <-ctx.Done():
		err = ctx.Err()
	}
	outage := errors.Is(err, errOutage)
	if err != nil && !outage {
		return err
	}
	if len(a.speaker.pcm) == 0 {
		return errors.New("no audio received")
	}
	clock := map[string]any{"origin_ms": a.origin, "received": a.speaker.receipts}
	if err := a.speaker.write(filepath.Join(o.output, "audio.wav"), filepath.Join(o.output, "timestamps.json"), clock); err != nil {
		return err
	}
	metadata := map[string]any{}
	if a.burst != 0 {
		metadata["burst_origin_ms"] = a.burst
	}
	if (a.sent == 0) != outage {
		return errors.New("no reply sent")
	}
	return o.report(a.protocol, a.latency, a.codec.describe(), map[string]any{
		"mode": "agent", "local": local.String(), "peer_history": a.peers,
		"encoded_bytes": map[string]int{"down": a.sent}, "received_payload_bytes": a.received,
		"payload_bitrate_bps": observed(a.sent, a.frames), "end_receipt_lag_ms": a.receiptLag, "tcp": a.tcp,
		"tts_handoff_ms": a.handoffs,
	}, metadata)
}
