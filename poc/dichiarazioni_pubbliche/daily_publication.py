"""Export only dossiers that pass current production and daily editorial gates."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .daily_auto_editor import project_daily_dossiers
from .public_projection import ProductionPublicProjectionStore, build_public_projection, write_public_bundle
from .publication_order import publication_ordered
from .public_schema import projection_dataset_sha256, validate_public_bundle


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DICHIARAZIONI_PUBBLICHE_DATABASE_URL"))
    parser.add_argument("--reviewer-authority-root", type=Path,
                        default=os.environ.get("DICHIARAZIONI_PUBBLICHE_REVIEWER_AUTHORITY_ROOT"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    bundle = build_public_projection(ProductionPublicProjectionStore(
        args.database_url, reviewer_authority_root=args.reviewer_authority_root,
    ))
    bundle["dossiers"].extend(project_daily_dossiers(args.database_url, args.reviewer_authority_root))
    bundle["dossiers"] = publication_ordered(bundle["dossiers"])
    bundle["dossier_count"] = len(bundle["dossiers"])
    bundle["dataset_sha256"] = projection_dataset_sha256(bundle)
    write_public_bundle(args.output, validate_public_bundle(bundle))
    print(json.dumps({key: bundle[key] for key in ("dossier_count", "dataset_sha256")}))


if __name__ == "__main__":
    main()
