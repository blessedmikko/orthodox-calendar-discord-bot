import unittest
from delivery_state import validate_record, digest_json, destination_key, StateError


class StateTests(unittest.TestCase):
    def test_safe_checkpoint(self):
        record = {"version": 1, "digest": digest_json(["payload"]),
                  "total": 3, "next": 1, "pending": True}
        self.assertEqual(validate_record(record), record)

    def test_invalid_progress(self):
        record = {"version": 1, "digest": digest_json([]),
                  "total": 3, "next": 4, "pending": False}
        with self.assertRaises(StateError):
            validate_record(record)

    def test_destination_hash(self):
        key = destination_key("111111111111111111", "222222222222222222")
        self.assertEqual(len(key), 64)
        self.assertNotIn("111111111111111111", key)


if __name__ == "__main__":
    unittest.main()
