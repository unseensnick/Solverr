import hashlib
import logging
import os
import threading
import weakref
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, List, Optional, Tuple
from uuid import uuid1

import config
import geo


@dataclass
class Session:
    session_id: str
    # What the engine keeps alive for this session: a Selenium WebDriver on the
    # Chrome side, a Camoufox context on the stealth side. The store never looks
    # inside it; only the engine's own teardown does.
    payload: Any
    created_at: datetime
    last_used: datetime = field(default=None)  # type: ignore[assignment]
    # Requests currently solving on this driver. Guarded by SessionStore's
    # lock, and read by the reaper so it never quits a browser mid-request.
    in_use: int = 0
    # The client destroyed it while requests held it: the last one closes it.
    is_retired: bool = False
    # Its browser is closed or being closed, so nobody waiting may use it.
    is_discarded: bool = False
    # The proxy this session's browser actually exits through. Kept because the
    # /v1 contract puts the proxy on sessions.create and ignores it on every
    # later request, so the request that triggers a rebuild does not carry it.
    proxy: Optional[dict] = None
    # Held for the whole solve, so two requests naming one session take its
    # browser in turn. A browser has one page: driving it from two threads at
    # once navigates under the other request and can answer it with the wrong
    # page. The stealth engine had this on its context from the start; the
    # Chrome pool did not, and it is one rule, so it lives on the session.
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self):
        if self.last_used is None:
            self.last_used = self.created_at

    def lifetime(self) -> timedelta:
        return datetime.now() - self.created_at


# The proxy each session id was created with, shared by both engines' stores.
# A session's egress belongs to the id, not to the request that happens to name
# it next: clients set the proxy on sessions.create and omit it afterwards, and
# the same id legitimately exists in both pools after an engine fallback. Kept
# when a session is reaped, capped or expires, so the rebuild goes back out
# through the same exit instead of the server's own address; dropped only when
# the client destroys the session.
_PROXY_BY_ID: "OrderedDict[str, Optional[dict]]" = OrderedDict()
_PROXY_BY_ID_LOCK = threading.Lock()
# Session ids come from the client, so this is bounded: a client that invents
# ids and never destroys them evicts its own oldest entries rather than growing
# the map without limit.
_PROXY_MEMORY = 1024
# Every engine's store, so that a session whose browser is open is never the one
# forgotten: it would seem to have changed its proxy.
_STORES: "weakref.WeakSet[SessionStore]" = weakref.WeakSet()
# The proxy of requests on an id nothing is remembered about yet, as
# [proxy, requests]. The first one decides, also for those that come while its
# browser starts.
_ARRIVING: dict = {}

# Which ids had a proxy of their own, noted on disk as well: a restart loses the
# proxy, and the next request used to go out from the server's own address. One
# empty file each, named after a hash of the id: no proxy password is written to
# disk, nothing can be half written, and another Solverr sharing the folder
# cannot overwrite a note. Only an id nothing is remembered about needs it read.
_MARKS_KEPT = 10000
# Stands in for the folder where there is none.
_marks_without_folder: set = set()

# Told apart from "remembered as having no proxy": a session created without one
# must be rebuilt without one, not on whatever proxy the next request carries.
_UNKNOWN_SESSION = object()


# One lock per id being created, in either engine, with how many threads want it.
_CREATING: dict = {}
_CREATING_LOCK = threading.Lock()


@contextmanager
def creating(session_id: str, wait: Optional[float] = None):
    """Hold the right to create `session_id`, on every engine.

    A launch takes seconds. Two creations of one id used to launch a browser
    each, and on different engines both stayed, under the same id. Can be taken
    again by the thread that holds it. Raises after `wait` seconds without it.
    """
    with _CREATING_LOCK:
        entry = _CREATING.setdefault(session_id, [threading.RLock(), 0])
        entry[1] += 1
    try:
        if not entry[0].acquire(timeout=-1 if wait is None else max(0, wait)):
            raise Exception("Timed out waiting for session '%s' to start." % session_id)
        try:
            yield
        finally:
            entry[0].release()
    finally:
        with _CREATING_LOCK:
            entry[1] -= 1
            if not entry[1]:
                del _CREATING[session_id]


def _mark_of(session_id: str) -> str:
    return hashlib.sha256(session_id.encode("utf-8", "surrogatepass")).hexdigest()


