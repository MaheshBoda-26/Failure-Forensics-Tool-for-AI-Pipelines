import { humanize, stepLabel } from "./trace";

const ISSUE_LABELS = new Map([
  ["extraction_hallucination", "Details not in the document"],
  ["misclassification", "Wrong document type"],
  ["propagation_error", "Earlier result misread"],
  ["prompt_failure", "Reply did not follow instructions"],
  ["context_loss", "Important details left out"],
  ["unknown", "Problem needs review"],
  ["none", "No issues found"],
]);

export function issueLabel(value: string | null | undefined): string {
  return value ? ISSUE_LABELS.get(value) ?? humanize(value) : "—";
}

const DOCUMENT_TYPE_LABELS = new Map([
  ["contract", "Contract"],
  ["invoice", "Invoice"],
  ["report", "Report"],
  ["correspondence", "Letter or email"],
  ["mixed", "Mixed document"],
]);

export function documentTypeLabel(value: string): string {
  return DOCUMENT_TYPE_LABELS.get(value) ?? humanize(value);
}

const CHECK_LABELS = new Map([
  ["entity_grounding", "Details appear in the document"],
  ["label_grounding", "Document type matches"],
  ["label_enum", "Document type is valid"],
  ["date_regex", "Dates are readable"],
  ["context_preservation", "Summary keeps important details"],
  ["propagation", "Summary uses the identified document type"],
  ["prompt_schema", "Reply follows the expected format"],
  ["span_status", "Step finished"],
  ["financial_amounts", "Amounts match the document"],
  ["invoice_totals", "Invoice amounts add up"],
  ["contract_parties", "Summary includes the contract parties"],
  ["contract_dates", "Summary includes contract dates"],
  ["report_structure", "Summary includes the report sections"],
  ["correspondence_metadata", "Summary includes letter or email details"],
  ["mixed_consistency", "Document type is consistent"],
  ["pii_in_summary", "Summary protects private information"],
  ["pii_in_extraction", "Collected details protect private information"],
]);

export function checkLabel(value: string): string {
  const key = value.replace(/^check_/, "");
  return CHECK_LABELS.get(key) ?? humanize(key);
}

const EVIDENCE_PATTERNS: [RegExp, string][] = [
  [/^All deterministic checks passed$/, "All checks passed."],
  [/^Entity '([\s\S]*)' \([^)]*\) NOT found in document \(hallucination\)$/, '“$1” does not appear in the document.'],
  [/^Entity '([\s\S]*)' \([^)]*\) found in document(?: \(case\/whitespace normalized\))?$/, '“$1” appears in the document.'],
  [/^Entity '([\s\S]*)' \([^)]*\) fuzzy-matched in document \(ratio: [\d.]+\)$/, '“$1” is close to the wording in the document.'],
  [/^Classification matches ground truth: (.+)$/, 'The app correctly identified the document as “$1”.'],
  [/^Classification '(.*)' does not match ground truth '(.*)' \(misclassification\)$/, 'The app chose “$1”. The expected document type is “$2”.'],
  [/^Valid document type: (.+)$/, '“$1” is a document type the app recognizes.'],
  [/^Invalid document type: '([^']*)'.*$/, '“$1” is not a document type the app recognizes.'],
  [/^Date '(.*)' (?:matches YYYY-MM-DD pattern|is a well-formed non-ISO date)$/, 'The date “$1” is readable.'],
  [/^Date '(.*)' is not a recognisable date format$/, 'The app could not read “$1” as a date.'],
  [/^Summary preserves (\d+)\/(\d+) salient grounded entities$/, "The summary kept $1 of $2 important details found in the document."],
  [/^Context loss: summary preserves none of the (\d+) salient grounded entities; lost: ([\s\S]*)$/, "The summary left out all $1 important details, including $2."],
  [/^Propagation error: classification='([^']*)' but summarization uses '([^']*)' terminology[\s\S]*$/, 'The app chose “$1”, but the summary described the document as “$2”.'],
  [/^Failed to parse \w+ output.*$/, "The app could not read this step’s reply."],
  [/^Step raised an exception:[\s\S]*$/, "This step stopped before it could finish."],
  [/^Skipped: classification='([^']*)'[\s\S]*propagation cannot be judged$/, 'The app could not compare the summary with the chosen document type “$1”.'],
];

export function formatEvidence(value: string): string {
  const affected = value.match(/^([\w-]+) failure is downstream of ([\w-]+)$/);
  if (affected) {
    const [, later, earlier] = affected;
    return `The “${stepLabel(later)}” step was affected by an earlier problem in “${stepLabel(earlier)}”.`;
  }
  const missing = value.match(/^(?:Classification|Summarization|Entity \d+) missing required field '([^']*)'[^\n]*$/);
  if (missing) return `The reply left out a required detail (${humanize(missing[1])}).`;
  for (const [pattern, replacement] of EVIDENCE_PATTERNS) {
    if (pattern.test(value)) return value.replace(pattern, replacement);
  }
  return value;
}
