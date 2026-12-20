# Chromium track I/O

Use the same module for a P2P peer or an SFU publisher and subscriber.
Serve `media.mjs`, `worker.mjs` and `audio.mjs` together on the loopback
control origin. The workers resolve the following endpoints relative to
`worker.mjs`.

| Request | Payload |
| --- | --- |
| GET video | Stamped epoch-1 Y4M, 1280×720 at 30 fps |
| GET pcm | Samples from the matching WAV, signed little-endian 16-bit mono at 48 kHz |
| POST frame | Little-endian uint16 width and height, followed by tightly packed I420 in Y, U, V order |
| POST pcm | Captured samples in the same PCM format, ready for a WAV header |

1. Await `source()` before negotiating. Publish its `stream`. The sender
   worker has validated the Y4M header and read frame zero.
2. Await `capture(incomingStream)` once the subscriber has one track of
   each kind. Allow autoplay so Chromium pulls remote audio. Capture reads
   the processor tracks directly, before device buffering.
3. Once both peers are connected, await `input.play()` on the source handle.
   It returns the scheduled origin in milliseconds after writing the clip.
   Both workers use `performance.timeOrigin + performance.now()` on the same
   host. Keep capture active through the playout tail.
4. Await `output.stop(origin)` on the capture handle. Save its result as
   [timestamps.json](../../grader/README.md#timestamp-contract). Video times
   are observed when the processor delivers each frame, before copying or
   uploading. Audio uses the first post-origin block and the 48 kHz sample
   clock, with new anchors for missing processor blocks.

Acknowledge each frame in order. In Python, append the return value of
`y4m.append(spool, payload)` to a list of decoded sizes for the manifest.
Pass that seekable binary spool, the list and the output file to
`y4m.finish`. It writes the largest received geometry because Y4M has a
single header. Native frames pass through unchanged at that size. For
smaller frames it scales each I420 plane separately with bilinear filtering.
Only the manifest can distinguish layer changes within a capture.
