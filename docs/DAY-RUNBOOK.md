# Problem day: what to do, step by step

For the people at the keyboard on the day. Every command is typed in the Mac's **Terminal** app, inside the
`loomline` folder: open Terminal and type `cd ~/Documents/loomline` first. No Claude or ChatGPT is used:
the factory's agents run on the organisers' own OpenAI-compatible model (`qwen3-coder-next`), with the token
they emailed each team.

**The goal is zero human intervention.** After the reveal nobody edits, commits or pushes code (a person's commit
disqualifies the team), and ideally nobody touches the factory at all. It is built for that:

| Something that would normally need a person | What the factory does instead |
|---|---|
| The spec is unclear | It decides the most sensible reading itself, and writes the question, its choice and why into `FACTORY.md` (no waiting, no intervention counted) |
| Its own code fails a check | It sends the work back to the builder with the failure (up to 4 rounds) |
| The model server is busy (502/503) | It waits 10 to 45 s and retries |
| The factory program itself stops | `day` starts it again by itself within 2 minutes. It remembers what already shipped and that "done" was sent |
| A new story or use case arrives | It arrives as a GitHub issue. The factory checks GitHub every 2 minutes and builds it |
| One job hits an error | It logs it, cleans up and carries on with the next |

---

## 1. Before the reveal (5 minutes)

| Step | Do this | You should see |
|---|---|---|
| 1 | Open Docker Desktop and wait until it is running | The whale icon is still |
| 2 | `python3 -m factory preflight` | Model, OpenCode, `.env` lines all `PASS` |
| 3 | `python3 -m factory report-test` | `HTTP 202` and your team name. It never sends "done" |
| 4 | Stop any practice run (Ctrl-C in its tab), then `rm -rf workspace/app` | Nothing printed |
| 5 | Add the client's name to `.banned-words` if you know it | One word per line |
| 6 | **Keep the tile green:** `python3 -m factory standby` and leave that Terminal window open | `Standby: telling the big screen every 60 s…`. Our tile on the big screen turns green: *working, "Factory online, waiting for the problem statement"* |

Why step 6: the big screen turns a tile red (STALLED) after 3 minutes without a message. Standby sends one every
minute until the real run starts. It never sends "done".

## 2. At the reveal (aim: running within 10 minutes)

You get a **problem statement** and a **private GitHub repo** for the app.

1. **Save the problem statement** outside the app: `open -e ~/problem.md`, paste it all, make the first line
   `# <the title>`, save, close. (If the problem is given as GitHub issue #1 instead, skip this step and
   leave `--problem` out in step 5: the factory picks issues up by itself.)
2. **Give the factory's GitHub token access to the repo.** github.com → Settings → Developer settings →
   Fine-grained tokens → the token → **Edit** → add the repo under *Only select repositories*, keep **Contents**
   and **Issues** on *Read and write* → **Update**. If the repo is in the organisers' account and is not in the
   list, ask them to give your GitHub account write access, or make a new token with their account as
   *Resource owner* and save it with `python3 scripts/set_secret.py GITHUB_TOKEN`.
3. `python3 -m factory clone <the repo URL>`
4. `python3 -m factory preflight` → every line `PASS`. If one fails, the line says what to run.
5. **Start it for the whole day:** press Ctrl-C in the standby window, then type
   `python3 -m factory day --problem ~/problem.md` in it. (`day` keeps the tile green by itself, and if it is
   started before the app is cloned or the problem saved, it waits in standby and starts on its own.)
6. Open **http://127.0.0.1:8800** (the control screen) on a second screen. Do not close the Terminal window.

From step 5 on: hands off.

## 3. While it runs (watch only)

| You see on the control screen | What it means |
|---|---|
| Stations light up: intake → blueprint → sealed-tests → build → verify → design-qa → review → ship | Normal. Each agent call takes minutes; the shared model is slow |
| Decisions and why | Where the spec was unclear and what it chose. This earns the "judgement" points |
| Round 2, 3…: fixing what the checks found | Its own checks caught a mistake. Normal |
| Screens (phone and desktop screenshots) | What the built interface looks like, taken by the design check |
| Shipped, status **done** | The feature is on `main`; the big screen shows done |
| A new job with a GitHub issue number | A new scenario arrived and is being built. It ships with "Closes #N" and a comment on the issue |
| Job failed | One job hit an error; it carries on. Details in `runs/<latest>/errors.log` |

**In-between scenarios / use cases.** The rules say they arrive as **GitHub issues** on the app repo during the
run. Nothing to do: the factory reads open issues every 2 minutes, builds them one at a time (the organisers
asked teams not to run many agents at once), tests them against the existing tests, and ships each one.
If an organiser announces a scenario some other way (on a slide, out loud), ask them to post it as an issue:
typing it in yourself would be a human intervention.

**Only if something is really stuck** (each is one intervention, so avoid them):
- The Terminal shows "stopped 20 times in a row": tell an organiser.
- Docker Desktop quit: open it again, then `python3 -m factory note "Restarted Docker"`.

**Never:** edit anything in `workspace/app`, run `git` there, merge or push, or close the Terminal running `day`.

## 4. Seeing the interface it built

- **During the run:** the control screen shows the design check's screenshots of every page the spec names, at
  phone (390 px) and desktop (1440 px) width, in all three browser engines: Chromium (Chrome, Edge),
  Firefox and WebKit (Safari). A browser that is not installed is skipped and logged, never blamed on the code. They are also committed in `factory-logs/<job>/screens/`.
  This needs Playwright: in the app if it has it, otherwise the factory's own copy in `tools/`
  (preflight says if it is missing and what to run).
- **After the freeze**, to click through it yourself, use a separate copy so nothing touches the factory's
  folder: `git clone <the repo URL> ~/app-preview && cd ~/app-preview`, then follow the README's "run it
  locally" steps (the factory keeps the README up to date). Usually: `pnpm install`, start the database with
  Docker, `pnpm dev`, and open the address it prints.

## 5. At the freeze

Nothing to do. The last commit on `main` counts. The factory already pushed the feature, its tests, the README,
`FACTORY.md` and `factory-logs/` (every prompt, reply, check output, screenshot and decision, cleaned of machine
paths and banned names).

## 6. If something is badly wrong

| Problem | Fix |
|---|---|
| `401` from the model | The LLM token was mistyped or replaced: `python3 scripts/set_secret.py LLM_API_KEY` |
| `403 error code 1010` from the big screen | An old version of the factory. Pull the latest Loomline |
| Push fails ("Write access to repository not granted") | The GitHub token cannot see the repo. Redo step 2 of the reveal |
| The model is down for a long time | Ask an organiser. Last resort: copy `OPENROUTER_BASE_URL` / `OPENROUTER_API_KEY` from `.env` into `LLM_BASE_URL` / `LLM_API_KEY` (free tier: about one job a day) |