def _is_marked(session_id: str) -> bool:
    """Whether the id is noted. Raises when the folder cannot tell."""
    mark, folder = _mark_of(session_id), config.session_marks_folder()
    if folder is None:
        return mark in _marks_without_folder
    try:
        os.stat(os.path.join(folder, mark))
    except FileNotFoundError:
        return False
    except OSError as e:
        raise Exception("Solverr cannot read %s (%s), which says which sessions had a proxy of their "
                        "own, so this request could go out from the server's own address. Make the "
                        "folder readable for the user Solverr runs as." % (folder, type(e).__name__)) from None
    return True


def _set_mark(session_id: str, marked: bool) -> bool:
    """Note whether an id has a proxy of its own, and return whether it had one.

    Raises when it has one and that cannot be noted: after a restart its next
    request would go out from the server's own address, and by then nothing is
    left that could tell. Never called with `_PROXY_BY_ID_LOCK` held, which every
    request on a session takes: a slow disk would hold them all up.
    """
    mark, folder = _mark_of(session_id), config.session_marks_folder()
    try:
        was_marked = _is_marked(session_id)
    except Exception as e:
        if marked:
            raise
        logging.warning("Could not note that a session has no proxy of its own: %s", e)
        return False
    if was_marked == marked:
        return was_marked
    if folder is None:
        (_marks_without_folder.add if marked else _marks_without_folder.discard)(mark)
        return was_marked
    path = os.path.join(folder, mark)
    if not marked:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass  # another Solverr removed it
        except OSError as e:
            logging.warning("Could not note that a session no longer has a proxy: %s", type(e).__name__)
        return was_marked
    try:
        os.makedirs(folder, exist_ok=True)
        with open(path, "a"):
            pass
    except OSError as e:
        raise Exception("Solverr cannot write to %s (%s), so after a restart it could not tell that "
                        "this session has a proxy of its own. Make that folder writable for the user "
                        "Solverr runs as, or set PROXY_URL instead." % (folder, type(e).__name__)) from None
    _drop_oldest(folder, mark)
    return was_marked


def _drop_oldest(folder: str, newest: str) -> None:
    """Keep the notes to their limit, dropping the ids least recently used first."""
    try:
        with os.scandir(folder) as found:
            noted = {entry.name: entry.stat().st_mtime for entry in found if entry.name != newest}
        with _PROXY_BY_ID_LOCK:
            used = {_mark_of(known): turn for turn, known in enumerate(_PROXY_BY_ID)}
        for mark in sorted(noted, key=lambda mark: (used.get(mark, -1), noted[mark]))[
                :max(0, len(noted) + 1 - _MARKS_KEPT)]:
            os.remove(os.path.join(folder, mark))
    except OSError:
        logging.debug("could not drop the oldest session notes", exc_info=True)


def is_same_proxy(one: Optional[dict], other: Optional[dict]) -> bool:
    """Whether two proxies are one exit, however each was written."""
    return one == other or geo.proxy_to_config(one) == geo.proxy_to_config(other)


def differs_from_session_proxy(session_id: str, proxy: Optional[dict]) -> bool:
    """Whether a proxy is asked for that an open session does not use."""
    return _is_own(proxy) and not is_same_proxy(proxy, proxy_for(session_id, None))


def _is_own(proxy: Optional[dict]) -> bool:
    """Whether a proxy is lost in a restart, unlike the configured one."""
    return bool(proxy) and not is_same_proxy(proxy, config.env_proxy())


def _remember_proxy(session_id: str, proxy: Optional[dict]) -> bool:
    """Tie a proxy to an id, and return whether the id was marked before.

    An id without one keeps a note it has: only `destroy` removes it, because
    another Solverr that shares the folder may have written it.
    """
    # Before the mark, which waits for the disk: a request naming the session
    # meanwhile must find this proxy.
    with _PROXY_BY_ID_LOCK:
        previous = _PROXY_BY_ID.pop(session_id, _UNKNOWN_SESSION)
        _PROXY_BY_ID[session_id] = proxy
    try:
        was_marked = _is_own(proxy) and _set_mark(session_id, True)
    except Exception:
        _put_back(session_id, previous)
        raise
    with _PROXY_BY_ID_LOCK:
        if len(_PROXY_BY_ID) > _PROXY_MEMORY:
            idle = [known for known in _PROXY_BY_ID if known != session_id
                    and not any(store.exists(known) for store in _STORES)]
            for known in idle[:len(_PROXY_BY_ID) - _PROXY_MEMORY]:
                del _PROXY_BY_ID[known]
    return was_marked


def _put_back(session_id: str, previous) -> None:
    with _PROXY_BY_ID_LOCK:
        if previous is _UNKNOWN_SESSION:
            _PROXY_BY_ID.pop(session_id, None)
        else:
            _PROXY_BY_ID[session_id] = previous


