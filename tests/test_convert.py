"""Synthetic rows only: no KuaiSearch data in the repository."""
import unittest

from kuaisearch_to_ubi import convert


def row(sid, t, q="帐篷", shown=(1, 2, 3), clicked=(), bought=(), user=7):
    return {"user_id": user, "session_id": sid, "time_index": t, "query": q, "split": "train",
            "impressed_item_ids": list(shown), "clicked_item_ids": list(clicked),
            "purchased_item_ids": list(bought)}


class ConvertTest(unittest.TestCase):
    def test_visits_split_on_gap_and_sort(self):
        got = [[r["session_id"] for r in v] for _, v in convert.visits(
            [row(3, 500), row(1, 10), row(2, 60)], gap=300)]
        self.assertEqual(got, [[1, 2], [3]])

    def test_search_docs(self):
        (qid, q), events = convert.search_docs(
            row(5, 100, clicked=(2,), bought=(2, 9)), "u7-v0", {"帐篷": "tent"})
        self.assertEqual(qid, "ks-5")
        self.assertEqual(q["user_query"], "tent")
        self.assertEqual(q["query_attributes"]["query_text_zh"], "帐篷")
        self.assertEqual(q["query_response_hit_ids"], ["1", "2", "3"])
        by = {e["action_name"]: e for _, e in events}
        self.assertEqual([e["action_name"] for _, e in events],
                         ["search", "click", "purchase", "purchase"])
        self.assertLess(q["timestamp"], by["click"]["timestamp"])
        self.assertLess(by["click"]["timestamp"], by["purchase"]["timestamp"])
        self.assertEqual(by["click"]["event_attributes"]["returned_list_position"], 2)
        bought_9 = events[-1][1]["event_attributes"]
        self.assertNotIn("returned_list_position", bought_9)  # not in the shown list
        self.assertEqual(len({_id for _id, _ in events}), 4)

    def test_untranslated_keeps_original(self):
        (_, q), _ = convert.search_docs(row(5, 100, q="罕见"), "s", {})
        self.assertEqual(q["user_query"], "罕见")
        self.assertFalse(q["query_attributes"]["query_text_translated"])

    def test_product_category_path_stops_at_unknown(self):
        _, p = convert.product_doc({
            "item_id": 4, "item_title": "t", "brand_id": 1, "brand_name": "b", "seller_id": 2,
            "category_level1_id": 10, "category_level1_name": "女装",
            "category_level2_id": 11, "category_level2_name": "皮草",
            "category_level3_id": 0, "category_level3_name": "UNKNOWN"}, {"女装": "women's clothing"})
        self.assertEqual(p["category_hash"], "10/11")
        self.assertEqual(p["category_ancestors"], ["10", "10/11"])
        self.assertEqual(p["category_en"], ["women's clothing", "皮草"])

    def test_english_only(self):
        (_, q), _ = convert.search_docs(row(5, 100), "s", {"帐篷": "tent 帐篷"}, english_only=True)
        self.assertEqual(q["user_query"], "tent")
        self.assertNotIn("query_text_zh", q["query_attributes"])
        self.assertIsNone(convert.search_docs(row(5, 100), "s", {"帐篷": "帐篷"}, english_only=True))
        self.assertIsNone(convert.search_docs(row(5, 100), "s", {}, english_only=True))
        _, p = convert.product_doc({
            "item_id": 4, "item_title": "标题", "brand_id": 1, "brand_name": "其他/other",
            "seller_id": 2, "category_level1_id": 10, "category_level1_name": "女装",
            "category_level2_id": 11, "category_level2_name": "皮草",
            "category_level3_id": 0, "category_level3_name": "UNKNOWN"},
            {"女装": "women's clothing"}, english_only=True)
        self.assertNotIn("title_zh", p)
        self.assertNotIn("category_zh", p)
        self.assertIsNone(p["brand"])
        self.assertEqual(p["category_en"], ["women's clothing", None])


if __name__ == "__main__":
    unittest.main()
