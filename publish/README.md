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
nix develop --command python3 -m publish report <data-dir> <out-dir>  # render newest results locally
```

Name a bundle's folder after its run ID: the UTC start and the commit it measured. `preview` combines partial runs for
a local look (accepting repeatable `--seed` and `--gap <cell>=<missing|void|failed>:<reason>`) and fills the rest of the
matrix with gaps. Its output, like `synthetic`'s, can never be uploaded, and the public site build refuses it.

## Static reports

Run `report` on data from `pull`, `synthetic` or `preview`. It reads retained Voice epochs with the columns of their own
schema, and refuses an epoch or schema version that it doesn't know. A staged Voice epoch also needs `--epoch <n>`, and is never
shown as published. Each nonempty suite writes
`latest/` or `voice-latest/` in the output directory. Use a fresh directory for each export.
The SVGs adapt to light and dark backgrounds. Dynamic timelines require adjacent seed evidence,
which `pull` leaves in R2. The timeline uses each stack’s middle seed by p95 video delay,
ordering unavailable delays last. Each stack has its own delay strip directly above its resolution
and freeze lane. All strips use one time axis and one latency scale, with no stack-specific colors
or dash patterns. Scatter plots use a real seed closest to the two coordinate medians by
range-normalized absolute distance, with ties broken by seed number.

`summary.json` contains Clean medians and ranges in raw `run.json` units, component pins,
comparability notes and chart URLs. Voice codec bitrate is the negotiated rate.
`results.md` covers every cell and links to each seed. URLs point to the immutable production
layout and only resolve for published runs. The Worker resolves report aliases through the
suite pointer so a single conditional write switches all charts and tables together.

## Comparing runs

```bash
nix develop --command python3 -m publish diff old/run.json new/run.json --out-json diff.json --out-md diff.md
```

With no output flags, `diff` prints JSON. Both runs must share a suite, epoch and schema version. The report lists
component changes by adapter and compares shared metrics on cells measured in both runs. Closed seed ranges that
touch or overlap are omitted. Cells present in both runs are compared even when one is unavailable, and metrics
present on only one side are treated as null. A transition to or from a null summary is a change in measurement
availability.

Only objective completeness metrics can register a regression or improvement. Other changes show direction and
the ranges of their catalog companions, even when those ranges overlap. A version change and a shift in the
same run do not establish cause.

After upload, the workflow compares the run to its immediate predecessor in the suite's history. The first
run of a new epoch or schema starts a fresh baseline. Both reports travel in the `data` artifact, and Markdown
appears in the job summary when it fits [GitHub's step limit](https://docs.github.com/actions/reference/workflows-and-actions/workflow-commands#step-isolation-and-limits).

## Layout

```text
latest.json                                  every published run of video calls, newest first
voice-latest.json                            the same for Voice
runs/<epoch>/<run-id>/run.json               what the site and agents read
runs/<epoch>/<run-id>/charts/*.svg           trade-offs and dynamic timelines
runs/<epoch>/<run-id>/results.md             paired tables and seed recordings
runs/<epoch>/<run-id>/summary.json           compact metrics and chart index
runs/<epoch>/<run-id>/index.json             the runner's own index, unchanged
runs/<epoch>/<run-id>/files.json             SHA-256 and size of every file
runs/<epoch>/<run-id>/<cell>/<seed>/<file>   evidence
runs/voice-epoch-<epoch>/<run-id>/...        the same for Voice
```

The site's Method & data pages document the fields. `catalog.json` for video calls and `profiles/voice/schema.toml`
for Voice hold the labels, units and pairing rules that `run.json` carries. A Voice `run.json` also carries its `tables`
and report `columns`, which the ones published before it did take from `schema.toml`. `run.json` also carries `contention_reruns`, a
bounded log of host-contention captures that were voided before their reruns.
`voice.json` describes the Voice tests and rows, and lists what is not equal between the Voice rows, which the site prints
beside the numbers it touches. Reread it whenever an adapter changes.

- Every write is conditional (`If-None-Match: *`), and the bucket locks `runs/`, so nothing published is ever replaced.
  Repeating an interrupted upload skips identical files and stops on a different one.
- A pointer is replaced only if nobody changed it since it was read (`If-Match`), and only by a newer run.
- The commit in `run.json` comes from the run ID, and the host is what `check` printed on the machine that measured.

### Resources

Each seed carries `resources.<role>.cpu_per_s` and `resources.<role>.peak_rss_mb`.
A/V measures sender and receiver after warmup through the end of the scored clip.
Voice uses `active_ms` in `presentation.json`, from the first turn's origin to the
last sample presented in either direction. This includes any silence an adapter
records while draining the call. Longer quiet tails can lower average CPU.
The server is the separate
relay or SFU worker. Its values are null on direct calls.

Before computing those metrics, `check` and `upload` replay the runner's contention
checks over every sample in `host.jsonl`, including warmup and shutdown. Diagnostic
`--resume` also rechecks the log before reusing a seed, even when its hashes match.

The publisher joins the capture PIDs to `ns_pid` in `host.jsonl`. Each sampled process
belongs to its nearest role ancestor, including itself. CPU is the sum of process CPU
seconds since the first sample divided by elapsed seconds through the last sample,
so one busy core reads as 1. Peak RSS is the largest simultaneous sum of resident
bytes divided by 1,000,000. Shared pages can count once per process. Sampling once a
second misses peaks and processes between samples and work after a child's last reading.
Only snapshots with every role root count, and the window must contain at least two.
The first and last complete snapshots can span less than the full media window.
Endpoint figures include adapter drivers, media capture and any simulated room, which vary by row.

### Bitrate

Picture scores come with two wire rates in the media direction. `run.py` recomputes both from the kernel
counters in `impairment.report.json` over the scored seconds. Offered bitrate (`link.offered_bitrate_bps`)
includes every packet entering the queue, including drops. Delivered bitrate (`link.bitrate_bps`) measures
transmissions adjusted for the change in queue backlog. Both include audio, video, headers, retransmissions,
probing and every size sent. The runner documents [how it samples the counters](../runner/README.md#impairment).

`encoded_bytes` can't be that number. Each stack fills it from its own counters, always for the whole call and with Opus,
but they count different things:

| Row | Sending | Receiving |
| --- | --- | --- |
| MoQ direct | What the encoder made, sent or not | The same |
| MoQ relay | What the encoder made in every size, sent or not | What the viewer acknowledged, with the catalog and framing |
| Chrome P2P | RTP payload without resends | The same |
| mediasoup | RTP payload of every size, without resends | RTP payload the SFU sent the viewer, without resends |
| LiveKit | RTP payload of every size, without resends | Whole RTP packets with headers, padding and resends, up to the SFU's last report |

The cell pages show it as the stack's own count, and never rank by it.

## The workflow

[`bench.yml`](../.github/workflows/bench.yml) does all of it when dispatched with `run` and a suite. Each week it
also runs A/V on Friday and Voice on Saturday, both due at 08:00 UTC. GitHub often starts a schedule hours late, so
check that both have finished before a [cutover](#promoting-a-release). With `publish` it
starts from a run that is [already measured](#when-publishing-fails). With `rehearse` it measures, checks and seals a full
run, and nothing can publish it, `publish` included. With `deploy` it only rebuilds the site from the runs
already published, or says that there are none yet. Runs of both suites wait for each other,
because they share a machine and a site. Measuring runs third-party packages, so its machine is treated as hostile and
shares nothing with the ones that hold a token:

| Job | Machine | Runs | Secrets it can read |
| --- | --- | --- | --- |
| `measure` | Ours, the same for every run, wiped after each job | Every contender, with its npm, Go and Cargo dependencies | None |
| `upload` | GitHub's, new for each job | This publisher | The R2 token and the key that opens a sealed run |
| `build` | GitHub's, new for each job | The site's npm packages, over `pull`'s data and the [recordings that the pages draw](../site/README.md#design-invariants), which it fetches from the public site | None |
| `deploy` | GitHub's, new for each job | `wrangler` | The Cloudflare token |

- `run` and the schedule measure and upload the commit at [`release/bench`](#promoting-a-release), never `main` itself.
  `rehearse` measures `main`, `publish` and `deploy` run the publisher from `main`, and `build` and `deploy` always
  take the newest site from `main`. `upload` checks out the very commit that `measure` names. Both first refuse a
  commit that `main` doesn't contain, and `upload` does so before any of it runs beside a secret.
- GitHub reads `bench.yml` from `main` while the checkout may be older, so whatever depends on the checkout is a stage of
  [`ci/measure`](ci/measure) or [`ci/upload`](ci/upload).
- `measure` seals the run with a public key, because anyone can download the artifacts of a public repository, and a run
  that fails the checks in `upload` must never be seen. `upload` checks the whole archive before extracting it into
  a fresh directory. Only directories and regular files at unique relative paths are allowed. The publisher also
  rejects symbolic links, hardlinks and special files on disk before checking every seed again.
- Each job fetches what the one before it uploaded by artifact ID, which a later artifact can't take over. A re-run of a measuring dispatch whose `measure` job was skipped instead fetches that run's sealed `run` artifact by the current workflow run ID. `publish` takes an immutable sealed artifact ID, so a later rerun cannot replace the selected capture. `deploy` re-runs keep their normal site-artifact downloads.
- None of this can make a compromised contender's numbers true.

### Rehearsing a selected Voice epoch

Before changing the active Voice epoch, dispatch a rehearsal on `main` with the candidate number. Epoch 4 is now active, so the normal post-merge rehearsal omits `epoch=4`.

```bash
gh workflow run bench.yml -R moq-dev/bench -f action=rehearse -f suite=voice -f epoch=4
```

The runner and `publish check` both use the selected epoch. A/V and actions other than `rehearse` ignore
this input. The run is titled `rehearse voice epoch 4`. Only a rehearsal with the epoch input blank
checks the default for release promotion. After cutover, repeat the default rehearsals below.

## Promoting a release

Both suites publish from one branch, `release/bench`, which only ever fast-forwards along `main`. What lands on `main`
is therefore never measured into the locked `runs/` before it is promoted. Promote a commit once all of these hold for
that exact commit of `main`:

- `just ci` is green.
- A default `rehearse` is green for **every suite whose cron is enabled**, and for the suite being launched or cut over.
  One suite's rehearsal is never enough while the other suite publishes too, because the branch moves both.

`rehearse` measures the tip of `main` at dispatch. Check that both successful rehearsals show the same `headSha`,
then promote from a clean checkout of that commit, where the pre-push hook runs `just ci` once more:

```bash
gh workflow run bench.yml -R moq-dev/bench -f action=rehearse -f suite=av
gh workflow run bench.yml -R moq-dev/bench -f action=rehearse -f suite=voice
gh run list -R moq-dev/bench --workflow bench.yml --status success --json displayTitle,headSha \
  --jq '.[] | select(.displayTitle == "rehearse av" or .displayTitle == "rehearse voice")'
git push origin <verified-main-sha>:refs/heads/release/bench
```

Never force the push. If GitHub refuses it, `release/bench` has left `main`, and the workflow refuses it too.

**Some changes on `main` are a cutover.** These are any change to the `moq` pin in `flake.lock`, an active epoch, an active
`SCHEMA_VERSION` or an active matrix, to a stage or input of `ci/measure` or `ci/upload`, or to the files that `pull`
hands to the site. Publish or close out any [kept run](#when-publishing-fails) before landing one, since `main` can't
publish it afterwards. Then rehearse both suites and promote **before the next scheduled run** (Friday for A/V or
Saturday for Voice, both at 08:00 UTC). Otherwise that run seals results that `main` can't publish.

Any other change can wait on `main`. A retained epoch that leaves all of those alone needs no compatibility branch in an
adapter just to keep the cron safe, once `release/bench` is at a clean commit.

## One-time setup

The workflow needs these, and all of them exist. All names are exact.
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
   Before removing it, retain `bundle.key` in an approved secret manager. GitHub
   cannot show the old secret again, so if no copy of a previous identity exists,
   rotate only after every artifact using it has been published or has expired.
   When rotating this key, retain every previous identity in `BUNDLE_KEY` until
   the artifacts encrypted with it have expired or been published. Recovery
   artifacts are retained for 30 days and cannot be opened by a replacement
   identity alone.
7. The runner that measures, in the `moq-dev` organization's group `public-bench`, limited to `bench.yml` on `main`. It
   is a VM with cores that nothing else on its host may use. A full run may
   rerun at most two captures voided by `ContendedHost`, and publishes the log
   with its evidence ([issue 94](https://github.com/moq-dev/bench/issues/94)).
   Only `measure` in `bench.yml` names its labels.
8. The branch `release/bench`. First protect it from force pushes and deletion:

   ```bash
   gh api repos/moq-dev/bench/rulesets --input - <<'JSON'
   {
     "name": "Release",
     "target": "branch",
     "enforcement": "active",
     "conditions": { "ref_name": { "include": ["refs/heads/release/bench"], "exclude": [] } },
     "rules": [{ "type": "non_fast_forward" }, { "type": "deletion" }]
   }
   JSON
   ```

   Then [promote](#promoting-a-release) a first commit that has `publish/ci/`, which creates it. Without the branch, `run`
   and the schedule fail at their checkout, before measuring anything.

## When publishing fails

`measure` seals and uploads a finished run even if its check fails, because its machine is wiped after the job. The one
exception is a checkout that changed while it measured, since such a run isn't its commit's. The run stays sealed on GitHub
for 30 days, and nothing has to be measured again:

- **An upload was interrupted:** re-run the `upload` job. It uses the commit that was measured. Re-running every job
  uses `release/bench` instead, so don't promote until the run is published.
- **The publisher has a bug:** land the fix on `main`, then dispatch `publish` with the suite and the ID of the sealed artifact
  from the measuring workflow:

  ```bash
  gh workflow run bench.yml -R moq-dev/bench -f action=publish -f suite=av -f measured=<sealed artifact ID>
  ```

Nobody picks between finished runs. Publish a kept run before its suite is measured again, which the
schedule does within a week. If it can't be published, first
record its workflow run ID and the reason in an issue, never its scores. Re-running a workflow run never measures again, so a
new measurement takes a new dispatch.

The fix can't change what counts as a passing run. A run measured under another `SCHEMA_VERSION`, matrix or `moq` pin is
refused, so publish before `main` changes any of them, which is a [cutover](#promoting-a-release). If part of the run was uploaded, its description can't change either,
because R2 keeps what it has.
