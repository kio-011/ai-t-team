"""Инструмент web_search: переключение бэкендов, очистка результатов, лимиты."""

from __future__ import annotations

import asyncio
import json

import httpx

from agent_core.contracts import ExecutionContext, ToolCall
from agent_core.tools import ToolExecutor, ToolRegistry
from integrations import web_search as ws


def context(user: str = "u1") -> ExecutionContext:
    return ExecutionContext(user, "c1", "t1", "web", asyncio.Event())


def searx_payload(*items) -> dict:
    return {"results": [{"title": t, "url": u, "content": c} for t, u, c in items]}


def make_http(routes: dict[str, httpx.Response | Exception], calls: list | None = None):
    """Клиент, отвечающий по хосту запроса: searxng / api.tavily.com."""

    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        answer = routes[request.url.host]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def tool(http, **env) -> ws.WebSearch:
    registry = ToolRegistry()
    search = ws.register_web_search(registry, http, env)
    assert search is not None
    return search


OK_SEARX = httpx.Response(
    200, json=searx_payload(("Python 3.15.3", "https://www.python.org/downloads/", "Release"))
)
OK_TAVILY = httpx.Response(
    200,
    json={
        "answer": "не должен использоваться",
        "results": [{"title": "T", "url": "https://tavily.example/x", "content": "c"}],
    },
)


async def test_searxng_is_used_first_and_tavily_not_called():
    calls: list = []
    http = make_http({"searxng": OK_SEARX, "api.tavily.com": OK_TAVILY}, calls)
    search = tool(http, NEMO_SEARXNG_URL="http://searxng:8080", TAVILY_API_KEY="k")
    result = await search.run({"query": "python"}, context())
    assert result.error is None
    assert result.data["backend"] == "searxng"
    assert result.data["results"][0]["url"] == "https://www.python.org/downloads/"
    assert {call.url.host for call in calls} == {"searxng"}
    assert "answer" not in json.dumps(result.data)


async def test_falls_back_to_tavily_on_error_and_on_empty_result():
    for first in (
        httpx.ConnectError("down"),
        httpx.Response(503),
        httpx.Response(200, json={"results": []}),
        httpx.Response(200, text="not json"),
    ):
        http = make_http({"searxng": first, "api.tavily.com": OK_TAVILY})
        search = tool(http, NEMO_SEARXNG_URL="http://searxng:8080", TAVILY_API_KEY="k")
        result = await search.run({"query": "q"}, context())
        assert result.error is None, first
        assert result.data["backend"] == "tavily"


async def test_all_backends_failing_returns_error_but_empty_is_not_error():
    down = make_http(
        {"searxng": httpx.Response(500), "api.tavily.com": httpx.ConnectTimeout("t")}
    )
    search = tool(down, NEMO_SEARXNG_URL="http://searxng:8080", TAVILY_API_KEY="k")
    result = await search.run({"query": "q"}, context())
    assert result.error and result.error.code == "search_unavailable"

    empty = make_http({"searxng": httpx.Response(200, json={"results": []})})
    search = tool(empty, NEMO_SEARXNG_URL="http://searxng:8080")
    result = await search.run({"query": "q"}, context())
    assert result.error is None and result.data["results"] == []


async def test_tavily_key_is_sent_in_header_not_url_and_topic_is_passed():
    calls: list = []
    http = make_http({"api.tavily.com": OK_TAVILY}, calls)
    search = tool(http, TAVILY_API_KEY="secret-key")
    await search.run({"query": "q", "topic": "news", "time_range": "day"}, context())
    (request,) = calls
    assert request.headers["authorization"] == "Bearer secret-key"
    assert "secret-key" not in str(request.url)
    body = json.loads(request.content)
    assert body["topic"] == "news" and body["time_range"] == "day"
    assert "include_answer" not in body


