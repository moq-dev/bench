# Publishing runs

A run reaches [bench.moq.dev](https://bench.moq.dev) whole or not at all. `python3 -m publish` re-checks every seed of
every cell with the runner's own verdicts, uploads the evidence, and only then points `latest.json` at it.

Video calls and Voice AI calls are separate suites. Each has its own matrix, folder and pointer, so neither can hold up or
change the other's results. `check`, `upload` and `preview` take `--suite voice` for Voice, and `pull` and `synthetic`
handle both.

```bash
nix develop --command python3 -m publish check <bundle> > host.json   # verify where it was measured, describe that host
nix develop --command python3 -m publish upload <bundle> host.json    # verify, upload, then update latest.json
nix develop --command python3 -m publish pull <out>                   # fetch what the site builds from
nix develop --command python3 -m publish preview <out> <bundle>... --run-id 2027-01-05T0312Z-adc5a46
nix develop --command python3 -m publish synthetic <out>              # made-up runs for tests and hosted previews
```

Name a bundle's folder after its run ID: the UTC start and the commit it measured. `preview` combines partial runs for
a local look and fills the rest of the matrix with gaps (`--gap <cell>=void:<reason>` explains one). Its output, like
`synthetic`'s, can never be uploaded, and the public site build refuses it.

## Layout

```text
latest.json                                  every published run of video calls, newest first
voice-latest.json                            the same for Voice
runs/<epoch>/<run-id>/run.json               what the site and agents read
runs/<epoch>/<run-id>/index.json             the runner's own index, unchanged
runs/<epoch>/<run-id>/files.json             SHA-256 and size of every file
runs/<epoch>/<run-id>/<cell>/<seed>/<file>   evidence
runs/voice-epoch-<epoch>/<run-id>/...        the same for Voice
```

The site's Method & data pages document the fields. `catalog.json` and `voice.json` hold the labels, units and pairing
rules that `run.json` carries. `voice.json` also lists what is not equal between the Voice rows, which the site prints
beside the numbers it touches. Reread it whenever an adapter changes.

- Every write is conditional (`If-None-Match: *`), and the bucket locks `runs/`, so nothing published is ever replaced.
  Repeating an interrupted upload skips identical files and stops on a different one.
- A pointer is replaced only if nobody changed it since it was read (`If-Match`), and only by a newer run.
- `run.json` adds what `index.json` lacks: the run ID, start, commit and host. The commit comes from the run ID, and the
  host is what `check` printed on the machine that measured.

### Bitrate

A picture score never appears without `link.bitrate_bps`, which `run.py` works out again from the raw counters in
`impairment.report.json`: all that entered the impaired link during the scored seconds, the same ones VMAF covers. The
kernel counts it, so it means the same for every stack: video, sound, headers, resends, probing and every size sent.
Packets the link dropped are not in it. The runner's README says [how the ends are cut](../runner/README.md#impairment).

`encoded_bytes` can't be that number. Each stack fills it from its own counters, always for the whole call and with Opus,
but they count different things:

| Row | Sending | Receiving |
| --- | --- | --- |
| Pion, str0m, MoQ direct | What the encoder made, sent or not | The same |
| MoQ relay | What the encoder made in every size, sent or not | What the viewer acknowledged, with the catalog and framing |
| Chrome P2P | RTP payload without resends | The same |
| mediasoup | RTP payload of every size, without resends | RTP payload the SFU sent the viewer, without resends |
| LiveKit | RTP payload of every size, with resends | Whole RTP packets with headers, padding and resends, up to the SFU's last report |

The cell pages show it as the stack's own count, and never rank by it.

## The workflow

[`bench.yml`](../.github/workflows/bench.yml) does all of it when dispatched with `run` and a suite. With `publish` it
starts from a run that is [already measured](#when-publishing-fails). With `rehearse` it measures, checks and seals a full
run, and nothing can publish it, `publish` included. With `deploy` it only rebuilds the site from the runs
already published, or says that there are none yet. Runs of both suites wait for each other,
because they share a machine and a site. Measuring runs third-party packages, so its machine is treated as hostile and
shares nothing with the ones that hold a token:

| Job | Machine | Runs | Secrets it can read |
| --- | --- | --- | --- |
| `measure` | Ours, the same for every run, wiped after each job | Every contender, with its npm, Go and Cargo dependencies | None |
| `upload` | GitHub's, new for each job | This publisher | The R2 token and the key that opens a sealed run |
| `build` | GitHub's, new for each job | The site's npm packages | None |
| `deploy` | GitHub's, new for each job | `wrangler` | The Cloudflare token |

- `measure` seals the run with a public key, because anyone can download the artifacts of a public repository, and a run
  that fails the checks in `upload` must never be seen. `upload` opens it and checks every seed again.
- Each job fetches what the one before it uploaded by artifact ID, which a later artifact can't take over.
- None of this can make a compromised contender's numbers true.

## One-time setup

The workflow needs these, and all but the runner in step 7 have existed since 2026-12-24. All names are exact.
Cloudflare items go in the account that owns `moq.dev`.

1. R2 bucket `bench-moq-dev`, with public access off, since the Worker serves it. Lock the prefix `runs/` indefinitely
   (bucket Settings, Bucket lock rules), so not even a token that can write may change a published run.
2. Worker `bench-moq-dev`, with the custom domain `bench.moq.dev`. An empty placeholder is enough. Adding the domain
   creates the DNS record, and deploys leave it alone.
3. R2 API token: Object Read & Write, on `bench-moq-dev` only.
4. API token: Workers Scripts Edit and Account Settings Read on the account, and nothing on any zone.
5. GitHub environment `publish` on `moq-dev/bench`, with deployment branches limited to `main`, and these secrets:
   `R2_ACCESS_KEY_ID` and `R2_SECRET_ACCESS_KEY` from step 3, and `CLOUDFLARE_API_TOKEN` from step 4.
6. The key pair that seals a run:

   ```bash
   nix shell nixpkgs#age --command age-keygen -o bundle.key
   gh secret set BUNDLE_KEY -R moq-dev/bench --env publish < bundle.key
   gh variable set BUNDLE_RECIPIENT -R moq-dev/bench --body "$(nix shell nixpkgs#age --command age-keygen -y bundle.key)"
   rm bundle.key
   ```
7. The runner that measures, in the `moq-dev` organization's group `public-bench`, limited to `bench.yml` on `main`. It
   is a VM with cores that nothing else on its host may use, since one disturbed capture ends a run and nothing is
   recorded again ([issue 94](https://github.com/moq-dev/bench/issues/94)). Only `measure` in `bench.yml` names its labels.

## When publishing fails

`measure` seals and uploads a finished run even if its check fails, because its machine is wiped after the job. The one
exception is a checkout that changed while it measured, since such a run isn't its commit's. The run stays sealed on GitHub
for 30 days, and nothing has to be measured again:

- **An upload was interrupted:** re-run the `upload` job.
- **The publisher has a bug:** land the fix on `main`, then dispatch `publish` with the suite and the ID of the workflow run
  that measured:

  ```bash
  gh workflow run bench.yml -R moq-dev/bench -f action=publish -f suite=av -f measured=<workflow run ID>
  ```

Nobody picks between finished runs. Publish a kept run before its suite is measured again. If it can't be published, first
record its workflow run ID and the reason in an issue, never its scores. Re-running a workflow run never measures again, so a
new measurement takes a new dispatch.

The fix can't change what counts as a passing run. A run measured under another `SCHEMA_VERSION`, matrix or `moq` pin is
refused, so publish before `main` changes any of them. If part of the run was uploaded, its description can't change either,
because R2 keeps what it has.
