#!/usr/bin/env bash
# Offline test for cloudsql/setup_instance.sh with a fake `gcloud` on PATH (no cloud calls).
#   bash cloudsql/tests/test_setup_instance.sh
# Covers the review of PR #7: if set-password / create fails after the new secret version
# was stored, that version is disabled; the password never shows up in output.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
SCRIPT="$HERE/../setup_instance.sh"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"
cat > "$T/bin/gcloud" <<'EOF'
#!/usr/bin/env bash
echo "$*" | sed -E 's/--password=[^ ]+/--password=***/' >> "$FAKELOG"
case "$*" in
  "sql users list"*) [ "$USER_EXISTS" = 1 ] && echo app; exit 0 ;;
  "secrets versions list"*) [ "$SECRET_HAS_ENABLED" = 1 ] && echo "projects/p/secrets/cloudsql-app-pw/versions/2"; exit 0 ;;
  "secrets versions add"*) cat > /dev/null; echo "projects/p/secrets/cloudsql-app-pw/versions/3"; exit 0 ;;
  "sql users set-password"*|"sql users create"*)
    [ "$FAIL_USERS" = 1 ] && { echo "ERROR: simulated failure" >&2; exit 1; }; exit 0 ;;
  *) exit 0 ;;
esac
EOF
chmod +x "$T/bin/gcloud"

fails=0
run() {  # run <expected_exit> <USER_EXISTS> <SECRET_HAS_ENABLED> <FAIL_USERS>
  : > "$T/log"
  PATH="$T/bin:$PATH" FAKELOG="$T/log" GCP_PROJECT_ID=p USER_EXISTS=$2 SECRET_HAS_ENABLED=$3 FAIL_USERS=$4 \
    bash "$SCRIPT" > "$T/out" 2>&1
  rc=$?
  [ "$rc" = "$1" ] || { echo "FAIL exit $rc != $1 (case $2$3$4)"; fails=$((fails + 1)); }
}
expect() { if eval "$2"; then echo "PASS $1"; else echo "FAIL $1"; fails=$((fails + 1)); fi; }

run 1 1 0 1
expect "set-password fails -> new version disabled" 'grep -q "secrets versions disable 3" "$T/log"'
run 0 1 0 0
expect "set-password ok -> nothing disabled" '! grep -q "versions disable" "$T/log"'
run 1 0 0 1
expect "create fails -> new version disabled" 'grep -q "secrets versions disable 3" "$T/log"'
run 0 1 1 0
expect "user + enabled secret exist -> no secret write" '! grep -qE "versions add|set-password|users create" "$T/log"'
expect "password never printed" '! grep -qE "password=[A-Za-z0-9_-]{20,}" "$T/log" "$T/out"'

[ "$fails" = 0 ] && echo "ALL PASS" || { echo "$fails FAILED"; exit 1; }