def _recall_proxy(session_id: str):
    """The proxy this id was created with, or ``_UNKNOWN_SESSION``.

    Reading counts as use: the cap evicts the least recently *used* id, so a
    session in daily service is never the one dropped, and the entry a rebuild
    depends on is still there when the rebuild comes.
    """
    with _PROXY_BY_ID_LOCK:
        if session_id not in _PROXY_BY_ID:
            return _UNKNOWN_SESSION
        _PROXY_BY_ID.move_to_end(session_id)
        return _PROXY_BY_ID[session_id]


def proxy_for(session_id: str, proxy: Optional[dict]) -> Optional[dict]:
    """The proxy a request naming this session goes out through.

    The session's own wins over whatever the request carries: /v1 ignores a
    request proxy when a session is named, so a request that rebuilds a reaped or
    expired session must not redirect its exit.
    """
    remembered = _recall_proxy(session_id)
    if remembered is not _UNKNOWN_SESSION:
        return remembered
    if not _is_own(proxy):
        if _is_marked(session_id):
            raise Exception("This session was created with a proxy Solverr no longer remembers, most "
                            "likely because it restarted. Call sessions.create with the proxy again, or "
                            "send the proxy with the request. To go on without one, call "
                            "sessions.destroy first.")
    return proxy


@contextmanager
def arriving(session_id: str, proxy: Optional[dict]):
    """The proxy of a request naming this session, the same for all that come at once.

    One that names no proxy joins the request that is starting the session. One
    that names another is refused: whose session it becomes is not settled yet,
    so it can neither be sent through its own proxy nor through the other.
    """
    proxy = proxy_for(session_id, proxy)
    with _PROXY_BY_ID_LOCK:
        entry = _ARRIVING.setdefault(session_id, [proxy, 0])
        entry[1] += 1
        # What is remembered was settled by a create or a request before.
        settled = _PROXY_BY_ID.get(session_id, entry[0])
    try:
        if _is_own(proxy) and not is_same_proxy(proxy, settled):
            raise Exception("Another request is starting session '%s' with another proxy, or with "
                            "none. Call sessions.create with the proxy first." % session_id)
        yield settled
    finally:
        with _PROXY_BY_ID_LOCK:
            entry[1] -= 1
            if not entry[1] and _ARRIVING.get(session_id) is entry:
                del _ARRIVING[session_id]


def _forget_proxy(session_id: str) -> bool:
    """Drop an id's proxy, and return whether the id was marked before."""
    # The note first: a request in between must still find the proxy.
    was_marked = _set_mark(session_id, False)
    with _PROXY_BY_ID_LOCK:
        _PROXY_BY_ID.pop(session_id, None)
    return was_marked


def destroy(session_id: str, stores) -> bool:
    """End a session in every store, and forget its proxy. False when none had it
    and nothing was noted about it from before a restart.

    Every store lets go before any browser closes, which takes seconds: a client
    creating the id again meanwhile would otherwise find the old one, or lose
    the proxy it just gave. A browser with a request on it closes after that.
    One still launching is waited for, or it would outlive the answer.
    """
    if not session_id:
        return False
    with creating(session_id, wait=config.stealth_start_timeout()):
        taken = [(store, store.take(session_id)) for store in stores]
        was_marked = _forget_proxy(session_id)
        with _PROXY_BY_ID_LOCK:
            _ARRIVING.pop(session_id, None)
    for store, session in taken:
        if session is not None:
            store.close(session)
    return was_marked or any(session is not None for _store, session in taken)


