import unittest
from unittest.mock import Mock, patch

from studio.app import _post_chat_completion


class ChatCompatibilityTests(unittest.TestCase):
    def test_openai_and_compatible_endpoints(self):
        body = {"model": "gpt-6.2-astra", "max_tokens": 64, "temperature": 0}
        success = Mock(status_code=200)
        with patch("studio.app.requests.post", return_value=success) as post:
            _post_chat_completion(
                "https://api.openai.com/v1/chat/completions",
                headers={},
                payload=body,
                timeout=30,
            )
            sent = post.call_args.kwargs["json"]
            self.assertEqual(sent["max_completion_tokens"], 64)
            self.assertNotIn("max_tokens", sent)
        for param, message in [
            ("max_tokens", "Use max_completion_tokens instead."),
            ("temperature", "This value is not supported."),
        ]:
            rejection = Mock(status_code=400)
            rejection.json.return_value = {"error": {"param": param, "message": message}}
            sent = []

            def respond(url, **kwargs):
                sent.append(dict(kwargs["json"]))
                return rejection if len(sent) == 1 else success

            with patch("studio.app.requests.post", side_effect=respond):
                self.assertIs(
                    _post_chat_completion(
                        "http://localhost/v1/chat/completions",
                        headers={},
                        payload=body,
                        timeout=30,
                    ),
                    success,
                )
            self.assertEqual(sent[0], body)
            self.assertNotIn(param, sent[1])
            self.assertEqual(len(sent), 2)

    def test_do_not_retry_unrelated_failure(self):
        response = Mock(status_code=429)
        with patch("studio.app.requests.post", return_value=response) as post:
            self.assertIs(
                _post_chat_completion(
                    "http://localhost/v1/chat/completions",
                    headers={},
                    payload={"model": "local"},
                    timeout=30,
                ),
                response,
            )
            post.assert_called_once()
