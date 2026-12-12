#!/bin/sh
# Installs git hooks that run the name guard before every commit.
cd "$(dirname "$0")/.." || exit 1
cat > .git/hooks/pre-commit <<'HOOK'
#!/bin/sh
python3 scripts/name_guard.py --staged
HOOK
cat > .git/hooks/commit-msg <<'HOOK'
#!/bin/sh
python3 scripts/name_guard.py --msg "$1"
HOOK
chmod +x .git/hooks/pre-commit .git/hooks/commit-msg
echo "Hooks installed: every commit is checked by the name guard."
