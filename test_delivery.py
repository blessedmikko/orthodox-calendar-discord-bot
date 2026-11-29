import io
import os
import unittest
from contextlib import redirect_stdout
from datetime import date
from unittest.mock import patch

import requests
import calendar_bot as bot


DAY = date(2026, 11, 29)
FIRST = "https://discord.com/api/webhooks/111111111111111111/test-token-a"
SECOND = "https://discord.com/api/webhooks/222222222222222222/test-token-b"
CALENDAR = ("Commemoration", "Gospel: Luke", "Troparion")


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.fetch = patch.object(bot, "fetch_calendar", return_value=CALENDAR)
        self.fetch_mock = self.fetch.start()
        self.addCleanup(self.fetch.stop)
        self.post = patch.object(bot, "post_payloads")
        self.post_mock = self.post.start()
        self.addCleanup(self.post.stop)
        self.output = io.StringIO()
        self.capture = redirect_stdout(self.output)
        self.capture.__enter__()
        self.addCleanup(self.capture.__exit__, None, None, None)

    def test_second_only(self):
        os.environ["DISCORD_WEBHOOK_URL_2"] = SECOND
        os.environ["DISCORD_ROLE_ID_2"] = "222222222222222223"
        bot.deliver_calendar(DAY, "second")
        self.post_mock.assert_called_once()
        args, kwargs = self.post_mock.call_args
        self.assertEqual(args[0], SECOND)
        self.assertEqual(kwargs["label"], "second")
        self.assertEqual(args[1][0]["content"], "<@&222222222222222223>")
        self.assertIn("second: SUCCESS", self.output.getvalue())

    def test_both_success(self):
        os.environ.update(DISCORD_WEBHOOK_URL=FIRST,
                          DISCORD_WEBHOOK_URL_2=SECOND)
        bot.deliver_calendar(DAY)
        self.fetch_mock.assert_called_once_with(DAY)
        self.assertEqual(
            [c.args[0] for c in self.post_mock.call_args_list], [FIRST, SECOND]
        )
        self.assertIn("primary: SUCCESS", self.output.getvalue())
        self.assertIn("second: SUCCESS", self.output.getvalue())

    def test_missing_second_still_posts_primary_but_fails_run(self):
        os.environ["DISCORD_WEBHOOK_URL"] = FIRST
        with self.assertRaisesRegex(RuntimeError, "failed for: second"):
            bot.deliver_calendar(DAY)
        self.post_mock.assert_called_once()
        self.assertEqual(self.post_mock.call_args.args[0], FIRST)
        self.assertIn("missing repository secret DISCORD_WEBHOOK_URL_2", self.output.getvalue())

    def test_missing_second_only_never_fetches_or_posts(self):
        with self.assertRaisesRegex(RuntimeError, "failed for: second"):
            bot.deliver_calendar(DAY, "second")
        self.fetch_mock.assert_not_called()
        self.post_mock.assert_not_called()

    def test_optional_role_missing(self):
        os.environ["DISCORD_WEBHOOK_URL_2"] = SECOND
        bot.deliver_calendar(DAY, "second")
        payloads = self.post_mock.call_args.args[1]
        self.assertEqual(payloads[0]["content"], "")
        self.assertIn("posting without a role ping", self.output.getvalue())

    def test_bad_role_or_webhook(self):
        os.environ["DISCORD_WEBHOOK_URL_2"] = "https://example.org/secret"
        with self.assertRaisesRegex(RuntimeError, "failed for: second"):
            bot.deliver_calendar(DAY, "second")
        os.environ["DISCORD_WEBHOOK_URL_2"] = SECOND
        os.environ["DISCORD_ROLE_ID_2"] = "not-a-role"
        with self.assertRaisesRegex(RuntimeError, "failed for: second"):
            bot.deliver_calendar(DAY, "second")
        self.post_mock.assert_not_called()
        self.assertIn("invalid Discord webhook format", self.output.getvalue())
        self.assertIn("invalid numeric role ID", self.output.getvalue())
        self.assertNotIn("https://example.org/secret", self.output.getvalue())

    def test_duplicate_webhook(self):
        os.environ.update(DISCORD_WEBHOOK_URL=FIRST, DISCORD_WEBHOOK_URL_2=FIRST)
        with self.assertRaisesRegex(RuntimeError, "failed for: second"):
            bot.deliver_calendar(DAY)
        self.post_mock.assert_called_once()
        self.assertIn("duplicates another selected webhook", self.output.getvalue())

    def test_http_failure_does_not_block_other_server_or_leak_token(self):
        os.environ.update(DISCORD_WEBHOOK_URL=FIRST, DISCORD_WEBHOOK_URL_2=SECOND)
        response = requests.Response()
        response.status_code = 404
        self.post_mock.side_effect = [
            requests.HTTPError(FIRST, response=response), None
        ]
        with self.assertRaisesRegex(RuntimeError, "failed for: primary"):
            bot.deliver_calendar(DAY)
        self.assertEqual(self.post_mock.call_count, 2)
        self.assertIn("Discord HTTP 404", self.output.getvalue())
        self.assertIn("second: SUCCESS", self.output.getvalue())
        self.assertNotIn(FIRST, self.output.getvalue())


if __name__ == "__main__":
    unittest.main()
