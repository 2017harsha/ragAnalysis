# RAG Parameter Lab: prototype

A working prototype of the RAG Parameter Lab.

**Flow:**
1. Start a session with your username and email.
2. Upload a document.
3. Tune the RAG parameters.
4. Pick a model and enter your key.
5. Test answers in chat.
6. Download a PDF report.

**Prototype choices:**
- **No sign-in code.** The start screen asks only for a username and email; the email isn't verified. Email OTP sign-in is planned for go-live.
- **Session-only data.** Documents, keys, chats and reports are held in the backend's memory. They are deleted when you log out, after 30 minutes idle, after 8 hours, or when the backend restarts. Nothing is written to disk.
- **Works offline.** The default **Demo (offline)** provider and **Local hashing** embeddings need no API key, so you can try the whole flow straight away. Add an Anthropic, OpenAI, Gemini or Groq key (or run Ollama) to test real models.

```
Software/
  backEnd/    FastAPI app (Python 3.12)
    app/
      main.py            app, CORS, error format, session sweeper
      api.py             all HTTP routes
      store.py           in-memory session store (swap for Redis when going live)
      security.py        signed cookie, CSRF header check, key encryption, log redaction
      rag_config.py      parameter ranges and defaults
      ingest.py          extract (PDF/DOCX/TXT/MD), chunk, embed, retrieve (similarity / MMR)
      providers.py       Demo, Anthropic, OpenAI, Gemini, Groq, Ollama adapters + local embeddings
      services.py        indexing, key lookup, audit log
      report_pdf.py      PDF report (ReportLab, built in memory)
      config/providers.yaml   models, capabilities, prices
    tests/test_api.py    end-to-end API tests
  frontEnd/   React + Vite + TypeScript + Tailwind
    src/pages/           Start, Documents, Parameters, Agents, Chat, Report
```

## Requirements

- Python 3.12
- Node.js 20 or later

## First-time setup

Backend:

```powershell
cd C:\PP\RAG_Analysis\Software\backEnd
```

```powershell
py -3.12 -m venv .venv
```

```powershell
.\.venv\Scripts\python -m pip install -r requirements.txt
```

Frontend:

```powershell
cd C:\PP\RAG_Analysis\Software\frontEnd
```

```powershell
npm install
```

## Run

Run the backend and frontend in two terminals.

