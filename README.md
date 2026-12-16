# web-scraper — Governance-First Web Scraping Framework

`web-scraper` is a modular Python scraping framework built around Playwright, BeautifulSoup, and Pydantic. It enforces pre-flight ethical checks, human-in-the-loop (HITL) approval gates, content quality guardrails, and cryptographic provenance tracking across a two-stage discovery and extraction pipeline.

## Architecture

```text
web-scraper/
├── core/
│   ├── pipeline.py         # Abstract BaseJournalPipeline: discovery, HITL gates, resumable extraction
│   ├── guardrails.py       # Pre-flight robots.txt AI opt-out, rights/terms scanner, post-extraction QA
│   └── schemas.py          # Pydantic models for metadata, provenance logs, and audit certificates
├── scrapers/
│   └── sample_magazine.py  # Reference scraper implementing the BaseJournalPipeline interface
└── requirements.txt
```

### Key Capabilities

* **Pre-Flight Ethical Gate:** Checks `robots.txt` for AI/LLM crawler disallows (`GPTBot`, `ClaudeBot`, `Google-Extended`, `CCBot`, etc.) before launching a browser. Writes an `ethical_halt.json` audit record and halts execution if blocked.
* **Rights & Terms Scanning:** Automatically fetches and SHA-256 hashes common policy pages (`/terms`, `/copyright`, `/rights`, etc.) and flags clauses related to AI/TDM, scraping, and copyright.
* **Human-in-the-Loop (HITL) Gate:** Extraction is locked until a reviewer inspects the discovery manifest and policy scan, then explicitly sets `"hitl_approved": true` in `discovery_cert.json` and `"hitl_rights_approved": true` in `rights_cert.json`. Manifest integrity is verified via SHA-256 before extraction begins.
* **Post-Extraction Guardrails & Quarantine:** Evaluates extracted text for word-count bounds, UTF-8 encoding corruption, residual HTML, paywall/Cloudflare block phrases, and PII leakage (emails, phone numbers, author bios). Flagged items are routed to `quarantine/` and logged to a review queue.
* **Resumable & Auditable:** Checkpoints completed items to CSV so interrupted runs resume cleanly, logs per-item latency and status to `*_provenance.jsonl`, exports final metadata to `.xlsx`, and writes an `extraction_cert.json` with SHA-256 hashes of all passed files.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install firefox
```

## Usage

`scrapers/sample_magazine.py` demonstrates the `BaseJournalPipeline` interface using `https://example.com` as a placeholder target. To adapt it for a real target, subclass `BaseJournalPipeline` and implement `discover()` and `extract_story()`.

1. **Run Discovery:**
   Ensure `RUN_MODE = "discover_only"` in `scrapers/sample_magazine.py`, then run:
   ```bash
   python -m scrapers.sample_magazine
   ```
   This generates `output/<Journal>/` containing the discovery manifest CSV, `discovery_cert.json`, and `rights_cert.json`.

2. **Approve HITL Gates:**
   Inspect the manifest and policy scan results, then set:
   * `"hitl_approved": true` in `output/<Journal>/discovery_cert.json`
   * `"hitl_rights_approved": true` in `output/<Journal>/rights_cert.json`

3. **Run Extraction:**
   Update `RUN_MODE = "extract"` in `scrapers/sample_magazine.py` and re-run:
   ```bash
   python -m scrapers.sample_magazine
   ```
