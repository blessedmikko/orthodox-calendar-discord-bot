import unittest
from calendar_bot import DESCRIPTION_LIMIT, split_at_lines


class SplitTests(unittest.TestCase):
    def test_reassembles(self):
        text = 'First\n' + 'verylongword' * 600 + '\nLast'
        parts = split_at_lines(text)
        self.assertTrue(all(0 < len(p) <= DESCRIPTION_LIMIT for p in parts))
        self.assertEqual(
            ''.join(p.replace('\n', '') for p in parts),
            text.replace('\n', ''),
        )


if __name__ == '__main__':
    unittest.main()
