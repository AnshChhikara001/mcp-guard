"""The one small interface every model sits behind.

Provider adapters (Gemini, OpenAI, and ones loaded from outside the repository) and the
scripted fake model all implement it, so the Agent never knows which one it is talking to.
"""

from collections.abc import Sequence
from typing import Protocol

from langchain_core.messages import AIMessage, BaseMessage
from mcp.types import Tool


class Model(Protocol):
    async def respond(self, messages: Sequence[BaseMessage], tools: Sequence[Tool]) -> AIMessage:
        """The model's next message: a reply to the person, or Tool calls to make first.

        `messages` is the whole conversation so far, starting with the system message.
        `tools` are the tools the Gateway offers, as MCP defines them.
        The message's `usage_metadata` holds the input and output tokens the call used, and
        `response_metadata["latency_seconds"]` how long the model took to answer, and
        `response_metadata["model_name"]` which model answered.
        Raises ModelCallFailed when the model can't answer (a timeout, say), and its subclass
        ModelRateLimited when a rate limit refused the call: the eval makes only that one again.
        """
        ...


class ModelCallFailed(Exception):
    """The model could not answer, for example because it timed out or is rate-limited.

    The message says which model failed and why, in words fit to show the person.
    """


class ModelRateLimited(ModelCallFailed):
    """The provider refused the call because a quota is used up; a later call may succeed."""
