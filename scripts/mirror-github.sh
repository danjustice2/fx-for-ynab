#!/bin/sh
# Publish master to the public mirror: scripts/mirror-github.sh
# Needs GITHUB_TOKEN with contents:write on the mirror repo.
set -e
cd "$(dirname "$0")/.."
: "${GITHUB_TOKEN:?set GITHUB_TOKEN}"
askpass=$(mktemp)
trap 'rm -f "$askpass"' EXIT
cat > "$askpass" <<'EOF'
#!/bin/sh
case "$1" in
  *Username*) echo "danjustice2" ;;
  *) echo "$GITHUB_TOKEN" ;;
esac
EOF
chmod 700 "$askpass"
git remote get-url github >/dev/null 2>&1 || \
  git remote add github https://github.com/danjustice2/ratefold-for-ynab.git
GIT_ASKPASS="$askpass" git -c credential.helper= fetch -q github
GIT_ASKPASS="$askpass" git -c credential.helper= push github master:main
GIT_ASKPASS="$askpass" git -c credential.helper= push github --tags
echo "mirrored master -> github main, tags pushed"
