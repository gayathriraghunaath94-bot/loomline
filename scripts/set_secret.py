"""Put a secret into .env without showing it on screen or in shell history.

    python3 scripts/set_secret.py LLM_API_KEY
    python3 scripts/set_secret.py GITHUB_TOKEN
    python3 scripts/set_secret.py FLOOR_TOKEN

Paste the value when asked (nothing is shown while you paste) and press Enter.
"""
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALLOWED = {"LLM_BASE_URL", "LLM_API_KEY", "FLOOR_URL", "FLOOR_TOKEN", "GITHUB_TOKEN"}

if len(sys.argv) != 2 or sys.argv[1] not in ALLOWED:
    sys.exit(f"usage: python3 scripts/set_secret.py <{'|'.join(sorted(ALLOWED))}>")
name = sys.argv[1]
env = ROOT / ".env"
if not env.exists():
    env.write_text((ROOT / ".env.example").read_text())

value = getpass.getpass(f"Paste {name} and press Enter (it stays hidden): ").strip().strip('"').strip("'")
if not value or any(c.isspace() for c in value):
    sys.exit("Nothing saved: the value was empty or had spaces in it. Copy it again and retry.")

lines, found = [], False
for line in env.read_text().splitlines():
    if line.startswith(f"{name}="):
        line, found = f"{name}={value}", True
    lines.append(line)
if not found:
    lines.append(f"{name}={value}")
env.write_text("\n".join(lines) + "\n")
env.chmod(0o600)  # only your user can read it
print(f"Saved {name} in .env ({len(value)} characters, starts with {value[:6]}...)")
