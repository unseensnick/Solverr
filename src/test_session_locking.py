"""Browser-free tests that one session's browser serves one request at a time.

A browser has one page. Two requests naming the same session used to drive the
same Chrome WebDriver at once, so one could navigate under the other and answer
it with the wrong page; the stealth engine had a lock on its context from the
start. The lock now lives on the session, so both engines follow the same rule.

Run: PYTHONPATH=src uv run --no-project python -m unittest test_session_locking
"""
import asyncio
import threading
import time
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from selenium.common import UnexpectedAlertPresentException

import flaresolverr_service as service
import sessions
import utils
from dtos import V1RequestBase
from engines import chrome_engine, stealth_engine
from engines.chrome_engine import ChromeEngine
from engines.stealth_engine import StealthEngine
from sessions import SessionStore


def setUpModule():
    # Inside the image the real folder exists, and these tests would write to it.
    chosen = patch.object(sessions.config, "session_marks_folder", lambda: None)
    chosen.start()
    unittest.addModuleCleanup(chosen.stop)


class _Overlap:
    """Records whether a second solve started before the first one ended."""

    def __init__(self):
        self.inside = 0
        self.finished = 0
        self.overlapped = False
        self.first_in = threading.Event()
        self.may_finish = threading.Event()

    def enter(self):
        self.inside += 1
        if self.inside > 1:
            self.overlapped = True
        if self.inside == 1:
            self.first_in.set()
            # Hold the browser until the second request has had its chance.
            self.may_finish.wait(2)
        self.inside -= 1
        self.finished += 1


def _chrome_engine(overlap):
    """(solve, patches) for the Chrome engine on one session.

    The patches are applied once, around both threads: unittest.mock is not
    thread safe, and patching inside each thread left the class patched for
    every test that ran afterwards.
    """
    store = SessionStore(build=lambda proxy=None: MagicMock(), teardown=lambda d: None)
    store.create("s")
    engine = ChromeEngine(sessions=store)
    patches = [patch.object(chrome_engine, "_apply_timezone", lambda *_a: None),
               patch.object(ChromeEngine, "_evil_logic", lambda *_a: overlap.enter())]
    return (lambda req: engine.solve(req, "GET", 5.0)), patches


def _stealth_engine(overlap):
    engine = StealthEngine.__new__(StealthEngine)
    engine._launch_budget = threading.local()
    engine._runtime = MagicMock()
    engine._runtime.run = lambda coro, timeout=None: (coro.close(), overlap.enter())[1]
    engine._sessions = SessionStore(build=lambda proxy=None: MagicMock(), teardown=lambda c: None)
    engine._sessions.create("s")
    return (lambda req: engine.solve(req, "GET", 5.0)), []


class OneRequestAtATime(unittest.TestCase):

    def assert_serialised(self, build):
        overlap = _Overlap()
        solve, patches = build(overlap)
        req = V1RequestBase({"url": "https://example-site.tld/", "session": "s"})

        with ExitStack() as stack:
            for each in patches:
                stack.enter_context(each)
            first = threading.Thread(target=solve, args=(req,))
            first.start()
            overlap.first_in.wait(2)
            second = threading.Thread(target=solve, args=(req,))
            second.start()
            second.join(0.5)
            overlap.may_finish.set()
            first.join(2)
            second.join(2)

        self.assertFalse(overlap.overlapped)
        self.assertEqual(overlap.finished, 2)

    def test_neither_engine_runs_two_requests_on_one_session_at_once(self):
        for name, build in (("chrome", _chrome_engine), ("stealth", _stealth_engine)):
            with self.subTest(engine=name):
                self.assert_serialised(build)


class TimedOutSessionBrowser(unittest.TestCase):
    """A solve stopped by the timeout leaves a browser nobody can trust.

    func_timeout stops the worker thread asynchronously, so the driver command
    it was running can still be in flight. Handing that browser to the next
    request is the thing the lock exists to prevent, so it is closed instead.
    """

    def solve_timing_out(self):
        store = SessionStore(build=lambda proxy=None: MagicMock(), teardown=lambda d: None)
        store.create("s", {"url": "http://residential:8080"})
        engine = ChromeEngine(sessions=store)
        req = V1RequestBase({"url": "https://example-site.tld/", "session": "s",
                             "proxy": {"url": "http://residential:8080"}})

        def timed_out(*_a, **_k):
            raise chrome_engine.FunctionTimedOut("stopped")

        with patch.object(chrome_engine, "_apply_timezone", lambda *_a: None), \
                patch.object(chrome_engine, "func_timeout", timed_out):
            try:
                engine.solve(req, "GET", 5.0)
            except Exception:
                pass
        return store

    def test_the_session_browser_is_closed(self):
        self.assertNotIn("s", self.solve_timing_out().sessions)

    def test_the_next_request_rebuilds_it_on_the_same_proxy(self):
        store = self.solve_timing_out()
        built = []
        store._build = lambda proxy=None: built.append(proxy) or MagicMock()

        store.get("s")

        self.assertEqual(built, [{"url": "http://residential:8080"}])


