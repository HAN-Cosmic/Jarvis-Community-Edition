import unittest
import urllib.parse

from src.asr_entity_corrections import (
    correct_known_action_entities,
    correct_known_entities,
    correct_known_search_entities,
)
from src.computer_actions import ComputerActionService


class KnownSearchEntityCorrectionTests(unittest.TestCase):
    def test_recovers_observed_artificial_intelligence_variants(self):
        variants = (
            "贾维斯在谷歌浏览器搜索edificial intelligence news。",
            "贾维斯搜索 adtificial intelligence news",
            "搜一下 advisal intelligence news",
        )
        for text in variants:
            with self.subTest(text=text):
                self.assertIn(
                    "artificial intelligence news",
                    correct_known_search_entities(text),
                )

    def test_recovers_observed_openai_latest_news_variants(self):
        variants = (
            "搜索 open airlast news",
            "查找 open last last neu",
            "贾维斯搜索 Open Air Last Nums。",
        )
        for text in variants:
            with self.subTest(text=text):
                self.assertIn("OpenAI latest news", correct_known_search_entities(text))

    def test_recovers_only_complete_observed_openen_ai_search(self):
        self.assertEqual(
            correct_known_search_entities("在谷歌浏览器搜索 openen AI。"),
            "在谷歌浏览器搜索 OpenAI。",
        )
        for text in ("搜索 openen AI tools", "openen AI", "搜索 OPPO AI"):
            with self.subTest(text=text):
                self.assertEqual(correct_known_search_entities(text), text)

    def test_recovers_youtube_only_for_a_complete_open_action(self):
        expected = {
            "打开 YouTubetube。": "打开 YouTube。",
            "打开 YOU TOOK": "打开 YouTube",
            "打开优兔": "打开YouTube",
            "打开优突": "打开YouTube",
            "打开优特": "打开YouTube",
            "在谷歌浏览器打开 YouTubetube": "在谷歌浏览器打开 YouTube",
        }
        for text, corrected in expected.items():
            with self.subTest(text=text):
                self.assertEqual(correct_known_action_entities(text), corrected)

    def test_youtube_alias_does_not_expand_outside_one_open_action(self):
        unchanged = (
            "YouTubetube",
            "搜索 YOU TOOK",
            "在文档输入优兔",
            "打开 YouTubetube 搜索 OpenAI",
            "打开 YOU TOOK; rm -rf x",
        )
        for text in unchanged:
            with self.subTest(text=text):
                self.assertEqual(correct_known_action_entities(text), text)

    def test_does_not_rewrite_without_search_intent(self):
        text = "The phrase edificial intelligence news appeared in a transcript."
        self.assertEqual(correct_known_search_entities(text), text)

    def test_does_not_rewrite_partial_or_unrelated_queries(self):
        unchanged = (
            "搜索 edificial intelligence",
            "搜索 artificial fashion news",
            "搜索 open air flights",
            "搜索 open last news",
            "搜索 my edificial intelligence newsletter",
        )
        for text in unchanged:
            with self.subTest(text=text):
                self.assertEqual(correct_known_search_entities(text), text)

    def test_corrected_payload_routes_as_one_encoded_chrome_search(self):
        service = ComputerActionService(system="Darwin")
        observed = (
            (
                "贾维斯在谷歌浏览器搜索edificial intelligence news。",
                "artificialintelligencenews",
            ),
            (
                "贾维斯在谷歌浏览器搜索 open airlast news。",
                "openailatestnews",
            ),
        )
        for transcript, expected_query in observed:
            with self.subTest(transcript=transcript):
                corrected = correct_known_entities(transcript)
                proposal = service.propose(corrected.removeprefix("贾维斯"))
                self.assertIsNotNone(proposal)
                self.assertEqual(proposal.action_id, "browser:search")
                self.assertFalse(proposal.requires_confirmation)
                parsed = urllib.parse.urlparse(proposal.command[3])
                self.assertEqual((parsed.scheme, parsed.netloc), ("https", "www.google.com"))
                self.assertEqual(
                    urllib.parse.parse_qs(parsed.query),
                    {"q": [expected_query]},
                )

    def test_compound_youtube_search_routes_to_restricted_typed_tool(self):
        service = ComputerActionService(system="Darwin")
        corrected = correct_known_search_entities(
            "在谷歌浏览器打开 YouTube 搜索 Open Air Last Nums"
        )
        proposal = service.propose(corrected)
        self.assertIsNotNone(proposal)
        self.assertEqual(proposal.tool_call.name, "youtube.search")
        self.assertEqual(proposal.tool_call.arguments["query"], "OpenAI latest news")

    def test_corrected_youtube_variants_route_only_to_fixed_url(self):
        service = ComputerActionService(system="Darwin")
        for transcript in (
            "打开 YouTubetube。",
            "打开 YOU TOOK",
            "打开优兔",
            "打开优突",
            "打开优特",
        ):
            with self.subTest(transcript=transcript):
                proposal = service.propose(correct_known_entities(transcript))
                self.assertIsNotNone(proposal)
                self.assertEqual(proposal.action_id, "browser:site:youtube")
                self.assertEqual(
                    proposal.command,
                    ("open", "-a", "Google Chrome", "https://www.youtube.com/"),
                )
                self.assertFalse(proposal.requires_confirmation)


if __name__ == "__main__":
    unittest.main()
