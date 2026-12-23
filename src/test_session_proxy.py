"""Browser-free tests for the proxy a session exits through.

A session's egress belongs to the session id, not to the request that happens to
name it next: clients set the proxy on sessions.create and the /v1 contract
ignores it on every later request. So every rebuild (TTL expiry, a reap, a cap
eviction, an engine fallback opening the id in the other pool) has to go back out
through the same proxy, or the browser silently solves from the server's own
address while still reporting success.

Run: PYTHONPATH=src uv run --no-project python -m unittest test_session_proxy
"""
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import flaresolverr_service
import sessions
from dtos import V1RequestBase
from engines import chrome_engine
from engines.chrome_engine import ChromeEngine
from engines.stealth_engine import StealthEngine
from sessions import SessionStore

PROXY = {"url": "http://residential:8080"}


def setUpModule():
    # Inside the image the real file exists, and these tests would write to it.
    chosen = patch.object(sessions.config, "session_marks_file", lambda: None)
    chosen.start()
    unittest.addModuleCleanup(chosen.stop)


class _Builder:
    """A build callable that records the proxy each launch was given."""

    def __init__(self):
        self.proxies = []

    def __call__(self, proxy=None):
        self.proxies.append(proxy)
        return MagicMock()


def store_with(builder) -> SessionStore:
    return SessionStore(build=builder, teardown=lambda payload: None)


class SessionProxy(unittest.TestCase):

    def setUp(self):
        sessions._PROXY_BY_ID.clear()
        sessions._marks = None

    def test_a_session_records_the_proxy_it_was_built_with(self):
        session, _ = store_with(_Builder()).create("s", PROXY)

        self.assertEqual(session.proxy, PROXY)

    def test_an_expired_session_is_rebuilt_on_its_own_proxy(self):
        builder = _Builder()
        store = store_with(builder)
        store.create("s", PROXY)

        store.get("s", ttl=timedelta(0), proxy=None)

        self.assertEqual(builder.proxies, [PROXY, PROXY])

    def test_a_reaped_session_is_rebuilt_on_its_own_proxy(self):
        builder = _Builder()
        store = store_with(builder)
        store.create("s", PROXY)
        store.sessions["s"].last_used = datetime.now() - timedelta(hours=2)
        store.reap_idle(timedelta(minutes=30))

        store.get("s", proxy=None)

        self.assertEqual(builder.proxies, [PROXY, PROXY])

    def test_a_session_the_cap_evicted_is_rebuilt_on_its_own_proxy(self):
        builder = _Builder()
        store = store_with(builder)
        store.create("s", PROXY)
        store.sessions["s"].last_used = datetime.now() - timedelta(hours=2)
        store.create("newer")
        store.enforce_cap(1)

        store.get("s", proxy=None)

        self.assertEqual(builder.proxies[-1], PROXY)

    def test_the_other_engine_pool_builds_the_same_id_on_that_proxy(self):
        chrome_builder, stealth_builder = _Builder(), _Builder()
        store_with(chrome_builder).create("s", PROXY)

        store_with(stealth_builder).get("s", proxy=None)

        self.assertEqual(stealth_builder.proxies, [PROXY])

    def test_a_request_proxy_does_not_redirect_an_existing_session(self):
        builder = _Builder()
        store = store_with(builder)
        store.create("s", PROXY)

        store.get("s", ttl=timedelta(0), proxy={"url": "http://someone-elses:1"})

        self.assertEqual(builder.proxies, [PROXY, PROXY])

    def test_an_unknown_session_is_born_on_the_proxy_the_request_carries(self):
        # The memory has never held this id, which is every request that names a
        # session before anything created one. "Nothing remembered" has to stay
        # distinct from "remembered as having no proxy", or the request's own
        # proxy is dropped and the browser solves from the server's address.
        builder = _Builder()

        store_with(builder).get("never-seen", proxy=PROXY)

        self.assertEqual(builder.proxies, [PROXY])

    def test_a_reaped_session_ignores_the_proxy_the_next_request_carries(self):
        builder = _Builder()
        store = store_with(builder)
        store.create("s", PROXY)
        store.sessions["s"].last_used = datetime.now() - timedelta(hours=2)
        store.reap_idle(timedelta(minutes=30))

        store.get("s", proxy={"url": "http://someone-elses:1"})

        self.assertEqual(builder.proxies, [PROXY, PROXY])

    def test_an_expired_session_rebuilds_on_the_proxy_the_session_holds(self):
        # With the memory gone (the cap drops an old id), the session object is
        # the only thing left that knows where this browser was exiting.
        builder = _Builder()
        store = store_with(builder)
        store.create("s", PROXY)
        sessions._PROXY_BY_ID.clear()

        store.get("s", ttl=timedelta(0), proxy={"url": "http://someone-elses:1"})

        self.assertEqual(builder.proxies, [PROXY, PROXY])

    def test_a_session_created_without_a_proxy_is_rebuilt_without_one(self):
        # "No proxy" is a choice the session was created with, so a later
        # request carrying one does not redirect it either.
        builder = _Builder()
        store = store_with(builder)
        store.create("s")
        store.sessions["s"].last_used = datetime.now() - timedelta(hours=2)
        store.reap_idle(timedelta(minutes=30))

        store.get("s", proxy={"url": "http://someone-elses:1"})

        self.assertEqual(builder.proxies, [None, None])

    def test_a_session_that_is_open_is_never_forgotten(self):
        store = store_with(_Builder())
        store.create("open", None)
        with patch.object(sessions, "_PROXY_MEMORY", 1):
            store.create("newer", None)
            store.create("newest", None)
        self.assertIsNone(sessions.proxy_for("open", PROXY))

    def test_first_requests_that_come_together_share_one_proxy(self):
        other = {"url": "http://someone-elses:1"}
        with sessions.arriving("s", PROXY) as first, sessions.arriving("s", other) as second:
            self.assertEqual((first, second), (PROXY, PROXY))
        with sessions.arriving("s", other) as later:
            self.assertEqual(later, other)

    def test_a_destroyed_session_does_not_pass_its_proxy_to_the_next(self):
        other = {"url": "http://someone-elses:1"}
        store = store_with(_Builder())
        with sessions.arriving("s", PROXY):
            store.create("s", PROXY)
            store.destroy("s")
            with sessions.arriving("s", other) as fresh:
                self.assertEqual(fresh, other)

    def test_destroying_a_session_forgets_its_proxy(self):
        builder = _Builder()
        store = store_with(builder)
        store.create("s", PROXY)
        store.destroy("s")

        store.get("s", proxy=None)

        self.assertEqual(builder.proxies, [PROXY, None])

    def test_creating_it_again_with_another_proxy_moves_the_session(self):
        builder = _Builder()
        store = store_with(builder)
        store.create("s", PROXY)
        store.destroy("s")

        store.create("s", {"url": "http://other:1"})

        self.assertEqual(builder.proxies[-1], {"url": "http://other:1"})


