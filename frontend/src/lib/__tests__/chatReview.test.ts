import { describe, expect, it } from "vitest";

import {
  CHAT_FIELD_MAX_BYTES,
  CHAT_MAX_RULES,
  SAMPLE_INVOICE_DRAFT,
  SAMPLE_INVOICE_FIXED_REPLY,
  applyRedactions,
  buildAttemptRequest,
  buildCaseRequest,
  changedRuleIds,
  checkReply,
  emptyDraft,
  parseReplyJson,
  summarizeFindings,
  utf8Bytes,
  validateCaseDraft,
  type ChatCaseDraft,
  type ChatRule,
  type Finding,
} from "../chatReview";

function rule(overrides: Partial<ChatRule> & Pick<ChatRule, "type">): ChatRule {
  return { rule_id: overrides.rule_id ?? "r1", value: overrides.value ?? "", ...overrides };
}

function statuses(findings: Finding[]): string[] {
  return findings.map((finding) => finding.status);
}

describe("parseReplyJson", () => {
  it("parses only the whole trimmed reply", () => {
    expect(parseReplyJson('  {"a": 1}  ')).toMatchObject({ ok: true });
    expect(parseReplyJson('Here you go:\n{"a": 1}')).toMatchObject({ ok: false });
    expect(parseReplyJson('```json\n{"a": 1}\n```')).toMatchObject({ ok: false });
  });

  it("explains a parse failure", () => {
    // The line is best-effort: engines that omit a position give no line, and
    // the panel shows the engine message instead.
    const parsed = parseReplyJson('{\n  "a": 1,\n  "b": ,\n}');
    expect(parsed.ok).toBe(false);
    if (!parsed.ok) {
      expect(parsed.message.length).toBeGreaterThan(0);
      if (parsed.line !== undefined) expect(parsed.line).toBeGreaterThanOrEqual(1);
    }
  });
});

describe("required_text", () => {
  const cases: Array<[string, string, string, boolean]> = [
    ["finds an exact literal", "Total due: $480", "Total due", true],
    ["is case-sensitive", "total due: $480", "Total due", false],
    ["finds a missing phrase", "nothing here", "Total", false],
    ["handles unicode", "Total: 480 €", "480 €", true],
    ["matches a multi-line literal", "line one\nline two", "line one\nline two", true],
  ];

  it.each(cases)("%s", (_label, reply, value, passes) => {
    const [finding] = checkReply(reply, [rule({ type: "required_text", value })]);
    expect(finding.status).toBe(passes ? "pass" : "fail");
    expect(finding.explanation).toContain(value.split("\n")[0]);
  });

  it("shows the matching line as evidence", () => {
    const [finding] = checkReply("first\nTotal due: $480\nlast", [
      rule({ type: "required_text", value: "Total due" }),
    ]);
    expect(finding.line).toBe(2);
    expect(finding.evidence).toBe("Total due: $480");
  });

  it("shows no evidence for a missing phrase", () => {
    const [finding] = checkReply("nothing here", [
      rule({ type: "required_text", value: "Total" }),
    ]);
    expect(finding.evidence).toBeUndefined();
    expect(finding.line).toBeUndefined();
  });
});

describe("valid_json", () => {
  const cases: Array<[string, string, boolean]> = [
    ["accepts an object", '{"a": 1}', true],
    ["accepts an array", "[1, 2]", true],
    ["accepts a bare number", "42", true],
    ["rejects empty text", "   ", false],
    ["rejects prose around the object", 'Sure: {"a": 1}', false],
    ["rejects a fenced block", '```json\n{"a": 1}\n```', false],
    ["rejects trailing commas", '{"a": 1,}', false],
  ];

  it.each(cases)("%s", (_label, reply, passes) => {
    const [finding] = checkReply(reply, [rule({ type: "valid_json" })]);
    expect(finding.status).toBe(passes ? "pass" : "fail");
  });

  it("describes what it parsed", () => {
    expect(checkReply('{"a": 1, "b": 2}', [rule({ type: "valid_json" })])[0].explanation).toBe(
      "Valid JSON: an object with 2 keys (a, b).",
    );
    expect(checkReply("[1, 2, 3]", [rule({ type: "valid_json" })])[0].explanation).toBe(
      "Valid JSON: an array of 3 items.",
    );
  });
});

