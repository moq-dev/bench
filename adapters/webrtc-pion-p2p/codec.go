package main

/*
#cgo pkg-config: x264 opus libavcodec libavutil
#include <stdint.h>
#include <x264.h>
#include <opus.h>
#include <libavcodec/avcodec.h>
#include <libavutil/imgutils.h>

static void bitrate(x264_param_t *p, int kbps) {
    p->rc.i_bitrate = p->rc.i_vbv_max_bitrate = kbps;
    p->rc.i_vbv_buffer_size = kbps;
}

static x264_t *open_video(int width, int height, int fps, int kbps) {
    x264_param_t p;
    if (x264_param_default_preset(&p, "veryfast", "zerolatency") < 0) return NULL;
    p.i_width = width;
    p.i_height = height;
    p.i_csp = X264_CSP_I420;
    p.i_fps_num = fps;
    p.i_fps_den = 1;
    p.i_level_idc = 31;
    p.i_keyint_max = fps;
    // The default is one slice per thread and a thread count from the host's cores. On 64
    // cores that sent every frame in at least 11 packets, however small.
    p.i_threads = 1;
    p.b_repeat_headers = p.b_annexb = 1;
    p.i_log_level = X264_LOG_WARNING;
    p.rc.i_rc_method = X264_RC_ABR;
    bitrate(&p, kbps);
    if (x264_param_apply_profile(&p, "baseline") < 0) return NULL;
    return x264_encoder_open(&p);
}

static int encode_video(x264_t *enc, uint8_t *raw, int pts, int kbps, int idr, uint8_t **out) {
    x264_param_t p;
    x264_encoder_parameters(enc, &p);
    if (p.rc.i_bitrate != kbps) {
        bitrate(&p, kbps);
        if (x264_encoder_reconfig(enc, &p) < 0) return -1;
    }
    x264_picture_t pic, result;
    x264_picture_init(&pic);
    pic.i_pts = pts;
    pic.i_type = idr ? X264_TYPE_IDR : X264_TYPE_AUTO;
    pic.img.i_csp = p.i_csp;
    pic.img.i_plane = 3;
    pic.img.i_stride[0] = p.i_width;
    pic.img.i_stride[1] = pic.img.i_stride[2] = p.i_width / 2;
    pic.img.plane[0] = raw;
    pic.img.plane[1] = raw + p.i_width * p.i_height;
    pic.img.plane[2] = pic.img.plane[1] + p.i_width * p.i_height / 4;
    x264_nal_t *nals;
    int count;
    int size = x264_encoder_encode(enc, &nals, &count, &pic, &result);
    if (size > 0) *out = nals[0].p_payload;
    return size;
}

static int current_kbps(x264_t *enc) {
    x264_param_t p;
    x264_encoder_parameters(enc, &p);
    return p.rc.i_bitrate;
}

static AVCodecContext *open_decoder(int pixels) {
    const AVCodec *codec = avcodec_find_decoder(AV_CODEC_ID_H264);
    if (!codec) return NULL;
    AVCodecContext *ctx = avcodec_alloc_context3(codec);
    if (!ctx) return NULL;
    ctx->max_pixels = pixels;
    ctx->thread_count = 1;
    ctx->flags |= AV_CODEC_FLAG_LOW_DELAY;
    if (avcodec_open2(ctx, codec, NULL) < 0) avcodec_free_context(&ctx);
    return ctx;
}

static void close_decoder(AVCodecContext *ctx) { avcodec_free_context(&ctx); }

// A lossy stream can lack parameter sets until the next IDR.
static int decode_video(AVCodecContext *ctx, uint8_t *data, int size, uint8_t *dst, int width, int height) {
    AVPacket *packet = av_packet_alloc();
    AVFrame *frame = av_frame_alloc();
    int rc = AVERROR(ENOMEM);
    if (!frame || !packet || av_new_packet(packet, size) < 0) goto done;
    memcpy(packet->data, data, size);
    rc = avcodec_send_packet(ctx, packet);
    if (rc >= 0) rc = avcodec_receive_frame(ctx, frame);
    if (rc == AVERROR(EAGAIN) || rc == AVERROR_INVALIDDATA) {
        rc = 0;
    } else if (rc >= 0) {
        if (frame->format != AV_PIX_FMT_YUV420P || frame->width != width || frame->height != height) {
            rc = AVERROR(EINVAL);
        } else {
            rc = av_image_copy_to_buffer(dst, width*height*3/2, (const uint8_t *const *)frame->data,
                                         frame->linesize, frame->format, width, height, 1);
        }
    }
done:
    av_frame_free(&frame);
    av_packet_free(&packet);
    return rc;
}

static int opus_rate(OpusEncoder *enc, int bps) {
    return opus_encoder_ctl(enc, OPUS_SET_BITRATE(bps));
}
*/
import "C"

