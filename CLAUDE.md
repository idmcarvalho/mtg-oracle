# MTG Oracle

Decision-making tool for the MTG singles market (USD and BRL). Start with
`docs/technical.md`.

## Documentation is part of every change

Two documents, kept clear and concise:

- `docs/technical.md`: architecture, Mermaid diagrams, sources, data model,
  code layout, configuration, decisions.
- `docs/user-guide.md`: step-by-step tutorial for users. Describe only what
  works today; planned features go under "Coming soon".

Any change to the source code, schema, CLI, configuration or sources updates the
affected sections of both documents in the same change, including their
"Last updated" date and the status table. Record each change in the
technical doc's §13 Evolution changelog (Added, Changed, Fixed, Removed, with
details), and move roadmap items into the changelog when they ship. Example queries and outputs in the user
guide must be run against real data before they go in.

## Working rules

- Backend: Python in `backend/`. Tests: `cd backend && .venv/bin/pytest`.
- Schema changes go in a new numbered file in
  `backend/src/mtg_oracle/migrations/`. Never edit an applied migration.
- Check a source's terms and `robots.txt` before writing a collector. Never get
  around bot protection (MTGStocks, for example). Ask the source for permission.
