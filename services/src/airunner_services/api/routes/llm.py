"""LLM API routes backed by the runtime registry."""

from __future__ import annotations

from fastapi import APIRouter

from .llm_contracts import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    CompletionRequest,
    CompletionResponse,
    DialogueRequest,
    DialogueResponse,
    ModelInfo,
    ModelLoadRequest,
    RagIndexRequest,
    ToolCategoriesResponse,
    ToolExecuteRequest,
    ToolExecuteResponse,
)
from .llm_generation_routes import router as generation_router
from .llm_local_routes import router as local_router
from .llm_model_routes import router as model_router
from .llm_rag_routes import router as rag_router
from .llm_stream_routes import router as stream_router
from .llm_dialogue_routes import router as dialogue_router
from .llm_tool_execution_routes import router as tool_router
from .llm_backfill_routes import router as backfill_router
from .llm_checkpointer_routes import router as checkpointer_router
from .llm_turn_bridge_routes import router as turn_bridge_router
from .llm_tool_classification_routes import (
    router as tool_classification_router,
)
from .llm_tool_classifier_routes import (
    router as tool_classifier_router,
)

router = APIRouter()
router.include_router(generation_router)
router.include_router(local_router)
router.include_router(model_router)
router.include_router(rag_router)
router.include_router(stream_router)
router.include_router(dialogue_router)
router.include_router(tool_router)
router.include_router(backfill_router)
router.include_router(checkpointer_router)
router.include_router(turn_bridge_router)
router.include_router(tool_classification_router)
router.include_router(tool_classifier_router)

__all__ = [
    "ChatCompletionRequest",
    "ChatCompletionResponse",
    "ChatMessage",
    "CompletionRequest",
    "CompletionResponse",
    "DialogueRequest",
    "DialogueResponse",
    "ModelInfo",
    "ModelLoadRequest",
    "RagIndexRequest",
    "ToolCategoriesResponse",
    "ToolExecuteRequest",
    "ToolExecuteResponse",
    "router",
]
