"""The Claude Code ``IHarnessTranscriptSource`` adapter.

The only module here that touches ``pathlib``/``glob`` I/O (``bzh:dependency-inversion``),
and the one owner of the file-location rules: :meth:`ClaudeCodeTranscriptSource.mangle_cwd`,
the session-id glob, the multi-match tie-break, sidecar discovery, and the tail-seek read.
A :class:`TranscriptPosition` token is this module's own JSON, opaque to every caller."""

from __future__ import annotations

import json
from collections import OrderedDict
from dataclasses import dataclass, replace
from pathlib import Path

from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.harness.claude_code.normalizer import NORMALIZER_VERSION, NormalizedFile, TranscriptEntry
from winter_fleet.runner.harness.claude_code.transcript_limits import DEFAULT_TRANSCRIPT_LIMITS, TranscriptLimits
from winter_fleet.runner.harness.json_value import decode_json
from winter_fleet.runner.harness.transcript import (
    IHarnessTranscriptSource,
    TranscriptBatch,
    TranscriptErrorFactory,
    TranscriptPosition,
    TranscriptReadReason,
)

#: The factor a context read's tail window widens by when it held no turn.
_CONTEXT_WIDEN = 8

#: Bounds the locator's resolved-path cache — this source's instance lives for the whole
#: process (`build_production_harnesses` builds it once), so unbounded growth across
#: a long-lived runner's whole session history would otherwise never be reclaimed.
_RESOLVED_PATH_CACHE_MAX_ENTRIES = 2048


@domain_model
@dataclass(frozen=True)
class Position:
    """A decoded read cursor: the main file's byte offset, plus one per known sidecar."""

    main: int
    sidecars: dict[str, int]

    @classmethod
    def of(cls, since: TranscriptPosition | None) -> Position:
        """A tolerant decode: a foreign or malformed token degrades to "start over" rather
        than raising — a position is a hint this module minted for itself, and a corrupt one
        is never a caller's fault to crash over."""
        if since is None:
            return cls(main=0, sidecars={})
        try:
            data = decode_json(since.token)
        except (json.JSONDecodeError, TypeError):
            return cls(main=0, sidecars={})
        if not isinstance(data, dict):
            return cls(main=0, sidecars={})
        main = data.get("main")
        sidecars_raw = data.get("sidecars")
        # A negative offset is as malformed as a missing one — clamped to 0 on the same
        # tolerant "start over" path, never an `OSError` raised out of `f.seek()`.
        sidecars = (
            {k: max(v, 0) for k, v in sidecars_raw.items() if isinstance(v, int)}
            if isinstance(sidecars_raw, dict)
            else {}
        )
        return cls(main=max(main, 0) if isinstance(main, int) else 0, sidecars=sidecars)

    @property
    def token(self) -> TranscriptPosition:
        return TranscriptPosition(token=json.dumps({"main": self.main, "sidecars": self.sidecars}, sort_keys=True))


@domain_model
@dataclass(frozen=True)
class FileRead:
    """One file's whole lines, however far this call got, and how it stopped."""

    lines: list[str]
    next_offset: int
    truncated: bool  # the tail cap tripped (`since=None` only)
    hit_budget: bool  # more remained beyond what this call read (forward reads only)

    @classmethod
    def cold(cls, path: Path, *, max_bytes: int) -> FileRead:
        """``since=None``: tail-seek bound by ``max_bytes``, read to EOF."""
        size = path.stat().st_size
        truncated = size > max_bytes
        begin = size - max_bytes if truncated else 0
        with path.open("rb") as f:
            if truncated:
                f.seek(begin)
            raw = f.read()
        # A trailing partial line is held back from both the returned lines and the minted
        # offset: an offset landing mid-record would lose that record permanently.
        last_newline = raw.rfind(b"\n")
        consumed = last_newline + 1 if last_newline != -1 else 0
        lines = cls._decode(raw, consumed)
        if truncated and lines:
            lines = lines[1:]  # a mid-file seek can land mid-line — drop the fragment
        return cls(lines=lines, next_offset=begin + consumed, truncated=truncated, hit_budget=False)

    @classmethod
    def forward(cls, path: Path, *, start_offset: int, budget: int, full_width: int) -> FileRead:
        """A forward read from ``start_offset``, bounded by ``budget`` bytes.

        ``budget <= 0`` makes no progress at all, reported via ``hit_budget``. ``budget`` is
        **not** always the per-call ceiling — a sidecar gets whatever share survived the main
        file — which is why the oversize-record escape below is gated on ``full_width``, the
        per-call ceiling."""
        size = path.stat().st_size
        begin = min(start_offset, size)
        if budget <= 0:
            return cls(lines=[], next_offset=begin, truncated=False, hit_budget=begin < size)
        end = min(begin + budget, size)
        with path.open("rb") as f:
            f.seek(begin)
            raw = f.read(end - begin)
        hit_budget = end < size
        last_newline = raw.rfind(b"\n")
        # A FULL-width window with no newline proves the record is at least that wide, so it
        # is force-consumed to guarantee forward progress; a narrower budget proves nothing.
        if last_newline != -1:
            consumed = last_newline + 1
        elif hit_budget and budget >= full_width:
            consumed = len(raw)
        else:
            consumed = 0
        lines = cls._decode(raw, consumed)
        return cls(lines=lines, next_offset=begin + consumed, truncated=False, hit_budget=hit_budget)

    @staticmethod
    def _decode(raw: bytes, consumed: int) -> list[str]:
        return raw[:consumed].decode("utf-8", errors="replace").splitlines()


