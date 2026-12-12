"""Builds a toy app repo (with a local 'origin') for `python3 -m factory rehearse`."""
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ws = ROOT / "workspace"
app, origin = ws / "rehearsal-app", ws / "rehearsal-origin.git"
for d in (app, origin):
    shutil.rmtree(d, ignore_errors=True)
app.mkdir(parents=True)

(app / "README.md").write_text("# Greeter\n\nA tiny app used to rehearse the factory.\n")
(app / "PROBLEM.md").write_text("# Greet people by name\n\nAdd greet(name) in greet.py. It returns 'Hello, <name>!'.\n"
                                "An empty name returns 'Hello, friend!'.\n")
(app / "greet.py").write_text("# greeting feature goes here\n")
(app / "run_tests.py").write_text('''import glob, runpy, sys, traceback
passed = failed = 0
for f in sorted(glob.glob("tests/*.test.py")):
    ns = runpy.run_path(f)
    for name, fn in ns.items():
        if name.startswith("test_") and callable(fn):
            try:
                fn(); passed += 1
            except Exception:
                failed += 1; print(f"FAIL {f}::{name}"); traceback.print_exc()
print(f"      Tests  {failed} failed | {passed} passed ({passed + failed})" if failed else f"      Tests  {passed} passed ({passed})")
sys.exit(1 if failed else 0)
''')
(app / "tests").mkdir()
(app / "tests" / "smoke.test.py").write_text("def test_app_imports():\n    import importlib, sys\n    sys.path.insert(0, '.')\n    importlib.import_module('greet')\n")

def git(*args, cwd=app):
    subprocess.run(["git", "-c", "user.name=rehearsal", "-c", "user.email=rehearsal@example.invalid", *args],
                   cwd=cwd, check=True, capture_output=True)

subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
git("init", "-q", "-b", "main")
git("add", "-A")
git("commit", "-q", "-m", "toy app")
git("remote", "add", "origin", str(origin))
git("push", "-q", "origin", "main")
print(f"Rehearsal app ready: {app.relative_to(ROOT)}")
