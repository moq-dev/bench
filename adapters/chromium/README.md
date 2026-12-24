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
| POST pcm | Captured samples, signed little-endian 16-bit mono at the attached track's rate |

1. Await `source()` before negotiating. Publish its `stream`. The sender
   worker has validated the Y4M header and read frame zero.
2. Await `capture()` on the subscriber before media flows. It measures the
   display for half a second. Call it from a visible page with a body and allow
   autoplay, because it plays both tracks. Then call `output.attach(track)` for
   each of the two tracks the moment it exists. Attaching is synchronous, so a
   track that is already playing, as an SFU may announce it, is read at once.
   Whatever it played before that is lost and never timed. WebAudio renders at
   the device's rate, 44.1 kHz for the fake speaker. Name it, as in
   `output.attach(track, context.sampleRate)`, and resample the PCM and the
   `sample` counts to 48 kHz before grading. Any rate not named fails.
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
   entry has the frame's native size and presentation time. Audio starts at the
   origin or its first later sample and has a new entry after each lost block.
   Report its `presentation` delays in `adapter.json`.

Both tracks carry Chromium's own schedule for reaching a user, because the
processor delivers them earlier.

- **Video** uses `expectedDisplayTime` from `requestVideoFrameCallback`,
  matched by `rtpTimestamp` for WebRTC and by the frame timestamp for any other
  track, which the callback rounds to 100 µs. Those callbacks coalesce, so a decoded frame without one is kept. It
  takes the last observed delay after its delivery, no later than the next
  observed frame. `estimated_frames` counts these among `decoded_frames`, and
  `presented_frames` is Chromium's own count of frames composited.
- **Scanout.** Chromium picks each frame for the refresh after its compositor
  frame. A real display reports that delay in `expectedDisplayTime`. Headless
  output reports none (`display_feedback_ms` near zero), so capture adds one
  refresh interval as `scanout_ms`. It measures `refresh_ms` before playing and
  `playing_refresh_ms` once a second during it, because an experiment can halve
  the display's rate while a lone video plays. The runner refuses either one off
  60 Hz.
- **Page-fed video**, as from a player that paints a canvas, has no such schedule:
  `expectedDisplayTime` wanders by whole refreshes. Capture takes the next refresh
  after `presentationTime`, when the page handed the frame over, and adds the same
  scanout. In a screencast of Chromium's own output, that is when a canvas painted at
  the same moment appears. `display_feedback_ms` is then how much later than that
  refresh Chromium composited the frame. A callback that runs just ahead of that refresh
  counts as zero, because the screencast shows its frame no sooner or later.
- **Audio** follows the track's sample clock, [placed](audio.mjs) by when the
  processor typically delivers a block. One block cannot place it, because a
  device that just opened pulls its first ones at once and any read can be late.
  A gap is a lasting step in processor timestamps against that clock. Those
  timestamps jump back when the worker takes over a stream that already queued
  blocks, so each side of a jump is timed by its own reads. Capture then adds
  `AudioContext.outputLatency` on the default device (`audio_output_ms`).
  WebRTC's lip sync already plays audio early by the same delay. Chromium rounds
  it to 8 ms without microphone permission and 1 ms with it.

Launch Chromium with the shared [`SWITCHES`](browser.py), or through Playwright,
which passes `--disable-field-trial-config` itself. Either way turns off the
[field trial testing config](https://chromium.googlesource.com/chromium/src/+/main/testing/variations/README.md),
hundreds of experiments that developer builds enable and Chrome does not. Its
documentation tells other builds to do so. The sender streams its clip uncached,
because writing it to Chromium's disk cache delayed live media.

The runner requires these delays to match its
[reference device](../../runner/README.md#presentation), a 60 Hz display and a 30 ms
speaker, because the native rows get exactly that. Grant microphone permission first, or
8 ms rounding can miss it.

Capture fails if Chromium reports no displayed frame for received video, no
output latency or no refresh interval.

Acknowledge each frame in order. Append each native size returned by
`y4m.append(output, payload)` to a list, where `output` is the output video opened with
`w+b`, so that each 720p frame is written once. The epoch-1 Y4M reader requires
even dimensions. Round the canvas up to even dimensions and preserve the
native I420 chroma planes with rounded-up half width and height. Pass the output file and sizes to
`y4m.finish`. Save its returned histogram as `adapter.json`'s `decoded_sizes`.
The writer uses the largest received geometry for the single Y4M header
and bilinear scaling per I420 plane for smaller frames. A ladder whose lower rungs can last
the whole capture passes its top size as well, or the grader would scale them instead. Total loss produces
only a 720p header and empty counts. Below the grader’s 192×120 minimum
the writer uses at least 320×180. The runner matches these counts to
the sizes in `timestamps.json`. Clean requires native 1280×720 after the warmup.

Video uploads drain in order behind a two-second queue. Frames replaced within
one refresh are ordered one microsecond apart.
