import asyncio
import hashlib
import json
import random
import time
from abc import ABC, abstractmethod
from collections import Counter
from pathlib import Path
from typing import Literal, Optional

import pandas as pd
from playwright.async_api import Page, async_playwright

from core.guardrails import (
    EthicalHaltError,
    check_robots_ai_policy,
    evaluate_story,
    scan_rights_and_terms,
)
from core.schemas import (
    DiscoveryCertificate,
    ExtractionCertificate,
    ProvenanceRecord,
    RightsCertificate,
    StoryMetadata,
)

MACOS_FIREFOX_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:128.0) "
    "Gecko/20100101 Firefox/128.0"
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class BaseJournalPipeline(ABC):
    journal: str
    base_url: str
    parser_version: str = "1.0.0"
    min_year: int = 2000
    exclude_tags: list[str] = []
    delay_range: tuple[float, float] = (1.5, 3.5)
    max_retries: int = 3

    def __init__(self, output_root: str = "output"):
        self.output_dir = Path(output_root) / self.journal
        self.quarantine_dir = self.output_dir / "quarantine"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.quarantine_dir.mkdir(parents=True, exist_ok=True)

        self.manifest_path = self.output_dir / f"{self.journal}_Discovery_Manifest.csv"
        self.discovery_cert_path = self.output_dir / "discovery_cert.json"
        self.checkpoint_csv = self.output_dir / f"{self.journal}_Metadata_Checkpoint.csv"
        self.final_excel = self.output_dir / f"{self.journal}_Metadata.xlsx"
        self.provenance_path = self.output_dir / f"{self.journal}_provenance.jsonl"
        self.review_queue_path = self.output_dir / f"{self.journal}_Review_Queue.csv"
        self.extraction_cert_path = self.output_dir / "extraction_cert.json"
        self.rights_cert_path = self.output_dir / "rights_cert.json"

    @abstractmethod
    async def discover(self, page: Page) -> tuple[list[StoryMetadata], int]:
        """Return (discovered_items, total_pages_crawled)."""

    @abstractmethod
    async def extract_story(
        self, page: Page, item: StoryMetadata
    ) -> tuple[str, Optional[int]]:
        """Return (cleaned_text, http_status)."""

    async def polite_sleep(self) -> None:
        await asyncio.sleep(random.uniform(*self.delay_range))

    def _preflight_ethical_check(self) -> None:
        allowed, blocked = check_robots_ai_policy(self.base_url, MACOS_FIREFOX_UA)
        if not allowed:
            halt_record = {
                "journal": self.journal,
                "base_url": self.base_url,
                "status": "ethical_halt",
                "reason": "robots_txt_ai_opt_out",
                "blocked_agents": blocked,
            }
            halt_path = self.output_dir / "ethical_halt.json"
            halt_path.write_text(json.dumps(halt_record, indent=2), encoding="utf-8")
            raise EthicalHaltError(
                f"Ethical halt for {self.journal}: robots.txt disallows AI/LLM crawlers "
                f"({', '.join(blocked)}). Audit record written to {halt_path}."
            )

    async def run(
        self,
        mode: Literal["discover_only", "extract"] = "discover_only",
        limit: Optional[int] = None,
        triage_provider: Optional[Literal["claude", "gemini"]] = None,
        triage_model: Optional[str] = None,
    ) -> None:
        self._preflight_ethical_check()
        async with async_playwright() as p:
            browser = await p.firefox.launch(headless=False)
            context = await browser.new_context(user_agent=MACOS_FIREFOX_UA)
            page = await context.new_page()
            try:
                if mode == "discover_only":
                    await self._run_discovery(
                        page,
                        triage_provider=triage_provider,
                        triage_model=triage_model,
                    )
                elif mode == "extract":
                    await self._run_extraction(page, limit=limit)
            finally:
                await browser.close()

    async def _run_discovery(self, 
                        page: Page,
                        triage_provider: Optional[Literal["claude", "gemini"]] = None,
                        triage_model: Optional[str] = None,
        ) -> None:
        
        raw_items, pages_crawled = await self.discover(page)

        seen_urls: set[str] = set()
        unique_items: list[StoryMetadata] = []
        for item in raw_items:
            url_str = str(item.article_url)
            if url_str not in seen_urls:
                seen_urls.add(url_str)
                unique_items.append(item)

        dupes_removed = len(raw_items) - len(unique_items)
        df = pd.DataFrame([item.model_dump(mode="json") for item in unique_items])
        df.to_csv(self.manifest_path, index=False)

        rights_cert = scan_rights_and_terms(self.journal, self.base_url, MACOS_FIREFOX_UA)

        if triage_provider is not None:
            from core.agents import triage_rights_certificate

            rights_cert.triage_brief = await triage_rights_certificate(
                rights_cert,
                user_agent=MACOS_FIREFOX_UA,
                provider=triage_provider,
                model=triage_model,
            )
            brief = rights_cert.triage_brief
            print(
                f"Agentic rights triage ({brief.model_used}): "
                f"risk={brief.risk_level}, action={brief.recommended_action}"
            )

        self.rights_cert_path.write_text(
            rights_cert.model_dump_json(indent=2), encoding="utf-8"
        )

        print(
            f"Rights scan complete: {len(rights_cert.pages_scanned)} policy pages hashed "
            f"-> {self.rights_cert_path.name}"
        )

        cert = DiscoveryCertificate(
            journal=self.journal,
            base_url=self.base_url,
            min_year=self.min_year,
            exclude_tags=self.exclude_tags,
            total_pages_crawled=pages_crawled,
            total_items_found=len(unique_items),
            duplicate_urls_removed=dupes_removed,
            manifest_file=self.manifest_path.name,
            manifest_sha256=sha256_file(self.manifest_path),
            hitl_approved=False,
        )
        self.discovery_cert_path.write_text(
            cert.model_dump_json(indent=2), encoding="utf-8"
        )

        self._print_discovery_report(unique_items, cert)

    def _print_discovery_report(
        self, items: list[StoryMetadata], cert: DiscoveryCertificate
    ) -> None:
        years = Counter(i.year for i in items if i.year is not None)
        tags = Counter(t for i in items for t in i.tags)

        print(f"\n=== DISCOVERY REPORT: {self.journal} ===")
        print(f"Pages crawled:      {cert.total_pages_crawled}")
        print(
            f"Unique items found: {cert.total_items_found} "
            f"(dupes removed: {cert.duplicate_urls_removed})"
        )
        print(f"Manifest SHA-256:   {cert.manifest_sha256[:16]}...")
        print(f"Year distribution:  {dict(sorted(years.items()))}")
        if tags:
            print(f"Top tags:           {tags.most_common(10)}")

        print("\nFirst 5 records:")
        for item in items[:5]:
            print(
                f"  - [{item.year or item.issue}] {item.title} | "
                f"{item.author} ({item.article_url})"
            )
        print("\nLast 5 records:")
        for item in items[-5:]:
            print(
                f"  - [{item.year or item.issue}] {item.title} | "
                f"{item.author} ({item.article_url})"
            )

        print(
            f"\nGATE 1 (HITL): Inspect {self.manifest_path.name} and {self.rights_cert_path.name}, "
            f'then set "hitl_approved": true in {self.discovery_cert_path.name} and '
            f'"hitl_rights_approved": true in {self.rights_cert_path.name} before running extract.'
        )

    def _verify_hitl_gate(self) -> DiscoveryCertificate:
        if not self.rights_cert_path.exists():
            raise RuntimeError("rights_cert.json missing. Run mode='discover_only' first.")
        rights_cert = RightsCertificate.model_validate_json(
            self.rights_cert_path.read_text(encoding="utf-8")
        )
        if not rights_cert.hitl_rights_approved:
            raise RuntimeError(
                f"Rights Gate blocked: review {self.rights_cert_path} and set "
                "'hitl_rights_approved': true."
            )

        if not self.discovery_cert_path.exists() or not self.manifest_path.exists():
            raise RuntimeError(
                "Discovery artifacts missing. Run mode='discover_only' first."
            )

        cert = DiscoveryCertificate.model_validate_json(
            self.discovery_cert_path.read_text(encoding="utf-8")
        )
        if not cert.hitl_approved:
            raise RuntimeError(
                f"HITL Gate blocked: set 'hitl_approved': true in {self.discovery_cert_path}."
            )

        current_hash = sha256_file(self.manifest_path)
        if current_hash != cert.manifest_sha256:
            raise RuntimeError(
                "Manifest integrity check failed: CSV hash does not match discovery_cert.json."
            )
        return cert

    async def _extract_with_retry(
        self, page: Page, item: StoryMetadata
    ) -> tuple[Optional[str], Optional[int], Optional[str]]:
        for attempt in range(1, self.max_retries + 1):
            try:
                text, status = await self.extract_story(page, item)
                return text, status, None
            except Exception as exc:
                if attempt == self.max_retries:
                    return None, None, str(exc)
                backoff = (2 ** attempt) + random.uniform(0.5, 1.5)
                await asyncio.sleep(backoff)
        return None, None, "max_retries_exceeded"

    def _export_excel_from_checkpoint(self) -> None:
        if not self.checkpoint_csv.exists():
            return
        final_df = pd.read_csv(self.checkpoint_csv).drop_duplicates(subset=["Story ID"])
        final_df.to_excel(self.final_excel, index=False)
        print(f"Exported {len(final_df)} rows to {self.final_excel}")

    async def _run_extraction(self, page: Page, limit: Optional[int] = None) -> None:
        disc_cert = self._verify_hitl_gate()
        manifest_df = pd.read_csv(self.manifest_path)

        completed_ids: set[str] = set()
        if self.checkpoint_csv.exists():
            existing_df = pd.read_csv(self.checkpoint_csv)
            id_col = "Story ID" if "Story ID" in existing_df.columns else "story_id"
            completed_ids = set(existing_df[id_col].astype(str))

        total_manifest = len(manifest_df)
        print(
            f"\nResuming {self.journal}: {len(completed_ids)} already checkpointed, "
            f"{total_manifest - len(completed_ids)} remaining."
        )

        file_hashes: dict[str, str] = {}
        passed_count = quarantined_count = failed_count = processed_this_run = 0
        review_rows: list[dict] = []

        try:
            for idx, row in manifest_df.iterrows():
                if limit is not None and processed_this_run >= limit:
                    break

                row_dict = {k: (None if pd.isna(v) else v) for k, v in row.to_dict().items()}
                if isinstance(row_dict.get("tags"), str):
                    row_dict["tags"] = json.loads(row_dict["tags"].replace("'", '"'))
                elif row_dict.get("tags") is None:
                    row_dict["tags"] = []

                item = StoryMetadata.model_validate(row_dict)
                if item.story_id in completed_ids:
                    continue

                processed_this_run += 1
                t0 = time.perf_counter()
                text, status, err = await self._extract_with_retry(page, item)
                latency_ms = round((time.perf_counter() - t0) * 1000, 2)

                if err is not None or text is None:
                    failed_count += 1
                    guardrail_status = "failed"
                    word_count = 0
                    pii_flags: list[str] = []
                    review_rows.append(
                        {
                            "story_id": item.story_id,
                            "url": str(item.article_url),
                            "reasons": f"fetch_error:{err}",
                        }
                    )
                    print(
                        f"  [{idx + 1}/{total_manifest}] FAILED: {item.story_id} ({err})"
                    )
                else:
                    res = evaluate_story(text)
                    word_count = res.word_count
                    pii_flags = res.pii_flags
                    if res.passed:
                        passed_count += 1
                        guardrail_status = "passed"
                        out_file = self.output_dir / f"{item.story_id}.txt"
                        out_file.write_text(text, encoding="utf-8")
                        file_hashes[item.story_id] = sha256_text(text)
                    else:
                        quarantined_count += 1
                        guardrail_status = "quarantined"
                        q_file = self.quarantine_dir / f"{item.story_id}.txt"
                        q_file.write_text(text, encoding="utf-8")
                        review_rows.append(
                            {
                                "story_id": item.story_id,
                                "url": str(item.article_url),
                                "reasons": "; ".join(res.failure_reasons),
                            }
                        )

                    # Checkpoint only on successful fetch so failures retry on resume
                    checkpoint_row = pd.DataFrame([item.to_export_dict()])
                    checkpoint_row.to_csv(
                        self.checkpoint_csv,
                        mode="a",
                        header=not self.checkpoint_csv.exists(),
                        index=False,
                    )
                    print(
                        f"  [{idx + 1}/{total_manifest}] {guardrail_status.upper()}: "
                        f"{item.title} ({item.story_id}) [{word_count}w]"
                    )

                prov = ProvenanceRecord(
                    story_id=item.story_id,
                    source_url=str(item.article_url),
                    http_status=status,
                    parser_version=self.parser_version,
                    word_count=word_count,
                    guardrail_status=guardrail_status,
                    pii_flags=pii_flags,
                    latency_ms=latency_ms,
                )
                with self.provenance_path.open("a", encoding="utf-8") as f:
                    f.write(prov.model_dump_json() + "\n")

                await self.polite_sleep()
        finally:
            if review_rows:
                pd.DataFrame(review_rows).to_csv(
                    self.review_queue_path,
                    mode="a",
                    header=not self.review_queue_path.exists(),
                    index=False,
                )
            self._export_excel_from_checkpoint()

            ext_cert = ExtractionCertificate(
                journal=self.journal,
                parser_version=self.parser_version,
                source_manifest_sha256=disc_cert.manifest_sha256,
                total_attempted=passed_count + quarantined_count + failed_count,
                passed_count=passed_count,
                quarantined_count=quarantined_count,
                failed_count=failed_count,
                file_hashes=file_hashes,
            )
            self.extraction_cert_path.write_text(
                ext_cert.model_dump_json(indent=2), encoding="utf-8"
            )
            print(
                f"\n=== EXTRACTION SUMMARY: {self.journal} ===\n"
                f"Passed: {passed_count} | Quarantined: {quarantined_count} | Failed: {failed_count}"
            )