"""Test-only post-fill cross-traffic trough tracking."""


class TroughTracker:
    """Track the lowest backlog of a Cubic flow after its startup recovery.

    A FIFO drops only when it is full, so a drop after an observed fall proves
    the queue refilled and starts a new loss epoch.  Every other drop belongs to
    the epoch already in progress, however its burst straddles the samples.  The
    first epoch is slow start's overshoot, so the trough covers every sample
    from the second epoch's first drop until the stop edge.
    """

    def __init__(self, queue_bytes: int, stop_ms: float, *, fill_ratio: float = .8):
        if type(queue_bytes) is not int or queue_bytes <= 0:
            raise ValueError("queue_bytes must be a positive integer")
        if type(stop_ms) not in (int, float):
            raise ValueError("stop_ms must be numeric")
        if not 0 < fill_ratio <= 1:
            raise ValueError("fill_ratio must be between zero and one")
        self.stop_ms = stop_ms
        self.fill_bytes = fill_ratio * queue_bytes
        self.armed_at_ms = None
        self.epochs = 0
        self.trough = queue_bytes
        self._drops = 0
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
        full = backlog_bytes >= self.fill_bytes
        if self.armed_at_ms is None and (full or dropped):
            self.armed_at_ms = sampled_at_ms
        if self.epochs >= 2 and self._fell and (full or dropped):
            self._recovered = True
        if dropped and (self.epochs == 0 or self._fell):
            self.epochs += 1
            self._fell = False
        if self.epochs >= 2:
            self.trough = min(self.trough, backlog_bytes)
        if self.epochs and not full:
            self._fell = True

    def result(self) -> int:
        if self.armed_at_ms is None:
            raise ValueError("cross-traffic queue never reached the fill floor")
        if not self.epochs:
            raise ValueError("cross-traffic queue observed no tbf drop after fill")
        if not self._recovered:
            raise ValueError("cross-traffic queue has no complete post-startup cycle")
        return self.trough
