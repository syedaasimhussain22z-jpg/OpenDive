"""Item 26: empty <think></think> prefill only applies to thinking Qwen3-VL on Ollama."""

from freefall.providers.base import Message
from freefall.providers.openai_compatible import OpenAICompatibleProvider


def test_qwen3_vl_thinking_with_think_off_gets_prefill():
    p = OpenAICompatibleProvider("qwen3-vl:8b", None, "http://localhost:11434/v1", vendor="ollama", think_off=True)
    payload = p.payload([Message("user", "scroll down")], [], max_tokens=256)
    assert payload["messages"][-1] == {"role": "assistant", "content": "<think>\n</think>\n"}


def test_qwen3_vl_instruct_does_not_get_prefill():
    p = OpenAICompatibleProvider(
        "qwen3-vl:8b-instruct", None, "http://localhost:11434/v1", vendor="ollama", think_off=True
    )
    payload = p.payload([Message("user", "scroll down")], [], max_tokens=256)
    assert payload["messages"][-1]["role"] == "user"


def test_non_ollama_or_other_model_does_not_get_prefill():
    p1 = OpenAICompatibleProvider("gemma3:12b", None, "http://localhost:11434/v1", vendor="ollama", think_off=True)
    assert p1.payload([Message("user", "hi")], [], max_tokens=256)["messages"][-1]["role"] == "user"

    p2 = OpenAICompatibleProvider(
        "qwen3-vl:8b", "k", "https://openrouter.ai/api/v1", vendor="openrouter", think_off=False
    )
    assert p2.payload([Message("user", "hi")], [], max_tokens=256)["messages"][-1]["role"] == "user"
