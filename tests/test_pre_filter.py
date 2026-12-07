"""Unit tests for deterministic PreFilter rules (Hacker News and RemoteOK)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.collectors.base import RawPost
from app.filters import PreFilter

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def _make_post(
    *,
    title: str,
    body: str = "",
    hours_ago: int = 2,
    source: str = "hackernews",
    source_channel: str | None = None,
    raw_metadata: dict | None = None,
) -> RawPost:
    channel = source_channel or ("RemoteOK" if source == "remoteok" else "Ask HN")
    return RawPost(
        source=source,
        source_channel=channel,
        external_id="post_1",
        url="https://example.com/post_1",
        author="poster",
        title=title,
        body=body,
        published_at=NOW - timedelta(hours=hours_ago),
        raw_metadata=raw_metadata or {},
    )


def test_accepts_hn_seeking_freelancer_post() -> None:
    pre_filter = PreFilter(freshness_hours=72)
    post = _make_post(
        title="Acme Ops | Remote | SEEKING FREELANCER",
        body="SEEKING FREELANCER to build an n8n + LLM document extraction workflow.",
        source_channel="Ask HN: Freelancer? Seeking freelancer? (December 2026)",
    )

    result = pre_filter.evaluate(post, now=NOW)

    assert result.passed is True
    assert result.reason is None
    assert any(sig.startswith("domain:") for sig in result.matched_signals)
    assert any(sig.startswith("demand:") for sig in result.matched_signals)


def test_accepts_hn_who_is_hiring_ai_comment() -> None:
    pre_filter = PreFilter(freshness_hours=72)
    post = _make_post(
        title="Acme AI | Remote | Senior AI Agent & Python Backend",
        body="We are building autonomous RAG workflows in FastAPI and LangGraph.",
        source_channel="Ask HN: Who is hiring? (December 2026)",
    )

    result = pre_filter.evaluate(post, now=NOW)

    assert result.passed is True
    assert "demand:hn_who_is_hiring_thread" in result.matched_signals


def test_accepts_founder_pain_point_without_hiring_tag() -> None:
    pre_filter = PreFilter(freshness_hours=72)
    post = _make_post(
        title="Drowning in manual support tickets — how to automate our intake?",
        body=(
            "We run a B2B SaaS and want to automate our manual process using a RAG chatbot "
            "with CRM integration. Looking for an agency to scope this."
        ),
    )

    result = pre_filter.evaluate(post, now=NOW)

    assert result.passed is True
    assert result.reason is None


def test_rejects_for_hire_title_even_with_ai_keywords() -> None:
    pre_filter = PreFilter(freshness_hours=72)
    post = _make_post(
        title="[For Hire] Senior AI Agent & LangChain Automation Engineer",
        body="I build RAG chatbots and n8n workflows for B2B clients. Hire me!",
    )

    result = pre_filter.evaluate(post, now=NOW)

    assert result.passed is False
    assert result.reason == "supply_side_for_hire"


def test_rejects_hn_seeking_work_comment() -> None:
    pre_filter = PreFilter(freshness_hours=72)
    post = _make_post(
        title="SEEKING WORK | Remote | AI & Automation Engineer",
        body="SEEKING WORK - 6 years building LLM pipelines, RAG, and FastAPI backends.",
        source_channel="Ask HN: Freelancer? Seeking freelancer? (December 2026)",
    )

    result = pre_filter.evaluate(post, now=NOW)

    assert result.passed is False
    assert result.reason == "supply_side_for_hire"


def test_rejects_stale_post() -> None:
    pre_filter = PreFilter(freshness_hours=72)
    post = _make_post(
        title="[Hiring] Need AI agent builder",
        body="Budget ready for workflow automation.",
        hours_ago=73,
    )

    result = pre_filter.evaluate(post, now=NOW)

    assert result.passed is False
    assert result.reason == "stale_post_exceeds_freshness_window"


def test_rejects_insufficient_content() -> None:
    pre_filter = PreFilter(freshness_hours=72, min_text_length=30)
    post = _make_post(title="[Hiring] AI dev", body="DM")

    result = pre_filter.evaluate(post, now=NOW)

    assert result.passed is False
    assert result.reason == "insufficient_content"


def test_rejects_showcase_post_without_hiring_override() -> None:
    pre_filter = PreFilter(freshness_hours=72)
    post = _make_post(
        title="Show HN: Open-source LLM workflow automation tool",
        body="I built a tool to automate our internal RAG evals using FastAPI.",
    )

    result = pre_filter.evaluate(post, now=NOW)

    assert result.passed is False
    assert result.reason == "self_promo_or_showcase"


def test_rejects_off_topic_hiring_post() -> None:
    pre_filter = PreFilter(freshness_hours=72)
    post = _make_post(
        title="[Hiring] Brand & Graphic Designer for print packaging",
        body="Looking for a freelance designer with Figma and Illustrator experience.",
    )

    result = pre_filter.evaluate(post, now=NOW)

    assert result.passed is False
    assert result.reason == "off_topic_no_ai_automation_signal"


def test_rejects_ai_news_without_b2b_demand() -> None:
    pre_filter = PreFilter(freshness_hours=72)
    post = _make_post(
        title="Anthropic publishes benchmark on autonomous AI agents and RAG",
        body="Interesting research comparing LLM tool calling accuracy across models.",
    )

    result = pre_filter.evaluate(post, now=NOW)

    assert result.passed is False
    assert result.reason == "no_b2b_demand_signal"


def test_remoteok_accepts_ai_python_and_scraping_roles() -> None:
    pre_filter = PreFilter(freshness_hours=72)

    ai_role = _make_post(
        source="remoteok",
        title="AI Agent Engineer at Nexus",
        body="Build LLM integrations and RAG workflows for enterprise operations.",
        raw_metadata={"position": "AI Agent Engineer", "tags": ["ai", "llm", "python"]},
    )
    python_role = _make_post(
        source="remoteok",
        title="Senior Python Backend Engineer at FlowOps",
        body="Develop FastAPI microservices and data automation pipelines.",
        raw_metadata={"position": "Senior Python Backend Engineer", "tags": ["python", "fastapi"]},
    )
    scraping_role = _make_post(
        source="remoteok",
        title="Data Scraping & Automation Specialist at CrawlHQ",
        body="Build resilient web scrapers and n8n integration pipelines.",
        raw_metadata={
            "position": "Data Scraping & Automation Specialist",
            "tags": ["scraping", "automation"],
        },
    )
    ai_devops_role = _make_post(
        source="remoteok",
        title="AI & MLOps DevOps Engineer at VectorScale",
        body="Operate GPU inference clusters for LLM agents.",
        raw_metadata={"position": "AI & MLOps DevOps Engineer", "tags": ["ai", "llm", "devops"]},
    )

    for post in (ai_role, python_role, scraping_role, ai_devops_role):
        result = pre_filter.evaluate(post, now=NOW)
        assert result.passed is True
        assert "demand:remoteok_job_board" in result.matched_signals


def test_remoteok_rejects_irrelevant_roles_and_non_ai_devops() -> None:
    pre_filter = PreFilter(freshness_hours=72)

    designer = _make_post(
        source="remoteok",
        title="Senior Product Designer at Studio",
        body="Craft mobile interfaces and design systems in Figma.",
        raw_metadata={"position": "Senior Product Designer", "tags": ["design", "figma"]},
    )
    accountant = _make_post(
        source="remoteok",
        title="Senior Accountant at LedgerCo",
        body="Manage monthly close, tax filings, and financial reporting.",
        raw_metadata={"position": "Senior Accountant", "tags": ["finance", "accounting"]},
    )
    non_ai_devops = _make_post(
        source="remoteok",
        title="Senior DevOps Engineer at CloudInfra",
        body="Manage Terraform, Kubernetes, and CI/CD pipeline automation.",
        raw_metadata={
            "position": "Senior DevOps Engineer",
            "tags": ["devops", "kubernetes", "automation"],
        },
    )
    frontend_react = _make_post(
        source="remoteok",
        title="Frontend React Developer at WebApp",
        body="Build marketing pages with React and Tailwind CSS.",
        raw_metadata={"position": "Frontend React Developer", "tags": ["react", "typescript"]},
    )
    stale_ai = _make_post(
        source="remoteok",
        title="AI Engineer at OldCo",
        body="Build autonomous agents with LangChain.",
        hours_ago=75,
        raw_metadata={"position": "AI Engineer", "tags": ["ai", "python"]},
    )

    for post in (designer, accountant, non_ai_devops, frontend_react):
        result = pre_filter.evaluate(post, now=NOW)
        assert result.passed is False
        assert result.reason == "remoteok_irrelevant_role"

    stale_result = pre_filter.evaluate(stale_ai, now=NOW)
    assert stale_result.passed is False
    assert stale_result.reason == "stale_post_exceeds_freshness_window"


def test_rejects_child_reply_self_promo_onsite_and_non_ai_hn_roles() -> None:
    pre_filter = PreFilter(freshness_hours=72)

    applied_reply = _make_post(
        title="Hello. I applied for the role.",
        body="I am currently working on implementing goal delegation for AI agents.",
        source_channel="Ask HN: Who is hiring? (December 2026)",
    )
    assert pre_filter.evaluate(applied_reply, now=NOW).reason == "supply_side_for_hire"

    check_out = _make_post(
        title="Check out my AI agent portfolio",
        body="I built LLM automation workflows and am looking for feedback.",
        source_channel="Ask HN: Who is hiring? (December 2026)",
    )
    assert pre_filter.evaluate(check_out, now=NOW).reason == "supply_side_for_hire"

    onsite_sysops = _make_post(
        title="Bitonic | Sysops Engineer | ONSITE (hybrid) in Amsterdam",
        body="Maintain internal IT and automation tooling.",
        source_channel="Ask HN: Who is hiring? (December 2026)",
    )
    assert pre_filter.evaluate(onsite_sysops, now=NOW).reason == "onsite_only_role"

    onsite_mech = _make_post(
        title="LettrLabs | Staff Mechanical Design Engineer | Marina del Rey, CA | ONSITE",
        body="Mechanical robotics and factory automation.",
        source_channel="Ask HN: Who is hiring? (December 2026)",
    )
    assert pre_filter.evaluate(onsite_mech, now=NOW).reason == "onsite_only_role"

    remote_devops = _make_post(
        title="Braid Technologies | DevOps Engineer | REMOTE (US only)",
        body="Manage AWS infrastructure and CI/CD automation.",
        source_channel="Ask HN: Who is hiring? (December 2026)",
    )
    assert pre_filter.evaluate(remote_devops, now=NOW).reason == "irrelevant_non_ai_role"

    remote_tester = _make_post(
        title="Straitly | Paid Market Research Tester | REMOTE (US/Canada)",
        body="Freelance testing of AI products and survey workflows.",
        source_channel="Ask HN: Freelancer? Seeking freelancer? (December 2026)",
    )
    assert pre_filter.evaluate(remote_tester, now=NOW).reason == "irrelevant_non_ai_role"


def test_accepts_hybrid_with_remote_and_startup_ai_automation_role() -> None:
    pre_filter = PreFilter(freshness_hours=72)

    docsdocs = _make_post(
        title="DocsDocs Technologies | Software Engineer (AI / Automation) | REMOTE",
        body="Automate manual insurance billing workflows using LLMs and Python.",
        source_channel="Ask HN: Who is hiring? (December 2026)",
    )
    assert pre_filter.evaluate(docsdocs, now=NOW).passed is True

    hybrid_remote = _make_post(
        title="Acme | ONSITE or REMOTE | AI Automation Engineer",
        body="Build n8n and RAG pipelines for operations.",
        source_channel="Ask HN: Who is hiring? (December 2026)",
    )
    assert pre_filter.evaluate(hybrid_remote, now=NOW).passed is True


def test_freshness_windows_168h_default_and_336h_hn_freelancer() -> None:
    pre_filter = PreFilter(freshness_hours=168, hn_freelancer_freshness_hours=336)

    five_day_story = _make_post(
        title="Ask HN: Looking for agency to build RAG chatbot",
        body="Need help automating customer support with OpenAI.",
        hours_ago=120,
        source_channel="Ask HN",
    )
    assert pre_filter.evaluate(five_day_story, now=NOW).passed is True

    eight_day_story = _make_post(
        title="Ask HN: Looking for agency to build RAG chatbot",
        body="Need help automating customer support with OpenAI.",
        hours_ago=192,
        source_channel="Ask HN",
    )
    assert (
        pre_filter.evaluate(eight_day_story, now=NOW).reason
        == "stale_post_exceeds_freshness_window"
    )

    ten_day_freelancer = _make_post(
        title="Acme | Remote | SEEKING FREELANCER",
        body="Need an AI agent & n8n automation contractor for a 4-week sprint.",
        hours_ago=240,
        source_channel="Ask HN: Freelancer? Seeking freelancer? (December 2026)",
    )
    assert pre_filter.evaluate(ten_day_freelancer, now=NOW).passed is True

    fifteen_day_freelancer = _make_post(
        title="Acme | Remote | SEEKING FREELANCER",
        body="Need an AI agent & n8n automation contractor for a 4-week sprint.",
        hours_ago=360,
        source_channel="Ask HN: Freelancer? Seeking freelancer? (December 2026)",
    )
    assert (
        pre_filter.evaluate(fifteen_day_freelancer, now=NOW).reason
        == "stale_post_exceeds_freshness_window"
    )


def test_accepts_expanded_demand_signals_and_protects_seeking_freelancer() -> None:
    pre_filter = PreFilter(freshness_hours=168)

    demand_cases = [
        ("Acme | Remote | SEEKING FREELANCER", "If you are looking for work on AI agents, DM us."),
        ("FinOps | Remote | Seeking Contractor", "Need n8n workflow automation."),
        ("Startup | Looking for a freelancer", "Build our LLM document extraction pipeline."),
        ("OpsCo | Need a developer", "Help automate our RAG support knowledge base."),
        ("RetailCo | Need an AI", "Automate our manual invoice triage workflow."),
    ]
    for title, body in demand_cases:
        result = pre_filter.evaluate(_make_post(title=title, body=body), now=NOW)
        assert result.passed is True, f"Expected pass for: {title}"
        assert any(sig.startswith("demand:") for sig in result.matched_signals)

    for_hire_cases = [
        ("For Hire: AI Automation Engineer", "Building RAG and n8n agents."),
        ("Available for hire - LLM Specialist", "Python and FastAPI specialist."),
        ("SEEKING WORK | AI Engineer", "Experienced with LangChain and OpenAI."),
    ]
    for title, body in for_hire_cases:
        result = pre_filter.evaluate(_make_post(title=title, body=body), now=NOW)
        assert result.passed is False
        assert result.reason == "supply_side_for_hire"
