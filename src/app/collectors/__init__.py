"""Collector abstractions, registry helpers, and built-in sources."""

from app.collectors.base import (
    BaseCollector,
    RawPost,
    build_collectors,
    clean_html_text,
    is_retryable_http_error,
    list_registered_collectors,
    register_collector,
)
from app.collectors.hackernews import HackerNewsCollector
from app.collectors.remoteok import RemoteOKCollector

__all__ = [
    "BaseCollector",
    "HackerNewsCollector",
    "RawPost",
    "RemoteOKCollector",
    "build_collectors",
    "clean_html_text",
    "is_retryable_http_error",
    "list_registered_collectors",
    "register_collector",
]