class _SidecarJoin:
    """One session's subagent sidecar files, enumerated and read under a shared byte budget —
    I/O only; the join is :meth:`NormalizedFile.join_sidecars`."""

    def __init__(
        self,
        errors: TranscriptErrorFactory,
        *,
        session_id: str,
        directory: Path,
        normalized: NormalizedFile,
        offsets: dict[str, int],
        budget: int,
        cold: bool,
        limits: TranscriptLimits,
    ) -> None:
        self._errors = errors
        self._limits = limits
        self._session_id = session_id
        self._directory = directory
        self._cold = cold
        self._budget = budget
        self.offsets = dict(offsets)
        self.hit_budget = False
        self.truncated = False
        self.budget_exhausted = False
        # The union of three sources, so a sidecar never falls out of consideration the
        # moment its main-file line scrolls out of the current read window.
        self._candidates = sorted(
            set(normalized.agent_id_by_tool_turn.values()) | set(normalized.discovered_agent_ids) | set(offsets)
        )

    def join(self) -> dict[str, list[str]]:
        """Every candidate's successfully-read lines, keyed by agent id in read order — a
        candidate not yet flushed to disk, or skipped under budget, contributes no entry."""
        lines_by_agent_id: dict[str, list[str]] = {}
        for agent_id in self._candidates:
            path = self._directory / f"agent-{agent_id}.jsonl"
            if not path.is_file():
                # Not yet flushed to disk — still recorded as a live candidate, so a
                # later call can find it once the file exists.
                self.offsets.setdefault(agent_id, 0)
                continue
            if self._budget <= 0:
                self._skip(agent_id, path)
                continue
            read = self._read(agent_id, path)
            if read is None:
                continue
            self.hit_budget = self.hit_budget or read.hit_budget
            self.truncated = self.truncated or read.truncated
            self.offsets[agent_id] = read.next_offset
            lines_by_agent_id[agent_id] = read.lines
        return lines_by_agent_id

    def _skip(self, agent_id: str, path: Path) -> None:
        if self._cold:
            # Flagged via `sidechain_truncated`, never the panel-facing `truncated`,
            # which reports main-file cuts only.
            self.budget_exhausted = True
            self._errors.budget_skipped(
                "sidecar transcript skipped: shared fan-out budget exhausted",
                session_id=self._session_id,
                agent_id=agent_id,
            )
        else:
            # Only a candidate with genuinely unread bytes makes this batch incomplete;
            # flagging one already read costs a no-op round trip.
            try:
                size = path.stat().st_size
                recorded = self.offsets.get(agent_id, 0)
                start = recorded if recorded <= size else 0
                if start < size:
                    self.hit_budget = True
            except OSError:
                pass
        # Recording it here, even at offset 0, is what keeps a budget-skipped sidecar
        # from falling out of `next_position` entirely.
        self.offsets.setdefault(agent_id, 0)

    def _read(self, agent_id: str, path: Path) -> FileRead | None:
        try:
            if self._cold:
                size = path.stat().st_size
                read = FileRead.cold(path, max_bytes=self._limits.max_file_bytes)
                self._budget -= min(size, self._limits.max_file_bytes)
            else:
                start = self.offsets.get(agent_id, 0)
                # Same past-EOF clamp as the main file, for the same reason.
                if start > path.stat().st_size:
                    start = 0
                read = FileRead.forward(
                    path, start_offset=start, budget=self._budget, full_width=self._limits.max_batch_bytes
                )
                self._budget -= read.next_offset - start
        except OSError as exc:
            # Recovered, not aborted: this sidecar is skipped, but the batch still
            # reports `available=True` — WARNING, not a boundary-failure ERROR.
            self._errors.from_io_recovered(
                exc, "sidecar transcript unreadable", session_id=self._session_id, agent_id=agent_id
            )
            return None
        return read


