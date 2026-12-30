"""Tell from a call's published evidence whether its stack ever got over an address change."""

from . import registry

# From this epoch on, a stack that stays on its old address is graded on the outage instead of voided.
FIRST_EPOCH = 4


def graded_outages(profile: str, epoch: int = registry.SELECTED.number) -> bool:
    """Say whether an epoch grades this scenario's outages."""
    return epoch >= FIRST_EPOCH and registry.kind_of(epoch, profile) == "nat-rebind"


def unrecovered(backend: dict, adapter: dict, epoch: int = registry.SELECTED.number) -> bool:
    """Say whether the turn never got to the agent in time, so that it never replied.

    Capture, `--resume`, the grader and the publisher all ask here, of `backend.json` and `adapter.json` alone.
    A stack may reach the agent from its new address and still be too late, so `rebinds` does not decide.
    Neither do bytes that a dead socket still held.
    """
    if not graded_outages(backend.get("profile"), epoch):
        return False
    agent = adapter.get("agent")
    silent = isinstance(agent, dict) and agent.get("tts_handoff_ms") == []
    if not silent and backend.get("rebinds") == 0:
        # The old address was gone before the turn ended, so the turn took a path that nothing measured.
        raise ValueError("rebinds=0: the agent answered a caller that it never saw at the new address")
    return silent
