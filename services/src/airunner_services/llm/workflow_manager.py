"""Service-owned LangGraph workflow manager."""

from typing import Any, Annotated, Callable, List, Optional

from langchain_core.messages import BaseMessage
from langchain_core.messages.utils import count_tokens_approximately
from langgraph.graph import add_messages
from typing_extensions import TypedDict

from airunner_services.llm.managers.database_checkpoint_saver import (
    DatabaseCheckpointSaver,
)
from airunner_services.llm.managers.mixins.node_functions_mixin import (
    NodeFunctionsMixin,
)
from airunner_services.llm.managers.mixins.streaming_mixin import (
    StreamingMixin,
)
from airunner_services.llm.managers.mixins.system_prompt_mixin import (
    SystemPromptMixin,
)
from airunner_services.llm.managers.mixins.tool_execution_mixin import (
    ToolExecutionMixin,
)
from airunner_services.llm.managers.mixins.tool_management_mixin import (
    ToolManagementMixin,
)
from airunner_services.llm.managers.mixins.workflow_building_mixin import (
    WorkflowBuildingMixin,
)
from airunner_common.settings import AIRUNNER_LOG_LEVEL
from airunner_services.llm_workflow_events import (
    LLMWorkflowEventSink,
    build_llm_workflow_event_sink,
)
from airunner_services.utils.application import get_logger


class WorkflowState(TypedDict, total=False):
    """State schema for the workflow."""

    messages: Annotated[list[BaseMessage], add_messages]
    generation_kwargs: dict[str, Any]
    workflow_continuation: bool


def _message_text(message: Any) -> str:
    """Extract plain text content from one message for token counting."""
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            item.get("text", "") if isinstance(item, dict) else str(item)
            for item in content
        ]
        return "\n".join(parts)
    return str(content or "")


def _build_token_counter(chat_model: Any) -> Callable[[Any], int]:
    """Build a model-aware token counter with approximate fallback."""
    def _count(messages: Any) -> int:
        llama = getattr(chat_model, "_llama", None)
        tokenize = getattr(llama, "tokenize", None)
        if callable(tokenize):
            items = messages if isinstance(messages, list) else [messages]
            try:
                total = 0
                for msg in items:
                    text = _message_text(msg)
                    tokens = tokenize(text.encode("utf-8"))
                    total += len(tokens) + 4
                return total
            except Exception:
                pass
        return count_tokens_approximately(messages)

    return _count


class WorkflowManager(
    ToolManagementMixin,
    ToolExecutionMixin,
    WorkflowBuildingMixin,
    SystemPromptMixin,
    NodeFunctionsMixin,
    StreamingMixin,
):
    """Manage the LangGraph workflow for agent execution."""

    def __init__(
        self,
        system_prompt: str,
        chat_model: Any,
        tools: Optional[List[Callable]] = None,
        max_history_tokens: int = 8000,
        conversation_id: Optional[int] = None,
        llm_settings: Optional[Any] = None,
        chatbot: Optional[Any] = None,
        event_sink: Optional[LLMWorkflowEventSink] = None,
        signal_emitter: Optional[Any] = None,
    ):
        super().__init__()

        self.logger = get_logger(__name__, AIRUNNER_LOG_LEVEL)

        self._system_prompt = system_prompt
        self._original_chat_model = chat_model
        self._chat_model = chat_model
        self._tools = tools or []
        self._max_history_tokens = max_history_tokens
        self._token_counter = _build_token_counter(chat_model)
        self._conversation_id = conversation_id
        self._memory = DatabaseCheckpointSaver(conversation_id)
        self._response_format = None
        self._force_tool = None
        self._current_request_id: Optional[str] = None

        self.llm_settings = llm_settings
        self.chatbot = chatbot
        self._event_sink = build_llm_workflow_event_sink(
            event_sink=event_sink,
            signal_emitter=signal_emitter,
        )
        self._signal_emitter = signal_emitter
        self._thread_id = (
            str(conversation_id) if conversation_id else "default"
        )

        self._workflow = None
        self._compiled_workflow = None
        self._token_callback: Optional[Callable[[str], None]] = None
        self._thinking_callback: Optional[Callable[[str, str], None]] = None
        self._interrupted = False
        self._executed_tools: list[str] = []

        self._initialize_model()
        self._build_and_compile_workflow()

    def clear_memory(self):
        """Clear the conversation memory and checkpoint state."""
        self._memory.message_history.clear()

        if hasattr(self._memory, "clear_checkpoints"):
            self._memory.clear_checkpoints()

        self._build_and_compile_workflow()

    def set_conversation_id(
        self,
        conversation_id: int,
        ephemeral: bool = False,
    ):
        """Set the conversation ID used for persistence."""
        self._conversation_id = conversation_id
        self._thread_id = str(conversation_id)

        self._memory = DatabaseCheckpointSaver(
            conversation_id,
            ephemeral=ephemeral,
        )
        self._build_and_compile_workflow()

    def update_system_prompt(self, system_prompt: str):
        """Update the system prompt and rebuild the workflow."""
        self.logger.debug(
            f"Updating system prompt to: {system_prompt[:200]}...",
        )
        self._system_prompt = system_prompt
        self._build_and_compile_workflow()

    def set_response_format(self, response_format: Optional[str]):
        """Set the expected response format after tool execution."""
        self._response_format = response_format
        self.logger.info(f"Response format set to: {response_format}")

    def set_force_tool(self, force_tool: Optional[str]):
        """Set the forced tool for agentic research mode."""
        self._force_tool = force_tool
        self.logger.info(f"Force tool set to: {force_tool}")

    def set_token_callback(
        self,
        callback: Optional[Callable[[str], None]],
    ) -> None:
        """Register a callback for streaming tokens during execution."""
        self._token_callback = callback

    def set_thinking_callback(
        self,
        callback: Optional[Callable[[str, str], None]],
    ) -> None:
        """Register a callback for streaming thinking events.

        The callback receives ``(status, content)`` where ``status`` is one of
        ``"started"``, ``"streaming"``, or ``"completed"``. It is used by the
        daemon NDJSON path to publish typed ``message_type='thinking'`` chunks.
        """
        self._thinking_callback = callback

    def set_request_id(self, request_id: Optional[str]) -> None:
        """Set the active request ID for request-scoped UI signals."""
        self._current_request_id = request_id


__all__ = ["WorkflowManager", "WorkflowState"]