class ClaudeCodeTranscriptSource:
    """Locates and normalizes a session's transcript, plus its sidecars.

    ``projects_root`` and the read ``limits`` are constructor arguments (``bzh:dependency-injection``),
    resolved at the composition root, so this class is hermetic by construction."""

    def __init__(
        self,
        projects_root: str,
        error_factory: TranscriptErrorFactory,
        limits: TranscriptLimits = DEFAULT_TRANSCRIPT_LIMITS,
    ) -> None:
        self._projects_root = Path(projects_root)
        self._errors = error_factory
        self._limits = limits
        # Only an UNAMBIGUOUS resolution is cached — a sole match, or the one the
        # spawn-cwd hint selected. An mtime-fallback pick is never cached (a newer file
        # could legitimately appear later), so it is re-globbed on every call.
        self._resolved: OrderedDict[tuple[str, str | None], Path] = OrderedDict()

    def at_root(self, root: str | None) -> ClaudeCodeTranscriptSource:
        """Reconstitute a source at the invocation's recorded projects root; with none recorded, itself."""
        if not root:
            return self
        return ClaudeCodeTranscriptSource(root, self._errors, self._limits)

    @staticmethod
    def mangle_cwd(cwd: str) -> str:
        """Claude Code's project-directory name for the absolute spawn cwd ``cwd``.

        Undocumented third-party behavior, and lossy (``/a/b-c`` and ``/a-b/c`` mangle
        identically), so it is only ever the multi-match disambiguator."""
        return cwd.replace("/", "-")

    def turns_since(
        self, session_id: str, *, spawn_cwd: str | None, since: TranscriptPosition | None
    ) -> TranscriptBatch:
        path = self._resolve(session_id, spawn_cwd)
        if path is None:
            self._errors.not_found(session_id=session_id, projects_root=str(self._projects_root))
            return self._unavailable(session_id, "not_found")

        try:
            position = Position.of(since)
            # An offset past the current size would make the read's delta negative and
            # inflate the remaining budget; treated as any other corrupt hint.
            if position.main > path.stat().st_size:
                position = replace(position, main=0)
            batch = self._limits.max_batch_bytes
            if since is None:
                main_read = FileRead.cold(path, max_bytes=self._limits.max_file_bytes)
                # Spent purely as a gate on sidecar count — see `TranscriptLimits.max_batch_bytes`.
                remaining_budget = batch
            else:
                main_read = FileRead.forward(path, start_offset=position.main, budget=batch, full_width=batch)
                remaining_budget = batch - (main_read.next_offset - position.main)
        except OSError as exc:
            self._evict(session_id, spawn_cwd)
            self._errors.from_io(exc, f"transcript unreadable: {session_id}", session_id=session_id)
            return self._unavailable(session_id, "unreadable")

        normalized = NormalizedFile.of_lines(main_read.lines)
        sidecars = _SidecarJoin(
            self._errors,
            session_id=session_id,
            directory=path.parent / session_id / "subagents",
            normalized=normalized,
            offsets=position.sidecars,
            budget=remaining_budget,
            cold=since is None,
            limits=self._limits,
        )
        normalized = NormalizedFile.join_sidecars(normalized, sidecars.join())

        hit_budget = main_read.hit_budget or sidecars.hit_budget
        return TranscriptBatch(
            session_id=session_id,
            available=True,
            reason=None,
            turns=normalized.turns,
            unlinked_sidechains=normalized.unlinked_sidechains,
            next_position=Position(main=main_read.next_offset, sidecars=sidecars.offsets).token,
            complete=True if since is None else not hit_budget,
            truncated=main_read.truncated,
            sidechain_truncated=sidecars.budget_exhausted or sidecars.truncated,
            normalizer_version=NORMALIZER_VERSION,
            harness_version=normalized.harness_version,
            late_tool_outputs=normalized.late_tool_outputs,
            agent_tool_use_ids=normalized.agent_tool_use_ids,
        )

    def read_raw_lines(
        self,
        session_id: str,
        *,
        spawn_cwd: str | None,
        start: TranscriptPosition | None = None,
        end: TranscriptPosition | None = None,
    ) -> list[str]:
        path = self._resolve(session_id, spawn_cwd)
        if path is None:
            return []
        try:
            if start is None and end is None:
                # start-of-file -> current tail, preserving the pre-range whole-session read
                # (the envelope-less usage fallback's own historical call shape).
                return FileRead.cold(path, max_bytes=self._limits.max_file_bytes).lines
            size = path.stat().st_size
            begin = Position.of(start).main
            if begin > size:
                # A truncated/rotated transcript's start is unreadable, not "start over" —
                # unlike `turns_since`'s own clamp, this read has no budget bounding a reread from 0.
                return []
            stop = Position.of(end).main if end is not None else size
            stop = min(max(stop, begin), size)
            return FileRead.forward(
                path, start_offset=begin, budget=stop - begin, full_width=self._limits.max_batch_bytes
            ).lines
        except OSError as exc:
            self._evict(session_id, spawn_cwd)
            # Recovered, not a boundary failure: an empty reply reads as "no signal".
            self._errors.from_io_recovered(exc, f"transcript unreadable: {session_id}", session_id=session_id)
            return []

    def tail_position(self, session_id: str, *, spawn_cwd: str | None) -> TranscriptPosition | None:
        path = self._resolve(session_id, spawn_cwd)
        if path is None:
            return None
        try:
            # Newline-aligned like every `turns_since` `next_position` — reusing
            # `FileRead.cold`'s own tail-seek holds back a trailing partial line.
            main = FileRead.cold(path, max_bytes=self._limits.max_file_bytes).next_offset
        except OSError as exc:
            self._evict(session_id, spawn_cwd)
            self._errors.from_io_recovered(exc, f"transcript unreadable: {session_id}", session_id=session_id)
            return None
        return Position(main=main, sidecars={}).token

    def size_bytes(self, session_id: str, *, spawn_cwd: str | None) -> int | None:
        """``stat().st_size`` on the located transcript, or ``None`` when there is none.

        Deliberately a ``stat``, not a read: this is the file that has grown too large to keep
        resuming into. Subagent sidecars are excluded for the same reason
        :meth:`context_tokens` excludes them — a resume re-reads neither."""
        path = self._resolve(session_id, spawn_cwd)
        if path is None:
            return None
        try:
            return path.stat().st_size
        except OSError as exc:
            self._evict(session_id, spawn_cwd)
            # Recovered, not a boundary failure — see `read_raw_lines` above.
            self._errors.from_io_recovered(exc, f"transcript unreadable: {session_id}", session_id=session_id)
            return None

    def context_tokens(self, session_id: str, *, spawn_cwd: str | None) -> int | None:
        """The last **main-chain** turn's :attr:`TranscriptEntry.context_tokens`, or ``None``.

        Subagents are excluded because a subagent's context never returns to the parent — only
        its closing report does — so counting it overstates what a resume pays for."""
        path = self._resolve(session_id, spawn_cwd)
        if path is None:
            self._errors.not_found(session_id=session_id, projects_root=str(self._projects_root))
            return None
        try:
            size = path.stat().st_size
            # Bounded by the per-file read cap, not by file size: a newest measurable
            # turn beyond it reads as unmeasurable, which the seam already models.
            ceiling = min(size, self._limits.max_file_bytes)
            window = min(self._limits.context_tail_bytes, ceiling)
            while True:
                tokens = self._newest_context_tokens(path, size=size, window=window)
                if tokens is not None or window >= ceiling:
                    return tokens
                window = min(window * _CONTEXT_WIDEN, ceiling)
        except OSError as exc:
            self._evict(session_id, spawn_cwd)
            # Recovered, not a boundary failure — see `read_raw_lines` above.
            self._errors.from_io_recovered(exc, f"transcript unreadable: {session_id}", session_id=session_id)
            return None

    @staticmethod
    def _newest_context_tokens(path: Path, *, size: int, window: int) -> int | None:
        """The last ``window`` bytes scanned backward for the newest usage-bearing main turn —
        bounded, so a five-megabyte transcript costs one small read instead of a full parse."""
        begin = max(0, size - window)
        with path.open("rb") as f:
            f.seek(begin)
            raw = f.read()
        lines = raw.decode("utf-8", errors="replace").splitlines()
        if begin and lines:
            lines = lines[1:]  # a mid-file seek can land mid-line — drop the fragment
        # A record measuring nothing yields None (an API-error turn's all-zero `usage`, which
        # 1.3% of real sessions END on), so the walk continues rather than accepting it.
        for record in reversed(TranscriptEntry.parse(lines)):
            # `is_sidechain` is the pre-sidecar shape's marker: current Claude Code writes a
            # subagent to its own file under `<session>/subagents/`, which this never opens.
            if record.type != "assistant" or record.is_sidechain:
                continue
            tokens = record.context_tokens
            if tokens is not None:
                return tokens
        return None

    def _resolve(self, session_id: str, spawn_cwd: str | None) -> Path | None:
        """The session's transcript file — cached when the earlier resolution was
        unambiguous, else re-globbed. ``None`` when no match exists, or when the mtime
        tie-break's own ``stat()`` loses a race against a file removed after the glob."""
        key = (session_id, spawn_cwd)
        cached = self._resolved.get(key)
        if cached is not None:
            self._resolved.move_to_end(key)
            return cached
        matches = self._matches(session_id)
        if not matches:
            return None
        try:
            path, cacheable = self._locate(matches, spawn_cwd)
        except OSError:
            return None
        if cacheable:
            self._cache_path(key, path)
        return path

    def _cache_path(self, key: tuple[str, str | None], path: Path) -> None:
        self._resolved[key] = path
        self._resolved.move_to_end(key)
        if len(self._resolved) > _RESOLVED_PATH_CACHE_MAX_ENTRIES:
            self._resolved.popitem(last=False)

    def _evict(self, session_id: str, spawn_cwd: str | None) -> None:
        """Drop a cached resolution after a read against it failed — a moved or
        rotated-away file re-resolves on this session's next call, rather than staying
        wedged on a path that no longer works."""
        self._resolved.pop((session_id, spawn_cwd), None)

    def _matches(self, session_id: str) -> list[Path]:
        return sorted(self._projects_root.glob(f"*/{session_id}.jsonl"))

    @classmethod
    def _locate(cls, matches: list[Path], spawn_cwd: str | None) -> tuple[Path, bool]:
        """The session's file: the sole match, else the spawn-cwd hint, else newest by mtime —
        paired with whether the pick is cacheable: unambiguous (a sole match agreeing with the
        hint when one is given, or the hint's own match), never a sole match disagreeing with
        the hint or an mtime fallback, since a newer or better-matching file could legitimately
        appear later."""
        if len(matches) == 1:
            match = matches[0]
            return match, spawn_cwd is None or match.parent.name == cls.mangle_cwd(spawn_cwd)
        if spawn_cwd:
            wanted = cls.mangle_cwd(spawn_cwd)
            for match in matches:
                if match.parent.name == wanted:
                    return match, True
        return max(matches, key=lambda p: p.stat().st_mtime), False

    @staticmethod
    def _unavailable(session_id: str, reason: TranscriptReadReason) -> TranscriptBatch:
        return TranscriptBatch(
            session_id=session_id,
            available=False,
            reason=reason,
            turns=[],
            unlinked_sidechains=[],
            next_position=None,
            complete=True,
            truncated=False,
            sidechain_truncated=False,
            normalizer_version=NORMALIZER_VERSION,
            harness_version=None,
        )


# Typecheck-time conformance sentinel (`blizzard-context:/exemplars/python/`): the
# return is rejected if this class drifts from the Protocol.
_harness_transcript_source_conforms: type[IHarnessTranscriptSource] = ClaudeCodeTranscriptSource
