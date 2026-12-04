"""Compare validated daily projection data before rebuilding the public site."""
from __future__ import annotations

import json
from pathlib import Path

from dichiarazioni_pubbliche.public_schema import validate_public_bundle


def read_bundle(index: Path) -> dict:
    bundle = json.loads(index.read_text(encoding="utf-8"))
    validate_public_bundle(bundle)
    return bundle
