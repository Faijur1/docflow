# Deploying DocFlow

Backend on Render (free), portal on Vercel (free), database staying on
Supabase.

Read **section 4 first**. It is the one that decides whether anybody can stay
signed in, and it is not obvious.

---

## 1. Render — the API

| Setting | Value |
| --- | --- |
| Root directory | `backend` |
| Runtime | Python 3 |
| Build command | `pip install -r requirements.txt` |
| Start command | `uvicorn app.main:app --host 0.0.0.0 --port $PORT` |
| Health check path | `/api/v1/health` |

**No `--reload`.** It restarts the worker on any file change, and during the
restart the port stops accepting — requests fail at the transport level with
nothing in the log. That is a development affordance and nothing else.

`--host 0.0.0.0` and `$PORT` are both required: Render routes to the port it
assigns, and a process bound to `127.0.0.1` is unreachable from outside the
container.

Two things about the free tier worth knowing before you judge the deployment:

- **It sleeps.** After about 15 minutes idle the service is spun down, and the
  next request pays roughly 50 seconds of cold start. The first sign-in after
  a quiet period will look broken and is not.
- **The health check keeps it awake only while Render is checking it**, which
  does not prevent the idle spin-down on the free plan.

`/api/v1/health` deliberately touches no database, so it answers while
Supabase is unreachable. That is right for a liveness probe — it says "the
process is up", not "everything works" — but it means a green health check is
not evidence the database is reachable.

### Migrations

Not run by the build. Apply them yourself against the deployed database before
or just after the first deploy:

```
cd backend
python scripts/apply_migrations.py
```

Re-running is safe; every migration is written to be idempotent. **Run `0023`
again after the code is deployed** — see the note in its header: a company
registering between the migration landing and the new code starting gets a
null `verification_path` and is stuck until the backfill runs a second time.

---

## 2. Vercel — the portal

| Setting | Value |
| --- | --- |
| Root directory | `frontend` |
| Framework preset | Next.js |
| Build command | *(leave as the default)* `next build` |
| Install command | *(leave as the default)* |
| Output directory | *(leave as the default — Next.js manages it)* |

Nothing unusual is needed. The one piece of configuration that matters is
`BACKEND_ORIGIN`, which turns on the proxy described in section 4.

---

## 3. Environment variables

Names only. **Never commit these values, and never paste a secret into a
chat, a ticket or a commit message.**

### Render — required

The service refuses to start without these. That is deliberate: each one is
wrong in a way that otherwise looks healthy.

| Name | Secret | Notes |
| --- | --- | --- |
| `ENVIRONMENT` | | Must be `production`. Everything below is gated on it. |
| `SECRET_KEY` | **yes** | Signs sessions. 32+ random bytes. |
| `BLIND_INDEX_PEPPER` | **yes** | Employee lookup hashing. Changing it orphans every existing blind index. |
| `OTP_PEPPER` | **yes** | Changing it invalidates outstanding codes. |
| `SWEEP_TRIGGER_TOKEN` | **yes** | Authenticates the retention sweep trigger. |
| `AUDIT_OVERSIGHT_TOKEN` | **yes** | Authenticates chain verification. |
| `SUPABASE_URL` | | Project URL. |
| `SUPABASE_ANON_KEY` | **yes** | Treat as secret even though it is publishable. |
| `SUPABASE_SERVICE_ROLE_KEY` | **yes** | **The most dangerous value here** — it bypasses RLS entirely. |
| `DOCUMENT_ENCRYPTION_KEY` | **yes** | Base64 of 32 bytes. **Lose it and every held document is unreadable** — there is no recovery, by design. |
| `ALLOWED_HOSTS` | | Your Render hostname, e.g. `docflow-api.onrender.com`. A wildcard is refused. |
| `BACKEND_CORS_ORIGINS` | | Your Vercel URL, `https://…vercel.app`. Must be https and not loopback. |
| `COOKIE_SECURE` | | `true`. Refused as false in production. |
| `PORTAL_PROXIES_API` | | `true`. Says that the portal serves this API on its own origin — see section 4. Without it, boot fails. |
| `TRUST_PROXY_HEADERS` | | `true` on Render — it sits behind a proxy. No default is safe, so it must be set explicitly. |
| `API_KEY_ENVIRONMENT` | | `live`. Otherwise keys are minted `dfk_test_`, which is what somebody reads to decide whether a leaked key matters. |
| `EMAIL_PROVIDER` | | `resend`. See section 5. |
| `RESEND_API_KEY` | **yes** | Required whenever the provider is `resend`. |
| `EMAIL_FROM` | | A sender on a domain you have verified with Resend. `onboarding@resend.dev` is refused — unless `UNSAFE_STAGING_EMAIL_RECIPIENT` is set, below. |
| `CONSENT_PORTAL_URL` | | `https://<vercel-app>/consent` |
| `PASSWORD_RESET_URL` | | `https://<vercel-app>/reset-password` |
| `INVITE_PORTAL_URL` | | `https://<vercel-app>/invite` |

