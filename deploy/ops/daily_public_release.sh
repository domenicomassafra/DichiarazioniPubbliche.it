#!/usr/bin/env bash
# Run on MiniPC: approved projection from PostgreSQL, static build on macstudio, DP481 release.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
export PYTHONPATH="$PWD/poc" PYTHONDONTWRITEBYTECODE=1
root="$HOME/.local/share/dichiarazioni-pubbliche/host-release"
origin=http://127.0.0.1:18090
# PrivateTmp in a user unit remaps root-owned system SSH includes.
ssh_options=(-F "$HOME/.ssh/config" -o BatchMode=yes -o ConnectTimeout=10)

scratch="$(mktemp -d)"
studio=""
cleanup() {
  if [[ -n "$studio" ]]; then
    ssh "${ssh_options[@]}" macstudio "rm -r -- '$studio'" || true
  fi
  rm -r -- "$scratch"
}
trap 'cleanup' EXIT
mkdir "$scratch/build"

release() { python3 tools/dp481_minipc_release.py --root "$root" "$@"; }
verify() {
  # systemd's Type=simple reports restart before the HTTP listener is ready, and
  # curl's --retry-connrefused still gives up while the port is briefly closed:
  # wait for the health endpoint ourselves, then check the bytes it serves.
  for _ in $(seq 1 30); do
    if curl -fsS -o /dev/null --max-time 2 "$origin/api/v1/health"; then
      release verify --origin "$origin"
      return $?
    fi
    sleep 1
  done
  echo DP638_PUBLIC_RELEASE_NOT_READY >&2
  return 1
}
export_projection() {
  python3 -m dichiarazioni_pubbliche.daily_publication --output "$1" >&2
}
intake() {
  # Best effort: a feed or model failure must not stop the site from updating.
  "$HOME/.local/bin/secret" env CLIPROXYAPI_KEY_SERVIZI -- \
    python3 -m dichiarazioni_pubbliche.daily_machine >&2 \
    || echo DP638_DAILY_INTAKE_DEGRADED >&2
}

verify > "$scratch/current.json"
read -r current installed_sha < <(python3 - "$scratch/current.json" <<'PY'
import json
import sys
from pathlib import Path
current = json.loads(Path(sys.argv[1]).read_text())
print(current["release_id"], current["source_git_commit"])
PY
)
# Senza pin la corsa costruisce il commit di questo checkout (main, tenuto allineato dal timer):
# prima ricostruiva per sempre il commit installato e il sito restava indietro (#697).
sha="${DP638_RELEASE_GIT_SHA:-$(git rev-parse HEAD)}"
[[ "$sha" =~ ^[0-9a-f]{40}$ ]]
intake
export_projection "$scratch/projection"
read -r first_dataset same_projection safe_rollback < <(python3 -   "$root/releases/$current/projection/index.json" "$scratch/projection/index.json" <<'PY'
import sys
from pathlib import Path
from dichiarazioni_pubbliche.daily_projection_bundle import read_bundle

previous, next_bundle = map(lambda path: read_bundle(Path(path)), sys.argv[1:])
next_dossiers = {row["finding_id"]: row for row in next_bundle["dossiers"]}
safe = all(next_dossiers.get(row["finding_id"]) == row for row in previous["dossiers"])
print(next_bundle["dataset_sha256"], previous["dataset_sha256"] == next_bundle["dataset_sha256"], safe)
PY
)
if [[ "$sha" = "$installed_sha" && "$same_projection" = True ]]; then
  printf 'DP638_PUBLIC_RELEASE_CURRENT %s\n' "$current"
  exit 0
fi

studio_tmp="$(ssh "${ssh_options[@]}" macstudio 'mktemp -d /tmp/dp638.XXXXXXXX')"
[[ "$studio_tmp" =~ ^/tmp/dp638\.[a-zA-Z0-9]+$ ]]
studio="$studio_tmp"
scp -q "${ssh_options[@]}" "$scratch/projection/index.json" "macstudio:$studio/index.json"
ssh "${ssh_options[@]}" macstudio bash -s -- "$studio" "$sha" <<'BUILD' |
set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
export COPYFILE_DISABLE=1
stage="$1"
sha="$2"
repo="$HOME/Code/DichiarazioniPubbliche.it"
git -C "$repo" fetch -q origin main
git -C "$repo" merge-base --is-ancestor "$sha" refs/remotes/origin/main
mkdir "$stage/source"
git -C "$repo" archive "$sha" | tar -xf - -C "$stage/source"
case "$(uname -m)" in
  arm64) arm=arm64 ;;
  x86_64) arm=x64 ;;
  *) exit 1 ;;
esac
node_base=https://nodejs.org/dist/latest-v24.x
cd "$stage"
curl -fsS "$node_base/SHASUMS256.txt" |
  awk -v suffix="-darwin-$arm.tar.gz" '
    substr($2, length($2) - length(suffix) + 1) == suffix { print; count++ }
    END { exit count != 1 }
  ' > node.sha256
read -r _ node_archive < node.sha256
[[ "$node_archive" =~ ^node-v24\.[0-9]+\.[0-9]+-darwin-(arm64|x64)\.tar\.gz$ ]]
curl -fsS -o "$node_archive" "$node_base/$node_archive"
shasum -a 256 -c node.sha256 >&2
tar -xzf "$node_archive"
export PATH="$stage/${node_archive%.tar.gz}/bin:$PATH"
cd "$stage/source/web"
export DICHIARAZIONI_PUBBLICHE_PUBLIC_PROJECTION_PATH="$stage/index.json"
export DICHIARAZIONI_PUBBLICHE_BUILD_GIT_SHA="$sha"
python3.14 "$HOME/.local/share/controlcenter/resource-guard/workload_launcher.py" build -- \
  bash -c 'npm ci && npm run build' >&2
tar -C "$stage" -cf - source/poc source/db/schema.v1.sql source/config/autopublish.v1.json source/web/dist
BUILD
  tar -xf - -C "$scratch/build"

source="$scratch/build/source"
release stage --source "$source" --static "$source/web/dist" --projection "$scratch/projection" \
  --git-sha "$sha" --rights-epoch-ref "dp638-production-revalidation:$first_dataset" > "$scratch/staged.json" \
  || { cat "$scratch/staged.json" >&2; exit 1; }  # the FAIL reason is printed on stdout
candidate="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["release_id"])' < "$scratch/staged.json")"

# Publication reviews, rights and challenges may change during the build.
export_projection "$scratch/recheck"
last_dataset="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["dataset_sha256"])' < "$scratch/recheck/index.json")"
[[ "$first_dataset" = "$last_dataset" ]] || { echo DP638_PROJECTION_CHANGED_DURING_BUILD >&2; exit 1; }

release activate --release-id "$candidate" --expect-current "$current" >/dev/null
if systemctl --user restart dichiarazioni-pubbliche-web.service && verify > "$scratch/active.json"; then
  printf 'DP638_PUBLIC_RELEASE_ACTIVE %s\n' "$candidate"
  exit 0
fi
if [[ "$safe_rollback" = True ]]; then
  release activate --release-id "$current" --expect-current "$candidate" >/dev/null
  systemctl --user restart dichiarazioni-pubbliche-web.service
  verify >/dev/null
  echo DP638_PUBLIC_RELEASE_ROLLED_BACK >&2
else
  echo DP638_PUBLIC_RELEASE_VERIFY_FAILED_ROLLBACK_NOT_ELIGIBLE >&2
fi
exit 1
