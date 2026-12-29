package main

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"runtime"
	"runtime/debug"
	"strings"

	"github.com/coder/websocket"
	"golang.org/x/sys/unix"
)

const (
	// The subprotocol is the codec negotiation. A peer that cannot speak it fails the upgrade.
	opusProtocol = "voice.opus.48000"
	pcmProtocol  = "voice.pcm16.24000"
	// The agent echoes the budget it accepted on the upgrade response.
	latencyKey = "Max-Latency-Ms"
	certFile   = "agent.pem"
)

var protocols = map[string]string{"ws-opus": opusProtocol, "ws-pcm16": pcmProtocol}

// message is a text frame. Audio always travels as bare binary frames.
type message struct {
	// start opens the caller's turn, end closes it, reply opens the agent's, done closes it,
	// and heard confirms the caller has all of it.
	Type string `json:"type"`
	// At is the sender's monotonic clock: the turn's origin, or its end.
	At float64 `json:"at_ms"`
}

func say(ctx context.Context, ws *websocket.Conn, kind string, at float64) error {
	b, err := json.Marshal(message{kind, at})
	if err != nil {
		return err
	}
	return ws.Write(ctx, websocket.MessageText, b)
}

// hear returns the next audio payload, or the next message when data is nil.
func hear(ctx context.Context, ws *websocket.Conn) (data []byte, m message, err error) {
	kind, b, err := ws.Read(ctx)
	if err != nil {
		return nil, m, err
	}
	if kind == websocket.MessageBinary {
		return b, m, nil
	}
	return nil, m, json.Unmarshal(b, &m)
}

// tcpStats reads the kernel's view of the media connection.
func tcpStats(conn *tls.Conn) (map[string]any, error) {
	raw, err := conn.NetConn().(*net.TCPConn).SyscallConn()
	if err != nil {
		return nil, err
	}
	var info *unix.TCPInfo
	var control string
	var infoErr, controlErr error
	if err := raw.Control(func(fd uintptr) {
		info, infoErr = unix.GetsockoptTCPInfo(int(fd), unix.IPPROTO_TCP, unix.TCP_INFO)
		control, controlErr = unix.GetsockoptString(int(fd), unix.IPPROTO_TCP, unix.TCP_CONGESTION)
	}); err != nil {
		return nil, err
	}
	if err := errors.Join(infoErr, controlErr); err != nil {
		return nil, err
	}
	state := conn.ConnectionState()
	return map[string]any{
		"local": conn.LocalAddr().String(), "remote": conn.RemoteAddr().String(),
		"tls": tls.VersionName(state.Version), "cipher": tls.CipherSuiteName(state.CipherSuite),
		"congestion_control": control, "bytes_sent": info.Bytes_sent, "bytes_received": info.Bytes_received,
		"retransmits": info.Total_retrans, "rtt_us": info.Rtt, "min_rtt_us": info.Min_rtt, "rto_us": info.Rto,
	}, nil
}

// interfaceOf returns the live interface that holds ip.
func interfaceOf(ip net.IP) (*net.Interface, error) {
	interfaces, err := net.Interfaces()
	if err != nil {
		return nil, err
	}
	for _, i := range interfaces {
		addrs, err := i.Addrs()
		if err != nil {
			return nil, err
		}
		for _, a := range addrs {
			if a.(*net.IPNet).IP.Equal(ip) {
				return &i, nil
			}
		}
	}
	return nil, fmt.Errorf("no interface holds %s", ip)
}

// pins reports the versions linked into this binary and its codec library.
func pins(f format) (map[string]string, error) {
	info, ok := debug.ReadBuildInfo()
	if !ok {
		return nil, errors.New("missing build info")
	}
	versions := map[string]string{"go": strings.TrimPrefix(runtime.Version(), "go")}
	for _, d := range info.Deps {
		if d.Path == "github.com/coder/websocket" && d.Replace == nil {
			versions["coder-websocket"] = d.Version
		}
	}
	if versions["coder-websocket"] == "" {
		return nil, errors.New("no pinned WebSocket version in build info")
	}
	for name, version := range f.Versions {
		versions[name] = version
	}
	return versions, nil
}

// options are the runner's arguments for one role.
type options struct {
	role, adapter, kind    string
	input, output, control string
	bind, endpoint         string
	manifest, events       string
	uplink, downlink       string
	minLatency, latency    int
	recoveryTimeout        int
	speed                  float64
	epoch                  int
}

func (o options) event(name string, at float64) error {
	f, err := os.OpenFile(o.events, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	if err != nil {
		return err
	}
	err = json.NewEncoder(f).Encode(map[string]any{"event": name, "monotonic_ms": at})
	return errors.Join(err, f.Close())
}

// report writes the fields both roles observe, plus the role's own.
func (o options) report(protocol string, latency int, f format, manifest, metadata map[string]any) error {
	versions, err := pins(f)
	if err != nil {
		return err
	}
	shared := map[string]any{
		"adapter": o.adapter, "transport": "websocket", "topology": "direct", "subprotocol": protocol,
		"codec": f.Name, "negotiated_codec": f.Name, "sample_rate_hz": f.Rate, "channels": 1,
		"bitrate_bps": f.Bitrate, "opus_mode": f.OpusMode, "encoder_backend": f.Encoder, "decoder_backend": f.Decoder,
		// TCP delivers every byte in order: neither a skip ceiling nor a playout floor is enforced.
		"min_latency_ms": nil, "max_latency_ms": nil, "requested_max_latency_ms": latency, "versions": versions,
	}
	for k, v := range manifest {
		shared[k] = v
	}
	if err := writeJSON(o.manifest, shared); err != nil {
		return err
	}
	metadata["uplink_asset_id"], metadata["downlink_asset_id"] = o.uplink, o.downlink
	return writeJSON(filepath.Join(o.output, o.role+".metadata.json"), metadata)
}

// observed is the mean payload bitrate over the audio it carries.
func observed(bytes, frames int) int { return bytes * 8 * 1000 / (max(frames, 1) * frameMS) }
