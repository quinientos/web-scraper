import asyncio
import re
from typing import Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from playwright.async_api import Page

from core.pipeline import BaseJournalPipeline
from core.schemas import StoryMetadata


class SampleMagazinePipeline(BaseJournalPipeline):
    journal = "SampleMagazine"
    base_url = "https://example.com"
    parser_version = "1.0.0"
    min_year = 2020
    exclude_tags = ["interviews", "reviews"]
    delay_range = (1.5, 3.0)

    async def discover(self, page: Page) -> tuple[list[StoryMetadata], int]:
        items: list[StoryMetadata] = []
        pages_crawled = 0
        max_pages = 3

        for page_num in range(1, max_pages + 1):
            archive_url = f"{self.base_url}/fiction/page/{page_num}/"
            resp = await page.goto(archive_url, wait_until="domcontentloaded")
            if not resp or resp.status != 200:
                break

            pages_crawled += 1
            soup = BeautifulSoup(await page.content(), "html.parser")

            for card in soup.select("article.story-card"):
                link_el = card.select_one("h2.story-title a")
                if not link_el or not link_el.get("href"):
                    continue

                article_url = urljoin(self.base_url, link_el["href"])
                slug = article_url.rstrip("/").split("/")[-1]
                title = link_el.get_text(" ", strip=True)

                author_el = card.select_one(".story-author")
                author = author_el.get_text(" ", strip=True) if author_el else "Unknown"

                date_el = card.select_one("time")
                pub_date = date_el.get("datetime", "")[:10] if date_el else None
                year = int(pub_date[:4]) if pub_date and pub_date[:4].isdigit() else None

                if year is not None and year < self.min_year:
                    continue

                tags = [
                    t.get_text(" ", strip=True).lower()
                    for t in card.select(".story-tags a")
                ]
                if any(t in self.exclude_tags for t in tags):
                    continue

                items.append(
                    StoryMetadata(
                        story_id=slug,
                        title=title,
                        author=author,
                        publication_date=pub_date,
                        year=year,
                        tags=tags or ["fiction"],
                        article_url=article_url,
                    )
                )

            await self.polite_sleep()

        return items, pages_crawled

    async def extract_story(
        self, page: Page, item: StoryMetadata
    ) -> tuple[str, Optional[int]]:
        resp = await page.goto(str(item.article_url), wait_until="domcontentloaded")
        status = resp.status if resp else None
        if status != 200:
            return "", status

        soup = BeautifulSoup(await page.content(), "html.parser")
        body = soup.select_one("article .story-body")
        if not body:
            return "", status

        for tag in body.select("script, style, iframe, figure, figcaption, aside"):
            tag.decompose()

        for bq in body.select("blockquote"):
            bq.replace_with(f"\n\n> {bq.get_text(' ', strip=True)}\n\n")

        for br in body.select("br"):
            br.replace_with("\n")

        blocks = [
            el.get_text(" ", strip=True)
            for el in body.find_all(["p", "h2", "h3", "li"])
            if el.get_text(strip=True)
        ]
        cleaned = "\n\n".join(blocks)
        cleaned = re.sub(r"[ \t]+", " ", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

        return cleaned, status


if __name__ == "__main__":
    # Run "discover_only" first, approve discovery_cert.json & rights_cert.json,
    # then switch to "extract".
    RUN_MODE = "discover_only"
    pipeline = SampleMagazinePipeline()
    #asyncio.run(pipeline.run(mode=RUN_MODE))
    asyncio.run(pipeline.run(mode=RUN_MODE, triage_provider="gemini"))
    #asyncio.run(pipeline.run(mode=RUN_MODE, triage_provider="claude"))