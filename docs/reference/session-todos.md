# Session to-dos

In these files `state/…` and `projects.json` are the ones in the Chief's home, never in the application folder.

- «Scan sessions» (`POST /api/pending/scan`, `POST /api/pending/add {project, session}`, `sessions.candidates`): lists the sessions of the last 14 days that have no card (the Chief's own workers and dismissed sessions are left out); «Add as to-do» creates the card from the session's own log, read by the server (nothing the page sends is stored). It only records; nothing is launched.
- «Session to-dos» cards on the dashboard: tasks left unfinished in each project's Claude Code sessions (`~/.claude/projects/<folder>/*.jsonl`), with the state they were left in. They only record; they do not launch workers. State in `state/pending.json` (logic in `scripts/pending.py`).
- «Resume» opens a new terminal window with `claude --resume <session>` in the project folder; «Create request» launches the spec worker at once (the click is the «yes») and removes the card; «Dismiss» hides it.
- Reading the sessions: `python scripts/sessions.py [--project X] [--limit N] [--since DAYS] [--json] [--all]` (read-only, strips secrets/private IPs). Record/view/dismiss cards: `python scripts/pending.py add|list|dismiss`. When the user asks to «update the to-dos»: I run `sessions.py`, compare with `pending.py list` and add only what is new.
- When reading sessions: summarise, never copy secrets, passwords or private IPs into the cards; what cannot be confirmed is marked «(to be confirmed)».
