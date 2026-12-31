"""Path privacy scrubber and stdlib logging filter for agenttrial outputs.

Replaces both unresolved and resolved forms of known local roots with neutral
angle-bracketed placeholders, then applies fallback regexes for Unix and Windows
user-home prefixes while leaving existing ``<placeholder>`` segments untouched.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import traceback
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_UNIX_HOME_RE = re.compile(r"/(?:home|Users)/[A-Za-z0-9._-]+")
_WINDOWS_HOME_RE = re.compile(r"[A-Za-z]:\\Users\\[A-Za-z0-9._-]+")
_BEARER_SECRET_RE = re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{8,}")
_SK_SECRET_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")


class PathScrubber:
    """Scrub workstation paths, ``$HOME``, and temp roots from strings and values."""

    def __init__(
        self,
        *,
        workspace_root: Path | str | None = None,
        snapshot_root: Path | str | None = None,
        runs_root: Path | str | None = None,
        home_dir: Path | str | None = None,
        temp_dir: Path | str | None = None,
        secrets: Sequence[str] = (),
    ) -> None:
        self.hit_count = 0
        pairs: list[tuple[str, str]] = []

        def _add_root(root: Path | str | None, placeholder: str) -> None:
            if root is None:
                return
            raw = Path(root)
            candidates = {os.fspath(raw)}
            try:
                candidates.add(os.fspath(raw.resolve()))
            except OSError:
                # Keep the unresolved form when the target cannot be stat'd.
                candidates.add(os.fspath(raw))
            for text in candidates:
                cleaned = text.rstrip("/\\")
                if cleaned and cleaned not in {"/", "\\"}:
                    pairs.append((cleaned, placeholder))

        _add_root(workspace_root, "<WORKSPACE>")
        _add_root(snapshot_root, "<SNAPSHOT>")
        _add_root(runs_root, "<RUNS_ROOT>")
        resolved_home: Path | str | None = home_dir if home_dir is not None else Path.home()
        resolved_tmp: Path | str | None = (
            temp_dir if temp_dir is not None else tempfile.gettempdir()
        )
        _add_root(resolved_home, "<HOME>")
        _add_root(resolved_tmp, "<TMP>")

        # Longest prefix first so nested roots (e.g. workspace inside runs_root) match specifically.
        deduped: dict[str, str] = {}
        for prefix, placeholder in sorted(pairs, key=lambda item: len(item[0]), reverse=True):
            deduped.setdefault(prefix, placeholder)
        self._replacements: tuple[tuple[str, str], ...] = tuple(deduped.items())
        self._secrets: tuple[str, ...] = tuple(
            sorted(
                {s for s in secrets if isinstance(s, str) and len(s) >= 4},
                key=len,
                reverse=True,
            )
        )

    def scrub(self, text: str) -> str:
        """Replace secrets, known roots, and generic user-home prefixes inside ``text``."""
        if not text:
            return text
        result = text
        for secret in self._secrets:
            if secret in result:
                hits = result.count(secret)
                result = result.replace(secret, "<SECRET>")
                self.hit_count += hits

        for prefix, placeholder in self._replacements:
            if prefix in result:
                hits = result.count(prefix)
                result = result.replace(prefix, placeholder)
                self.hit_count += hits

        def _replace_unix(match: re.Match[str]) -> str:
            token = match.group(0)
            if "<" in token or ">" in token:
                return token
            self.hit_count += 1
            return "<HOME>"

        def _replace_windows(match: re.Match[str]) -> str:
            token = match.group(0)
            if "<" in token or ">" in token:
                return token
            self.hit_count += 1
            return "<HOME>"

        def _replace_bearer(match: re.Match[str]) -> str:
            self.hit_count += 1
            return "Bearer <SECRET>"

        def _replace_sk(match: re.Match[str]) -> str:
            self.hit_count += 1
            return "<SECRET>"

        result = _UNIX_HOME_RE.sub(_replace_unix, result)
        result = _WINDOWS_HOME_RE.sub(_replace_windows, result)
        result = _BEARER_SECRET_RE.sub(_replace_bearer, result)
        result = _SK_SECRET_RE.sub(_replace_sk, result)
        return result

    def scrub_value(self, value: Any) -> Any:
        """Recursively scrub strings inside nested mappings, lists, and tuples."""
        if isinstance(value, str):
            return self.scrub(value)
        if isinstance(value, Mapping):
            return {
                self.scrub(k) if isinstance(k, str) else k: self.scrub_value(v)
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [self.scrub_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.scrub_value(item) for item in value)
        return value


class PathScrubbingFilter(logging.Filter):
    """Stdlib logging filter scrubbing messages, tracebacks, and stack info."""

    def __init__(self, scrubber: PathScrubber) -> None:
        super().__init__()
        self._scrubber = scrubber

    def filter(self, record: logging.LogRecord) -> bool:
        """Scrub ``record`` in place and always allow it to be emitted."""
        message = record.getMessage()
        record.msg = self._scrubber.scrub(message)
        record.args = ()

        if record.exc_info and not record.exc_text:
            exc_type, exc_value, exc_tb = record.exc_info
            if exc_type is not None:
                rendered = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
                record.exc_text = self._scrubber.scrub(rendered.rstrip("\n"))
                record.exc_info = None
        elif record.exc_text:
            record.exc_text = self._scrubber.scrub(record.exc_text)

        if record.stack_info:
            record.stack_info = self._scrubber.scrub(record.stack_info)

        return True
