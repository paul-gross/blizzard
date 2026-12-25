"""Checking each person signed in to the host's pages with the hub again, behind the page.

The host's store holds, for each person, when the hub last confirmed them and with which verbs, and when it last refused
them (:class:`SignInRecord`); a sign-in counts as a confirmation. :class:`SignInChecks` judges one session against that
record by the time since the last confirmation, asks the hub (:class:`ISignInConfirmer`) when it is due, and records the
answer:

- under :data:`FRESH` the session is served;
- from :data:`FRESH` to :data:`ASK_FIRST` it is served and the hub is asked behind the page, once however many requests;
- from :data:`ASK_FIRST`, or with nothing recorded, the hub is asked first.

A confirmation replaces the verbs held; ``sign-in-ended`` ends every session the person began before it, and a refused
credential every session on the host, for good. A hub without the route leaves sessions as they are. Without an answer
the last verbs serve until :data:`GRACE` after the last confirmation, and nothing after; the ask is not repeated for
:data:`RETRY` for anyone on the host, and until the hub answers again later asks go out behind the page, so only the
requests waiting on an outage's first ask are held. While an outage stands the hub is asked again every :data:`RETRY`
with or without traffic, so the outage ends soon after the hub is back. Every instant is read off the injected clock
(``bzh:injected-clock``)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model

_log = get_logger("winter_fleet.runner.auth")

#: Under this long since the last confirmation, a session is served without asking.
FRESH = timedelta(minutes=10)
#: From this long since the last confirmation, the hub is asked before a session is served.
ASK_FIRST = timedelta(minutes=15)
#: While the hub cannot answer, the last verbs serve until this long after the last confirmation.
GRACE = timedelta(hours=1)
#: An ask without an answer is not repeated for this long, for anyone on the host.
RETRY = timedelta(seconds=30)

#: The record a refused credential writes: every session on the host it was refused before ends.
EVERYONE = "*"


@domain_model
@dataclass(frozen=True)
class SignInRecord:
    """What the host holds for one person — ``user_id`` the hub's id, or :data:`EVERYONE` — when the hub last confirmed
    them and with which role and verbs, and when it last refused them; each ``None`` before the first."""

    user_id: str
    confirmed_at: datetime | None = None
    role: str | None = None
    verbs: tuple[str, ...] | None = None
    refused_at: datetime | None = None

    def ends(self, issued_at: datetime) -> bool:
        """Whether a session begun at ``issued_at`` was begun before this record's refusal."""
        return self.refused_at is not None and issued_at <= self.refused_at


class ISignInRecords(Protocol):
    """The host's durable record of each person's confirmations and refusals, so a restart forgets neither."""

    def record(self, user_id: str) -> SignInRecord:
        """What is held for ``user_id``: an empty record when nothing is."""
        ...

    def confirm(self, user_id: str, *, at: datetime, role: str, verbs: tuple[str, ...] | None) -> None:
        """Record that the hub confirmed ``user_id`` at ``at`` with ``role`` and ``verbs``, keeping any refusal."""
        ...

    def refuse(self, user_id: str, *, at: datetime) -> None:
        """Record that the hub refused ``user_id`` — or, as :data:`EVERYONE`, the host's credential — at ``at``."""
        ...


@domain_model
@dataclass(frozen=True)
class Confirmed:
    """The hub's ``200``: the person may still be signed in here, with this role and these verbs."""

    role: str
    verbs: tuple[str, ...]


class Unconfirmed(StrEnum):
    """Every other outcome of an ask."""

    #: ``403 sign-in-ended``: the person may no longer be signed in here.
    SIGN_IN_ENDED = "sign_in_ended"
    #: ``401``, or another ``403``: the credential asking is refused — revoked, or its runner or host retired.
    CREDENTIAL_REFUSED = "credential_refused"
    #: ``404``: the hub predates the route.
    NO_ROUTE = "no_route"
    #: Anything else, or nothing at all.
    NO_ANSWER = "no_answer"
    #: The host holds no credential to ask with, so it does not ask.
    NO_CREDENTIAL = "no_credential"


class ISignInConfirmer(Protocol):
    """``POST /api/fleet/sign-ins/confirm`` under the host's credential."""

    def confirm(self, user_id: str) -> Confirmed | Unconfirmed: ...


class IBackground(Protocol):
    """Where an ask made behind the page runs."""

    def submit(self, task: Callable[[], None]) -> None: ...

    def later(self, delay: timedelta, task: Callable[[], None]) -> None:
        """Run ``task`` once, ``delay`` from now."""
        ...


