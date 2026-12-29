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
	python3 -m runner "${BENCH_OUTPUT:-runs/1/new-run}" "$@"

# Run the complete Voice matrix. Set BENCH_OUTPUT to choose the output directory, or pass --epoch to rehearse a staged epoch.
[positional-arguments]
voice *args:
	python3 -m runner.voice ${BENCH_OUTPUT:+"$BENCH_OUTPUT"} "$@"

# Build synthetic site data locally.
site:
	rm -rf .tmp/site-data site/dist
	python3 -m publish synthetic .tmp/site-data
	cd site && bun install --frozen-lockfile && BENCH_DATA=$PWD/../.tmp/site-data bun run build

# Run PR-tier checks via quest test.
check *args:
	quest test --tier pr --all {{args}}

# Run full gate-tier checks (pre-push / CI).
ci *args:
	quest test --tier gate --all {{args}}

# Grade the full pinned Voice corpus with the live recognizer.
voice-verify *args:
	quest test --only voice-corpus-live {{args}}

# Format Nix files and .envrc with treefmt.
fix:
	nix fmt
