# Dichiarazioni Pubbliche web frontend

This directory contains the real public frontend plus shared design/Studio prototype
foundations for Dichiarazioni Pubbliche.

## Architecture

- **Astro 7**, static output by default;
- React is used only for bounded interactive islands (Explore filtering, Content
  selection, and the development/fixture-only Studio preview);
- fonts are self-hosted from npm packages;
- the public frontend consumes the fail-closed `dichiarazioni-pubbliche-public-v2`
  projection and may consume a separately pinned, independently authorized Person v3
  release bundle;
- there are no LLM calls, provider calls, database credentials, or operational-table reads
  in the public request path.

This matches the repository architecture: public HTML is pre-rendered from an approved
projection and can be served from a static host/CDN.

## Development

```bash
cd web
npm ci
npm run check
npm run dev
```

Development does not silently fall back to synthetic data. To use
`src/data/demo-projection.json`, opt in explicitly with
`DICHIARAZIONI_PUBBLICHE_ALLOW_DEMO_PROJECTION=1`. The fixture contains fictional content only.

## Build from an explicit public projection

Generate or provide an `index.json` produced by
`dichiarazioni_pubbliche.public_projection.write_public_bundle`, then:

```bash
cd web
DICHIARAZIONI_PUBBLICHE_PUBLIC_PROJECTION_PATH=/absolute/path/to/index.json npm run build
```

The build fails closed when `DICHIARAZIONI_PUBBLICHE_PUBLIC_PROJECTION_PATH` is missing. Synthetic
demo data is available only for an explicit local demo build:

```bash
DICHIARAZIONI_PUBBLICHE_ALLOW_DEMO_PROJECTION=1 npm run build
```

Do not set `DICHIARAZIONI_PUBBLICHE_ALLOW_DEMO_PROJECTION=1` in a deployed/public build.
Configured public builds reject the repository's known demo record IDs and dataset
fingerprint even when the fixture is copied under another filename. When demo mode
is explicitly enabled, the generated pages and sitemap remain non-indexable.
All public builds validate the dossier count and fingerprint, including older v2
projections without a first-class Content collection.
Run `npm run check:projection-boundary` for isolated regression builds of both cases
and an intentionally empty public projection shape. This test fixture is not
editorially approved content and must never be deployed.
On a host with Chrome installed, `npm run check:browser:isolated` additionally
reuses the two isolated build outputs for keyboard, accessibility-tree, phone,
reduced-motion and actual 200%-browser-zoom checks. This local test does not
assert that any mock statement was approved for publication.
Public builds exclude the Studio route and discard otherwise-unreferenced
Studio hydration chunks; the independent informational-preview audit verifies
that no private Studio JS is shipped.

The build fails closed when:

- `schema_version` is not `dichiarazioni-pubbliche-public-v2`;
- `dossiers` is not an array;
- the projection does not explicitly set `methodology.aggregate_person_score` to `false`.

This guard is not a replacement for backend publication gates. It prevents the frontend
from silently accepting a different read-model contract.

## Current implementation routes

Canonical route families:

- `/` — Home;
- `/esplora/` — public search/filter interface;
- `/dichiarazioni/{slug}/` — Statement;
- `/persone/{slug}/` — Person;
- `/temi/{slug}/` — Topic;
- `/contenuti/{slug}/` — Content;
- `/tracce/{id}/` — Trace;
- `/metodo/`, `/correzioni/`, `/dati/`, `/progetto/`, `/privacy/`, `/segnalazioni/`
  — utility pages.

The canonical route families are implemented in the current frontend. DP-422 remains
IN PROGRESS for final route-set and redirect acceptance; these compatibility routes
remain available for older inbound links while its remaining acceptance criteria are open:

- `/fact-check/{slug}/` — legacy Statement path; canonical path is `/dichiarazioni/{slug}/`;
- `/record/{slug}/` and `/record/person/{id}/` — legacy Person paths; canonical path is `/persone/{slug}/`;
- `/contents/{id}/` — legacy Content path; canonical path is `/contenuti/{slug}/`;
- `/compare/{id}/` — legacy Trace path; canonical path is `/tracce/{id}/`.

The ContentAudit fixture in `src/data/content-audit.ts` is demo-only and no page route
serves it; the public `/contenuti/{slug}/` route renders only approved projection data.
The Studio route source exists for development and explicit fixture-only builds.
`src/pages/studio/[workspace]/index.astro` emits no public pages unless
`DICHIARAZIONI_PUBBLICHE_STUDIO_FIXTURE_ONLY=1` is set; never enable that flag in
production.

## Design authority

Visual implementation follows:

1. `PRODUCT.md`;
2. `docs/35-public-product-architecture-v3.md`;
3. `DESIGN.md`;
4. `docs/ux/design-source-registry-v1.md`.

`docs/32-public-ux-architecture-v2.md` and older generated reference images are retained
as design history, not implementation authority. The maintained v3 visual mockups live in
`prototypes/final-hybrid/`.
