"""Date the audio delivered to the agent."""

RATE = 48_000
FRAME = 960


def playout(arrivals):
    """Date each 20 ms packet when the agent hands it to its recognizer.

    Packets go in arrival order and never faster than real time, so a stall delays the rest of
    the turn. The agent has no output device, so nothing else delays them.
    """
    period = FRAME * 1000 / RATE
    blocks, end = [], float("-inf")
    for index, at in enumerate(arrivals):
        # Closer than half a sample is rounding.
        if at - end > 500 / RATE:
            end = at
            blocks.append({"sample": index * FRAME, "capture_ms": end})
        end += period
    return blocks


def receipt_lag(arrivals_ms, timestamps_us):
    """Return how much longer the last packet took than the promptest one, whatever was never sent."""
    transit = [at - stamp / 1000 for at, stamp in zip(arrivals_ms, timestamps_us, strict=True)]
    return transit[-1] - min(transit)
