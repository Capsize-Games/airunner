"""Service-owned settings for Large Language Model functionality."""

import os
from dataclasses import dataclass

# Match shared settings: packaged service imports do not load working-directory
# dotenv files unless development mode is explicitly enabled.
if os.environ.get("DEV_ENV", "0") == "1":
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass

from airunner_common.settings import (
    AIRUNNER_LLM_AGENT_MAX_FUNCTION_CALLS,
    AIRUNNER_LLM_AGENT_SUMMARIZE_AFTER_N_TURNS,
    AIRUNNER_LLM_AGENT_UPDATE_MOOD_AFTER_N_TURNS,
    AIRUNNER_LLM_OPENROUTER_MODEL,
    AIRUNNER_LLM_PERFORM_ANALYSIS,
    AIRUNNER_LLM_PERFORM_CONVERSATION_RAG,
    AIRUNNER_LLM_PERFORM_CONVERSATION_SUMMARY,
    AIRUNNER_LLM_PRINT_SYSTEM_PROMPT,
    AIRUNNER_LLM_UPDATE_USER_DATA_ENABLED,
    AIRUNNER_LLM_USE_CHATBOT_MOOD,
    AIRUNNER_LLM_USE_WEATHER_PROMPT,
    AIRUNNER_LLM_USE_YARN,
)


@dataclass
class LLMSettings:
    """Configuration options for local and API-backed LLM usage."""

    use_weather_prompt: bool = AIRUNNER_LLM_USE_WEATHER_PROMPT
    update_mood_after_n_turns: int = (
        AIRUNNER_LLM_AGENT_UPDATE_MOOD_AFTER_N_TURNS
    )
    summarize_after_n_turns: int = AIRUNNER_LLM_AGENT_SUMMARIZE_AFTER_N_TURNS
    perform_conversation_summary: bool = (
        AIRUNNER_LLM_PERFORM_CONVERSATION_SUMMARY
    )
    max_function_calls: int = AIRUNNER_LLM_AGENT_MAX_FUNCTION_CALLS
    model: str = AIRUNNER_LLM_OPENROUTER_MODEL
    print_llm_system_prompt: bool = AIRUNNER_LLM_PRINT_SYSTEM_PROMPT
    llm_perform_analysis: bool = AIRUNNER_LLM_PERFORM_ANALYSIS
    update_user_data_enabled: bool = AIRUNNER_LLM_UPDATE_USER_DATA_ENABLED
    use_chatbot_mood: bool = AIRUNNER_LLM_USE_CHATBOT_MOOD
    perform_conversation_rag: bool = AIRUNNER_LLM_PERFORM_CONVERSATION_RAG
    auto_extract_knowledge: bool = True

    core_facts_count: int = 10
    rag_facts_count: int = 5
    use_rag_for_facts: bool = True

    use_local_llm: bool = True
    use_openrouter: bool = False
    use_ollama: bool = False
    use_openai: bool = False

    use_yarn: bool = AIRUNNER_LLM_USE_YARN
    yarn_target_context: int = 0

    enable_thinking: bool = True

    ollama_model: str = "llama2"
    ollama_base_url: str = "http://localhost:11434"

    openai_model: str = "gpt-4"

    # Engine delegation hook (contract v1, additive). When
    # ``use_engine`` is true the factory builds a client that
    # delegates DIALOGUE to ``POST /api/v1/llm/dialogue`` on the
    # configured engine. Default OFF: existing providers are
    # unaffected. ``engine_base_url`` is operator-configured (a
    # loopback or container-name URL is allowed); ``engine_api_key``
    # is sent as a bearer token when non-empty.
    use_engine: bool = False
    engine_base_url: str = ""
    engine_api_key: str = ""

    @property
    def use_api(self) -> bool:
        """Return whether any remote API backend is active."""
        return bool(
            getattr(self, "use_openrouter", False)
            or getattr(self, "use_openai", False)
            or getattr(self, "use_ollama", False)
            or getattr(self, "use_engine", False)
        )


AIRUNNER_LLM_USE_OPENAI = False


__all__ = ["AIRUNNER_LLM_USE_OPENAI", "LLMSettings"]
