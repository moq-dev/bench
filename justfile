#!/usr/bin/env just --justfile

# List available commands.
default:
	just --list

# Check Linux prerequisites without installing quest.
doctor:
	python3 -m runner doctor

# Download and verify pinned benchmark assets.
prefetch *args:
	python3 -m runner prefetch {{args}}

# Run one small diagnostic capture without quest.
smoke *args:
	python3 -m runner .tmp/smoke --adapter webrtc-chrome-p2p --scenario low-bw {{args}}

# Run the complete A/V matrix. Diagnostic flags can be appended.
av *args:
	python3 -m runner runs/1/new-run {{args}}

# Run the complete Voice matrix. Diagnostic flags can be appended.
voice *args:
	python3 -m runner.voice runs/voice-1/new-run {{args}}

# Build synthetic site data locally.
site *args:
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
