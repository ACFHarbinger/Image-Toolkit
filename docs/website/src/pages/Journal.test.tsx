// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { expect, it } from "vitest";
import Journal from "./Journal";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function renderAt(path: string): HTMLElement {
  const host = document.createElement("div");
  const root = createRoot(host);
  act(() =>
    root.render(
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/journal" element={<Journal />} />
          <Route path="/journal/:articleId" element={<Journal />} />
        </Routes>
      </MemoryRouter>,
    ),
  );
  return host;
}

it("lists the markdown articles on /journal", () => {
  const el = renderAt("/journal");
  expect(el.querySelectorAll(".journal-card")).toHaveLength(2);
  expect(el.querySelector(".journal-widget-error")).toBeNull();
});

it("renders a markdown article with its widgets mounted", () => {
  const el = renderAt("/journal/lab-note-01-metric-inversion");
  expect(el.querySelector(".article-title")?.textContent).toMatch(/^Lab Note 01: Metric Inversion/);
  expect(el.querySelectorAll(".article-body h2")).toHaveLength(5);
  for (const name of ["DiffLoupe", "HoldTimelineSlider", "LayerStack3D"]) {
    expect(el.querySelector(`[data-widget="${name}"]`)?.childElementCount, name).toBeGreaterThan(0);
  }
});
