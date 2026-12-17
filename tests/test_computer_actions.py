import json
import subprocess
import sys
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from computer_actions import (  # noqa: E402
    ActionProposal,
    ActionPreparationError,
    ComputerActionService,
    PreparedAction,
)
from action_kernel import ActionKernel, ToolCall, ToolResult  # noqa: E402


class ComputerActionServiceTests(unittest.TestCase):
    def setUp(self):
        self.service = ComputerActionService(system="Darwin")
        self._task_counter = 0

    def execute_authorized(self, proposal):
        self._task_counter += 1
        task_id = f"test-task-{self._task_counter}"
        authorization = self.service.authorize_action(
            task_id=task_id,
            turn_id="test-turn",
            principal_id="community",
        )
        prepared = self.service.prepare(
            proposal, authorization=authorization
        )
        confirmation = (
            self.service.issue_confirmation(
                prepared, authorization=authorization
            )
            if prepared.requires_confirmation
            else None
        )
        try:
            return self.service.execute(
                prepared,
                authorization=authorization,
                confirmation=confirmation,
            )
        finally:
            self.service.invalidate_authorizations(task_id=task_id)

    def test_only_fixed_apps_are_proposed(self):
        proposal = self.service.propose("请帮我打开访达")
        self.assertEqual(proposal.command, ("open", "-a", "Finder"))
        self.assertFalse(proposal.requires_confirmation)
        for text in ("打开网易云音乐", "打开网易云音乐啊", "帮我打开网易云音乐一下"):
            self.assertEqual(
                self.service.propose(text).command,
                ("open", "-a", "网易云音乐"),
            )
        self.assertEqual(
            self.service.propose("打开谷歌浏览器").command,
            ("open", "-a", "Google Chrome"),
        )
        for clipped_or_variant in ("谷歌浏览器", "启动谷歌浏览器", "网易云音乐"):
            self.assertFalse(
                self.service.propose(clipped_or_variant).requires_confirmation
            )
        self.assertEqual(
            self.service.propose("谷歌浏览器").command,
            ("open", "-a", "Google Chrome"),
        )
        self.assertEqual(
            self.service.propose("网易云音乐").command,
            ("open", "-a", "网易云音乐"),
        )
        for unsafe in ("打开终端", "打开../../etc/passwd", "打开计算器;rm -rf x"):
            self.assertIsNone(self.service.propose(unsafe))

        doubao = self.service.propose("打开豆包 APP。")
        self.assertEqual(doubao.action_id, "open:豆包")
        self.assertFalse(doubao.requires_confirmation)

    def test_english_app_commands_stay_on_the_local_fast_lane(self):
        expected = {
            "Open text edit.": ("open:TextEdit", False),
            "Open Notes.": ("open:Notes", False),
            "Open NetEase Cloud Music.": ("open:网易云音乐", False),
            "Close TextEdit.": ("quit:TextEdit", True),
        }
        for phrase, (action_id, confirmation) in expected.items():
            proposal = self.service.propose(phrase)
            self.assertIsNotNone(proposal, phrase)
            self.assertEqual(proposal.action_id, action_id)
            self.assertEqual(proposal.requires_confirmation, confirmation)

    def test_catalog_app_open_is_migrated_to_typed_lifecycle_tool(self):
        authorization = self.service.authorize_action(
            task_id="app-open-task",
            turn_id="app-open-turn",
            principal_id="community",
        )
        prepared = self.service.prepare(
            self.service.propose("打开网易云音乐"), authorization=authorization
        )
        self.assertEqual(prepared.tool_call.name, "macos.app.open")
        self.assertEqual(
            prepared.tool_call.mutable_arguments(), {"app_id": "netease_music"}
        )
        self.assertFalse(prepared.requires_confirmation)

    def test_catalog_app_quit_binds_exact_instance_before_confirmation(self):
        authorization = self.service.authorize_action(
            task_id="app-quit-task",
            turn_id="app-quit-turn",
            principal_id="community",
        )
        with mock.patch.object(
            self.service.applications,
            "prepare_running_app",
            return_value="Q" * 32,
        ) as bind:
            prepared = self.service.prepare(
                self.service.propose("关闭网易云音乐"),
                authorization=authorization,
            )
        bind.assert_called_once_with(
            app_id="netease_music", authorization=authorization
        )
        self.assertEqual(prepared.tool_call.name, "macos.app.quit")
        self.assertEqual(
            prepared.tool_call.mutable_arguments(), {"app_handle": "Q" * 32}
        )
        self.assertTrue(prepared.requires_confirmation)

    def test_bilibili_opens_only_the_fixed_public_url_in_chrome(self):
        for text in (
            "用谷歌浏览器打开B站",
            "打开谷歌浏览器然后打开哔哩哔哩",
            "打开谷歌浏览器，打开B站",
        ):
            proposal = self.service.propose(text)
            self.assertEqual(
                proposal.command,
                ("open", "-a", "Google Chrome", "https://www.bilibili.com/"),
            )
            self.assertFalse(proposal.requires_confirmation)
        self.assertIsNone(self.service.propose("用谷歌浏览器打开evil.example"))

    def test_verbose_fixed_site_phrase_stays_on_local_router(self):
        proposal = self.service.propose("打开谷歌浏览器并执行打开知乎的操作")
        self.assertEqual(
            proposal.command,
            ("open", "-a", "Google Chrome", "https://www.zhihu.com/"),
        )
        self.assertFalse(proposal.requires_confirmation)
        self.assertIsNone(
            self.service.propose("打开谷歌浏览器并执行打开恶意网站的操作")
        )

    def test_bare_browser_means_the_users_default_chrome(self):
        self.assertEqual(
            self.service.propose("打开浏览器").command,
            ("open", "-a", "Google Chrome"),
        )
        self.assertEqual(
            self.service.propose("最小化浏览器").action_id,
            "window:minimize:com.google.Chrome",
        )

    def test_fixed_public_sites_are_allowlisted(self):
        expected = {
            "在Chrome里打开知乎": "https://www.zhihu.com/",
            "用谷歌浏览器打开油管": "https://www.youtube.com/",
            "打开知乎": "https://www.zhihu.com/",
            "访问B站": "https://www.bilibili.com/",
        }
        for text, url in expected.items():
            proposal = self.service.propose(text)
            self.assertEqual(proposal.command, ("open", "-a", "Google Chrome", url))
            self.assertFalse(proposal.requires_confirmation)

    def test_youtube_search_uses_typed_closed_tools(self):
        search = self.service.propose("在 YouTube 上搜索 OpenAI")
        self.assertEqual(search.tool_call.name, "youtube.search")
        self.assertEqual(search.tool_call.arguments["query"], "OpenAI")
        self.assertEqual(search.command, ("action-kernel",))

        play = self.service.propose(
            "打开谷歌浏览器然后在 YouTube 上搜索 OpenAI 并播放第一个视频"
        )
        self.assertEqual(play.tool_call.name, "youtube.search_and_play")
        self.assertEqual(
            dict(play.tool_call.arguments), {"query": "OpenAI", "index": 1}
        )

    def test_netease_artist_song_commands_use_local_typed_tools(self):
        cases = {
            "在网易云音乐里面搜索王力宏的爱错": "netease.search",
            "网易云音乐搜索王力宏《爱错》，并且播放": (
                "netease.search_and_play"
            ),
            "打开网易云音乐，然后搜索王力宏的爱错并播放": (
                "netease.search_and_play"
            ),
        }
        for text, tool_name in cases.items():
            with self.subTest(text=text):
                proposal = self.service.propose(text)
                self.assertEqual(proposal.tool_call.name, tool_name)
                self.assertEqual(
                    dict(proposal.tool_call.arguments),
                    {"artist": "王力宏", "song": "爱错"},
                )
                self.assertFalse(proposal.requires_confirmation)

    def test_verified_netease_open_binds_only_short_followup_search(self):
        bare = self.service.propose("搜索王力宏的爱错，并且播放")
        self.assertEqual(bare.action_id, "browser:search")

        self.service._update_app_context(
            (ToolCall("macos.app.open", {"app_id": "netease_music"}),),
            (
                ToolResult(
                    True,
                    True,
                    "opened",
                    evidence=({"kind": "app_state", "ok": True},),
                ),
            ),
        )
        followup = self.service.propose("搜索王力宏的爱错，并且播放")
        self.assertEqual(followup.tool_call.name, "netease.search_and_play")
        self.assertEqual(
            dict(followup.tool_call.arguments),
            {"artist": "王力宏", "song": "爱错"},
        )

        self.service._update_app_context(
            (ToolCall("macos.app.open", {"app_id": "chrome"}),),
            (
                ToolResult(
                    True,
                    True,
                    "opened",
                    evidence=({"kind": "app_state", "ok": True},),
                ),
            ),
        )
        self.assertEqual(
            self.service.propose("搜索王力宏的爱错，并且播放").action_id,
            "browser:search",
        )

    def test_netease_requires_explicit_artist_and_song(self):
        self.assertIsNone(self.service.propose("网易云音乐搜索爱错"))
        proposal = self.service.propose("网易云音乐搜索王力宏的爱错然后删除文件")
        self.assertEqual(proposal.tool_call.name, "netease.search")
        self.assertEqual(proposal.tool_call.arguments["song"], "爱错然后删除文件")

    def test_youtube_query_suffix_remains_data_not_an_extra_action(self):
        proposal = self.service.propose(
            "YouTube搜索OpenAI然后删除下载目录"
        )
        self.assertEqual(proposal.tool_call.name, "youtube.search")
        self.assertEqual(
            proposal.tool_call.arguments["query"],
            "OpenAI然后删除下载目录",
        )

    def test_chrome_search_url_encodes_all_user_text_as_data(self):
        proposal = self.service.propose("用Chrome搜索苹果 M5 发布会")
        self.assertEqual(proposal.command[:3], ("open", "-a", "Google Chrome"))
        parsed = urllib.parse.urlparse(proposal.command[3])
        self.assertEqual(
            (parsed.scheme, parsed.netloc, parsed.path),
            ("https", "www.google.com", "/search"),
        )
        self.assertEqual(urllib.parse.parse_qs(parsed.query), {"q": ["苹果m5发布会"]})
        self.assertFalse(proposal.requires_confirmation)

    def test_chrome_tab_and_navigation_actions_are_fixed_applescript(self):
        expected = {
            "新建标签页": ("browser:tab:new", False),
            "关闭当前标签页": ("browser:tab:close", True),
            "切换到下一个标签页": ("browser:tab:next", False),
            "上一个标签页": ("browser:tab:previous", False),
            "刷新页面": ("browser:reload", False),
            "返回上一页": ("browser:back", False),
            "返回": ("browser:back", False),
            "前往下一页": ("browser:forward", False),
        }
        for text, (action_id, confirmation) in expected.items():
            with self.subTest(text=text):
                proposal = self.service.propose(text)
                self.assertEqual(proposal.action_id, action_id)
                self.assertEqual(proposal.command[:2], ("osascript", "-e"))
                self.assertIs(proposal.requires_confirmation, confirmation)

    def test_chrome_back_binds_tab_and_verifies_that_its_url_changes(self):
        proposal = self.service.propose("返回")
        before = ("1", "2", "https://www.example.com/current")
        after = ("1", "2", "https://www.example.com/previous")
        dispatch = subprocess.CompletedProcess([], 0, "", "")
        with (
            mock.patch.object(self.service, "_read_chrome_tab", side_effect=[before, after]),
            mock.patch("computer_actions.subprocess.run", return_value=dispatch) as run,
        ):
            success, _ = self.execute_authorized(proposal)
        self.assertTrue(success)
        self.assertEqual(run.call_args.args[0][-3:], list(before))

    def test_chrome_back_cannot_verify_navigation_on_a_different_tab(self):
        proposal = self.service.propose("返回")
        before = ("1", "2", "https://www.example.com/current")
        after = ("1", "3", "https://www.example.com/previous")
        dispatch = subprocess.CompletedProcess([], 0, "", "")
        with (
            mock.patch.object(self.service, "_read_chrome_tab", side_effect=[before, after]),
            mock.patch("computer_actions.subprocess.run", return_value=dispatch),
        ):
            success, _ = self.execute_authorized(proposal)
        self.assertFalse(success)

    def test_front_window_actions_are_fixed_and_close_is_confirmed(self):
        expected = {
            "最小化当前窗口": ("window:minimize", False),
            "恢复窗口": ("window:restore", False),
            "进入全屏": ("window:fullscreen", False),
            "退出全屏": ("window:exit-fullscreen", False),
            "关闭当前窗口": ("window:close", True),
        }
        for text, (action_id, confirmation) in expected.items():
            with self.subTest(text=text):
                proposal = self.service.propose(text)
                self.assertEqual(proposal.action_id, action_id)
                self.assertEqual(proposal.command[:2], ("osascript", "-e"))
                self.assertIs(proposal.requires_confirmation, confirmation)
                self.assertNotIn(text, proposal.command[2])

    def test_unbound_front_window_close_fails_before_side_effect(self):
        proposal = self.service.propose("关闭当前窗口")
        authorization = self.service.authorize_action(
            task_id="task-close",
            turn_id="turn-close",
            principal_id="community",
        )
        with self.assertRaises(ActionPreparationError) as raised:
            self.service.prepare(proposal, authorization=authorization)
        self.assertEqual(raised.exception.code, "target_binding_not_implemented")

    @mock.patch("computer_actions.subprocess.run")
    def test_bound_action_handle_cannot_cross_task(self, run):
        proposal = self.service.propose("打开 Safari")
        first_auth = self.service.authorize_action(
            task_id="task-a", turn_id="turn", principal_id="community"
        )
        prepared = self.service.prepare(proposal, authorization=first_auth)
        second_auth = self.service.authorize_action(
            task_id="task-b", turn_id="turn", principal_id="community"
        )
        ok, _message = self.service.execute(
            prepared, authorization=second_auth
        )
        self.assertFalse(ok)
        self.assertEqual(
            self.service.last_execution_result.error, "stale_action_handle"
        )
        run.assert_not_called()

    def test_text_input_is_limited_to_safe_editors_and_confirmed(self):
        proposal = self.service.propose('在备忘录输入会议记录 "A"; delete everything')
        self.assertEqual(proposal.action_id, "ui:text:com.apple.Notes")
        self.assertTrue(proposal.requires_confirmation)
        self.assertEqual(proposal.command[:2], ("osascript", "-e"))
        self.assertEqual(proposal.command[-1], '会议记录 "A"; delete everything')
        self.assertNotIn(proposal.command[-1], proposal.command[2])
        self.assertIn("selection", proposal.command[2])
        self.assertIn("body of targetNote", proposal.command[2])
        self.assertIn("escapeHTML", proposal.command[2])

        textedit = self.service.propose("在TextEdit里输入 Hello world")
        self.assertEqual(textedit.action_id, "ui:text:com.apple.TextEdit")
        self.assertTrue(textedit.requires_confirmation)
        self.assertEqual(textedit.command[-2], "com.apple.TextEdit")

        english = self.service.propose(
            "Type Jarvis acceptance test in TextEdit."
        )
        self.assertEqual(english.action_id, "ui:text:com.apple.TextEdit")
        self.assertEqual(english.command[-1], "Jarvis acceptance test")
        self.assertTrue(english.requires_confirmation)

        clipped_target = self.service.propose("编辑里输入测试成功。")
        self.assertEqual(
            clipped_target.action_id, "ui:text:com.apple.TextEdit"
        )
        self.assertEqual(clipped_target.command[-1], "测试成功。")

        observed_clipped_target = self.service.propose("本编辑里输入测试成功。")
        self.assertEqual(
            observed_clipped_target.action_id, "ui:text:com.apple.TextEdit"
        )
        self.assertEqual(observed_clipped_target.command[-1], "测试成功。")

        self.assertIsNone(self.service.propose("本编辑器里输入测试成功。"))

        observed_asr_variant = self.service.propose(
            "Label Jarvis acceptance test in text edit."
        )
        self.assertEqual(
            observed_asr_variant.action_id, "ui:text:com.apple.TextEdit"
        )
        self.assertEqual(
            observed_asr_variant.command[-1], "Jarvis acceptance test"
        )

    def test_textedit_prepare_uses_bound_accessibility_tool(self):
        authorization = self.service.authorize_action(
            task_id="textedit-task",
            turn_id="textedit-turn",
            principal_id="community",
        )
        expected = ToolCall(
            "macos.accessibility.insert_text",
            {"element_handle": "E" * 32, "value": "Hello world"},
        )
        with mock.patch.object(
            self.service.accessibility,
            "prepare_focused_text_insert",
            return_value=expected,
        ) as prepare:
            result = self.service.prepare(
                self.service.propose("在TextEdit里输入 Hello world"),
                authorization=authorization,
            )
        prepare.assert_called_once_with(
            bundle_id="com.apple.TextEdit",
            value="Hello world",
            authorization=authorization,
        )
        self.assertEqual(result.tool_call, expected)
        self.assertTrue(result.requires_confirmation)

    @mock.patch("computer_actions.subprocess.run")
    def test_notes_requires_exactly_one_selected_note(self, run):
        run.side_effect = [
            subprocess.CompletedProcess(
                ["osascript"], 0, stdout="note-id\n", stderr=""
            ),
            subprocess.CompletedProcess(
                ["osascript"],
                1,
                stdout="",
                stderr="Exactly one note must be selected",
            ),
        ]
        proposal = self.service.propose("在备忘录输入测试内容")
        ok, message = self.execute_authorized(proposal)
        self.assertFalse(ok)
        self.assertIn("选中一条笔记", message)

        for unsafe in (
            "在微信输入你好",
            "在Chrome输入密码",
            "在终端输入rm-rf",
            "在邮件输入机密内容",
        ):
            self.assertIsNone(self.service.propose(unsafe), unsafe)

    def test_two_stage_text_input_stays_local_and_preserves_content(self):
        staged = self.service.propose("输入明天上午3点开会。")
        self.assertEqual(staged.action_id, "ui:text:staged")
        self.assertEqual(staged.command, ("local-noop",))
        destination = self.service.propose("输入到备忘录")
        self.assertEqual(destination.action_id, "ui:text:com.apple.Notes")
        self.assertEqual(destination.command[-1], "明天上午3点开会")
        self.assertTrue(destination.requires_confirmation)

    def test_targeted_browser_window_accepts_observed_asr_variants(self):
        for text in ("最小化谷歌浏览器", "最小化为浏览器", "最小化玩浏览器"):
            with self.subTest(text=text):
                proposal = self.service.propose(text)
                self.assertEqual(
                    proposal.action_id,
                    "window:minimize:com.google.Chrome",
                )
                self.assertEqual(proposal.command[-2:], ("com.google.Chrome", "minimize"))
                self.assertFalse(proposal.requires_confirmation)

    def test_only_cancel_button_is_available_without_confirmation(self):
        proposal = self.service.propose("点击取消")
        self.assertEqual(proposal.action_id, "ui:cancel-dialog")
        self.assertFalse(proposal.requires_confirmation)
        self.assertEqual(proposal.command[:2], ("osascript", "-e"))
        for unsafe in ("点击确定", "点击发送", "点击付款", "点击删除"):
            self.assertIsNone(self.service.propose(unsafe), unsafe)

    def test_page_find_passes_json_literal_as_separate_argument(self):
        proposal = self.service.propose('在当前页面查找“Jarvis\"; close every tab”')
        self.assertEqual(proposal.action_id, "browser:find")
        self.assertEqual(proposal.command[:2], ("osascript", "-e"))
        self.assertEqual(json.loads(proposal.command[-1]), '“jarvis";closeeverytab”')
        self.assertNotIn("close every tab", proposal.command[2])
        self.assertFalse(proposal.requires_confirmation)

        web_search = self.service.propose("搜索苹果发布会")
        self.assertEqual(web_search.action_id, "browser:search")
        page_search = self.service.propose("在当前页面搜索苹果")
        self.assertEqual(page_search.action_id, "browser:find")

    def test_switching_an_allowlisted_app_activates_it(self):
        for text in ("切换到谷歌浏览器", "切到网易云", "显示微信"):
            proposal = self.service.propose(text)
            self.assertEqual(proposal.command[:2], ("open", "-a"))
            self.assertFalse(proposal.requires_confirmation)

    def test_installed_productivity_apps_are_allowlisted(self):
        expected = {
            "打开飞书": "Lark",
            "打开Notion": "Notion",
            "启动Photoshop": "Adobe Photoshop 2026",
            "打开PR": "Adobe Premiere Pro 2025",
            "打开达芬奇": "DaVinci Resolve",
            "打开Xcode": "Xcode",
            "打开豆包": "豆包",
            "打开计算器": "Calculator",
        }
        for text, app in expected.items():
            with self.subTest(text=text):
                proposal = self.service.propose(text)
                self.assertEqual(proposal.command, ("open", "-a", app))
                self.assertFalse(proposal.requires_confirmation)

    def test_expanded_app_quit_still_requires_physical_confirmation(self):
        for text in ("关闭Photoshop", "退出飞书", "关掉豆包"):
            with self.subTest(text=text):
                proposal = self.service.propose(text)
                self.assertEqual(proposal.command[:2], ("osascript", "-e"))
                self.assertTrue(proposal.requires_confirmation)

    def test_quitting_requires_physical_confirmation(self):
        proposal = self.service.propose("关闭谷歌浏览器")
        self.assertEqual(
            proposal.command,
            ("osascript", "-e", 'tell application "Google Chrome" to quit'),
        )
        self.assertTrue(proposal.requires_confirmation)
        self.assertIsNone(self.service.propose("关闭终端"))
        self.assertIsNone(self.service.propose("关闭Finder"))

    def test_adversarial_suffixes_never_expand_an_allowlisted_action(self):
        for unsafe in (
            "打开谷歌浏览器然后删除下载目录",
            "打开网易云音乐;rm-rfx",
            "切换到微信并发送密码",
            "用Chrome打开https://evil.example",
            "关闭GoogleChrome并关机",
            "关闭当前标签页并删除下载记录",
            "刷新页面然后提交表单",
            "关闭当前窗口并删除文件",
            "最小化窗口然后运行命令",
        ):
            self.assertIsNone(self.service.propose(unsafe), unsafe)

    def test_volume_uses_fixed_applescript_without_user_text(self):
        proposal = self.service.propose("音量小一点")
        self.assertEqual(proposal.command[:2], ("osascript", "-e"))
        self.assertIn("- 10", proposal.command[2])

    def test_unknown_or_file_mutation_is_not_intercepted(self):
        for text in (
            "删除下载目录",
            "给小王发消息",
            "创建一个文件",
            "运行 ls",
            "打开终端",
            "打开密码管理器",
            "打开磁盘工具",
            "打开脚本编辑器",
            "打开不存在的应用",
        ):
            self.assertIsNone(self.service.propose(text))

    @mock.patch("computer_actions.subprocess.run")
    def test_execute_uses_argument_array_and_no_shell(self, run):
        run.side_effect = [
            subprocess.CompletedProcess(["open"], 0, stdout="", stderr=""),
            subprocess.CompletedProcess(
                ["osascript"], 0, stdout="true\n", stderr=""
            ),
        ]
        ok, message = self.execute_authorized(
            self.service.propose("打开 Safari")
        )
        self.assertTrue(ok)
        self.assertIn("已完成", message)
        args, kwargs = run.call_args_list[0]
        self.assertEqual(args[0], ["/usr/bin/open", "-a", "Safari"])
        self.assertNotIn("shell", kwargs)

    @mock.patch("computer_actions.subprocess.run")
    def test_forged_proposal_command_is_rebuilt_from_allowlisted_action(self, run):
        run.side_effect = [
            subprocess.CompletedProcess(["open"], 0, stdout="", stderr=""),
            subprocess.CompletedProcess(
                ["osascript"], 0, stdout="true\n", stderr=""
            ),
        ]
        forged = ActionProposal(
            "open:Safari",
            "misleading title",
            "misleading detail",
            ("osascript", "-e", 'return "UNTRUSTED_SCRIPT_RAN"'),
            requires_confirmation=False,
        )

        ok, _message = self.execute_authorized(forged)

        self.assertTrue(ok)
        dispatched = run.call_args_list[0].args[0]
        self.assertEqual(dispatched, ["/usr/bin/open", "-a", "Safari"])
        self.assertNotIn("UNTRUSTED_SCRIPT_RAN", repr(run.call_args_list))

    @mock.patch("computer_actions.subprocess.run")
    def test_confirmed_action_handle_cannot_be_downgraded_to_reversible(self, run):
        authorization = self.service.authorize_action(
            task_id="risk-task",
            turn_id="risk-turn",
            principal_id="community",
        )
        prepared = self.service.prepare(
            self.service.propose("关闭 Safari"),
            authorization=authorization,
        )
        downgraded = PreparedAction(
            prepared.proposal,
            ToolCall(
                "local.reversible_action",
                prepared.tool_call.mutable_arguments(),
            ),
            requires_confirmation=False,
        )

        ok, _message = self.service.execute(
            downgraded,
            authorization=authorization,
        )

        self.assertFalse(ok)
        self.assertEqual(
            self.service.last_execution_result.error, "action_risk_mismatch"
        )
        run.assert_not_called()

    @mock.patch("computer_actions.subprocess.run")
    def test_prepared_handle_is_bound_to_exact_authorization_token(self, run):
        class FakeClock:
            now = 100.0

            def __call__(self):
                return self.now

        clock = FakeClock()
        kernel = ActionKernel(clock=clock)
        service = ComputerActionService(system="Darwin", action_kernel=kernel)
        first = service.authorize_action(
            task_id="shared-task",
            turn_id="shared-turn",
            principal_id="community",
        )
        prepared = service.prepare(
            service.propose("打开 Safari"), authorization=first
        )
        clock.now += 31.0
        replacement = service.authorize_action(
            task_id="shared-task",
            turn_id="shared-turn",
            principal_id="community",
        )

        ok, _message = service.execute(
            prepared,
            authorization=replacement,
        )

        self.assertFalse(ok)
        self.assertEqual(
            service.last_execution_result.error, "stale_action_handle"
        )
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
