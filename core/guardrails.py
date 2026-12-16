import hashlib
import re
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from core.schemas import GuardrailResult, PolicyPageScan, RightsCertificate

# --- Pre-flight Ethical Gate (robots.txt AI opt-out) ---

AI_CRAWLER_AGENTS = {
    "gptbot",
    "google-extended",
    "claudebot",
    "anthropic-ai",
    "ccbot",
    "ai2bot",
    "cohere-training-data-crawler",
    "applebot-extended",
    "perplexitybot",
    "oai-searchbot",
}


class EthicalHaltError(RuntimeError):
    """Raised when a target explicitly disallows AI/LLM crawling."""


def check_robots_ai_policy(base_url: str, user_agent: str) -> tuple[bool, list[str]]:
    """Return (is_allowed, blocked_ai_agents)."""
    parsed = urlparse(base_url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"

    try:
        resp = requests.get(robots_url, headers={"User-Agent": user_agent}, timeout=15)
    except requests.RequestException:
        return True, []

    if resp.status_code != 200:
        return True, []

    current_agents: list[str] = []
    blocked_agents: set[str] = set()

    for raw_line in resp.text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, value = (part.strip().lower() for part in line.split(":", 1))

        if key == "user-agent":
            current_agents.append(value)
        elif key == "disallow" and value == "/":
            for agent in current_agents:
                if agent in AI_CRAWLER_AGENTS or agent == "*":
                    blocked_agents.add(agent)
        elif key not in ("allow", "crawl-delay"):
            current_agents = []

    return len(blocked_agents) == 0, sorted(blocked_agents)


# --- Rights & Terms Pre-flight Scan ---

DEFAULT_POLICY_PATHS = [
    "/terms",
    "/terms-of-use",
    "/terms-of-service",
    "/copyright",
    "/rights",
    "/permissions",
    "/about",
]

RIGHTS_CLAUSE_PATTERNS: dict[str, re.Pattern] = {
    "ai_or_tdm": re.compile(
        r"\b(artificial intelligence|machine learning|llm|large language model|"
        r"text and data mining|tdm|data mining|train(?:ing)?\s+(?:ai|models?))\b",
        re.IGNORECASE,
    ),
    "scraping_automation": re.compile(
        r"\b(scrap(?:e|ing)|crawl(?:er|ing)?|automated\s+(?:access|collection|tools?)|bots?)\b",
        re.IGNORECASE,
    ),
    "academic_research": re.compile(
        r"\b(academic|research|educational|non-?commercial|fair use|scholarly)\b",
        re.IGNORECASE,
    ),
    "copyright_reservation": re.compile(
        r"\b(all rights reserved|creative commons|cc-by|public domain|written permission)\b",
        re.IGNORECASE,
    ),
}


def _extract_snippets(text: str, pattern: re.Pattern, window: int = 120) -> list[str]:
    snippets: list[str] = []
    for match in pattern.finditer(text):
        start = max(0, match.start() - window)
        end = min(len(text), match.end() + window)
        snippet = re.sub(r"\s+", " ", text[start:end]).strip()
        if snippet not in snippets:
            snippets.append(snippet)
        if len(snippets) >= 3:
            break
    return snippets


def scan_rights_and_terms(
    journal: str,
    base_url: str,
    user_agent: str,
    extra_paths: list[str] | None = None,
) -> RightsCertificate:
    allowed, blocked = check_robots_ai_policy(base_url, user_agent)
    parsed = urlparse(base_url)
    root = f"{parsed.scheme}://{parsed.netloc}"
    paths = list(dict.fromkeys(DEFAULT_POLICY_PATHS + (extra_paths or [])))

    scanned: list[PolicyPageScan] = []
    for path in paths:
        url = f"{root}{path}"
        try:
            resp = requests.get(url, headers={"User-Agent": user_agent}, timeout=15)
        except requests.RequestException:
            continue

        if resp.status_code != 200:
            continue

        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup.select("script, style, nav, footer"):
            tag.decompose()
        plain = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
        content_hash = hashlib.sha256(plain.encode("utf-8")).hexdigest()

        matches = {
            label: snips
            for label, pat in RIGHTS_CLAUSE_PATTERNS.items()
            if (snips := _extract_snippets(plain, pat))
        }
        scanned.append(
            PolicyPageScan(
                url=url,
                http_status=resp.status_code,
                content_sha256=content_hash,
                matched_clauses=matches,
            )
        )

    return RightsCertificate(
        journal=journal,
        base_url=base_url,
        robots_ai_allowed=allowed,
        robots_blocked_agents=blocked,
        pages_scanned=scanned,
        hitl_rights_approved=False,
    )


# --- Post-Extraction Story Guardrails ---

RESIDUAL_HTML_RE = re.compile(
    r"</?(?:div|span|p|script|style|iframe|section|article|br|a|img)\b[^>]*>",
    re.IGNORECASE,
)

BLOCK_PHRASES = [
    "attention required! | cloudflare",
    "verify you are human",
    "enable javascript and cookies to continue",
    "subscribe to continue reading",
    "you have reached your limit of free articles",
    "403 forbidden",
    "access denied",
]

PII_PATTERNS: dict[str, re.Pattern] = {
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b"),
    "phone": re.compile(
        r"(?<!\d)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\d)"
    ),
    "bio_leakage": re.compile(
        r"(?:^|\n)(?:about the author|contributor(?:'s)? note|author bio)\b",
        re.IGNORECASE,
    ),
}


def evaluate_story(
    text: str,
    min_words: int = 150,
    max_words: int = 40_000,
    quarantine_on_pii: bool = True,
) -> GuardrailResult:
    failure_reasons: list[str] = []
    pii_flags: list[str] = []

    if not text or not text.strip():
        return GuardrailResult(
            passed=False,
            word_count=0,
            failure_reasons=["empty_body"],
        )

    words = text.split()
    word_count = len(words)

    if word_count < min_words:
        failure_reasons.append(f"below_min_words ({word_count} < {min_words})")
    if word_count > max_words:
        failure_reasons.append(f"above_max_words ({word_count} > {max_words})")

    if "\ufffd" in text:
        failure_reasons.append("utf8_replacement_char_detected")

    if RESIDUAL_HTML_RE.search(text):
        failure_reasons.append("residual_html_tags")

    lowered = text.lower()
    for phrase in BLOCK_PHRASES:
        if phrase in lowered:
            failure_reasons.append(f"block_or_paywall_phrase:{phrase}")

    for label, pattern in PII_PATTERNS.items():
        if pattern.search(text):
            pii_flags.append(label)

    if quarantine_on_pii and pii_flags:
        failure_reasons.append(f"pii_flagged:{','.join(pii_flags)}")

    return GuardrailResult(
        passed=len(failure_reasons) == 0,
        word_count=word_count,
        failure_reasons=failure_reasons,
        pii_flags=pii_flags,
    )