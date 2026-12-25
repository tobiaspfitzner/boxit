"""Synthetic Python input for offline benchmark checks."""


def alpha(value: int) -> int:
    """Return a deterministic value used by the benchmark."""
    # This comment makes the full input longer than its outline.
    return value + 1


class Beta:
    """A small class whose method must survive outline compression."""

    def method(self) -> str:
        return "beta"


__all__ = ["alpha", "Beta"]
