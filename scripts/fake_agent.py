"""A scripted stand-in for a real agent, used only by `python3 -m factory rehearse`.

It behaves like each role would, including two things the line must catch:
the first build is wrong (the sealed tests send it back), and the reviewer
tries to edit a file (the line throws that edit away).
"""
import json
import os
import sys
from pathlib import Path

role = os.environ.get("LOOMLINE_ROLE", "")
here = Path.cwd()
counter = here / ".loomline" / f"{role}.count"
counter.parent.mkdir(exist_ok=True)
n = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(n))

def reply(obj):
    print("Done.\n```json\n" + json.dumps(obj, indent=2) + "\n```")

if role == "analyst":
    reply({"summary": "Add greet(name).", "acceptance_criteria": [
        "greet('Ada') returns 'Hello, Ada!'", "greet('') returns 'Hello, friend!'"],
        "pages": [], "open_questions": [{"question": "Trim spaces around the name?", "options": ["yes", "no"],
        "recommended": "yes", "why": "Users paste names with spaces.", "blocking": True}]})
elif role == "architect":
    reply({"tasks": [{"id": 1, "title": "Write greet()", "area": "api", "files": ["greet.py"], "done_when": "tests pass"},
                     {"id": 2, "title": "Unit test for greet()", "area": "api", "files": ["tests/greet_unit.test.py"], "done_when": "test exists"}]})
elif role == "test_author":
    (here / "tests" / "greet_accept.test.py").write_text(
        "import sys\nsys.path.insert(0, '.')\nfrom greet import greet\n\n"
        "def test_name():\n    assert greet('Ada') == 'Hello, Ada!'\n\n"
        "def test_empty():\n    assert greet('') == 'Hello, friend!'\n")
    print("Wrote tests/greet_accept.test.py")
elif role == "builder":
    prompt = Path(sys.argv[1]).read_text()
    if "the checks failed" not in prompt:
        (here / "greet.py").write_text("def greet(name):\n    return 'Hi ' + name\n")  # wrong on purpose
    else:
        (here / "greet.py").write_text("def greet(name):\n    name = (name or '').strip()\n"
                                       "    return f'Hello, {name or \"friend\"}!'\n")
    (here / "tests" / "greet_unit.test.py").write_text(
        "import sys\nsys.path.insert(0, '.')\nfrom greet import greet\n\ndef test_returns_text():\n    assert isinstance(greet('x'), str)\n")
    print(f"Builder pass {n}")
elif role == "design_qa":
    reply({"ok": True, "issues": []})
elif role == "reviewer":
    (here / "greet.py").write_text("# the reviewer should not be able to change this\n")
    reply({"approve": True, "issues": []})
elif role == "scribe":
    with open(here / "README.md", "a") as f:
        f.write("\n## greet(name)\n\nReturns a greeting. Empty names get 'friend'.\n")
    print("README updated")
