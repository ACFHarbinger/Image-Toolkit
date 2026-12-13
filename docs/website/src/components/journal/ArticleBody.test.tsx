// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, expect, it, vi } from "vitest";
import ArticleBody from "./ArticleBody";

// Test hooks: a DiffLoupe titled "boom" throws while rendering, and the source
// "RENDERER_BUG" makes the markdown renderer itself throw.
vi.mock("./DiffLoupe", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./DiffLoupe")>();
  return {
    ...actual,
    default: (props: import("./DiffLoupe").DiffLoupeProps) => {
      if (props.title === "boom") throw new Error("loupe exploded");
      return <actual.default {...props} />;
    },
  };
});
vi.mock("./markdown", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./markdown")>();
  return {
    ...actual,
    renderJournalMarkdown: (source: string) => {
      if (source === "RENDERER_BUG") throw new Error("renderer bug");
      return actual.renderJournalMarkdown(source);
    },
  };
});

let root: Root | null = null;
let host: HTMLElement;

beforeAll(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
});

afterEach(() => {
  act(() => root?.unmount());
  root = null;
  host?.remove();
});

function render(source: string): HTMLElement {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  act(() => root!.render(<ArticleBody source={source} />));
  return host;
}

it("mounts widget directives into their slots", () => {
  const el = render(
    "Intro\n\n```widget\n" +
      JSON.stringify({ name: "DiffLoupe", props: { title: "Loupe here", leftSrc: "l.png", rightSrc: "r.png" } }) +
      "\n```\n\n```widget\n" +
      JSON.stringify({ name: "TimelineScrubber", props: { frames: [{ src: "f1.png", holdId: "A" }] } }) +
      "\n```\n",
  );
  const loupe = el.querySelector('[data-widget="DiffLoupe"]')!;
  expect(loupe.textContent).toContain("Loupe here");
  expect([...loupe.querySelectorAll("img.diff-photo")].map((i) => i.getAttribute("src"))).toEqual(["/l.png", "/r.png"]);
  const timeline = el.querySelector('[data-widget="HoldTimelineSlider"]')!;
  expect(timeline.querySelector("img.timeline-photo")?.getAttribute("src")).toBe("/f1.png");
});

it("keeps the synthetic visuals when no data props are given", () => {
  const el = render('```widget\n{"name": "LayerStack3D"}\n```\n');
  expect(el.querySelectorAll(".layer-plane")).toHaveLength(4);
  expect(el.querySelector(".plane-photo")).toBeNull();
});

it("renders data layers for LayerStack3D", () => {
  const layers = [{ src: "bg.png", label: "BG" }, { src: "cel.png" }];
  const el = render("```widget\n" + JSON.stringify({ name: "LayerStack3D", props: { layers } }) + "\n```\n");
  expect([...el.querySelectorAll(".plane-label")].map((n) => n.textContent)).toEqual(["BG", "Layer 2"]);
});

it("shows an error box instead of mounting an unknown widget", () => {
  const el = render('```widget\n{"name": "Missing"}\n```\n');
  expect(el.querySelector(".journal-widget-error")?.textContent).toContain('unknown widget "Missing"');
  expect(el.querySelector(".journal-widget-slot")).toBeNull();
});

it("mounts callout icons", () => {
  const el = render("```callout note icon=shield Title:\nBody\n```\n");
  expect(el.querySelector(".article-callout.note .callout-icon svg")).not.toBeNull();
});

it("contains a widget that throws while rendering in an error box", () => {
  // React reports errors caught by a boundary through console.error.
  const quiet = vi.spyOn(console, "error").mockImplementation(() => {});
  try {
    const el = render(
      "Before\n\n```widget\n" +
        JSON.stringify({ name: "DiffLoupe", props: { title: "boom" } }) +
        "\n```\n\n```widget\n" +
        JSON.stringify({ name: "LayerStack3D" }) +
        "\n```\n\nAfter\n",
    );
    const box = el.querySelector('[data-widget="DiffLoupe"] .journal-widget-error');
    expect(box?.textContent).toContain("DiffLoupe failed to render (loupe exploded)");
    expect(el.querySelectorAll(".layer-plane")).toHaveLength(4);
    expect(el.textContent).toContain("After");
  } finally {
    quiet.mockRestore();
  }
});

it("shows an error box when a prototype key is used as a widget name", () => {
  const el = render('```widget\n{"name": "constructor"}\n```\n');
  expect(el.querySelector(".journal-widget-error")?.textContent).toContain('unknown widget "constructor"');
});

it("shows an error box instead of crashing when the renderer throws", () => {
  const el = render("RENDERER_BUG");
  expect(el.querySelector(".journal-widget-error")?.textContent).toContain("failed to render (renderer bug)");
});
