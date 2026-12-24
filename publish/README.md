# Publishing runs

A run reaches [bench.moq.dev](https://bench.moq.dev) whole or not at all. `python3 -m publish` re-checks every seed of
every cell with the runner's own verdicts, uploads the evidence, and only then points `latest.json` at it.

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
latest.json                                  every published run, newest first
runs/<epoch>/<run-id>/run.json               what the site and agents read
runs/<epoch>/<run-id>/index.json             the runner's own index, unchanged
runs/<epoch>/<run-id>/files.json             SHA-256 and size of every file
runs/<epoch>/<run-id>/<cell>/<seed>/<file>   evidence
```

The site's [Method & data](../site/src/pages/data.astro) page documents the fields. `catalog.json` holds the labels, units
and pairing rules that `run.json` carries.

- Every write is conditional (`If-None-Match: *`), and the bucket locks `runs/`, so nothing published is ever replaced.
  Repeating an interrupted upload skips identical files and stops on a different one.
- `latest.json` is replaced only if nobody changed it since it was read (`If-Match`), and only by a newer run.
- `run.json` adds what `index.json` lacks: the run ID, start, commit and host. The commit comes from the run ID, and the
  host is what `check` printed on the machine that measured.

## The workflow

[`bench.yml`](../.github/workflows/bench.yml) does all of it when dispatched with `run`. With `deploy` it only rebuilds the
site from the runs already published. Measuring runs third-party packages, so its machine is treated as hostile:

| Job | Runs | Secrets it can read |
| --- | --- | --- |
| `measure` | Every contender, with its npm, Go and Cargo dependencies | None |
| `upload` | This publisher, on a wiped runner | The R2 token and the key that opens a sealed run |
| `build` | The site's npm packages, on a wiped runner | None |
| `deploy` | `wrangler`, on a wiped runner | The Cloudflare token |

- A wiped runner takes one job, then its home, work and Nix store are deleted. It shares none of them, and no cache, with
  `measure`.
- `measure` seals the run with a public key, because anyone can download the artifacts of a public repository. `upload`
  opens it only if its SHA-256 is the one `measure` published as a job output, then checks every seed again.
- This keeps a compromised contender away from the tokens, unless it can break out of its container through the kernel,
  which the wiped runners share while they are on the host that measures. It can't make a compromised contender's numbers
  true.

## One-time setup

The workflow needs these. All names are exact. Cloudflare items go in the account that owns `moq.dev`.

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
7. Runners in the `moq-dev` organization, both limited to `bench.yml` on `main`:
   - `public-async`, on the machine that measures. To measure elsewhere, change the label of `measure`.
   - `deploy`, which takes one job, then deletes its home, work and Nix store. It shares none of them, and no cache, with
     `measure`, and holds no credential for a private Nix cache. A container on the host that measures is enough, but
     shares its kernel. Measuring on its own machine removes that.

## By hand

`upload` and `pull` read the R2 token from `R2_ACCESS_KEY_ID` and `R2_SECRET_ACCESS_KEY`, and `wrangler` reads
`CLOUDFLARE_API_TOKEN`. The machine that measured keeps its runs in `~/bench-runs` for a month:

```bash
mkdir -p .tmp
nix develop --command python3 -m publish check ~/bench-runs/<run-id> > .tmp/host.json
nix develop --command python3 -m publish upload ~/bench-runs/<run-id> .tmp/host.json
nix develop --command python3 -m publish pull .tmp/live
nix develop --command bun install --cwd site --frozen-lockfile
cd site
BENCH_PUBLIC=1 BENCH_DATA=../.tmp/live nix develop .. --command bun run build
nix develop .. --command bun wrangler deploy --env live
```
