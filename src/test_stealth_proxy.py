"""What the stealth browser is told when it has a proxy. Browser-free."""
import asyncio
import unittest
from unittest.mock import patch

from engines import stealth_engine


class WebRtcTest(unittest.TestCase):
    def prefs_for(self, proxy_config):
        launched = {}

        class Launch(Exception):
            pass

        def browser(**kwargs):
            launched.update(kwargs)
            raise Launch

        with patch.object(stealth_engine, "InvisiblePlaywright", browser), \
                patch.object(stealth_engine.geo, "browser_identity", return_value=("UTC", "en-US")):
            with self.assertRaises(Launch):
                asyncio.run(stealth_engine.StealthContext(proxy_config).start())
        return launched["extra_prefs"]

    def test_webrtc_may_not_go_around_the_proxy(self):
        prefs = self.prefs_for({"server": "http://p:1"})
        self.assertIs(prefs.get("media.peerconnection.ice.proxy_only"), True)

    def test_without_a_proxy_webrtc_is_left_alone(self):
        self.assertFalse(self.prefs_for(None).get("media.peerconnection.ice.proxy_only"))


if __name__ == "__main__":
    unittest.main()
