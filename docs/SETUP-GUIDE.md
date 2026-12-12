# Setup guide, step by step

Written for people who have never set up a development machine. Do the steps in order.
Each step ends with a check, so you know it worked before moving on.

Lines in grey boxes are typed into **Terminal** (press `Cmd + Space`, type *Terminal*, press Enter).
Paste one box at a time and press Enter.

---

## Part A. What the day asks for (summary of the rules)

**The day:** Build (morning) → Reveal (you get the problem and a private repo) → Hands off (only the factory
writes code) → Freeze (the last commit on `main` counts) → Judge (hidden tests).

**Points (100):** 50 the feature works (hidden browser + API tests) · 15 the factory (worked alone, checked
itself, cost, read from git history, `FACTORY.md` and logs) · 15 new stories that arrive as GitHub issues
during the run · 10 quality of the result · 10 judgement (spots unclear specs, asks or decides, writes it down).

**Penalties:** −10 if any test that was already in the repo fails at the freeze. **Disqualified** if a person
commits after the reveal. Ties: fewer failed hidden tests, then better result, then faster.

**Rules:** build the factory with any tool; at run time only free or open-weight models (no Claude, no Opus);
hands off after the reveal (watch, restart, answer questions only); only the factory commits, under its own
git name; main must work from a fresh clone; break nothing; report and send `done`.

**Hand in:** on `main` of the problem repo: the feature, its tests, the README updated, `FACTORY.md`,
`factory-logs/`. And this factory as a **public GitHub repo** with an open-source licence and `INSTRUCTION.md`.

**The app stack:** one pnpm workspace in TypeScript. API: Node 22, Fastify, Drizzle ORM, Zod, JWT sign-in.
Web: React 19, Vite, React Router, TanStack Query and the organisers' UI component library (its rules for
agents ship inside the package as `agents/llms.txt`). PostgreSQL 17 in Docker. Tests: Vitest and Testing
Library. CI: GitHub Actions.

**The name rule:** the organiser's name and the client's name must not appear anywhere in the public repo, in
any form: repo name, description, README, code, comments, config, prompts, commit messages, git emails.
Git keeps history, so deleting later is too late. Step 9 sets up a guard for this.

**Where Loomline sits:** "autonomous loop" on the range from *you steer every agent* to *nobody in the loop*.
A gate (tests + checkers) decides what ships, not a person.

---

## Part B. Install the tools (about 30 minutes)

Homebrew no longer supports Intel Macs, so on an Intel Mac everything goes into a folder in your home
directory (`~/.local`). That needs no admin password. On an Apple Silicon Mac you can use
`brew install node@22 pnpm gh` and `brew install --cask docker` instead of steps 1-3.

### Step 1. Node 22 (from nodejs.org)

Find the file name of the latest Node 22 for your chip: `darwin-x64` (Intel) or `darwin-arm64` (Apple Silicon).

```bash
curl -fsSL https://nodejs.org/dist/latest-v22.x/SHASUMS256.txt | grep darwin-x64.tar.gz
```

Download it, check it, and unpack it (replace the version number with the one you saw):

```bash
cd ~/Downloads && curl -fsSLO https://nodejs.org/dist/latest-v22.x/node-v22.24.0-darwin-x64.tar.gz && curl -fsSL https://nodejs.org/dist/latest-v22.x/SHASUMS256.txt | grep darwin-x64.tar.gz | shasum -a 256 -c -
```

```bash
mkdir -p ~/.local && tar -xzf node-v22.24.0-darwin-x64.tar.gz -C ~/.local && mv ~/.local/node-v22.24.0-darwin-x64 ~/.local/node
```

Tell Terminal where to find it, then close and reopen Terminal:

```bash
echo 'export PATH="$HOME/.local/node/bin:$HOME/.local/bin:$PATH"' >> ~/.zshrc
```

**Check:** `node -v` shows v22 or later.

### Step 2. pnpm 10 and OpenCode (the coding agent the factory drives)

```bash
npm install -g pnpm@10 opencode-ai
```

**Check:** `pnpm -v` shows 10 or later; `opencode --version` prints a version.