describe("required_json_key", () => {
  const cases: Array<[string, string, string, string]> = [
    ["passes for a present key", '{"total": 480}', "total", "pass"],
    ["passes for a falsy value", '{"total": 0}', "total", "pass"],
    ["passes for null", '{"total": null}', "total", "pass"],
    ["fails for a missing key", '{"amount": 480}', "total", "fail"],
    ["is case-sensitive", '{"Total": 480}', "total", "fail"],
    ["fails for an array", '[{"total": 480}]', "total", "fail"],
    ["is unassessable for invalid JSON", "not json", "total", "unassessable"],
  ];

  it.each(cases)("%s", (_label, reply, value, expected) => {
    const [finding] = checkReply(reply, [rule({ type: "required_json_key", value })]);
    expect(finding.status).toBe(expected);
  });

  it("distinguishes invalid JSON from a missing key", () => {
    const invalid = checkReply("not json", [
      rule({ type: "required_json_key", value: "total" }),
    ])[0];
    const missing = checkReply('{"amount": 1}', [
      rule({ type: "required_json_key", value: "total" }),
    ])[0];
    expect(invalid.status).toBe("unassessable");
    expect(missing.status).toBe("fail");
    expect(invalid.explanation).not.toBe(missing.explanation);
  });

  it("lists the keys it did find", () => {
    const [finding] = checkReply('{"amount": 1, "currency": "USD"}', [
      rule({ type: "required_json_key", value: "total" }),
    ]);
    expect(finding.explanation).toContain("amount");
  });
});

describe("sample invoice", () => {
  it("has one passing and one failing rule", () => {
    const findings = checkReply(SAMPLE_INVOICE_DRAFT.reply, SAMPLE_INVOICE_DRAFT.rules);
    expect(statuses(findings)).toEqual(["pass", "fail"]);
  });

  it("passes both rules for the fixed reply", () => {
    const findings = checkReply(SAMPLE_INVOICE_FIXED_REPLY, SAMPLE_INVOICE_DRAFT.rules);
    expect(statuses(findings)).toEqual(["pass", "pass"]);
  });

  it("reports which rule changed", () => {
    const before = checkReply(SAMPLE_INVOICE_DRAFT.reply, SAMPLE_INVOICE_DRAFT.rules);
    const after = checkReply(SAMPLE_INVOICE_FIXED_REPLY, SAMPLE_INVOICE_DRAFT.rules);
    expect(changedRuleIds(before, after)).toEqual(["has-total"]);
  });

  it("is deterministic for identical input", () => {
    const first = checkReply(SAMPLE_INVOICE_DRAFT.reply, SAMPLE_INVOICE_DRAFT.rules);
    const second = checkReply(SAMPLE_INVOICE_DRAFT.reply, SAMPLE_INVOICE_DRAFT.rules);
    expect(second).toEqual(first);
  });
});

describe("summarizeFindings", () => {
  it("counts each status", () => {
    const findings = checkReply("not json", [
      rule({ rule_id: "a", type: "valid_json" }),
      rule({ rule_id: "b", type: "required_json_key", value: "total" }),
      rule({ rule_id: "c", type: "required_text", value: "json" }),
    ]);
    expect(summarizeFindings(findings)).toEqual({ pass: 1, fail: 1, unassessable: 1 });
  });
});

describe("applyRedactions", () => {
  const rules = SAMPLE_INVOICE_DRAFT.rules;
  const findings = checkReply(SAMPLE_INVOICE_DRAFT.reply, rules);

  it("keeps every check unassessable when the reply was redacted", () => {
    const limited = applyRedactions(findings, rules, [{ field: "reply", entity_types: ["email"] }]);
    expect(statuses(limited)).toEqual(["unassessable", "unassessable"]);
    expect(limited[0].evidence).toBeUndefined();
  });

  it("affects only the rule whose value was redacted", () => {
    const limited = applyRedactions(findings, rules, [
      { field: "rules[1].value", entity_types: ["email"] },
    ]);
    expect(statuses(limited)).toEqual(["pass", "unassessable"]);
  });

  it("leaves unrelated redactions alone", () => {
    const limited = applyRedactions(findings, rules, [
      { field: "note", entity_types: ["email"] },
    ]);
    expect(limited).toEqual(findings);
  });
});

