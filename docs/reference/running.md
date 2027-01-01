# Running the Chief: data, commands, server, settings

In these files `state/…` and `projects.json` are the ones in the Chief's home, never in the application folder.

- This repository is the **application**: code only. Everything that belongs to the user lives in the Chief's **home** (`python scripts/chief.py home` prints it): `projects.json` (configuration), `state/` (features, to-dos, workers, the implementations' git worktrees), `schema.json` and `backups/`. Default home: `%APPDATA%\Chief` on Windows, `~/Library/Application Support/Chief` on macOS, `$XDG_DATA_HOME/chief` or `~/.local/share/chief` elsewhere; `CHIEF_HOME` (or `--home` on the server) overrides it.
- In this document `state/…` and `projects.json` always mean the files in the home, never in the application folder. Paths come from `scripts/home.py` only; nothing reads or writes data at import time.
- The data has a `schema_version`. At start-up `home.ensure()` backs the data up and runs the missing steps of `scripts/migrations.py`; it refuses to start on data newer than the code. To change a data format: add a migration step, bump `CURRENT`, test it with old data.
- Evolving the application while using it: run a second, throw-away instance (`python app/server.py --home <empty folder> --port 8790`) for the version being changed, and keep using the real one. Changes to the code only reach the real instance when it is restarted, except `app/index.html`, which is read on every request.
- `python scripts/chief.py doctor`: check the dependencies (Python, git, Claude Code with `--bg`, optional tools) and the configuration; exits non-zero if something required is missing. It also warns, one line per project, about installs with no `verify` of their own (only the default verification, or none; with the example to add).
- `python scripts/chief.py archify install <folder>`: install the audited copy of Archify, for the code analysis and the diagrams on a project's page (see «Project pages»).
- `python scripts/chief.py costs [--project P] [--json]`: the estimated AI cost per work session, project and model.
- `python scripts/chief.py session [end]`: show the open work session, or end it (its totals are frozen and a new one opens).
- `python scripts/chief.py projects`: list the projects and their link to the vault.
- `python scripts/chief.py status [project]`: the state of one or of all.
- `python scripts/chief.py dispatch <project> --task "..." [--model M] [--dry-run]`: launch a worker.
- `python scripts/chief.py requests [--all]`, `approve <request>`, `revise <request> --comment "..."`, `ask <request> "question"`, `cancel <request>`: the pipeline from the terminal. They call the running dashboard server (found through `state/server.json`, written at start with the port and the per-start token and removed at exit; `scripts/control.py`), so every gate applies exactly as it does to a click; without a server `requests` shows the last saved state and the others refuse. `<request>` is an id, the start of one, or a unique part of a title. An approval from the terminal is still the user's «yes»: I show the request and wait for it before running `approve`.
- `python scripts/chief.py workers`: launched workers and their state. View one: `claude attach <id>`; logs: `claude logs <id>`; stop: `claude stop <id>`.
- Demo: `python app/server.py --demo` starts the dashboard on sample data in a throw-away folder (port 8790) with a simulated Claude Code: nothing real is read or launched (`scripts/demo.py`). `node docs/capture_screenshots.mjs` regenerates the README images from it.
- Dashboard: `python app/server.py --background` → http://127.0.0.1:8780, with no window (`app/server.py` `_background`: it starts a detached child and returns; what it prints goes to `<home>/server.log`); without the flag it stays in the terminal. It is stopped or restarted from **⚙ Settings → Server** (`POST /api/server/stop|restart`, second click to confirm; a restart starts the new server first and it waits for the old pid to exit, `CHIEF_WAIT_PID` / `scripts/waitpid.py`; the demo refuses a restart because it deletes its folder on exit); running workers are separate sessions and carry on. Under systemd (`INVOCATION_ID` set) a restart only exits with code 75 and the unit starts the server again (no copy of its own, which would fight the unit for the port); the unit must have `KillMode=process`, otherwise systemd kills the workers' Claude Code daemon with the server (seen on 2026-12-11: a restart killed a running review and the curator). On Windows every command the server runs is started without a console window (`scripts/nowindow.py`, installed at the top of `app/server.py`), except where a caller chose its own flags (`Resume` opens a terminal on purpose). Tests: `test_server_control.py`. It shows only what needs action: **features** (spec → plan → implementation → review, with approval at each phase; see «Features on the dashboard»), session to-dos and workers, with a per-repo filter. It only warns about the automatic vault curation if it stopped because of failures. It has two tabs: **Today** (the above) and **Projects** (a list of projects and one page per project; see «Project pages»). It lists no vault notes except as a project's overview.
- The user's conversation: `status`, `what changed in <project>?`, `launch <project>: <task>`, `workers`, `end of day` (summary + what is still open).
- Writing `projects.json` (`chief.config_edit`; used by `settings._save`, `_store_domain`, `add_project`, `modelsettings.save` and `profiles`; a list is always computed from the file inside it, never from `chief.CFG`): read, merge and write under the file's lock, read with `home.read_strict`: a file that is there but is not a JSON object is refused with a message and never overwritten. Lock order: the requests (`Features.holding`) first, then the file; nothing may ask for the requests' lock while holding the file's (`queue_effect` runs inside both, the first already held).
- Settings («⚙ Settings» button, `scripts/settings.py`, `/api/settings` routes): vault (changing it needs a restart), project and ignored folders, each project's category (domain), clone hosts and git/GitHub status. Everything is saved to `projects.json`; the category is a Chief setting (`domains`): it outranks the vault hub's, which only serves as the initial value, and it never changes the vault (the vault is knowledge, the Chief has its own settings). Removing a project takes it off the list (extra or ignored) and never deletes the folder. Of GitHub only the `gh` account and git's credential manager are shown, through status commands; the Chief does not read keys, store tokens or ever log in for you. Cloning accepts https and `git@host:owner/repo` from the configured hosts (`clone_hosts`), without asking for credentials (private repos use the login git already has). «Or create a new empty repo» in «+ Add project» (`chief.create_project`, `POST /api/projects/new {name, domain}`; tests in `test_add_project.py`, `test_demo_server.py`) makes `<first projects folder>/<name>` on the machine where that Chief runs: `git init` on `main` and a one-line README, no commit, no remote, nothing on GitHub, no extraction worker (the inbox draft asks for the hub). The name is a plain folder name (letters, digits, `.`, `-`, `_`; no Windows reserved names); an existing folder of the same name (any case), an ignored or sensitive name is refused and a failed `git init` removes the folder.
- State files are written through `scripts/atomicio.py` (a temporary file per writer, a replace that retries on Windows); `workers.json` is also changed under a lock file, because the server and `chief.py dispatch` both write it.
- A request and its project (`Features.reconcile`, `chief.reconcile_workers`, server start-up and once a minute): a request keeps its project's folder (`path`); when the project's name changes (the curator creates its vault note, or the note is renamed) the request, its workers and their costs follow the folder. A project with open requests cannot be removed in Settings. `chief.lookup` raises `ProjectNotFound` (a `LookupError`); only the command line's `chief.find` exits.