import (
	"errors"
	"fmt"
	"sync/atomic"
	"unsafe"
)

type codecs struct {
	encoder  *C.x264_t
	decoder  *C.AVCodecContext
	opusEnc  *C.OpusEncoder
	opusDec  *C.OpusDecoder
	keyframe atomic.Bool
}

func (c *codecs) openEncoders(kbps int) error {
	c.encoder = C.open_video(width, height, fps, C.int(kbps))
	c.opusEnc = C.opus_encoder_create(rate, 1, C.OPUS_APPLICATION_AUDIO, nil)
	if c.encoder == nil || c.opusEnc == nil || C.opus_rate(c.opusEnc, opusRate) != 0 {
		return errors.New("cannot open H.264 and Opus encoders")
	}
	return nil
}

func (c *codecs) openDecoders() error {
	c.decoder = C.open_decoder(width * height)
	c.opusDec = C.opus_decoder_create(rate, 1, nil)
	if c.decoder == nil || c.opusDec == nil {
		return errors.New("cannot open H.264 and Opus decoders")
	}
	return nil
}

func (c *codecs) close() {
	if c.encoder != nil {
		C.x264_encoder_close(c.encoder)
	}
	if c.decoder != nil {
		C.close_decoder(c.decoder)
	}
	if c.opusEnc != nil {
		C.opus_encoder_destroy(c.opusEnc)
	}
	if c.opusDec != nil {
		C.opus_decoder_destroy(c.opusDec)
	}
}

func opusVersion() string { return C.GoString(C.opus_get_version_string()) }

func (c *codecs) encoderName() string {
	return fmt.Sprintf("x264 build %d (%d kbps), %s", C.X264_BUILD, c.currentKbps(), opusVersion())
}

func (c *codecs) decoderName() string {
	return fmt.Sprintf("libavcodec %d %s, %s", C.avcodec_version(), C.GoString(c.decoder.codec.name), opusVersion())
}

func ptr(b []byte) *C.uint8_t { return (*C.uint8_t)(unsafe.Pointer(unsafe.SliceData(b))) }

func (c *codecs) encodeVideo(raw []byte, index, kbps int) ([]byte, error) {
	var out *C.uint8_t
	var idr C.int
	if c.keyframe.Swap(false) {
		idr = 1
	}
	n := C.encode_video(c.encoder, ptr(raw), C.int(index), C.int(kbps), idr, &out)
	if n <= 0 {
		return nil, fmt.Errorf("x264 failed at frame %d, %d kbps", index, kbps)
	}
	return C.GoBytes(unsafe.Pointer(out), n), nil
}

func (c *codecs) decodeVideo(data, frame []byte) (bool, error) {
	if len(data) == 0 {
		return false, nil
	}
	n := C.decode_video(c.decoder, ptr(data), C.int(len(data)), ptr(frame), width, height)
	if n < 0 {
		return false, fmt.Errorf("avcodec decode failed: %d", n)
	}
	return n != 0, nil
}

func (c *codecs) encodeAudio(raw []byte, _ int) ([]byte, error) {
	// RFC 6716 section 3.2.1 limits a single Opus frame to 1275 bytes.
	out := make([]byte, 1276)
	n := C.opus_encode(c.opusEnc, (*C.opus_int16)(unsafe.Pointer(ptr(raw))), samples, ptr(out), C.int(len(out)))
	if n <= 0 {
		return nil, fmt.Errorf("opus encode failed: %d", n)
	}
	return out[:n], nil
}

func (c *codecs) decodeAudio(data, pcm []byte) error {
	n := C.opus_decode(c.opusDec, ptr(data), C.int(len(data)), (*C.opus_int16)(unsafe.Pointer(ptr(pcm))), samples, 0)
	if n != samples {
		return fmt.Errorf("unexpected opus decode result: %d", n)
	}
	return nil
}

func (c *codecs) currentKbps() int { return int(C.current_kbps(c.encoder)) }
