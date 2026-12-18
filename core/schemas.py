from datetime import datetime, timezone
from typing import Literal, Optional
from pydantic import BaseModel, Field, HttpUrl


class StoryMetadata(BaseModel):
    story_id: str
    title: str
    author: str
    publication_date: Optional[str] = None
    year: Optional[int] = None
    issue: Optional[str] = None
    tags: list[str] = Field(default_factory=list)
    article_url: HttpUrl
    pdf_url: Optional[HttpUrl] = None

    def to_export_dict(self) -> dict:
        return {
            "Title": self.title,
            "Author": self.author,
            "Publication Date": self.publication_date or "",
            "Year": self.year,
            "Tags": ", ".join(self.tags),
            "Article URL": str(self.article_url),
            "Story ID": self.story_id,
            "Issue": self.issue or "",
        }


class GuardrailResult(BaseModel):
    passed: bool
    word_count: int
    failure_reasons: list[str] = Field(default_factory=list)
    pii_flags: list[str] = Field(default_factory=list)


class ProvenanceRecord(BaseModel):
    story_id: str
    source_url: str
    fetch_timestamp_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    http_status: Optional[int] = None
    parser_version: str
    extraction_method: Literal["deterministic", "llm_fallback"] = "deterministic"
    word_count: int = 0
    guardrail_status: Literal["passed", "quarantined", "failed"]
    pii_flags: list[str] = Field(default_factory=list)
    latency_ms: float


class DiscoveryCertificate(BaseModel):
    journal: str
    base_url: str
    min_year: int
    exclude_tags: list[str] = Field(default_factory=list)
    timestamp_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    total_pages_crawled: int
    total_items_found: int
    duplicate_urls_removed: int
    manifest_file: str
    manifest_sha256: str
    hitl_approved: bool = False


class ExtractionCertificate(BaseModel):
    journal: str
    parser_version: str
    timestamp_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    source_manifest_sha256: str
    total_attempted: int
    passed_count: int
    quarantined_count: int
    failed_count: int
    file_hashes: dict[str, str] = Field(default_factory=dict)  # story_id -> sha256

class PolicyPageScan(BaseModel):
    url: str
    http_status: int
    content_sha256: str
    matched_clauses: dict[str, list[str]] = Field(default_factory=dict)

class RightsTriageBrief(BaseModel):
    risk_level: Literal["low", "medium", "high"]
    ai_tdm_stance: Literal[
        "permitted", "restricted", "prohibited", "ambiguous", "not_mentioned"
    ]
    academic_exception_noted: bool = False
    key_clauses: list[str] = Field(default_factory=list)
    recommended_action: Literal["approve", "manual_legal_review", "halt"]
    rationale: str = Field(
    description="1-2 concise sentences justifying the risk level and recommended action. No internal deliberation."
)
    model_used: str

class RightsCertificate(BaseModel):
    journal: str
    base_url: str
    timestamp_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    robots_ai_allowed: bool
    robots_blocked_agents: list[str] = Field(default_factory=list)
    pages_scanned: list[PolicyPageScan] = Field(default_factory=list)
    hitl_rights_approved: bool = False
    review_notes: str = ""
    triage_brief: Optional[RightsTriageBrief] = None