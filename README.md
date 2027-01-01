# Chief of Staff

**A chief of staff for your coding projects.** It sits next to [Claude Code](https://code.claude.com/docs) and turns "I want this done" into a supervised pipeline: a worker analyses the solution and an independent validator challenges it, you decide; a worker writes the spec, you decide; a worker plans it, an independent validator checks the plan; a worker implements it in its own git worktree, an independent reviewer re-runs the tests; and you merge. Nothing is ever pushed for you.

<p align="center"><img src="docs/img/dashboard.png" alt="The Chief's dashboard: requests at every stage of the pipeline, session to-dos and workers" width="900"></p>

- **A dashboard** (127.0.0.1 only) that shows just what needs a decision from you.
- **A supervised pipeline** for features, bug fixes, maintenance and read-only analyses, with your approval at every gate. Features and maintenance start with a **concept**: the solution analysed (approaches, trade-offs, what already exists, what could break) before anyone writes a spec.
- **Independent checks built in**: concepts and plans are validated and implementations are reviewed *and re-tested* by workers that never saw the author's context.
- **Pipelines of your own**: choose the type, drop the plan validation, set each phase's model, effort and review rounds, and pick the pipeline when you start a request.
- **A trail you can audit**: every decision of a request is written to a file that outlives the card, with a digest of what was approved.
- **Session to-dos**: what you left unfinished in your Claude Code sessions, ready to resume or turn into a request.
- **Work sessions with their time and AI cost**: start and end a session, see how long it was and what the workers cost, per model and per project (an estimate, labelled as one).
- **An optional knowledge vault** (Obsidian-style markdown) that workers write to and an automatic curator keeps tidy, with every change revertible.
- **Your data stays yours and separate** from the application, so you can update or experiment with the code while you keep using it.

Everything is Python's standard library: there is nothing to `pip install`.

---

## Quick start

```bash
git clone <repository-url> chief-of-staff && cd chief-of-staff
python scripts/chief.py doctor        # checks what is installed and tells you what is missing
python app/server.py --background     # starts without a window and returns; then open http://127.0.0.1:8780
```

`python app/server.py` without the flag keeps the server in the terminal (Ctrl+C stops it). Started with `--background` it has no window at all, and none of the commands it runs (`git`, `claude`) opens one either; stop or restart it with the buttons in **⚙ Settings → Server**. Workers that are running carry on when the server stops, and the next start picks them up. What it prints goes to `server.log` in your data folder.

(Use `python3` where `python` is not Python 3.) The first start creates your data folder. Open **⚙ Settings** and point the Chief at the folder where your projects live; every sub-folder becomes a project. You do not need a notes vault to start: it is [optional](#the-vault-optional).

**Just want to look around?** Start it on sample data. Nothing real is read or launched, and the sample folder is deleted when you stop it:

```bash
python app/server.py --demo           # http://127.0.0.1:8790
```

### Requirements

| Needed | For | Notes |
|---|---|---|
| **Python 3.10+** | everything | standard library only |
| **[Claude Code](https://code.claude.com/docs)** (`claude`) | the workers | must support background sessions (`claude --bg`); tested with 2.1.319. Sign in first. |
| **git** | worktrees, commits, cloning | |
| GitHub CLI (`gh`) | optional | cloning private repos, showing which account is logged in |
| Node.js 22+ | optional | only for the dashboard tests and for regenerating the screenshots |
| pytest | optional | only to run the tests |

`python scripts/chief.py doctor` checks all of this and prints an install link for anything missing. It was built and tested on **Windows 11**; macOS and Linux should work, with one known gap: the **Resume** button on a session to-do opens a new console window only on Windows.

### Which model does it use?

**Whatever your Claude Code is set up to use.** The Chief never calls a model API itself: every worker is a `claude --bg` session. So the model and the provider are decided where you configure Claude Code: its own login, [Amazon Bedrock](https://code.claude.com/docs/en/amazon-bedrock), [Google Vertex AI](https://code.claude.com/docs/en/google-vertex-ai), or any [LLM gateway](https://code.claude.com/docs/en/llm-gateway-connect) that speaks the format Claude Code expects, with the model picked as described in [model configuration](https://code.claude.com/docs/en/model-config).

In the dashboard, **Default** leaves the choice to Claude Code; the menu next to it lists the names in `models` in your `projects.json` (default `opus`, `sonnet`, `haiku`), and any name Claude Code accepts works there, for example `"models": ["my-gateway/some-model"]`.

The cost estimates know the published prices of the Claude models; for any other model give a price under `prices`.

One honest caveat: the pipeline relies on workers following long, structured prompts (verdict headings, a JSON file of questions, exact test counts) and it checks what they write. It has only been exercised with Claude models. A weaker model may produce reports the Chief cannot read; the pipeline then repeats the step a couple of times and hands the decision back to you rather than guessing.

---

## A tour of the dashboard

Three tabs sit at the top: **Today** (everything below, the things that need you), **Projects** (what each project looks like right now) and **Pipelines** (the steps each kind of request goes through, and your own).

**Requests** move through the pipeline; the page only shows what needs you. Features and maintenance start with a **concept**: a worker analyses the solution (two or three real approaches with their trade-offs, what already exists in the repository, what could break, the smallest useful version, numbered decisions) and an independent validator, working from a fresh context, challenges it. For each finding you choose **Fix** or **Accept**, and nothing moves on until you approve the concept; the spec (or the plan, for maintenance) then builds on its decisions and deals with any finding you accepted:

<p align="center"><img src="docs/img/request-concept.png" alt="A concept with its approaches and decisions, the independent validation and its findings, waiting for the user's approval" width="860"></p>

Then a worker writes a spec and leaves its open questions; the Chief turns them into a form with a recommended option for each:

<p align="center"><img src="docs/img/request-spec.png" alt="A spec waiting for decisions, with the open questions as a form" width="860"></p>

Before you see a **plan**, an independent validator (fresh context, read-only) checks it against the spec and the real repository. Its findings arrive with the plan, and for each one you choose **Fix** or **Accept**:

<p align="center"><img src="docs/img/request-plan.png" alt="A plan with the independent validator's findings" width="860"></p>

After the implementation, a **reviewer** who did not write it reads the diff and **re-runs the whole test suite itself**. The Chief compares the reviewer's numbers with the implementer's baseline and final results, and only commits (locally, in the request's own worktree) when they agree:

<p align="center"><img src="docs/img/request-review.png" alt="A review with the reviewer's own test run confirmed, and findings to decide on" width="860"></p>

Requests that are being worked on show who is working and how to attach to the session:

<p align="center"><img src="docs/img/request-working.png" alt="A request whose worker is writing" width="860"></p>

**Session to-dos** collect what you left unfinished in your Claude Code sessions. Resume it, turn it into a request, or dismiss it. **Workers** lists the sessions the Chief started: the ones still running, and, in its history, the ones that finished during the current work session:

<p align="center"><img src="docs/img/session-todos.png" alt="Session to-dos" width="860"></p>
<p align="center"><img src="docs/img/workers.png" alt="Workers" width="860"></p>

Every card shows its own estimated cost in a small pill next to its title. The pill in the header is your **work session**: how long you have been working (active time, not the time of day) and what the AI has cost so far. Click it for the breakdown by model and by project, the past sessions, and to **end the session**:

<p align="center"><img src="docs/img/costs.png" alt="The sessions and costs dialog: active time, estimated cost, by model and by project" width="440">&nbsp;&nbsp;<img src="docs/img/costs-past-sessions.png" alt="Past sessions with their frozen totals" width="440"></p>

You start a request from **+ New request**, choosing its kind (feature, bug fix, maintenance, analysis, **publish** or **production release**), the project and, if you want, the model. Tick **Run until the review** to skip the approval clicks that carry no risk: the Chief then approves the spec and the plan by itself when the worker left no questions and the validator did not block the plan. Accepting the implementation is always your click, and publish and release requests never run this way. **⚙ Settings** manages your project folders, each project's category, the vault and the hosts the Chief may clone from:

**Publish (commit, push, pull request).** A *publish* request has two phases. The first prepares the commit **locally** in the project's repo (only the files you named, on a new branch if needed) and writes a report with the branch, the remote, the commits, the proposed PR text and the exact commands it would run. Nothing is pushed. Only when you click **Approve and publish** does the second phase run those commands (`git push -u <remote> <branch>` and, if asked, `gh pr create`): never a force-push, never another branch or remote, never a login, never a merge.

**Production release.** A *release* request has three phases: a read-only worker writes the release plan (the exact commit, the regression tests, the promotion steps, the post-checks and the rollback); an **independent** worker, who did not write the plan, runs the regression tests locally on that commit and returns a **POSITIVE or NEGATIVE** verdict with evidence; and only after a POSITIVE verdict for the planned commit and your click does a worker carry out exactly the plan's steps. With a negative or unreadable verdict the promotion cannot be approved: you can run the tests again or cancel. The promotion worker never rolls back by itself.

**Workers can suggest requests.** A worker that finds follow-up work (for example a commit after an analysis) can suggest a request. The suggestion appears under **Suggested by workers** with the worker's name; nothing starts until you click **Review and create** and confirm the pre-filled dialog. Each worker can have at most 5 open suggestions, and anything that looks like a credential is removed from them.

<p align="center"><img src="docs/img/new-request.png" alt="The new request dialog" width="420">&nbsp;&nbsp;<img src="docs/img/settings.png" alt="Settings" width="460"></p>

**Pipelines.** The Pipelines tab lists the six built-in pipelines and your own. A pipeline of yours is the built-in phases of **one** request type, in order: you choose the type (feature, bug fix, maintenance or analysis), whether the concept and the independent plan validation are included, and each phase's model, effort and review rounds. Phases, prompts and files stay the built-in ones, so anything you save can run; the server refuses what cannot. A request started from one of your pipelines follows a snapshot of it, so editing or deleting the pipeline later does not change a request already running.

<p align="center"><img src="docs/img/pipelines.png" alt="The Pipelines tab: your own pipeline first, then the six built-in ones" width="860"></p>
<p align="center"><img src="docs/img/pipeline-editor.png" alt="The pipeline editor: a copy of the feature type without the plan validation, one card per phase with its model, effort and rounds" width="860"></p>

Your pipelines appear in **+ New request** under **Pipeline**; the request then has that pipeline's type and its card shows the pipeline's name and its own phases:

<p align="center"><img src="docs/img/new-request-pipeline.png" alt="The new request dialog with one of the user's own pipelines selected" width="420"></p>

**Folders Claude Code does not trust.** `claude --bg` refuses to start a worker in a folder (or with an added folder, such as the vault) you have not accepted. When that happens the dashboard shows an alert naming the folder, with **Trust this folder**; a second click confirms, and with **Notify me** on you also get a browser notification. Only a folder the Chief manages and that a launch really refused can be added, only on your click, and only that one flag is written in Claude Code's own settings (a backup is left next to it). Trusting the vault also starts the curation again.

<p align="center"><img src="docs/img/trust-alert.png" alt="Two alerts for folders Claude Code does not trust, each with a Trust this folder button" width="860"></p>

**Vault health** (only with a vault). A card that keeps your project notes matching your projects and not contradicting each other. It checks the notes' structure and secrets without any worker, and compares a project's notes with the real facts of its folder (remote, branch, recent commits, README commands) and with each other, with one read-only worker that only ever sees copies of the notes. Every finding quotes the note and shows its evidence. **Apply** makes the exact correction (a commit before, the change, a line in `wiki/log.md` and a commit after, so `git revert` undoes it); **Ask the curation to fix it** leaves a draft in the vault inbox when the right text cannot be calculated; **Open the note** opens it in Obsidian; **Ignore** hides the finding until the note or the evidence changes. The same card has **Update the map**. A **Curate now** button appears in the header when drafts are waiting.

<p align="center"><img src="docs/img/vault-health.png" alt="The Vault health card: findings with their quote and evidence, Apply, Ask the curation to fix it, Open the note and Ignore" width="860"></p>

**Review warnings.** A card under review warns when the change is larger than `review_limits` (800 lines or 25 files by default) or touches a path matching `protected_paths`. It only informs: the review and your decision are unchanged, and no file names leave the server.

**Projects** lists every project with its category, branch and uncommitted changes, open requests, fixes waiting, and estimated cost. Sort by **Needs attention** (the default) or **Name**, and tick the projects you want to see in the project filter (the same one as on **Today**). Click one to open its page: a header with a one-sentence description, the branch, changes and last commit, then **Needs attention** (review findings and blocked to-dos, each review finding with a **Create fix request** button that opens the new-request dialog as a bug fix with the finding filled in), its **requests**, an **overview and architecture** (from the vault note or the README), its **documents** (README, `CLAUDE.md`, `ARCHITECTURE.md`, `docs/specs|plans|analyses`, opened in a dialog), its **tools** (commands and the names of the Claude Code skills, agents and MCP servers it configures), **costs**, and its **workers and to-dos**. Each block says where its data came from and disappears when it has nothing to show. Project names elsewhere in the dashboard link to the page.

<p align="center"><img src="docs/img/projects.png" alt="The Projects tab: every project with its branch, changes, open requests and cost" width="860"></p>
<p align="center"><img src="docs/img/project-page.png" alt="One project's page: what needs attention, its requests, overview, tools and costs" width="860"></p>

**Alerts.** When a worker has been stuck on a permission prompt or a question for three minutes, or a request's worker stopped without its result, a banner at the top says which one and what it is waiting for. The same line is printed once in the server's terminal, so you see it with the dashboard closed.

(Every image here comes from `--demo`; see [Regenerating the screenshots](#regenerating-the-screenshots).)

---

## Architecture

<p align="center"><img src="docs/img/architecture.svg" alt="Architecture: you, the Chief application, Claude Code workers, and your data, projects and vault" width="900"></p>

The Chief is a small local web server plus a set of scripts. It does not run models; it **launches, supervises and checks Claude Code sessions**.

| Part | Files | What it does |
|---|---|---|
| Dashboard server | `app/server.py`, `app/index.html` | The page and its JSON API (the project pages use `GET /api/projects`, `GET /api/project?name=` and `GET /api/project/doc?name=&path=`, all token-protected). Reads are GET; every write needs the per-start token, the dashboard's own `Origin` and a small JSON body. A 10-second ticker moves requests forward even with the page closed. |
| Request pipeline | `scripts/features.py`, `prompts*.py` | The state machine: phases, approvals, automatic review and fix rounds, the test gate, archiving of approved specs and plans. The prompts for each phase and kind live in `prompts.py` (English) and `prompts_pt.py` (Portuguese). |
| CLI and helpers | `scripts/chief.py`, `settings.py`, `sessions.py`, `pending.py` | Project registry, `status`, `dispatch`, `doctor`; reading your Claude Code sessions; the to-do cards; the Settings actions. |
| Project pages | `scripts/projectview.py`, `projectpage.py` | What the Projects tab shows: the sandboxed, redacted reading of a project's documents and tools, its fixes, and the list and detail data. |
| Code analysis | `scripts/archify.py`, `documents.py`, `codelangs.py`, `analysisrun.py` | *Diagrams and analysis* on a project's page: a page about the code (Python, TypeScript/JavaScript, Java, Kotlin), made on request by the pinned copy of Archify, without AI, from the last commit. Kept in the Chief's data folder, never in your repo. |
| Diagrams | `scripts/document_flow.py`, `diagramrun.py`, `diagramcheck.py`, `diagramcmd.py` | Architecture and sequence diagrams of a project, in the same block: a Claude Code worker draws them from the last commit, every cited line is checked, and the server repeats the check in Chrome before it keeps one. They spend from your Claude plan (about $0.60 each in a small project). |
| Curation and onboarding | `scripts/curation.py`, `onboarding.py` | Promotes the drafts workers leave in the vault inbox; studies a newly added project and writes its first note. |
| Work sessions and costs | `scripts/worksession.py`, `usage.py`, `report.py` | Sessions (start, end, active time), what each worker cost (read from Claude Code's logs), and the report. |
| Data folder | `scripts/home.py`, `migrations.py` | Where your data lives, the schema version, backups and migrations. |
| Demo | `scripts/demo.py` | Sample data and a simulated Claude Code for `--demo`. |

**What a worker is.** Each phase of each request is one `claude --bg` session started in the project's folder with a prompt the Chief wrote. The Chief polls `claude agents --json` to see whether it is still working, reads the artifact it wrote (`spec.md`, `plan.md`, `report.md`, `review.md`, `questions.json`), and stops the session when it is no longer needed. Workers run with `--permission-mode auto`, and their instructions forbid pushing, deleting what they did not create, and touching secrets. A worker on a model profile (a model that is not Claude) runs with `acceptEdits` instead, because the auto mode cannot check its commands: ordinary commands run, risky ones (other machines, services, containers, lost git work, files outside its folders, the Chief itself) wait for your answer on the dashboard, and `git push` is refused.

---

## How a request works

<p align="center"><img src="docs/img/pipeline.svg" alt="Spec, plan, plan validation, implementation, review, commit and merge, with your approval at each gate" width="900"></p>

0. **Concept** (features and maintenance). Before any spec or plan, a worker analyses the **solution**: two or three real approaches with their trade-offs, what already exists in the repository, what could break, the smallest useful version, and numbered decisions. An independent validator (fresh context, read-only) challenges it through four lenses (reuse and simplicity, alternatives and the hidden trade-off, what breaks, fit with the request) and **you approve the concept** before the spec (or the plan, for maintenance) is written; it builds on the decisions and does not reopen them. Adapted from the brainstorm step of Google's [Elephant-Goldfish Model](https://github.com/google/elephant-goldfish-model) (Apache 2.0).
1. **Spec.** A worker reads the code and your request and writes the spec, with its doubts as questions that have options and a recommendation. You answer them in the page and approve, or ask for changes (the same phase runs again with your comment).
2. **Plan.** A worker writes the plan, tests first. **Before you see it**, an independent validator checks coverage of the spec, that the files and commands it names exist, the order of the steps, scope and the tests section. If it finds a critical or high problem, the findings go back to the planner automatically, once; minor findings do not send the plan back, they arrive with it for you to fix or accept.
3. **Implementation**, in its own `git worktree` (branch `feat/<id>`, kept in your data folder, never in your checkout). The worker runs the project's **whole** test suite *before* touching anything (the baseline), writes tests first, runs it again at the end, and leaves the work **uncommitted**.
4. **Review.** A fresh worker reads the uncommitted diff, runs the tests and the linter, and checks each acceptance criterion. If it **blocks**, the findings go back to the implementer (up to 3 rounds). The Chief refuses to commit unless the reviewer's own test numbers match the implementer's. Only then is the work committed, locally. You accept it, then **Integrate** brings it into your branch (below), after you confirm.

Workers write for a small card: every artifact is bullets only, 80 lines at most, with the sections the Chief reads kept as they are. Long material (command output, step-by-step detail for the next worker) goes to a `<artifact>-details.md` file next to it, which the card does not show.

Every report must say what was actually executed and verified (`EXECUTED AND VERIFIED`, `PARTIALLY EXECUTED` or `NOT EXECUTED`); a report that ran nothing cannot be approved.

| Kind | Phases | Notes |
|---|---|---|
| **Feature** | concept → spec → plan → implementation → review | |
| **Bug fix** | diagnosis → plan → fix → review | The plan's first step is a test that reproduces the bug and fails; the reviewer checks it. |
| **Maintenance** | concept → plan → execution → review | Behaviour must not change: the suite stays equal to the baseline. No spec. |
| **Analysis** | read-only report → independent verification | No worktree, no commit. The approved report is archived in the project's `docs/analyses/` and in the vault. |

Approved concepts, specs and plans are also copied into the project (`docs/concepts/`, `docs/specs/`, `docs/plans/`), uncommitted and never overwriting anything.

**An audit trail.** Every event of a request (approvals, automatic rounds, the commit, a cancellation) is appended to `decisions.md` in its folder, and at the moments that matter the line carries a short digest of the artifacts that existed then, so «which version did I approve?» can be answered later.

**After you accept.** The card has an **Integrate…** button. The first click only reads and shows the plan: the commits, the branch they go into, the remote (without credentials), the exact commands and any problem. **Confirm and integrate** authorises exactly that plan, and the Chief itself runs `merge --no-ff`, then `push` if the project has a remote, then removes the worktree and the branch. If the project changed since the plan was shown, nothing runs. **If the target has moved on since the request started**, and the project has a test command (`tests` in `projects.json`), the first click tests the junction instead: the server merges both in a throw-away worktree and runs the whole suite there, through the test slots; the card shows the numbers and the failing tests, and the plan comes after a green result. If the tests failed, did not run or you cancelled them, nothing is integrated unless you choose **Integrate anyway…** and confirm its plan (the history records it). Without a test command the plan says that the junction was not tested. It refuses a checkout with uncommitted changes, a detached HEAD, a merge in progress and files that look like secrets. A conflict is aborted and the project is left as it was; a rejected push keeps the local merge and the next plan offers the push alone. It never forces. Git itself refuses to remove uncommitted work or an unmerged branch; throwing work away is a separate, explicit action on cancelled requests. **Create follow-up request** starts the next part with a link to the one it follows.

**Plans have a size.** The planner counts its steps; above 12 it plans the first self-contained part and lists the rest as follow-up requests, and the validator says so when it does not. Large builds rarely pass a review in one go.

**Pipelines are data.** The dashboard's Pipelines tab shows the sequence of steps each kind of request goes through, and lets you create your own pipeline (a copy of one of the four standard types: choose its phases' model, effort and rounds, or drop the independent plan validation), edit it and delete it. A pipeline of yours can be chosen for a new request under «Pipeline».

**A plan can split.** When a plan's work divides into independent parts (2 to 10, each owning its own files), the planner declares them in a «Split» section; the server checks the block, and only your «Approve» turns each part into its own request, run in parallel in its own worktree; a part that needs an earlier part waits for it and then builds on its code. When every part is committed and reviewed, one integration request merges their branches in a throw-away worktree and runs the whole suite there. Merging into your project stays yours.

**From the terminal.** While the dashboard server runs, `python scripts/chief.py requests` lists what is waiting, and `approve`, `revise`, `ask` and `cancel` act on a request through the same API as the page, so the same gates apply.

Every card, of any kind and in any phase, has an **Ask the worker** box. A question launches a read-only worker that reads the request's documents and the work and answers right under the card, with evidence. It never changes the request or moves it to the next phase: approving, asking for changes and cancelling stay on the card's own buttons. Its cost counts towards the request.

---

## Work sessions and costs

A **work session** is the span of time you spend working with the Chief. The dashboard opens one when it starts; you close it with **End session** (it also closes by itself after a break of 12 hours or more, so an overnight gap does not become "one long session"). It gives the history a boundary:

- **Done** and the **workers' history** show only what happened in the current session. Open requests carry over; finished ones move to *Past sessions*, one click away.
- The session records its **active time**: how long the dashboard server was running while the session was open, never the hours it was off. The dashboard shows how long ago things happened, not clock times.
- It records the **AI cost** of the workers launched in it, with the model shown next to every figure, and keeps it **per project** as well.

**The cost of a card is separate from the cost of a session.** A request runs many workers: the spec, the plan, its validation, the implementation, the review and every fix round. Each worker is tagged with its request and phase when it is launched, so the card shows **what the whole request has cost** (hover it for the share of each phase and how many workers each took), and that total keeps adding up even when the request stretches over several work sessions. Ending a session never changes what a card has cost, and a card stays open from one session to the next until it is finished or cancelled: that is the only thing that moves it to *Done*, and it then shows there only in the session that closed it. Each session's detail lists the **cards it worked on** (finished or not) with what each cost *in that session* and *in all so far*, so a day spent on analysis and specs is accounted for even if no card was closed that day. The dialog also has a **By request** table. Work that belongs to no request (adding a project, the vault curation, a worker you launched by hand) counts toward the session and the project, but not toward any card. Workers from older versions are attributed to their request from the id in their task text.

**How the cost is measured.** Claude Code writes every session's conversation, with the model and the token counts of each message, to `~/.claude/projects/`. It records no dollar amount for background sessions (neither `claude agents` nor the logs carry one), so the Chief does what Claude Code's own `/usage` does: tokens × **list price**, per model, counting input, output, 5-minute and 1-hour cache writes and cache reads, plus the higher Haiku 5.5 price for long prompts, fast mode and US-only inference. The figures are saved per worker (so they survive Claude Code deleting old logs) and frozen into the session's record when it ends.

It is an **estimate**, not a bill:

- It uses Anthropic's published prices (the date is shown in the dashboard). A subscription, discounts, batch or contracted rates are not reflected.
- It counts the workers the Chief launches, not your own Claude Code conversations.
- A model without a price (a gateway or local model) is counted in tokens and marked **no price**, never as free. Give it one in `projects.json`:

```json
"prices": {
  "my-gateway/some-model": {"input": 1.0, "output": 4.0, "cache_write_5m": 1.25, "cache_write_1h": 2.0, "cache_read": 0.1}
}
```

(USD per million tokens. The key is the exact model name Claude Code logs, or a family such as `sonnet-5-5`.)

From the command line: `python scripts/chief.py costs [--project NAME] [--json]` (per session, project, model and request) and `python scripts/chief.py session [end]`.

---

## Plan usage and usage limits

If you use a Claude subscription (Pro, Max, Ultra), it has a **5-hour** and a **7-day** allowance, shared by everything you do with Claude. The dashboard header shows both as percentages next to the session pill (green below 70 %, amber from 70 %, red from 90 %); the «Sessions and costs» dialog adds when each resets and what the Chief's own workers are estimated to have cost over the same spans.

- **Where the numbers come from.** Claude Code hands them (`rate_limits`) only to a *status line* command, and nowhere else a script may read. So you opt in once, with the **Connect to Claude Code** button in ⚙ Settings → *Plan usage and limits* (it keeps any status line you already have and leaves a backup of `settings.json`), or by hand: `python scripts/chief.py plan` prints the snippet for `~/.claude/settings.json` (the Chief never edits that file, never reads your credentials and never calls Anthropic for this). If you already have a status line, add `--then "<your command>"` and it still runs first. The numbers refresh while an interactive Claude Code session is open; the dashboard says how old they are. Without a subscription, or before the first response, nothing is shown.
- **What happens to a worker that hits a limit.** Claude Code writes a notice in its session log. The Chief reads it, shows a banner («worker paused by a usage limit, continues in …») and a note on the card. If Claude Code continues by itself, nothing else happens. Otherwise, once the limit has reset (plus a short grace period) the Chief restarts the interrupted phase, at most 3 times per request, and logs it in the card's history. Turn that off with the switch in ⚙ Settings → *Plan usage and limits* (`resume_after_limit` in `projects.json`). A request waiting for your decision is never touched. A publication or a promotion to production is never restarted, because part of it may already have run: it fails as soon as the limit is seen, its session is left open, and the card says when the limit resets and to check what already ran before «Try again».
- **What happens to a worker stopped by an API error.** When the connection is lost or the server is overloaded, the phase restarts by itself 1, 5 and 15 minutes after the error (at most 3 times); the card says which try it is and why. After that, or when a retry does not help (credentials, billing, an invalid request), the request fails and shows the reason. The same goes for the independent checks and «Ask the worker». A publication or a promotion is never repeated by itself: check what already ran before «Try again».
- **Two Claude accounts (optional).** With two subscriptions of your own, the Chief works on the first and goes on in the other when it reaches its limit; new workers return to the first after its reset. An account is a Claude Code configuration folder: add `"accounts": [{"name": "Account 1"}, {"name": "Account 2", "config_dir": "~/.claude-2"}]` to `projects.json`, run `python scripts/chief.py accounts link "Account 2"` (it shares your settings, `CLAUDE.md`, rules, skills, plugins and session logs by links; never the login), log in to it once yourself (`CLAUDE_CONFIG_DIR=~/.claude-2 claude`) and restart the dashboard. The header then shows the limits of both, asked to Claude Code every 5 minutes (`/usage`, which uses no tokens). The Chief never reads or copies a login. Whether your plan's terms allow this is for you to check. If the numbers come from another machine, give its status line the account's name: `chief.py statusline --account "Account 2"`.
- **Keeping part of an account for yourself (optional).** Set a percentage for an account in ⚙ Settings → *Plan usage and limits* (95, for example; `max_week_percent` in `projects.json`) and the Chief's workers leave it at 95 % of its week: new ones start on the other account and the running ones move there; if that one is at its limit they wait. The numbers are read every 5 minutes, so choose a little less than what you must have left.
- The percentages cover all your Claude use; the dollar amounts only the workers the Chief launched.

## Your data is separate from the application

This repository is the application: code only. Everything that is yours lives in the Chief's **home**, outside the repository:

| | |
|---|---|
| Windows | `%APPDATA%\Chief` |
| macOS | `~/Library/Application Support/Chief` |
| Linux | `$XDG_DATA_HOME/chief` or `~/.local/share/chief` |
| anywhere | set `CHIEF_HOME`, or start the server with `--home <folder>` |

`python scripts/chief.py home` shows where everything is. The home holds `projects.json` (your settings), `state/` (requests, to-dos, workers, work sessions, costs, artifacts and the implementations' git worktrees), `schema.json` and `backups/`.

That separation is what lets you **evolve the application while you use it**:

- Update, switch branches in, or re-clone the application without touching your data.
- Try a change on a throw-away copy while the real instance keeps running: `python app/server.py --home /tmp/chief-dev --port 8791`.
- Your data carries a schema version. When a newer version needs a different format it **backs your data up** to `backups/` and **migrates it at start-up** (`scripts/migrations.py`). If the data is newer than the code understands, it refuses to start instead of damaging it.
- Data left inside the repository by an older version is imported on first start (git worktrees included) and the old files are renamed `*.migrated`.

---

## The vault (optional)

**You do not need one.** Leave `vault` empty (the default) and the Chief works the same, minus the notes: workers get no note instructions and no extra folder, nothing is written anywhere but the request's own artifacts and your project's `docs/`, there is no curation, and adding a project does not start the first-note extraction. Turn it on or off whenever you like in **⚙ Settings** (an empty path turns it off; restart to apply).

If you keep notes in an Obsidian-style folder, point `vault` at it. Workers leave a note in its `inbox/` when they finish; when the inbox has been quiet for 10 minutes the curator makes a **checkpoint commit**, promotes the drafts into `wiki/` and your project notes, and makes a **second commit** with only what it changed, so `git revert` undoes it. It never deletes a draft it is unsure about (it moves it to a review folder), omits secrets, and marks what it could not confirm. Outside that curation, the Chief never edits an existing note. If a usage limit interrupts the curation it is paused, not failed: the dashboard says when it continues, and it does not count towards the failures that stop the automation.

The curator starts **inside the vault**, with background worktree isolation turned off for its own session only (Claude Code otherwise makes a background session in a git repository work in a worktree copy, which would leave its edits where the Chief never commits them). Nothing in your vault is changed to do that.

If Claude Code does not trust the vault folder, the curation cannot start: it shows as **blocked**, not as a failure, retries by itself and starts as soon as you trust the folder (see above). `python scripts/chief.py doctor` warns about it too.

### Keeping the vault right

Two small automations run on top of the curation; both write the vault only through a checkpoint commit and a result commit (so each change can be reverted), and both wait while the curation is running.

- **The sanitizer** (the *Vault health* card above). A note is checked again only when its text, the project's HEAD or the project's facts changed. It runs after a request closes, weekly and on demand, 20 notes per run (more soon while some are waiting), and 3 failures in a row stop it until you press the button. The worker never gets the vault: only copies of the notes and a small facts file, in a throw-away folder.
- **The map.** `Mapa automático.canvas` is generated from the `[[links]]` between your hubs (projects and areas): areas on top, projects by category below, up to four key notes under each, and one relation per linked pair. A relation's label is written by a read-only worker from the sentence that links the two notes («hosts», «replaced by»…); the Chief checks the label and the quote it rests on, and with no valid label the relation says how many notes cite it. Your own hand-drawn `Mapa.canvas` is never touched. The picture below is drawn by the same code from a sample vault (`python docs/render_vault_map.py`).

<p align="center"><img src="docs/img/vault-map.svg" alt="The generated vault map: areas and projects grouped by category, with labelled relations such as hosts and replaced by" width="760"></p>

The folder and key names follow `vault_language` (`en` by default, or `pt`):

| | `en` | `pt` |
|---|---|---|
| project hubs | `Projects/`, `Areas/` | `Projetos/`, `Areas/` |
| category key | `domain:` | `dominio:` |
| inbox rules file | `README.md` | `LEIA-ME.md` |

---

## Configuration

`projects.json` in your data folder; the vault, the project folders, the categories, `clone_hosts`, `resume_after_limit`, `phase_models`, `phase_efforts` and `anthropic_fallback` can also be edited in **⚙ Settings**; the other keys only by hand. While the file cannot be read (e.g. a stray comma), Settings refuses to save and leaves it as it is.

| Key | Meaning |
|---|---|
| `vault` | Path of your knowledge vault. **Empty = no vault**, which is fine. Changing it needs a restart. |
| `vault_language` | `en` (default) or `pt`: the vault's conventions and the language of the notes workers write there. |
| `roots` | Folders whose sub-folders are all projects. New clones go into the first one. |
| `extras` | Individual project folders outside the roots. |
| `ignore` | Sub-folder names of the roots to skip. |
| `domains` | Per-project category (colours and filters in the dashboard). |
| `hide_domains` | Categories to hide from the dashboard and from workers. |
| `models` | Names offered in the model menu. Any name Claude Code accepts. |
| `phase_models`, `phase_efforts` | Optional model and effort per phase (`concept`, `concept-validation`, `spec`, `plan`, `plan-validation`, `build`, `review`, `qa`, and `sanitize`, the vault check, which takes no model profile), edited in **⚙ Settings → Models** (the `"<kind>:<phase>"` exceptions under «Advanced») and in effect from the next launch of each phase, without a restart, e.g. `{"plan": "opus", "review": "sonnet"}` and `{"qa": "low"}`. A phase listed here outranks the request's model; `""` follows it. Questions to the worker use Sonnet unless set. A key `"<kind>:<phase>"` (e.g. `"feature:build"`) wins over the plain phase, so a model can run only the implementations. These are defaults: a pipeline step's own model wins over them, and «Models per phase» in «+ New request» changes any phase for that request. The «By phase» table in the costs dialog shows what each phase costs. |
| `model_profiles` | Models reached through another endpoint (a gateway such as LiteLLM, a local model): `{"qwen": {"settings": "/home/me/.claude-home/qwen.settings.json", "local": true, "max_running": 1}}`. The name appears in the model menu and may be used in `phase_models`; its worker starts with `claude --settings <file>` instead of `--model` (the file holds the endpoint, its key and the model, and the Chief never reads it). `max_running`: at most that many of its workers at once, the next phase waits («Waiting for qwen») and starts by itself. `local`: costs nothing; its tokens are still counted, under the profile's name. Profiles can be added, edited and removed in **⚙ Settings → Model profiles**: one made there also has `api` (the address, the model, the context window and, if the server asks for a key, the command that prints it) and its settings file is written by the Chief in `profiles/` of the data folder and rewritten at every start. The Chief never sees the key. What its workers may run is in «What a worker is», above. |
| `removed_profiles` | Names of the profiles removed in Settings. A launch that still names one is refused instead of going to Anthropic; creating the profile again takes the name out. |
| `anthropic_fallback` | `false`: a phase routed to a model profile never falls back to Anthropic; when no profile of its `fallback` chain answers it waits, and starts by itself when one is back. Default `true`. In **⚙ Settings → Models**; when a change there would move phases that are waiting, Settings says how many and where to, and asks for a second click. |
| `review_limits` | Size above which a card under review warns: `{"max_diff_lines": 800, "max_diff_files": 25}` (0 turns a limit off). |
| `protected_paths` | Globs of paths that are sensitive (`["**/migrations/**", "*.ddl"]`): a card whose change touches one warns. Empty by default. |
| `phase_tools` | Permission rules handed to the worker of a phase that must run git commands a background worker cannot ask about, keyed `<kind>:<stage>`: `{"ship:review": {"allow": ["Bash(git push -u:*)"], "deny": ["Bash(git push*--force*)"]}}`. By default only the *Publish* request has rules (commit in its first phase; push and `gh pr create` in its second, after you approve, with force, delete and merge denied). An empty entry switches a default off. Your Claude Code settings are never changed. |
| `tests` | The command that runs a project's whole test suite, used to test the junction before **Integrate** (see [After you accept](#how-a-request-works)): `{"MyApp": {"command": ["bash", "-c", "PATH=$HOME/venvs/myapp/bin:$PATH make test"], "timeout": 3600}}`. `command` is a string or a list, run without a shell at the root of a clean worktree (no untracked files such as `node_modules`); `timeout` is 10 to 7200 seconds. Only edited by hand: the dashboard never writes it. |
| `prices` | Your own prices per model, in USD per million tokens, for the cost estimates. Overrides the built-in list (see [Work sessions and costs](#work-sessions-and-costs)). |
| `sanitizer` | The vault sanitizer: `{"enabled": true, "weekly": true, "max_notes": 20, "ignore": ["Projects/Old/**"]}`. All optional. `phase_models.sanitize` picks the model of its workers (and of the map's). |
| `vault_map` | The generated vault map: `{"enabled": true, "labels": true}`. `labels: false` writes the map with counts only, with no worker. |
| `resume_after_limit` | `true` (default): restart a phase a usage limit interrupted, once the limit has reset. See [Plan usage and usage limits](#plan-usage-and-usage-limits). |
| `accounts` | None by default: the account Claude Code is logged in to. A list of `{"name", "config_dir"}`, in order of preference (one, and only one, without `config_dir`: the normal folder). See [Plan usage and usage limits](#plan-usage-and-usage-limits). |
| `clone_hosts` | Hosts "clone a repo" may use (default GitHub, GitLab, Bitbucket, Codeberg). |
| `sensitive_paths` | Name fragments of folders that must never be added as projects. `.ssh`, `.aws`, `.gnupg` and `.kube` are always refused. |
| `dashboard_port` | Port of the dashboard (default 8780). |

## Safety

- The dashboard listens on `127.0.0.1` only. Every call carries the per-start token in a header; writes also need the dashboard's own `Origin` and a small JSON body.
- The Chief never pushes or merges on its own and never changes a remote. Commits happen only in a request's own worktree, after an independent review passed. Merging and pushing a finished request happen only when you click **Confirm and integrate** on the plan shown, and are never forced.
- With a `tests` command, clicking **Integrate…** makes the server itself run that command on the code of the request's branch, with your user's permissions and without the service's own environment variables. The command comes only from `projects.json`; no request to the dashboard can set it. Containers or services the suite starts outside its own process group may outlive a cancelled test.
- "Do not push" is a rule, not only a sentence in the prompt: every worker is launched with deny rules for `git push`, forced or deleting pushes, remote changes, `gh pr merge` and `gh auth`. Only the publication phase of a publish request, after your click, is allowed its one `git push -u`. Configuration cannot remove these rules.
- The pipeline's commit refuses files that look like secrets (`.env*`, private keys, `credentials.json`, `secrets.json`): nothing is committed and the card names the files.
- Workers are told not to delete what they did not create, not to touch secrets (`.env*`, keys, tokens) and not to run irreversible or production actions; those are written as steps for you instead.
- The Chief never reads or stores credentials and never logs in to GitHub for you; cloning uses the login your git already has.
- The one place it writes in Claude Code's own settings is when you click **Trust this folder** (and **Connect** for the plan meters): it sets that single flag, leaves a backup next to the file and reads nothing else from it.
- The project pages read only files inside the project's folder, and only the documents the Chief lists (README, `CLAUDE.md`, `ARCHITECTURE.md`, `docs/specs|plans|analyses`). `.env*`, keys, tokens, secrets files, `settings.local.json` and `CLAUDE.local.md` are never read, and links that leave the project folder are refused. Text is redacted (secrets, private IP addresses, e-mails) before it leaves the server; the Tools block shows names only, never values. Vault `[[wikilinks]]` render as plain text, or as a link when they name a project.
- A code analysis is made on a throw-away copy of the last commit, without the files named like secrets and without symbolic links. Only the audited copy of Archify runs (`python scripts/chief.py archify install <folder>` refuses any other; nothing is downloaded). The page it makes contains excerpts of your code, so do not share it outside your team; it opens in a sandboxed frame with no access to the dashboard, never the token, and no web requests. Two exceptions: browsers cannot be told to block WebRTC or `<link rel="preconnect">` there, so a malicious script inside a generated page could still send what the page shows to someone else.
- A diagram is drawn by a worker that starts in its request's own folder, with a copy of the last commit made the same way, and that may run only three commands of the Chief, none of which takes a path. It needs a remote `origin` (its address is never shown by the dashboard, but Archify writes it in the diagram, without any password, for its links to the source). The check confirms the lines a diagram cites, not that its arrows are right.
- The vault sanitizer and the map never give a worker the vault: it sees copies and facts (redacted: no secrets, private IPs or e-mails), writes one file the server validates whole, and only your click on **Apply** changes a note; the generated map is the only file the Chief creates there by itself.
- Session to-dos are read from your Claude Code sessions with secrets, e-mails and private IP addresses stripped.
- Costs are computed locally from your own session logs; nothing about them is sent anywhere.

## Languages

English is the source language of the code, the prompts and the dashboard; Portuguese is an optional translation (the **PT / EN** switch). A request remembers the language it was created in, and its workers write their artifacts in it. To add a language: a `prompts_<lang>.py`, a dictionary in `scripts/i18n.py` and one in `app/index.html`.

---

## Development

```bash
python -m pytest tests                  # a few minutes (it starts real demo servers); runs against a throw-away data folder
python -m pytest tests -m "not slow"    # under two minutes: everything except the tests that start a demo server
```

**Real workers.** The suite above uses simulated workers. `tests/real/` drives your own Claude Code for real: a concept written and validated, approved, and read by the spec; requested changes; a maintenance request; and how `claude --bg` treats trusted and untrusted folders. They spend tokens and take minutes, so they are off by default:

```bash
CHIEF_REAL_TESTS=1 python -m pytest tests/real -q -s      # PowerShell: $env:CHIEF_REAL_TESTS = "1"
```

They use a small throw-away project (`CHIEF_REAL_PROJECT`, default `D:/_chief_probe/proj`, which Claude Code must already trust) and never change your trusted folders.

The tests never read or write your real data: `tests/conftest.py` points the Chief at a temporary folder before anything is imported.

### Regenerating the screenshots

The images in `docs/img/` are produced from the demo, so they never contain anyone's real projects:

```bash
node docs/capture_screenshots.mjs       # needs Node 22+ and Chrome, Chromium or Edge (set CHROME_PATH if it is not found)
node docs/check_mobile.mjs              # the dashboard on an emulated phone (360×800, touch): prints OK or each problem
```

It starts its own demo server and a headless browser, takes the pictures, and cleans up after itself. The *Vault health* picture feeds the page a sample state, because the demo has no real vault to check. The diagrams are plain SVG files (`docs/img/architecture.svg`, `pipeline.svg`), and `docs/img/vault-map.svg` is drawn by `python docs/render_vault_map.py` from a sample vault, with the code that writes the real map.

### Repository layout

```
app/            the dashboard: server.py (HTTP + API) and index.html (the whole UI)
scripts/        the Chief itself: chief.py (CLI), features.py (pipeline), prompts*.py, curation.py, ...
docs/           capture_screenshots.mjs, check_mobile.mjs, cdp.mjs (shared Chrome helper), render_vault_map.py and docs/img/
tests/          pytest suite; tests/real/ drives real Claude Code workers (opt-in); tests/legacy_pipelines/ keeps the pipelines without the concept for the tests of that flow
CLAUDE.md       the instructions Claude Code follows when you open it in this folder
```

## License

[MIT](LICENSE).
