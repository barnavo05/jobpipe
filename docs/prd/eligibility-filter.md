# Mini PRD: Fresher eligibility filter

Roadmap week 6 (Dec 2026). Status: built, waiting to ship.

## Problem

Indian campus and fresher postings often say who can apply: "2025 and 2026 batch only",
"minimum 7 CGPA", "B.Tech / MCA only". Today JobPipe sends these to everyone whose role,
experience and city match, so a 2024 graduate gets a "2026 batch only" job, opens it,
and finds out they can't apply. That wastes a tap and some trust.

## Who it's for

Freshers and people with 1 to 2 years of experience. More senior users never see the
new questions.

## What we build

1. **Read eligibility from the posting.** Batch / graduation years, a minimum CGPA or
   percentage, and the degrees named in the eligibility or qualification lines.
2. **Ask the user.** During signup, freshers and 1 to 2 year users get one extra tap:
   their graduation year (with Skip). `/eligibility` adds degree and CGPA, and changes
   all three later. `/me` shows them.
3. **Filter only when the posting clearly rules someone out.** If the posting names
   batches and the user's isn't one, or asks for a higher CGPA than the user has, or names
   degrees and the user's isn't one, the job is skipped. Anything unclear, or anything
   the user skipped, passes. A job that names the user's own batch ranks higher.
4. **Show it.** Each alert shows what the posting asks for, like
   `🎓 2025, 2026 batch · 7+ CGPA · B.Tech, MCA`, so everyone can judge for themselves.
5. **Feedback.** 👎 gets a new reason, "🎓 Can't apply (batch, CGPA, degree)", so we can
   see what the filter misses.

## Out of scope (v1)

Branch or stream rules ("CSE/IT only"), backlog rules, gap year rules, 10th and 12th marks
separately. Revisit if 👎 "can't apply" shows up often.

## How we measure it

- **Primary:** share of 👎 taps that say "Can't apply". Goal: under 10% of 👎 taps two
  weeks after launch.
- **Adoption:** share of fresher users who set a graduation year. Goal: 60%+ of new
  fresher signups.
- **Guardrail:** jobs sent per digest for freshers should not fall by more than 20%.
  The digest report logs how many jobs eligibility skipped (`ineligible`).

## Risks

- **Wrong reads hide real jobs.** Mitigation: only filter on explicit, nearby wording
  (a year next to "batch", "graduating", "pass out"); never on a bare year; degree only
  from eligibility or qualification lines, not "preferred" or "nice to have".
- **Longer signup.** One extra tap, only for freshers and 1 to 2 year users, with Skip.
