from dataclasses import dataclass
import re
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from pydantic_ai import Agent, RunContext

from core.schemas import RightsCertificate, RightsTriageBrief

from typing import Literal, Optional

ProviderName = Literal["claude", "gemini"]

DEFAULT_MODELS: dict[ProviderName, str] = {
    "claude": "anthropic:claude-sonnet-4-20250514",
    "gemini": "google:gemini-3.5-flash-lite",
}



@dataclass
class TriageDeps:
    allowed_netloc: str
    user_agent: str


SYSTEM_INSTRUCTIONS = """
You are a legal-compliance triage assistant for an academic research web-scraping pipeline.
Your job is to evaluate a RightsCertificate (robots.txt AI policy and matched policy snippets)
and produce a structured RightsTriageBrief for a human reviewer.

Rules:
- Be conservative: if AI/TDM or scraping terms are ambiguous, recommend "manual_legal_review".
- If robots.txt blocks AI crawlers or terms explicitly prohibit scraping/TDM without an academic exception, recommend "halt".
- If a snippet is truncated or unclear, call `fetch_policy_excerpt` on that URL to inspect more context.
- Never assume approval; a human reviewer always makes the final decision.
""".strip()


def _build_triage_agent(model: str) -> Agent[TriageDeps, RightsTriageBrief]:
    agent: Agent[TriageDeps, RightsTriageBrief] = Agent(
        model,
        deps_type=TriageDeps,
        output_type=RightsTriageBrief,
        instructions=SYSTEM_INSTRUCTIONS,
    )

    @agent.tool
    def fetch_policy_excerpt(
        ctx: RunContext[TriageDeps], url: str, max_chars: int = 4000
    ) -> str:
        """Fetch cleaned plain text from a policy page on the target domain."""
        parsed = urlparse(url)
        if parsed.netloc != ctx.deps.allowed_netloc:
            return (
                f"Blocked: URL domain '{parsed.netloc}' does not match "
                f"'{ctx.deps.allowed_netloc}'."
            )

        try:
            resp = requests.get(
                url, headers={"User-Agent": ctx.deps.user_agent}, timeout=15
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            return f"Fetch failed: {exc}"

        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup.select("script, style, nav, footer"):
            tag.decompose()
        text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
        return text[:max_chars]

    return agent


async def triage_rights_certificate(
    cert: RightsCertificate,
    user_agent: str,
    provider: ProviderName = "claude",
    model: Optional[str] = None,
) -> RightsTriageBrief:
    """Run the Policy & Rights Triage Agent against a scanned RightsCertificate."""
    resolved_model = model or DEFAULT_MODELS[provider]
    agent = _build_triage_agent(resolved_model)
    deps = TriageDeps(
        allowed_netloc=urlparse(cert.base_url).netloc,
        user_agent=user_agent,
    )
    prompt = (
        f"Evaluate the following RightsCertificate for {cert.journal} ({cert.base_url}).\n\n"
        f"{cert.model_dump_json(indent=2)}"
    )
    result = await agent.run(prompt, deps=deps)
    return result.output.model_copy(update={"model_used": resolved_model})

