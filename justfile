#!/usr/bin/env just --justfile

# List available commands.
default:
	just --list

# Run PR-tier checks via quest test.
check *args:
	quest test --tier pr --all {{args}}

# Run full gate-tier checks (pre-push / CI).
ci *args:
	quest test --tier gate --all {{args}}

# Grade the full pinned Voice corpus with the live recognizer.
voice-verify *args:
	quest test --only voice-corpus-live {{args}}

# Format Nix and shell scripts with treefmt.
fix:
	nix fmt
