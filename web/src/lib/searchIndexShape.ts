import type { PublicSearchIndex, PublicSearchRecord, SearchRecordKind } from "./searchIndex.ts";
import { publicIdSlug } from "./format.ts";

const INDEX_FIELDS = new Set([
  "schema_version", "projection_schema_version", "projection_sha256",
  "generated_at", "index_sha256", "records",
]);
const RECORD_FIELDS = new Set([
  "id", "kind", "title", "subtitle", "published_at", "assessment", "publication_status", "route",
  "has_corrections", "has_rights_of_reply", "wording_type",
  "source_wording_type", "direct_quote_eligible", "primary_terms",
  "secondary_terms", "person_id", "topic_ids",
]);
const KINDS = new Set(["finding", "statement", "content", "person", "topic"]);
const ASSESSMENTS = new Set([
  "SUPPORTED", "FACTUALLY_FALSE", "OUTDATED_DATA", "OPINION", "NOT_VERIFIABLE", "PARTLY_TRUE",
  "INSUFFICIENT_EVIDENCE", "UNRESOLVED",
]);
const PUBLIC_FINDING_STATUSES = new Set(["PUBLISH", "DISPUTED", "CORRECTED", "RETRACTED"]);

function isDisplaySafeRecord(value: unknown): value is PublicSearchRecord {
  if (!value || typeof value !== "object" || Array.isArray(value) ||
      Object.keys(value).some((field) => !RECORD_FIELDS.has(field))) return false;
  const record = value as Partial<PublicSearchRecord>;
  return KINDS.has(String(record.kind)) &&
    typeof record.id === "string" && record.id.trim().length > 0 &&
    typeof record.title === "string" && record.title.trim().length > 0 &&
    typeof record.subtitle === "string" &&
    typeof record.route === "string" &&
    (record.published_at === null ||
      (typeof record.published_at === "string" &&
       Number.isFinite(Date.parse(record.published_at)))) &&
    typeof record.has_corrections === "boolean" &&
    typeof record.has_rights_of_reply === "boolean" &&
    record.direct_quote_eligible === false &&
    (record.kind === "finding"
      ? record.wording_type === "PARAPHRASE"
      : record.wording_type === null) &&
    (record.kind === "finding"
      ? PUBLIC_FINDING_STATUSES.has(String(record.publication_status)) &&
        (record.publication_status === "RETRACTED"
          ? record.assessment === null && record.subtitle.startsWith("Valutazione ritirata · ")
          : typeof record.assessment === "string" && ASSESSMENTS.has(record.assessment) &&
            !record.subtitle.startsWith("Valutazione ritirata · "))
      : record.assessment === null && record.publication_status === undefined) &&
    (record.source_wording_type === null ||
      record.source_wording_type === "VERBATIM_ORIGINAL" ||
      record.source_wording_type === "REPORTED_QUOTE") &&
    (record.kind === "finding" || record.source_wording_type === null) &&
    Array.isArray(record.primary_terms) &&
    record.primary_terms.every((term) => typeof term === "string") &&
    Array.isArray(record.secondary_terms) &&
    record.secondary_terms.every((term) => typeof term === "string");
}

/** A self-hash proves equality of bytes, not that display data are well typed
 * or that a public index contains only deliberately projected fields.
 */
export function assertSearchIndexShape(index: PublicSearchIndex): void {
  if (!Object.keys(index).every((field) => INDEX_FIELDS.has(field)) ||
      typeof index.generated_at !== "string" ||
      !Number.isFinite(Date.parse(index.generated_at))) {
    throw new Error("SEARCH_INDEX_INCOMPATIBLE");
  }
  if (!index.records.every(isDisplaySafeRecord)) {
    throw new Error("SEARCH_INDEX_RECORD_INVALID");
  }
}

const ROUTE_BY_KIND: Record<SearchRecordKind, RegExp> = {
  finding: /^\/dichiarazioni\/[a-z0-9]+(?:-[a-z0-9]+)*\/$/,
  statement: /^\/dichiarazioni\/[a-z0-9]+(?:-[a-z0-9]+)*\/$/,
  person: /^\/persone\/[a-z0-9]+(?:-[a-z0-9]+)*\/$/,
  topic: /^\/temi\/[a-z0-9]+(?:-[a-z0-9]+)*\/$/,
  content: /^\/contenuti\/[a-z0-9]+(?:-[a-z0-9]+)*\/$/,
};

export function hasCanonicalSearchRoute(record: PublicSearchRecord): boolean {
  if (!KINDS.has(record.kind) || typeof record.route !== "string") return false;
  if (!ROUTE_BY_KIND[record.kind].test(record.route)) return false;
  // Stable Person/Finding routes cannot be rebound by a self-hashed asset.
  return (record.kind !== "person" && record.kind !== "finding" && record.kind !== "statement") ||
    record.route === (record.kind === "person"
      ? "/persone/" + publicIdSlug(record.id) + "/"
      : "/dichiarazioni/" + publicIdSlug(record.id) + "/");
}