Terminal 1, backend (http://127.0.0.1:8000):

```powershell
cd C:\PP\RAG_Analysis\Software\backEnd; .\.venv\Scripts\python -m uvicorn app.main:app --reload --port 8000
```

Terminal 2, frontend (http://localhost:5173):

```powershell
cd C:\PP\RAG_Analysis\Software\frontEnd; npm run dev
```

Open http://localhost:5173. The Vite dev server forwards `/api` to the backend, so the session cookie stays on one origin.

## Tests

```powershell
cd C:\PP\RAG_Analysis\Software\backEnd; .\.venv\Scripts\python -m pytest -q
```

The 11 tests cover:
- the session requirement and CSRF header;
- upload validation (type, size, 3-document limit);
- PDF, DOCX and MD ingestion;
- re-indexing when chunk settings change;
- chat streaming and the memory window;
- ratings;
- the PDF report and its one-time download;
- session isolation;
- logout wiping the session;
- keys never being sent back to the browser;
- no files being written by upload, chat or report.

## Deploy with Docker

Two containers run behind one address:
- **proxy** (Caddy) serves the built React app and forwards `/api` to the backend. Given a domain, it gets an HTTPS certificate automatically.
- **backend** (FastAPI) has a read-only filesystem and no data volumes, and isn't published to the host.

| File | What it does |
| --- | --- |
| `docker-compose.yml` | Runs both containers; only the proxy opens ports 80 and 443 |
| `backEnd/Dockerfile` | Python 3.12 image, non-root user, one uvicorn worker, built-in health check |
| `deploy/proxy.Dockerfile` | Builds the frontend with Node 22, then serves it from a Caddy image |
| `deploy/Caddyfile` | 21 MB upload limit, unbuffered chat streaming, app routing, security headers |
| `.env.example` | Settings template; copy it to `.env` next to the compose file |

Steps, on a machine or VM with Docker:

1. Copy `.env.example` to `.env`.
2. Fill in `SECRET_KEY` and `ENCRYPTION_KEY`. Each has a one-line command in the file to generate it. Compose refuses to start without them.
3. For a real domain, set `SITE_ADDRESS=lab.example.com`, `COOKIE_SECURE=true` and `CORS_ORIGINS=https://lab.example.com`. Point the domain's DNS at the machine and open ports 80 and 443.
4. Start it:

```powershell
cd C:\PP\RAG_Analysis\Software; docker compose up -d --build
```

Open http://localhost (or your domain). Check the containers with `docker compose ps`; both should show as healthy.

**Keep the backend at one container.** It holds every session in memory, so a second copy wouldn't see them. Redeploying or restarting the backend ends all sessions, so release outside working hours. Running several copies needs the Redis session store from the go-live plan.

## Deploy to Render (free, for testing)

For a test run without buying hosting, the whole app runs as **one free Render web service**. The root `Dockerfile` builds the frontend, and the backend serves both the app and `/api` from the same address, so the session cookie works without cross-site setup.

| File | What it does |
| --- | --- |
| `render.yaml` | Render Blueprint: one free Docker web service, health check on `/health`, generated `SECRET_KEY` and `ENCRYPTION_KEY`, upload limit lowered to 10 MB |
| `Dockerfile` (root) | Builds the frontend with Node 22, then runs it with the backend on Python 3.12, on the port Render gives in `$PORT` |

Steps:

1. Put the `Software` folder in a GitHub or GitLab repository (a private one is fine). `.gitignore` keeps `.env`, `.venv` and `node_modules` out.
2. In Render, choose **New → Blueprint** and pick the repository. Render reads `render.yaml`.
3. When it asks for the `COMPANY_*_KEY` values, leave them empty unless you want a shared key; users can enter their own in the app.
4. Wait for the deploy to show **Live**, then open the `https://<name>.onrender.com` address.

Each push to the repository redeploys automatically.

What to expect on the free plan:
- **It sleeps after 15 minutes without traffic.** The next visit takes about a minute to wake it, and sleeping ends every session, because sessions live in memory.
- **512 MB of memory.** That's why the upload limit is 10 MB. Raise `MAX_UPLOAD_MB` only on a bigger plan.
- **Anyone with the address can use it.** There is no sign-in in the prototype, so share the link only with testers.

When testing is done, move to your own server with **Deploy with Docker** above; nothing in the app needs to change.

## Configuration (optional)

Copy `backEnd/.env.example` to `backEnd/.env` to change settings. Everything has a working default.

| Setting | Default | Meaning |
| --- | --- | --- |
| `SECRET_KEY` | random per start | Signs the session cookie |
| `ENCRYPTION_KEY` | random per start | Fernet key that encrypts API keys in memory |
| `SESSION_IDLE_MINUTES` | 30 | Idle time before the session is wiped |
| `SESSION_MAX_HOURS` | 8 | Maximum session length |
| `MAX_UPLOAD_MB` | 20 | Upload size limit |
| `MAX_DOCUMENTS_PER_SESSION` | 3 | Documents per session |
| `COMPANY_ANTHROPIC_KEY` and the OpenAI / Gemini / Groq equivalents | empty | Optional shared key, used when a user has not added their own |
| `OLLAMA_BASE_URL` | http://localhost:11434 | Local Ollama server |
| `CORS_ORIGINS` | http://localhost:5173 | Allowed frontend origins |

**Models and prices** are listed in `backEnd/app/config/providers.yaml`. Prices are empty on purpose, so cost shows as "n/a". Fill them in (USD per 1M tokens) from each provider's price page to see estimates.

## API summary

All routes are under `/api`. Every write needs the header `X-Requested-With: rag-lab`.

| Method & path | Purpose |
| --- | --- |
| `POST /session/start` | Start a session `{username, email}` (sets the cookie) |
| `GET /auth/me` · `POST /auth/logout` | Current session · end it and delete its data |
| `POST /session/documents` | Upload; raw file body, file name in `X-Filename` |
| `GET /session/documents` · `GET`/`DELETE /session/documents/{id}` | List · status · remove |
| `POST /session/documents/{id}/activate` · `/retry` · `GET …/starters` | Choose the document · retry indexing · 3 starter questions |
| `GET`/`PUT /session/config` · `POST /session/config/reset` | Read · change (new version) · reset parameters |
| `GET /providers` | Providers, models, capabilities, embedding models |
| `GET /session/keys` · `PUT`/`DELETE /session/keys/{provider}` · `POST …/test` | Key status (last 4 only) · set (checked first) · delete · test |
| `POST /session/chat/messages` | Ask; Server-Sent Events: `sources`, `token`, `done`, `error` |
| `GET`/`DELETE /session/chat/{doc_id}` | History · clear |
| `PATCH /session/messages/{id}/rating` | 👍 / 👎 and an optional comment |
| `POST /session/reports` · `GET /session/reports/{id}` · `GET …/download` | Build the PDF · status · download once (then deleted) |
| `GET /health` | Liveness and session count |

## Known limits of the prototype

- **No email verification.** Anyone can type any email. The report marks the identity as "self-declared, not verified".
- **Single backend process.** Sessions live in that process, so a restart ends all sessions. Going live, move `store.py` to Redis with persistence turned off.
- **Approximate token counts.** Chunking uses about 4 characters per token, and the Demo provider's token counts are estimates.
- **Demo answers are quotes.** The Demo provider repeats matching sentences rather than writing an answer. Use a real provider to judge answer quality.
- **No scanned-PDF support.** Scanned PDFs (images only) give a "no text found" warning; OCR isn't included.
