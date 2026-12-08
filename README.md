# 🏏 CricPulse-Portal — Developer Control Plane & Analytics Hub

> **Architected, directed, and security-hardened by [Mohd Hamza Shaikh](https://github.com/ShaikhHamza104)** — The **Django 5.2 + PostgreSQL 18** developer portal for **[CricPulse-Engine](https://github.com/ShaikhHamza104/CricPulse-Engine)**.
>
> 🌐 **Live Portal:** [cricpulse-portal.onrender.com](https://cricpulse-portal.onrender.com) | 🏏 **Live Analytics:** [/analytics/](https://cricpulse-portal.onrender.com/analytics/) | ⚙️ **Engine API:** [cricpulse-engine.onrender.com/docs](https://cricpulse-engine.onrender.com/docs)

[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-blue.svg?logo=python&logoColor=white)](https://python.org)
[![Django 5.2+](https://img.shields.io/badge/Django-5.2+-092e20.svg?logo=django&logoColor=white)](https://djangoproject.com)
[![Tests](https://img.shields.io/badge/Tests-61%20Passed-brightgreen.svg)](tests/)
[![uv](https://img.shields.io/badge/uv-Packaging-DE5FE9.svg)](https://github.com/astral-sh/uv)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

---

## 📌 What Is It?
The **Control Plane & Showcase UI** for CricPulse: handles developer signup, SHA-256 API key issuance (`cric_live_...`), real-time key verification for FastAPI, an Admin Operations Console, an IPL Analytics Hub, and a Live API Playground.

## 🔍 Problem & Market Gaps
* **APIs lack developer onboarding:** Raw REST endpoints need user auth, scoped key creation, masked display, and instant revocation.
* **512 MB RAM contention:** Isolating Django ORM from DuckDB OLAP prevents memory crashes under free cloud tiers.
* **Unaudited AI code:** AI-generated portals often ship with SSRF holes, plaintext keys in DBs, and broken service auth.

## 🛠️ Engineering Approach & Ownership
```
Browser ─▶ CricPulse-Portal (Django + Postgres 18) ◀─ X-Internal-Secret ─▶ CricPulse-Engine (FastAPI + DuckDB)
```
* **End-to-End Core Backend ([CricPulse-Engine](https://github.com/ShaikhHamza104/CricPulse-Engine)):** Built 100% from scratch by **Mohd Hamza Shaikh** (`FastAPI`, `DuckDB`, `Parquet`, `110` tests, `0` Flake8/Mypy issues).
* **Prompt-Engineered + Human-Hardened Portal (`CricPulse-Portal`):** Generated using structured prompts from my **CampusX Prompt Engineering** course, then **personally reviewed, debugged, hardened, and integrated** by me:
  * **Cryptographic Keys:** SHA-256 hashed at rest (`cric_live_...`), revealed once at generation, masked in UI, instantly revocable.
  * **Security Hardening:** Strict regex SSRF allowlist on `/analytics/proxy/`, constant-time HMAC `/api/internal/verify-key/`, PBKDF2 + CSRF + brute-force throttling.
  * **Cloud & Persistence:** Wired to **PostgreSQL 18** (`DATABASE_URL`), **Gunicorn + WhiteNoise**, and automated `ensure_superuser` startup.

## 💡 Why Use CricPulse & Recruiter Highlights
| Area | What Makes It Stand Out |
|---|---|
| **Ownership** | End-to-end `FastAPI` data engine + disciplined, security-audited AI-assisted `Django` control plane |
| **Test Suite** | **61 / 61 `pytest` tests passing** (`171` total across Engine + Portal) incl. SSRF & cross-service contract tests |
| **Live Features** | Rivalry Arena (`CSK vs RCB`), Orange/Purple Caps, Player Scout, Masked Keys Workbench, `/admin` bulk ops |
| **Production Live** | Deployed on Render (**Control Plane** in Oregon + **Data Plane** in Singapore) with `/healthz` monitoring |

---

## 🧭 Key Portal Routes
> *(Hosted on Render Free tier — first cold load after idle takes ~30–60s.)*

* **Showcase & Workbench:** `/` · `/analytics/` (Rivalry, Caps, Player Scout) · `/analytics/proxy/` · `/docs/` · `/pricing/`
* **Auth & Keys:** `/accounts/signup/` · `/accounts/login/` · `/dashboard/` · `/keys/create/` · `/keys/<id>/revoke/`
* **Internal & Ops:** `/admin/` · `/api/internal/verify-key/` · `/healthz`

## ⚡ Quickstart & Render Deployment
```bash
git clone https://github.com/ShaikhHamza104/CricPulse-Portal.git && cd CricPulse-Portal
uv sync && uv run python manage.py migrate && uv run python manage.py createsuperuser
uv run python manage.py runserver        # Local portal at http://127.0.0.1:8000/
uv run pytest                           # Run all 61 automated tests
```
Includes turnkey [render.yaml](render.yaml) (`collectstatic --noinput && migrate && ensure_superuser`, Gunicorn + WhiteNoise). Uses Tailwind CDN runtime in `templates/base.html` to keep Render builds pure-Python (AOT build step planned).

---

## 👨‍💻 Author & License
**Mohd Hamza Shaikh** · [@ShaikhHamza104](https://github.com/ShaikhHamza104)  
MIT License ([LICENSE](LICENSE)) · Cricket data via [Cricsheet](https://cricsheet.org/) (ODbL).