class ThreadBackground:
    """Each task on a daemon thread of its own: an ask behind the page holds up no request."""

    def submit(self, task: Callable[[], None]) -> None:
        threading.Thread(target=task, name="sign-in-check", daemon=True).start()

    def later(self, delay: timedelta, task: Callable[[], None]) -> None:
        timer = threading.Timer(delay.total_seconds(), task)
        timer.name = "sign-in-retest"
        timer.daemon = True
        timer.start()


_thread_background_conforms: type[IBackground] = ThreadBackground


class Standing(StrEnum):
    """A judged session that is not served with a held confirmation."""

    #: Served as its cookie says, as before sessions were checked: no ``sub``, a hub without the route, or no
    #: credential to ask with.
    AS_ISSUED = "as_issued"
    #: Refused for good: the hub refused the person, or the host's credential, after the session began.
    ENDED = "ended"
    #: Not served until the hub answers: it cannot be reached, and nothing confirmed the person within the grace.
    UNCONFIRMED = "unconfirmed"


@domain_model
@dataclass(frozen=True)
class Held:
    """A session served with the role and verbs the hub last confirmed for its person."""

    role: str | None
    verbs: tuple[str, ...] | None


type Judgement = Held | Standing


class IHubAnswers(Protocol):
    """When the hub last answered the host otherwise than through a sign-in check — its latest answered report."""

    def answered_at(self) -> datetime | None: ...


class NoHubAnswers:
    """:class:`IHubAnswers` on a host that makes no reports of its own."""

    def answered_at(self) -> datetime | None:
        return None


