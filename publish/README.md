# Publishing runs

A run reaches [bench.moq.dev](https://bench.moq.dev) whole or not at all. `python3 -m publish` re-checks every seed of
every cell with the runner's own verdicts, uploads the evidence, and only then points `latest.json` at it.

```bash
nix develop --command python3 -m publish check <bundle>      # verify a finished run, upload nothing
nix develop --command python3 -m publish upload <bundle>     # verify, upload, then update latest.json
nix develop --command python3 -m publish pull <out>          # fetch what the site builds from
nix develop --command python3 -m publish preview <out> <bundle>... --run-id 2027-01-05T0312Z-adc5a46
nix develop --command python3 -m publish synthetic <out>     # made-up runs for tests and hosted previews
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
  host is the machine that publishes, so publish from the one that measured.

## One-time setup

Publishing needs these. All names are exact, and everything goes in the Cloudflare account that owns `moq.dev`.

1. R2 bucket `bench-moq-dev`, with public access off, since the Worker serves it. Lock the prefix `runs/` indefinitely
   (bucket Settings, Bucket lock rules), so not even a token that can write may change a published run.
2. Worker `bench-moq-dev`, with the custom domain `bench.moq.dev`. An empty placeholder is enough. Adding the domain
   creates the DNS record, and deploys leave it alone.
3. R2 API token: Object Read & Write, on `bench-moq-dev` only. `upload` and `pull` read it from `R2_ACCESS_KEY_ID` and
   `R2_SECRET_ACCESS_KEY`.
4. API token: Workers Scripts Edit and Account Settings Read on the account, and nothing on any zone. `wrangler` reads it
   from `CLOUDFLARE_API_TOKEN`.

After an upload, rebuild the site from every published run and deploy it:

```bash
nix develop --command python3 -m publish pull .tmp/live
nix develop --command bun install --cwd site --frozen-lockfile
cd site
BENCH_PUBLIC=1 BENCH_DATA=../.tmp/live nix develop .. --command bun run build
nix develop .. --command bun wrangler deploy --env live
```
