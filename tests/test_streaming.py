import unittest

from llm import GeminiError, GeminiListener
from llm_logging import LoggedLLMClient


class _StreamingInteractions:
    def __init__(self, events):
        self.events = events
        self.request = None

    def create(self, **request):
        self.request = request
        return iter(self.events)


class _Client:
    def __init__(self, events):
        self.interactions = _StreamingInteractions(events)


class GeminiStreamingTests(unittest.TestCase):
    def test_yields_only_text_deltas_and_records_usage(self):
        events = [
            {"event_type": "interaction.created"},
            {"event_type": "step.delta", "delta": {"type": "thought_summary", "text": "hidden"}},
            {"event_type": "step.delta", "delta": {"type": "text", "text": "# Title\n"}},
            {"event_type": "step.delta", "delta": {"type": "text", "text": "Body"}},
            {
                "event_type": "interaction.completed",
                "interaction": {"status": "completed", "id": "x", "usage": {"total_output_tokens": 3}},
            },
        ]
        client = _Client(events)
        listener = GeminiListener(api_key="test", client=client)

        chunks = list(listener.stream_chat("Write notes", max_output_tokens=3600))

        self.assertEqual(chunks, ["# Title\n", "Body"])
        self.assertTrue(client.interactions.request["stream"])
        self.assertNotIn("response_format", client.interactions.request)
        self.assertEqual(listener.last_response_metadata["usage"]["total_output_tokens"], 3)

    def test_error_event_raises(self):
        client = _Client([{"event_type": "error", "error": {"message": "quota"}}])
        listener = GeminiListener(api_key="test", client=client)
        with self.assertRaises(GeminiError):
            list(listener.stream_chat("Write notes"))


class _NonStreamingClient:
    model = "fake"

    def __init__(self):
        self.kwargs = None

    def chat(self, prompt, **kwargs):
        self.kwargs = kwargs
        return "full text"


class LoggedStreamingTests(unittest.TestCase):
    def test_falls_back_to_plain_chat_when_client_cannot_stream(self):
        inner = _NonStreamingClient()
        chunks = list(LoggedLLMClient(inner).stream_chat("prompt"))
        self.assertEqual(chunks, ["full text"])
        self.assertFalse(inner.kwargs["json_mode"])


if __name__ == "__main__":
    unittest.main()
