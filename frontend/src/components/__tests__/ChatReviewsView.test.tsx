import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ChatCaseDetail } from "../../api/types";
import { ChatReviewsView } from "../ChatReviewsView";

const SAVED_CASE: ChatCaseDetail = {
  case_id: "case-1",
  tenant_id: "acme",
  schema_version: 1,
  rule_engine_version: 1,
  source: "chatgpt",
  prompt: "Return the invoice as JSON with a total key.",
  reply: '{"amount": 480, "currency": "USD"}',
  reference: "Total due: $480.00",
  rules: [
    { rule_id: "json", type: "valid_json", value: "" },
    { rule_id: "total", type: "required_json_key", value: "total" },
  ],
  disposition: "mistaken",
  note: "The amount is under `amount`.",
  redactions: [],
  created_at: new Date().toISOString(),
  attempts: [
    {
      attempt_id: "attempt-1",
      case_id: "case-1",
      tenant_id: "acme",
      reply: '{"total": 480, "currency": "USD"}',
      prompt: null,
      same_prompt: true,
      source: "gemini",
      redactions: [],
      created_at: new Date().toISOString(),
    },
  ],
};

const apiMock = vi.hoisted(() => ({
  getChatCases: vi.fn(),
  getChatCase: vi.fn(),
  addChatAttempt: vi.fn(),
  deleteChatCase: vi.fn(),
}));

vi.mock("../../api/client", async () => {
  const actual = await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return { ...actual, api: { ...actual.api, ...apiMock } };
});

beforeEach(() => {
  Object.values(apiMock).forEach((fn) => fn.mockReset());
});

describe("ChatReviewsView", () => {
  it("explains how to turn the feature on when the workspace has it off", () => {
    render(
      <ChatReviewsView enabled={false} requestedCaseId={null} onOpenCase={vi.fn()} onBack={vi.fn()} />,
    );

    expect(screen.getByText("Chat reviews are off")).toBeTruthy();
    expect(screen.getByText(/CHAT_REVIEWS_ENABLED=true/)).toBeTruthy();
    expect(apiMock.getChatCases).not.toHaveBeenCalled();
  });

  it("lists saved cases and opens one", async () => {
    apiMock.getChatCases.mockResolvedValue([
      {
        case_id: "case-1",
        tenant_id: "acme",
        source: "chatgpt",
        disposition: "mistaken",
        prompt_excerpt: "Return the invoice as JSON with a total key.",
        rule_count: 2,
        redaction_count: 0,
        created_at: SAVED_CASE.created_at,
      },
    ]);
    const onOpenCase = vi.fn();
    const user = userEvent.setup();
    render(
      <ChatReviewsView enabled requestedCaseId={null} onOpenCase={onOpenCase} onBack={vi.fn()} />,
    );

    await screen.findByText("Return the invoice as JSON with a total key.");
    await user.click(screen.getByRole("button", { name: /Return the invoice/ }));

    expect(onOpenCase).toHaveBeenCalledWith("case-1");
  });

  it("shows the saved evidence, findings, and comparisons", async () => {
    apiMock.getChatCase.mockResolvedValue(SAVED_CASE);
    render(
      <ChatReviewsView enabled requestedCaseId="case-1" onOpenCase={vi.fn()} onBack={vi.fn()} />,
    );

    await screen.findByText(/has no top-level key "total"/);
    expect(screen.getByText("The amount is under `amount`.")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Reply 2" })).toBeTruthy();
    expect(screen.getAllByText("Fails")).toHaveLength(1);
    expect(screen.getAllByText("Passes")).toHaveLength(3);
  });

  it("marks affected checks unassessable when the workspace redacted the reply", async () => {
    apiMock.getChatCase.mockResolvedValue({
      ...SAVED_CASE,
      reply: '{"amount": 480, "contact": "███"}',
      redactions: [{ field: "reply", entity_types: ["email"] }],
      attempts: [],
    });
    render(
      <ChatReviewsView enabled requestedCaseId="case-1" onOpenCase={vi.fn()} onBack={vi.fn()} />,
    );

    await screen.findByText(/This workspace redacted reply/);
    expect(screen.getAllByText("Cannot check")).toHaveLength(2);
    expect(screen.queryByText("Fails")).toBeNull();
  });

  it("adds a comparison and reloads the case", async () => {
    apiMock.getChatCase.mockResolvedValue(SAVED_CASE);
    apiMock.addChatAttempt.mockResolvedValue({});
    const user = userEvent.setup();
    render(
      <ChatReviewsView enabled requestedCaseId="case-1" onOpenCase={vi.fn()} onBack={vi.fn()} />,
    );

    await screen.findByRole("heading", { name: "Check another reply" });
    await user.click(screen.getByLabelText("Reply"));
    await user.paste('{"total": 480}');
    await user.click(screen.getByRole("button", { name: "Add comparison" }));

    await waitFor(() => expect(apiMock.addChatAttempt).toHaveBeenCalledTimes(1));
    expect(apiMock.addChatAttempt.mock.calls[0][0]).toBe("case-1");
    expect(apiMock.addChatAttempt.mock.calls[0][2]).toMatchObject({
      reply: '{"total": 480}',
      same_prompt: true,
    });
    expect(await screen.findByText("Comparison saved.")).toBeTruthy();
  });

  it("deletes a case and returns to the list", async () => {
    apiMock.getChatCase.mockResolvedValue(SAVED_CASE);
    apiMock.deleteChatCase.mockResolvedValue({ deleted: true });
    apiMock.getChatCases.mockResolvedValue([]);
    const onBack = vi.fn();
    const user = userEvent.setup();
    render(
      <ChatReviewsView enabled requestedCaseId="case-1" onOpenCase={vi.fn()} onBack={onBack} />,
    );

    await user.click(await screen.findByRole("button", { name: "Delete case" }));

    await waitFor(() => expect(apiMock.deleteChatCase).toHaveBeenCalledWith("case-1"));
    expect(onBack).toHaveBeenCalled();
  });

  it("explains a missing case instead of showing an empty page", async () => {
    const { HttpError } = await import("../../api/client");
    apiMock.getChatCase.mockRejectedValue(new HttpError(404, "not found"));
    render(
      <ChatReviewsView enabled requestedCaseId="case-1" onOpenCase={vi.fn()} onBack={vi.fn()} />,
    );

    expect((await screen.findByRole("alert")).textContent).toContain("not available");
  });
});
