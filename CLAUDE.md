# kickbase-bot

Read `docs/PROJECT.md` first: it holds the vision, the current status, what we know about the
Kickbase API, and the next steps. Update its Status and Next steps sections when you change something.

@docs/PROJECT.md

## Working rules

- Never read, print or commit `.env`, and never commit `data/` (credentials, token, league database).
  The repo is public, so keep league names, manager names and ids out of committed files too.
- The bot is read-only until phase 4. Don't add endpoints that bid, sell or change the lineup unless
  asked, and then only behind a confirmation step.
- Keep API traffic low (throttled client, cached token). Inspect the API through `raw_responses` in
  `data/kickbase.db` before making new requests.
- Schema changes need a migration in `db._migrate()`, because a real database already exists.
- Run `uv run pytest` before committing. Tests use canned responses, not the real API.
