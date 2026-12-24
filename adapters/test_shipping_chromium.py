"""Browser rows run only what stock Chromium ships."""

import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Playwright's own --enable-features stays: it names only screenshot and sign-in features.
UNSHIPPED = re.compile(r"--(enable-(blink-)?features|enable-experimental-|force-fieldtrials)")


class ShippingChromium(unittest.TestCase):
    def test_adapters_enable_no_unshipped_feature(self):
        sources = [path for path in HERE.rglob("*") if path.is_file() and path != Path(__file__).resolve()
                   and path.suffix != ".md" and not {"node_modules", "target"} & set(path.parts)]
        self.assertIn(HERE / "voice-webrtc-livekit" / "session.mjs", sources)
        self.assertEqual([str(path) for path in sources if UNSHIPPED.search(path.read_text(errors="ignore"))], [])


if __name__ == "__main__":
    unittest.main()