The three URLs above are refused in production if they are loopback or plain
http. They are sent **to employees by email**, and nothing the operator clicks
reveals that they point at a laptop — the request succeeds, the mail is
delivered, and the recipient is the only person who sees a dead link.

### A deployment with no sending domain

Without a verified domain there is no sender that can deliver, and production
refuses the shared one — correctly, because every consent request to an
employee would fail while the service looked healthy.

For a deployment that exists only for you, set:

```
UNSAFE_STAGING_EMAIL_RECIPIENT=your.own@address
EMAIL_FROM=onboarding@resend.dev
```

That permits the shared sender **and enforces its limitation**: delivery to
any other address is refused before the request is made, with a reason in the
log. The thing that makes the shared sender tolerable stops depending on
Resend happening to reject everyone else.

It is an address, not a flag, on purpose — `true` is one copied line away from
a real deployment and the consequence there is silent, whereas an address is a
statement about one specific inbox. Every start logs a warning while it is
set, because the deployment that has been running for a month is the one whose
operator has forgotten.

**Everything else still applies.** This is still `ENVIRONMENT=production`, so
`COOKIE_SECURE`, `ALLOWED_HOSTS`, the employee-facing URLs, `live` API keys
and HSTS are all still enforced. Do not reach for `ENVIRONMENT=staging`
instead: every production guard is keyed on `ENVIRONMENT == "production"`, so
staging switches off all of them at once — including the one that permits the
logging sender, which writes OTPs to the log.

Clear it and verify a domain before anyone else uses the deployment.

### Render — optional

`DATABASE_URL` (**secret** — it contains a password) is only needed by the
migration script, not by the running service. `COOKIE_DOMAIN` must stay unset
on `onrender.com`/`vercel.app`: both are public suffixes, so a domain-scoped
cookie cannot be set for them. `COOKIE_SAMESITE` — see section 4.

Everything else has a defensible default. The rate limits, retention windows
and Argon2 costs are all tunable but need no attention to deploy.

### Vercel

| Name | Secret | Notes |
| --- | --- | --- |
| `BACKEND_ORIGIN` | | `https://docflow-api.onrender.com`. Read at build time, server-side only. Turns on the proxy. |
| `NEXT_PUBLIC_API_URL` | | **Your own Vercel URL**, e.g. `https://docflow-portal.vercel.app`. See section 4 — this is the counter-intuitive one. |

`NEXT_PUBLIC_*` is embedded in the JavaScript sent to the browser. Never put a
secret behind that prefix; there is nothing secret here.

---

## 4. What changes for production — and the cookie problem

### The problem

Sessions are an `HttpOnly` cookie with `SameSite=Strict`. A browser will not
attach a `SameSite=Strict` (or `Lax`) cookie to a request aimed at a
**different site**, and `vercel.app` and `onrender.com` are different sites.

So if the portal called the API directly:

1. Sign-in succeeds and the cookie is stored.
2. Every request after it goes out **without** the cookie.
3. The API answers 401, the portal sends you back to the login page.

A login that appears to work and then bounces you, with nothing wrong in any
log. Both halves are correctly configured on their own, which is why nothing
else catches it.

`SameSite=None` is the obvious reply and a poor one: Safari blocks
third-party cookies outright, Firefox's Total Cookie Protection partitions
them, and Chrome is phasing them out. It would work on your machine and fail
for a share of real users.

### The fix: let the portal serve the API

`frontend/next.config.mjs` rewrites `/api/*` to `BACKEND_ORIGIN`. Every
request the **browser** makes goes to the Vercel origin, so the cookie is
first-party and `SameSite=Strict` keeps working. Vercel forwards to Render
server-side, where same-site rules do not apply.

This is why `NEXT_PUBLIC_API_URL` is your **own** Vercel URL rather than the
Render one. The portal writes `/api/v1/...` onto that base, the browser calls
itself, and the rewrite does the rest.

Set, then:

- `BACKEND_ORIGIN` = `https://docflow-api.onrender.com` (Vercel)
- `NEXT_PUBLIC_API_URL` = `https://docflow-portal.vercel.app` (Vercel)
- `PORTAL_PROXIES_API` = `true` (Render) — the API cannot see how requests
  reach it, so this declares the arrangement. Leave it false and boot fails
  with the cross-site message, which is the right answer for a portal calling
  the API directly.
- `COOKIE_SAMESITE` — leave unset. `strict` is correct here.
- CORS is no longer involved in normal operation, but
  `BACKEND_CORS_ORIGINS` is still required and should name the Vercel URL:
  it is what makes a direct cross-origin call behave sanely rather than
  mysteriously.