class SignInChecks:
    """The host's one judge of its signed-in people, shared by every request and stream it serves."""

    def __init__(
        self,
        records: ISignInRecords,
        confirmer: ISignInConfirmer,
        clock: IClock,
        background: IBackground,
        answers: IHubAnswers | None = None,
    ) -> None:
        self._records = records
        self._answers = answers or NoHubAnswers()
        self._confirmer = confirmer
        self._clock = clock
        self._background = background
        self._lock = threading.Lock()
        #: Each person's ask in flight, set once it is answered or not.
        self._asking: dict[str, threading.Event] = {}
        #: When the latest ask went unanswered, while none has been answered since.
        self._unanswered_at: datetime | None = None
        #: Not before this is a further ask made, after one without an answer.
        self._next_ask: datetime | None = None
        #: Whether a re-test of the hub is waiting on its timer; at most one does.
        self._retest_waiting = False
        #: Until this, the hub predates the route and sessions are served as issued.
        self._no_route_until: datetime | None = None

    def signed_in(self, user_id: str, *, role: str, verbs: tuple[str, ...] | None) -> None:
        """Record a sign-in, which counts as a confirmation."""
        self._records.confirm(user_id, at=self._clock.now(), role=role, verbs=verbs)
        self._end_outage()

    def judge(self, user_id: str | None, issued_at: datetime) -> Judgement:
        """Whether a session of ``user_id`` begun at ``issued_at`` is served now, asking the hub first when due."""
        if user_id is None:
            return Standing.AS_ISSUED
        settled = self._settled(user_id, issued_at)
        if settled is not None:
            return settled
        record = self._records.record(user_id)
        now = self._clock.now()
        age = now - record.confirmed_at if record.confirmed_at is not None else None
        if age is not None and age < FRESH:
            return _held(record)
        if age is not None and age < ASK_FIRST:
            self._ask_behind(user_id)
            return _held(record)
        if self._in_outage():
            self._ask_behind(user_id)
            return _from_records(record, now)
        answer = self._ask_first(user_id)
        settled = self._settled(user_id, issued_at)
        if settled is not None:
            return settled
        record = self._records.record(user_id)
        if answer is Unconfirmed.NO_CREDENTIAL:
            return Standing.AS_ISSUED
        if isinstance(answer, Confirmed):
            return _held(record)
        return _from_records(record, self._clock.now())

    def _settled(self, user_id: str, issued_at: datetime) -> Standing | None:
        """A judgement no confirmation can change: refused for good, or a hub without the route."""
        if self._records.record(user_id).ends(issued_at) or self._records.record(EVERYONE).ends(issued_at):
            return Standing.ENDED
        with self._lock:
            no_route = self._no_route_until is not None and self._clock.now() < self._no_route_until
        return Standing.AS_ISSUED if no_route else None

    def _in_outage(self) -> bool:
        """Whether the hub is in an outage: an ask went unanswered and nothing has shown the hub answering since."""
        answered = self._answers.answered_at()
        with self._lock:
            unanswered = self._unanswered_at
            if unanswered is None:
                return False
            if answered is not None and answered > unanswered:
                self._unanswered_at = None
                self._next_ask = None
                return False
            return True

    def _end_outage(self) -> None:
        with self._lock:
            self._unanswered_at = None
            self._next_ask = None

    def _retest_later(self, user_id: str, delay: timedelta) -> None:
        """Re-test the hub ``delay`` from now, unless a re-test is waiting already."""
        with self._lock:
            if self._retest_waiting:
                return
            self._retest_waiting = True
        self._background.later(delay, lambda: self._retest(user_id))

    def _retest(self, user_id: str) -> None:
        """Ask about ``user_id`` again if the outage still stands; an ask without an answer arranges the next."""
        with self._lock:
            self._retest_waiting = False
        if not self._in_outage():
            return
        with self._lock:
            wait = self._next_ask - self._clock.now() if self._next_ask is not None else timedelta(0)
            if wait <= timedelta(0):
                if user_id in self._asking:
                    return
                done = self._asking[user_id] = threading.Event()
            else:
                done = None
        if done is None:
            self._retest_later(user_id, wait)
        else:
            self._ask(user_id, done)

    def _ask_behind(self, user_id: str) -> None:
        """Ask about ``user_id`` behind the page, unless an ask about them is in flight or a recent one went
        unanswered."""
        with self._lock:
            if user_id in self._asking or not self._due():
                return
            done = self._asking[user_id] = threading.Event()

        def task() -> None:
            self._ask(user_id, done)

        self._background.submit(task)

    def _ask_first(self, user_id: str) -> Confirmed | Unconfirmed | None:
        """Ask about ``user_id`` and wait for the answer — or for the ask already in flight about them, whose answer
        is then read from the record (``None``)."""
        with self._lock:
            waiting = self._asking.get(user_id)
            if waiting is None and self._due():
                done = self._asking[user_id] = threading.Event()
                waiting = None
            elif waiting is None:
                return Unconfirmed.NO_ANSWER
            else:
                done = None
        if done is not None:
            return self._ask(user_id, done)
        assert waiting is not None
        waiting.wait()
        return None

    def _due(self) -> bool:
        return self._next_ask is None or self._clock.now() >= self._next_ask

    def _ask(self, user_id: str, done: threading.Event) -> Confirmed | Unconfirmed:
        try:
            answer = self._confirmer.confirm(user_id)
            self._take(user_id, answer)
            return answer
        except Exception:
            _log.exception("sign-in check failed", user_id=user_id)
            self._take(user_id, Unconfirmed.NO_ANSWER)
            return Unconfirmed.NO_ANSWER
        finally:
            with self._lock:
                self._asking.pop(user_id, None)
            done.set()

    def _take(self, user_id: str, answer: Confirmed | Unconfirmed) -> None:
        now = self._clock.now()
        match answer:
            case Confirmed(role=role, verbs=verbs):
                _log.info("hub confirmed a sign-in", user_id=user_id)
                self._records.confirm(user_id, at=now, role=role, verbs=verbs)
            case Unconfirmed.SIGN_IN_ENDED:
                _log.info("hub ended a sign-in", user_id=user_id)
                self._records.refuse(user_id, at=now)
            case Unconfirmed.CREDENTIAL_REFUSED:
                _log.warning("hub refused the host's credential; every sign-in on the host ends")
                self._records.refuse(EVERYONE, at=now)
            case Unconfirmed.NO_ROUTE:
                with self._lock:
                    self._no_route_until = now + ASK_FIRST
            case Unconfirmed.NO_CREDENTIAL:
                pass  # nothing to re-test the hub with, so no outage is held
            case Unconfirmed.NO_ANSWER:
                _log.warning("hub did not answer a sign-in check", user_id=user_id)
                with self._lock:
                    self._unanswered_at = now
                    self._next_ask = now + RETRY
                self._retest_later(user_id, RETRY)
                return
        self._end_outage()


def _held(record: SignInRecord) -> Held:
    return Held(role=record.role, verbs=record.verbs)


def _from_records(record: SignInRecord, now: datetime) -> Judgement:
    """The judgement while the hub cannot answer: the last confirmation serves until :data:`GRACE` after it."""
    if record.confirmed_at is not None and now - record.confirmed_at < GRACE:
        return _held(record)
    return Standing.UNCONFIRMED


def sign_in_background() -> IBackground:
    return ThreadBackground()


def sign_in_checks(
    records: ISignInRecords, confirmer: ISignInConfirmer, clock: IClock, background: IBackground, answers: IHubAnswers
) -> SignInChecks | None:
    """The host's one judge of its signed-in people, shared by every request and live stream."""
    return SignInChecks(records, confirmer, clock, background, answers)
