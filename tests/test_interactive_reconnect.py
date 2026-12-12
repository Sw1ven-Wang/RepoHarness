import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch, call

from RepoHarness.chatgpt_provider import OpenAIResponsesProvider
from RepoHarness.providers import open_model_stream
from RepoHarness.util import RepoError


class ReconnectTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        try:
            from openai import APIConnectionError, APITimeoutError
        except ImportError:
            self.skipTest("OpenAI SDK unavailable")
        from httpx import Request
        request = Request("POST", "https://example.org")
        self.error = APIConnectionError(request=request)
        self.timeout = APITimeoutError(request=request)
        self.owner = SimpleNamespace(interactive_reconnect=True, last_response_info={})

    async def test_recover(self):
        create = AsyncMock(side_effect=[self.error, self.timeout, "stream"])
        with patch("asyncio.sleep") as sleep:
            self.assertEqual(await open_model_stream(self.owner, create, {}), "stream")
            self.assertEqual(sleep.await_args_list, [call(1), call(2)])

    async def test_limits(self):
        for error, count in [(self.error, 3), (ValueError(), 1)]:
            create = AsyncMock(side_effect=error)
            with patch("asyncio.sleep"), self.assertRaises(type(error)):
                await open_model_stream(self.owner, create, {})
            self.assertEqual(create.await_count, count)

    async def test_stream_recovery_discards_partial_output(self):
        async def broken():
            yield {"type": "response.output_text.delta", "delta": "partial"}
            raise self.error

        async def success():
            yield {"type": "response.output_text.delta", "delta": "OK"}
            yield {"type": "response.completed", "response": {"status":"completed",
                "output":[{"type":"message","role":"assistant",
                           "content":[{"type":"output_text","text":"OK"}]}]}}
            raise self.error
        create = AsyncMock(side_effect=[broken(), success()])
        client = SimpleNamespace(responses=SimpleNamespace(create=create))
        provider = OpenAIResponsesProvider("test", client=client)
        provider.interactive_reconnect = True
        seen = []
        with patch("asyncio.sleep"):
            result = await provider.complete("test", [], [], seen.append)
        self.assertEqual(result.text, "OK")
        self.assertEqual(seen, ["OK"])
        self.assertEqual(create.await_count, 2)
        create.side_effect = [self.timeout, broken(), self.error]
        with patch("asyncio.sleep"), self.assertRaises(RepoError) as caught:
            await provider.complete("test", [], [])
        self.assertEqual(caught.exception.provider_details["connection_retries"], 2)
        self.assertEqual(create.await_count, 5)
