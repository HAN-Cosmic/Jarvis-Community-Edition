import unittest

from src.asr_refinement import choose_final_transcript


class AsrRefinementTests(unittest.TestCase):
    def test_preserves_streaming_hotword_command(self):
        choice = choose_final_transcript(
            "打开网易云音乐",
            "打开网易云音乐了",
            streaming_is_command=True,
            refined_is_command=False,
        )
        self.assertEqual(choice.text, "打开网易云音乐")
        self.assertEqual(choice.reason, "preserve_streaming_command")

    def test_prefers_refined_payload_when_both_resolve_to_same_action(self):
        choice = choose_final_transcript(
            "在备忘录输入我明天上午三点开会",
            "在备忘录输入明天上午3点开会。",
            streaming_is_command=True,
            refined_is_command=True,
            streaming_action_id="ui:text:com.apple.Notes",
            refined_action_id="ui:text:com.apple.Notes",
        )
        self.assertEqual(choice.text, "在备忘录输入明天上午3点开会。")
        self.assertEqual(choice.reason, "prefer_refined_same_command")

    def test_different_actions_fail_closed(self):
        choice = choose_final_transcript(
            "关闭当前标签页",
            "关闭当前窗口",
            streaming_is_command=True,
            refined_is_command=True,
            streaming_action_id="browser:tab:close",
            refined_action_id="window:close",
        )
        self.assertEqual(choice.text, "")
        self.assertTrue(choice.needs_retry)

    def test_recovers_command_found_only_by_refiner(self):
        choice = choose_final_transcript(
            "打开谷歌浏览",
            "打开谷歌浏览器",
            refined_is_command=True,
        )
        self.assertEqual(choice.text, "打开谷歌浏览器")

    def test_prefers_complete_refinement_for_conversation(self):
        choice = choose_final_transcript(
            "帮我解释一下今天的",
            "帮我解释一下今天的人工智能新闻",
        )
        self.assertEqual(choice.text, "帮我解释一下今天的人工智能新闻")

    def test_rejects_suspiciously_short_refinement(self):
        choice = choose_final_transcript("请帮我打开今天的日程安排", "请")
        self.assertEqual(choice.text, "请帮我打开今天的日程安排")

    def test_preserves_streaming_when_refiner_drops_leading_context(self):
        choice = choose_final_transcript("英文介绍你自己", "件绍你自己。")
        self.assertEqual(choice.text, "英文介绍你自己")
        self.assertEqual(choice.reason, "refiner_lost_context")

    def test_recovers_identity_question_misheard_as_english(self):
        choice = choose_final_transcript("JOVI", "Jalice, who are you.")
        self.assertEqual(choice.text, "你是谁")
        self.assertEqual(choice.reason, "recover_identity_question")
        self.assertFalse(choice.needs_retry)

    def test_severe_chinese_disagreement_requests_retry(self):
        choice = choose_final_transcript("亲密不要换机", "其余命运不要换新。")
        self.assertEqual(choice.text, "")
        self.assertTrue(choice.needs_retry)

    def test_cross_script_conflict_requests_retry(self):
        choice = choose_final_transcript("请帮我查看今天日程", "please check weather")
        self.assertTrue(choice.needs_retry)

    def test_command_recovery_wins_before_disagreement_guard(self):
        choice = choose_final_transcript(
            "过滤器打开知乎",
            "谷歌浏览器打开知乎",
            refined_is_command=True,
        )
        self.assertEqual(choice.text, "谷歌浏览器打开知乎")
        self.assertFalse(choice.needs_retry)


if __name__ == "__main__":
    unittest.main()
