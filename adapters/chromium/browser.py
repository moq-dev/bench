"""Launch settings shared by every adapter that starts Chromium itself."""

SWITCHES = (
    "--headless",
    # Force CPU decode/encode/compositing uniformly across all browser rows.
    "--disable-gpu",
    # The runner's namespace maps this user to root, which Chromium's own sandbox refuses.
    "--no-sandbox",
    "--disable-background-networking",
    # Developer builds run hundreds of experiments that Chrome does not. One halves the display's
    # rate while a lone video plays, and others tune WebRTC.
    # https://chromium.googlesource.com/chromium/src/+/main/testing/variations/README.md
    "--disable-field-trial-config",
    "--use-fake-ui-for-media-stream",
    "--autoplay-policy=no-user-gesture-required",
)
