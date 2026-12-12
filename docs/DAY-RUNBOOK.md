# Problem day: what to do, minute by minute

The short version of [SETUP-GUIDE.md](SETUP-GUIDE.md) Part E, for the people at the keyboard on the day.
Every command is typed in a terminal, inside the `loomline` folder (`cd ~/Documents/loomline`).

**The one rule that matters most:** after the reveal, no person edits, commits or pushes code in the app.
You may only **watch**, **restart** the factory and **answer its questions**. A person's commit disqualifies the team.

---

## 1. Before the reveal (do now, takes 5 minutes)

| Step | Do this | You should see |
|---|---|---|
| 1 | Open Docker Desktop and wait until it says it is running | The whale icon is still |
| 2 | Check the tokens are saved: `python3 -m factory preflight` | Model, OpenCode, `.env` lines all `PASS` |
| 3 | Check the big screen: `python3 -m factory report-test` | `HTTP 202` and your team name |
| 4 | Stop any practice run (Ctrl-C in its tab) and remove the practice app: `rm -rf workspace/app` | Nothing printed |
| 5 | Open `.banned-words` and add the client's name if you know it | One word per line |

`report-test` sends only the station list and one status. It never sends "done", so it cannot mark you finished.
The big screen may show your team as STALLED a few minutes later: that is normal until the real run starts.

## 2. At the reveal (aim: factory running within 10 minutes)

You will get a **problem statement** and a **private GitHub repo** for the app.

1. **Save the problem statement** in a file *outside* the app, with its title as the first line:
   ```bash
   open -e ~/problem.md
   ```
   Paste the whole statement, put `# <the title>` on the first line, save, close.
2. **Give the factory's GitHub token access to the new repo.** Open github.com/settings/personal-access-tokens,
   click the token, **Edit**, under *Only select repositories* add the new repo, keep **Contents** and **Issues**
   on *Read and write*, **Update**. If the repo is in the organisers' account and does not show in the list,
   make a new token with their account as *Resource owner* (or ask them to give your GitHub account write
   access), then save it: `python3 scripts/set_secret.py GITHUB_TOKEN`.
3. **Clone it:** `python3 -m factory clone <the repo URL>`
4. **Check:** `python3 -m factory preflight` → every line `PASS`. If one fails, the line says what to run.
5. **Start:** `python3 -m factory run --problem ~/problem.md`
6. **Open the control screen** it prints (http://127.0.0.1:8800) on a second screen. Leave the terminal open.

From step 5 on, hands off the code.

## 3. While it runs

| You see | What it means | What you do |
|---|---|---|
| Stations light up one by one | Normal. Each agent call takes minutes: the shared model is slow | Watch |
| **Questions for you** has a card | The factory found something unclear in the spec | Click an answer within 10 minutes, or it takes the default it shows. Each answer counts as a human intervention, so only answer when the default is wrong |
| "Round 2: fixing what the checks found" | Its own checks failed and it sent the work back. Normal | Watch |
| "Model server busy (503), retrying" | The organisers' GPUs are busy | Nothing. It waits and retries by itself |
| "Shipped …" then status **done** | The feature is on `main`. The big screen shows done | Nothing. It keeps watching GitHub issues |
| A new GitHub issue appears | A new user story (15 points) | Nothing. It picks it up within 2 minutes of finishing the job in hand (one job at a time, as the organisers asked) |
| "Job failed: …" | One job hit an error. The factory carries on | Tell an organiser if it repeats; see `runs/<latest>/errors.log` |
| The terminal shows a Python error and the prompt is back | The factory itself stopped | Restart (below) |

**Restarting** (allowed, counted as one intervention):
- It stopped **before** anything shipped: `python3 -m factory run --problem ~/problem.md --restart`
- It stopped **after** the first ship: `python3 -m factory run --restart` (no `--problem`: it only watches issues).
  It remembers that "done" was already sent and will not undo it.
- Docker stopped: restart Docker Desktop, then `python3 -m factory note "Restarted Docker"`.

**Never:** edit files in `workspace/app`, run `git` there, merge or push anything, or close the terminal that runs the factory.

## 4. At the freeze

Nothing to do. The last commit on `main` counts. The factory already pushed the feature, its tests, the README,
`FACTORY.md` and `factory-logs/` (every prompt, reply, check output and decision, cleaned of machine paths and
banned names).

## 5. If something is badly wrong

| Problem | Fix |
|---|---|
| `401` from the model | The LLM token was mistyped or replaced. `python3 scripts/set_secret.py LLM_API_KEY`, then restart |
| `403 error code 1010` from the big screen | An old version of the factory. Pull the latest Loomline |
| Push fails ("Write access to repository not granted") | The GitHub token cannot see this repo. Redo step 2 of the reveal, then restart |
| The model is down for a long time | Ask an organiser. As a last resort, copy `OPENROUTER_BASE_URL` / `OPENROUTER_API_KEY` from `.env` into `LLM_BASE_URL` / `LLM_API_KEY` (free tier: about one job a day) |