**The backend refuses to start in the broken shape.** If `ALLOWED_HOSTS` and
`BACKEND_CORS_ORIGINS` are on different sites, `PORTAL_PROXIES_API` is false
and `COOKIE_SAMESITE` is not `none`, boot fails with a message naming both
ways out. A failed deploy is a better outcome than a login that silently does
not persist.

### Two consequences of proxying, stated plainly

- **Client IPs.** Requests reach the API via Vercel, so `X-Forwarded-For`
  carries Vercel's edge address as well as the client's. Anonymous rate
  limits may therefore bucket more coarsely than you would like. The limits
  that matter most are keyed per company or per address, not per IP, so this
  is a sharp edge rather than a hole — but it is worth knowing before you
  tune anything.
- **Bandwidth.** All API traffic now counts against the Vercel free tier as
  well as Render's.

### The better answer, once there is a domain

With `api.yourdomain.com` and `app.yourdomain.com` the two are the same site:
the proxy becomes unnecessary, `SameSite=Lax` is enough, `COOKIE_DOMAIN` can
be set, and client IPs arrive intact. That pairs naturally with the rename —
worth doing together rather than twice.

---

## 5. What refuses to start, and what to set instead

Each of these is a development default that is silently wrong in production.
All of them are boot errors naming the setting.

| Refuses when | Set instead |
| --- | --- |
| `EMAIL_PROVIDER=logging` | `resend`. The logging sender **writes OTPs and invitation links to the log** and delivers nothing. It also refuses to be constructed in production as a second barrier. |
| `UNSAFE_STAGING_EMAIL_RECIPIENT` set with `EMAIL_PROVIDER=logging` | One or the other. Restricting the recipient of a sender that delivers nothing, and logs the codes, protects nobody. |
| `UNSAFE_STAGING_EMAIL_RECIPIENT` that is not one address | A single address. A value matching no recipient turns "only me" into "nobody". |
| `EMAIL_PROVIDER=resend` with no `RESEND_API_KEY` | The key. Checked at boot, not at the first send — otherwise it surfaces with an employee waiting on a consent link. |
| `EMAIL_FROM` on `resend.dev` or a reserved TLD | A sender on a domain verified with Resend. The shared sender only delivers to the Resend account owner, so everyone else silently receives nothing. |
| `ALLOWED_HOSTS` empty or `*` | Your real hostname. A wildcard across a shared platform domain accepts every other tenant's hostname. |
| `BACKEND_CORS_ORIGINS` empty, `*`, http, or loopback | Your `https://…vercel.app`. Browsers reject a wildcard with credentials anyway, so it would fail confusingly rather than work. |
| `COOKIE_SECURE=false` | `true`. Otherwise the session cookie can cross plain HTTP. |
| `TRUST_PROXY_HEADERS` not set at all | `true` on Render. Unset behind a proxy, every anonymous rate limit collapses into one bucket and a single attacker locks out everybody; set true when directly exposed, any client can spoof `X-Forwarded-For` and reset its own budget. There is no safe default, so a choice is required. |
| `API_KEY_ENVIRONMENT != live` | `live`. |
| `HSTS_MAX_AGE_SECONDS=0` | Leave the default. Zero is a valid header that tells browsers to *stop* enforcing HTTPS, so it looks configured while doing the opposite. |
| `DOCUMENT_ENCRYPTION_KEY` missing | A base64 32-byte key. Without it every upload fails, and the browser upload path is the only route for a receiving company with no integration. |
| Placeholder or reused secrets | Distinct real values. Checked in **every** environment: a placeholder that passes validation as real is the worst kind of silent failure. |
| A cross-site portal origin with `PORTAL_PROXIES_API` false (section 4) | `PORTAL_PROXIES_API=true` with the proxy, or `COOKIE_SAMESITE=none` without it. |
| `COOKIE_SAMESITE=none` without `COOKIE_SECURE` | Both, or neither. Checked in every environment: a browser discards that combination, so it delivers nothing while looking configured. |

---

## 6. Known gaps at the time of writing

Not blockers, but you should deploy knowing them.

- **No malware scanning.** Documents pass through unscanned. There is a
  written pilot disclosure for this (`docs/PILOT_DISCLOSURE.md`) and the
  collect screen says so. It is an accepted interim posture, not a permanent
  one.
- **Digest notifications are not built.** Companies are not emailed when a
  request arrives; somebody has to look.
- **The platform admin account** is created by hand. Registration approval,
  suspension and reinstatement all go through it, so it must exist before the
  first company registers.
- **`service_role` holds DELETE and TRUNCATE schema-wide** (finding D-4).
  The tables that matter revoke them individually, but the default grant is
  broader than it should be.
- **Dependency advisories.** The Tailwind build chain has open advisories
  whose only fix is a major version; they run at build time over files we
  author, not over anything an attacker sends.
