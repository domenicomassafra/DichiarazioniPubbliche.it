# ADR 0012 — Statement-first verdict cycle and the `phrase_verdict` field

Status: Accepted (technical choice delegated to the implementing agent by the coordinator, 12 December 2026; owner scale of 17 November 2026)
Date: 2026-12-12
Tracker: https://github.com/domenicomassafra/DichiarazioniPubbliche.it/issues/638

## Context

The daily machine (#638) has produced zero rows in `daily_verdict`. PR #687 patched
the old loop and was closed unmerged on 11 December; the owner asked for a rebuild.
The owner fixed the verdict scale on 17 November: it judges the **sentence**, not the
person, with exactly six labels and no "lie" label:

| Code | Label shown |
|---|---|
| `TRUE` | Vera |
| `MOSTLY_TRUE` | In gran parte vera |
| `MISLEADING` | Fuorviante |
| `FALSE` | Falsa |
| `NOT_VERIFIABLE` | Non verificabile |
| `CONTRADICTORY_WITH_ITSELF` | In contraddizione con sé stesso |

The canonical model does not hold this scale. `verification_run.assessment` and the
SQL check on `finding.assessment` allow `SUPPORTED`, `FACTUALLY_FALSE`,
`OUTDATED_DATA`, `INSUFFICIENT_EVIDENCE`, `UNRESOLVED`; `domain_vocabulary.py`
adds `PARTLY_TRUE` and `NOT_VERIFIABLE` but has neither `MISLEADING` nor
`CONTRADICTORY_WITH_ITSELF`. Only the private `daily_verdict` table carries the six
codes, and it hangs off `daily_statement`, not off the canonical chain.

## Decision

1. **Four stages, each fail-closed.** (1) verified Statement Candidate with SHA-256;
   (2) primary evidence collection; (3) verdict on the sentence; (4) publication or
   hold. A stage passes forward only what it verified; any failure is a HOLD with a
   reason code, and where something is missing a `coverage_need` names it.
2. **Stage 1 is a pure gate** (`statement_first_stage1.py`). It re-checks body hash,
   reproducible text hash, current rights record, exact contiguous quote at its offset
   (or unique without one) starting and ending at a sentence boundary, the full speaker
   name in the source with surname or role beside the words and no other person between,
   the speaker's role, and a date not after capture and not contradicted by a year in
   the lead-in. A FACTUAL label on explicit opinion words is held.
   Audio/video passes only with an `OFFICIAL_TRANSCRIPT` or `HUMAN_AUDIO_VERIFIED`
   transcript and a timecode, the same methods `claim_promotion` already demands;
   automatic captions are held with `coverage_need` `ORIGINAL_MEDIA`. Opinions pass
   as verified quotes but never become claim candidates and never get a truth label.
   The date of a written article is recorded with basis `SOURCE_PUBLICATION_DATE`
   until an occurrence date is extracted.
3. **`phrase_verdict` is a separate, versioned field on `finding`**, vocabulary
   `phrase-verdict-v1` with exactly the six codes above. `verification_run.assessment`
   keeps the outcome of deterministic checks. The two are never mapped onto each
   other: "In gran parte vera" is not `SUPPORTED`, "Fuorviante" is not
   `FACTUALLY_FALSE`, "In contraddizione con sé stesso" is not `UNRESOLVED`.
4. **No nearest-label conversion.** A model answer outside the vocabulary
   (`PROBABILMENTE_VERA`, `BUGIA`, lower-case variants, Italian labels in place of
   codes) is refused by schema: nothing is persisted and nothing is projected.
5. **Semantic limits.** `NOT_VERIFIABLE` only after a documented adequate search, never
   for "no source yet". `CONTRADICTORY_WITH_ITSELF` only for incompatible
   propositions inside the judged sentence; conflicting sources are a HOLD
   (`CONFLICTING_EVIDENCE`), and contradictions between different statements are a
   relation between statements.
6. **`daily_verdict` is a private bridge** during migration, never a second public
   model. The public projection reads `finding` once stage 4 is in place.

## Consequences

- A migration adds `finding.phrase_verdict` (nullable, check on the six codes) and
  `finding.phrase_verdict_version`; existing findings keep NULL. A non-NULL
  `phrase_verdict` requires the version. Before stage 3 writes it, the finding record
  version (`finding_record_version.py`) must include `phrase_verdict` and its version,
  so a review signed for one verdict cannot cover another.
- Publication rules (`config/autopublish.v1.json`, owner decision 49) are unchanged:
  one authenticated editorial review for ordinary records, 2+1 for uncertain ones.
  Stage 4 must still apply the global `publication_authorized` gate.
- Each stage ships as its own small PR with its refusal proofs; test files stay under
  the 20,000-byte limit; every new SQL query gets an independent review.
- The live read-only report of 12 December 2026 (435 daily candidates since
  7 November 2025, gate v2): 22 factual and 96 opinions pass stage 1. 62 YouTube rows
  are held as `MEDIA_TRANSCRIPT_NOT_VERIFIED` (automatic captions, no verified
  method); 225 are held for attribution (speaker not named beside the words, name
  incomplete, role missing or absent from the source) and 30 because the quote starts
  or ends mid-sentence.
- Stage 1 is a strict floor, not the editorial review. Known limits, left to the
  claim-candidate review that promotion already requires: an opinion labelled FACTUAL
  without explicit opinion words, and a role that is present in the source but wrong.
  A media quote, once a verified transcript exists, must also pass
  `claim_promotion.verify_media_quote_binding` against its segment; today no daily
  media row has a verified transcript, so none reaches that point.

## Alternatives considered

- **Map the six labels onto `finding.assessment`.** Rejected: it loses the owner's
  distinctions and mixes the deterministic check with the editorial verdict.
- **Widen `finding.assessment`.** Rejected: it changes the meaning of an existing
  public field consumed by projections and ClaimReview interop.
- **Keep `daily_verdict` as the public model.** Rejected: it would create a second
  atomic archive beside `statement_candidate → claim_candidate → atomic_claim → finding`.
- **Patch the old daily loop (PR #687).** Rejected by the owner on 11 December.
