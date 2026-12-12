"""The question desk: how the factory reaches a person, and how a person answers.

The factory asks only when a choice changes what gets built. Each question has a
default the factory will take on its own if nobody answers in time, and every
outcome is written to the decision log (judgement is scored).

Answer from the control screen, or from a terminal:
    python3 -m factory answer <question-id> "your answer"
"""
from __future__ import annotations

import time
from pathlib import Path

from .state import State
from .util import write


class Desk:
    def __init__(self, state: State, run_dir: Path, timeout: int, notify=None):
        self.state = state
        self.dir = run_dir / "answers"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.notify = notify or (lambda msg: None)

    def ask(self, question: str, options: list[str], default: str, why_default: str) -> str:
        qid = f"q{len(self.state.snapshot()['questions']) + 1}"
        entry = {"id": qid, "question": question, "options": options, "default": default,
                 "asked_at": time.strftime("%H:%M:%S"), "answer": None}
        with self.state._lock:
            self.state.data["questions"].append(entry)
        before = self.state.snapshot()["status"]
        self.state.set(status="waiting_on_human", now=f"Question {qid}: {question[:150]}")
        self.notify(f"Question {qid}: {question}")
        print(f"\n\a[loomline] QUESTION {qid}: {question}\n  options: {options}\n"
              f"  answer:  python3 -m factory answer {qid} \"...\"   (default in {self.timeout}s: {default})\n")
        answer_file = self.dir / f"{qid}.txt"
        deadline = time.time() + self.timeout
        answer, by = None, "factory"
        while time.time() < deadline:
            if answer_file.exists():
                answer = answer_file.read_text().strip()
                by = "human"
                break
            time.sleep(2)
        if answer is None:
            answer, why = default, f"No answer in {self.timeout}s. {why_default}"
        else:
            why = "Answered by a person at the question desk."
            self.state.bump("human_interventions")
        with self.state._lock:
            for q in self.state.data["questions"]:
                if q["id"] == qid:
                    q["answer"], q["by"] = answer, by
        self.state.decide(question, answer, why, by=by)
        self.state.set(status=before if before != "waiting_on_human" else "working", now=f"Going ahead with: {answer[:120]}")
        return answer


def answer(run_dir: Path, qid: str, text: str) -> Path:
    return write(run_dir / "answers" / f"{qid}.txt", text)
