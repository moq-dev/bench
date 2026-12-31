"""Test-only post-fill cross-traffic trough tracking."""

class TroughTracker:
    """Track the first complete post-fill Cubic drop/fall/recovery cycle."""

    def __init__(self, queue_bytes: int, stop_ms: float, *, fill_ratio: float = .8):
        if type(queue_bytes) is not int or queue_bytes <= 0:
            raise ValueError("queue_bytes must be a positive integer")
        if type(stop_ms) not in (int, float):
            raise ValueError("stop_ms must be numeric")
        if not 0 < fill_ratio <= 1:
            raise ValueError("fill_ratio must be between zero and one")
        self.queue_bytes = queue_bytes
        self.stop_ms = stop_ms
        self.fill_bytes = fill_ratio * queue_bytes
        self.armed = False
        self.armed_at_ms = None
        self.phase = "fill"
        self.post_drop_samples = 0
        self.trough = queue_bytes
        self._drops = 0
        self._recovery_drops = None
        self._steady_fall_seen = False

    def observe(self, backlog_bytes: int, drops: int, sampled_at_ms: float) -> bool:
        if type(backlog_bytes) is not int or backlog_bytes < 0:
            raise ValueError("invalid cross-traffic queue backlog")
        if type(drops) is not int or drops < 0:
            raise ValueError("invalid cross-traffic queue drops")
        if type(sampled_at_ms) not in (int, float):
            raise ValueError("sampled_at_ms must be numeric")
        if sampled_at_ms >= self.stop_ms:
            return False
        if drops < self._drops:
            raise ValueError("cross-traffic queue drops moved backwards")
        previous_drops = self._drops
        self._drops = drops
        drop_sample = drops > previous_drops
        if self.phase == "fill":
            if backlog_bytes >= self.fill_bytes:
                self.armed = True
                self.armed_at_ms = sampled_at_ms
                self.phase = "first_fall" if (drop_sample or drops > 0) else "first_loss"
            return False
        if self.phase == "first_loss":
            if drop_sample:
                self.phase = "first_fall"
            return False
        if self.phase == "first_fall":
            if backlog_bytes < self.fill_bytes:
                return False
            self._recovery_drops = drops
            self.phase = "steady_loss"
            return False
        if self.phase == "steady_loss":
            if drop_sample:
                self.phase = "steady_fall"
            return False
        if self.phase == "steady_fall":
            if backlog_bytes < self.fill_bytes:
                self._steady_fall_seen = True
                self.post_drop_samples += 1
                self.trough = min(self.trough, backlog_bytes)
                return True
            if self._steady_fall_seen:
                self.phase = "done"
            return False
        return False

    def result(self) -> int:
        if not self.armed:
            raise ValueError("cross-traffic queue never reached the fill floor")
        if self.phase in ("fill", "first_loss"):
            raise ValueError("cross-traffic queue observed no tbf drop after fill")
        if self.phase in ("first_fall", "steady_loss", "steady_fall"):
            raise ValueError("cross-traffic queue has no post-drop recovery")
        if not self.post_drop_samples:
            raise ValueError("cross-traffic queue has no post-drop sample")
        return self.trough
