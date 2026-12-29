package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"time"

	"github.com/coder/websocket"
	"golang.org/x/sys/unix"
)

// connection is one WebSocket and the timings it took to open.
type connection struct {
	ws       *websocket.Conn
	tls      *tls.Conn
	protocol string
	latency  int
	Local    string  `json:"local"`
	TCP      float64 `json:"tcp_ms"`
	TLS      float64 `json:"tls_ms"`
	Upgrade  float64 `json:"upgrade_ms"`
}

// caller owns the live connection and replaces it when the interface's address moves.
type caller struct {
	options
	iface          *net.Interface
	moved          chan struct{} // An IPv4 address changed. Capacity one coalesces events.
	roots          *x509.CertPool
	current        *connection
	history        []*connection
	rebindDetected *float64
}

// watch signals every IPv4 address change, as browsers do before failing their
// sockets with ERR_NETWORK_CHANGED. TCP alone would retransmit from the lost address.
func watch(moved chan<- struct{}) (stop func(), err error) {
	fd, err := unix.Socket(unix.AF_NETLINK, unix.SOCK_RAW|unix.SOCK_CLOEXEC|unix.SOCK_NONBLOCK, unix.NETLINK_ROUTE)
	if err != nil {
		return nil, err
	}
	if err := unix.Bind(fd, &unix.SockaddrNetlink{Family: unix.AF_NETLINK, Groups: unix.RTMGRP_IPV4_IFADDR}); err != nil {
		return nil, errors.Join(err, unix.Close(fd))
	}
	file := os.NewFile(uintptr(fd), "netlink")
	go func() {
		b := make([]byte, 4096)
		for {
			if _, err := file.Read(b); err != nil {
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

// address returns the interface's IPv4 address, or nil while it has none.
func (c *caller) address() (net.IP, error) {
	addrs, err := c.iface.Addrs()
	if err != nil {
		return nil, err
	}
	for _, a := range addrs {
		if ip := a.(*net.IPNet).IP.To4(); ip != nil {
			return ip, nil
		}
	}
	return nil, nil
}

func (c *caller) dial(ctx context.Context, ip net.IP) (*connection, error) {
	conn := &connection{}
	began := now()
	transport := &http.Transport{DialTLSContext: func(ctx context.Context, network, addr string) (net.Conn, error) {
		dialer := net.Dialer{LocalAddr: &net.TCPAddr{IP: ip}}
		raw, err := dialer.DialContext(ctx, "tcp4", addr)
		if err != nil {
			return nil, err
		}
		connected := now()
		conn.TCP = connected - began
		conn.tls = tls.Client(raw, &tls.Config{RootCAs: c.roots, ServerName: raw.RemoteAddr().(*net.TCPAddr).IP.String()})
		if err := conn.tls.HandshakeContext(ctx); err != nil {
			return nil, errors.Join(err, raw.Close())
		}
		conn.TLS = now() - connected
		return conn.tls, nil
	}}
	protocol := protocols[c.adapter]
	ws, response, err := websocket.Dial(ctx, fmt.Sprintf("wss://%s/voice?max_latency_ms=%d", c.endpoint, c.latency),
		&websocket.DialOptions{HTTPClient: &http.Client{Transport: transport}, Subprotocols: []string{protocol}})
	if err != nil {
		return nil, err
	}
	conn.ws, conn.protocol, conn.Local = ws, ws.Subprotocol(), conn.tls.LocalAddr().String()
	conn.Upgrade = now() - began - conn.TCP - conn.TLS
	if conn.latency, err = strconv.Atoi(response.Header.Get(latencyKey)); err != nil || conn.latency != c.latency || conn.protocol != protocol {
		return nil, errors.Join(fmt.Errorf("agent accepted %q at %d ms", conn.protocol, conn.latency), err, ws.CloseNow())
	}
	return conn, nil
}

// connect opens a connection from the interface's address, waiting for one to exist.
func (c *caller) connect(ctx context.Context) error {
	for {
		ip, err := c.address()
		if err != nil {
			return err
		}
		if ip != nil {
			conn, err := c.dial(ctx, ip)
			if err == nil {
				c.current = conn
				c.history = append(c.history, conn)
				return nil
			}
			// An address removed mid-handshake is another move, not a failure.
			if again, e := c.address(); e != nil || again.Equal(ip) {
				return errors.Join(err, e)
			}
			continue
		}
		select {
		case <-c.moved:
		case <-ctx.Done():
			return ctx.Err()
		}
	}
}

// follow reconnects if the live connection's address left the interface.
func (c *caller) follow(ctx context.Context) (bool, error) {
	ip, err := c.address()
	if err != nil || ip == nil || ip.Equal(c.current.tls.LocalAddr().(*net.TCPAddr).IP) {
		return false, err
	}
	c.current.ws.CloseNow()
	return true, c.connect(ctx)
}

// send writes one frame, moving it to a new connection if this one's address is gone.
// Frames TCP had accepted but not delivered are lost with the old connection.
func (c *caller) send(ctx context.Context, data []byte) error {
	err := c.current.ws.Write(ctx, websocket.MessageBinary, data)
	if err == nil {
		return nil
	}
	if c.epoch >= 4 {
		stamp := now()
		c.rebindDetected = &stamp
		return err
	}
	if moved, e := c.follow(ctx); e != nil || !moved {
		stamp := now()
		c.rebindDetected = &stamp
		return errors.Join(err, e)
	}
	return c.current.ws.Write(ctx, websocket.MessageBinary, data)
}

// runCaller speaks one utterance and plays the reply.
func runCaller(ctx context.Context, o options) error {
	pcm, err := readWAV(filepath.Join(o.input, o.uplink+".wav"))
	if err != nil {
		return err
	}
	codec, err := newCodec(protocols[o.adapter])
	if err != nil {
		return err
	}
	c := &caller{options: o, moved: make(chan struct{}, 1), roots: x509.NewCertPool()}
	public, err := os.ReadFile(filepath.Join(o.control, certFile))
	if err != nil {
		return err
	}
	if !c.roots.AppendCertsFromPEM(public) {
		return errors.New("invalid agent certificate")
	}
	if c.iface, err = interfaceOf(net.ParseIP(o.bind)); err != nil {
		return err
	}
	if c.epoch < 4 {
		stop, err := watch(c.moved)
		if err != nil {
			return err
		}
		defer stop()
	}

	// A call is normally up before the caller speaks. A cold connect starts with
	// the user already talking, so the microphone queues until the upgrade.
	cold := o.kind == "cold-connect"
	if !cold {
		if err := c.connect(ctx); err != nil {
			return err
		}
	}
	origin := now()
	if err := o.event("utterance_started", origin); err != nil {
		return err
	}
	// Hold the whole utterance so a stalled connection never blocks the microphone.
	mic := make(chan []byte, len(pcm)/samples+2)
	encoded := make(chan error, 1)
	go func() {
		defer close(mic)
		encoded <- utterance(codec, pcm, func() {}, func(i int, data []byte) error {
			// A frame exists once its last sample has been spoken.
			sleepUntil(origin + float64((i+1)*frameMS))
			mic <- data
			return ctx.Err()
		})
	}()
	if cold {
		if err := c.connect(ctx); err != nil {
			return err
		}
	}
	if err := say(ctx, c.current.ws, "start", origin); err != nil {
		return err
	}
	var sent, frames int
	for talking := true; talking; {
		select {
		case <-c.moved:
			if _, err := c.follow(ctx); err != nil {
				return err
			}
		case data, ok := <-mic:
			if talking = ok; !ok {
				break
			}
			if err := c.send(ctx, data); err != nil {
				return err
			}
			sent += len(data)
			frames++
		}
	}
	if err := <-encoded; err != nil {
		return err
	}
	if err := say(ctx, c.current.ws, "end", now()); err != nil {
		return err
	}

	player := speaker{blocks: make([]block, 0)}
	var burst float64
	var received int
	hearCtx := ctx
	var timeoutCancel context.CancelFunc
	if o.epoch >= 4 {
		recoveryTimeout := o.recoveryTimeout
		if recoveryTimeout <= 0 {
			recoveryTimeout = 5000
		}
		hearCtx, timeoutCancel = context.WithTimeout(ctx, time.Duration(recoveryTimeout)*time.Millisecond)
	}
	for done := false; !done; {
		data, m, err := hear(hearCtx, c.current.ws)
		if err != nil {
			if hearCtx.Err() == nil && !errors.Is(err, context.DeadlineExceeded) && !errors.Is(err, context.Canceled) {
				return err
			}
			if err := c.report(c.current.protocol, c.current.latency, codec.describe(), map[string]any{
				"mode": "sender", "aec_mode": "none", "media_interface": c.iface.Name,
				"encoded_bytes":       map[string]int{"up": sent, "down": received},
				"payload_bitrate_bps": observed(sent, frames), "connections": c.history,
				"hop":                map[string]any{"local": c.current.tls.LocalAddr().String(), "remote": c.current.tls.RemoteAddr().String()},
				"rebind_detected_ms": valueOrNil(c.rebindDetected),
			}, map[string]any{}); err != nil {
				return err
			}
			if err := player.write(filepath.Join(o.output, "downlink.wav"), filepath.Join(o.output, "downlink_timestamps.json"), map[string]any{"origin_ms": origin}, false); err != nil {
				return err
			}
			return nil
		}
		switch {
		case data != nil && burst != 0:
			pcm, err := codec.decode(data)
			if err != nil {
				return err
			}
			player.play(pcm, now())
			received += len(data)
		case m.Type == "reply" && burst == 0:
			burst = m.At
			if timeoutCancel != nil {
				timeoutCancel()
				hearCtx = ctx
			}
		case m.Type == "done" && burst != 0:
			done = true
		default:
			return fmt.Errorf("unexpected %q message", m.Type)
		}
	}
	if err := say(ctx, c.current.ws, "heard", now()); err != nil {
		return err
	}
	// The call stays up until the reply has played out.
	sleepUntil(player.end)
	stats, err := tcpStats(c.current.tls)
	if err != nil {
		return err
	}
	if err := c.current.ws.Close(websocket.StatusNormalClosure, ""); err != nil {
		return err
	}
	if err := player.write(filepath.Join(o.output, "downlink.wav"), filepath.Join(o.output, "downlink_timestamps.json"), map[string]any{"origin_ms": burst}, false); err != nil {
		return err
	}
	return o.report(c.current.protocol, c.current.latency, codec.describe(), map[string]any{
		"mode": "sender", "hop": map[string]any{"local": stats["local"], "remote": stats["remote"]},
		"media_interface": c.iface.Name, "aec_mode": "none",
		"encoded_bytes": map[string]int{"up": sent, "down": received}, "payload_bitrate_bps": observed(sent, frames),
		"connections": c.history, "tcp": stats,
		"rebind_detected_ms": valueOrNil(c.rebindDetected),
	}, map[string]any{})
}

func valueOrNil(value *float64) any {
	if value == nil {
		return nil
	}
	return *value
}
