import type { ChatRule, ChatRuleType } from "../../src/lib/chatReview";
import { CHAT_MAX_RULES, RULE_LABEL } from "../../src/lib/chatReview";

const ADD_ORDER: ChatRuleType[] = ["required_text", "valid_json", "required_json_key"];

function newRuleId(): string {
  const random =
    typeof crypto !== "undefined" && "randomUUID" in crypto
      ? crypto.randomUUID().replace(/-/g, "")
      : Math.random().toString(36).slice(2);
  return `rule-${random.slice(0, 12)}`;
}

interface RulesEditorProps {
  rules: ChatRule[];
  onChange: (rules: ChatRule[]) => void;
}

/**
 * Declare what the reply was supposed to contain.
 *
 * `valid_json` takes no value, so its value input is hidden rather than shown
 * empty — a blank field the user is told not to fill is a worse instruction
 * than no field.
 */
export function RulesEditor({ rules, onChange }: RulesEditorProps) {
  const update = (index: number, patch: Partial<ChatRule>) => {
    onChange(rules.map((rule, position) => (position === index ? { ...rule, ...patch } : rule)));
  };

  const add = (type: ChatRuleType) => {
    if (rules.length >= CHAT_MAX_RULES) return;
    onChange([...rules, { rule_id: newRuleId(), type, value: "" }]);
  };

  return (
    <div className="rules">
      <div className="rules__header">
        <h3>What the reply must contain</h3>
        <span className="muted">{rules.length}/{CHAT_MAX_RULES}</span>
      </div>
      {rules.length === 0 ? (
        <p className="muted">No rules. You can still record a manual judgement.</p>
      ) : (
        <ul className="rules__list">
          {rules.map((rule, index) => (
            <li key={rule.rule_id} className="rule">
              <select
                aria-label={`Rule ${index + 1} type`}
                value={rule.type}
                onChange={(event) =>
                  update(index, {
                    type: event.target.value as ChatRuleType,
                    value: event.target.value === "valid_json" ? "" : rule.value,
                  })
                }
              >
                {ADD_ORDER.map((type) => (
                  <option key={type} value={type}>
                    {RULE_LABEL[type]}
                  </option>
                ))}
              </select>
              {rule.type === "valid_json" ? (
                <span className="rule__note muted">The whole reply must parse as JSON.</span>
              ) : (
                <input
                  aria-label={`Rule ${index + 1} value`}
                  value={rule.value}
                  placeholder={rule.type === "required_text" ? "Exact text" : "Key name"}
                  onChange={(event) => update(index, { value: event.target.value })}
                />
              )}
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                aria-label={`Remove rule ${index + 1}`}
                onClick={() => onChange(rules.filter((_rule, position) => position !== index))}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="rules__add">
        {ADD_ORDER.map((type) => (
          <button
            key={type}
            type="button"
            className="btn btn--sm"
            disabled={rules.length >= CHAT_MAX_RULES}
            onClick={() => add(type)}
          >
            + {RULE_LABEL[type]}
          </button>
        ))}
      </div>
    </div>
  );
}
