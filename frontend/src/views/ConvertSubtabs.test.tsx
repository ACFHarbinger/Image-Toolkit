import { invoke } from "@tauri-apps/api/core";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { SamplerPanel } from "./ConvertSubtabs";

afterEach(() => {
  cleanup();
  vi.mocked(invoke).mockReset();
});

interface ListedAlgorithm {
  id: string;
  content: string;
  kind: string;
  available: boolean;
  reason: string;
  containers?: string[];
}

const CLASSICAL: ListedAlgorithm[] = [
  { id: "lanczos", content: "any", kind: "classical", available: true, reason: "", containers: ["gif", "still"] },
  { id: "bicubic", content: "any", kind: "classical", available: true, reason: "", containers: ["gif", "still"] },
  { id: "bilinear", content: "any", kind: "classical", available: true, reason: "", containers: ["gif", "still"] },
  { id: "nearest", content: "any", kind: "classical", available: true, reason: "", containers: ["gif", "still"] },
];

function mockCatalog(algorithms: ListedAlgorithm[] = CLASSICAL, policy = "on_demand") {
  let weightsPolicy = policy;
  vi.mocked(invoke).mockImplementation(async (_command, args) => {
    const request = args as { action?: string; params?: { weights_policy?: string } } | undefined;
    if (request?.action === "list_resample_algorithms") {
      return { success: true, algorithms, weights_policy: weightsPolicy };
    }
    if (request?.action === "set_weights_policy") {
      weightsPolicy = request.params?.weights_policy ?? weightsPolicy;
      return { success: true, weights_policy: weightsPolicy };
    }
    return { success: true };
  });
}

async function renderReady(algorithms: ListedAlgorithm[] = CLASSICAL) {
  mockCatalog(algorithms);
  render(<SamplerPanel />);
  const visible = algorithms.find((row) => row.available) ?? algorithms[0];
  const name = visible.available ? visible.id : `${visible.id} (${visible.reason})`;
  expect(await screen.findByRole("option", { name })).toBeInTheDocument();
}

function resampleCalls() {
  return vi.mocked(invoke).mock.calls.filter((call) => {
    const args = call[1] as { action?: string } | undefined;
    return args?.action === "resample";
  });
}

const resampleParams = {
  mode: "factor",
  factor: 0.5,
  width: 1280,
  height: 720,
  algorithm: "lanczos",
};

