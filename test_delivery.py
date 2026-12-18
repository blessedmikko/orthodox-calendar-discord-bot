import copy
import io
import os
import unittest
from contextlib import redirect_stdout
from datetime import date
from unittest.mock import Mock, patch

import requests
import calendar_bot as bot
import delivery
from delivery_state import digest_json, destination_key


DAY = date(2026, 11, 29)
GUILD = "333333333333333333"
CHANNEL1 = "444444444444444444"
CHANNEL2 = "555555555555555555"
FIRST = "https://discord.com/api/webhooks/111111111111111111/fake-token-a"
SECOND = "https://discord.com/api/webhooks/222222222222222222/fake-token-b"
ROLE = "666666666666666666"
CALENDAR = ("Principal saints", "Gospel: Luke 1:1", "Troparion: test hymn")


class MemoryLedger:
    def __init__(self):
        self.records = {}
        self.saves = 0

    def load(self, day, key):
        row = self.records.get((day, key))
        return (copy.deepcopy(row), "sha") if row else (None, None)

    def save(self, day, key, record, sha):
        self.saves += 1
        self.records[day, key] = copy.deepcopy(record)
        return "sha"


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.ledger = MemoryLedger()
        self.fetch = Mock(return_value=CALENDAR)
        self.out = io.StringIO()
        capture = redirect_stdout(self.out)
        capture.__enter__()
        self.addCleanup(capture.__exit__, None, None, None)
        self.metadata = patch.object(delivery, "inspect_destination",
                                     side_effect=self.fake_metadata)
        self.metadata_mock = self.metadata.start()
        self.addCleanup(self.metadata.stop)
        self.post = patch.object(delivery, "post_one")
        self.post_mock = self.post.start()
        self.addCleanup(self.post.stop)

    def fake_metadata(self, dest, webhook_id):
        channel = CHANNEL1 if dest.name == "primary" else CHANNEL2
        return destination_key(GUILD, channel), channel

    def run_bot(self, target="both", diagnostic=False, force=False):
        return delivery.run_delivery(DAY, target, diagnostic, force, self.fetch,
                                     bot.build_payloads, lambda: self.ledger)

    def config(self):
        os.environ.update(DISCORD_WEBHOOK_URL=FIRST, DISCORD_WEBHOOK_URL_2=SECOND)

    def test_second_only_and_role(self):
        self.config()
        os.environ["DISCORD_ROLE_ID_2"] = ROLE
        self.run_bot("second")
        calls = self.post_mock.call_args_list
        self.assertTrue(calls)
        self.assertTrue(all(c.args[0] == SECOND for c in calls))
        self.assertEqual(calls[0].args[1]["content"], f"<@&{ROLE}>")
        self.assertTrue(all(c.args[1]["content"] == "" for c in calls[1:]))

    def test_both_and_duplicate_prevention(self):
        self.config()
        self.run_bot()
        count = self.post_mock.call_count
        self.assertGreater(count, 2)
        self.run_bot()
        self.assertEqual(self.post_mock.call_count, count)
        self.assertIn("SKIPPED: already delivered", self.out.getvalue())
        self.fetch.assert_called_once_with(DAY)

    def test_backup_only_posts_to_unfinished_channel(self):
        self.config()
        self.run_bot("primary")
        self.post_mock.reset_mock()
        self.run_bot()
        self.assertEqual(self.post_mock.call_count, 3)
        self.assertTrue(all(c.args[0] == SECOND for c in self.post_mock.call_args_list))

    def test_first_rejected_message_allows_corrected_calendar(self):
        self.config()
        self.post_mock.side_effect = delivery.PostError("HTTP 400", definitive=True)
        with self.assertRaises(RuntimeError):
            self.run_bot("primary")
        self.post_mock.side_effect = None
        self.fetch.return_value = ("Corrected saints", *CALENDAR[1:])
        self.run_bot("primary")
        self.assertIn("SUCCESS: delivered", self.out.getvalue())

    def test_source_outage_does_not_fail_completed_channel(self):
        self.config()
        self.run_bot("primary")
        self.fetch.side_effect = delivery.SafeError("Calendar unavailable")
        self.post_mock.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "failed for: second$"):
            self.run_bot()
        self.post_mock.assert_not_called()

    def test_missing_second_does_not_block_primary(self):
        os.environ["DISCORD_WEBHOOK_URL"] = FIRST
        with self.assertRaisesRegex(RuntimeError, "second"):
            self.run_bot()
        self.assertTrue(all(c.args[0] == FIRST for c in self.post_mock.call_args_list))
        self.assertIn("missing repository secret DISCORD_WEBHOOK_URL_2", self.out.getvalue())

    def test_diagnostic_never_fetches_or_posts(self):
        self.config()
        self.run_bot(diagnostic=True)
        self.fetch.assert_not_called()
        self.post_mock.assert_not_called()
        self.assertEqual(self.ledger.saves, 0)

    def test_invalid_role_does_not_block_calendar(self):
        self.config()
        os.environ["DISCORD_ROLE_ID_2"] = "invalid"
        self.run_bot("second")
        self.assertEqual(self.post_mock.call_args_list[0].args[1]["content"], "")
        self.assertIn("invalid role ID", self.out.getvalue())

    def test_duplicate_webhook_even_in_second_only_test(self):
        self.config()
        os.environ["DISCORD_WEBHOOK_URL_2"] = FIRST.replace("discord.com", "discordapp.com")
        with self.assertRaisesRegex(RuntimeError, "second"):
            self.run_bot("second")
        self.post_mock.assert_not_called()

    def test_duplicate_channel(self):
        self.config()
        self.metadata_mock.side_effect = None
        self.metadata_mock.return_value = (destination_key(GUILD, CHANNEL1), CHANNEL1)
        with self.assertRaisesRegex(RuntimeError, "second"):
            self.run_bot()
        self.assertTrue(all(c.args[0] == FIRST for c in self.post_mock.call_args_list))

    def test_extra_destination(self):
        os.environ["DISCORD_EXTRA_DESTINATIONS"] = (
            '[{"name":"third","webhook":"' + SECOND + '"}]'
        )
        self.run_bot("third")
        self.assertTrue(self.post_mock.called)

    def test_bad_extra_config_does_not_block_existing_servers(self):
        self.config()
        os.environ["DISCORD_EXTRA_DESTINATIONS"] = "{not json"
        with self.assertRaisesRegex(RuntimeError, "configuration"):
            self.run_bot()
        self.assertTrue(self.post_mock.called)

    def test_definitive_failure_resumes_without_duplicate(self):
        self.config()
        self.post_mock.side_effect = [None, delivery.PostError("Discord HTTP 403", True)]
        with self.assertRaisesRegex(RuntimeError, "second"):
            self.run_bot("second")
        self.post_mock.reset_mock()
        self.post_mock.side_effect = None
        self.run_bot("second")
        self.assertEqual(self.post_mock.call_count, 2)
        self.assertIn("resuming at embed 2/3", self.out.getvalue())

    def test_uncertain_failure_does_not_resend(self):
        self.config()
        self.post_mock.side_effect = delivery.PostError("outcome uncertain")
        with self.assertRaises(RuntimeError):
            self.run_bot("second")
        self.post_mock.reset_mock()
        self.post_mock.side_effect = None
        with self.assertRaises(RuntimeError):
            self.run_bot("second")
        self.post_mock.assert_not_called()
        self.assertIn("uncertain outcome", self.out.getvalue())

    def test_force_can_repost(self):
        self.config()
        self.run_bot("second")
        before = self.post_mock.call_count
        self.run_bot("second", force=True)
        self.assertEqual(self.post_mock.call_count, before * 2)

    def test_invalid_webhook_does_not_leak_value(self):
        os.environ["DISCORD_WEBHOOK_URL_2"] = "https://example.com/private"
        with self.assertRaises(RuntimeError):
            self.run_bot("second")
        self.assertNotIn("https://example.com/private", self.out.getvalue())

    def test_changed_partial_payload_not_reposted(self):
        self.config()
        self.post_mock.side_effect = [None, delivery.PostError("Discord HTTP 403", True)]
        with self.assertRaises(RuntimeError):
            self.run_bot("second")
        self.fetch.return_value = ("Changed saints", CALENDAR[1], CALENDAR[2])
        self.post_mock.reset_mock()
        self.post_mock.side_effect = None
        with self.assertRaises(RuntimeError):
            self.run_bot("second")
        self.post_mock.assert_not_called()


