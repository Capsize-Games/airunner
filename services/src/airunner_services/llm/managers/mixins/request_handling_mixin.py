"""Request orchestration for LLM generation."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from airunner_services.database.models.llm_generator_settings import (
    LLMGeneratorSettings,
)
from airunner_services.llm.managers.request_preparation import (
    capture_request_settings_snapshot,
    extract_request_tool_defaults,
    normalize_requested_dtype,
    normalize_requested_service,
    restore_request_settings_snapshot,
)
from airunner_services.llm.managers.request_rag_preparation import (
    ensure_request_rag_files,
    load_rag_document_payload,
    prepare_request_rag,
)


#: Hard cap on caller-supplied system prompts. A rogue or runaway client
#: must not be able to stuff the context window via ``system_prompt``.
MAX_SYSTEM_PROMPT_CHARS = 8000


class ThinkingReasoningMixin:
    """Patch and restore per-request thinking/reasoning chat-model flags."""

    def _apply_request_thinking_override(
        self,
        llm_request: Any,
    ) -> list[tuple[Any, Any]]:
        """Patch thinking flags on active chat models for one request."""
        thinking_override = getattr(llm_request, "enable_thinking", None)
        thinking_patches: list[tuple[Any, Any]] = []
        if thinking_override is None:
            return thinking_patches

        targets = [self._chat_model]
        if self._workflow_manager:
            targets.append(getattr(self._workflow_manager, "_chat_model", None))
            targets.append(
                getattr(self._workflow_manager, "_original_chat_model", None)
            )

        for target in targets:
            if target is None or not hasattr(target, "enable_thinking"):
                continue
            try:
                thinking_patches.append(
                    (target, getattr(target, "enable_thinking"))
                )
                setattr(target, "enable_thinking", bool(thinking_override))
            except Exception:
                continue
        return thinking_patches

    def _restore_thinking_patches(
        self,
        thinking_patches: list[tuple[Any, Any]],
    ) -> None:
        """Restore chat-model thinking flags after request completion."""
        for target, original in thinking_patches:
            try:
                setattr(target, "enable_thinking", original)
            except Exception:
                continue

    def _apply_request_reasoning_effort_override(
        self,
        llm_request: Any,
    ) -> list[tuple[Any, Any]]:
        """Patch GPT-OSS reasoning effort on active chat models for one request."""
        reasoning_effort = getattr(llm_request, "reasoning_effort", None)
        if isinstance(reasoning_effort, str):
            reasoning_effort = reasoning_effort.strip().lower() or None
        if reasoning_effort not in {"low", "medium", "high"}:
            return []

        reasoning_patches: list[tuple[Any, Any]] = []
        targets = [self._chat_model]
        if self._workflow_manager:
            targets.append(getattr(self._workflow_manager, "_chat_model", None))
            targets.append(
                getattr(self._workflow_manager, "_original_chat_model", None)
            )

        for target in targets:
            if target is None or not hasattr(target, "reasoning_effort"):
                continue
            try:
                reasoning_patches.append(
                    (target, getattr(target, "reasoning_effort"))
                )
                setattr(target, "reasoning_effort", reasoning_effort)
            except Exception:
                continue

        return reasoning_patches

    def _restore_reasoning_effort_patches(
        self,
        reasoning_patches: list[tuple[Any, Any]],
    ) -> None:
        """Restore chat-model GPT-OSS reasoning effort after request completion."""
        for target, original in reasoning_patches:
            try:
                setattr(target, "reasoning_effort", original)
            except Exception:
                continue


class RequestHandlingMixin(ThinkingReasoningMixin):
    """Coordinate request-time model, tool, and RAG preparation."""

    def begin_request(self, request_id: Optional[str]) -> None:
        """Publish one request as active and reset its interruption state."""
        lock = self._request_state_lock
        with lock:
            self._current_request_id = request_id
            self._interrupted = False
            if self._chat_model and hasattr(self._chat_model, "set_interrupted"):
                self._chat_model.set_interrupted(False)
            if self._workflow_manager and hasattr(
                self._workflow_manager, "set_interrupted"
            ):
                self._workflow_manager.set_interrupted(False)

    def cancel_request(self, request_id: str) -> bool:
        """Interrupt only the request currently owned by this manager."""
        with self._request_state_lock:
            if self._current_request_id != request_id:
                return False
            self.do_interrupt()
            return True

    def handle_request(
        self,
        data: Dict,
        extra_context: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Handle one request with a temporary chatbot ownership snapshot."""
        had_snapshot = hasattr(self, "_request_chatbot")
        prior_snapshot = getattr(self, "_request_chatbot", None)
        self._request_chatbot = getattr(self, "chatbot", None)
        try:
            return self._handle_request_with_chatbot_snapshot(
                data,
                extra_context=extra_context,
            )
        finally:
            if had_snapshot:
                self._request_chatbot = prior_snapshot
            else:
                try:
                    del self._request_chatbot
                except AttributeError:
                    pass

    def _handle_request_with_chatbot_snapshot(
        self,
        data: Dict,
        extra_context: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Run setup, generation, and existing cleanup for one request."""
        self.logger.info("handle_request called on instance %s", id(self))
        self._invalidate_setting_cache(LLMGeneratorSettings)
        self._begin_request_snapshot(data)
        llm_request = self._finalize_llm_request_prompt(data)
        (
            settings_snapshot,
            request_settings_changed,
            request_tool_defaults,
            tools_filtered,
            selected_categories,
            system_prompt,
        ) = self._prepare_request_pre_generation(data, llm_request)
        return self._run_request_generation(
            data,
            llm_request,
            extra_context=extra_context,
            request_settings_changed=request_settings_changed,
            settings_snapshot=settings_snapshot,
            request_tool_defaults=request_tool_defaults,
            tools_filtered=tools_filtered,
            selected_categories=selected_categories,
            system_prompt=system_prompt,
        )

    def _finalize_llm_request_prompt(self, data: Dict) -> Any:
        """Attach the request's llm_request and sync its prompt field."""
        llm_request = data["request_data"].get("llm_request")
        self.llm_request = llm_request
        if llm_request is not None:
            try:
                setattr(
                    llm_request,
                    "prompt",
                    data["request_data"].get("prompt", ""),
                )
            except Exception:
                pass
        return llm_request

    def _prepare_request_pre_generation(
        self, data: Dict, llm_request: Any
    ) -> Any:
        """Capture settings, apply overrides, and stage tooling for one request."""
        settings_snapshot = capture_request_settings_snapshot(self)
        request_settings_changed = self._apply_request_overrides(llm_request)
        if request_settings_changed:
            self.unload()

        self._do_set_seed()
        self.load()

        request_tool_defaults = self._request_tool_defaults(data)

        self._prepare_request_memory(llm_request)
        self._prepare_request_conversation(data, llm_request)

        tools_filtered, selected_categories, system_prompt = (
            self._prepare_request_tooling(data, llm_request)
        )
        return (
            settings_snapshot,
            request_settings_changed,
            request_tool_defaults,
            tools_filtered,
            selected_categories,
            system_prompt,
        )

    def _run_request_generation(
        self,
        data: Dict,
        llm_request: Any,
        extra_context: Optional[Dict[str, Dict[str, Any]]] = None,
        *,
        request_settings_changed: bool,
        settings_snapshot: Any,
        request_tool_defaults: Any,
        tools_filtered: Any,
        selected_categories: Any,
        system_prompt: Any,
    ) -> Dict[str, Any]:
        """Run RAG/thinking/reasoning setup and generation with cleanup."""
        thinking_patches = []
        reasoning_patches = []

        try:
            uploaded_document_ids = self._prepare_request_rag(
                data, llm_request, selected_categories
            )
            rag_document_scope = self._request_rag_document_scope(
                llm_request, uploaded_document_ids
            )
            thinking_patches = self._apply_request_thinking_override(
                llm_request
            )
            reasoning_patches = (
                self._apply_request_reasoning_effort_override(llm_request)
            )

            if request_tool_defaults and self._tool_manager:
                self._tool_manager.set_request_tool_defaults(
                    request_tool_defaults
                )

            return self._do_generate(
                prompt=data["request_data"]["prompt"],
                action=data["request_data"]["action"],
                system_prompt=system_prompt,
                llm_request=data["request_data"]["llm_request"],
                extra_context=extra_context,
                skip_tool_setup=tools_filtered,
                rag_document_scope=rag_document_scope,
            )
        finally:
            self._restore_thinking_patches(thinking_patches)
            self._restore_reasoning_effort_patches(reasoning_patches)
            if request_tool_defaults and self._tool_manager:
                self._tool_manager.clear_request_tool_defaults()
            if request_settings_changed:
                restore_request_settings_snapshot(
                    self,
                    settings_snapshot,
                )
                self.unload()

    def _begin_request_snapshot(self, data: Dict) -> Any:
        """Begin one request's routing context and return its id."""
        request_id = data.get("request_id")
        if self._current_request_id != request_id:
            self.begin_request(request_id)
        if not request_id:
            self.logger.warning(
                "[REQUEST] Missing request_id on incoming request; "
                "streaming responses will not be routed"
            )
        else:
            self.logger.debug(
                "[REQUEST] Set _current_request_id=%s",
                self._current_request_id,
            )
        return request_id

    def _requested_service(self, llm_request: Any) -> Optional[str]:
        """Return the requested service override, if any."""
        return normalize_requested_service(
            getattr(llm_request, "model_service", None)
        )

    def _apply_request_overrides(self, llm_request: Any) -> bool:
        """Apply request-scoped settings overrides and report changes."""
        settings_changed = False
        desired_dtype = normalize_requested_dtype(
            getattr(llm_request, "dtype", None)
        )
        if desired_dtype:
            settings_changed = self._apply_requested_dtype(desired_dtype)

        desired_service = self._requested_service(llm_request)
        if desired_service:
            settings_changed = (
                self._apply_requested_service(desired_service, llm_request)
                or settings_changed
            )

        return settings_changed

    def _apply_requested_dtype(self, desired_dtype: str) -> bool:
        """Apply one request-scoped dtype override when it changes."""
        current_dtype = normalize_requested_dtype(
            getattr(self.llm_generator_settings, "dtype", None)
        )
        if current_dtype == desired_dtype:
            return False

        self.logger.info(
            "[LLM] Switching dtype %s -> %s for request",
            current_dtype,
            desired_dtype,
        )
        self.llm_generator_settings.dtype = desired_dtype
        return True

    def _prepare_request_memory(self, llm_request: Any) -> None:
        """Reset workflow memory when the request disables memory usage."""
        if not llm_request or getattr(llm_request, "use_memory", True):
            return

        self.logger.info(
            "use_memory=False - clearing conversation history for this "
            "request"
        )
        if self._workflow_manager:
            self._workflow_manager.clear_memory()

    def _prepare_request_conversation(
        self,
        data: Dict[str, Any],
        llm_request: Any,
    ) -> None:
        """Attach the request to the active conversation workflow state."""
        conversation = self._get_or_create_conversation(data)
        if not conversation:
            return

        ephemeral = bool(
            getattr(llm_request, "ephemeral_conversation", False)
        )
        if hasattr(self, "_update_workflow_with_conversation"):
            self._update_workflow_with_conversation(
                conversation,
                ephemeral=ephemeral,
            )
            return

        if self._workflow_manager:
            self._workflow_manager.set_conversation_id(
                conversation.id,
                ephemeral=ephemeral,
            )

    def _current_service(self) -> str:
        """Return the currently active LLM provider kind."""
        if getattr(self.llm_settings, "use_openrouter", False):
            return "openrouter"
        if getattr(self.llm_settings, "use_ollama", False):
            return "ollama"
        return "local"

    def _apply_requested_service(
        self,
        desired_service: str,
        llm_request: Any,
    ) -> bool:
        """Apply provider flags and request-level model overrides."""
        current_service = self._current_service()
        settings_changed = current_service != desired_service
        if current_service != desired_service:
            self.logger.info(
                "[LLM] Switching model_service %s -> %s for request",
                current_service,
                desired_service,
            )

        self.llm_settings.use_openrouter = desired_service == "openrouter"
        self.llm_settings.use_ollama = desired_service == "ollama"
        self.llm_settings.use_local_llm = desired_service == "local"

        api_model = getattr(llm_request, "api_model", None)
        if isinstance(api_model, str) and api_model.strip():
            api_model = api_model.strip()
            if desired_service == "openrouter":
                if getattr(self.llm_settings, "model", None) != api_model:
                    self.llm_settings.model = api_model
                    settings_changed = True
            elif desired_service == "ollama":
                if (
                    getattr(self.llm_settings, "ollama_model", None)
                    != api_model
                ):
                    self.llm_settings.ollama_model = api_model
                    settings_changed = True

        return settings_changed

    def _request_tool_defaults(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Build default tool arguments from request search hints."""
        request_data = data.get("request_data", {})
        if not isinstance(request_data, dict):
            return {}
        return extract_request_tool_defaults(request_data)

    def _prepare_request_tooling(
        self,
        data: Dict[str, Any],
        llm_request: Any,
    ) -> tuple[bool, List[str], Optional[str]]:
        """Apply per-request tool filtering and system prompt overrides."""
        tools_filtered = False
        selected_categories: List[str] = []
        system_prompt = self._request_system_prompt(llm_request)

        prompt = data["request_data"]["prompt"]
        action = data["request_data"].get("action")

        client_bound = self._bind_client_tools(llm_request, system_prompt)
        if client_bound is not None:
            return client_bound

        if llm_request:
            selected_categories = self._apply_tool_selection(
                llm_request, prompt, action
            )
            tools_filtered = True
        else:
            self.logger.info(
                "[LLM MANAGER DEBUG] NOT APPLYING FILTER - tool_categories "
                "is None"
            )
            self.logger.info("No tool filtering - using all tools")

        return tools_filtered, selected_categories, system_prompt

    def _request_system_prompt(self, llm_request):
        """Extract and truncate the per-request system prompt override."""
        system_prompt = None
        if llm_request:
            self.logger.info(
                "[LLM MANAGER DEBUG] llm_request.tool_categories=%s",
                llm_request.tool_categories,
            )
            if getattr(llm_request, "system_prompt", None):
                system_prompt = llm_request.system_prompt
                if len(system_prompt) > MAX_SYSTEM_PROMPT_CHARS:
                    self.logger.warning(
                        "Truncating oversized request system prompt "
                        "(%d chars > %d cap)",
                        len(system_prompt),
                        MAX_SYSTEM_PROMPT_CHARS,
                    )
                    system_prompt = system_prompt[:MAX_SYSTEM_PROMPT_CHARS]
                self.logger.info(
                    "Using custom system prompt from request: %s...",
                    system_prompt[:100],
                )
        return system_prompt

    def _bind_client_tools(self, llm_request, system_prompt):
        """Bind client-supplied tools, returning the early result if bound."""
        client_tools = getattr(llm_request, "client_tools", None) if (
            llm_request
        ) else None
        if not (client_tools and self._workflow_manager):
            return None
        self._workflow_manager.bind_client_tools(
            client_tools,
            tool_choice=getattr(llm_request, "client_tool_choice", None),
        )
        llm_request.tool_categories = []
        llm_request.force_tool = None
        return True, [], system_prompt

    def _apply_tool_selection(self, llm_request, prompt, action) -> list:
        """Build and apply the tool selection plan, returning categories."""
        selected_categories = getattr(llm_request, "tool_categories", None)
        allow_thinking = getattr(llm_request, "enable_thinking", None)
        if allow_thinking is None:
            allow_thinking = True
        plan = self._build_tool_selection_plan(
            prompt=prompt,
            tool_categories=selected_categories,
            action=action,
            force_tool=getattr(llm_request, "force_tool", None),
            allow_thinking=bool(allow_thinking),
            request_id=getattr(self, "_current_request_id", None),
            auto_select=selected_categories is None,
            raw_mode=getattr(llm_request, "raw_mode", False),
        )
        llm_request.tool_categories = plan.selected_categories
        llm_request.force_tool = plan.force_tool
        self.logger.info(
            "[LLM MANAGER DEBUG] APPLYING TOOL PLAN with %s",
            plan.selected_categories,
        )
        self._apply_tool_selection_plan(plan)
        return list(plan.selected_categories or [])
    def _prepare_request_rag(
        self,
        data: Dict[str, Any],
        llm_request: Any,
        selected_categories: List[str],
    ) -> tuple[str, ...]:
        """Ensure request-provided or inferred RAG files are indexed."""
        del data
        return prepare_request_rag(self, llm_request, selected_categories)

    def _request_rag_document_scope(
        self,
        llm_request: Any,
        uploaded_document_ids: tuple[str, ...] = (),
    ) -> Optional[tuple[str, ...]]:
        """Snapshot the selected chatbot and request documents for this run.

        ``None`` retains standalone workflow compatibility. A tuple, including
        an empty tuple, is an explicit request scope and must not widen search.
        """
        import hashlib
        import os

        from airunner_services.database.models.document import Document
        from airunner_services.database.models.target_files import TargetFiles
        from airunner_services.database.session import session_scope

        chatbot = (
            self._request_chatbot
            if hasattr(self, "_request_chatbot")
            else getattr(self, "chatbot", None)
        )
        chatbot_id = getattr(chatbot, "id", None)
        request_files = getattr(llm_request, "rag_files", None) or ()
        if chatbot_id is None and not request_files and not uploaded_document_ids:
            return None

        paths = set()
        with session_scope() as session:
            if chatbot_id is not None:
                paths.update(
                    row.file_path
                    for row in session.query(TargetFiles).filter_by(
                        chatbot_id=chatbot_id
                    ).all()
                    if row.file_path
                )
            for item in request_files:
                if isinstance(item, str):
                    paths.add(item)
                elif isinstance(item, dict):
                    path = item.get("path") or item.get("file_path")
                    if path:
                        paths.add(str(path))
            rows = (
                session.query(Document).filter(Document.path.in_(paths)).all()
                if paths
                else []
            )
            persistent_ids = tuple(
                sorted(
                    hashlib.md5(
                        os.path.normpath(os.path.abspath(row.path)).encode()
                    ).hexdigest()
                    for row in rows
                )
            )
            return tuple(sorted(set(persistent_ids) | set(uploaded_document_ids)))

    def _ensure_request_rag_files(self, rag_files: Any) -> None:
        """Load and index request-provided RAG files."""
        ensure_request_rag_files(self, rag_files)

    def _load_rag_document_payload(self, doc: Dict[str, Any]) -> None:
        """Load one request-provided document payload into RAG."""
        load_rag_document_payload(self, doc)