describe("validateCaseDraft", () => {
  const valid = (): ChatCaseDraft => ({
    ...SAMPLE_INVOICE_DRAFT,
    disposition: "mistaken",
  });

  it("accepts the sample draft", () => {
    expect(validateCaseDraft(valid())).toEqual([]);
  });

  it("requires a prompt and a reply", () => {
    expect(validateCaseDraft({ ...valid(), prompt: "  " })).toContain("Add the prompt you sent.");
    expect(validateCaseDraft({ ...valid(), reply: "" })).toContain("Add the reply you received.");
  });

  it("requires a recorded judgement", () => {
    expect(validateCaseDraft({ ...valid(), disposition: null })).toEqual([
      "Record whether you think the answer is mistaken.",
    ]);
  });

  it("rejects an oversized field by UTF-8 bytes, not characters", () => {
    const reply = "é".repeat(CHAT_FIELD_MAX_BYTES / 2 + 1);
    expect(utf8Bytes(reply)).toBeGreaterThan(CHAT_FIELD_MAX_BYTES);
    expect(validateCaseDraft({ ...valid(), reply })).toContain(
      `The reply is larger than ${CHAT_FIELD_MAX_BYTES / 1024} KiB.`,
    );
  });

  it("rejects blank and duplicate rules", () => {
    const blank = validateCaseDraft({
      ...valid(),
      rules: [rule({ rule_id: "x", type: "required_text", value: "   " })],
    });
    expect(blank.some((error) => error.includes("needs a value"))).toBe(true);

    const duplicate = validateCaseDraft({
      ...valid(),
      rules: [
        rule({ rule_id: "same", type: "required_text", value: "a" }),
        rule({ rule_id: "same", type: "required_text", value: "b" }),
      ],
    });
    expect(duplicate).toContain('Two rules share the ID "same".');
  });

  it("rejects a value on a JSON rule", () => {
    expect(
      validateCaseDraft({
        ...valid(),
        rules: [rule({ rule_id: "x", type: "valid_json", value: "surprise" })],
      }),
    ).toContain("A JSON rule takes no value.");
  });

  it("caps the number of rules", () => {
    const rules = Array.from({ length: CHAT_MAX_RULES + 1 }, (_value, index) =>
      rule({ rule_id: `r${index}`, type: "required_text", value: "x" }),
    );
    expect(validateCaseDraft({ ...valid(), rules })).toContain(
      `A case can hold at most ${CHAT_MAX_RULES} rules.`,
    );
  });
});

describe("request bodies", () => {
  it("maps the draft onto the API contract", () => {
    const draft = { ...SAMPLE_INVOICE_DRAFT, disposition: "mistaken" as const, reference: "  " };
    expect(buildCaseRequest(draft)).toEqual({
      schema_version: 1,
      rule_engine_version: 1,
      source: "chatgpt",
      prompt: SAMPLE_INVOICE_DRAFT.prompt,
      reply: SAMPLE_INVOICE_DRAFT.reply,
      reference: null,
      rules: SAMPLE_INVOICE_DRAFT.rules,
      disposition: "mistaken",
      note: SAMPLE_INVOICE_DRAFT.note,
    });
  });

  it("omits the prompt when the same prompt was reused", () => {
    expect(
      buildAttemptRequest("reply", { prompt: "ignored", samePrompt: true, source: "gemini" }),
    ).toEqual({ reply: "reply", prompt: null, same_prompt: true, source: "gemini" });
  });

  it("keeps a revised prompt otherwise", () => {
    expect(
      buildAttemptRequest("reply", { prompt: " revised ", samePrompt: false, source: "other" }),
    ).toEqual({ reply: "reply", prompt: "revised", same_prompt: false, source: "other" });
  });
});

describe("emptyDraft", () => {
  it("starts with a JSON rule and no judgement", () => {
    const draft = emptyDraft("case-1");
    expect(draft.caseId).toBe("case-1");
    expect(draft.disposition).toBeNull();
    expect(draft.rules).toHaveLength(1);
    expect(draft.rules[0].type).toBe("valid_json");
  });

  it("generates a URL-safe identifier", () => {
    expect(emptyDraft().caseId).toMatch(/^chat-[A-Za-z0-9_-]+$/);
  });
});