class SessionStore:
    """Creates, stores and reaps sessions for one engine.

    Every lifecycle rule lives here and is shared: idempotent creation, the
    in-use mark that keeps the reaper off a live browser, TTL expiry, idle
    reaping and the per-engine cap. The engine supplies only ``build`` (make the
    thing a session holds, given a proxy), ``teardown`` (close it) and
    ``is_alive`` (whether it can still take a request). Both
    engines had this written out separately, with the same expiry race in each.

    Thread-safe: the session dict is guarded by a lock because request threads
    (create/get/destroy) and the background reaper touch it concurrently.
    Teardown always runs OUTSIDE the lock so a slow close never blocks other
    session operations.
    """

    def __init__(self, build: Callable, teardown: Callable,
                 is_alive: Callable = lambda _payload: True):
        self.sessions = {}
        self._build = build
        self._teardown_payload = teardown
        self._is_alive = is_alive
        self._lock = threading.Lock()
        _STORES.add(self)

    def create(self, session_id: Optional[str] = None, proxy: Optional[dict] = None,
               claim: bool = False) -> Tuple[Session, bool]:
        """create creates new instance of WebDriver if necessary,
        assign defined (or newly generated) session_id to the instance
        and returns the session object. If a new session has been created
        second argument is set to True.

        Note: The function is idempotent, so in case if session_id
        already exists in the storage a new instance of WebDriver won't be created
        and existing session will be returned. Second argument defines if
        new session has been created (True) or an existing one was used (False).
        """
        session_id = session_id or str(uuid1())
        with creating(session_id):
            return self._create(session_id, proxy, claim)

    def _create(self, session_id: str, proxy: Optional[dict], claim: bool) -> Tuple[Session, bool]:
        with self._lock:
            existing = self.sessions.get(session_id)
            if existing is not None:
                # Claimed before the lock is released, never after. A session
                # handed back unclaimed is findable and idle for that instant,
                # which is long enough for the reaper or the cap to close its
                # browser before the caller can say it is using it.
                if claim:
                    self._claim(existing)
                return existing, False

        if not _is_own(proxy):
            # An idle session's browser may be gone, but the session keeps its proxy.
            proxy = proxy_for(session_id, proxy)
        # Remembered before the launch, which takes seconds: a request naming the
        # session meanwhile starts it too, and must start it on this proxy.
        previous = _recall_proxy(session_id)
        was_marked = _remember_proxy(session_id, proxy)
        try:
            # Outside the lock, because of those seconds.
            payload = self._build(proxy)
        except Exception:
            if _is_own(proxy):
                _set_mark(session_id, was_marked)
            _put_back(session_id, previous)
            raise
        session = Session(session_id, payload, datetime.now(), proxy=proxy)
        with self._lock:
            self.sessions[session_id] = session
            if claim:
                self._claim(session)
        # Others may have pushed it out during the launch.
        _put_back(session_id, proxy)
        return session, True

    def _claim(self, session: Session) -> None:
        """Mark a session in use. The caller must hold the lock."""
        session.last_used = datetime.now()
        session.in_use += 1

    def exists(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self.sessions

    def destroy(self, session_id: str) -> bool:
        """End a session kept in this store alone. False when it is not there."""
        return destroy(session_id, [self])

    def take(self, session_id: str) -> Optional[Session]:
        """Remove a session without closing its browser, which is the caller's to ``close``."""
        with self._lock:
            return self.sessions.pop(session_id, None)

    def close(self, session: Session) -> None:
        """Close the browser of a session already removed. Never raises.

        A request still on it finishes first, and ``end_use`` closes it then.
        """
        with self._lock:
            session.is_retired = True
            if session.in_use or session.is_discarded:
                return
        self._teardown(session)

    def discard(self, session: Session) -> None:
        """Close a session's browser at once, but keep the id's proxy.

        For a browser that can no longer be trusted (a solve that timed out with
        a command still in flight, say) rather than one the client is done with:
        the next request for this id rebuilds it, and rebuilds it on the same
        exit, which is what ``destroy`` deliberately forgets.
        """
        with self._lock:
            if session.is_discarded:
                return
            session.is_discarded = True
            # The id can belong to a newer session by now.
            if self.sessions.get(session.session_id) is session:
                del self.sessions[session.session_id]
        self._teardown(session)

    def borrow(self, session_id: str, ttl: Optional[timedelta], proxy: Optional[dict],
               time_left: Callable[[], float]) -> Tuple[Session, bool]:
        """`get`, plus the session's one browser to this request alone.

        Undone with ``give_back``. A browser that crashed, or that a request
        before this one had to close while this one waited for it, is replaced on
        the same proxy instead of failing every request that names the session.

        `proxy` is the one the session had when the request arrived. Deleted and
        created again since, the id can name a session with another exit, which
        this request must not leave through.
        """
        while True:
            session = None
            if proxy_for(session_id, proxy) == proxy:
                session, fresh = self.get(session_id, ttl, proxy, wait=time_left())
            if session is None or session.proxy != proxy:
                if session is not None:
                    self.end_use(session)
                raise Exception("Session '%s' was deleted and created again with another proxy "
                                "while this request was using it." % session_id)
            # Waiting counts against the request's share, like the launch does.
            if not session.lock.acquire(timeout=time_left()):
                self.end_use(session)
                raise Exception("Timed out waiting for session '%s' to be free." % session_id)
            if not session.is_discarded and (fresh or self._is_alive(session.payload)):
                return session, fresh
            logging.info("The browser of a session is gone; starting another (session_id=%s)",
                         session_id)
            self.discard(session)
            self.give_back(session)

    def give_back(self, session: Session) -> None:
        session.lock.release()
        self.end_use(session)

    def get(self, session_id: str, ttl: Optional[timedelta] = None,
            proxy: Optional[dict] = None, wait: Optional[float] = None) -> Tuple[Session, bool]:
        """Return the session **marked in use**, creating it if it isn't there.

        The caller owns the mark and must pass the session to ``end_use`` when it
        is done, which is what keeps the reaper and the cap off a live browser.
        Marking happens here rather than in the caller so nothing can evict the
        session between handing it out and the request starting on it.

        The proxy has to reach the create call below. Without it a session named
        by a request before it exists is born on a direct connection, which is
        silent: the browser still solves, just from the server's own address. A
        session that already exists keeps the proxy it was created with, which is
        what the rebuild below uses.

        `wait` bounds how long another launch of this id is waited for.
        """
        with creating(session_id, wait):
            return self._get(session_id, ttl, proxy)

    def _get(self, session_id: str, ttl: Optional[timedelta],
             proxy: Optional[dict]) -> Tuple[Session, bool]:
        proxy = proxy_for(session_id, proxy)

        # claim=True: the session comes back already marked, taken under the same
        # lock that found or stored it. Marking here instead left it findable and
        # idle for an instant, which the reaper or the cap can use to close its
        # browser before the caller ever says it is in use.
        session, fresh = self.create(session_id, proxy, claim=True)

        # A second acquisition is safe now, because the mark is held throughout:
        # nothing can evict this session, and in_use == 1 says this request is
        # its only holder, so replacing it cannot pull it out from under another.
        with self._lock:
            expired = (ttl is not None and not fresh
                       and session.lifetime() > ttl and session.in_use == 1)
            if expired:
                # Out of the pool while the lock is still held, so nothing can
                # find it between the decision and the browser closing.
                self.sessions.pop(session_id, None)

        if not expired:
            if ttl is not None and not fresh and session.lifetime() > ttl:
                logging.debug("session's lifetime has expired but a request is still on it, "
                              "so it is reused (session_id=%s)", session_id)
            return session, fresh

        logging.debug("session's lifetime has expired, so the session is recreated (session_id=%s)",
                      session_id)
        self._teardown(session)
        # The session's own proxy, not the caller's: this is a rebuild of an
        # existing session, and the request that triggered it carries no proxy.
        return self.create(session_id, session.proxy, claim=True)

    def end_use(self, session: Session) -> None:
        """Release the mark ``get`` took, so the session can be reaped again."""
        with self._lock:
            session.in_use = max(0, session.in_use - 1)
            # Idle time runs from when the session was last free, not from when
            # its last request started. Stamping only on claim meant a solve
            # that took three minutes left the session three minutes idle the
            # moment it returned, so the next reaper pass could close a browser
            # a request had just finished with.
            session.last_used = datetime.now()
            is_last = session.is_retired and not session.is_discarded and not session.in_use
        if is_last:
            self._teardown(session)

    def reap_idle(self, ttl: timedelta) -> List[str]:
        """Close and remove sessions idle longer than ``ttl``. Returns reaped ids."""
        if ttl is None or ttl.total_seconds() <= 0:
            return []
        now = datetime.now()
        with self._lock:
            # A session solving right now is not idle, whatever its timestamp
            # says: quitting the driver under it kills the request with an
            # "invalid session id" that the caller cannot do anything about.
            stale = [sid for sid, s in self.sessions.items()
                     if (now - s.last_used) > ttl and not s.in_use]
            popped = [self.sessions.pop(sid) for sid in stale]
        for session in popped:
            self._teardown(session)
        return [s.session_id for s in popped]

    def enforce_cap(self, max_sessions: int) -> List[str]:
        """Evict the oldest-idle sessions until at most ``max_sessions`` remain."""
        if max_sessions is None or max_sessions <= 0:
            return []
        with self._lock:
            if len(self.sessions) <= max_sessions:
                return []
            # Never evict a session mid-solve, for the reason above. The cap is
            # best-effort, so under full pressure this just evicts fewer.
            ordered = sorted((s for s in self.sessions.values() if not s.in_use),
                             key=lambda s: s.last_used)
            to_remove = ordered[: len(self.sessions) - max_sessions]
            for s in to_remove:
                self.sessions.pop(s.session_id, None)
        for session in to_remove:
            self._teardown(session)
        return [s.session_id for s in to_remove]

    def session_ids(self) -> List[str]:
        with self._lock:
            return list(self.sessions.keys())

    def _teardown(self, session: Session) -> None:
        try:
            self._teardown_payload(session.payload)
        except Exception:
            logging.debug("session teardown failed", exc_info=True)
