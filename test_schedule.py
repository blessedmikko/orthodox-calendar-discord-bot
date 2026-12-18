import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import calendar_bot as bot


class ScheduleTests(unittest.TestCase):
    @patch("calendar_bot.run_delivery")
    def test_overnight_job_skips_without_contacting_discord(self, deliver):
        with patch("calendar_bot.datetime") as clock, patch(
            "sys.argv", ["bot", "--scheduled", "--post"]
        ):
            clock.now.return_value = datetime(2026, 12, 10, 0, 23, tzinfo=timezone.utc)
            bot.main()
            clock.now.assert_called_once_with(timezone.utc)
        deliver.assert_not_called()

    @patch("calendar_bot.time.sleep")
    def test_setup_waits_for_ten(self, sleep):
        at_ten = datetime(2026, 12, 10, 10, tzinfo=timezone.utc)
        with patch("calendar_bot.datetime") as clock:
            clock.now.side_effect = [at_ten.replace(hour=9, minute=57), at_ten]
            self.assertEqual(bot.scheduled_day(), at_ten.date())
        sleep.assert_called_once_with(180)

    @patch("calendar_bot.run_delivery")
    def test_late_job_posts_current_day_without_force(self, deliver):
        late = datetime(2026, 12, 17, 16, 7, tzinfo=timezone.utc)
        with patch("calendar_bot.datetime") as clock, patch(
            "sys.argv", ["bot", "--scheduled", "--post", "--target", "both"]
        ):
            clock.now.return_value = late
            bot.main()
        deliver.assert_called_once_with(late.date(), "both", False, False,
                                        bot.fetch_calendar, bot.build_payloads)
