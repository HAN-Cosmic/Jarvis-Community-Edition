import json
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from action_kernel import ActionKernel, ToolCall  # noqa: E402
from netease_adapter import NetEaseMusicAdapter, register_netease_tools  # noqa: E402


class NetEaseMusicAdapterTests(unittest.TestCase):
    def _execute(self, adapter, call):
        kernel = ActionKernel()
        register_netease_tools(kernel, adapter=adapter)
        authorization = kernel.issue_action_authorization(
            task_id="task-1", turn_id="turn-1", principal_id="community"
        )
        return kernel.execute(call, authorization=authorization)

    def test_unicode_query_is_passed_as_argv_and_verified(self):
        calls = []

        def runner(argv, timeout):
            calls.append((argv, timeout))
            payload = {
                "ok": True,
                "verified": True,
                "artist": "王力宏",
                "song": "爱错",
                "window_id": 42,
            }
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")

        adapter = NetEaseMusicAdapter(
            helper_path=Path("/bin/echo"), runner=runner
        )
        result = self._execute(
            adapter,
            ToolCall(
                "netease.search_and_play",
                {"artist": "王力宏", "song": "爱错"},
            ),
        )
        self.assertTrue(result.success)
        self.assertTrue(result.verified)
        self.assertEqual(calls[0][0][2:6], ["王力宏", "--song", "爱错"])
        self.assertNotIn("--search-only", calls[0][0])

    def test_search_only_uses_explicit_mode(self):
        def runner(argv, timeout):
            payload = {
                "ok": True,
                "verified": True,
                "artist": "王力宏",
                "song": "爱错",
                "window_id": 42,
            }
            self.assertIn("--search-only", argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")

        result = self._execute(
            NetEaseMusicAdapter(helper_path=Path("/bin/echo"), runner=runner),
            ToolCall("netease.search", {"artist": "王力宏", "song": "爱错"}),
        )
        self.assertTrue(result.success)
        self.assertEqual(result.observation["operation"], "search")

    def test_mismatched_or_unverified_result_fails_closed(self):
        def runner(argv, timeout):
            payload = {
                "ok": True,
                "verified": True,
                "artist": "王力宏",
                "song": "唯一",
            }
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")

        result = self._execute(
            NetEaseMusicAdapter(helper_path=Path("/bin/echo"), runner=runner),
            ToolCall(
                "netease.search_and_play",
                {"artist": "王力宏", "song": "爱错"},
            ),
        )
        self.assertFalse(result.success)
        self.assertEqual(result.error, "verification_mismatch")

    def test_invalid_arguments_never_reach_runner(self):
        adapter = NetEaseMusicAdapter(
            helper_path=Path("/bin/echo"),
            runner=lambda argv, timeout: self.fail("runner must not be called"),
        )
        result = self._execute(
            adapter,
            ToolCall(
                "netease.search_and_play",
                {"artist": "王力宏\n", "song": "爱错"},
            ),
        )
        self.assertFalse(result.success)
        self.assertEqual(result.error, "control_characters_not_allowed")


if __name__ == "__main__":
    unittest.main()


# ── "播放 歌手 的 歌名" phrasing (2026-11-12) ─────────────────────────────


def _netease_call(text, **kwargs):
    from computer_actions import _parse_netease_tool_call
    return _parse_netease_tool_call(text, **kwargs)


def test_explicit_play_phrasing_searches_and_plays():
    for text in ("在网易云音乐播放王力宏的爱错", "网易云播放王力宏的爱错。", "打开网易云音乐播放王力宏的爱错"):
        call = _netease_call(text)
        assert call is not None and call.name == "netease.search_and_play", text
        assert dict(call.arguments) == {"artist": "王力宏", "song": "爱错"}


def test_play_phrasing_without_artist_and_song_is_not_a_netease_call():
    for text in ("在网易云音乐播放", "网易云播放音乐", "播放王力宏的爱错", "怎么在网易云播放王力宏的爱错"):
        assert _netease_call(text) is None, text


def test_bare_play_phrasing_needs_recent_netease_context():
    assert _netease_call("播放王力宏的爱错", allow_contextual_followup=False) is None
    call = _netease_call("播放王力宏的爱错", allow_contextual_followup=True)
    assert call is not None and call.name == "netease.search_and_play"
    assert _netease_call("播放", allow_contextual_followup=True) is None
