# [S] Add PR-tier static linter for AGENTS.md Rules 3 and 8

## Goal

Enforce `AGENTS.md` Rules 3 and 8 mechanically in `just check` via a fast
PR-tier static linter (`adapters/test_integrity_lint.py`) with an explicit,
strictly shrinking allowlist for existing pre-retirement hacks—preventing any
new hardcoded manifest backends/codecs, `.prototype` monkey-patches,
`Symbol.for("@moq/` private-symbol reach-ins, `AF_PACKET` / `/proc/net/` /
`ss` socket scrapers, or `RUST_LOG` scraping from landing under `adapters/`.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan`):

- ✅ Add a PR-tier static Rule 3/8 integrity linter with a strictly shrinking
  allowlist immediately (touching only test files, `quest.toml`, and
  `test_cache.py`, so it does not disturb the A/V Epoch 1 launch freeze)
  rather than relying on prose rules until every upstream retirement quest
  finishes (rejected: rely on prose and code review alone; wait for upstream
  retirement quests before adding lint gates).

Implementation steps:

- **Create `adapters/test_integrity_lint.py`** (modeled alongside
  `adapters/test_shipping_chromium.py`):
  - Scan every non-test, non-markdown source file under `adapters/` (`.py`,
    `.js`, `.mjs`, `.ts`, `.go`, `.rs`, and extensionless `run`/`build`
    scripts, excluding `node_modules/`, `target/`, `test_*.py`, `*_test.go`,
    `*.test.mjs`, and `adapters/test_integrity_lint.py` itself), stripping
    comments before pattern matching so explanatory comments (such as
    `adapters/moq-js-relay/driver.mjs:13`) never trigger false positives.
  - Enforce five focused rule classes:
    1. `rule8-prototype`: assignments or mutations on `.prototype`
       (`.prototype.<prop> =`, `.prototype[...]` assignment, or
       `Object.defineProperty(*.prototype, ...)`, plus aliased
       `const prototype = ...prototype; prototype[...] =` patterns; allow
       read-only `typeof X.prototype.Y` checks).
    2. `rule8-private-symbol`: `Symbol.for("@moq/` private-symbol reach-ins.
    3. `rule8-socket-scraper`: `AF_PACKET`, `/proc/net/`, and `ss` socket table
       scraping (`["ss",` or `\bss\s+-[a-zA-Z]*[utn]`) in code (comments
       excluded).
    4. `rule8-rust-log-scrape`: `RUST_LOG` env assignments (outside explicit
       `.env_remove("RUST_LOG")`) and internal `moq` log-regex `.find(` calls
       on `moq_relay.Process` / `Relay` instances (such as `process.find(`,
       `publisher.find(`, `listener.find(`, `endpoint.find(`, `self.find(`
       receiving regex patterns).
    5. `rule3-hardcoded-manifest`: hardcoded string literals that are the
       **entire value** of runtime manifest backend fields (`"encoder_backend"`,
       `"decoder_backend"`, `"encoder"`, `"decoder"`, and Python
       `dict(encoder="...")` / `dict(decoder="...")` literals) across `.py`,
       `.js`, `.mjs`, `.ts`, `.go`, and `.rs` adapter implementations
       (directly catching regressions like PR `#278`'s hardcoded
       `"decoder_backend": "moq-watch"` in
       `adapters/voice-moq-native/src/caller.rs:175`, while allowing dynamic
       expressions and prefix concatenations joined to live runtime values such
       as `"libwebrtc " + live["codec"]["send"]["mimeType"]` in
       `adapters/voice-webrtc-chrome/manifest.py:63-64`).
- **Enforce a strictly shrinking allowlist (`adapters/integrity_allowlist.json`)**:
  - Record only the exact currently existing pre-retirement `(path, rule)`
    pairs on `main` (each annotated with the retiring quest path):
    - `adapters/moq-js-relay/page.js` (`rule8-prototype`)
    - `adapters/voice-moq-js/page.js` (`rule8-prototype`,
      `rule8-private-symbol`)
    - `adapters/voice-moq-js/agent.ts` (`rule8-prototype`)
    - `adapters/voice-moq-js/evidence.py` (`rule8-socket-scraper`)
    - `adapters/chromium/driver.mjs` (`rule8-socket-scraper`)
    - `adapters/moq-native/adapter.py` (`rule8-socket-scraper`,
      `rule8-rust-log-scrape`)
    - `adapters/moq-js-direct/run` (`rule8-rust-log-scrape`)
    - `adapters/moq_relay.py` (`rule8-rust-log-scrape`)
    - Any temporary `caller.rs` entry only if PR `#294` has not yet merged
      (omit once `#294` reverts `caller.rs:175`).
  - **Fail on BOTH unexpected matches AND stale allowlist entries**: if an
    allowlisted `(path, rule)` no longer matches its file, the test MUST fail
    so every retirement PR deletes its allowlist entry and the allowlist can
    only shrink toward empty.
- **Add self-tests and wire into `quest.toml` & `test_cache.py`**:
  - Include unit tests inside `adapters/test_integrity_lint.py` verifying
    positive detection for every rule class (including aliased prototype
    assignment and hardcoded `"decoder_backend"` literals), zero false
    positives on read-only prototype checks or dynamic variables, and failure
    on stale allowlist entries.
  - Register `[tests.integrity-lint]` in `quest.toml` (`tier = "pr"`,
    `dev_shell = "publish"`, `paths = ["adapters/**"]`,
    `run = "python3 -m unittest -v adapters.test_integrity_lint"`) and cover it
    in `test_cache.py:test_scans()`.
  - Run `just check` and `just ci`.

## Hosts

- linux - runs `just check` and `just ci`

## Related

- [Retire MoQ JS voice flush workaround and WebCodecs prototype monkey-patches](/quest/m3/retire-moq-js-flush-and-prototype-patches.md) - retires allowlisted `rule8-prototype` entries
- [Retire Symbol.for("@moq/watch/rendered") onto @moq/watch public PCM tap](/quest/m3/retire-moq-watch-rendered-symbol.md) - retires allowlisted `rule8-private-symbol` entry
- [Move L3/L4 socket anti-bypass into runner/netns.py](/quest/m4/runner-owned-netns-anti-bypass.md) - retires allowlisted `rule8-socket-scraper` entries
- [Retire MoQ RUST_LOG regex scrapers onto structured CLI and relay telemetry](/quest/m4/retire-moq-rust-log-scraping.md) - retires allowlisted `rule8-rust-log-scrape` entries
