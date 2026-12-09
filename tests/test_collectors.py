"""Unit tests for HackerNewsCollector, RemoteOKCollector, and collector registry."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.collectors import (
    HackerNewsCollector,
    RemoteOKCollector,
    build_collectors,
    list_registered_collectors,
)
from app.core.config import Settings

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
SINCE = NOW - timedelta(hours=168)


async def test_hackernews_collector_queries_and_hiring_threads() -> None:
    fresh_ts = int((NOW - timedelta(hours=3)).timestamp())
    ten_days_ago_ts = int((NOW - timedelta(days=10)).timestamp())
    fifteen_days_ago_ts = int((NOW - timedelta(days=15)).timestamp())
    thread_ts = int((NOW - timedelta(days=5)).timestamp())
    stale_ts = int((NOW - timedelta(hours=180)).timestamp())
    story_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal story_attempts
        params = dict(request.url.params)
        tags = params.get("tags", "")

        if tags == "(story,ask_hn)":
            story_attempts += 1
            if story_attempts == 1:
                return httpx.Response(500, text="Algolia transient error")
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "objectID": "hn_story_1",
                            "title": "Ask HN: Best agency for LLM workflow automation?",
                            "story_text": "We need help automating<p>our support &amp; CRM.",
                            "author": "cto_hn",
                            "created_at_i": fresh_ts,
                            "points": 15,
                            "num_comments": 4,
                            "_tags": ["story", "ask_hn"],
                        },
                        {
                            "objectID": "hn_stale",
                            "title": "Ask HN: Old post",
                            "story_text": "Too old",
                            "created_at_i": stale_ts,
                        },
                    ]
                },
            )

        if tags == "story,author_whoishiring":
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "objectID": "999001",
                            "title": "Ask HN: Freelancer? Seeking freelancer? (December 2026)",
                            "created_at_i": thread_ts,
                        },
                        {
                            "objectID": "999002",
                            "title": "Ask HN: Who wants to be hired? (December 2026)",
                            "created_at_i": thread_ts,
                        },
                        {
                            "objectID": "999003",
                            "title": "Ask HN: Who is hiring? (December 2026)",
                            "created_at_i": thread_ts,
                        },
                    ]
                },
            )

        if tags == "comment,story_999001":
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "objectID": "hn_comment_1",
                            "author": "vp_eng",
                            "comment_text": (
                                "Acme | Remote | SEEKING FREELANCER<p>"
                                "Building an AI agent &amp; RAG pipeline with n8n."
                            ),
                            "created_at_i": ten_days_ago_ts,
                            "story_id": 999001,
                            "parent_id": 999001,
                        },
                        {
                            "objectID": "hn_comment_too_old",
                            "author": "old_poster",
                            "comment_text": "OldCo | SEEKING FREELANCER | 15 days ago",
                            "created_at_i": fifteen_days_ago_ts,
                            "story_id": 999001,
                            "parent_id": 999001,
                        },
                        {
                            "objectID": "hn_child_reply",
                            "author": "candidate_1",
                            "comment_text": "Hello. I applied for the role!",
                            "created_at_i": fresh_ts,
                            "story_id": 999001,
                            "parent_id": 888777,
                        },
                    ]
                },
            )

        if tags == "comment,story_999003":
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "objectID": "hn_hiring_1",
                            "author": "startup_cto",
                            "comment_text": "DocsDocs | AI Automation Engineer | REMOTE",
                            "created_at_i": fresh_ts,
                            "story_id": 999003,
                            "parent_id": 999003,
                        }
                    ]
                },
            )

        if tags == "comment" and params.get("query") == "SEEKING FREELANCER":
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "objectID": "hn_comment_1",  # Duplicate of thread hit
                            "author": "vp_eng",
                            "comment_text": "Acme | Remote | SEEKING FREELANCER",
                            "created_at_i": fresh_ts,
                            "story_id": 999001,
                            "parent_id": 999001,
                        },
                        {
                            "objectID": "hn_freelance_extra",
                            "author": "ops_lead",
                            "comment_text": "SEEKING FREELANCER | Build FastAPI RAG bot",
                            "created_at_i": fresh_ts,
                            "story_id": 999001,
                            "parent_id": 999001,
                        },
                    ]
                },
            )

        return httpx.Response(200, json={"hits": []})

    collector = HackerNewsCollector(
        queries=["AI agent"],
        hits_per_query=10,
        include_hiring_threads=True,
        max_attempts=3,
        retry_min_wait=0.0,
        retry_max_wait=0.0,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        posts = await collector.fetch_posts(client, since=SINCE)

    assert story_attempts == 2
    assert [p.external_id for p in posts] == [
        "hn_story_1",
        "hn_comment_1",
        "hn_hiring_1",
        "hn_freelance_extra",
    ]
    assert posts[0].source_channel == "Ask HN"
    assert posts[0].body == "We need help automating\nour support & CRM."
    assert posts[1].title == "Acme | Remote | SEEKING FREELANCER"
    assert posts[1].body == (
        "Acme | Remote | SEEKING FREELANCER\nBuilding an AI agent & RAG pipeline with n8n."
    )
    assert posts[1].url == "https://news.ycombinator.com/item?id=hn_comment_1"


async def test_remoteok_collector_skips_disclaimer_parses_html_and_respects_freshness() -> None:
    captured_user_agents: list[str] = []
    fresh_epoch = int((NOW - timedelta(hours=6)).timestamp())
    fresh_iso = (NOW - timedelta(hours=12)).isoformat()
    stale_epoch = int((NOW - timedelta(hours=180)).timestamp())

    def handler(request: httpx.Request) -> httpx.Response:
        captured_user_agents.append(request.headers.get("user-agent", ""))
        return httpx.Response(
            200,
            json=[
                {
                    "legal": "API Terms of Service - please link back to Remote OK",
                    "last_updated": fresh_epoch,
                },
                {
                    "id": "104501",
                    "epoch": fresh_epoch,
                    "company": "Nexus AI",
                    "position": "Senior AI Agent & Python Engineer",
                    "description": "<p>Build LLM agents &amp; FastAPI pipelines.</p><br>Remote.",
                    "tags": ["ai", "llm", "python"],
                    "url": "https://remoteok.com/remote-jobs/104501",
                    "apply_url": "https://remoteok.com/l/104501",
                    "location": "Worldwide",
                    "salary_min": 120000,
                    "salary_max": 160000,
                },
                {
                    "id": "104502",
                    "date": fresh_iso,
                    "company": "DataPulse",
                    "position": "Web Scraping & Automation Specialist",
                    "description": "<div>Maintain crawlers and n8n workflows.</div>",
                    "tags": ["scraping", "automation"],
                    "apply_url": "https://datapulse.example/apply",
                },
                {
                    "id": "104501",  # Duplicate ID should be ignored
                    "epoch": fresh_epoch,
                    "company": "Nexus AI",
                    "position": "Duplicate role",
                    "description": "Duplicate",
                },
                {
                    "id": "104503",
                    "epoch": stale_epoch,
                    "company": "OldCorp",
                    "position": "AI Engineer",
                    "description": "Expired listing",
                    "tags": ["ai"],
                },
            ],
        )

    collector = RemoteOKCollector(
        user_agent="RobomateTest/1.0",
        max_jobs=10,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        posts = await collector.fetch_posts(client, since=SINCE)

    assert captured_user_agents == ["RobomateTest/1.0"]
    assert [p.external_id for p in posts] == ["104501", "104502"]

    first = posts[0]
    assert first.source == "remoteok"
    assert first.source_channel == "RemoteOK"
    assert first.title == "Senior AI Agent & Python Engineer at Nexus AI"
    assert first.author == "Nexus AI"
    assert first.body == "Build LLM agents & FastAPI pipelines.\n\nRemote."
    assert first.url == "https://remoteok.com/remote-jobs/104501"
    assert first.raw_metadata["tags"] == ["ai", "llm", "python"]
    assert first.raw_metadata["position"] == "Senior AI Agent & Python Engineer"

    second = posts[1]
    assert second.url == "https://datapulse.example/apply"
    assert second.body == "Maintain crawlers and n8n workflows."


async def test_remoteok_collector_retries_transient_503_and_respects_max_jobs() -> None:
    attempts = 0
    fresh_epoch = int((NOW - timedelta(hours=1)).timestamp())

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, text="Upstream busy")
        return httpx.Response(
            200,
            json=[
                {"legal": "Disclaimer"},
                {
                    "id": "201",
                    "epoch": fresh_epoch,
                    "company": "Alpha",
                    "position": "LLM Engineer",
                    "description": "Build RAG agents.",
                },
                {
                    "id": "202",
                    "epoch": fresh_epoch,
                    "company": "Beta",
                    "position": "Python Automation Dev",
                    "description": "Build FastAPI services.",
                },
            ],
        )

    collector = RemoteOKCollector(
        max_jobs=1,
        max_attempts=3,
        retry_min_wait=0.0,
        retry_max_wait=0.0,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        posts = await collector.fetch_posts(client, since=SINCE)

    assert attempts == 2
    assert [p.external_id for p in posts] == ["201"]


def test_collector_registry_builds_enabled_and_rejects_unknown() -> None:
    registered = list_registered_collectors()
    assert registered == ["hackernews", "remoteok"]

    settings = Settings(enabled_collectors=["hackernews", "remoteok"])
    collectors = build_collectors(settings)
    assert [c.source_name for c in collectors] == ["hackernews", "remoteok"]

    bad_settings = Settings(enabled_collectors=["unknown_board"])
    with pytest.raises(ValueError, match="Unknown collector"):
        build_collectors(bad_settings)


async def test_remoteok_collector_handles_overflow_epoch_and_relative_url() -> None:
    fresh_epoch = int((NOW - timedelta(hours=2)).timestamp())

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {"legal": "Disclaimer"},
                {
                    "id": "301",
                    "epoch": 999999999999999999,
                    "company": "BrokenDate",
                    "position": "AI Engineer",
                    "description": "Invalid epoch",
                },
                {
                    "id": "302",
                    "epoch": fresh_epoch,
                    "company": "RelCo",
                    "position": "AI Agent Engineer",
                    "description": "Build LLM workflows.",
                    "url": "/remote-jobs/302-relco",
                },
            ],
        )

    collector = RemoteOKCollector()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        posts = await collector.fetch_posts(client, since=SINCE)

    assert [p.external_id for p in posts] == ["302"]
    assert posts[0].url == "https://remoteok.com/remote-jobs/302-relco"
