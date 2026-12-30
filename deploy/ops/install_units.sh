#!/usr/bin/env bash
# Install the versioned user units and put the Dichiarazioni Pubbliche timers
# in the state this repository declares (DP-638 consolidation, 11/12/2026).
#
# Copying the files is not installation: on 10/12 the units reached ~/Code, but
# only public-release and edge-guard were enabled. Nobody enabled health, so the
# Healthchecks check created by the first manual run went DOWN 25 hours later.
#
# Usage, on the MiniPC consumer:
#   deploy/ops/install_units.sh
#
# What it does:
#   1. copies deploy/systemd/* into ~/.config/systemd/user/, only when the bytes
#      differ, then daemon-reload;
#   2. enables health (every 15 minutes) and public-release (12:00 daily);
#   3. disables source-poll, source-poll-daily and worker: since DP-638 the
#      12:00 run performs discovery, capture, verdicts and publication, and the
#      PostgreSQL queue has no active producer;
#   4. imposes period 20 minutes and grace 5 minutes on the Healthchecks check;
#   5. reads every state back, including the next scheduled event, and exits
#      non-zero on the first mismatch. "active" alone is not enough: a timer can
#      be active with no next elapse and never fire again.
#
# Not covered here: dichiarazioni-pubbliche-web.service and
# dichiarazioni-pubbliche-edge-guard.* are managed by chezmoi and by the release
# procedure, not by this install step.
#
# The Healthchecks write key comes from the local secret catalogue, so it never
# appears in argv or in a repository file.

set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
units="$repo/deploy/systemd"
target="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

attivi=(
  dichiarazioni-pubbliche-health
  dichiarazioni-pubbliche-public-release
)
spenti=(
  dichiarazioni-pubbliche-source-poll
  dichiarazioni-pubbliche-source-poll-daily
  dichiarazioni-pubbliche-worker
)

umask 022
mkdir -p "$target"

ricala=0
for unit in "$units"/*.service "$units"/*.timer; do
  [[ ${unit##*/} == dichiarazioni-pubbliche-web.service ]] && continue
  destinazione="$target/$(basename "$unit")"
  if cmp -s "$unit" "$destinazione"; then
    continue
  fi
  install -m 0644 "$unit" "$destinazione"
  ricala=1
done
# A reload is not free: it resets the timestamps an OnUnitActiveSec timer needs.
if [[ "$ricala" -eq 1 ]]; then
  systemctl --user daemon-reload
fi

for nome in "${attivi[@]}"; do
  # enable + restart, not enable --now: a timer that is already active keeps its
  # old, possibly empty, schedule across a reload. Restarting the timer re-arms
  # it and never touches a running service.
  systemctl --user enable "$nome.timer"
  systemctl --user restart "$nome.timer"
done
for nome in "${spenti[@]}"; do
  systemctl --user disable --now "$nome.timer"
done

secret env HEALTHCHECKS_API_KEY -- \
  python3 "$repo/deploy/ops/healthcheck_setup.py"

esiti=0

prossimo_evento() {
  # Print the next scheduled event of a timer, or nothing when it has none.
  # A calendar timer reports it in NextElapseUSecRealtime; a monotonic one in
  # NextElapseUSecMonotonic ("0" for calendar, "infinity" when unarmed).
  local mono real
  mono="$(systemctl --user show "$1.timer" -p NextElapseUSecMonotonic --value)"
  real="$(systemctl --user show "$1.timer" -p NextElapseUSecRealtime --value)"
  if [[ -n "$real" ]]; then
    printf '%s' "$real"
    return 0
  fi
  if [[ -n "$mono" && "$mono" != 0 && "$mono" != infinity ]]; then
    printf 'monotono %s' "$mono"
    return 0
  fi
  return 1
}

printf '%-52s %-10s %-8s %s\n' unita abilitata attiva prossimo_evento
for nome in "${attivi[@]}"; do
  abilitata="$(systemctl --user is-enabled "$nome.timer" 2>&1 || true)"
  attiva="$(systemctl --user is-active "$nome.timer" 2>&1 || true)"
  prossimo="$(prossimo_evento "$nome" || true)"
  printf '%-52s %-10s %-8s %s\n' "$nome.timer" "$abilitata" "$attiva" "${prossimo:-(nessuno)}"
  [[ "$abilitata" == enabled && "$attiva" == active && -n "$prossimo" ]] || esiti=1
done
for nome in "${spenti[@]}"; do
  abilitata="$(systemctl --user is-enabled "$nome.timer" 2>&1 || true)"
  attiva="$(systemctl --user is-active "$nome.timer" 2>&1 || true)"
  printf '%-52s %-10s %-8s %s\n' "$nome.timer" "$abilitata" "$attiva" "-"
  [[ "$abilitata" == disabled && "$attiva" == inactive ]] || esiti=1
done

if [[ "$esiti" -ne 0 ]]; then
  echo "stato dei timer diverso da quello dichiarato" >&2
  exit 1
fi
