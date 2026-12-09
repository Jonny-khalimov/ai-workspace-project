## What and why

<!-- One or two sentences: what changes, and why. Link the issue if there is one. -->

## How it was tested

<!-- e.g. `uv run pytest`, `npm run e2e`, a manual check in the browser -->

## Checklist

- [ ] Offline tests pass (`cd api && uv run pytest`), and new backend code has a pytest test
- [ ] Integration / E2E tests pass if the change touches the database, API routes or UI flows
- [ ] `ruff`, `npm run typecheck` and `npm run lint` are clean
- [ ] No secrets or `.env` files; new settings are added to `.env.example` (and DEPLOY.md if needed for production)
- [ ] New SQL migration? It applies on a fresh `supabase db reset` and keeps RLS on every table
- [ ] User-visible text exists in both Korean and English (`web/lib/i18n`)
