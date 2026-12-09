"""Deterministic rule-based pre-filter to eliminate noise before LLM calls."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, Field

from app.collectors.base import RawPost
from app.core.config import Settings

_HARD_SUPPLY_SIDE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\[\s*for\s+hire\s*\]", re.IGNORECASE),
    re.compile(r"\(\s*for\s+hire\s*\)", re.IGNORECASE),
    re.compile(r"^\s*for\s+hire\b", re.IGNORECASE),
    re.compile(r"\bseeking\s+work\b", re.IGNORECASE),
    re.compile(r"\bavailable\s+for\s+hire\b", re.IGNORECASE),
    re.compile(r"\bi\s+(?:have\s+|just\s+)?applied\b", re.IGNORECASE),
)

_SOFT_SUPPLY_SIDE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bopen\s+(?:for|to)\s+work\b", re.IGNORECASE),
    re.compile(r"\bhire\s+me\b", re.IGNORECASE),
    re.compile(
        r"\blooking\s+for\s+(?:a\s+)?(?:job|role|position|work|clients|freelance\s+work|projects)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bi(?:'m|\s+am)\s+a\s+freelance(?:r|\s+\w+)", re.IGNORECASE),
    re.compile(r"\bcheck\s+out\s+my\b", re.IGNORECASE),
)

_SEEKING_FREELANCER_OR_CONTRACTOR_RE = re.compile(
    r"\bseeking\s+(?:a\s+)?(?:freelancers?|contractors?)\b",
    re.IGNORECASE,
)

_ONSITE_PATTERN = re.compile(r"\bon-?site\b", re.IGNORECASE)
_REMOTE_PATTERN = re.compile(r"\bremote\b", re.IGNORECASE)

_HN_NON_AI_ROLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsysops\b", re.IGNORECASE),
    re.compile(r"\bdevops\b|\bsre\b|\bsite\s+reliability\b", re.IGNORECASE),
    re.compile(r"\bmechanical(?:\s+design)?\s+engineer\b", re.IGNORECASE),
    re.compile(r"\bmarket\s+research\s+tester\b", re.IGNORECASE),
    re.compile(r"\bqa\s+lead\b|\bquality\s+assurance\b", re.IGNORECASE),
    re.compile(r"\baccountant\b|\bgraphic\s+designer\b", re.IGNORECASE),
)

_HN_EXPLICIT_AI_TITLE_RE = re.compile(
    r"\b(?:ai|llm|agent|agentic|rag|automation|n8n|openai|claude|langchain)\b",
    re.IGNORECASE,
)

_SHOWCASE_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*show\s+hn\s*:", re.IGNORECASE),
    re.compile(r"\bi\s+(?:built|made|created|launched)\s+(?:a|an|this|my)\b", re.IGNORECASE),
    re.compile(r"\bcheck\s+out\s+my\b", re.IGNORECASE),
    re.compile(r"\bfree\s+template\b", re.IGNORECASE),
    re.compile(r"\btutorial\b", re.IGNORECASE),
)

_EXPLICIT_DEMAND_OVERRIDE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\[\s*hiring\s*\]", re.IGNORECASE),
    re.compile(r"\(\s*hiring\s*\)", re.IGNORECASE),
    re.compile(r"\bseeking\s+(?:a\s+)?(?:freelancers?|contractors?)\b", re.IGNORECASE),
    re.compile(r"\blooking\s+to\s+hire\b", re.IGNORECASE),
    re.compile(r"\bneed\s+(?:a|an)\s+developer\b|\bneed\s+an?\s+ai\b", re.IGNORECASE),
    re.compile(r"\blooking\s+for\s+(?:an?\s+)?(?:agency|freelancer)\b", re.IGNORECASE),
)

_DOMAIN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ai_agent", re.compile(r"\bai\s+agents?\b|\bagentic\b", re.IGNORECASE)),
    ("llm", re.compile(r"\bllms?\b", re.IGNORECASE)),
    ("rag", re.compile(r"\brag\b", re.IGNORECASE)),
    ("langchain", re.compile(r"\blangchain\b|\blanggraph\b", re.IGNORECASE)),
    (
        "openai_anthropic",
        re.compile(r"\bopenai\b|\banthropic\b|\bclaude\b|\bgpt-?4\b|\bchatgpt\b", re.IGNORECASE),
    ),
    ("automation", re.compile(r"\bautomation\b|\bautomat(?:e|ed|ing)\b", re.IGNORECASE)),
    ("workflow", re.compile(r"\bworkflows?\b", re.IGNORECASE)),
    ("workflow_tools", re.compile(r"\bn8n\b|\bmake\.com\b|\bzapier\b", re.IGNORECASE)),
    ("chatbot_voice", re.compile(r"\bchatbots?\b|\bvoice\s+agents?\b", re.IGNORECASE)),
    ("ai_integration", re.compile(r"\bai\s+integration\b|\bmcp\b", re.IGNORECASE)),
    (
        "data_extraction",
        re.compile(
            r"\bdocument\s+extraction\b|\bscraping\b|\bscraper\b|\bdata\s+pipeline\b",
            re.IGNORECASE,
        ),
    ),
    (
        "python_backend",
        re.compile(r"\bcrm\s+integration\b|\bfastapi\b|\bpython\s+backend\b", re.IGNORECASE),
    ),
)

_DEMAND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("hiring_tag", re.compile(r"\[\s*hiring\s*\]|\(\s*hiring\s*\)", re.IGNORECASE)),
    (
        "seeking_freelancer",
        re.compile(r"\bseeking\s+(?:a\s+)?(?:freelancers?|contractors?)\b", re.IGNORECASE),
    ),
    ("looking_to_hire", re.compile(r"\blooking\s+to\s+hire\b|\bhiring\b", re.IGNORECASE)),
    (
        "need_builder",
        re.compile(
            r"\bneed\s+(?:a|an|someone)\s+(?:developer|engineer|agency|contractor|freelancer|expert|consultant|builder)\b|\bneed\s+an?\s+ai\b",
            re.IGNORECASE,
        ),
    ),
    (
        "looking_for_builder",
        re.compile(
            r"\blooking\s+for\s+(?:(?:a|an)\s+)?(?:freelancer|contractor|developer|engineer|agency|consultant|partner)\b|\blooking\s+for\s+someone\s+to\s+build\b",
            re.IGNORECASE,
        ),
    ),
    (
        "need_help_automation",
        re.compile(
            r"\bneed\s+help\s+(?:building|automating|integrating)\b|\bhelp\s+us\s+(?:build|automate|integrate)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "operational_pain",
        re.compile(
            r"\bautomate\s+(?:our|my)\b|\bmanual\s+(?:process|workflow|data\s+entry|work)\b|\bbottleneck\b",
            re.IGNORECASE,
        ),
    ),
    (
        "commercial_intent",
        re.compile(
            r"\bbudget\b|\bretainer\b|\bpaid\s+project\b|\bwilling\s+to\s+pay\b|\boutsource\b|\brfp\b|\bcontractor\b|\bquote\b",
            re.IGNORECASE,
        ),
    ),
    ("who_is_hiring", re.compile(r"\bwho\s+is\s+hiring\b", re.IGNORECASE)),
)

_REMOTEOK_AI_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ai_core", re.compile(r"\bai\b|\bartificial\s+intelligence\b|\bgenai\b", re.IGNORECASE)),
    ("ai_agent", re.compile(r"\bai\s+agents?\b|\bagentic\b", re.IGNORECASE)),
    ("llm", re.compile(r"\bllms?\b|\bgenerative\s+ai\b|\bnlp\b", re.IGNORECASE)),
    ("rag", re.compile(r"\brag\b|\blangchain\b|\blanggraph\b|\bmcp\b", re.IGNORECASE)),
    (
        "model_apis",
        re.compile(r"\bopenai\b|\banthropic\b|\bclaude\b|\bgpt\b|\bchatbots?\b", re.IGNORECASE),
    ),
    (
        "ml_engineer",
        re.compile(r"\bmachine\s+learning\b|\bml\s+engineer\b|\bvoice\s+agents?\b", re.IGNORECASE),
    ),
)

_REMOTEOK_TECH_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("python_backend", re.compile(r"\bpython\b|\bfastapi\b|\bdjango\b|\bflask\b", re.IGNORECASE)),
    ("automation", re.compile(r"\bautomation\b|\bautomat(?:e|ing)\b|\brpa\b", re.IGNORECASE)),
    (
        "workflow_tools",
        re.compile(r"\bworkflows?\b|\bn8n\b|\bmake\.com\b|\bzapier\b", re.IGNORECASE),
    ),
    (
        "scraping_data",
        re.compile(
            r"\bscraping\b|\bscrapers?\b|\bcrawler\b|\bdata\s+pipeline\b|\betl\b", re.IGNORECASE
        ),
    ),
    ("integration", re.compile(r"\bintegrations?\b|\bapi\s+integration\b", re.IGNORECASE)),
)

_REMOTEOK_EXCLUDED_ROLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:ui/ux|ux|ui|graphic|product)\s+design(?:er)?\b", re.IGNORECASE),
    re.compile(
        r"\baccountant\b|\baccounting\b|\bbookkeeper\b|\bfinance\b|\bpayroll\b", re.IGNORECASE
    ),
    re.compile(r"\brecruiter\b|\bhuman\s+resources\b|\bhr\b", re.IGNORECASE),
    re.compile(r"\bmarketing\b|\bsales\b|\bcopywriter\b|\bcustomer\s+support\b", re.IGNORECASE),
    re.compile(r"\blegal\b|\bcounsel\b", re.IGNORECASE),
    re.compile(
        r"\bdevops\b|\bsre\b|\bsite\s+reliability\b|\bsysadmin\b|\binfrastructure\b",
        re.IGNORECASE,
    ),
)


class PreFilterResult(BaseModel):
    """Outcome of deterministic rule-based noise filtering."""

    passed: bool
    reason: str | None = None
    matched_signals: list[str] = Field(default_factory=list)


class PreFilter:
    """Fast rule engine filtering stale, supply-side, and off-topic posts before LLM calls."""

    def __init__(
        self,
        *,
        freshness_hours: int = 168,
        hn_freelancer_freshness_hours: int = 336,
        min_text_length: int = 30,
    ) -> None:
        self.freshness_hours = freshness_hours
        self.hn_freelancer_freshness_hours = hn_freelancer_freshness_hours
        self.min_text_length = min_text_length

    @classmethod
    def from_settings(cls, settings: Settings) -> PreFilter:
        """Build a PreFilter configured from application settings."""
        return cls(
            freshness_hours=settings.freshness_hours,
            hn_freelancer_freshness_hours=settings.hn_freelancer_freshness_hours,
        )

    def _evaluate_remoteok(self, post: RawPost) -> PreFilterResult:
        """Filter RemoteOK listings by AI, LLM, Python backend, scraping, or automation fit."""
        position = str(post.raw_metadata.get("position") or post.title).strip()
        raw_tags = post.raw_metadata.get("tags") or []
        tags = (
            [str(tag).strip() for tag in raw_tags if str(tag).strip()]
            if isinstance(raw_tags, list)
            else []
        )
        position_and_tags = f"{position} {' '.join(tags)}".strip()

        ai_matches = [
            f"domain:{label}"
            for label, pattern in _REMOTEOK_AI_PATTERNS
            if pattern.search(position_and_tags)
        ]
        tech_matches = [
            f"domain:{label}"
            for label, pattern in _REMOTEOK_TECH_PATTERNS
            if pattern.search(position_and_tags)
        ]

        is_excluded_role = any(
            pattern.search(position) for pattern in _REMOTEOK_EXCLUDED_ROLE_PATTERNS
        )
        if is_excluded_role and not ai_matches:
            return PreFilterResult(
                passed=False,
                reason="remoteok_irrelevant_role",
            )

        if not ai_matches and not tech_matches:
            return PreFilterResult(
                passed=False,
                reason="remoteok_irrelevant_role",
            )

        return PreFilterResult(
            passed=True,
            reason=None,
            matched_signals=[*ai_matches, *tech_matches, "demand:remoteok_job_board"],
        )

    def _effective_freshness_hours(self, post: RawPost) -> int:
        """Return the freshness window in hours for the post's source and channel."""
        channel = (post.source_channel or "").lower()
        if post.source == "hackernews" and "freelancer" in channel:
            return max(self.freshness_hours, self.hn_freelancer_freshness_hours)
        return self.freshness_hours

    @staticmethod
    def _check_onsite(opening_text: str) -> PreFilterResult | None:
        """Reject strictly onsite listings that do not mention remote availability."""
        if _ONSITE_PATTERN.search(opening_text) and not _REMOTE_PATTERN.search(opening_text):
            return PreFilterResult(passed=False, reason="onsite_only_role")
        return None

    def _evaluate_general(
        self, post: RawPost, *, opening_text: str, full_text: str
    ) -> PreFilterResult:
        """Apply supply-side, non-AI role, showcase, domain, and B2B demand rules."""
        channel = (post.source_channel or "").lower()
        has_explicit_override = any(
            pattern.search(opening_text) for pattern in _EXPLICIT_DEMAND_OVERRIDE_PATTERNS
        )
        is_hard_supply = any(pattern.search(opening_text) for pattern in _HARD_SUPPLY_SIDE_PATTERNS)
        has_seeking_external = bool(_SEEKING_FREELANCER_OR_CONTRACTOR_RE.search(opening_text))
        is_soft_supply = (
            not has_seeking_external
            and not has_explicit_override
            and any(pattern.search(opening_text) for pattern in _SOFT_SUPPLY_SIDE_PATTERNS)
        )
        if is_hard_supply or is_soft_supply:
            return PreFilterResult(passed=False, reason="supply_side_for_hire")

        if (
            ("who is hiring" in channel or "freelancer" in channel)
            and any(pattern.search(post.title) for pattern in _HN_NON_AI_ROLE_PATTERNS)
            and not _HN_EXPLICIT_AI_TITLE_RE.search(post.title)
        ):
            return PreFilterResult(passed=False, reason="irrelevant_non_ai_role")

        if not has_explicit_override and any(
            pattern.search(post.title) for pattern in _SHOWCASE_TITLE_PATTERNS
        ):
            return PreFilterResult(passed=False, reason="self_promo_or_showcase")

        matched_signals = [
            f"domain:{label}" for label, pattern in _DOMAIN_PATTERNS if pattern.search(full_text)
        ]
        if not matched_signals:
            return PreFilterResult(passed=False, reason="off_topic_no_ai_automation_signal")

        demand_signals = [
            f"demand:{label}" for label, pattern in _DEMAND_PATTERNS if pattern.search(full_text)
        ]
        if "who is hiring" in channel:
            demand_signals.append("demand:hn_who_is_hiring_thread")

        if not demand_signals:
            return PreFilterResult(
                passed=False,
                reason="no_b2b_demand_signal",
                matched_signals=matched_signals,
            )

        return PreFilterResult(
            passed=True,
            reason=None,
            matched_signals=[*matched_signals, *demand_signals],
        )

    def evaluate(
        self,
        post: RawPost,
        *,
        now: datetime | None = None,
    ) -> PreFilterResult:
        """Evaluate a normalized post against ordered deterministic rules."""
        current_time = now or datetime.now(UTC)
        if current_time.tzinfo is None:
            current_time = current_time.replace(tzinfo=UTC)
        else:
            current_time = current_time.astimezone(UTC)

        cutoff = current_time - timedelta(hours=self._effective_freshness_hours(post))
        if post.published_at < cutoff:
            return PreFilterResult(passed=False, reason="stale_post_exceeds_freshness_window")

        full_text = post.full_text.strip()
        if len(full_text) < self.min_text_length:
            return PreFilterResult(passed=False, reason="insufficient_content")

        opening_text = f"{post.title}\n{post.body[:280]}".strip()
        onsite_rejection = self._check_onsite(opening_text)
        if onsite_rejection is not None:
            return onsite_rejection

        if post.source == "remoteok":
            return self._evaluate_remoteok(post)

        return self._evaluate_general(post, opening_text=opening_text, full_text=full_text)