async def test_searxng_params_use_engines_for_general_and_category_for_news():
    calls: list = []
    http = make_http({"searxng": OK_SEARX}, calls)
    search = tool(http, NEMO_SEARXNG_URL="http://searxng:8080")
    await search.run({"query": "q"}, context())
    await search.run({"query": "q", "topic": "news", "time_range": "week"}, context())
    general, news = (dict(call.url.params) for call in calls)
    assert general["engines"] == ws.DEFAULT_ENGINES and general["format"] == "json"
    assert news["categories"] == "news" and "engines" not in news and news["time_range"] == "week"


async def test_results_are_sanitized_deduplicated_and_limited():
    payload = searx_payload(
        ("ok", "https://a.example/1", "x" * 2000),
        ("dup", "https://a.example/1", "again"),
        ("js", "javascript:alert(1)", "bad"),
        ("file", "file:///etc/passwd", "bad"),
        ("nohost", "https://", "bad"),
        ("ctrl\x00\x07 title\n\nwith   spaces", "https://b.example/2", "line\x1b[31mred"),
        ("three", "https://c.example/3", "c"),
    )
    http = make_http({"searxng": httpx.Response(200, json=payload)})
    search = tool(http, NEMO_SEARXNG_URL="http://searxng:8080")
    result = await search.run({"query": "q", "max_results": 2}, context())
    items = result.data["results"]
    assert [item["url"] for item in items] == ["https://a.example/1", "https://b.example/2"]
    assert len(items[0]["snippet"]) <= ws.MAX_SNIPPET_CHARS
    assert items[1]["title"] == "ctrl title with spaces"
    assert "\x1b" not in items[1]["snippet"]
    assert "недоверенный" in result.data["notice"]


async def test_rate_limit_is_per_user_and_expires():
    now = [0.0]
    http = make_http({"searxng": OK_SEARX})
    registry = ToolRegistry()
    ws.register_web_search(registry, http, {"NEMO_SEARXNG_URL": "http://searxng:8080"})
    search = ws.WebSearch(
        ws.build_backends(http, {"NEMO_SEARXNG_URL": "http://searxng:8080"}),
        rate_limit=2,
        rate_window=60,
        clock=lambda: now[0],
    )
    assert (await search.run({"query": "q"}, context("a"))).error is None
    assert (await search.run({"query": "q"}, context("a"))).error is None
    blocked = await search.run({"query": "q"}, context("a"))
    assert blocked.error and blocked.error.code == "rate_limited"
    assert (await search.run({"query": "q"}, context("b"))).error is None
    now[0] = 61.0
    assert (await search.run({"query": "q"}, context("a"))).error is None


def test_tool_is_not_registered_without_backends():
    registry = ToolRegistry()
    assert ws.register_web_search(registry, httpx.AsyncClient(), {}) is None
    assert registry.get("web_search") is None


def test_backend_order_is_searxng_then_tavily():
    http = httpx.AsyncClient()
    backends = ws.build_backends(
        http, {"NEMO_SEARXNG_URL": "http://s", "TAVILY_API_KEY": "k", "NEMO_SEARCH_TIMEOUT": "3"}
    )
    assert [backend.name for backend in backends] == ["searxng", "tavily"]


async def test_tool_works_through_executor_with_schema_validation():
    http = make_http({"searxng": OK_SEARX})
    registry = ToolRegistry()
    ws.register_web_search(registry, http, {"NEMO_SEARXNG_URL": "http://searxng:8080"})
    executor = ToolExecutor(registry)

    ok = await executor.execute(
        ToolCall("1", "web_search", json.dumps({"query": "python", "max_results": 3})), context()
    )
    assert json.loads(ok.content)["data"]["backend"] == "searxng"

    for bad in ({}, {"query": ""}, {"query": "x" * 301}, {"query": "q", "max_results": 99},
                {"query": "q", "topic": "weird"}, {"query": "q", "extra": 1}):
        reply = await executor.execute(ToolCall("2", "web_search", json.dumps(bad)), context())
        assert json.loads(reply.content)["error"]["code"] == "invalid_arguments", bad
