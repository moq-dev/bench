# Chromium

Everything the browser rows share. Each adapter adds only its page and its topology.

| File | Purpose |
| --- | --- |
| [`driver.mjs`](driver.mjs) | Launch the pinned Chromium through Playwright, serve the page, join its clock and files to the host |
| [`browser.py`](browser.py) | Run an A/V row's driver under the [runner's contract](../../runner/README.md#adapter-contract), and save its capture |
| [`webrtc-stats.mjs`](webrtc-stats.mjs) | Read `getStats()` and SDP the same way for every WebRTC row |
| [`room.py`](room.py) | The live [echo room](#echo-room) for Voice |
| [`livekit.mjs`](livekit.mjs) | Launch the pinned LiveKit server and mint its benchmark JWTs |
| [`voice-track.mjs`](voice-track.mjs) | Pace and capture Voice audio in a worker |
| `media.mjs`, `worker.mjs`, `audio.mjs`, `tap.mjs`, `speaker.mjs`, `y4m.py` | [Track I/O](#track-io) |

## Driver

- `open()` starts one browser per role with the same flags for every row. The page gets no
  sound card, D-Bus or display of the host, and no experiments that Chrome doesn't ship.
- Device permission is granted up front. ICE then gathers real host candidates instead of
  mDNS names, and Chromium reports the speaker's delay to 1 ms.
- With an `endpoint`, the first WebSocket, or a WebTransport dial to any other host, fails the run.
- Roles meet through whole JSON files in the control directory: `publish()` writes one, and
  `published()` waits for it.
- `drive()` runs an A/V page: the config on stdin, the captured frames on stdout.
- `driveVoice()` runs either browser Voice page with shared event, capture and room handling.

`encodedBytes()` counts RTP payload once, without resends, and a missing counter fails the run.
Chromium names codec implementations only while the page holds a device, and checks when the
report is read. Open a microphone after the capture, and close it once `media()` returns.

## Echo room

Chromium's canceller processes capture devices, never synthetic tracks. `openRoom()` therefore
starts a private PulseAudio server whose speaker and microphone are pipes paced by `room.py`:

```text
Chromium speaker -> tap (downlink.wav) -> room response + acoustic delay (80 ms in voice epoch 2) -> + caller speech -> Chromium microphone
```

One clock drives both ends, so the acoustic delay is exact to the sample. The echo level follows
the profile's ENR, using the grader's own calibration. While the caller speaks, the run fails if
the speaker runs dry or the browser stops reading the microphone.

## Track I/O

Use the same module for a P2P peer or an SFU publisher and subscriber.
The workers resolve their endpoints relative to `worker.mjs`. The MoQ page posts its PCM relative to the page.

| Request | Payload |
| --- | --- |
| GET video | Stamped epoch-1 Y4M, 1280×720 at 30 fps |
| GET clock | The host's `CLOCK_MONOTONIC` in milliseconds, as decimal text. Resolved relative to the page |
| GET pcm | Samples from the matching WAV, signed little-endian 16-bit mono at 48 kHz |
| POST frame | Little-endian uint16 width and height, followed by tightly packed I420 in Y, U, V order |
| POST pcm | Captured samples, signed little-endian 16-bit mono at the attached track's rate, or the player's context rate for MoQ. The MoQ page sends this request. |

1. Await `source()` before negotiating. Publish its `stream`. The sender
   worker has validated the Y4M header and read frame zero.
2. Prepare the subscriber before media flows. Both capture modes measure
   the display for half a second and require a visible page with autoplay.
   - WebRTC calls `await capture()`, then `output.attach(track)` immediately
     for each track. Attaching is synchronous. An SFU track may already be
     playing when announced, and anything it played earlier is lost.
   - MoQ calls `await captureCanvas()`, forwards each player paint to
     `output.paint(frame)` and calls `await output.listen(root)` on the player's
     speaker node. Keep the context's sample rate for the PCM and its sample
     counts. The Python writer converts both to 48 kHz before grading.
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

The timing source depends on what Chromium plays.

- **WebRTC video** uses `expectedDisplayTime` from `requestVideoFrameCallback`,
  matched by `rtpTimestamp`, which the callback rounds to 100 µs. Those callbacks coalesce, so a decoded frame without one is kept. It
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
- **MoQ video** copies the native decoded picture at the canvas paint and
  timestamps the next `requestAnimationFrame` plus one measured scanout.
  Canvas has no video compositor feedback (`display_feedback_ms: null`).
  A delayed refresh stays delayed. Pictures replaced within a refresh share
  its time in paint order, and count as estimates. The capture measures
  cadence during playback using pairs of animation callbacks.
- **MoQ audio** taps the speaker with an outputless AudioWorklet. The
  [speaker clock](speaker.mjs) shared with Voice maps context time through
  `getOutputTimestamp()`, which includes `audio_output_ms`. Two distinct
  readings must confirm a jump larger than one 20 ms Opus frame. A jump
  that recedes means the audio thread fell behind the speaker, so the runner
  rejects any nonzero `speaker_withdrawn_ms`.
- **WebRTC audio** follows the track's sample clock, [placed](audio.mjs) by when the
  processor typically delivers a block. One block cannot place it, because a
  device that just opened pulls its first ones at once and any read can be late.
  A gap is a lasting step in processor timestamps against that clock. Those
  timestamps jump back when the worker takes over a stream that already queued
  blocks, so each side of a jump is timed by its own reads. Capture then adds
  `AudioContext.outputLatency` on the default device (`audio_output_ms`).
  WebRTC's lip sync already plays audio early by the same delay. Chromium rounds
  it to 8 ms without microphone permission and 1 ms with it.

The driver turns off the
[field trial testing config](https://chromium.googlesource.com/chromium/src/+/main/testing/variations/README.md),
hundreds of experiments that developer builds enable and Chrome does not. Its
documentation tells other builds to do so. The sender streams its clip uncached,
because writing it to Chromium's disk cache delayed live media.

The runner requires these delays to match its
[reference device](../../runner/README.md#presentation), a 60 Hz display and a 30 ms
speaker, because the native rows get exactly that.

Capture fails if Chromium reports no displayed frame for received video, no
output latency or no refresh interval.

Acknowledge each frame in order. Append each native size returned by
`y4m.append(output, payload)` to a list, where `output` is the output video opened with
`w+b`, so that each 720p frame is written once. Chroma planes of an odd size round up.
Pass the output file and sizes to `y4m.finish`, and save its returned histogram as
`adapter.json`'s `decoded_sizes`. It enlarges every smaller frame to 1280×720 as the
[grader](../../grader/README.md#picture-size) requires, whatever else the capture holds. Total loss
produces only a header and empty counts. The runner matches these counts to
the sizes in `timestamps.json`. Clean requires native 1280×720 after the warmup.

Video uploads drain in order behind a two-second queue. Frames replaced within
one refresh are ordered one microsecond apart.
