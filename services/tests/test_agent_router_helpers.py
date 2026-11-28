"""Unit tests for AgentRouter._execute_selected_agents.

The execution loop was extracted from route_task to keep it under
the long-function threshold. These tests pin the success,
timeout, error, and missing-agent paths of the helper.
"""

import asyncio
from unittest.mock import MagicMock

from airunner_services.agents.agent_router import AgentRouter


class FakeAgent:
    def __init__(self, result=None, error=None, hung=False):
        self.result = result
        self.error = error
        self.hung = hung

    async def execute_task(self, task, context):
        if self.hung:
            await asyncio.sleep(10)
        if self.error is not None:
            raise self.error
        return self.result


def _router(agents):
    router = AgentRouter.__new__(AgentRouter)
    router.logger = MagicMock()
    registry = MagicMock()
    registry.get.side_effect = lambda name: agents.get(name)
    router.registry = registry
    return router


def test_success_populates_results_and_scores():
    router = _router({"a": FakeAgent(result={"success": True})})
    results, used, scores = asyncio.run(
        router._execute_selected_agents([("a", 0.9)], "t", {}, 5)
    )
    assert used == ["a"]
    assert scores == {"a": 0.9}
    assert results == [
        {"agent": "a", "score": 0.9, "result": {"success": True}}
    ]


def test_timeout_records_error_not_used():
    router = _router({"a": FakeAgent(hung=True)})
    results, used, scores = asyncio.run(
        router._execute_selected_agents([("a", 0.9)], "t", {}, 0.01)
    )
    assert used == []
    assert scores == {}
    assert len(results) == 1
    assert "timed out" in results[0]["error"]


def test_generic_error_records_error():
    router = _router({"a": FakeAgent(error=RuntimeError("bad"))})
    results, used, scores = asyncio.run(
        router._execute_selected_agents([("a", 0.9)], "t", {}, 5)
    )
    assert used == []
    assert scores == {}
    assert results[0]["error"] == "bad"


def test_missing_agent_skipped():
    router = _router({})
    results, used, scores = asyncio.run(
        router._execute_selected_agents([("ghost", 0.5)], "t", {}, 5)
    )
    assert results == []
    assert used == []
    assert scores == {}


def test_route_task_no_candidates_fails():
    router = _router({})
    router.registry.find_agents_for_task = MagicMock(return_value=[])
    outcome = asyncio.run(router.route_task("t"))
    assert outcome["success"] is False
    assert outcome["error"] == "No suitable agents found"
    assert outcome["agents_used"] == []
