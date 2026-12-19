import unittest

from kuaisearch_to_ubi import fetch


class FetchTest(unittest.TestCase):
    def test_expected_reads_lite_files(self):
        tree = [{"type": "file", "path": p, "size": 10, "lfs": {"oid": "ab"}} for p in fetch.LITE]
        tree.append({"type": "file", "path": "rank_lite/train.jsonl", "size": 99})
        got = fetch.expected(tree)
        self.assertEqual(set(got), set(fetch.LITE))
        self.assertEqual(got["recall_lite/train.jsonl"], (10, "ab"))

    def test_expected_refuses_missing_file(self):
        with self.assertRaises(SystemExit):
            fetch.expected([{"path": "recall_lite/train.jsonl", "size": 1}])


if __name__ == "__main__":
    unittest.main()
