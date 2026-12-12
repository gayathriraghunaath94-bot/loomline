# Loomline

**A software factory that runs on free and open-weight models.**
A problem statement goes in. A tested, reviewed feature comes out on `main`. Nobody touches the code in between.

Loomline was built by a team of product designers. So it treats software the way a design studio treats
work: a brief becomes a spec, the spec is checked by someone who did not write it, and nothing ships
until it has been looked at on a real phone and a real desktop.

```
 brief ─▶ intake ─▶ blueprint ─▶ sealed-tests ─▶ build ─▶ verify ─▶ design-qa ─▶ review ─▶ ship ─▶ watch
                                       │            ▲         │           │          │
                                       │            └─────────┴───────────┴──────────┘
                                       │               any failed check sends the work back
                                       └─ acceptance tests kept outside the repo while the builder works
```

## What makes it different

| Idea | What it means | Who or what enforces it |
|---|---|---|
| **Sealed acceptance tests** | A test author writes tests from the spec *before* any code exists. They are kept outside the repo while the builder works. The builder only sees *which* tests failed and why. | The line itself (`pipeline.py`: `seal_tests`, `_unseal`, `_reseal`) |
| **Checkers are read-only** | The UI reviewer, UX reviewer and code reviewer can look but not touch. Any edit they make is thrown away. | The line snapshots the work before they run and restores it after |
| **UI and UX review in real browsers** | Every changed page is opened in Chromium, Firefox and WebKit at 390 px and 1440 px. Then two agents review at the same time: the UI reviewer (how it looks: components, spacing, layout, states) and the UX reviewer (how it works: flows, feedback, empty and error states, forms, accessibility). | `design_qa.py` (Playwright), `agents/ui_reviewer.md`, `agents/ux_reviewer.md` |
| **The meter** | Every model call goes through a tiny local proxy, so token numbers come from the provider's own `usage` data, not guesses. | `meter.py` |
| **One-line model switch** | Any OpenAI-compatible URL and key. Each role can use a different model. | `.env` and `config/factory.json` |
| **A question desk** | The factory asks only when a wrong guess would fail the customer. Every question has a default and a deadline, so the line never waits forever. Every choice is written down with its reason. | `desk.py`, the control screen, `FACTORY.md` |
| **Honest reporting** | Stages, a heartbeat every 60 s on its own timer, `done` at the end. A failed report never stops the line. | `reporter.py` |
| **Leaves a trail** | Every prompt and reply, the spec, plan, test results, screenshots and decisions are committed in `factory-logs/`. | `agents.py` |
| **Name guard** | A git hook blocks any commit containing a banned word, without the word ever being written in the repo. | `scripts/name_guard.py` |

## Quick start

```bash
python3 -m unittest discover -s tests      # checks for reporting, metering and parsing
python3 -m factory rehearse                # full dry run on a toy app: no model, no tokens
python3 -m factory preflight               # is this machine ready for the real thing?
```

Then follow **[INSTRUCTION.md](INSTRUCTION.md)** to run a real job.
Setting up a new machine from zero: **[docs/SETUP-GUIDE.md](docs/SETUP-GUIDE.md)**.

## What is in the box

```
factory/            the line (Python standard library only, nothing to install)
  pipeline.py       the nine stations and the send-back loop
  agents.py         calls the coding agent (OpenCode by default), logs every prompt and reply
  meter.py          token meter proxy for any OpenAI-compatible provider
  reporter.py       stages, heartbeat and done for the big screen
  design_qa.py      phone and desktop checks in three browser engines
  desk.py           questions to a person, with defaults and deadlines
  repo.py           git, code map, gate commands, secret scan
  issues.py         picks up new GitHub issues during the run
  dashboard.py      the local control screen
agents/             one instruction file per role (analyst, architect, test author, builder, UI reviewer, UX reviewer, code reviewer, scribe)
control-screen/     the control screen page
config/             settings (copy factory.example.json to factory.json)
scripts/            rehearsal app, scripted test agent, name guard
tests/              checks for the factory itself
```

## Licence

MIT. See [LICENSE](LICENSE).

On the day: [docs/DAY-RUNBOOK.md](docs/DAY-RUNBOOK.md).
