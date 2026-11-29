"""Contracts for runtime-backed LLM routes."""

from __future__ import annotations

import hashlib
import os
import time
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Literal,
    Optional,
    Union,
)

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from airunner_services.runtimes.contracts import (
    MAX_LLM_TOOL_CALLS,
    MAX_LLM_TOOL_CALL_ID_CHARS,
    MAX_LLM_TOOL_NAME_CHARS,
    validate_function_tools,
    validate_message_tool_calls,
    validate_tool_choice,
)


class ChatMessage(BaseModel):
    """Chat message submitted to the HTTP API."""

    role: str
    content: Optional[str]
    name: Optional[str] = Field(default=None, max_length=MAX_LLM_TOOL_NAME_CHARS)
    tool_calls: List[Dict[str, Any]] = Field(
        default_factory=list, max_length=MAX_LLM_TOOL_CALLS
    )
    tool_call_id: Optional[str] = Field(
        default=None, min_length=1, max_length=MAX_LLM_TOOL_CALL_ID_CHARS
    )

    @field_validator("tool_calls")
    @classmethod
    def _validate_tool_calls(cls, value: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return validate_message_tool_calls(value)

    @model_validator(mode="after")
    def _validate_tool_message_shape(self) -> "ChatMessage":
        if self.tool_calls and self.role != "assistant":
            raise ValueError("only assistant messages may contain tool calls")
        if self.role == "tool" and not self.tool_call_id:
            raise ValueError("tool messages require tool_call_id")
        if self.tool_call_id is not None and self.role != "tool":
            raise ValueError("tool_call_id is only valid on tool messages")
        if self.content is None and not (self.role == "assistant" and self.tool_calls):
            raise ValueError("null content is only valid for assistant tool calls")
        return self


class ChatCompletionRequest(BaseModel):
    """Chat completion request."""

    messages: List[ChatMessage]
    model: Optional[str] = None
    gguf_runtime_profile: Optional[str] = None
    temperature: float = 0.7
    max_tokens: Optional[int] = None
    enable_thinking: Optional[bool] = None
    # Streaming requests must use the /api/v1/llm/stream WebSocket endpoint.
    stream: bool = False
    tools: List[Dict[str, Any]] = Field(default_factory=list, max_length=16)
    tool_choice: Optional[Union[str, Dict[str, Any]]] = None

    @field_validator("tools")
    @classmethod
    def _validate_tools(cls, value: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return validate_function_tools(value)

    @field_validator("tool_choice")
    @classmethod
    def _validate_tool_choice(
        cls, value: Optional[Union[str, Dict[str, Any]]]
    ) -> Optional[Union[str, Dict[str, Any]]]:
        return validate_tool_choice(value)


class ChatCompletionResponse(BaseModel):
    """Chat completion response."""

    content: str
    model: str
    finish_reason: str
    tool_calls: Optional[List[Dict[str, Any]]] = Field(default=None, max_length=16)
    usage: Optional[Dict[str, Any]] = None


class CompletionRequest(BaseModel):
    """Text completion request."""

    prompt: str
    gguf_runtime_profile: Optional[str] = None
    max_tokens: int = 100
    temperature: float = 0.7
    enable_thinking: Optional[bool] = None


class CompletionResponse(BaseModel):
    """Text completion response."""

    text: str
    finish_reason: str


class ModelInfo(BaseModel):
    """LLM model information."""

    id: str
    name: str
    loaded: bool
    size_mb: Optional[int] = None


class DialogueRequest(BaseModel):
    """Single-turn dialogue request (ChatModelFactory delegate).

    Either ``prompt`` or ``messages`` must be provided.
    """

    prompt: Optional[str] = Field(default=None, max_length=16000)
    messages: Optional[List[ChatMessage]] = None
    model: Optional[str] = None
    gguf_runtime_profile: Optional[str] = None
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: Optional[int] = Field(default=None, ge=1, le=8192)
    enable_thinking: Optional[bool] = None

    @model_validator(mode="after")
    def _require_input(self) -> "DialogueRequest":
        has_prompt = bool(self.prompt and self.prompt.strip())
        has_messages = bool(self.messages)
        if not has_prompt and not has_messages:
            raise ValueError("prompt or messages is required")
        if has_prompt and len(self.prompt) > 16000:
            raise ValueError("prompt too long")
        return self


class DialogueResponse(BaseModel):
    """Single-turn dialogue response with usage."""

    text: str
    finish_reason: str
    usage: Dict[str, Any] = Field(default_factory=dict)
    model: str = "default"


class ToolExecuteRequest(BaseModel):
    """Cheap-model tool-loop request (bound tools + seeded categories)."""

    prompt: str = Field(..., min_length=1, max_length=16000)
    selected_categories: Optional[List[str]] = Field(
        default=None, max_length=32
    )
    conversation_id: Optional[int] = None
    max_iterations: int = Field(default=6, ge=1, le=12)
    bound_tools: Optional[List[str]] = Field(default=None, max_length=32)


class ToolExecuteResponse(BaseModel):
    """Result of one cheap-model tool loop."""

    tools_executed: bool = False
    clarification_note: Optional[str] = None
    executed_categories: List[str] = Field(default_factory=list)
    tool_results: List[str] = Field(default_factory=list)
    attempted_categories: List[str] = Field(default_factory=list)


class ToolCategoriesResponse(BaseModel):
    """Catalog of tool categories and seeded cheap-stage categories."""

    categories: List[str] = Field(default_factory=list)
    seeded_categories: List[str] = Field(default_factory=list)


class CheckpointSaveRequest(BaseModel):
    """Checkpointer persistence request, keyed by thread."""

    thread_id: str = Field(..., min_length=1, max_length=256)
    checkpoint: Dict[str, Any] = Field(default_factory=dict)
    metadata: Optional[Dict[str, Any]] = None

    @model_validator(mode="after")
    def _validate_thread_id(self) -> "CheckpointSaveRequest":
        if not self.thread_id.strip():
            raise ValueError("thread_id is required")
        return self


class CheckpointSaveResponse(BaseModel):
    """Result of one checkpoint save."""

    thread_id: str
    checkpoint_id: str
    saved: bool = True


class CheckpointLoadResponse(BaseModel):
    """Result of one checkpoint load lookup."""

    thread_id: str
    exists: bool = False
    checkpoint: Optional[Dict[str, Any]] = None
    metadata: Optional[Dict[str, Any]] = None
    checkpoint_id: Optional[str] = None


class CheckpointClearResponse(BaseModel):
    """Result of one checkpoint clear."""

    thread_id: str
    deleted: bool = False


class CheckpointListRequest(BaseModel):
    """List checkpoints by thread or prefix (additive v1)."""

    thread_id: Optional[str] = Field(default=None, max_length=256)
    thread_prefix: Optional[str] = Field(default=None, max_length=256)
    limit: int = Field(default=50, ge=1, le=100)

    @model_validator(mode="after")
    def _validate_filters(self) -> "CheckpointListRequest":
        for name in ("thread_id", "thread_prefix"):
            value = getattr(self, name)
            if value is not None and not str(value).strip():
                raise ValueError(f"{name} must not be blank")
        return self


class CheckpointListItem(BaseModel):
    """Latest checkpoint for one thread, with version count."""

    thread_id: str
    checkpoint_id: str
    checkpoint: Dict[str, Any] = Field(default_factory=dict)
    metadata: Optional[Dict[str, Any]] = None
    version_count: int = 0


class CheckpointListResponse(BaseModel):
    """Checkpoints matching a thread or prefix filter."""

    checkpoints: List[CheckpointListItem] = Field(default_factory=list)
    total: int = 0


class CheckpointVersionsRequest(BaseModel):
    """Version history for one thread (additive v1)."""

    thread_id: str = Field(..., min_length=1, max_length=256)
    limit: int = Field(default=50, ge=1, le=100)

    @model_validator(mode="after")
    def _validate_thread_id(self) -> "CheckpointVersionsRequest":
        if not self.thread_id.strip():
            raise ValueError("thread_id is required")
        return self


class CheckpointVersionItem(BaseModel):
    """One saved version, oldest-first."""

    checkpoint_id: str
    checkpoint: Dict[str, Any] = Field(default_factory=dict)
    metadata: Optional[Dict[str, Any]] = None


class CheckpointVersionsResponse(BaseModel):
    """All saved versions for a thread, oldest first."""

    thread_id: str
    exists: bool = False
    versions: List[CheckpointVersionItem] = Field(default_factory=list)
    count: int = 0


class MessageSerializeRequest(BaseModel):
    """Map minimal message dicts to canonical dicts (additive v1)."""

    messages: List[Dict[str, Any]] = Field(
        default_factory=list, max_length=500
    )
    model_config = ConfigDict(extra="ignore")


class MessageSerializeResponse(BaseModel):
    """Canonical message dicts (type + data)."""

    messages: List[Dict[str, Any]] = Field(default_factory=list)


class MessageDeserializeRequest(BaseModel):
    """Map canonical message dicts to minimal dicts (additive v1)."""

    messages: List[Dict[str, Any]] = Field(
        default_factory=list, max_length=500
    )
    model_config = ConfigDict(extra="ignore")


class MessageDeserializeResponse(BaseModel):
    """Minimal message dicts (type + content)."""

    messages: List[Dict[str, Any]] = Field(default_factory=list)


class TurnAccumulateRequest(BaseModel):
    """One per-turn context accumulation write.

    ``concern``/``voice``/``events`` are additive bridge state: the
    per-turn fork reads them from chatbot state
    (``world_state.active_concern``, latest voice sample, unsurfaced
    story events) at prompt time. Carrying them on the turn lets an
    engine retrieval surface them without reaching the fork database.
    """

    thread_id: Optional[str] = Field(default=None, max_length=256)
    conversation_id: Optional[int] = Field(default=None, ge=0)
    role: str = Field(..., min_length=1, max_length=32)
    content: str = Field(..., min_length=1, max_length=8000)
    metadata: Optional[Dict[str, Any]] = None
    concern: Optional[str] = Field(default=None, max_length=1000)
    voice: Optional[str] = Field(default=None, max_length=2000)
    events: Optional[List[Dict[str, Any]]] = Field(
        default=None, max_length=50
    )

    @model_validator(mode="after")
    def _validate_content(self) -> "TurnAccumulateRequest":
        if not self.content.strip():
            raise ValueError("content is required")
        if not self.role.strip():
            raise ValueError("role is required")
        return self


class TurnAccumulateResponse(BaseModel):
    """Result of one turn accumulation."""

    turn_id: str
    thread_key: str
    total_turns: int = 0
    accumulated_context: str = ""
    concern: Optional[str] = None
    voice: Optional[str] = None
    events: Optional[List[Dict[str, Any]]] = None


class TurnRetrieveRequest(BaseModel):
    """Per-turn retrieval query over the turn store.

    ``mode="semantic"`` is the contract surface the fork's FHE
    embedding ranking maps onto. This service has no embedding
    model, so semantic ranking is the deterministic token-overlap
    ranking (same ordering as ``lexical``) — the param is the
    semantic-equivalent *shape*, not embedding similarity.
    ``min_score`` filters on the returned score; the default keeps
    every scored turn.
    """

    thread_id: Optional[str] = Field(default=None, max_length=256)
    conversation_id: Optional[int] = Field(default=None, ge=0)
    query: str = Field(..., min_length=1, max_length=4000)
    limit: int = Field(default=3, ge=1, le=20)
    mode: Literal["lexical", "semantic"] = "lexical"
    min_score: float = Field(default=0.0, ge=0.0, le=1.0)
    include_bridge_state: bool = False

    @model_validator(mode="after")
    def _validate_query(self) -> "TurnRetrieveRequest":
        if not self.query.strip():
            raise ValueError("query is required")
        return self


class TurnRetrievalItem(BaseModel):
    """One retrieved turn with a relevance score.

    ``concern``/``voice``/``events`` carry the bridge state stored
    on the turn when the request sets ``include_bridge_state``.
    """

    turn_id: str
    role: str
    content: str
    score: float = 0.0
    concern: Optional[str] = None
    voice: Optional[str] = None
    events: Optional[List[Dict[str, Any]]] = None


class TurnRetrieveResponse(BaseModel):
    """Ranked retrieval over one thread's turns."""

    results: List[TurnRetrievalItem] = Field(default_factory=list)
    total_turns: int = 0
    thread_key: str = "default"
    mode: str = "lexical"


class ToolClassifyRequest(BaseModel):
    """Tool-classification request: prompt in, categories out."""

    prompt: str = Field(..., min_length=1, max_length=16000)
    max_categories: int = Field(default=2, ge=1, le=4)
    allowed_categories: Optional[List[str]] = Field(
        default=None, max_length=32
    )


class ToolClassifyResponse(BaseModel):
    """Classified categories for one prompt (seeded subset)."""

    categories: List[str] = Field(default_factory=list)
    primary: Optional[str] = None
    scores: Dict[str, float] = Field(default_factory=dict)
    seeded_categories: List[str] = Field(default_factory=list)


class ToolClassifierExample(BaseModel):
    """One labeled prompt for TF-IDF training (additive v1)."""

    prompt: str = Field(..., min_length=1, max_length=8000)
    categories: List[str] = Field(default_factory=list, max_length=8)


class ToolClassifierTrainRequest(BaseModel):
    """Train TF-IDF centroid from labeled examples (additive v1)."""

    examples: List[ToolClassifierExample] = Field(
        ..., min_length=1, max_length=500
    )
    model_id: Optional[str] = Field(default=None, max_length=128)
    max_features: int = Field(default=2000, ge=1, le=5000)


class ToolClassifierTrainResponse(BaseModel):
    """Trained TF-IDF centroid metadata (bounded output)."""

    model_id: str
    categories: List[str] = Field(default_factory=list)
    vocabulary: List[str] = Field(default_factory=list)
    idf: Dict[str, float] = Field(default_factory=dict)
    coefficients: Dict[str, Dict[str, float]] = Field(
        default_factory=dict
    )
    num_examples: int = 0
    num_features: int = 0
    method: str = "tfidf-centroid"


class ToolClassifierEvaluateRequest(BaseModel):
    """Evaluate stored classifier on held-out examples."""

    model_id: Optional[str] = Field(default=None, max_length=128)
    examples: List[ToolClassifierExample] = Field(
        ..., min_length=1, max_length=500
    )
    max_mismatches: int = Field(default=10, ge=0, le=50)
    threshold: float = Field(default=0.05, ge=0.0, le=1.0)


class ToolClassifierEvaluateResponse(BaseModel):
    """Accuracy and confusion for one stored classifier."""

    model_id: str
    n_total: int = 0
    n_agree: int = 0
    accuracy: float = 0.0
    confusion: Dict[str, Dict[str, int]] = Field(
        default_factory=dict
    )
    per_label: Dict[str, Dict[str, float]] = Field(
        default_factory=dict
    )
    mismatches: List[Dict[str, Any]] = Field(default_factory=list)


class ToolClassifierScoreRequest(BaseModel):
    """Score one prompt with a stored classifier (additive v1)."""

    model_id: Optional[str] = Field(default=None, max_length=128)
    prompt: str = Field(..., min_length=1, max_length=16000)
    max_categories: int = Field(default=2, ge=1, le=8)
    allowed_categories: Optional[List[str]] = Field(
        default=None, max_length=32
    )
    threshold: float = Field(default=0.05, ge=0.0, le=1.0)


class ToolClassifierScoreResponse(BaseModel):
    """One prompt scored by a stored TF-IDF centroid model."""

    categories: List[str] = Field(default_factory=list)
    primary: Optional[str] = None
    scores: Dict[str, float] = Field(default_factory=dict)
    model_id: str = ""
    trained_categories: List[str] = Field(default_factory=list)


class ModelLoadRequest(BaseModel):
    """Model load request."""

    model_id: str


class RagIndexRequest(BaseModel):
    """Document indexing request."""

    file_paths: Optional[List[str]] = Field(default=None, max_length=64)


class WorldTickChatbotContext(BaseModel):
    """Tier context for one chatbot in a tick request."""

    chatbot_id: int = Field(..., ge=0)
    tier: str = Field(..., min_length=1, max_length=32)


class WorldTickRequest(BaseModel):
    """Advance one world tick with caller-supplied tier context."""

    chatbots: List[WorldTickChatbotContext] = Field(
        default_factory=list, max_length=100
    )
    tick_seconds: Optional[float] = Field(
        default=None, ge=0, le=86400.0
    )


class WorldTickResultItem(BaseModel):
    """Per-chatbot outcome of one tick advance."""

    chatbot_id: int
    tier: str
    ticked: bool
    skipped_reason: Optional[str] = Field(default=None, max_length=64)


class WorldTickResponse(BaseModel):
    """Result of one world tick advance."""

    tick: int
    clock_seconds: float
    num_bots: int
    num_ticked: int
    results: List[WorldTickResultItem] = Field(
        default_factory=list, max_length=100
    )


class WorldStatusResponse(BaseModel):
    """Current world-tick tier/state summary."""

    tick: int
    clock_seconds: float
    num_scheduled: int
    tiers: Dict[str, int] = Field(default_factory=dict)
    last_tick_by_bot: Dict[str, float] = Field(
        default_factory=dict
    )


class WorldScheduleRequest(BaseModel):
    """Register one scheduled world update."""

    schedule_id: Optional[str] = Field(
        default=None, min_length=1, max_length=128
    )
    chatbot_id: int = Field(..., ge=0)
    tier: str = Field(default="active", min_length=1, max_length=32)
    interval_seconds: Optional[float] = Field(
        default=None, ge=1.0, le=604800.0
    )


class WorldScheduleResponse(BaseModel):
    """One registered scheduled world update."""

    schedule_id: str
    chatbot_id: int
    tier: str
    interval_seconds: float


class StreamPiiRequest(BaseModel):
    """Buffered streaming placeholder restore (de-mask) over chunks.

    Stdlib port of the fork's ``StreamingRestorer`` rules: the
    caller supplies the vault as an explicit placeholder to
    original mapping (no storage on this side, one caller map
    per request). Restored text replaces the longest mapped
    placeholders first (``[PERSON_10]`` before ``[PERSON_1]``)
    and leaves unknown placeholders untouched. Chunk splits
    never emit half placeholders: content from the first
    unmatched ``[`` to the stream end stays buffered, and an
    unmatched ``[`` at the end flushes as literal text.
    """

    chunks: List[str] = Field(default_factory=list, max_length=100)
    vault: Dict[str, str] = Field(default_factory=dict, max_length=200)

    @model_validator(mode="after")
    def _validate_bounds(self) -> "StreamPiiRequest":
        for chunk in self.chunks:
            if len(chunk) > 8000:
                raise ValueError("chunk exceeds 8000 characters")
        for key, value in self.vault.items():
            if not 1 <= len(key) <= 64:
                raise ValueError("vault keys must be 1..64 characters")
            if not 1 <= len(value) <= 1000:
                raise ValueError(
                    "vault values must be 1..1000 characters"
                )
        return self


class StreamPiiResponse(BaseModel):
    """Restored chunks plus the placeholder occurrence count."""

    chunks: List[str] = Field(default_factory=list, max_length=200)
    restored: int = Field(default=0, ge=0)


def max_ws_message_chars() -> int:
    """Maximum characters allowed in one inbound LLM WebSocket message.

    Conservative default pending measured evidence of real prompt-length
    needs against target hardware context windows (see release issue
    S02). Override via AIRUNNER_LLM_WS_MAX_MESSAGE_CHARS.
    """
    return int(os.environ.get("AIRUNNER_LLM_WS_MAX_MESSAGE_CHARS", "16000"))


def max_ws_output_tokens() -> int:
    """Maximum ``max_tokens`` a caller may request over the LLM WebSocket.

    Override via AIRUNNER_LLM_WS_MAX_OUTPUT_TOKENS.
    """
    return int(os.environ.get("AIRUNNER_LLM_WS_MAX_OUTPUT_TOKENS", "4096"))


def default_rate_limit_max_requests() -> int:
    """Default per-principal message budget for the LLM WebSocket.

    Override via AIRUNNER_LLM_WS_RATE_LIMIT_MAX_REQUESTS.
    """
    return int(os.environ.get("AIRUNNER_LLM_WS_RATE_LIMIT_MAX_REQUESTS", "30"))


def default_rate_limit_window_seconds() -> float:
    """Sliding-window width, in seconds, for the LLM WebSocket rate limit.

    Override via AIRUNNER_LLM_WS_RATE_LIMIT_WINDOW_SECONDS.
    """
    return float(
        os.environ.get("AIRUNNER_LLM_WS_RATE_LIMIT_WINDOW_SECONDS", "60")
    )


def default_connection_rate_limit_max_requests() -> int:
    """Default per-connection message budget for the LLM WebSocket.

    Loopback callers are indistinguishable (one shared token), so one
    abusive local client could burn the shared per-principal budget
    for every local client (issue #2425). Each connection gets this
    smaller cap while the credential-keyed global cap stays looser.
    Override via AIRUNNER_LLM_WS_CONN_RATE_LIMIT_MAX_REQUESTS.
    """
    return int(
        os.environ.get(
            "AIRUNNER_LLM_WS_CONN_RATE_LIMIT_MAX_REQUESTS", "10"
        )
    )


class LLMStreamMessage(BaseModel):
    """Validated shape of one inbound ``/api/v1/llm/stream`` message.

    ``extra="forbid"``: an unrecognized field (e.g. a caller-supplied
    oversized payload stuffed into a field that isn't ``message``) must
    be rejected outright rather than silently ignored, since ignoring it
    would let arbitrary extra content bypass ``max_ws_message_chars``.
    """

    model_config = ConfigDict(extra="forbid")

    message: str
    model: Optional[str] = None
    gguf_runtime_profile: Optional[str] = None
    max_tokens: Optional[int] = None
    temperature: float = 0.7
    request_id: Optional[str] = Field(default=None, min_length=1, max_length=128)


class LLMStreamValidationError(ValueError):
    """A structurally valid but out-of-bounds LLM WebSocket message.

    Carries a fixed, deterministic ``code`` only; never the caller's
    message content, so it is safe to relay directly to the client.
    """

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def parse_stream_message(data: dict) -> LLMStreamMessage:
    """Parse and bound-check one inbound LLM WebSocket message.

    Raises ``pydantic.ValidationError`` for a malformed shape (wrong
    types/missing fields) and ``LLMStreamValidationError`` for a
    structurally valid message outside the configured size/token/
    temperature bounds. Neither exception embeds the message content.
    """
    parsed = LLMStreamMessage.model_validate(data)
    message = parsed.message.strip()
    if not message:
        raise LLMStreamValidationError("empty_message")
    if len(message) > max_ws_message_chars():
        raise LLMStreamValidationError("message_too_long")
    if parsed.max_tokens is None:
        # Omitted/null must resolve to a bounded default, not "no limit":
        # downstream code (llm_runtime.py) forwards this value straight
        # into the runtime's generation call, where None means unbounded
        # output rather than "use the server default" (release issue S02
        # review finding F4).
        parsed.max_tokens = max_ws_output_tokens()
    elif not (1 <= parsed.max_tokens <= max_ws_output_tokens()):
        raise LLMStreamValidationError("max_tokens_out_of_bounds")
    if not (0.0 <= parsed.temperature <= 2.0):
        raise LLMStreamValidationError("temperature_out_of_bounds")
    return parsed


class WebSocketRateLimiter:
    """Sliding-window per-principal admission control.

    Keyed by an authenticated-principal id (see ``hash_principal``), not
    the socket connection, so reconnecting with the same credential does
    not reset the caller's window. Tracked-principal count is capped
    (oldest evicted first) so a caller that varies its identity (e.g. an
    insecure-mode deployment reachable from multiple source hosts)
    cannot grow this table without bound.
    """

    _MAX_TRACKED_PRINCIPALS = 1000

    def __init__(
        self,
        *,
        max_requests: int,
        window_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_requests = max_requests
        self._window_seconds = window_seconds
        self._clock = clock
        self._history: Dict[str, List[float]] = {}

    def allow(self, principal: str) -> bool:
        """Return True and record one admitted request, else False."""
        now = self._clock()
        cutoff = now - self._window_seconds
        history = self._history.get(principal)
        if history is None:
            if len(self._history) >= self._MAX_TRACKED_PRINCIPALS:
                del self._history[next(iter(self._history))]
            history = []
            self._history[principal] = history
        else:
            while history and history[0] < cutoff:
                history.pop(0)
        if len(history) >= self._max_requests:
            return False
        history.append(now)
        return True


def hash_principal(prefix: str, secret: str) -> str:
    """Return a stable, non-reversible principal id for a credential."""
    digest = hashlib.sha256(secret.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}:{digest}"


__all__ = [
    "ChatCompletionRequest",
    "ChatCompletionResponse",
    "ChatMessage",
    "CheckpointClearResponse",
    "CheckpointListItem",
    "CheckpointListRequest",
    "CheckpointListResponse",
    "CheckpointLoadResponse",
    "CheckpointSaveRequest",
    "CheckpointSaveResponse",
    "CheckpointVersionItem",
    "CheckpointVersionsRequest",
    "CheckpointVersionsResponse",
    "MessageDeserializeRequest",
    "MessageDeserializeResponse",
    "MessageSerializeRequest",
    "MessageSerializeResponse",
    "CompletionRequest",
    "CompletionResponse",
    "DialogueRequest",
    "DialogueResponse",
    "LLMStreamMessage",
    "LLMStreamValidationError",
    "ModelInfo",
    "ModelLoadRequest",
    "RagIndexRequest",
    "WorldScheduleRequest",
    "WorldScheduleResponse",
    "WorldStatusResponse",
    "WorldTickChatbotContext",
    "WorldTickRequest",
    "WorldTickResponse",
    "StreamPiiRequest",
    "StreamPiiResponse",
    "WorldTickResultItem",
    "ToolCategoriesResponse",
    "ToolClassifierEvaluateRequest",
    "ToolClassifierEvaluateResponse",
    "ToolClassifierExample",
    "ToolClassifierScoreRequest",
    "ToolClassifierScoreResponse",
    "ToolClassifierTrainRequest",
    "ToolClassifierTrainResponse",
    "ToolClassifyRequest",
    "ToolClassifyResponse",
    "ToolExecuteRequest",
    "ToolExecuteResponse",
    "TurnAccumulateRequest",
    "TurnAccumulateResponse",
    "TurnRetrieveRequest",
    "TurnRetrieveResponse",
    "TurnRetrievalItem",
    "WebSocketRateLimiter",
    "default_connection_rate_limit_max_requests",
    "default_rate_limit_max_requests",
    "default_rate_limit_window_seconds",
    "hash_principal",
    "max_ws_message_chars",
    "max_ws_output_tokens",
    "parse_stream_message",
]
