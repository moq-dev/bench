#!/usr/bin/env just --justfile

# List available commands.
default:
	just --list

# Check Linux prerequisites without installing quest.
[positional-arguments]
doctor *args:
	python3 -m runner doctor "$@"

# Download and verify pinned benchmark assets.
[positional-arguments]
prefetch *args:
	python3 -m runner prefetch "$@"

# Run one small diagnostic capture without quest. Repeats reuse verified seeds. Set BENCH_OUTPUT for a fresh destination.
[positional-arguments]
smoke *args:
	output="${BENCH_OUTPUT:-.tmp/smoke}"; if test -e "$output"; then python3 -m runner "$output" --adapter webrtc-chrome-p2p --scenario low-bw --resume "$@"; else python3 -m runner "$output" --adapter webrtc-chrome-p2p --scenario low-bw "$@"; fi

# Run the seed-1 diagnostic inner loop. Set BENCH_OUTPUT for a fresh destination.
[positional-arguments]
quick *args:
	python3 -m runner.quick "${BENCH_OUTPUT:-.tmp/quick}" {{args}}

# Run the complete A/V matrix. Set BENCH_OUTPUT to choose the output directory.
[positional-arguments]
av *args:
	python3 -m runner ${BENCH_OUTPUT:+"$BENCH_OUTPUT"} "$@"

# Run the complete Voice matrix. Set BENCH_OUTPUT to choose the output directory, or pass --epoch to rehearse a staged epoch.
[positional-arguments]
voice *args:
	python3 -m runner.voice ${BENCH_OUTPUT:+"$BENCH_OUTPUT"} "$@"

# Build the site using BENCH_DATA or temporary synthetic data.
site:
	#!/usr/bin/env bash
	set -euo pipefail
	if [[ -z ${BENCH_DATA:-} ]]; then
	    work=$(mktemp -d)
	    trap 'rm -rf "$work"' EXIT
	    export BENCH_DATA=$work/data
	    python3 -m publish synthetic "$BENCH_DATA"
	else
	    BENCH_DATA=$(realpath "$BENCH_DATA")
	fi
	site/scripts/install
	site/scripts/bundle
	rm -rf site/dist
	bun run --cwd site build
	cp "$BENCH_DATA/bundle-sizes.json" site/dist/bundle-sizes.json

# Run PR-tier checks via quest test.
check *args:
	quest test --tier pr {{args}}

# Run full gate-tier checks (pre-push / CI).
[positional-arguments]
ci *args:
	#!/usr/bin/env bash
	set -euo pipefail
	if [[ "$(uname -s)" != "Linux" ]]; then
	    echo "error: just ci runs Linux netns/netem gate suites; run just check locally or just ci on Linux." >&2
	    exit 1
	fi
	quest test --tier gate --all "$@"

# Grade the full pinned Voice corpus with the live recognizer.
voice-verify *args:
	quest test --only voice-corpus-live {{args}}

# Format Nix files and .envrc with treefmt.
fix:
	nix fmt
