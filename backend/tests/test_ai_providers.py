from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest

from app.ai import provider_factory
from app.ai.openai_provider import (
    OpenAIChatProvider,
    OpenAIEmbeddingProvider,
    OpenRouterChatProvider,
    OpenRouterSpeechProvider,
)
from app.ai.providers import (
    ChatMessage,
    ChatRequest,
    Completed,
    ProviderCapabilityError,
    ProviderUnavailable,
    TextDelta,
    ToolCall,
    ToolSpec,
    Usage,
)


async def _collect(provider, request) -> list[object]:
    return [event async for event in provider.stream(request)]


async def test_openai_provider_maps_text_tool_and_completion_events() -> None:
    events = [
        SimpleNamespace(type="response.output_text.delta", delta="Hello"),
        SimpleNamespace(type="response.output_item.done", item=SimpleNamespace(
            type="function_call", call_id="call-1", name="lookup", arguments='{"q":"x"}'
        )),
        SimpleNamespace(type="response.completed", response=SimpleNamespace(
            usage=SimpleNamespace(input_tokens=4, output_tokens=3)
        )),
    ]

    class Stream:
        def __aiter__(self) -> AsyncIterator[SimpleNamespace]:
            async def iterate():
                for event in events:
                    yield event
            return iterate()

    class Responses:
        calls: list[dict[str, object]] = []

        async def create(self, **kwargs):
            self.calls.append(kwargs)
            return Stream()

    class Client:
        def __init__(self) -> None:
            self.responses = Responses()

    client = Client()
    provider = OpenAIChatProvider(client)
    request = ChatRequest(system="system", messages=[ChatMessage("user", "Hi")], tools=[])
    result = await _collect(provider, request)
    assert result == [
        TextDelta("Hello"), ToolCall("call-1", "lookup", '{"q":"x"}'), Completed(Usage(4, 3))
    ]
    assert client.responses.calls[0]["stream"] is True
    assert client.responses.calls[0]["input"] == [
        {"role": "system", "content": "system"}, {"role": "user", "content": "Hi"}
    ]


async def test_openai_provider_maps_image_inputs() -> None:
    class Stream:
        def __aiter__(self) -> AsyncIterator[SimpleNamespace]:
            async def iterate():
                yield SimpleNamespace(
                    type="response.completed",
                    response=SimpleNamespace(usage=SimpleNamespace(input_tokens=1, output_tokens=1)),
                )
            return iterate()

    class Responses:
        calls: list[dict[str, object]] = []

        async def create(self, **kwargs):
            self.calls.append(kwargs)
            return Stream()

    class Client:
        def __init__(self) -> None:
            self.responses = Responses()

    client = Client()
    provider = OpenAIChatProvider(client)
    image = "data:image/png;base64,aGVsbG8="
    await _collect(provider, ChatRequest(
        system=None, messages=[ChatMessage("user", "Describe", image_data_urls=[image])], tools=[]
    ))
    assert client.responses.calls[0]["input"] == [{
        "role": "user",
        "content": [
            {"type": "input_text", "text": "Describe"},
            {"type": "input_image", "image_url": image},
        ],
    }]


async def test_openrouter_chat_completions_map_stream_tools_and_images() -> None:
    tool_delta = SimpleNamespace(
        index=0, id="call-1", function=SimpleNamespace(name="lookup", arguments='{"q":')
    )
    tool_delta_finish = SimpleNamespace(
        index=0, id=None, function=SimpleNamespace(name=None, arguments='"x"}')
    )

    class Stream:
        def __aiter__(self) -> AsyncIterator[SimpleNamespace]:
            async def iterate():
                yield SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content="Hello", tool_calls=[]))],
                    usage=None,
                )
                yield SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content=None, tool_calls=[tool_delta]))],
                    usage=None,
                )
                yield SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content=None, tool_calls=[tool_delta_finish]))],
                    usage=None,
                )
                yield SimpleNamespace(
                    choices=[], usage=SimpleNamespace(prompt_tokens=4, completion_tokens=3)
                )
            return iterate()

    class Completions:
        calls: list[dict[str, object]] = []

        async def create(self, **kwargs):
            self.calls.append(kwargs)
            return Stream()

    class Client:
        def __init__(self) -> None:
            self.chat = SimpleNamespace(completions=Completions())

    client = Client()
    provider = OpenRouterChatProvider(client, "vendor/model")
    image = "data:image/png;base64,aGVsbG8="
    request = ChatRequest(
        system="system",
        messages=[
            ChatMessage("user", "Describe", image_data_urls=[image]),
            ChatMessage("assistant", "", tool_call=ToolCall("prior", "lookup", '{"q":"old"}')),
            ChatMessage("tool", "result", tool_call_id="prior"),
        ],
        tools=[ToolSpec("lookup", "Find a result", {"type": "object"})],
    )

    assert await _collect(provider, request) == [
        TextDelta("Hello"),
        ToolCall("call-1", "lookup", '{"q":"x"}'),
        Completed(Usage(4, 3)),
    ]
    call = client.chat.completions.calls[0]
    assert call["model"] == "vendor/model" and call["stream"] is True
    assert call["stream_options"] == {"include_usage": True}
    assert call["tools"] == [{
        "type": "function",
        "function": {"name": "lookup", "description": "Find a result", "parameters": {"type": "object"}},
    }]
    assert call["messages"] == [
        {"role": "system", "content": "system"},
        {"role": "user", "content": [
            {"type": "text", "text": "Describe"},
            {"type": "image_url", "image_url": {"url": image}},
        ]},
        {"role": "assistant", "content": None, "tool_calls": [{
            "id": "prior", "type": "function",
            "function": {"name": "lookup", "arguments": '{"q":"old"}'},
        }]},
        {"role": "tool", "tool_call_id": "prior", "content": "result"},
    ]


