import json

import httpx
import pytest

from sherlog.config import LLMConfig
from sherlog.llm.anthropic import AnthropicClient
from sherlog.llm.base import LLMError, ToolSpec
from sherlog.llm.ollama import OllamaClient
from sherlog.llm.openai import OpenAIClient
from sherlog.llm.registry import create_llm

TOOL = ToolSpec(name="t", description="d", input_schema={"type": "object", "properties": {}})
HISTORY = [
    {"role": "user", "content": "go"},
    {"role": "assistant", "content": "thinking",
     "tool_calls": [{"id": "a", "name": "t", "arguments": {"x": 1}}, {"id": "b", "name": "t", "arguments": {}}]},
    {"role": "tool", "tool_call_id": "a", "name": "t", "content": "ra"},
    {"role": "tool", "tool_call_id": "b", "name": "t", "content": "rb"},
]


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_anthropic_roundtrip_and_conversion():
    seen = {}

    def h(req):
        seen["body"] = json.loads(req.content)
        seen["key"] = req.headers["x-api-key"]
        return httpx.Response(200, json={"content": [{"type": "text", "text": "hi"},
                                                     {"type": "tool_use", "id": "z", "name": "t", "input": {"q": 1}}],
                                         "usage": {"input_tokens": 3, "output_tokens": 4}})
    c = AnthropicClient("m", "KEY", client=_client(h))
    r = c.chat("sys", HISTORY, [TOOL])
    assert r.text == "hi" and r.tool_calls[0].arguments == {"q": 1} and (r.input_tokens, r.output_tokens) == (3, 4)
    msgs = seen["body"]["messages"]
    assert seen["key"] == "KEY" and seen["body"]["system"] == "sys"
    assert msgs[1]["content"][1]["type"] == "tool_use"
    # both tool results are merged into ONE user turn
    assert msgs[2]["role"] == "user" and len(msgs[2]["content"]) == 2 and len(msgs) == 3


def test_openai_roundtrip_and_conversion():
    seen = {}

    def h(req):
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "t", "arguments": '{"a": 2}'}}]}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 8}})
    r = OpenAIClient("m", "K", client=_client(h)).chat("sys", HISTORY, [TOOL])
    assert r.tool_calls[0].arguments == {"a": 2} and r.input_tokens == 7
    m = seen["body"]["messages"]
    assert m[0] == {"role": "system", "content": "sys"}
    assert json.loads(m[2]["tool_calls"][0]["function"]["arguments"]) == {"x": 1}
    assert m[3]["role"] == "tool" and seen["body"]["tools"][0]["function"]["name"] == "t"


def test_openai_bad_tool_json_is_tolerated():
    def h(req):
        return httpx.Response(200, json={"choices": [{"message": {"content": "", "tool_calls": [
            {"id": "c", "function": {"name": "t", "arguments": "{oops"}}]}}]})
    assert OpenAIClient("m", "K", client=_client(h)).chat("s", HISTORY).tool_calls[0].arguments == {}


def test_ollama_needs_no_key_and_uses_local_url():
    seen = {}

    def h(req):
        seen["url"] = str(req.url)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
    assert OllamaClient("llama3.1", client=_client(h)).chat("s", HISTORY).text == "ok"
    assert seen["url"] == "http://localhost:11434/v1/chat/completions"


def test_errors_raise_llmerror(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(LLMError):
        AnthropicClient("m", client=_client(lambda r: httpx.Response(200))).chat("s", HISTORY)
    with pytest.raises(LLMError, match="500"):
        AnthropicClient("m", "k", client=_client(lambda r: httpx.Response(500, text="x"))).chat("s", HISTORY)


def test_registry():
    assert isinstance(create_llm(LLMConfig(provider="ollama", model="x")), OllamaClient)
    assert isinstance(create_llm(LLMConfig(provider="openai", model="x")), OpenAIClient)
    assert isinstance(create_llm(LLMConfig(provider="anthropic", model="x")), AnthropicClient)
    with pytest.raises(LLMError):
        create_llm(LLMConfig(provider="nope"))