### Step 3. GitHub CLI

Download `gh_<version>_macOS_amd64.zip` (Intel) or `_arm64.zip` from github.com/cli/cli/releases, unzip it,
and copy the `gh` file from its `bin` folder into `~/.local/bin` (Finder: `Cmd+Shift+G`, type `~/.local/bin`).
**Check:** `gh --version` prints a version.

### Step 4. Docker Desktop (runs the database)

Download Docker Desktop from docker.com. Pick **Mac with Intel chip** or **Apple chip** (Apple menu → About This
Mac tells you). Open the `.dmg`, drag Docker to Applications, open it, accept its terms and let it finish
setting up (it asks for your Mac password once). Leave it running.

```bash
docker run --rm postgres:17-alpine postgres --version
```

**Check:** prints `postgres (PostgreSQL) 17...`.

### Step 5. A browser for testing

Run this inside the app repo once you have it (step 12). It downloads Chromium for Playwright.

```bash
npx playwright install chromium
```

---

## Part C. Accounts and keys

### Step 6. GitHub: use a personal account

Use your **personal** GitHub account (not a work one), so no work name or email reaches the public repo.

```bash
gh auth login
```

Choose GitHub.com → HTTPS → log in with a web browser. (Optional: the factory itself only needs the token below.
If this sign-in gets stuck, skip it and create repos on github.com instead.)
Then make a token for the factory: GitHub → Settings → Developer settings → Fine-grained tokens → Generate.
Give it access to the problem repo (you get it at the reveal; you can edit the token then) with
**Contents: Read and write** and **Issues: Read and write**. Copy it with the copy icon next to it (it is shown once), then save it without showing it on screen:
`python3 scripts/set_secret.py GITHUB_TOKEN`. To save any other secret the same way, swap the name.

### Step 7. A free model

The organisers will say on the day which free source to use (possibly a shared Qwen Coder). Until then,
any free OpenAI-compatible provider works for practice, for example a free model on OpenRouter
(model names ending in `:free`) or a free tier elsewhere. Remember: about 60 teams share one office network,
so expect rate limits. You need two things: a **base URL** and an **API key**.

**On the day (12 Dec) the organisers emailed each team two tokens and a one-page guide:**

| What | Where it goes | Notes |
|---|---|---|
| LLM token (starts `llm_`), base URL, model `qwen3-coder-next` | `LLM_API_KEY`, `LLM_BASE_URL` in `.env` | Free 10am to 7pm on the day only. Holds 131,072 tokens. |
| Factory floor token (starts `ft_`) and its address | `FLOOR_TOKEN`, `FLOOR_URL` in `.env` (address without `/v1/events`) | Sends our status to the big screen. |

Save each with `python3 scripts/set_secret.py NAME` so it never shows on screen. Never commit them, and never
paste them anywhere public. If one leaks, reply to the organisers' email for a new one.

What their guide means for the factory, all already handled:
- The model is shared by every team on two GPUs, about 12 to 15 words a second. Loomline runs one agent at
  a time, as asked. In practice a small job took 14 minutes from start to push (47 model calls). The real
  problem is bigger: expect an hour or more. Start as soon as the problem is out.
- "502 or 503: a GPU is restarting, wait 10 to 20 seconds": the meter now waits and retries by itself.
- The big screen sits behind Cloudflare, which blocks Python's default name (`403, error code 1010`). The
  factory sends its own name, `loomline-factory/1.0`.
- Test the screen without marking yourself finished: `python3 -m factory report-test` (sends the station
  list and one status, never "done"). Expect HTTP 202 and our team name in the reply.

The OpenRouter key from practice stays in `.env` as `OPENROUTER_API_KEY`, a backup if the event model fails.

Pick models per role in `config/factory.json`. A good default: the strongest coding model you have for
`builder` and `test_author`; a different model for `reviewer` if you have one (a second pair of eyes works
better when it thinks differently).

### Step 8. The private package registry

The app's UI library comes from a private registry. The organisers' setup guide gives you a registry URL,
a scope and a token. Put them in the file `~/.npmrc` in your home folder (not in any repo):