test("resamples every selected still beside the source when output is empty", async () => {
  await renderReady();
  fireEvent.change(screen.getByLabelText("Input"), {
    target: { value: "/pics/a.png\n/pics/b.jpg" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Resample" }));
  expect(await screen.findByText("Status: ok")).toBeInTheDocument();
  expect(resampleCalls()).toEqual([
    ["media_subtab", {
      action: "resample",
      params: { input_path: "/pics/a.png", output_path: "/pics/a_resampled.png", ...resampleParams, batch: [
        { input_path: "/pics/a.png", output_path: "/pics/a_resampled.png" },
        { input_path: "/pics/b.jpg", output_path: "/pics/b_resampled.jpg" },
      ] },
    }],
    ["media_subtab", {
      action: "resample",
      params: { input_path: "/pics/b.jpg", output_path: "/pics/b_resampled.jpg", ...resampleParams, batch: [
        { input_path: "/pics/a.png", output_path: "/pics/a_resampled.png" },
        { input_path: "/pics/b.jpg", output_path: "/pics/b_resampled.jpg" },
      ] },
    }],
  ]);
});

test("one path uses the output field as the exact output path", async () => {
  await renderReady();
  fireEvent.change(screen.getByLabelText("Input"), { target: { value: "/pics/a.png" } });
  fireEvent.change(screen.getByLabelText("Output"), { target: { value: "/out/custom.png" } });
  fireEvent.click(screen.getByRole("button", { name: "Resample" }));
  expect(await screen.findByText("Status: ok")).toBeInTheDocument();
  expect(resampleCalls()).toEqual([
    ["media_subtab", {
      action: "resample",
      params: { input_path: "/pics/a.png", output_path: "/out/custom.png", ...resampleParams, batch: [{ input_path: "/pics/a.png", output_path: "/out/custom.png" }] },
    }],
  ]);
});

test("an output directory that is the source directory does not replace the files", async () => {
  await renderReady();
  fireEvent.change(screen.getByLabelText("Input"), {
    target: { value: "/pics/a.png\n/pics/b.jpg" },
  });
  fireEvent.change(screen.getByLabelText("Output"), { target: { value: "/pics" } });
  fireEvent.click(screen.getByRole("button", { name: "Resample" }));
  expect(await screen.findByText("Status: failed: refusing to replace a selected source")).toBeInTheDocument();
  expect(resampleCalls()).toEqual([]);
});

test("empty input does not resample", async () => {
  await renderReady();
  fireEvent.click(screen.getByRole("button", { name: "Resample" }));
  expect(resampleCalls()).toEqual([]);
  expect(screen.getByText("Status: error: input required")).toBeInTheDocument();
});

test("preflights every destination against every selected source", async () => {
  await renderReady();
  fireEvent.change(screen.getByLabelText("Input"), { target: { value: "/in/a.png\n/out/a.png" } });
  fireEvent.change(screen.getByLabelText("Output"), { target: { value: "/out" } });
  fireEvent.click(screen.getByRole("button", { name: "Resample" }));
  expect(await screen.findByText("Status: failed: refusing to replace a selected source")).toBeInTheDocument();
  expect(resampleCalls()).toEqual([]);
});

test("keeps a gif extension so each frame can be resized", async () => {
  await renderReady();
  fireEvent.change(screen.getByLabelText("Input"), { target: { value: "/pics/clip.gif" } });
  fireEvent.click(screen.getByRole("button", { name: "Resample" }));
  expect(await screen.findByText("Status: ok")).toBeInTheDocument();
  expect(resampleCalls()).toEqual([
    ["media_subtab", {
      action: "resample",
      params: {
        input_path: "/pics/clip.gif",
        output_path: "/pics/clip_resampled.gif",
        ...resampleParams,
        batch: [{ input_path: "/pics/clip.gif", output_path: "/pics/clip_resampled.gif" }],
      },
    }],
  ]);
});

test("rejects two inputs that would share one output", async () => {
  await renderReady();
  fireEvent.change(screen.getByLabelText("Input"), { target: { value: "/in/a.png\n/other/a.png" } });
  fireEvent.change(screen.getByLabelText("Output"), { target: { value: "/out" } });
  fireEvent.click(screen.getByRole("button", { name: "Resample" }));
  expect(await screen.findByText("Status: failed: multiple inputs have the same output path")).toBeInTheDocument();
  expect(resampleCalls()).toEqual([]);
});

test("groups backends and greys out an unavailable one with its exact reason", async () => {
  const reason = "weights are not cached and gif_upscale.weights_policy is offline.";
  await renderReady([
    { id: "realesrgan-x4plus", content: "realistic", kind: "neural", available: true, reason: "" },
    { id: "anime4k", content: "anime", kind: "classical", available: true, reason: "" },
    { id: "realesrgan-anime-6b", content: "anime", kind: "neural", available: false, reason },
    { id: "epx", content: "pixel", kind: "classical", available: true, reason: "" },
    { id: "lanczos", content: "any", kind: "classical", available: true, reason: "" },
  ]);
  const select = screen.getByLabelText("Algorithm");
  expect([...select.querySelectorAll("optgroup")].map((group) => group.label)).toEqual([
    "Realistic",
    "Anime",
    "Pixel",
    "Classical",
  ]);
  expect(screen.getByRole("option", { name: "anime4k" })).toBeEnabled();
  expect(screen.getByRole("option", { name: `realesrgan-anime-6b (${reason})` })).toBeDisabled();
  expect(screen.getByLabelText("Weights policy")).toHaveValue("on_demand");
});

test("does not resample with Lanczos when that backend is unavailable", async () => {
  const reason = "lanczos is unavailable.";
  await renderReady([
    { id: "lanczos", content: "any", kind: "classical", available: false, reason },
    { id: "realesrgan-x4plus", content: "realistic", kind: "neural", available: true, reason: "" },
  ]);
  fireEvent.change(screen.getByLabelText("Input"), { target: { value: "/pics/a.png" } });
  fireEvent.click(screen.getByRole("button", { name: "Resample" }));
  expect(await screen.findByText("Status: ok")).toBeInTheDocument();
  expect(resampleCalls().map((call) => (call[1] as { params: { algorithm: string } }).params.algorithm)).toEqual([
    "realesrgan-x4plus",
  ]);
});

test("refuses an unavailable backend with its reason and does not call resample", async () => {
  const reason = "weights are not cached and gif_upscale.weights_policy is offline.";
  await renderReady([
    { id: "realesrgan-anime-6b", content: "anime", kind: "neural", available: false, reason },
  ]);
  fireEvent.change(screen.getByLabelText("Input"), { target: { value: "/pics/a.png" } });
  fireEvent.click(screen.getByRole("button", { name: "Resample" }));
  expect(await screen.findByText(`Status: failed: ${reason}`)).toBeInTheDocument();
  expect(resampleCalls()).toEqual([]);
});

test("a failed algorithm list does not offer Lanczos", async () => {
  vi.mocked(invoke).mockRejectedValue(new Error("registry down"));
  render(<SamplerPanel />);
  expect(await screen.findByRole("alert")).toHaveTextContent("registry down");
  expect(screen.queryByRole("option", { name: "lanczos" })).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Input"), { target: { value: "/pics/a.png" } });
  fireEvent.click(screen.getByRole("button", { name: "Resample" }));
  expect(screen.getByText("Status: failed: resample algorithms are not loaded")).toBeInTheDocument();
  expect(resampleCalls()).toEqual([]);
});

test("saves gif_upscale.weights_policy and keeps the default until then", async () => {
  await renderReady();
  expect(screen.getByLabelText("Weights policy")).toHaveValue("on_demand");
  fireEvent.change(screen.getByLabelText("Weights policy"), { target: { value: "offline" } });
  await waitFor(() => {
    expect(vi.mocked(invoke).mock.calls).toEqual(
      expect.arrayContaining([
        ["media_subtab", { action: "set_weights_policy", params: { weights_policy: "offline" } }],
      ]),
    );
  });
  expect(screen.getByLabelText("Weights policy")).toHaveValue("offline");
});

test("shows a progress bar that advances across a resample batch", async () => {
  await renderReady();
  expect(screen.getByRole("progressbar")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Input"), {
    target: { value: "/pics/a.png\n/pics/b.jpg" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Resample" }));
  expect(await screen.findByText("File 2 of 2")).toBeInTheDocument();
  expect(screen.getByRole("progressbar")).toHaveAttribute("value", "2");
  expect(await screen.findByText("Status: ok")).toBeInTheDocument();
});

test("hides a gif-only algorithm when the selection is a still or a mix", async () => {
  await renderReady([
    { id: "lanczos", content: "any", kind: "classical", available: true, reason: "", containers: ["gif", "still"] },
    { id: "gif-palette", content: "any", kind: "classical", available: true, reason: "", containers: ["gif"] },
  ]);
  fireEvent.change(screen.getByLabelText("Input"), { target: { value: "/pics/a.png" } });
  expect(await screen.findByRole("option", { name: "lanczos" })).toBeInTheDocument();
  expect(screen.queryByRole("option", { name: "gif-palette" })).not.toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("Input"), { target: { value: "/pics/a.png\n/pics/clip.gif" } });
  expect(screen.queryByRole("option", { name: "gif-palette" })).not.toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("Input"), { target: { value: "/pics/clip.gif" } });
  expect(await screen.findByRole("option", { name: "gif-palette" })).toBeInTheDocument();
});
