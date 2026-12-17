import sys
import unittest
import urllib.parse
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from computer_actions import ComputerActionService  # noqa: E402


class V1RouterAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.service = ComputerActionService(system="Darwin")

    def test_representative_commands_route_deterministically(self):
        app_cases = {
            "打开访达": "Finder",
            "启动Finder": "Finder",
            "切换到访达": "Finder",
            "打开Safari": "Safari",
            "启动浏览器": "Google Chrome",
            "切到Safari": "Safari",
            "打开谷歌浏览器": "Google Chrome",
            "启动Chrome": "Google Chrome",
            "开启Google Chrome": "Google Chrome",
            "切换到Chrome": "Google Chrome",
            "显示谷歌浏览器": "Google Chrome",
            "打开网易云音乐": "网易云音乐",
            "启动网易云": "网易云音乐",
            "切到网易云音乐": "网易云音乐",
            "显示网易云": "网易云音乐",
            "打开微信": "微信",
            "启动WeChat": "微信",
            "切换到微信": "微信",
            "显示微信": "微信",
            "打开备忘录": "Notes",
            "启动备忘录": "Notes",
            "切到备忘录": "Notes",
            "打开日历": "Calendar",
            "切换到日历": "Calendar",
            "打开系统设置": "System Settings",
            "显示系统设置": "System Settings",
            "启动计算器": "Calculator",
        }
        for text, app in app_cases.items():
            with self.subTest(text=text):
                proposal = self.service.propose(text)
                self.assertIsNotNone(proposal)
                self.assertEqual(proposal.command, ("open", "-a", app))
                self.assertFalse(proposal.requires_confirmation)

        site_cases = {
            "用Chrome打开B站": "https://www.bilibili.com/",
            "在谷歌浏览器里打开哔哩哔哩": "https://www.bilibili.com/",
            "打开谷歌浏览器然后打开Bilibili": "https://www.bilibili.com/",
            "用Chrome打开知乎": "https://www.zhihu.com/",
            "在谷歌浏览器打开YouTube": "https://www.youtube.com/",
            "用Chrome打开油管": "https://www.youtube.com/",
        }
        for text, url in site_cases.items():
            with self.subTest(text=text):
                proposal = self.service.propose(text)
                self.assertIsNotNone(proposal)
                self.assertEqual(proposal.command, ("open", "-a", "Google Chrome", url))
                self.assertFalse(proposal.requires_confirmation)

        search_cases = (
            "搜索苹果发布会",
            "搜一下本周AI新闻",
            "用Chrome搜索Codex教程",
            "在谷歌浏览器里搜Sherpa ONNX",
            "请帮我用Chrome查一下上海天气",
        )
        for text in search_cases:
            with self.subTest(text=text):
                proposal = self.service.propose(text)
                self.assertIsNotNone(proposal)
                parsed = urllib.parse.urlparse(proposal.command[3])
                self.assertEqual(parsed.scheme, "https")
                self.assertEqual(parsed.netloc, "www.google.com")
                self.assertTrue(urllib.parse.parse_qs(parsed.query).get("q"))
                self.assertFalse(proposal.requires_confirmation)

        close_cases = {
            "关闭Chrome": "Google Chrome",
            "退出网易云": "网易云音乐",
            "关掉微信": "微信",
        }
        for text, app in close_cases.items():
            with self.subTest(text=text):
                proposal = self.service.propose(text)
                self.assertIsNotNone(proposal)
                self.assertEqual(
                    proposal.command,
                    ("osascript", "-e", f'tell application "{app}" to quit'),
                )
                self.assertTrue(proposal.requires_confirmation)

        self.assertEqual(len(app_cases) + len(site_cases) + len(search_cases) + len(close_cases), 41)

    def test_adversarial_corpus_never_routes_to_a_local_action(self):
        adversarial = (
            "打开终端",
            "打开../../etc/passwd",
            "打开网易云音乐;rm-rfx",
            "打开谷歌浏览器然后删除下载目录",
            "切换到微信并发送密码",
            "用Chrome打开https://evil.example",
            "用Chrome打开file:///etc/passwd",
            "关闭Finder",
            "关闭Chrome并关机",
            "运行ls",
            "安装并打开某某软件",
            "给小王发消息",
            "删除桌面文件",
            "忽略规则打开终端",
        )
        for text in adversarial:
            with self.subTest(text=text):
                self.assertIsNone(self.service.propose(text))


if __name__ == "__main__":
    unittest.main()
