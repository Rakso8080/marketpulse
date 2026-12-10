"""Lexicon sentiment: bounded, deterministic, and traceable to its terms."""

import unittest

from marketpulse.analysis import sentiment


class SentimentTests(unittest.TestCase):
    def test_positive_headline(self):
        result = sentiment.score_text("Acme beats estimates and raises guidance to a record high")
        self.assertGreater(result.score, 0.15)
        self.assertEqual(result.label, "positive")
        self.assertGreater(result.positive_hits, 0)
        self.assertTrue(any(m["term"] == "record high" for m in result.matches))

    def test_negative_headline(self):
        result = sentiment.score_text("Acme shares plunge after fraud probe and class action")
        self.assertLess(result.score, -0.15)
        self.assertEqual(result.label, "negative")
        self.assertGreater(result.negative_hits, 0)

    def test_negation_flips_sign(self):
        plain = sentiment.score_text("The outlook is strong")
        negated = sentiment.score_text("The outlook is not strong")
        self.assertGreater(plain.score, 0)
        self.assertLess(negated.score, 0)

    def test_neutral_and_empty_text(self):
        self.assertEqual(sentiment.score_text("Company schedules annual meeting").label, "neutral")
        empty = sentiment.score_text("")
        self.assertEqual(empty.score, 0.0)
        self.assertEqual(empty.tokens, 0)

    def test_score_is_bounded_and_deterministic(self):
        noisy = "surge plunge fraud record high crash beat miss " * 10
        first = sentiment.score_text(noisy)
        second = sentiment.score_text(noisy)
        self.assertEqual(first.score, second.score)
        self.assertLess(abs(first.score), 1.0)
        self.assertEqual(first.method, "lexicon-v1")

    def test_aggregate(self):
        result = sentiment.aggregate([0.6, -0.4, 0.0])
        self.assertEqual(result["items"], 3)
        self.assertEqual(result["positive"], 1)
        self.assertEqual(result["negative"], 1)
        self.assertEqual(result["neutral"], 1)
        self.assertAlmostEqual(result["average"], 0.0667, places=3)
        self.assertEqual(sentiment.aggregate([])["items"], 0)


if __name__ == "__main__":
    unittest.main()