```
@SCOPE:registry=REGISTRY_URL
//REGISTRY_HOST/:_authToken=YOUR_TOKEN
```

**Never commit this file.** The factory's secret scan blocks it if it ever gets staged.

---

## Part D. This repository

### Step 9. Your git identity and the name guard

This repo is set up with a neutral, repo-only identity (`Team Loomline`). Before you push it, put your
**personal** name and your GitHub *noreply* email here (GitHub → Settings → Emails shows it, it looks like
`12345+yourname@users.noreply.github.com`):

```bash
git config user.name "Your Name"
git config user.email "12345+yourname@users.noreply.github.com"
```

To re-sign the commits that already exist with your identity (safe while nothing is pushed yet):

```bash
git rebase -r --root --exec "git commit --amend --no-edit --reset-author"
```

The **name guard** checks every commit for banned words. Its word list is the file `.banned-words`, which is
git-ignored, so the words themselves never enter the repo. Open it and add the client's name once you know it.

```bash
sh scripts/install_hooks.sh
```

```bash
python3 scripts/name_guard.py
```

**Check:** prints `name guard: clean`. Run it again before every push.

### Step 10. Fill in your settings

```bash
cp .env.example .env
```

```bash
cp config/factory.example.json config/factory.json
```

Open `.env` in TextEdit (`open -e .env`) and fill in `LLM_BASE_URL`, `LLM_API_KEY` and `GITHUB_TOKEN`.
`FLOOR_URL` and `FLOOR_TOKEN` come on the day.

### Step 11. Prove it works without spending anything

```bash
python3 -m unittest discover -s tests
```

```bash
python3 -m factory rehearse
```

**Check:** tests say `OK`. The rehearsal runs the whole line on a toy app with a scripted agent. Open
http://127.0.0.1:8800 while it runs. You will see it ask a question, take its default after 5 seconds,
fail the sealed tests on purpose in round 1, get sent back, pass in round 2, and ship.

### Step 12. Practise on a real repo (morning of the day, or before)

