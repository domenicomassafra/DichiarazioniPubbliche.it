#!/usr/bin/env python3
"""Impose the declared Healthchecks settings on the runtime health digest check.

`hc-ok@` pings with `?create=1`, so the check is born with the Healthchecks
defaults: period one day, grace one hour. The digest runs every 15 minutes, so a
stopped timer stayed invisible for 25 hours before 11/12/2026. This step sets a
period of 20 minutes and a grace of 5 minutes, plus the readable name, and reads
the values back.

Run on the MiniPC consumer, with the write key from the local secret catalogue:

    secret env HEALTHCHECKS_API_KEY -- python3 deploy/ops/healthcheck_setup.py

Idempotent: exits 0 with `"cambiato": []` when the check already matches. A
missing check is an error, not a creation: the first automatic ping creates it,
so the timer has to run first.

Environment:
    HEALTHCHECKS_API_KEY  write key (required)
    HEALTHCHECKS_URL      Management API base (default: the MiniPC Serve address)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Protocol, TypedDict

DEFAULT_URL = "https://minipc.garibaldi-atlas.ts.net:25443"


class Spec(TypedDict):
    slug: str
    name: str
    timeout: int
    grace: int


# Period 20 minutes > the 15-minute timer, so one missed run is tolerated; grace
# 5 minutes means a stopped digest alerts within ~25 minutes.
SPEC: Spec = {
    "slug": "dichiarazioni-pubbliche-health",
    "name": "MiniPC · Salute di Dichiarazioni Pubbliche · ogni 15 minuti",
    "timeout": 20 * 60,
    "grace": 5 * 60,
}
FIELDS = ("name", "timeout", "grace")


class Api(Protocol):
    def by_slug(self, slug: str) -> dict | None: ...

    def patch(self, uuid: str, payload: dict) -> dict: ...


class Healthchecks:
    """Minimal Management API v3 client: find by slug, patch, read back."""

    def __init__(self, base_url: str, api_key: str, opener=None):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self._open = opener or urllib.request.urlopen

    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=body,
            method=method,
            headers={"X-Api-Key": self.api_key, "Content-Type": "application/json"},
        )
        try:
            with self._open(request, timeout=20) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise SystemExit(
                f"Healthchecks ha risposto {exc.code} a {method} {path}: "
                "chiave senza permesso di scrittura o controllo inesistente"
            ) from None
        return json.loads(raw) if raw else {}

    def by_slug(self, slug: str) -> dict | None:
        query = urllib.parse.urlencode({"slug": slug})
        checks = self._request("GET", f"/api/v3/checks/?{query}").get("checks") or []
        if len(checks) > 1:
            raise SystemExit(f"più controlli con slug {slug}: risolverli a mano")
        return checks[0] if checks else None

    def patch(self, uuid: str, payload: dict) -> dict:
        # Management API v3 updates a check with POST on its UUID; PUT and
        # PATCH answer 405 (hc/api/urls.py: single()).
        return self._request("POST", f"/api/v3/checks/{uuid}", payload)


def differences(check: dict, spec: Spec) -> dict:
    """Return only the declared fields that differ from the live check."""
    return {field: spec[field] for field in FIELDS if check.get(field) != spec[field]}


def ensure(api: Api, spec: Spec = SPEC) -> tuple[dict, list[str]]:
    check = api.by_slug(spec["slug"])
    if check is None:
        raise SystemExit(
            f"controllo {spec['slug']} assente: avviare prima il timer "
            "(il primo ping lo crea), poi ripetere"
        )
    changes = differences(check, spec)
    if changes:
        api.patch(check["uuid"], changes)
        updated = api.by_slug(spec["slug"])
        if updated is None:
            raise SystemExit(f"controllo {spec['slug']} sparito dopo la scrittura")
        check = updated
        remaining = differences(check, spec)
        if remaining:
            raise SystemExit(f"lettura di controllo non allineata: {sorted(remaining)}")
    return check, sorted(changes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("HEALTHCHECKS_URL", DEFAULT_URL))
    args = parser.parse_args(argv)
    api_key = os.environ.get("HEALTHCHECKS_API_KEY")
    if not api_key:
        raise SystemExit("HEALTHCHECKS_API_KEY assente: usare secret env")

    check, changes = ensure(Healthchecks(args.url, api_key))
    print(json.dumps({
        "slug": check["slug"],
        "name": check["name"],
        "timeout": check["timeout"],
        "grace": check["grace"],
        "status": check["status"],
        "last_ping": check["last_ping"],
        "cambiato": changes,
    }, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
