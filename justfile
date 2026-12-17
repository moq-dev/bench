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

# Auto-format Nix files.
fix:
	nix fmt