Make any small TypeScript repo of your own on GitHub (or use the organisers' practice repo), then:

```bash
python3 -m factory clone https://github.com/YOU/practice-repo.git
```

```bash
python3 -m factory preflight
```

Write a small `PROBLEM.md` ("Add a page that lists X, with a form to add one") and run:

```bash
python3 -m factory run --problem PROBLEM.md --no-watch
```

Read `factory-logs/` afterwards. If an agent misunderstood something, improve its file in `agents/`.
**That is how you make the factory better: you edit the instructions, never the app's code.**

To practise without spending your free requests on long waits, copy your settings into a practice file with
one build round and a short question timeout, and point the run at it:

```bash
python3 -m factory --config config/practice.local.json run --problem runs/practice-problem.md --no-watch
```

Each check's full output is saved in `runs/<run>/gates/`, so you can see exactly what the factory saw.

**What the first practice run (12 Dec) showed.** Problem: "pin important notes" on the notes app.

| Station | Result |
|---|---|
| intake, blueprint | Spec written, 2 decisions logged, 4 tasks planned |
| sealed-tests | 7 acceptance tests written from the spec before any code |
| build | Correct code first time: all 10 tests pass (3 old + 7 sealed) |
| verify, design-qa | Checks passed; design QA skipped because no screen changed |
| review | Stopped: OpenRouter's free limit (50 requests a day) ran out after 47 calls |

**Second practice run (12 Dec, the event's model, reporting to the local fake screen):** shipped in 14 minutes,
1 round, 12 tests passing (3 original + 9 sealed acceptance tests), 47 model calls. The screen got 22 messages, the
longest silence was 60 s (STALLED is 180 s), nothing after "done". The run caught two more things, both fixed: the
builder appended its tests to an existing test file (the factory put the file back, so those tests were lost; it
now writes new test files), and the reviewer flagged correct code (JavaScript's sort is stable; it now has to
show a concrete wrong result).

Lessons: one small job takes about 50 model calls, so the free tier allows about one practice run a day.
On the day, use the organisers' model source, or buy $10 of OpenRouter credit (raises the limit to
1,000 a day). The run also led to two fixes: acceptance tests now always go into their own new file
(the app's own tests are never touched), and design QA is skipped when no screen changed.

### Step 13. Publish this factory as a public repo

```bash
python3 scripts/name_guard.py
```

```bash
gh repo create loomline --public --source . --push --description "A software factory that runs on free and open-weight models"
```

---

## Part E. The day itself (runbook)

The step-by-step version for the people at the keyboard is [DAY-RUNBOOK.md](DAY-RUNBOOK.md).

**Before the reveal**
1. Docker Desktop is open. `python3 -m factory preflight` all PASS except the workspace lines.
2. Put `FLOOR_URL` and `FLOOR_TOKEN` in `.env`, then `python3 -m factory report-test`. The tile appears on the big screen.
3. Delete any practice clone: `rm -rf workspace/app`.

**At the reveal** (allowed: setting up and starting the factory; not allowed: touching the app's code)
1. Give the factory's token access to the new repo. Open github.com/settings/personal-access-tokens, click the
   token, **Edit**, add the repo under *Only select repositories*, keep **Contents** and **Issues** on *Read and
   write*, click **Update**. The token value stays the same, so nothing needs pasting again. If the repo belongs to
   the organisers' account, it will not be in your list: pick their account as *Resource owner* in a new token, or
   ask them to add your GitHub account to the repo with write access. Then save the new token with
   `python3 scripts/set_secret.py GITHUB_TOKEN`.
2. `rm -rf workspace/app`, then `python3 -m factory clone <the private repo URL>`
3. `python3 -m factory preflight` → every line PASS.
4. Copy the problem statement into a file outside the app repo, e.g. `~/problem.md`, and
   `python3 -m factory day --problem ~/problem.md` (runs all day and restarts itself if it stops)

**During the run**
* Keep the control screen open on a second screen. Answer questions there.
* Do not edit anything in `workspace/app`. Do not commit. Do not push.
* If it crashes before the first ship: `python3 -m factory run --problem ~/problem.md --restart`.
  After the first ship: `python3 -m factory run --restart` (it only watches issues and remembers "done").
* If Docker stops: restart Docker Desktop, then `python3 -m factory note "Restarted Docker"`.

**At the freeze:** nothing to do. `done` was sent after the first ship. The factory pushed everything.

---

## Part F. Why Loomline should stand out (for the demo)

1. **Nobody marks their own homework, and we can prove it.** Tests are written before the code, by a different
   agent, and sealed. The git history shows the tests arriving in the same commit as the feature, and
   `factory-logs/` shows the builder never saw them.
2. **Design is a station, not an afterthought.** Every changed page in three browsers, phone and desktop, reviewed by a UI agent and a UX agent at the same time, screenshots in the trail.
3. **The checkers cannot cheat.** Read-only is enforced by the line, not requested in a prompt.
4. **Numbers are measured, not reported by the model.** The meter reads the provider's own token counts.
5. **Judgement is written down.** Every question, default and reason is in `FACTORY.md`.
6. **Any model, any harness, one line.** Shown live by switching `LLM_BASE_URL`.

---

## Troubleshooting

| You see | Do this |
|---|---|
| `command not found: node` (or pnpm, gh, opencode) | Close and reopen Terminal so it reads `~/.zshrc`. Check that file has the `export PATH=...` line from step 1. |
| preflight: `Docker is running FAIL` | Open Docker Desktop and wait until it says it is running. |
| preflight: `model answers through the meter FAIL` | Check `LLM_BASE_URL` ends in `/v1` (most providers) and the model name in `config/factory.json` exists at that provider. |
| preflight: `OpenCode runs a prompt FAIL` | Run `opencode` once by itself in `workspace/app` and read the error. The provider settings OpenCode reads are written to `workspace/app/opencode.json`; `python3 -m unittest tests.test_opencode_chain` tests OpenCode against a fake model on your machine. |
| `pnpm install` fails with 401 | The registry token in `~/.npmrc` is missing or wrong (step 8). |
| Tile on the big screen is red (STALLED) | The factory process stopped. Restart it with `--restart`. |
