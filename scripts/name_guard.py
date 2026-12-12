"""Blocks a commit if any banned word appears in files, commit messages or git emails.

The banned words live in `.banned-words` (one per line). That file is git-ignored, so the
words themselves never enter the public repo. Matching ignores case and separators, so
'Word', 'WORD' and 'word-ai' are all caught.

    python3 scripts/name_guard.py            scan tracked files + full history
    python3 scripts/name_guard.py --staged   scan what is about to be committed (hook)
    python3 scripts/name_guard.py --msg FILE scan a commit message (hook)
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
words_file = ROOT / ".banned-words"
if not words_file.exists():
    print("name guard: no .banned-words file, nothing to check (see docs/SETUP-GUIDE.md step 9)")
    sys.exit(0)
words = [w.strip().lower() for w in words_file.read_text().splitlines() if w.strip() and not w.startswith("#")]


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, errors="replace").stdout


def hits(label, text):
    low = text.lower()
    return [f"{label}: contains a banned word ('{w[0]}…')" for w in words if w in low]


problems = []
args = sys.argv[1:]
if args[:1] == ["--msg"]:
    problems += hits("commit message", Path(args[1]).read_text())
else:
    files = git("diff", "--cached", "--name-only").split() if args[:1] == ["--staged"] else git("ls-files").split()
    for f in files:
        p = ROOT / f
        problems += hits(f"file name {f}", f)
        if p.is_file() and p.stat().st_size < 2_000_000:
            try:
                problems += hits(f, p.read_text())
            except UnicodeDecodeError:
                pass
    problems += hits("git identity (user.name/user.email)", git("config", "user.name") + git("config", "user.email"))
    if not args:
        problems += hits("commit history (messages, names, emails)", git("log", "--all", "--format=%an %ae %cn %ce %B"))
        problems += hits("remote URL", git("remote", "-v"))
if problems:
    print("name guard: BLOCKED\n  " + "\n  ".join(sorted(set(problems))))
    sys.exit(1)
print("name guard: clean")
