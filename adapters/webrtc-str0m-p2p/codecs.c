// One process per seed. Video codecs run on their own thread and Opus on
// the RTC thread.
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include <x264.h>
#include <opus.h>
#include <libavcodec/avcodec.h>
#include <libavutil/imgutils.h>

static x264_t *encoder;
static AVCodecContext *decoder;
static OpusEncoder *mic;
static OpusDecoder *speaker;

static void bitrate(x264_param_t *p, int kbps) {
    p->rc.i_bitrate = kbps;
    p->rc.i_vbv_max_bitrate = kbps;
    p->rc.i_vbv_buffer_size = kbps;
}

bool start_encoders(int kbps) {
    x264_param_t p;
    if (x264_param_default_preset(&p, "veryfast", "zerolatency")) return false;
    p.i_width = 1280;
    p.i_height = 720;
    p.i_fps_num = 30;
    p.i_fps_den = 1;
    p.i_keyint_max = 30;
    // The default is one slice per thread and a thread count from the host's cores. On 64
    // cores that sent every frame in at least 11 packets, however small.
    p.i_threads = 1;
    p.b_repeat_headers = 1;
    p.b_annexb = 1;
    p.rc.i_rc_method = X264_RC_ABR;
    bitrate(&p, kbps);
    if (x264_param_apply_profile(&p, "baseline")) return false;
    encoder = x264_encoder_open(&p);
    mic = opus_encoder_create(48000, 1, OPUS_APPLICATION_VOIP, NULL);
    return encoder && mic && !opus_encoder_ctl(mic, OPUS_SET_BITRATE(64000));
}

const char *start_decoders(void) {
    decoder = avcodec_alloc_context3(avcodec_find_decoder(AV_CODEC_ID_H264));
    if (!decoder) return NULL;
    decoder->thread_count = 1;
    decoder->flags |= AV_CODEC_FLAG_LOW_DELAY;
    if (avcodec_open2(decoder, NULL, NULL)) return NULL;
    speaker = opus_decoder_create(48000, 1, NULL);
    if (!speaker) return NULL;
    return decoder->codec->name;
}

// x264_encoder_open is versioned by X264_BUILD at link time.
int encoder_build(void) {
    return X264_BUILD;
}

int encode_video(uint8_t *raw, int64_t pts, int kbps, bool force_idr, uint8_t **encoded) {
    x264_param_t p;
    x264_encoder_parameters(encoder, &p);
    if (kbps != p.rc.i_bitrate) {
        bitrate(&p, kbps);
        if (x264_encoder_reconfig(encoder, &p)) return -1;
    }
    x264_picture_t in, out;
    x264_picture_init(&in);
    in.i_pts = pts;
    if (force_idr) in.i_type = X264_TYPE_IDR;
    in.img.i_csp = X264_CSP_I420;
    in.img.i_plane = 3;
    av_image_fill_arrays(in.img.plane, in.img.i_stride, raw, AV_PIX_FMT_YUV420P, 1280, 720, 1);
    x264_nal_t *nal;
    int count;
    int size = x264_encoder_encode(encoder, &nal, &count, &in, &out);
    if (size > 0) *encoded = nal[0].p_payload;
    return size;
}

int decode_video(const uint8_t *data, int len, uint8_t *raw, int capacity, int size[2]) {
    AVPacket *packet = av_packet_alloc();
    AVFrame *frame = av_frame_alloc();
    int result = -1;
    if (!packet || !frame || av_new_packet(packet, len)) goto done;
    memcpy(packet->data, data, len);
    int rc = avcodec_send_packet(decoder, packet);
    if (!rc) rc = avcodec_receive_frame(decoder, frame);
    // A lost parameter set can leave inter frames undecodable until the next IDR.
    if (rc == AVERROR_INVALIDDATA || rc == AVERROR(EAGAIN)) result = 0;
    if (!rc && frame->width == 1280 && frame->height == 720 && frame->format == AV_PIX_FMT_YUV420P) {
        size[0] = frame->width;
        size[1] = frame->height;
        result = av_image_copy_to_buffer(raw, capacity, (const uint8_t *const *)frame->data,
            frame->linesize, frame->format, frame->width, frame->height, 1);
    }
done:
    av_packet_free(&packet);
    av_frame_free(&frame);
    return result;
}

int encode_audio(const int16_t *pcm, uint8_t *data, int len) {
    return opus_encode(mic, pcm, 960, data, len);
}

int decode_audio(const uint8_t *data, int len, int16_t *pcm) {
    return opus_decode(speaker, data, len, pcm, 960, 0);
}

void close_encoders(void) {
    x264_encoder_close(encoder);
    opus_encoder_destroy(mic);
}

void close_decoders(void) {
    avcodec_free_context(&decoder);
    opus_decoder_destroy(speaker);
}
