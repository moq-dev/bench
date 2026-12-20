// Pion's native benchmark endpoint. ffmpeg supplies H.264 and Opus elementary
// streams while Pion supplies ICE, SRTP, TWCC and GCC.
package main

import (
	"bufio"
	"bytes"
	"debug/buildinfo"
	"encoding/binary"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/pion/ice/v4"
	"github.com/pion/interceptor"
	"github.com/pion/interceptor/pkg/cc"
	"github.com/pion/rtp"
	"github.com/pion/rtp/codecs"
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
type y4mInfo struct {
	width, height, frames int
	fps, duration         time.Duration
}

func readY4M(path string) (y4mInfo, error) {
	f, e := os.Open(path)
	if e != nil {
		return y4mInfo{}, e
	}
	defer f.Close()
	r := bufio.NewReader(f)
	line, e := r.ReadString('\n')
	if e != nil {
		return y4mInfo{}, e
	}
	fields := strings.Fields(line)
	if len(fields) == 0 || fields[0] != "YUV4MPEG2" {
		return y4mInfo{}, errors.New("input-video is not Y4M")
	}
	w, h := 0, 0
	num, den := 30, 1
	for _, p := range fields[1:] {
		if len(p) < 2 {
			continue
		}
		switch p[0] {
		case 'W':
			w, _ = strconv.Atoi(p[1:])
		case 'H':
			h, _ = strconv.Atoi(p[1:])
		case 'F':
			_, _ = fmt.Sscanf(p[1:], "%d:%d", &num, &den)
		}
	}
	if w <= 0 || h <= 0 || w%2 != 0 || h%2 != 0 {
		return y4mInfo{}, errors.New("invalid Y4M dimensions")
	}
	size := int64(w * h * 3 / 2)
	frames := 0
	for {
		marker, er := r.ReadString('\n')
		if er == io.EOF {
			break
		}
		if er != nil {
			return y4mInfo{}, er
		}
		if !strings.HasPrefix(marker, "FRAME") {
			return y4mInfo{}, errors.New("invalid Y4M frame marker")
		}
		if _, er = io.CopyN(io.Discard, r, size); er != nil {
			return y4mInfo{}, er
		}
		frames++
	}
	if frames == 0 {
		return y4mInfo{}, errors.New("input-video has no frames")
	}
	fps := time.Duration(float64(time.Second) * float64(den) / float64(num))
	return y4mInfo{w, h, frames, fps, time.Duration(frames) * fps}, nil
}
func wavDuration(path string) (time.Duration, error) {
	b, e := os.ReadFile(path)
	if e != nil {
		return 0, e
	}
	if len(b) < 44 || string(b[:4]) != "RIFF" || string(b[8:12]) != "WAVE" {
		return 0, errors.New("input-audio is not WAV")
	}
	rate := binary.LittleEndian.Uint32(b[24:28])
	channels := binary.LittleEndian.Uint16(b[22:24])
	bits := binary.LittleEndian.Uint16(b[34:36])
	if rate != 48000 || channels != 1 || bits != 16 {
		return 0, errors.New("audio must be mono PCM16 at 48 kHz")
	}
	i := bytes.Index(b, []byte("data"))
	if i < 0 || i+8 > len(b) {
		return 0, errors.New("WAV has no data chunk")
	}
	n := binary.LittleEndian.Uint32(b[i+4 : i+8])
	return time.Duration(n/2) * time.Second / 48000, nil
}

func startEncoder(path string, audio bool) (*exec.Cmd, io.ReadCloser, error) {
	args := []string{"-hide_banner", "-loglevel", "error", "-re", "-i", path}
	if audio {
		args = append(args, "-c:a", "libopus", "-application", "voip", "-frame_duration", "20", "-f", "ogg", "pipe:1")
	} else {
		args = append(args, "-an", "-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency", "-g", "30", "-keyint_min", "30", "-x264-params", "repeat-headers=1", "-f", "h264", "pipe:1")
	}
	cmd := exec.Command("ffmpeg", args...)
	cmd.Stderr = os.Stderr
	out, e := cmd.StdoutPipe()
	if e != nil {
		return nil, nil, e
	}
	if e = cmd.Start(); e != nil {
		return nil, nil, e
	}
	return cmd, out, nil
}
func ffmpeg(args ...string) (*exec.Cmd, io.WriteCloser, io.ReadCloser, error) {
	cmd := exec.Command("ffmpeg", args...)
	cmd.Stderr = os.Stderr
	in, e := cmd.StdinPipe()
	if e != nil {
		return nil, nil, nil, e
	}
	out, e := cmd.StdoutPipe()
	if e != nil {
		_ = in.Close()
		return nil, nil, nil, e
	}
	if e = cmd.Start(); e != nil {
		_ = in.Close()
		return nil, nil, nil, e
	}
	return cmd, in, out, nil
}

func nalUnits(r io.Reader, fn func([]byte) error) error {
	b, e := io.ReadAll(r)
	if e != nil {
		return e
	}
	starts := []int{}
	for i := 0; i+3 < len(b); i++ {
		if b[i] == 0 && b[i+1] == 0 && b[i+2] == 1 {
			starts = append(starts, i)
		} else if i+4 < len(b) && b[i] == 0 && b[i+1] == 0 && b[i+2] == 0 && b[i+3] == 1 {
			starts = append(starts, i)
			i++
		}
	}
	for i, s := range starts {
		off := s + 3
		if b[s+2] == 0 {
			off++
		}
		end := len(b)
		if i+1 < len(starts) {
			end = starts[i+1]
		}
		if end > off && b[off]&0x1f != 9 {
			if e = fn(b[off:end]); e != nil {
				return e
			}
		}
	}
	return nil
}
func oggPackets(r io.Reader, fn func([]byte) error) error {
	data, e := io.ReadAll(r)
	if e != nil {
		return e
	}
	var pending []byte
	headers := 0
	for off := 0; off+27 <= len(data); {
		if string(data[off:off+4]) != "OggS" {
			return errors.New("invalid ffmpeg Ogg stream")
		}
		n := int(data[off+26])
		end := off + 27 + n
		if end > len(data) {
			break
		}
		bodyLen := 0
		for _, v := range data[off+27 : end] {
			bodyLen += int(v)
		}
		if end+bodyLen > len(data) {
			break
		}
		body := data[end : end+bodyLen]
		pos := 0
		for _, v := range data[off+27 : end] {
			l := int(v)
			pending = append(pending, body[pos:pos+l]...)
			pos += l
			if l < 255 {
				if headers < 2 {
					headers++
				} else {
					if e = fn(append([]byte(nil), pending...)); e != nil {
						return e
					}
				}
				pending = nil
			}
		}
		off = end + bodyLen
	}
	return nil
}
func writeRTP(v, a *webrtc.TrackLocalStaticRTP, video, audio string, count *int64, mu *sync.Mutex) error {
	vc, vo, e := startEncoder(video, false)
	if e != nil {
		return e
	}
	defer vc.Wait()
	ac, ao, e := startEncoder(audio, true)
	if e != nil {
		return e
	}
	defer ac.Wait()
	var wg sync.WaitGroup
	var first error
	var once sync.Once
	fail := func(x error) { once.Do(func() { first = x }) }
	wg.Add(2)
	go func() {
		defer wg.Done()
		seq := uint16(0)
		ts := uint32(0)
		p := rtp.NewPacketizer(1200, 102, 1, &codecs.H264Payloader{}, rtp.NewRandomSequencer(), 90000)
		e := nalUnits(vo, func(n []byte) error {
			if len(n) == 0 {
				return nil
			}
			pkts := p.Packetize(n, ts)
			for _, pkt := range pkts {
				pkt.SequenceNumber = seq
				seq++
				if e := v.WriteRTP(pkt); e != nil {
					return e
				}
				mu.Lock()
				*count += int64(len(pkt.Payload))
				mu.Unlock()
			}
			if n[0]&0x1f == 1 {
				ts += 3000
			}
			return nil
		})
		if e != nil {
			fail(e)
		}
	}()
	go func() {
		defer wg.Done()
		seq := uint16(0)
		ts := uint32(0)
		p := rtp.NewPacketizer(1200, 111, 2, &codecs.OpusPayloader{}, rtp.NewRandomSequencer(), 48000)
		e := oggPackets(ao, func(n []byte) error {
			for _, pkt := range p.Packetize(n, ts) {
				pkt.SequenceNumber = seq
				seq++
				if e := a.WriteRTP(pkt); e != nil {
					return e
				}
				mu.Lock()
				*count += int64(len(pkt.Payload))
				mu.Unlock()
			}
			ts += 960
			return nil
		})
		if e != nil {
			fail(e)
		}
	}()
	wg.Wait()
	return first
}

type videoDecoder struct {
	cmd     *exec.Cmd
	in      io.WriteCloser
	mu      sync.Mutex
	pending []byte
}

func newVideoDecoder(path string) (*videoDecoder, error) {
	cmd, in, out, e := ffmpeg("-hide_banner", "-loglevel", "error", "-f", "h264", "-i", "pipe:0", "-pix_fmt", "yuv420p", "-f", "yuv4mpegpipe", "pipe:1")
	if e != nil {
		return nil, e
	}
	f, e := os.Create(path)
	if e != nil {
		return nil, e
	}
	d := &videoDecoder{cmd: cmd, in: in}
	go func() { _, _ = io.Copy(f, out); _ = f.Close() }()
	return d, nil
}
func (d *videoDecoder) write(p []byte) error {
	d.mu.Lock()
	defer d.mu.Unlock()
	if len(p) == 0 {
		return nil
	}
	typ := p[0] & 0x1f
	switch typ {
	case 1, 5, 7, 8:
		d.pending = append(d.pending, 0, 0, 0, 1)
		d.pending = append(d.pending, p...)
	case 24:
		for len(p) >= 3 {
			n := int(binary.BigEndian.Uint16(p[1:3]))
			if n+3 > len(p) {
				break
			}
			d.pending = append(d.pending, 0, 0, 0, 1)
			d.pending = append(d.pending, p[3:3+n]...)
			p = p[3+n:]
		}
	case 28:
		if len(p) < 2 {
			return nil
		}
		h := p[1]
		if h&0x80 != 0 {
			d.pending = append(d.pending, 0, 0, 0, 1, (p[0]&0xe0)|(h&0x1f))
		}
		d.pending = append(d.pending, p[2:]...)
		if h&0x40 != 0 {
		}
	}
	if len(d.pending) > 1<<15 {
		_, e := d.in.Write(d.pending)
		d.pending = nil
		return e
	}
	return nil
}
func (d *videoDecoder) close() error {
	d.mu.Lock()
	if len(d.pending) > 0 {
		_, _ = d.in.Write(d.pending)
	}
	_ = d.in.Close()
	d.mu.Unlock()
	return d.cmd.Wait()
}

func oggPage(packet []byte, granule uint64, seq uint32) []byte {
	h := make([]byte, 28+len(packet))
	copy(h, "OggS")
	binary.LittleEndian.PutUint64(h[6:14], granule)
	binary.LittleEndian.PutUint32(h[18:22], seq)
	h[26] = 1
	h[27] = byte(len(packet))
	copy(h[28:], packet)
	crc := uint32(0)
	for _, b := range h {
		crc ^= uint32(b) << 24
		for i := 0; i < 8; i++ {
			if crc&0x80000000 != 0 {
				crc = (crc << 1) ^ 0x04c11db7
			} else {
				crc <<= 1
			}
		}
	}
	binary.LittleEndian.PutUint32(h[22:26], crc)
	return h
}

func opusHeaders() []byte {
	head := []byte("OpusHead")
	head = append(head, 1, 1)
	preSkip := make([]byte, 2)
	binary.LittleEndian.PutUint16(preSkip, 312)
	head = append(head, preSkip...)
	rate := make([]byte, 4)
	binary.LittleEndian.PutUint32(rate, 48000)
	head = append(head, rate...)
	head = append(head, 0, 0, 0)
	tags := append([]byte("OpusTags"), 0, 0, 0, 0, 0, 0, 0, 0)
	return append(oggPage(head, 0, 0), oggPage(tags, 0, 1)...)
}
func runtimePionVersion() (string, error) {
	info, e := buildinfo.ReadFile(os.Args[0])
	if e != nil {
		return "", e
	}
	for _, d := range info.Deps {
		if d.Path == "github.com/pion/webrtc/v4" {
			return d.Version, nil
		}
	}
	return "", errors.New("Pion version missing from build info")
}

var candRE = regexp.MustCompile(`(?m)^a=candidate:([^ ]+ [^ ]+ [^ ]+ )([^ ]+) [^ ]+ [^ ]+`)

func rewriteCandidates(s, shaped string) string {
	_, port, _ := net.SplitHostPort(shaped)
	return candRE.ReplaceAllString(s, "a=candidate:${1}${2} 127.0.0.2 "+port)
}
func negotiate(i, t *webrtc.PeerConnection, shaped string) error {
	o, e := i.CreateOffer(nil)
	if e != nil {
		return e
	}
	if e = i.SetLocalDescription(o); e != nil {
		return e
	}
	<-webrtc.GatheringCompletePromise(i)
	o = *i.LocalDescription()
	o.SDP = rewriteCandidates(o.SDP, shaped)
	if e = t.SetRemoteDescription(o); e != nil {
		return e
	}
	a, e := t.CreateAnswer(nil)
	if e != nil {
		return e
	}
	if e = t.SetLocalDescription(a); e != nil {
		return e
	}
	<-webrtc.GatheringCompletePromise(t)
	a = *t.LocalDescription()
	a.SDP = rewriteCandidates(a.SDP, shaped)
	return i.SetRemoteDescription(a)
}
func selectedPair(pc *webrtc.PeerConnection) (map[string]string, error) {
	for n := 0; n < 200; n++ {
		for _, raw := range pc.GetStats() {
			if p, ok := raw.(webrtc.ICECandidatePairStats); ok && (p.Nominated || string(p.State) == "succeeded") {
				local, remote := "", ""
				for _, r := range pc.GetStats() {
					if c, ok := r.(webrtc.ICECandidateStats); ok {
						if c.ID == p.LocalCandidateID {
							local = net.JoinHostPort(c.IP, strconv.Itoa(int(c.Port)))
						}
						if c.ID == p.RemoteCandidateID {
							remote = net.JoinHostPort(c.IP, strconv.Itoa(int(c.Port)))
						}
					}
				}
				if local != "" && remote != "" {
					return map[string]string{"local": local, "remote": remote}, nil
				}
			}
		}
		time.Sleep(20 * time.Millisecond)
	}
	return nil, errors.New("Pion did not select an ICE candidate pair")
}

func main() {
	log.SetFlags(0)
	mode := flag.String("mode", "sender", "")
	iv := flag.String("input-video", "", "")
	ia := flag.String("input-audio", "", "")
	ov := flag.String("output-video", "", "")
	oa := flag.String("output-audio", "", "")
	sh := flag.String("shaper-addr", "-", "")
	mp := flag.String("manifest-out", "", "")
	tp := flag.String("timestamps-out", "", "")
	flag.Parse()
	if *sh != "-" || (*mode != "sender" && *mode != "receiver") || *iv == "" || *ia == "" || *ov == "" || *oa == "" || *mp == "" || *tp == "" {
		log.Fatal("invalid adapter arguments")
	}
	vi, e := readY4M(*iv)
	if e != nil {
		log.Fatal(e)
	}
	ad, e := wavDuration(*ia)
	if e != nil {
		log.Fatal(e)
	}
	duration := vi.duration
	if ad > duration {
		duration = ad
	}
	conn, e := net.ListenUDP("udp4", &net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: 0})
	if e != nil {
		log.Fatal(e)
	}
	defer conn.Close()
	fmt.Println(conn.LocalAddr())
	_ = os.Stdout.Sync()
	var shaped string
	if _, e = fmt.Fscan(os.Stdin, &shaped); e != nil {
		log.Fatal(e)
	}
	if !strings.HasPrefix(shaped, "127.0.0.2:") {
		log.Fatal("shaper address must be 127.0.0.2")
	}
	mux := ice.NewUDPMuxDefault(ice.UDPMuxParams{UDPConn: conn})
	defer mux.Close()
	me := &webrtc.MediaEngine{}
	if e = me.RegisterDefaultCodecs(); e != nil {
		log.Fatal(e)
	}
	reg := &interceptor.Registry{}
	factory, e := cc.NewInterceptor(nil)
	if e != nil {
		log.Fatal(e)
	}
	reg.Add(factory)
	if e = webrtc.RegisterDefaultInterceptors(me, reg); e != nil {
		log.Fatal(e)
	}
	var se webrtc.SettingEngine
	se.SetICEUDPMux(mux)
	se.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	se.SetIncludeLoopbackCandidate(true)
	se.SetNAT1To1IPs([]string{"127.0.0.2"}, webrtc.ICECandidateTypeHost)
	api := webrtc.NewAPI(webrtc.WithMediaEngine(me), webrtc.WithInterceptorRegistry(reg), webrtc.WithSettingEngine(se))
	i, e := api.NewPeerConnection(webrtc.Configuration{})
	if e != nil {
		log.Fatal(e)
	}
	t, e := api.NewPeerConnection(webrtc.Configuration{})
	if e != nil {
		log.Fatal(e)
	}
	defer i.Close()
	defer t.Close()
	v, e := webrtc.NewTrackLocalStaticRTP(webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeH264, ClockRate: 90000}, "video", "pion")
	if e != nil {
		log.Fatal(e)
	}
	a, e := webrtc.NewTrackLocalStaticRTP(webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeOpus, ClockRate: 48000, Channels: 2}, "audio", "pion")
	if e != nil {
		log.Fatal(e)
	}
	offerer, answerer := i, t
	if *mode == "receiver" {
		offerer, answerer = t, i
	}
	if _, e = offerer.AddTrack(v); e != nil {
		log.Fatal(e)
	}
	if _, e = offerer.AddTrack(a); e != nil {
		log.Fatal(e)
	}
	var count int64
	var mu sync.Mutex
	var vd *videoDecoder
	var audioPackets [][]byte
	var audioMu sync.Mutex
	var videoTimes []int64
	var audioTimes []map[string]any
	origin := time.Now()
	answerer.OnTrack(func(track *webrtc.TrackRemote, _ *webrtc.RTPReceiver) {
		for {
			pkt, _, er := track.ReadRTP()
			if er != nil {
				return
			}
			ms := time.Now().UnixMilli()
			if track.Kind() == webrtc.RTPCodecTypeVideo {
				if vd != nil {
					_ = vd.write(pkt.Payload)
				}
				videoTimes = append(videoTimes, ms)
			} else {
				audioMu.Lock()
				audioPackets = append(audioPackets, append([]byte(nil), pkt.Payload...))
				audioTimes = append(audioTimes, map[string]any{"sample": (len(audioPackets) - 1) * 960, "capture_ms": ms})
				audioMu.Unlock()
			}
		}
	})
	if e = negotiate(offerer, answerer, shaped); e != nil {
		log.Fatal(e)
	}
	pair, e := selectedPair(offerer)
	if e != nil {
		log.Fatal(e)
	}
	vd, e = newVideoDecoder(*ov)
	if e != nil {
		log.Fatal(e)
	}
	origin = time.Now().Add(100 * time.Millisecond)
	go func() {
		if er := writeRTP(v, a, *iv, *ia, &count, &mu); er != nil {
			log.Print(er)
		}
	}()
	time.Sleep(duration + 2*time.Second)
	if e = vd.close(); e != nil {
		log.Fatal(e)
	}
	audioMu.Lock()
	ogg := []byte{}
	for n, p := range audioPackets {
		ogg = append(ogg, oggPage(p, uint64((n+1)*960), uint32(n+2))...)
	}
	audioMu.Unlock()
	if len(audioPackets) == 0 {
		log.Fatal("receiver got no Opus RTP packets")
	}
	ogg = append(opusHeaders(), ogg...)
	cmd, in, out, er := ffmpeg("-hide_banner", "-loglevel", "error", "-f", "ogg", "-i", "pipe:0", "-ar", "48000", "-ac", "1", "-f", "wav", "pipe:1")
	if er == nil {
		_, _ = in.Write(ogg)
		_ = in.Close()
		decoded, _ := io.ReadAll(out)
		if e = cmd.Wait(); e != nil {
			log.Fatal(e)
		}
		_ = os.WriteFile(*oa, decoded, 0644)
	} else {
		log.Fatal(er)
	}
	version, e := runtimePionVersion()
	if e != nil {
		log.Fatal(e)
	}
	pair["local"] = conn.LocalAddr().String()
	dir := "up"
	if *mode == "receiver" {
		dir = "down"
	}
	m := manifest{"webrtc-pion-p2p", *mode, "p2p", "webrtc-udp", "h264", "opus", "ffmpeg libx264/libopus", "ffmpeg h264/opus", pair, map[string]string{"pion": version}, map[string]int64{dir: count}}
	raw, _ := json.MarshalIndent(m, "", "  ")
	if e = os.WriteFile(filepath.Clean(*mp), append(raw, '\n'), 0644); e != nil {
		log.Fatal(e)
	}
	ts := map[string]any{"origin_ms": origin.UnixMilli(), "video_ms": videoTimes, "audio": audioTimes}
	raw, _ = json.Marshal(ts)
	if e = os.WriteFile(*tp, append(raw, '\n'), 0644); e != nil {
		log.Fatal(e)
	}
}

var _ ice.UDPMux
