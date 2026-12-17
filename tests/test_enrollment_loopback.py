"""Enrollment must use the local core even when HTTP proxies are configured."""
import io
import os
import socket
import unittest
import urllib.request
from unittest.mock import Mock, patch

from scripts import enroll_speaker as enroll


class EnrollmentLoopbackTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "http_proxy": "http://proxy.invalid:8888", "no_proxy": "",
        }, clear=True))
        self.enterContext(patch.object(urllib.request, "_opener", None))
        self.connect = self.enterContext(patch("socket.create_connection"))

    def respond(self, body, code=200):
        sock = Mock()
        wire = (f"HTTP/1.1 {code} Test\r\nContent-Length: {len(body)}\r\n"
                "Location: http://redirect.invalid/\r\n\r\n").encode()
        sock.makefile.return_value = io.BytesIO(wire + body)
        self.connect.return_value = sock
        return sock

    def test_local_pause_and_resume(self):
        for enabled, path in [(True, "/dnd"), (False, "/dnd/disable")]:
            sock = self.respond(b'{"status":"ok","dnd":true}')
            self.assertTrue(enroll.set_dnd_mode(enabled)["dnd"])
            self.assertEqual(self.connect.call_args.args[0], ("127.0.0.1", 19790))
            self.assertTrue(sock.sendall.call_args_list[0].args[0].startswith(
                f"POST {path} HTTP/".encode()))

    def test_refused_connection_allows_first_enrollment(self):
        self.connect.side_effect = ConnectionRefusedError()
        with patch.object(enroll, "_open_extractor"), patch.object(
            enroll, "_open_capture", return_value=(Mock(), Mock())
        ), patch.object(enroll, "run_enrollment") as record, patch.object(enroll, "log"):
            self.assertEqual(enroll.enroll_speaker(), 0)
            record.assert_called_once()
        self.assertEqual(self.connect.call_count, 1)
        self.assertEqual(self.connect.call_args.args[0], ("127.0.0.1", 19790))

    def assert_stopped(self):
        with patch.object(enroll, "_open_capture") as capture, patch.object(
            enroll, "_open_extractor"
        ) as extractor, patch.object(enroll, "log"):
            self.assertEqual(enroll.enroll_speaker(), 1)
            capture.assert_not_called()
            extractor.assert_not_called()

    def test_uncertain_connection_stops_capture(self):
        for error in (TimeoutError(), PermissionError(), ConnectionResetError()):
            with self.subTest(error=type(error).__name__):
                self.connect.side_effect = error
                self.assert_stopped()

    def test_unconfirmed_pause_stops_capture(self):
        for code, body in [(302, b""), (503, b""), (200, b"null"), (200, b"[]"),
                           (200, b"invalid"), (200, b'{"status":"ok","dnd":false}'),
                           (200, b'{"status":"error","dnd":true}')]:
            with self.subTest(code=code, body=body):
                self.connect.reset_mock()
                self.respond(body, code)
                self.assert_stopped()
                self.assertEqual(self.connect.call_count, 1)


if __name__ == "__main__":
    unittest.main()
