"""Test-only post-fill cross-traffic trough tracking."""

from .netns import FRAME


class TroughTracker:
    """Track the lowest backlog of a Cubic flow after its startup recovery.

    TCP answers a drop one round trip later, which the standing queue makes
    `queue_ms`.  Retransmissions can overflow the queue again at that point, so
    a drop starts a new loss epoch only after the queue visibly fell and a
    drop-free `1.5 * queue_ms`: measured gaps are 1.0 within a recovery and at
    least 2.0 between epochs.  The gap ends at the last sample before the drop,
    so neither a split burst nor a late sample can fake one.  The first epoch is
    slow start's overshoot, so the trough covers every sample from the second
    epoch's first drop until the stop edge.
    """

    # Drops leave the queue at least 97.7% full, and every recovery dips to 83.2% or less.
    FALL_RATIO = .9
    # Delayed ACKs release two frames at a time, so a rise of twice that is a turn, not a wobble.
    TURN_BYTES = 4 * FRAME

    def __init__(self, queue_bytes: int, queue_ms: float, stop_ms: float, *, fill_ratio: float = .8):
        if type(queue_bytes) is not int or queue_bytes <= 0:
            raise ValueError("queue_bytes must be a positive integer")
        if type(queue_ms) not in (int, float) or queue_ms <= 0:
            raise ValueError("queue_ms must be positive")
        if type(stop_ms) not in (int, float):
            raise ValueError("stop_ms must be numeric")
        if not 0 < fill_ratio <= 1:
            raise ValueError("fill_ratio must be between zero and one")
        self.queue_bytes = queue_bytes
        self.stop_ms = stop_ms
        self.quiet_ms = 1.5 * queue_ms
        self.fill_bytes = fill_ratio * queue_bytes
        self.armed_at_ms = None
        self.epochs = 0
        self.trough = queue_bytes
        self._drops = 0
        self._dropped_at_ms = self._sampled_at_ms = None
        self._fell = False
        self._recovered = False

    def observe(self, backlog_bytes: int, drops: int, sampled_at_ms: float) -> None:
        if type(backlog_bytes) is not int or backlog_bytes < 0:
            raise ValueError("invalid cross-traffic queue backlog")
        if type(drops) is not int or drops < 0:
            raise ValueError("invalid cross-traffic queue drops")
        if type(sampled_at_ms) not in (int, float):
            raise ValueError("sampled_at_ms must be numeric")
        if sampled_at_ms >= self.stop_ms:
            return
        if drops < self._drops:
            raise ValueError("cross-traffic queue drops moved backwards")
        dropped, self._drops = drops > self._drops, drops
        previous_ms, self._sampled_at_ms = self._sampled_at_ms, sampled_at_ms
        if self.armed_at_ms is None and (dropped or backlog_bytes >= self.fill_bytes):
            self.armed_at_ms = sampled_at_ms
        if dropped:
            if not self.epochs or self._fell and previous_ms - self._dropped_at_ms > self.quiet_ms:
                self._recovered |= self.epochs >= 2
                self.epochs += 1
                self._fell = False
            self._dropped_at_ms = sampled_at_ms
        if self.epochs >= 2:
            self.trough = min(self.trough, backlog_bytes)
            self._recovered |= self._fell and backlog_bytes >= self.trough + self.TURN_BYTES
        if self.epochs and backlog_bytes < self.FALL_RATIO * self.queue_bytes:
            self._fell = True

    def result(self) -> int:
        if self.armed_at_ms is None:
            raise ValueError("cross-traffic queue never reached the fill floor")
        if not self.epochs:
            raise ValueError("cross-traffic queue observed no tbf drop after fill")
        if not self._recovered:
            raise ValueError("cross-traffic queue has no complete post-startup cycle")
        return self.trough