async def test_openrouter_chat_maps_unsupported_tools_to_typed_capability_error() -> None:
    class Unsupported(Exception):
        status_code = 400

    class Completions:
        async def create(self, **kwargs):
            raise Unsupported()

    client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
    request = ChatRequest(
        system=None,
        messages=[ChatMessage("user", "Find this")],
        tools=[ToolSpec("lookup", "Find", {"type": "object"})],
    )
    with pytest.raises(ProviderCapabilityError):
        await _collect(OpenRouterChatProvider(client, "vendor/model"), request)


@pytest.mark.parametrize(
    ("parameters", "expected_voice"),
    [
        ({"voice": {"type": "enum", "values": ["Zephyr", "Puck"]}}, "Zephyr"),
        ({"voice": {"type": "unknown"}}, None),
        ({}, None),
    ],
)
async def test_openrouter_speech_uses_first_published_voice_or_omits_it(parameters, expected_voice) -> None:
    class Response:
        async def aread(self) -> bytes:
            return b"\x00\x00"

    class Speech:
        def __init__(self) -> None:
            self.kwargs = None

        async def create(self, **kwargs):
            self.kwargs = kwargs
            return Response()

    class Client:
        def __init__(self) -> None:
            self.audio = SimpleNamespace(speech=Speech())
            self.get_calls = []

        async def get(self, path, *, cast_to):
            self.get_calls.append((path, cast_to))
            return {"output_modalities": [{"type": "speech", "supported_parameters": parameters}]}

    client = Client()
    await OpenRouterSpeechProvider(client, "google/gemini-3.8-flash-lite-tts").synthesize("Hello")
    assert client.get_calls[0][0] == "/audio/speech/models/google/gemini-3.8-flash-lite-tts"
    assert client.get_calls[0][1] is dict
    assert client.audio.speech.kwargs == {
        "model": "google/gemini-3.8-flash-lite-tts",
        "input": "Hello",
        "response_format": "pcm",
        **({"voice": expected_voice} if expected_voice else {}),
    }


async def test_openrouter_speech_model_lookup_failure_is_propagated() -> None:
    class Client:
        async def get(self, path, *, cast_to):
            raise RuntimeError("lookup failed")

    with pytest.raises(RuntimeError, match="lookup failed"):
        await OpenRouterSpeechProvider(Client(), "vendor/model").synthesize("Hello")


async def test_openai_embeddings_batch_at_64_and_preserve_order() -> None:
    class Embeddings:
        calls: list[dict[str, object]] = []

        async def create(self, **kwargs):
            self.calls.append(kwargs)
            inputs = kwargs["input"]
            return SimpleNamespace(data=[
                SimpleNamespace(index=index, embedding=[float(index)])
                for index in reversed(range(len(inputs)))
            ])

    class Client:
        def __init__(self) -> None:
            self.embeddings = Embeddings()

    client = Client()
    vectors = await OpenAIEmbeddingProvider(client).embed([f"text-{index}" for index in range(65)])
    assert [len(call["input"]) for call in client.embeddings.calls] == [64, 1]
    assert vectors[0] == [0.0] and vectors[63] == [63.0] and vectors[-1] == [0.0]
    assert client.embeddings.calls[0]["dimensions"] == 1536


async def test_provider_factory_returns_typed_unavailable_without_a_key(monkeypatch) -> None:
    class Session:
        async def scalar(self, statement):
            return None

        async def get(self, model, key):
            return None

    from app.db.models import AIFunction

    monkeypatch.setattr(provider_factory, "get_settings", lambda: SimpleNamespace(openai_api_key=""))
    with pytest.raises(ProviderUnavailable):
        await provider_factory.resolve_provider(Session(), SimpleNamespace(id="owner"), AIFunction.CHAT)
