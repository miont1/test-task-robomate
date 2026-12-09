"""Hacker News Algolia API collector for Ask HN, stories, and hiring threads."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential

from app.collectors.base import (
    BaseCollector,
    RawPost,
    clean_html_text,
    is_retryable_http_error,
    register_collector,
)
from app.core.config import Settings
from app.core.http import sanitize_http_error
from app.core.logging import get_logger

logger = get_logger(__name__)

_ALGOLIA_SEARCH_BY_DATE_URL = "https://hn.algolia.com/api/v1/search_by_date"
_STORY_QUERY_CONCURRENCY = 4
_MAX_THREAD_PAGES = 3
_MAX_COMMENT_TITLE_LEN = 240


class HackerNewsCollector(BaseCollector):
    """Fetch recent HN Ask/Story queries and Who Is Hiring/Freelancer thread comments."""

    source_name: ClassVar[str] = "hackernews"

    def __init__(
        self,
        *,
        queries: list[str],
        hits_per_query: int = 25,
        include_hiring_threads: bool = True,
        freshness_hours: int = 168,
        freelancer_freshness_hours: int = 336,
        max_attempts: int = 3,
        retry_min_wait: float = 1.0,
        retry_max_wait: float = 8.0,
    ) -> None:
        self._queries = [query.strip() for query in queries if query.strip()]
        self._hits_per_query = hits_per_query
        self._include_hiring_threads = include_hiring_threads
        self._freshness_hours = freshness_hours
        self._freelancer_freshness_hours = freelancer_freshness_hours
        self._max_attempts = max_attempts
        self._retry_min_wait = retry_min_wait
        self._retry_max_wait = retry_max_wait

    @classmethod
    def from_settings(cls, settings: Settings) -> HackerNewsCollector:
        """Build a HackerNewsCollector from application settings."""
        return cls(
            queries=settings.hn_queries,
            hits_per_query=settings.hn_hits_per_query,
            include_hiring_threads=settings.hn_include_hiring_threads,
            freshness_hours=settings.freshness_hours,
            freelancer_freshness_hours=settings.hn_freelancer_freshness_hours,
        )

    async def _query_algolia_page(
        self,
        client: httpx.AsyncClient,
        params: dict[str, str],
    ) -> tuple[list[dict[str, Any]], int]:
        """Execute an Algolia search_by_date query and return (hits, nbPages)."""
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(self._max_attempts),
            wait=wait_exponential(
                multiplier=1,
                min=self._retry_min_wait,
                max=self._retry_max_wait,
            ),
            retry=retry_if_exception(is_retryable_http_error),
            reraise=True,
        ):
            with attempt:
                response = await client.get(
                    _ALGOLIA_SEARCH_BY_DATE_URL,
                    params=params,
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    return [], 0
                hits = payload.get("hits", [])
                nb_pages_raw = payload.get("nbPages", 1)
                nb_pages = int(nb_pages_raw) if isinstance(nb_pages_raw, (int, float)) else 1
                clean_hits = [hit for hit in hits if isinstance(hit, dict)]
                return clean_hits, nb_pages
        return [], 0

    async def _query_algolia(
        self,
        client: httpx.AsyncClient,
        params: dict[str, str],
    ) -> list[dict[str, Any]]:
        """Execute a single-page Algolia search_by_date query."""
        hits, _nb_pages = await self._query_algolia_page(client, params)
        return hits

    def _parse_story_hit(
        self,
        hit: dict[str, Any],
        *,
        query: str,
        since: datetime,
    ) -> RawPost | None:
        """Normalize a story or Ask HN Algolia hit."""
        object_id = str(hit.get("objectID") or "").strip()
        raw_title = str(hit.get("title") or "").strip()
        created_at_i = hit.get("created_at_i")
        if not object_id or not raw_title or not isinstance(created_at_i, (int, float)):
            return None

        published_at = datetime.fromtimestamp(float(created_at_i), tz=UTC)
        if published_at < since:
            return None

        body = clean_html_text(hit.get("story_text"))
        author = str(hit.get("author") or "").strip() or None
        is_ask_hn = raw_title.lower().startswith("ask hn")
        channel = "Ask HN" if is_ask_hn else "HN Story"

        return RawPost(
            source=self.source_name,
            source_channel=channel,
            external_id=object_id,
            url=f"https://news.ycombinator.com/item?id={object_id}",
            author=author[:150] if author else None,
            title=raw_title[:500],
            body=body,
            published_at=published_at,
            raw_metadata={
                "query": query,
                "points": hit.get("points"),
                "num_comments": hit.get("num_comments"),
                "external_url": hit.get("url"),
                "tags": hit.get("_tags", []),
            },
        )

    def _parse_comment_hit(
        self,
        hit: dict[str, Any],
        *,
        thread_title: str,
        since: datetime,
    ) -> RawPost | None:
        """Normalize a top-level comment from an official Who is Hiring / Freelancer thread."""
        story_id = hit.get("story_id")
        parent_id = hit.get("parent_id")
        if story_id is not None and parent_id is not None and str(parent_id) != str(story_id):
            # Ignore nested replies (e.g. candidate "I applied" follow-ups).
            return None

        object_id = str(hit.get("objectID") or "").strip()
        created_at_i = hit.get("created_at_i")
        body = clean_html_text(hit.get("comment_text"))
        if not object_id or not body or not isinstance(created_at_i, (int, float)):
            return None

        published_at = datetime.fromtimestamp(float(created_at_i), tz=UTC)
        if published_at < since:
            return None

        first_line = next((line for line in body.splitlines() if line.strip()), body)
        title = first_line[:_MAX_COMMENT_TITLE_LEN].strip()
        author = str(hit.get("author") or "").strip() or None

        return RawPost(
            source=self.source_name,
            source_channel=thread_title[:120],
            external_id=object_id,
            url=f"https://news.ycombinator.com/item?id={object_id}",
            author=author[:150] if author else None,
            title=title,
            body=body,
            published_at=published_at,
            raw_metadata={
                "story_id": hit.get("story_id"),
                "parent_id": hit.get("parent_id"),
                "thread_title": thread_title,
            },
        )

    async def _fetch_thread_pages(
        self,
        client: httpx.AsyncClient,
        *,
        story_id: str,
        since_ts: int,
        hits_limit: int,
    ) -> list[dict[str, Any]]:
        """Fetch up to _MAX_THREAD_PAGES pages of comments for a hiring thread."""
        all_hits: list[dict[str, Any]] = []
        for page in range(_MAX_THREAD_PAGES):
            params = {
                "tags": f"comment,story_{story_id}",
                "numericFilters": f"created_at_i>{since_ts}",
                "hitsPerPage": str(hits_limit),
            }
            if page > 0:
                params["page"] = str(page)
            hits, nb_pages = await self._query_algolia_page(client, params)
            all_hits.extend(hits)
            if nb_pages <= page + 1 or len(hits) < hits_limit:
                break
        return all_hits

    async def _fetch_hiring_thread_comments(
        self,
        client: httpx.AsyncClient,
        *,
        since: datetime,
        since_ts: int,
        freelancer_since: datetime,
        freelancer_since_ts: int,
    ) -> list[RawPost]:
        """Discover recent Who is Hiring / Freelancer threads and pull fresh comments."""
        thread_cutoff = since - timedelta(days=35)
        try:
            threads = await self._query_algolia(
                client,
                {
                    "tags": "story,author_whoishiring",
                    "hitsPerPage": "6",
                },
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "Failed to fetch HN whoishiring parent threads: %s",
                sanitize_http_error(exc, service_name="HackerNews"),
            )
            threads = []

        collected: list[RawPost] = []
        known_thread_titles: dict[str, str] = {}
        for thread in threads:
            story_id = str(thread.get("objectID") or "").strip()
            thread_title = str(thread.get("title") or "").strip()
            created_at_i = thread.get("created_at_i")
            if not story_id or not thread_title or not isinstance(created_at_i, (int, float)):
                continue

            title_lower = thread_title.lower()
            if "who wants to be hired" in title_lower:
                continue
            is_freelancer_thread = "freelancer" in title_lower
            if "who is hiring" not in title_lower and not is_freelancer_thread:
                continue

            known_thread_titles[story_id] = thread_title

            thread_published = datetime.fromtimestamp(float(created_at_i), tz=UTC)
            if thread_published < thread_cutoff:
                continue

            effective_since = freelancer_since if is_freelancer_thread else since
            effective_since_ts = freelancer_since_ts if is_freelancer_thread else since_ts
            hits_limit = (
                max(self._hits_per_query, 50) if is_freelancer_thread else self._hits_per_query
            )
            try:
                comments = await self._fetch_thread_pages(
                    client,
                    story_id=story_id,
                    since_ts=effective_since_ts,
                    hits_limit=hits_limit,
                )
            except httpx.HTTPError as exc:
                logger.warning(
                    "Failed to fetch comments for HN thread %s (%s): %s",
                    story_id,
                    thread_title,
                    sanitize_http_error(exc, service_name="HackerNews"),
                )
                continue

            for comment in comments:
                parsed = self._parse_comment_hit(
                    comment,
                    thread_title=thread_title,
                    since=effective_since,
                )
                if parsed is not None:
                    collected.append(parsed)

        # Targeted fallback query to capture direct SEEKING FREELANCER comments across HN.
        try:
            freelancer_hits = await self._query_algolia(
                client,
                {
                    "query": "SEEKING FREELANCER",
                    "tags": "comment",
                    "numericFilters": f"created_at_i>{freelancer_since_ts}",
                    "hitsPerPage": str(self._hits_per_query),
                },
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "Failed targeted HN SEEKING FREELANCER search: %s",
                sanitize_http_error(exc, service_name="HackerNews"),
            )
            freelancer_hits = []

        for comment in freelancer_hits:
            story_id_str = str(comment.get("story_id") or "").strip()
            resolved_title = (
                known_thread_titles.get(story_id_str)
                or str(comment.get("story_title") or "").strip()
                or "HN Comment"
            )
            parsed = self._parse_comment_hit(
                comment,
                thread_title=resolved_title,
                since=freelancer_since,
            )
            if parsed is not None:
                collected.append(parsed)

        return collected

    async def _fetch_story_query(
        self,
        client: httpx.AsyncClient,
        semaphore: asyncio.Semaphore,
        *,
        query: str,
        since_utc: datetime,
        since_ts: int,
    ) -> list[RawPost]:
        """Run one story/Ask HN Algolia query under a bounded concurrency semaphore."""
        async with semaphore:
            try:
                hits = await self._query_algolia(
                    client,
                    {
                        "query": query,
                        "tags": "(story,ask_hn)",
                        "numericFilters": f"created_at_i>{since_ts}",
                        "hitsPerPage": str(self._hits_per_query),
                    },
                )
            except httpx.HTTPError as exc:
                logger.warning(
                    "HN story search failed for query '%s': %s",
                    query,
                    sanitize_http_error(exc, service_name="HackerNews"),
                )
                return []

        results: list[RawPost] = []
        for hit in hits:
            parsed = self._parse_story_hit(hit, query=query, since=since_utc)
            if parsed is not None:
                results.append(parsed)
        return results

    async def fetch_posts(
        self,
        client: httpx.AsyncClient,
        *,
        since: datetime,
    ) -> list[RawPost]:
        """Collect recent HN stories and hiring comments with cross-query deduplication."""
        since_utc = since.replace(tzinfo=UTC) if since.tzinfo is None else since.astimezone(UTC)
        since_ts = int(since_utc.timestamp())
        extra_freelancer_hours = max(0, self._freelancer_freshness_hours - self._freshness_hours)
        freelancer_since = since_utc - timedelta(hours=extra_freelancer_hours)
        freelancer_since_ts = int(freelancer_since.timestamp())

        semaphore = asyncio.Semaphore(_STORY_QUERY_CONCURRENCY)
        query_batches = await asyncio.gather(
            *(
                self._fetch_story_query(
                    client,
                    semaphore,
                    query=query,
                    since_utc=since_utc,
                    since_ts=since_ts,
                )
                for query in self._queries
            )
        )

        seen_ids: set[str] = set()
        posts: list[RawPost] = []
        for batch in query_batches:
            for post in batch:
                if post.external_id in seen_ids:
                    continue
                seen_ids.add(post.external_id)
                posts.append(post)

        if self._include_hiring_threads:
            thread_posts = await self._fetch_hiring_thread_comments(
                client,
                since=since_utc,
                since_ts=since_ts,
                freelancer_since=freelancer_since,
                freelancer_since_ts=freelancer_since_ts,
            )
            for post in thread_posts:
                if post.external_id in seen_ids:
                    continue
                seen_ids.add(post.external_id)
                posts.append(post)

        logger.info("Hacker News collector fetched %d unique posts.", len(posts))
        return posts


register_collector("hackernews", HackerNewsCollector.from_settings)
