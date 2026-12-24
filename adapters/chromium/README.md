# Chromium track I/O

Use the same module for a P2P peer or an SFU publisher and subscriber.
Serve `media.mjs`, `worker.mjs` and `audio.mjs` together on the loopback
control origin. The workers resolve the following endpoints relative to
`worker.mjs`.

| Request | Payload |
| --- | --- |
| GET video | Stamped epoch-1 Y4M, 1280×720 at 30 fps |
| GET clock | The host's `CLOCK_MONOTONIC` in milliseconds, as decimal text. Resolved relative to the page |
| GET pcm | Samples from the matching WAV, signed little-endian 16-bit mono at 48 kHz |
| POST frame | Little-endian uint16 width and height, followed by tightly packed I420 in Y, U, V order |
| POST pcm | Captured samples in the same PCM format, ready for a WAV header |

1. Await `source()` before negotiating. Publish its `stream`. The sender
   worker has validated the Y4M header and read frame zero.
2. Await `capture(incomingStream)` once the subscriber has one track of
   each kind. Allow autoplay so Chromium pulls remote audio. Capture reads
   the processor tracks directly. It also plays the video in an element it
   appends to the page, so call it from a visible page with a body. It first
   measures the display for half a second, so await it before media flows.
3. Await `monotonic()` in each browser before playback. It returns the one
   offset from that browser's performance clock to `CLOCK_MONOTONIC`.
4. Once both peers are connected, await `input.play()` on the source handle.
   It resolves with `{ origin, finished }` as frame zero starts. Add the
   sender's offset and publish the sum as `origin.json` immediately, because
   the runner schedules profile steps from it. `finished` settles once the
   whole clip is written. Keep capture active through the playout tail.
5. Await `output.stop(origin_ms, offset)` on the capture handle with the
   number from `origin.json` and the receiver's own offset. Save its `timestamps` as
   [timestamps.json](../../grader/README.md#timestamp-contract). Each video
   entry has the frame's native size and presentation time. Audio uses the
   first post-origin block, the output latency and the 48 kHz sample clock,
   with new anchors for missing processor blocks.
   Report its `presentation` delays in `adapter.json`.

Both tracks carry Chromium's own schedule for reaching a user, because the
processor delivers them earlier.

- **Video** uses `expectedDisplayTime` from `requestVideoFrameCallback`,
  matched by `rtpTimestamp` for WebRTC and by the frame timestamp for any other
  track. Those callbacks coalesce, so a decoded frame without one is kept. It
  takes the last observed delay after its delivery, no later than the next
  observed frame. `estimated_frames` counts these among `decoded_frames`, and
  `presented_frames` is Chromium's own count of frames composited.
- **Scanout.** Chromium picks each frame for the refresh after its compositor
  frame. A real display reports that delay in `expectedDisplayTime`. Headless
  output reports none (`display_feedback_ms` near zero), so capture adds one
  refresh interval as `scanout_ms`. It measures `refresh_ms` before playing,
  because Chromium slows its compositor to the video's frame rate.
- **Audio** adds `AudioContext.outputLatency` on the default device
  (`audio_output_ms`). WebRTC's lip sync already plays audio early by the same
  delay. Chromium rounds it to 8 ms without microphone permission and 1 ms with it.

The runner requires these delays to match its
[reference device](../../runner/README.md#presentation), a 60 Hz display and a 30 ms
speaker, because the native rows get exactly that. Grant microphone permission first, or
8 ms rounding can miss it.

Capture fails if Chromium reports no displayed frame for received video, no
output latency or no refresh interval.

Acknowledge each frame in order. Append each native size returned by
`y4m.append(spool, payload)` to a list. The epoch-1 Y4M reader requires
even dimensions. Round the canvas up to even dimensions and preserve the
native I420 chroma planes with rounded-up half width and height. Pass the seekable binary spool, sizes and output file to
`y4m.finish`. Save its returned histogram as `adapter.json`'s `decoded_sizes`.
The writer uses the largest received geometry for the single Y4M header
and bilinear scaling per I420 plane for smaller frames. Total loss produces
only a 720p header and empty counts. Below the grader’s 192×120 minimum
the writer uses at least 320×180. The runner matches these counts to
the sizes in `timestamps.json`. Clean requires native 1280×720 after the warmup.

Video uploads drain in order behind a two-second queue. Frames replaced within
one refresh are ordered one microsecond apart. Audio gaps use processor
timestamp deltas from the first retained block, independent of later callback
jitter.
