import { describe, expect, it } from "vitest";
import { renderJournalMarkdown } from "./markdown";
import { resolveAssetUrl, validateWidgetProps } from "./widgets";

const widget = (spec: string) => renderJournalMarkdown("```widget\n" + spec + "\n```\n");

describe("widget directive", () => {
  it("leaves a slot carrying the validated props", () => {
    const { html, slots } = widget('{"name": "DiffLoupe", "props": {"leftSrc": "a.png", "rightSrc": "b.png"}}');
    expect(html).toContain('data-journal-slot="0" data-widget="DiffLoupe"');
    expect(slots).toEqual([{ kind: "widget", name: "DiffLoupe", props: { leftSrc: "a.png", rightSrc: "b.png" } }]);
  });

  it("resolves the TimelineScrubber alias", () => {
    expect(widget('{"name": "TimelineScrubber"}').slots[0]).toMatchObject({ name: "HoldTimelineSlider" });
  });

  it.each([
    ["unknown name", '{"name": "Nope"}', 'unknown widget "Nope"'],
    ["prototype name constructor", '{"name": "constructor"}', 'unknown widget "constructor"'],
    ["prototype name __proto__", '{"name": "__proto__"}', 'unknown widget "__proto__"'],
    ["prototype name toString", '{"name": "toString"}', 'unknown widget "toString"'],
    ["invalid JSON", "{name: DiffLoupe}", "invalid JSON"],
    ["non-object", '["DiffLoupe"]', "expected an object"],
    ["extra key", '{"name": "DiffLoupe", "prop": {}}', 'unknown key "prop"'],
    ["unknown prop", '{"name": "DiffLoupe", "props": {"src": "a"}}', 'unknown prop "src"'],
    ["half a pair", '{"name": "DiffLoupe", "props": {"leftSrc": "a"}}', "leftSrc and rightSrc must be given together"],
    ["empty frames", '{"name": "HoldTimelineSlider", "props": {"frames": []}}', "must be a non-empty array"],
    [
      "bbox out of range",
      '{"name": "LayerStack3D", "props": {"layers": [{"src": "a", "bbox": {"x": 0, "y": 0, "w": 2, "h": 1}}]}}',
      ".bbox .w must be a number between 0 and 1",
    ],
  ])("shows an error box for %s", (_label, spec, message) => {
    const { html, slots } = widget(spec);
    expect(slots).toEqual([]);
    expect(html).toContain('class="journal-widget-error"');
    expect(html).toContain(message.replace(/"/g, "&quot;"));
  });

  it("escapes author text in error boxes", () => {
    expect(widget('{"name": "<img onerror=x>"}').html).not.toContain("<img");
  });

  it("accepts data props for every widget", () => {
    expect(validateWidgetProps("HoldTimelineSlider", { frames: [{ src: "f.png", holdId: 1, label: "F" }] })).toBeNull();
    expect(
      validateWidgetProps("LayerStack3D", {
        layers: [{ src: "l.png", z: 10, label: "BG", bbox: { x: 0, y: 0.1, w: 1, h: 0.5 } }],
      }),
    ).toBeNull();
  });
});

describe("callout directive", () => {
  it("renders the tone, an icon slot, the title and markdown body", () => {
    const { html, slots } = renderJournalMarkdown("```callout alert Heads *up*:\nBody `code`.\n```\n");
    expect(html).toContain('<div class="article-callout alert"><div class="callout-icon" data-journal-slot="0">');
    expect(html).toContain("<strong>Heads <em>up</em>:</strong><p>Body <code>code</code>.</p>");
    expect(slots).toEqual([{ kind: "icon", name: "alert" }]);
  });

  it("rejects an unknown tone", () => {
    expect(renderJournalMarkdown("```callout warn\nx\n```\n").html).toContain('unknown tone &quot;warn&quot;');
  });
});

it("leaves ordinary fenced code alone", () => {
  expect(renderJournalMarkdown("```ts\nconst a = 1;\n```\n").html).toContain('<code class="language-ts">');
});

it("resolves relative asset paths against the site base only", () => {
  expect(resolveAssetUrl("./data/a.png")).toBe(`${import.meta.env.BASE_URL}data/a.png`);
  expect(resolveAssetUrl("https://x/a.png")).toBe("https://x/a.png");
  expect(resolveAssetUrl("/abs.png")).toBe("/abs.png");
});
