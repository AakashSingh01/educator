"""LLM client interface and provider implementations."""

import json
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from llm_logging import LoggedLLMClient
from config.llm import (
    GEMINI_API_KEY,
    GEMINI_MAX_OUTPUT_TOKENS,
    GEMINI_MODEL,
    GEMINI_THINKING_LEVEL,
    GEMINI_TIMEOUT_SECONDS,
    GEMINI_USE_GOOGLE_SEARCH,
    LLM_PROVIDER,
    OLLAMA_HOST,
    OLLAMA_MODEL,
    OLLAMA_TIMEOUT_SECONDS,
)


class LLMError(RuntimeError):
    """Raised when the configured language-model provider cannot respond."""


class LLMClient(Protocol):
    """Minimal interface required by the learning and notes backend."""

    def chat(
        self,
        prompt,
        system_prompt=None,
        history=None,
        max_output_tokens=None,
        use_grounding=None,
        json_mode=True,
    ):
        """Return a text response for the supplied conversation."""


class OllamaError(LLMError):
    """Raised when Ollama cannot provide a usable response."""


class OllamaListener:
    """Send non-streaming prompts to the local Ollama chat API."""

    def __init__(self, host=None, model=None, timeout=60):
        self.host = (host or OLLAMA_HOST).rstrip("/")
        self.model = model or OLLAMA_MODEL
        self.timeout = timeout

    def chat(
        self,
        prompt,
        system_prompt=None,
        history=None,
        max_output_tokens=None,
        use_grounding=None,
        json_mode=True,
    ):
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        for message in history or []:
            if (
                isinstance(message, dict)
                and message.get("role") in {"user", "assistant"}
                and isinstance(message.get("content"), str)
                and message["content"].strip()
            ):
                messages.append({"role": message["role"], "content": message["content"].strip()})
        messages.append({"role": "user", "content": prompt})
        payload_data = {
            "model": self.model,
            "messages": messages,
            "stream": False,
        }
        if json_mode:
            payload_data["format"] = "json"
        if isinstance(max_output_tokens, int) and not isinstance(max_output_tokens, bool):
            payload_data["options"] = {"num_predict": max(1, max_output_tokens)}
        payload = json.dumps(payload_data).encode("utf-8")
        request = Request(
            f"{self.host}/api/chat",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        try:
            with urlopen(request, timeout=self.timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as error:
            raise OllamaError(f"Could not reach Ollama at {self.host}: {error}") from error

        content = result.get("message", {}).get("content")
        if not isinstance(content, str) or not content.strip():
            raise OllamaError("Ollama returned an empty response.")
        return content.strip()


    def stream_chat(self, prompt, system_prompt=None, history=None, max_output_tokens=None):
        """Yield plain-text chunks as Ollama generates them."""

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        for message in history or []:
            if (
                isinstance(message, dict)
                and message.get("role") in {"user", "assistant"}
                and isinstance(message.get("content"), str)
                and message["content"].strip()
            ):
                messages.append({"role": message["role"], "content": message["content"].strip()})
        messages.append({"role": "user", "content": prompt})
        payload_data = {"model": self.model, "messages": messages, "stream": True}
        if isinstance(max_output_tokens, int) and not isinstance(max_output_tokens, bool):
            payload_data["options"] = {"num_predict": max(1, max_output_tokens)}
        request = Request(
            f"{self.host}/api/chat",
            data=json.dumps(payload_data).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                for line in response:
                    if not line.strip():
                        continue
                    data = json.loads(line.decode("utf-8"))
                    if data.get("error"):
                        raise OllamaError(f"Ollama returned an error: {data['error']}")
                    chunk = data.get("message", {}).get("content")
                    if chunk:
                        yield chunk
                    if data.get("done"):
                        break
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as error:
            raise OllamaError(f"Could not reach Ollama at {self.host}: {error}") from error


class GeminiError(LLMError):
    """Raised when Gemini cannot provide a usable response."""


class GeminiListener:
    """Use Gemini with its managed Google Search grounding tool when enabled."""

    _TOOL_LIMIT_RETRY_NOTICE = (
        "The previous grounded attempt failed because the model generated too many "
        "tool calls. Complete the original task directly without calling any tools."
    )

    def __init__(
        self,
        api_key=None,
        model=None,
        timeout=None,
        enable_google_search=None,
        max_output_tokens=None,
        thinking_level=None,
        client=None,
    ):
        self.api_key = api_key if api_key is not None else GEMINI_API_KEY
        self.model = model or GEMINI_MODEL
        self.timeout = GEMINI_TIMEOUT_SECONDS if timeout is None else timeout
        self.enable_google_search = (
            GEMINI_USE_GOOGLE_SEARCH if enable_google_search is None else enable_google_search
        )
        self.max_output_tokens = (
            GEMINI_MAX_OUTPUT_TOKENS
            if max_output_tokens is None
            else max(256, int(max_output_tokens))
        )
        self.thinking_level = thinking_level or GEMINI_THINKING_LEVEL
        self._client = client
        self.last_response_metadata = None

    def _get_client(self):
        if self._client is not None:
            return self._client
        if not self.api_key:
            raise GeminiError(
                "Gemini requires GEMINI_API_KEY. Set it in your environment before "
                "choosing the gemini provider."
            )
        try:
            from google import genai
        except ImportError as error:
            raise GeminiError(
                "Gemini support needs the google-genai package. Run: pip install -r requirements.txt"
            ) from error
        self._client = genai.Client(
            api_key=self.api_key,
            http_options={"timeout": self.timeout * 1000},
        )
        return self._client

    @staticmethod
    def _conversation_input(prompt, system_prompt, history):
        sections = []
        if isinstance(system_prompt, str) and system_prompt.strip():
            sections.append(f"System instructions:\n{system_prompt.strip()}")
        history_lines = []
        for message in history or []:
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            content = message.get("content")
            if role in {"user", "assistant"} and isinstance(content, str) and content.strip():
                speaker = "Learner" if role == "user" else "Assistant"
                history_lines.append(f"{speaker}: {content.strip()}")
        if history_lines:
            sections.append("Conversation history:\n" + "\n".join(history_lines))
        sections.append(f"Current task:\n{prompt}")
        return "\n\n".join(sections)

    @staticmethod
    def _field(value, name, default=None):
        if isinstance(value, dict):
            return value.get(name, default)
        return getattr(value, name, default)

    @classmethod
    def _response_text(cls, result):
        # The Interactions API may split one answer across model-output steps
        # separated by internal thought steps. Its output_text helper exposes
        # only the trailing contiguous segment, which can leave JSON truncated.
        step_fragments = []
        for step in cls._field(result, "steps", []) or []:
            step_type = cls._field(step, "type")
            if step_type == "user_input":
                step_fragments = []
                continue
            if step_type != "model_output":
                continue
            for content in cls._field(step, "content", []) or []:
                if cls._field(content, "type") != "text":
                    continue
                text = cls._field(content, "text")
                if isinstance(text, str):
                    step_fragments.append(text)
        combined_text = "".join(step_fragments).strip()
        if combined_text:
            return combined_text

        direct_text = cls._field(result, "output_text")
        if isinstance(direct_text, str) and direct_text.strip():
            return direct_text.strip()

        fragments = []
        for output in cls._field(result, "output", []) or []:
            for content in cls._field(output, "content", []) or []:
                text = cls._field(content, "text")
                if isinstance(text, str) and text.strip():
                    fragments.append(text.strip())
        if fragments:
            return "\n".join(fragments)
        raise GeminiError("Gemini returned an empty response.")

    @classmethod
    def _response_metadata(cls, result):
        usage = cls._field(result, "usage")
        usage_fields = (
            "total_input_tokens",
            "total_output_tokens",
            "total_thought_tokens",
            "total_tool_use_tokens",
            "total_tokens",
        )
        return {
            "status": cls._field(result, "status"),
            "interaction_id": cls._field(result, "id"),
            "usage": {
                name: cls._field(usage, name)
                for name in usage_fields
                if cls._field(usage, name) is not None
            },
        }

    @staticmethod
    def _is_tool_call_limit_error(error):
        message = str(error).casefold()
        return (
            "too many tool calls" in message
            or "model generated function call(s)" in message
        )

    def chat(
        self,
        prompt,
        system_prompt=None,
        history=None,
        max_output_tokens=None,
        use_grounding=None,
        json_mode=True,
    ):
        search_enabled = self.enable_google_search and use_grounding is not False
        tools = [{"type": "google_search"}] if search_enabled else None
        try:
            requested_output_tokens = int(max_output_tokens)
        except (TypeError, ValueError):
            requested_output_tokens = self.max_output_tokens
        output_token_limit = max(
            256,
            min(requested_output_tokens, self.max_output_tokens),
        )
        conversation_input = self._conversation_input(prompt, system_prompt, history)
        if tools:
            conversation_input += (
                "\n\nTool-use limit: Use Google Search only when necessary and make "
                "at most one search call. Then return the requested response."
            )
        request = {
            "model": self.model,
            "input": conversation_input,
            "generation_config": {
                "max_output_tokens": output_token_limit,
                "thinking_level": getattr(
                    self, "thinking_level", GEMINI_THINKING_LEVEL
                ),
            },
        }
        if json_mode:
            # Structured tasks expect a JSON response from every provider.
            request["response_format"] = {"type": "text", "mime_type": "application/json"}
        if tools:
            request["tools"] = tools

        try:
            result = self._get_client().interactions.create(**request)
        except GeminiError:
            raise
        except Exception as error:
            if not tools or not self._is_tool_call_limit_error(error):
                raise GeminiError(f"Gemini could not complete the request: {error}") from error
            retry_request = dict(request)
            retry_request.pop("tools", None)
            retry_request["input"] = (
                f"{conversation_input}\n\nRetry notice: {self._TOOL_LIMIT_RETRY_NOTICE}"
            )
            try:
                result = self._get_client().interactions.create(**retry_request)
            except Exception as retry_error:
                raise GeminiError(
                    f"Gemini could not complete the request after retrying without "
                    f"Google Search: {retry_error}"
                ) from retry_error
        self.last_response_metadata = self._response_metadata(result)
        return self._response_text(result)


    def stream_chat(self, prompt, system_prompt=None, history=None, max_output_tokens=None):
        """Yield plain-text chunks as Gemini generates them (no tools, no JSON mode)."""

        try:
            requested_output_tokens = int(max_output_tokens)
        except (TypeError, ValueError):
            requested_output_tokens = self.max_output_tokens
        request = {
            "model": self.model,
            "input": self._conversation_input(prompt, system_prompt, history),
            "generation_config": {
                "max_output_tokens": max(256, min(requested_output_tokens, self.max_output_tokens)),
                "thinking_level": getattr(self, "thinking_level", GEMINI_THINKING_LEVEL),
            },
            "stream": True,
        }
        self.last_response_metadata = None
        try:
            events = self._get_client().interactions.create(**request)
            for event in events:
                event_type = self._field(event, "event_type")
                if event_type == "step.delta":
                    delta = self._field(event, "delta")
                    if self._field(delta, "type") == "text":
                        text = self._field(delta, "text")
                        if isinstance(text, str) and text:
                            yield text
                elif event_type == "interaction.completed":
                    self.last_response_metadata = self._response_metadata(
                        self._field(event, "interaction")
                    )
                elif event_type == "error":
                    error = self._field(event, "error")
                    message = self._field(error, "message") or str(error)
                    raise GeminiError(f"Gemini could not complete the request: {message}")
        except GeminiError:
            raise
        except Exception as error:
            raise GeminiError(f"Gemini could not complete the request: {error}") from error


def create_llm_client(provider=None):
    """Create the configured provider without exposing it to backend features."""

    selected_provider = (provider or LLM_PROVIDER).strip().casefold()
    if selected_provider == "ollama":
        client = OllamaListener(
            host=OLLAMA_HOST,
            model=OLLAMA_MODEL,
            timeout=OLLAMA_TIMEOUT_SECONDS,
        )
    elif selected_provider == "gemini":
        client = GeminiListener(
            api_key=GEMINI_API_KEY,
            model=GEMINI_MODEL,
            timeout=GEMINI_TIMEOUT_SECONDS,
            enable_google_search=GEMINI_USE_GOOGLE_SEARCH,
            max_output_tokens=GEMINI_MAX_OUTPUT_TOKENS,
            thinking_level=GEMINI_THINKING_LEVEL,
        )
    else:
        raise LLMError("EDUCATOR_LLM_PROVIDER must be either 'ollama' or 'gemini'.")
    return LoggedLLMClient(client)