## Remote Control: the Chief from the Claude app (Linux, systemd)

`claude remote-control`, run as a user service in the Chief folder, makes the Chief reachable from the Claude app (**Code** → this machine), on the first account. There is no Chief code behind it and the dashboard does not show it. `--settings` needs Claude Code 2.1.321 or later.

`~/.config/systemd/user/claude-remote-control.service` (replace `<Chief folder>` with the full path):

```ini
[Unit]
Description=Claude Remote Control (Chief)

[Service]
WorkingDirectory=<Chief folder>
ExecStart=%h/.local/bin/claude remote-control --spawn same-dir --capacity 4 --permission-mode default --settings %h/.config/claude-remote-control/settings.json
Environment=PATH=%h/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
# CLAUDE_CONFIG_DIR would choose another account; the rest is SERVICE_VARS of scripts/procs.py
UnsetEnvironment=CLAUDE_CONFIG_DIR INVOCATION_ID JOURNAL_STREAM SYSTEMD_EXEC_PID MANAGERPID NOTIFY_SOCKET MEMORY_PRESSURE_WATCH MEMORY_PRESSURE_WRITE
Restart=always
RestartSec=60
# a stop or a restart must not kill the workers launched from the phone
KillMode=process

[Install]
WantedBy=default.target
```

`~/.config/claude-remote-control/settings.json` (only for these conversations; kept outside the repository and the vault):