class DestroyedMidRequest(unittest.TestCase):

    def setUp(self):
        sessions._PROXY_BY_ID.clear()
        sessions._marks = None

    def test_the_request_carries_on_with_the_proxy_of_the_session_it_got(self):
        # The id can be destroyed, and its proxy forgotten, right after.
        for engine in (ChromeEngine(sessions=None), StealthEngine.__new__(StealthEngine)):
            with self.subTest(engine=engine.name):
                engine._launch_budget = engine._runtime = MagicMock()
                engine._sessions = MagicMock()
                engine._sessions.borrow.return_value = (MagicMock(proxy=PROXY), False)
                req = V1RequestBase({"url": "https://example-site.tld/", "session": "s"})
                engine._runtime.run.side_effect = Exception("stop")
                with patch.object(chrome_engine, "_apply_timezone", side_effect=Exception("stop")), \
                        patch.object(StealthEngine, "_do_solve", MagicMock()), \
                        self.assertRaises(Exception):
                    engine.solve(req, "GET", 10)
                self.assertEqual(req.proxy, PROXY)

    def test_a_session_made_again_while_the_old_browser_closes_keeps_its_proxy(self):
        def close(_payload):
            chrome.create("s", PROXY)

        chrome = SessionStore(build=_Builder(), teardown=close)
        stealth = store_with(_Builder())
        chrome.create("s", PROXY)
        sessions.destroy("s", [chrome, stealth])

        self.assertEqual(sessions.proxy_for("s", None), PROXY)

    def test_every_pool_lets_go_before_any_browser_closes(self):
        seen = []
        stealth = store_with(_Builder())
        chrome = SessionStore(build=_Builder(), teardown=lambda _p: seen.append(stealth.exists("s")))
        chrome.create("s", PROXY)
        stealth.create("s", PROXY)

        self.assertTrue(sessions.destroy("s", [chrome, stealth]))
        self.assertEqual(seen, [False])

    def test_a_session_still_launching_already_has_its_proxy(self):
        seen = []
        store = SessionStore(build=lambda _proxy: seen.append(sessions.proxy_for("s", None)),
                             teardown=lambda _p: None)
        store.create("s", PROXY)
        self.assertEqual(seen, [PROXY])

    def test_a_failed_launch_leaves_the_remembered_proxy_as_it_was(self):
        def fail(_proxy):
            raise RuntimeError("no browser")

        for before in (None, PROXY):
            with self.subTest(before=before):
                sessions._PROXY_BY_ID.clear()
                sessions._marks = None
                if before:
                    sessions._remember_proxy("s", before)
                with self.assertRaises(RuntimeError):
                    SessionStore(build=fail, teardown=None).create("s", {"url": "http://other:1"})
                self.assertEqual(sessions.proxy_for("s", None), before)

    def test_the_fallback_still_goes_out_through_the_session_proxy(self):
        store = store_with(_Builder())
        store.create("s", PROXY)
        used = []

        class Engine:
            name = "chrome"
            presses_checkbox_unaided = True

            def solve(self, req, _method, _timeout):
                used.append(sessions.proxy_for(req.session, req.proxy))
                store.destroy("s")
                raise Exception("invalid session id")

        req = V1RequestBase({"cmd": "request.get", "url": "https://example-site.tld/",
                             "session": "s", "maxTimeout": 60000})
        with patch.object(flaresolverr_service, "_engine_plan", lambda _r: [Engine(), Engine()]), \
                self.assertRaises(Exception):
            flaresolverr_service._resolve_challenge(req, "GET")

        self.assertEqual(used, [PROXY, PROXY])


