import React from "react";

import { RULE_LABEL, type ChatRule, type Finding, type FindingStatus } from "../lib/chatReview";

export const FINDING_STATUS_LABEL: Record<FindingStatus, string> = {
  pass: "Passes",
  fail: "Fails",
  unassessable: "Cannot check",
};

export function ruleDescription(rule: ChatRule | undefined): string {
  if (!rule) return "Rule";
  if (rule.type === "valid_json") return RULE_LABEL[rule.type];
  return `${RULE_LABEL[rule.type]}: ${rule.value}`;
}

interface FindingsListProps {
  findings: Finding[];
  rules: ChatRule[];
}

/**
 * The check results for one reply, shared by the side panel and the web app so
 * the same saved case renders identically in both.
 *
 * Evidence is text inside `<pre>`: a pasted reply can contain Markdown, HTML or
 * code, and none of it may become markup.
 */
export const FindingsList: React.FC<FindingsListProps> = ({ findings, rules }) => {
  if (rules.length === 0) {
    return (
      <p className="muted">
        No rules yet. Add one to check the reply, or record a manual review without any.
      </p>
    );
  }
  if (findings.length === 0) {
    return <p className="muted">Paste a reply to run the rules.</p>;
  }
  return (
    <ul className="findings">
      {findings.map((finding, index) => (
        <li key={finding.ruleId} className={`finding finding--${finding.status}`}>
          <span className={`badge badge--${finding.status}`}>
            {FINDING_STATUS_LABEL[finding.status]}
          </span>
          <div className="finding__body">
            <p className="finding__rule">{ruleDescription(rules[index])}</p>
            <p className="finding__explanation">{finding.explanation}</p>
            {finding.evidence ? (
              <pre className="evidence" aria-label="Evidence">
                {finding.evidence}
              </pre>
            ) : null}
          </div>
        </li>
      ))}
    </ul>
  );
};
