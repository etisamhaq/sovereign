# Sovereign: AI compliance audits

**Sovereign checks contracts and policies against GDPR, HIPAA and SOC 2, and quotes the evidence for each finding. You can host it yourself and run the AI on your own AMD Instinct GPUs, so confidential documents stay on your infrastructure.**

![Python](https://img.shields.io/badge/Python-3.11-blue.svg)
![Django](https://img.shields.io/badge/Django-5.2%20%2B%20DRF-092E20.svg)
![React](https://img.shields.io/badge/React-19%20%2B%20TypeScript-61DAFB.svg)
![vLLM](https://img.shields.io/badge/Inference-vLLM%20on%20AMD%20Instinct-ED1C24.svg)
![Tests](https://img.shields.io/badge/Backend%20tests-466-success.svg)

**[Live site](https://sovereign-compliance.vercel.app)** | **[Demo video](https://www.youtube.com/watch?v=pOuu0PAxCQk)**

> **The live site is a demo.** It has no AMD GPU connected, so documents you audit there are sent to a cloud AI provider (Groq, with Cloudflare and OpenRouter as backups). Don't upload confidential documents to it. To keep documents private, host Sovereign yourself, connect your own AMD server and [turn off the cloud fallback](#keeping-documents-private).

## Demo video

[![Watch the Sovereign demo on YouTube](https://img.youtube.com/vi/pOuu0PAxCQk/maxresdefault.jpg)](https://www.youtube.com/watch?v=pOuu0PAxCQk)

## Screenshots

**Homepage**

![Sovereign homepage](docs/images/home.jpg)

**Audit page:** upload or paste a document, pick a framework, and get a risk score with one finding per rule.

![Audit of a sample privacy policy, showing a high risk score and the findings](docs/images/audit.jpg)

**Compare two versions:** see which rules changed after you edit a document.

![Comparison showing the risk score falling from 58 to 12 and four rules now compliant](docs/images/compare.jpg)

**PDF report**

<img src="docs/images/report.jpg" alt="PDF compliance report" width="560">

## Features

- **Upload PDF, Word (`.docx`) or text files** up to 10 MB, or paste the text. Scanned PDFs are not supported yet.
- **Three frameworks, 19 rules:** GDPR (7), HIPAA (6) and SOC 2 (6). Each rule names the article or control it comes from.
- **Checked quotes:** each quote is compared with the document, and any that isn't there is flagged.
- **Honest gaps:** rules the AI skipped are shown as "Not checked", and a partly read document is marked as incomplete.
- **Long documents** up to 100,000 characters are read in parts.
- **Saved audits** can be reopened, compared or deleted. Results and short quotes are saved, never the full document.
- **PDF and Markdown reports.**

Findings are written by AI and are not legal advice. Have a person review them.

---

## The problem

Regulated teams (legal, healthcare, finance, security) can't paste confidential contracts and policies into a public LLM API — it's a data-governance non-starter. So compliance review stays manual, slow, and expensive.

## The solution

Sovereign can run an open model on **your own AMD Instinct GPUs through vLLM and ROCm**. You upload a document, pick a framework, and get a cited risk report. Which AI provider reads the document is your choice:

| Provider | When to use | Privacy |
|----------|-------------|---------|
| **AMD Instinct** (vLLM/ROCm) | Confidential documents | Runs on your own GPUs — data never leaves |
| **Groq** | Used when AMD is unavailable | Managed cloud inference |
| **Cloudflare Workers AI** | Used when Groq is unavailable; free daily allowance | Managed cloud inference |
| **OpenRouter (free models)** | Used when Cloudflare is unavailable too | Managed cloud inference |
| **OpenRouter (Claude Opus 5.6)** | Only when picked: strongest model, paid per audit | Managed cloud inference |

The provider layer is a single abstraction with automatic fallback — adding a provider is a one-class change.

### Keeping documents private

By default, Sovereign tries AMD first and falls back to the cloud if it is unavailable. To make sure documents never go to a cloud provider, connect your own server and leave every cloud key empty. The keys matter most: Groq is still tried when the fallback list is empty, unless it has no key.

```bash
AMD_VLLM_BASE_URL=https://your-amd-server/v1
AGENTS_DEFAULT_PROVIDER=amd
AGENTS_FALLBACK_PROVIDERS=
GROQ_API_KEY=
CLOUDFLARE_API_TOKEN=
OPENROUTER_API_KEY=
```

## How the audit works

1. **Load:** upload a file or paste the text, then check it.
2. **Audit:** the AI checks the document against every rule in the chosen framework. Long documents are read in overlapping parts and the answers are combined.
3. **Verify:** code checks the quotes against the document and calculates the risk score. The AI doesn't set the score.
4. **Report:** findings are sorted by severity, each with its reference, quote, gap and suggested fix.

Frameworks ship as cited rule packs in `backend/agents/rulesets/` (GDPR, HIPAA, SOC 2) as plain JSON. To add a framework, add a file.

---

## Other tools

The codebase also includes a streaming chat agent, 30+ writing and research tools, and a YAML workflow engine that share the same AI providers. The writing and research tools are hidden on the website by default. Set `REACT_APP_SHOW_EXTRAS=true` in the frontend to show them.

## Tech stack

**Backend** — Python 3.11 · Django 5.2 + DRF · PostgreSQL · Redis · Celery · gunicorn
**AI** — multi-provider router (`backend/agents/llm.py`): AMD Instinct (vLLM/ROCm, OpenAI-compatible), Groq, Cloudflare Workers AI, OpenRouter, OpenAI, Anthropic, Ollama
**Frontend** — React 19 + TypeScript · Tailwind CSS · React Query · Zustand · Framer Motion
**Infra** — Docker · WhiteNoise · Railway (backend) · Vercel (frontend)

## Architecture

```mermaid
flowchart LR
    U[User: contract or policy] --> FE[React frontend<br/>Vercel]
    FE -- REST + SSE --> API[Django API<br/>Railway]
    API --> AUD[Compliance auditor<br/>run_audit]
    AUD --> RS[(Rule packs<br/>GDPR / HIPAA / SOC 2)]
    AUD --> R{LLM router<br/>with fallback}
    R -- private --> AMD[vLLM on AMD Instinct<br/>your own GPUs]
    R -- fallback 1 --> GQ[Groq]
    R -- fallback 2 --> CF[Cloudflare Workers AI]
    R -- fallback 3 --> OR[OpenRouter free models]
    AUD --> REP[Risk score + cited findings<br/>PDF + Markdown report]
    API --- PG[(PostgreSQL)]
    API --- RD[(Redis + Celery)]
```

**How the risk score is computed:** each rule has a severity weight (critical 10, high 6, medium 3, low 1). Each finding's status contributes a share of that weight (compliant 0, partial 0.5, not addressed 0.7, non-compliant 1.0). Rules that could not be checked are left out. The score is the weighted total as a percentage of the maximum, banded into Minimal, Low (>0), Medium (≥20), High (≥45) or Critical (≥70).

Code layout:

```
Frontend (React, Vercel)
   │  REST + SSE
   ▼
Django API (Railway)
   ├─ agents/                  multi-provider LLM router, agent runner, workflow engine
   │   ├─ llm.py               AMD / Groq / Cloudflare / OpenRouter / … providers (one interface)
   │   ├─ compliance.py        run_audit() + render_report() + registry tools
   │   ├─ documents.py         reads PDF, Word and text files
   │   ├─ report_pdf.py        PDF reports
   │   ├─ rulesets/            gdpr.json · hipaa.json · soc2.json
   │   └─ workflows/           compliance_audit.yaml, …
   ├─ tools/                   30+ AI tools (ai_service.py)
   ├─ accounts/ payments/ research/ community/ solutions/
   └─ core/                    settings, middleware, celery
        │
        ├─ PostgreSQL          (Railway plugin)
        ├─ Redis               (cache, Celery broker, provider key pool)
        └─ AMD vLLM endpoint   (AMD Developer Cloud — set AMD_VLLM_BASE_URL)
```

Compliance API:
- `GET  /api/agents/compliance/frameworks/` — available frameworks
- `POST /api/agents/compliance/audit/` — `{document_text, framework, provider}` → findings + Markdown report
- `POST /api/agents/compliance/extract/` — upload a PDF, Word or text file, get its text back
- `GET  /api/agents/compliance/audits/` — your saved audits
- `GET | DELETE /api/agents/compliance/audits/<id>/` — open or delete one
- `GET  /api/agents/compliance/audits/<id>/pdf/` — download it as a PDF

---

## Quick start (local, Docker)

```bash
cp backend/.env.example backend/.env   # add at least one provider's key
docker-compose -f docker-compose.dev.yml up
```

- Frontend → http://localhost:3000
- API → http://localhost:8000/api
- Admin → http://localhost:8000/admin

Seed the tool catalogue (once): `docker-compose -f docker-compose.dev.yml exec backend python manage.py populate_tools`

### Key environment variables

| Variable | Purpose |
|----------|---------|
| `AGENTS_DEFAULT_PROVIDER` | first provider tried (default `amd`) |
| `AGENTS_FALLBACK_PROVIDERS` | tried next, in order (default `groq,cloudflare,openrouter-free`) |
| `GROQ_API_KEY` / `GROQ_MODEL` | Groq managed inference |
| `CLOUDFLARE_ACCOUNT_ID` / `CLOUDFLARE_API_TOKEN` | Cloudflare Workers AI; both are needed |
| `CLOUDFLARE_MODELS` | Cloudflare models, tried in order |
| `OPENROUTER_API_KEY` / `OPENROUTER_MODEL` | OpenRouter key, and the paid model used only when picked |
| `OPENROUTER_FREE_MODELS` | up to three free models, tried in order |
| `AMD_VLLM_BASE_URL` / `AMD_VLLM_MODEL` | self-hosted AMD Instinct vLLM endpoint (the private path) |
| `DATABASE_URL` / `REDIS_URL` | Postgres + Redis |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD_HASH` | creates the admin account at startup |
| `CONTACT_FORM_EMAIL` | optional inbox for copies of contact messages, which are always saved in the admin |
| `SECRET_KEY`, `ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS` | Django / prod |

See [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) for the full deployment checklist and `backend/.env.example` for every variable.

## Deployment

- **Backend → Railway** (builds `backend/Dockerfile`; runs migrate → seed tools → gunicorn; Postgres + Redis plugins).
- **Frontend → Vercel** (CRA static build; `frontend/.env.production` points at the Railway API).

> The AMD-private provider runs on **AMD Developer Cloud** (Railway/Vercel have no AMD GPUs); point `AMD_VLLM_BASE_URL` at that endpoint. Groq, Cloudflare and OpenRouter work from Railway directly.

## Testing

```bash
cd backend && pytest -q                  # all backend tests
cd frontend && npx tsc --noEmit          # type-check
```