class AfterARestart(unittest.TestCase):
    """The proxy itself is gone by then, login included, so what is kept says only that there was one."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = os.path.join(folder.name, "sessions")
        self.addCleanup(self.restart)
        chosen = patch.object(sessions.config, "session_marks_file", lambda: self.file)
        chosen.start()
        self.addCleanup(chosen.stop)
        self.restart()
        self.builder = _Builder()
        self.store = store_with(self.builder)

    @staticmethod
    def restart():
        sessions._PROXY_BY_ID.clear()
        sessions._marks, sessions._marks_are_kept = None, True

    def test_a_session_that_had_a_proxy_is_refused_instead_of_going_direct(self):
        self.store.create("s", PROXY)
        self.restart()
        with patch.dict(os.environ, {"PROXY_URL": "http://env:1"}):
            for proxy in (None, {"url": "http://env:1"}):
                with self.subTest(proxy=proxy), self.assertRaisesRegex(Exception, "sessions.create"):
                    store_with(self.builder).get("s", proxy=proxy)
        self.assertEqual(self.builder.proxies, [PROXY])

    def test_a_request_that_brings_the_proxy_carries_on(self):
        self.store.create("s", PROXY)
        self.restart()
        store_with(self.builder).get("s", proxy=PROXY)
        self.assertEqual(self.builder.proxies, [PROXY, PROXY])

    def test_creating_or_destroying_the_session_settles_it(self):
        for settle in (lambda store: store.create("s", None), lambda store: store.destroy("s")):
            with self.subTest():
                store_with(self.builder).create("s", PROXY)
                self.restart()
                settle(store_with(self.builder))
                self.restart()
                self.assertIsNone(sessions.proxy_for("s", None))

    def test_a_session_on_the_configured_proxy_needs_no_mark(self):
        with patch.dict(os.environ, {"PROXY_URL": PROXY["url"]}):
            self.store.create("s", PROXY)
        self.restart()
        self.assertIsNone(sessions.proxy_for("s", None))

    def test_a_session_pushed_out_of_memory_is_refused_too(self):
        self.store.create("s", PROXY)
        self.store.close(self.store.take("s"))
        with patch.object(sessions, "_PROXY_MEMORY", 1):
            self.store.create("other", None)
        with self.assertRaises(Exception):
            sessions.proxy_for("s", None)

    def test_a_failed_rebuild_keeps_the_mark(self):
        self.store.create("s", PROXY)
        self.restart()

        def fail(_proxy):
            raise RuntimeError("no browser")

        with self.assertRaises(RuntimeError):
            SessionStore(build=fail, teardown=None).get("s", proxy=PROXY)
        self.restart()
        with self.assertRaises(Exception):
            sessions.proxy_for("s", None)

    def test_the_file_holds_neither_the_name_nor_the_proxy(self):
        self.store.create("my-session", {"url": "http://residential:1", "password": "S3CRET"})
        with open(self.file, encoding="utf-8") as kept:
            written = kept.read()
        self.assertEqual(len(written.split()), 1)
        for secret in ("my-session", "residential", "S3CRET"):
            self.assertNotIn(secret, written)

    def test_the_file_keeps_to_its_limit(self):
        with patch.object(sessions, "_MARKS_KEPT", 2):
            for name in ("a", "b", "c"):
                self.store.create(name, PROXY)
        self.restart()
        self.assertIsNone(sessions.proxy_for("a", None))
        with self.assertRaises(Exception):
            sessions.proxy_for("c", None)

    def test_a_session_in_use_outlasts_newer_ones(self):
        with patch.object(sessions, "_MARKS_KEPT", 2):
            self.store.create("daily", PROXY)
            self.store.create("b", PROXY)
            self.store.get("daily")
            self.store.create("c", PROXY)
        self.restart()
        with self.assertRaises(Exception):
            sessions.proxy_for("daily", None)

    def test_destroying_without_naming_a_session_says_there_is_none(self):
        with self.assertRaisesRegex(Exception, "doesn't exist"):
            flaresolverr_service._cmd_sessions_destroy(V1RequestBase({"cmd": "sessions.destroy"}))

    def test_a_session_whose_proxy_cannot_be_noted_is_not_created(self):
        self.file = os.path.join(self.file, "missing", "sessions")
        store = SessionStore(self.builder, teardown=None)
        asked = [("own", PROXY), ("none", None)]
        with patch.object(flaresolverr_service, "SESSIONS_STORAGE", store):
            with self.assertRaisesRegex(Exception, "cannot write"):
                flaresolverr_service._create_session(V1RequestBase(
                    {"session": asked[0][0], "proxy": asked[0][1]}), "chrome")
            flaresolverr_service._create_session(V1RequestBase({"session": asked[1][0]}), "chrome")
        self.assertEqual(self.builder.proxies, [None])

    def test_a_note_that_failed_is_written_with_the_next(self):
        good, self.file = self.file, os.path.join(self.file, "missing", "sessions")
        with self.assertLogs(level="WARNING"):
            self.store.create("s", PROXY)
        self.file = good
        self.store.create("other", None)
        self.restart()
        with self.assertRaises(Exception):
            sessions.proxy_for("s", None)

    def test_an_unwritable_folder_does_not_stop_a_request(self):
        self.file = os.path.join(self.file, "missing", "sessions")
        with self.assertLogs(level="WARNING"):
            _session, fresh = self.store.get("s", proxy=PROXY)
        self.assertTrue(fresh)


class ChromeSessionTimezone(unittest.TestCase):
    """The Chrome browser's timezone has to describe the exit it really uses."""

    def setUp(self):
        sessions._PROXY_BY_ID.clear()
        sessions._marks = None

    def test_the_timezone_follows_the_session_proxy(self):
        store = store_with(_Builder())
        store.create("s", PROXY)
        engine = ChromeEngine(sessions=store)
        seen = []

        with patch("geo.browser_timezone", side_effect=lambda cfg: seen.append(cfg) or "Europe/Berlin"), \
                patch.object(ChromeEngine, "_evil_logic", return_value="solved"):
            engine.solve(V1RequestBase({"url": "https://example-site.tld/", "session": "s",
                                        "proxy": PROXY}), "GET", 30)

        self.assertEqual(seen, [{"server": "http://residential:8080"}])


if __name__ == "__main__":
    unittest.main()
