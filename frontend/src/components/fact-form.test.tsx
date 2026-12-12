import { describe, expect, it } from "vitest";
import { answerInput, draftFromQuestion, factSlug, toNewFact, type FactDraft } from "@/components/fact-form";
import type { UnresolvedQuestion } from "@/lib/types";

function question(over: Partial<UnresolvedQuestion>): UnresolvedQuestion {
  return {
    key: "q",
    label: "Question",
    type: "text",
    required: true,
    status: "missing_fact",
    reason: "",
    requested_info: "",
    fact_template: "",
    options: [],
    ...over,
  };
}

function draft(over: Partial<FactDraft>): FactDraft {
  return {
    id: "notice_period",
    kind: "notice_period",
    dataType: "text",
    description: "Your notice period",
    jurisdiction: "",
    sensitivity: "normal",
    guidance: "",
    text: "",
    bool: null,
    replaces: "",
    ...over,
  };
}

describe("factSlug", () => {
  it("follows _fact_template's slug rule", () => {
    expect(factSlug("401(k) match?")).toBe("f_401_k_match");
    expect(factSlug("  Legal right to work in Canada?  ")).toBe("legal_right_to_work_in_canada");
    expect(factSlug("???")).toBe("fact");
  });

  it("caps slugs at 40 characters without a trailing underscore", () => {
    const slug = factSlug("How many years of professional experience do you have with Kubernetes?");
    expect(slug.length).toBeLessThanOrEqual(40);
    expect(slug).toBe("how_many_years_of_professional_experienc");
    expect(factSlug(`${"a".repeat(39)} b`)).toBe("a".repeat(39));
  });
});

describe("draftFromQuestion", () => {
  it("reads id, kind and jurisdiction from the template", () => {
    const d = draftFromQuestion(
      question({
        label: "Are you authorized to work in Germany?",
        requested_info: "Whether you may work in Germany",
        fact_template:
          "- id: work_authorization_de\n  kind: work_authorization_de\n  value: ''\n  description: Whether you may work in Germany\n  jurisdiction: DE\n",
      })
    );
    expect(d).toMatchObject({
      id: "work_authorization_de",
      kind: "work_authorization_de",
      jurisdiction: "DE",
      description: "Whether you may work in Germany",
      dataType: "boolean",
      sensitivity: "legal",
      text: "",
      bool: null,
      replaces: "",
    });
  });

  it("unquotes YAML 1.1 words like 'no' and 'NO'", () => {
    const d = draftFromQuestion(
      question({ fact_template: "- id: 'no'\n  kind: 'no'\n  value: ''\n  description: x\n  jurisdiction: 'NO'\n" })
    );
    expect([d.id, d.kind, d.jurisdiction]).toEqual(["no", "no", "NO"]);
  });

  it("falls back to the label without a template", () => {
    const d = draftFromQuestion(question({ label: "Notice period (weeks)", type: "number" }));
    expect(d).toMatchObject({
      id: "notice_period_weeks",
      kind: "notice_period_weeks",
      jurisdiction: "",
      description: "Notice period (weeks)",
      dataType: "number",
      sensitivity: "normal",
    });
  });
});

describe("answerInput", () => {
  it("asks yes/no for a yes/no question without options", () => {
    expect(answerInput(question({ label: "Do you have a legal right to work in Canada without sponsorship?" }))).toBe(
      "boolean"
    );
  });

  it("asks yes/no for Yes/No options, a choice for other options", () => {
    expect(answerInput(question({ type: "radio", options: ["Yes", "No"] }))).toBe("boolean");
    expect(answerInput(question({ type: "select", options: ["Remote", "Hybrid", "On-site"] }))).toBe("choice");
  });

  it("uses the field type otherwise", () => {
    expect(answerInput(question({ type: "date", label: "Earliest start date" }))).toBe("date");
    expect(answerInput(question({ type: "number", label: "Years of Python" }))).toBe("number");
    expect(answerInput(question({ type: "textarea", label: "Why this company?" }))).toBe("text");
  });
});

describe("toNewFact", () => {
  it("is null until the question is answered", () => {
    expect(toNewFact(draft({ text: "  " }))).toBeNull();
    expect(toNewFact(draft({ dataType: "boolean", bool: null }))).toBeNull();
    expect(toNewFact(draft({ text: "4 weeks", id: " " }))).toBeNull();
  });

  it("sends a No answer as false", () => {
    expect(toNewFact(draft({ dataType: "boolean", bool: false }))?.value).toBe(false);
  });

  it("sends blank jurisdiction and replaces as null, and trims", () => {
    expect(toNewFact(draft({ text: " 4 weeks ", guidance: " not a start date " }))).toEqual({
      id: "notice_period",
      kind: "notice_period",
      data_type: "text",
      value: "4 weeks",
      description: "Your notice period",
      aliases: [],
      examples: [],
      jurisdiction: null,
      applies_to: "",
      sensitivity: "normal",
      guidance: "not a start date",
      replaces: null,
    });
  });
});
