"""The background loop's last-resort error log. Browser-free."""
import asyncio
import gc
import unittest

from async_runtime import AsyncRuntime


class OrphanedErrorTest(unittest.TestCase):
    def test_an_error_nobody_collected_is_logged_without_its_message(self):
        async def orphan():
            future = asyncio.get_running_loop().create_future()
            future.set_exception(ValueError("navigating to data:text/html,hunter2"))
            del future
            gc.collect()

        with self.assertLogs(level="DEBUG") as logs:
            AsyncRuntime().run(orphan(), timeout=5)
        self.assertIn("ValueError", "\n".join(logs.output))
        self.assertNotIn("hunter2", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
