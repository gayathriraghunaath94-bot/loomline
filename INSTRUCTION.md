# INSTRUCTION.md: run the factory

Everything is typed in a terminal, in the `loomline` folder. A stranger with a Mac or Linux machine can follow this.
New machine? Do [docs/SETUP-GUIDE.md](docs/SETUP-GUIDE.md) first.

## 1. Set it up (once)

```bash
cp .env.example .env                        # then fill in the five values
cp config/factory.example.json config/factory.json
```

In `config/factory.json`, set the model each role uses (`provider/model`). The provider name before the `/`
can be anything; the real provider is whatever `LLM_BASE_URL` in `.env` points to.

## 2. Get the app the factory will work on

```bash
python3 -m factory clone https://github.com/OWNER/REPO.git
```

It goes into `workspace/app` (ignored by git). The token in `.env` is used for the clone and push.

## 3. Check everything before you start

```bash
python3 -m factory preflight
python3 -m factory report-test              # sends stages + one heartbeat to the big screen
```

Every line must say PASS. Preflight checks the tools, Docker, the `.env` values, a real model call through the
meter, a real prompt through OpenCode, that the factory can push to `main`, and that Playwright is installed.

## 4. Start a job

On the day, use the supervisor, which restarts the factory by itself if it ever stops (no person needed):

```bash
python3 -m factory day --problem PROBLEM.md
```

For a single run:

```bash
python3 -m factory run --problem PROBLEM.md
```

`--problem` takes a file path, or a path inside the app repo. After the problem ships, the factory keeps
watching GitHub for new issues and builds each one. Add `--no-watch` to stop after the problem.
**From here: hands off.** Do not edit code, files or commits.

## 5. Follow the job through each stage

Open the control screen: **http://127.0.0.1:8800**

| Stage | What happens | What to look at |
|---|---|---|
| intake | Installs the app, resets the database, counts the tests that already pass. The analyst writes the spec. | `factory-logs/<job>/spec.md`, `code-map.md` |
| blueprint | The architect splits the spec into 3-8 tasks. | `plan.json`, the task bar on the control screen |
| sealed-tests | The test author writes acceptance tests from the spec. They are moved out of the repo. | `sealed-tests.txt` |
| build | The builder does one task at a time. | the live feed |
| verify | Type check, existing tests, build, then the sealed tests. | tests passed / failed |
| design-qa | The app is opened in Chromium, Firefox and WebKit at phone and desktop size; the UI reviewer and the UX reviewer check the screens at the same time. | `design-qa.json`, `design-review.json`, `screens/` |
| review | A second agent reviews the diff. A secret scan runs. | `NN-review-reviewer.reply.md` |
| ship | README and `FACTORY.md` are updated; one commit by `loomline-bot` is pushed to `main`. | the GitHub repo |
| watch | New GitHub issues become new jobs. | jobs list |

A failed check in verify, design-qa or review sends the job back to build with the exact failure
(up to `max_build_rounds`). Each round's feedback is in `round-N-feedback.md`.

## 6. When the factory asks you something

The status turns **waiting on human** and the terminal beeps. Answer on the control screen, or:

```bash
python3 -m factory answer q1 "your answer"
```

If nobody answers within `question_timeout_sec`, it takes its stated default and writes down why.

## 7. If you must restart it

Stop with `Ctrl+C`, then:

```bash
python3 -m factory run --problem PROBLEM.md --restart
```

`--restart` counts the restart as a human intervention, so the numbers stay honest. To record any other
intervention (you approved something, you restarted Docker):

```bash
python3 -m factory note "Restarted Docker Desktop"
```

## 8. The end

After the first ship, the factory sends **done** to the big screen on its own. Everything it did is in the app
repo: the code, its tests, the README, `FACTORY.md` and `factory-logs/`.

## Switching model or harness

* Another provider: change `LLM_BASE_URL` and `LLM_API_KEY` in `.env`.
* Another model per role: change `models` in `config/factory.json`.
* Another coding agent: change `agent_command` in `config/factory.json`. `{prompt_file}`, `{model}` and `{role}` are filled in.
