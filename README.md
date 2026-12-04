# JobPipe 🔔

[![tests](https://github.com/barnavo05/jobpipe/actions/workflows/tests.yml/badge.svg)](https://github.com/barnavo05/jobpipe/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Job hunting shouldn't mean refreshing 6 portals every morning.**

JobPipe checks company career pages and job portals every day, matches what it finds against what you told it (role, experience, city), and sends you one clean Telegram message with only the jobs that fit. No spam, no repeats, no app to install.

Runs 100% free: GitHub Actions + Supabase free tier + Telegram bot.

**Try it:** [t.me/jobpipe_alerts_bot](https://t.me/jobpipe_alerts_bot). Set up in 20 seconds, get your first matches instantly, then a digest every morning and evening, or send `/jobs` anytime.

---

## How it works

```
 a few times a day (GitHub Actions, best effort)
 ┌──────────────────────────────────────────────────────────────┐
 │ 1. COLLECT                                                   │
 │    Company boards (Greenhouse, Lever, Ashby)  official APIs  │
 │    Adzuna India                               free API key   │
 │    Indeed, LinkedIn, Naukri                   via JobSpy     │
 │        ↓ clean, detect city + experience, dedupe             │
 │ 2. STORE   Supabase Postgres (jobs, users, sent, feedback)   │
 └──────────────────────────────────────────────────────────────┘
 twice a day, ~8 AM and ~6 PM IST (Vercel timers, reliable)
 ┌──────────────────────────────────────────────────────────────┐
 │ 3. MATCH   role + experience + city + excludes, ranked       │
 │ 4. NOTIFY  one Telegram digest per user, top 10 new jobs     │
 │            (each sent once, guaranteed, with backup timers)  │
 └──────────────────────────────────────────────────────────────┘
 anytime: instant bot replies (Vercel webhook), /jobs on demand
```

**The trick that keeps it free:** it searches once per *(role, city)* combo, not once per user. 500 people wanting "Data Analyst in Bengaluru" is 1 search, not 500.

**Dedupe:** the same job posted on Naukri, LinkedIn and the company site is stored once (company + title + city fingerprint), so nobody gets it three times.

**Fresher eligibility:** campus postings often say "2025 / 2026 batch only", "minimum 7 CGPA" or "B.Tech / MCA only". JobPipe reads that and shows it on the alert (🎓 *2025, 2026 batch · 7+ CGPA · B.Tech, MCA*). Freshers can share their graduation year at signup, and their degree and CGPA range with `/eligibility`. Jobs the posting clearly rules them out of are skipped. Anything unclear still gets through. See [the mini PRD](docs/prd/eligibility-filter.md).

**Fresh vs ghost jobs:** JobPipe remembers when it first and last saw every listing (for 6 months, longer than the jobs themselves). So each alert can say:
- 🆕 *Posted 5 hrs ago on the company site. You're early*
- ♻️ *Reposted 3x since Aug 12, may never close* (it disappeared and came back, or its date got bumped)
- ⏳ *Open since Sep 20, may be filled*

Fresh jobs rank higher, ghost ones lower. Nothing gets hidden, you decide.

**Clear feedback buttons:** every digest has **👍 Good matches** and **👎 A job doesn't fit**. Tap 👎, pick the job number, then say why: not my role, wrong experience level, wrong city, or hide that company for good (with Undo). Every tap shows a short popup saying what changed. `/unhide` brings hidden companies back.

---

## Setup (about 20 minutes)

### Step 1: Create your Telegram bot
1. Open Telegram, search **@BotFather**, send `/newbot`.
2. Pick a name (e.g. *JobPipe Alerts*) and a username ending in `bot`.
3. Copy the **token** it gives you. That's your `TELEGRAM_BOT_TOKEN`.
4. Optional: `/setdescription` and `/setuserpic` to make it look legit.

### Step 2: Create a free Supabase database
1. Sign up at [supabase.com](https://supabase.com), create a new project. Pick the **Mumbai (ap-south-1)** region and save the database password.
2. Click **Connect** at the top, choose **Session pooler**, copy the URI.
   It looks like `postgresql://postgres.abcd:[YOUR-PASSWORD]@aws-0-ap-south-1.pooler.supabase.com:5432/postgres`
3. Replace `[YOUR-PASSWORD]` with your password. That's your `DATABASE_URL`.

> ⚠️ Use the **Session pooler** URL, not "Direct connection". GitHub's runners are IPv4 only and the direct URL is IPv6, so it would fail.

Tables get created automatically on the first run.

### Step 3 (optional): Free Adzuna key
Sign up at [developer.adzuna.com](https://developer.adzuna.com), create an app, copy `app_id` and `app_key`. Adds another solid India source. Skip it and everything still works.

### Step 4: Put the code on GitHub
1. Create a **public** repo (public repos get unlimited free Actions minutes; your users' data lives in Supabase, never in the repo).
2. Push this folder:
   ```bash
   git init && git add . && git commit -m "JobPipe v0.1"
   git branch -M main
   git remote add origin https://github.com/<you>/jobpipe.git
   git push -u origin main
   ```
3. Repo → **Settings → Secrets and variables → Actions → New repository secret**. Add:

   | Secret | Required? |
   |---|---|
   | `TELEGRAM_BOT_TOKEN` | yes |
   | `DATABASE_URL` | yes |
   | `ADMIN_CHAT_ID` | optional, your chat id for run reports (get it from @userinfobot) |
   | `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | optional |

### Step 5: Turn it on and test
1. Go to the **Actions** tab and enable workflows if GitHub asks.
2. Open your bot in Telegram and send `/start`.
3. In Actions, run **Telegram bot replies** manually (Run workflow button). Your bot answers. Finish the signup by tapping the buttons; each tap gets processed on the next run, so hit Run workflow again between taps while testing (or do Step 7 for instant replies).
4. Run **Daily job alerts** manually. Within a few minutes you get your first digest.

From now on it runs by itself, morning and evening.

### Step 6: Check the company list
Run the **Check company boards** workflow. It tests every slug in `config/companies.yaml` and prints how many India jobs each has. To find new ones in bulk, add guesses to `config/candidates.txt` and run **Discover company boards**: it tries each on Greenhouse, Lever and Ashby. To add one by hand:

- `job-boards.greenhouse.io/<slug>` → add under `greenhouse:`
- `jobs.lever.co/<slug>` → under `lever:`
- `jobs.ashbyhq.com/<slug>` → under `ashby:`

Tip: this list is the most reliable source you have. 50 to 100 good companies here beats any scraper.

### Step 7 (optional): Instant bot replies with Vercel
By default the bot replies every ~10 minutes. For replies in about a second, free:
1. On [vercel.com](https://vercel.com), sign in with GitHub, click **Add New > Project** and import this repo. No build settings needed: it finds `app.py` on its own.
2. Before deploying, open **Environment Variables** and add `TELEGRAM_BOT_TOKEN`, `DATABASE_URL` (same values as your GitHub secrets) and `SUPABASE_POOLER_HOST` (your pooler host, the part after `@` in your `DATABASE_URL`, e.g. `aws-0-ap-south-1.pooler.supabase.com`). Also add `CRON_SECRET`, any long random string (a password generator works), so only Vercel's own timer can trigger digests. Click **Deploy**.
3. Copy your app URL (like `https://jobpipe-xyz.vercel.app`). In GitHub **Actions**, run **Switch bot reply mode** with mode `instant` and that URL.

That's it. The webhook password is derived from your bot token, so there's no extra secret. The 10-minute bot workflow notices webhook mode and steps aside on its own. To go back, run the same workflow with mode `polling`.

---

## Run it on your laptop

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-full.txt
cp .env.example .env                                   # add your bot token
python -m jobpipe bot              # bot runs live, Ctrl+C to stop
python -m jobpipe collect          # fetch jobs
python -m jobpipe notify --dry-run # print digests instead of sending
python -m pytest -q                # run the tests
```

Without `DATABASE_URL` it uses a local SQLite file, so you can play with zero setup.

## Bot commands
`/start` set up · `/jobs` best new matches right now · `/me` see settings · `/settings` change them · `/eligibility` batch, degree, CGPA · `/exclude intern, sales` hide titles · `/pause` · `/resume` · `/privacy` what's stored · `/stop` deletes all your data

---

## Free tier gotchas (read these)

- **GitHub's timers are best effort.** Under load GitHub delays or skips scheduled runs, sometimes for hours. That's why the digest is sent by Vercel's timer, and GitHub only collects (several times a day, so a skipped run costs nothing).
- **GitHub pauses scheduled workflows** in public repos after 60 days with no commits. The **Keep alive** workflow handles this: twice a month it makes a tiny commit if the repo has been quiet for 40+ days.
- **Supabase pauses** projects after a week of no activity. The daily run hits the DB, so this never triggers while it's running.
- **LinkedIn / Indeed / Naukri** don't offer free APIs and block scrapers aggressively. JobSpy failures are logged and skipped, never fatal. Keep `MAX_SEARCH_QUERIES` modest. Company boards and Adzuna are the reliable backbone.
- **Telegram** allows roughly 30 messages a second. One digest per user per day keeps you far below that even at thousands of users.

## Project layout

```
jobpipe/
  sources/ats.py         Greenhouse, Lever, Ashby (official public APIs)
  sources/adzuna.py      Adzuna India API
  sources/jobspy_source  Indeed, LinkedIn, Naukri via JobSpy
  freshness.py           fresh / reposted / stale detection from job history
  eligibility.py         batch / CGPA / degree rules read from postings
  normalize.py           HTML cleanup, city detection, experience extraction, dedupe ids
  roles.py               preset roles and title patterns
  match.py               matching + ranking
  bot.py                 Telegram signup flow and commands
  notify.py              daily digest
  db.py                  SQLite/Postgres storage
  digest.py              morning/evening digest, each sent exactly once
app.py                   Vercel app: instant replies + digest timers
config/companies.yaml    company boards to watch (64, checked Oct 2026)
config/candidates.txt    slugs to try with "Discover company boards"
.github/workflows/       daily run, bot polling, board checker, reply mode switch
```

## Owner tools

- `/stats` (only works from the `ADMIN_CHAT_ID` chat): users, listings scanned this week, jobs sent, 👍 and 👎 counts
- `/broadcast your message` (owner only): shows a preview, then sends it to every active user after you tap Send. Paused users are skipped, and a double tap never sends twice
- With `ADMIN_CHAT_ID` set on Vercel, you also get a one-line report after each morning and evening digest
- Every collection run is logged to the `runs` table, so the numbers are real, not estimates

## Privacy

The bot stores a user's Telegram chat id, first name, the preferences they pick (including graduation year, degree and CGPA range, only if they share them), and which jobs it sent them. Telegram never gives bots phone numbers, usernames or contacts. `/stop` deletes everything about a user immediately. Nothing is sold or shared. Secrets (bot token, database URL) live only in GitHub Secrets and never in this repo.

### Security
- Secrets live only in GitHub Secrets and Vercel environment variables. `.env` files are git ignored, and GitHub secret scanning with push protection blocks a commit that contains a token.
- The bot token is stripped from every error message, so it can't show up in the public Actions logs. User chat ids are masked in logs too.
- On Supabase, every table has row level security on and the public API roles are revoked, so the data is reachable only through the database password.
- Workflows run with read-only repo access (except Keep alive, which commits), and none run on pull requests, so a fork can never see your secrets.
- If a secret ever leaks: revoke the bot token in @BotFather (`/revoke`), reset the database password in Supabase, then update both in GitHub and Vercel.

## Disclaimer

This is a personal, non-commercial, educational project. It is not affiliated with or endorsed by LinkedIn, Indeed, Naukri, Glassdoor, Adzuna or any company whose jobs it lists.

- Company career boards (Greenhouse, Lever, Ashby) and Adzuna are read through their official public APIs.
- LinkedIn, Indeed and Naukri do not offer free public APIs. Their listings are fetched at low volume through the open-source [JobSpy](https://github.com/speedyapply/JobSpy) library, which may conflict with those sites' terms of service. If you run your own copy, review those terms, keep volume low, or turn this off with `JOBSPY_ENABLED=0`.
- Every alert links back to the original posting. JobPipe never hosts, edits or republishes full job descriptions, and never applies to jobs on anyone's behalf.
- Listings come from third parties and may be outdated or inaccurate. Always verify a job on the employer's own site before sharing personal details. No job will ever ask you to pay to apply.

Provided as is, without warranty. Use at your own risk.

## Roadmap ideas
- Email digests (Resend free tier) for people who don't use Telegram
- Embedding based matching using the 👍/👎 data
- A small landing page on GitHub Pages with a "Start on Telegram" button
- WhatsApp channel later, once there's a reason to pay for it

## License
MIT, see [LICENSE](LICENSE). Use it, fork it, build on it. Just keep the copyright notice.