class WhoOwnsTheBrowser(unittest.TestCase):
    """Borrowing, crashing, timing out and destroying, one rule for both engines."""

    def setUp(self):
        sessions._PROXY_BY_ID.clear()
        sessions._marks_without_folder.clear()
        self.closed, self.dead, self.built = [], set(), []
        self.store = SessionStore(build=self.build, teardown=self.closed.append,
                                  is_alive=lambda payload: payload not in self.dead)

    def build(self, proxy=None):
        self.built.append(proxy)
        return "browser %d" % len(self.built)

    def borrow(self, seconds=2.0):
        # The controller settles the proxy like this before any engine runs.
        return self.store.borrow("s", None, sessions.proxy_for("s", None), lambda: seconds)

    def test_a_crashed_browser_is_replaced_on_the_same_proxy(self):
        self.store.create("s", {"url": "http://residential:8080"})
        self.dead.add("browser 1")

        session, _fresh = self.borrow()

        self.assertEqual((session.payload, self.closed), ("browser 2", ["browser 1"]))
        self.assertEqual(self.built, [{"url": "http://residential:8080"}] * 2)

    def waiting_while(self, act):
        """What a waiting request gets when `act` is done to the session before it."""
        self.store.create("s", {"url": "http://residential:8080"})
        first, _ = self.borrow()
        got = []
        waiter = threading.Thread(target=lambda: got.append(self.borrow()[0].payload))
        waiter.start()
        while first.in_use < 2:
            time.sleep(0.01)
        act(first)
        self.store.give_back(first)
        waiter.join(2)
        return got

    def test_a_waiting_request_never_gets_a_browser_that_was_closed(self):
        self.assertEqual(self.waiting_while(self.store.discard), ["browser 2"])
        self.assertEqual(self.closed, ["browser 1"])

    def test_a_waiting_request_keeps_the_proxy_of_a_session_destroyed_meanwhile(self):
        def destroy_and_time_out(session):
            self.store.destroy("s")
            self.store.discard(session)

        self.waiting_while(destroy_and_time_out)
        self.assertEqual(self.built, [{"url": "http://residential:8080"}] * 2)

    def test_a_destroyed_session_stays_open_for_the_request_already_waiting(self):
        self.assertEqual(self.waiting_while(lambda _session: self.store.destroy("s")), ["browser 1"])
        self.assertEqual(self.closed, [])

    def test_two_requests_starting_one_session_open_one_browser(self):
        def slow(proxy=None):
            time.sleep(0.1)
            return self.build(proxy)

        self.store._build = slow
        threads = [threading.Thread(target=lambda: self.store.give_back(self.borrow()[0]))
                   for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(2)
        self.assertEqual((len(self.built), self.closed), (1, []))

    def test_a_waiting_request_never_leaves_through_another_sessions_proxy(self):
        def replace(session):
            self.store.destroy("s")
            self.store.create("s", {"url": "http://another:1"})
            self.store.discard(session)

        refused = []
        with patch.object(threading, "excepthook", lambda args: refused.append(str(args.exc_value))):
            got = self.waiting_while(replace)
        self.assertEqual((got, len(refused)), ([], 1))
        self.assertIn("created again with another proxy", refused[0])

    def test_the_other_engine_opens_nothing_for_a_session_replaced_meanwhile(self):
        # The fallback after a destroy and a create: this pool has no such session.
        self.store.create("s", {"url": "http://another:1"})
        other = SessionStore(build=self.build, teardown=self.closed.append)
        with self.assertRaisesRegex(Exception, "created again with another proxy"):
            other.borrow("s", None, {"url": "http://residential:8080"}, lambda: 1)
        self.assertEqual(len(self.built), 1)

    def test_a_session_replaced_just_before_it_is_handed_out_is_refused(self):
        self.store.create("s", {"url": "http://another:1"})
        with patch.object(sessions, "proxy_for", lambda _id, proxy: proxy), \
                self.assertRaisesRegex(Exception, "created again with another proxy"):
            self.store.borrow("s", None, {"url": "http://residential:8080"}, lambda: 1)
        self.assertEqual(self.store.sessions["s"].in_use, 0)

    def launching(self, during):
        """Run `during` while session "s" is being launched on another thread."""
        started, may_finish = threading.Event(), threading.Event()

        def slow(proxy=None):
            started.set()
            may_finish.wait(2)
            return self.build(proxy)

        self.store._build = slow
        launch = threading.Thread(target=self.store.create, args=("s",))
        launch.start()
        started.wait(2)
        try:
            return during(may_finish)
        finally:
            may_finish.set()
            launch.join(2)

    def test_waiting_for_another_launch_counts_against_the_request(self):
        def ask(_may_finish):
            with self.assertRaisesRegex(Exception, "Timed out waiting for session 's'"):
                self.borrow(seconds=0.05)

        self.launching(ask)
        self.assertEqual(sessions._CREATING, {})

    def test_a_session_destroyed_while_it_launches_is_closed(self):
        def destroy(may_finish):
            threading.Timer(0.1, may_finish.set).start()
            return self.store.destroy("s")

        self.assertTrue(self.launching(destroy))
        self.assertEqual((self.closed, self.store.exists("s")), (["browser 1"], False))

    def test_a_dead_browser_of_a_session_being_destroyed_closes_once(self):
        session, _ = self.borrow()
        taken = self.store.take("s")
        self.store.discard(session)
        self.store.give_back(session)
        self.store.close(taken)
        self.assertEqual(self.closed, ["browser 1"])

    def test_discarding_leaves_a_newer_session_of_that_name_alone(self):
        first, _ = self.borrow()
        self.store.take("s")
        self.store.create("s")
        self.store.discard(first)
        self.assertTrue(self.store.exists("s"))

    def test_a_request_finishes_before_its_destroyed_session_closes(self):
        session, _ = self.borrow()
        self.assertTrue(self.store.destroy("s"))
        self.assertEqual((self.closed, self.store.exists("s")), ([], False))

        self.store.give_back(session)
        self.assertEqual(self.closed, ["browser 1"])

    def test_a_destroyed_session_that_timed_out_closes_once(self):
        session, _ = self.borrow()
        self.store.destroy("s")
        self.store.discard(session)
        self.store.give_back(session)
        self.assertEqual(self.closed, ["browser 1"])

    def test_a_request_that_waits_too_long_gives_its_claim_back(self):
        session, _ = self.borrow()
        with self.assertRaisesRegex(Exception, "Timed out waiting for session 's'"):
            self.borrow(seconds=0.05)
        self.assertEqual(session.in_use, 1)

    def test_one_id_created_on_both_engines_at_once_opens_once(self):
        launching, may_finish = threading.Event(), threading.Event()

        def slow(proxy=None):
            launching.set()
            may_finish.wait(2)
            return self.build(proxy)

        chrome = SessionStore(build=slow, teardown=self.closed.append)
        stealth = SimpleNamespace(
            name="stealth", exists=self.store.exists,
            create_session=lambda session_id, proxy: (session_id, self.store.create(session_id, proxy)[1]))
        answers = []

        def create(engine):
            answers.append(service.controller_v1_endpoint(V1RequestBase(
                {"cmd": "sessions.create", "session": "s", "engine": engine})).message)

        with patch.object(service, "SESSIONS_STORAGE", chrome), \
                patch.object(service, "STEALTH_ENGINE", stealth):
            threads = [threading.Thread(target=create, args=(name,)) for name in ("chrome", "stealth")]
            threads[0].start()
            launching.wait(2)
            threads[1].start()
            threads[1].join(0.2)
            may_finish.set()
            for thread in threads:
                thread.join(2)

        self.assertEqual(sorted(answers), ["Session already exists.", "Session created successfully."])
        self.assertEqual((len(self.built), sessions._CREATING), (1, {}))


class ClosingAndAskingChrome(unittest.TestCase):

    def test_a_window_that_will_not_close_does_not_leave_the_browser(self):
        driver = MagicMock()
        driver.close.side_effect = Exception("no such window")
        with patch.object(utils, "PLATFORM_VERSION", "nt"):
            utils.quit_driver(driver)
        driver.quit.assert_called_once()

    def test_what_counts_as_alive(self):
        hangs = threading.Event()
        for answer, alive in ((None, True), (Exception("tab crashed"), False),
                              (UnexpectedAlertPresentException("leave?"), True),
                              (lambda *_a: hangs.wait(1), False)):
            with self.subTest(answer=answer), patch.object(utils, "_ALIVE_SECONDS", 0.1):
                driver = MagicMock()
                driver.execute_cdp_cmd.side_effect = answer
                self.assertEqual(utils.is_driver_alive(driver), alive)
        hangs.set()

    def test_a_stealth_browser_or_page_that_is_gone_is_not_alive(self):
        engine = StealthEngine.__new__(StealthEngine)
        engine._runtime = SimpleNamespace(run=lambda coro, timeout: asyncio.run(coro))
        for is_closed, failure, alive in ((False, None, True), (True, None, False),
                                          (False, Exception("the pipe is closed"), False)):
            with self.subTest(is_closed=is_closed, failure=failure):
                ctx = SimpleNamespace(page=MagicMock(), context=MagicMock())
                ctx.page.is_closed.return_value = is_closed
                ctx.context.cookies = AsyncMock(side_effect=failure)
                self.assertEqual(engine._is_context_alive(ctx), alive)
