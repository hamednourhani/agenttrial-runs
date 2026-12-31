"""Deterministic gate feedback formatter: scrubbed, size-capped, identical for every arm."""

from __future__ import annotations

from dataclasses import dataclass

from lpy.scrubber import PathScrubber
from lpy.types import Failure


@dataclass(frozen=True)
class FeedbackTruncated:
    """Truncation summary when gate failures exceed the feedback cap."""

    shown: int
    total: int


FEEDBACK_FORMATTER_VERSION = "core_feedback/v1"


def _cap_utf8(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    suffix = "..."
    budget = max(0, max_bytes - len(suffix))
    truncated = encoded[:budget].decode("utf-8", errors="ignore")
    return f"{truncated}{suffix}"


class FeedbackFormatter:
    """Format scrubbed, size-capped gate failures identically across treatment arms."""

    def __init__(
        self,
        scrubber: PathScrubber,
        *,
        max_failures: int = 15,
        max_field_bytes: int = 512,
    ) -> None:
        self._scrubber = scrubber
        self._max_failures = max_failures
        self._max_field_bytes = max_field_bytes

    def _sanitize_failure(self, failure: Failure) -> Failure:
        return Failure(
            kind=failure.kind,
            task_id=_cap_utf8(self._scrubber.scrub(failure.task_id), self._max_field_bytes),
            scenario=_cap_utf8(self._scrubber.scrub(failure.scenario), self._max_field_bytes),
            step_index=failure.step_index,
            expected=_cap_utf8(self._scrubber.scrub(failure.expected), self._max_field_bytes),
            actual=_cap_utf8(self._scrubber.scrub(failure.actual), self._max_field_bytes),
        )

    def format_failures(
        self,
        failures: tuple[Failure, ...],
    ) -> tuple[str, tuple[Failure, ...], FeedbackTruncated | None]:
        """Return ``(formatted_text, capped_failures, feedback_truncated)``.

        When ``len(failures) > max_failures``, appends a visible
        ``showing N of M failures`` line to ``formatted_text``.
        """
        total = len(failures)
        capped = tuple(self._sanitize_failure(item) for item in failures[: self._max_failures])
        truncated = (
            FeedbackTruncated(shown=len(capped), total=total) if total > len(capped) else None
        )

        lines: list[str] = []
        for idx, item in enumerate(capped, start=1):
            step_label = "-" if item.step_index is None else str(item.step_index)
            lines.append(
                f"{idx}. [{item.kind}] {item.task_id}:{item.scenario} (step {step_label})\n"
                f"   expected: {item.expected}\n"
                f"   actual:   {item.actual}"
            )
        if truncated is not None:
            lines.append(f"showing {truncated.shown} of {truncated.total} failures")

        return "\n".join(lines), capped, truncated