```json
{
  "permissions": {
    "ask": ["Bash(python *)", "Bash(python3 *)", "Bash(git add *)", "Bash(git commit *)", "Bash(git push *)"],
    "deny": ["Edit(~/.config/claude-remote-control/**)"]
  }
}
```

The `deny` rule stops only Claude's edit tools, and only in that folder. A command you approve can still write there or to the service file, which chooses the settings. Do not approve a command that writes to either file.

Set up, once and in this order, in a terminal of yours (a worker may not manage services):

1. In the Claude settings (Cowork or Account page), turn on «Require trusted devices». Sign the phone in to the first account and allow the app's notifications.
2. Create the settings file above.
3. Trial: `tmux new -s remote-control`, then in the Chief folder `env -u CLAUDE_CONFIG_DIR claude remote-control --spawn same-dir --capacity 4 --permission-mode default --settings ~/.config/claude-remote-control/settings.json`. Answer `y` to «Enable Remote Control?»: a service has no terminal to ask on.
4. On the phone: «status» is answered after one tap. An edit, `git add`, `git commit` and a `python3 scripts/chief.py` command each ask first and send a notification (refuse the edit, the add and the commit). An edit of the settings file above is refused. If one fails, stop here.
5. End the trial with Ctrl+C. Create the service file, then run `systemd-analyze --user verify ~/.config/systemd/user/claude-remote-control.service` (it must print nothing), `systemctl --user daemon-reload` and `systemctl --user enable --now claude-remote-control.service`. To start at boot without a login: `loginctl enable-linger`.

Check the processes once, with one conversation open and one worker launched from it. `systemd-cgls --user-unit claude-remote-control.service` lists them: note the command line of the conversation.

- Restart: `systemctl --user restart claude-remote-control.service`. «status» is answered again. Then do the permissions check.
- Permissions: ask for a `git add` in the conversation that came back and in a new one. Both must ask first (refuse them). If either runs without asking, turn the service off (`systemctl --user disable --now claude-remote-control.service`) and keep it off: the settings file is not being applied there.
- Crash: `systemctl --user kill --kill-whom=main --signal=KILL claude-remote-control.service`. After a little over 60 seconds the conversation is back with exactly one process, and the worker still runs. Repeat the permissions check.
- Off: `systemctl --user disable --now claude-remote-control.service`. The phone gets no answer, no conversation process is left, and the worker still runs (`python scripts/chief.py workers`).
- Reboot, with the service enabled again and no worker at work: «status» is answered. Repeat the permissions check.
- If a conversation process is left over, or there are two, keep the service disabled: it needs an `ExecStopPost=` that ends only that command line inside this unit. Never end everything in the unit: the workers' daemon (`claude daemon run`) may be in it.

Day to day:

- State: `systemctl --user status claude-remote-control.service`. Log: `journalctl --user -u claude-remote-control.service -n 50`.
- Off for good: `systemctl --user disable --now claude-remote-control.service`; `stop` alone lasts until the next boot. Remove: turn it off, delete both files, `systemctl --user daemon-reload`.
- After a change to the settings file, restart the service: until then no new conversation starts.
- Conversations come back after a stop of up to about 4 hours. Do not add `--continue` (it brings back only one) or `--no-create-session-in-dir` (it brings back none).
- If it keeps restarting, the login may have expired: run `claude` in a terminal and log in to the first account.
- A phone conversation that has been quiet for 10 minutes may appear under «Scan sessions». Do not press «Resume» on it while it is open on the phone.
- «Don't ask again» on the phone is saved for every session in the Chief folder; the commands under `ask` keep asking.
