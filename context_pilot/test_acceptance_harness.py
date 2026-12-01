"""Infrastructure failures cannot earn acceptance credit or escape local transport."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import local_http
from eval.acceptance import execute, execution_failure


class AcceptanceHarnessTests(unittest.TestCase):
    def test_backend_failure_is_not_successful_review(self):
        with tempfile.TemporaryDirectory() as directory:
            location = Path(directory)
            self.assertTrue(
                execution_failure(
                    location,
                    {"status": "needs_review", "issues": ["Authoring worker failed"]},
                    {"exit_code": 0},
                )
            )
            self.assertFalse(
                execution_failure(
                    location,
                    {
                        "status": "needs_review",
                        "issues": [
                            "Sentence is outside the independently verified grammar"
                        ],
                    },
                    {"exit_code": 0},
                )
            )
            path = location / "output/bundle/draft-workspace/model-calls.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps([{"error": "URLError: unavailable"}]))
            self.assertTrue(
                execution_failure(
                    location, {"status": "needs_review"}, {"exit_code": 0}
                )
            )

    def test_worker_timeout_kills_its_subprocess_group(self):
        command = [
            sys.executable,
            "-c",
            "import subprocess,sys,time;p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);print(p.pid,flush=True);time.sleep(60)",
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            result = execute(command, path, 0.4)
            self.assertTrue(result["timeout"])
            self.assertNotEqual(result["exit_code"], 0)
            child = (path / "stdout.txt").read_text().strip()
            state = subprocess.run(
                ["ps", "-p", child, "-o", "stat="],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
            self.assertTrue(not state or state.startswith("Z"), state)

    def test_transport_rewrites_localhost_and_disables_proxies_and_redirects(self):
        opener = Mock()
        with patch.object(
            local_http.urllib.request, "build_opener", return_value=opener
        ) as build:
            local_http.open_local("http://localhost:11434/api/chat", data=b"{}")
        handlers = build.call_args.args
        self.assertEqual(handlers[0].proxies, {})
        self.assertIsInstance(handlers[1], local_http.NoRedirect)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual(request.data, b"{}")
        self.assertIsNone(
            handlers[1].redirect_request(None, None, 302, "", {}, "https://example.com")
        )

    def test_remote_or_authenticated_model_urls_are_rejected(self):
        for url in (
            "https://127.0.0.1/api/chat",
            "http://localhost.example.com/api/chat",
            "http://127.0.0.1@evil.example/api/chat",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                local_http.open_local(url)