class HttpTests(unittest.TestCase):
    def fake_response(self, status, value=None):
        response = Mock()
        response.status_code = status
        response.headers = {}
        response.json.return_value = value
        return response

    @patch("delivery.time.sleep")
    @patch("delivery.requests.get")
    def test_source_retry(self, get, sleep):
        ok = self.fake_response(200, {})
        get.side_effect = [self.fake_response(503, {}), ok]
        self.assertIs(delivery.retry_get("https://example.com", purpose="source"), ok)
        self.assertEqual(get.call_count, 2)
        sleep.assert_called_once()

    @patch("delivery.time.sleep")
    @patch("delivery.requests.post")
    def test_discord_rate_limit_retry(self, post, sleep):
        post.side_effect = [self.fake_response(429, {"retry_after": 2.5}),
                            self.fake_response(200, {"id": ROLE, "channel_id": CHANNEL2})]
        delivery.post_one(SECOND, {}, CHANNEL2)
        sleep.assert_called_once_with(2.5)
        self.assertEqual(post.call_count, 2)

    @patch("delivery.requests.post")
    def test_ambiguous_5xx_not_retried(self, post):
        post.return_value = self.fake_response(503, {})
        with self.assertRaises(delivery.PostError) as err:
            delivery.post_one(SECOND, {}, CHANNEL2)
        self.assertFalse(err.exception.definitive)
        post.assert_called_once()

    @patch("delivery.requests.get")
    def test_expected_channel_validation(self, get):
        get.return_value = self.fake_response(
            200, {"type": 1, "id": "222222222222222222",
                  "guild_id": GUILD, "channel_id": CHANNEL2}
        )
        dest = delivery.Destination("second", SECOND, channel_id=CHANNEL1)
        with self.assertRaisesRegex(delivery.SafeError, "different channel"):
            delivery.inspect_destination(dest, "222222222222222222")


if __name__ == "__main__":
    unittest.main()
