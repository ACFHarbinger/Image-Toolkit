import { useCallback, useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { deskButtonClass, deskControlClass, DeskField } from "../components/common/DeskForm";
import { ThumbnailGallery } from "../components/common/ThumbnailGallery";

interface MediaResult {
  success?: boolean;
  message?: string;
  algorithms?: ResampleAlgorithm[];
  weights_policy?: string;
}

interface ResampleAlgorithm {
  id: string;
  content: string;
  kind: string;
  available: boolean;
  reason: string;
  containers?: string[];
}

const WEIGHTS_POLICIES = ["on_demand", "prefetch_all", "offline"] as const;
type WeightsPolicy = (typeof WEIGHTS_POLICIES)[number];
const DEFAULT_WEIGHTS_POLICY: WeightsPolicy = "on_demand";

const ALGORITHM_GROUPS = ["Realistic", "Anime", "Pixel", "Classical"] as const;
type AlgorithmGroup = (typeof ALGORITHM_GROUPS)[number];

function isWeightsPolicy(value: unknown): value is WeightsPolicy {
  return typeof value === "string" && (WEIGHTS_POLICIES as readonly string[]).includes(value);
}

function algorithmGroup(row: ResampleAlgorithm): AlgorithmGroup {
  if (row.content === "realistic") return "Realistic";
  if (row.content === "anime") return "Anime";
  if (row.content === "pixel") return "Pixel";
  return "Classical";
}

function groupedAlgorithms(rows: ResampleAlgorithm[]): Array<{ label: AlgorithmGroup; rows: ResampleAlgorithm[] }> {
  return ALGORITHM_GROUPS.map((label) => ({
    label,
    rows: rows.filter((row) => algorithmGroup(row) === label),
  })).filter((group) => group.rows.length > 0);
}

/** Prefer an available Lanczos only as the initial choice. Never replace a chosen id. */
function initialAlgorithm(rows: ResampleAlgorithm[], current: string): string {
  if (current) {
    return current;
  }
  const lanczos = rows.find((row) => row.id === "lanczos" && row.available);
  if (lanczos) {
    return lanczos.id;
  }
  return rows.find((row) => row.available)?.id ?? rows[0]?.id ?? "";
}

function fileExtension(path: string): string {
  const base = fileName(path);
  const dot = base.lastIndexOf(".");
  return dot <= 0 ? "" : base.slice(dot + 1).toLowerCase();
}

function selectionContainers(paths: string[]): string[] {
  const kinds = new Set<string>();
  for (const path of paths) {
    kinds.add(fileExtension(path) === "gif" ? "gif" : "still");
  }
  return [...kinds];
}

function algorithmFits(row: ResampleAlgorithm, kinds: string[]): boolean {
  const containers = row.containers ?? ["gif", "still"];
  return kinds.every((kind) => containers.includes(kind));
}

async function runMedia(action: string, params: Record<string, unknown>): Promise<MediaResult> {
  return await invoke<MediaResult>("media_subtab", { action, params });
}

interface MediaProgress {
  stage?: string;
  done?: number;
  total?: number;
}

function stageText(stage: string, done: number, total: number): string {
  if (stage === "scale" && total > 0) {
    const frameNo = done >= total ? total : done + 1;
    return `Scaling frame ${frameNo}/${total}`;
  }
  if (stage === "encode") {
    return "Encoding";
  }
  if (stage === "decode") {
    return "Decoding";
  }
  return stage;
}

export function CodecPanel() {
  const [inputPath, setInputPath] = useState("");
  const [outputPath, setOutputPath] = useState("");
  const [videoCodec, setVideoCodec] = useState("h264");
  const [audioCodec, setAudioCodec] = useState("aac");
  const [crf, setCrf] = useState(28);
  const [speed, setSpeed] = useState(2);
  const [status, setStatus] = useState("ready");

  const onSubmit = async () => {
    setStatus("re-encoding");
    try {
      const result = await runMedia("codec", {
        input_path: inputPath,
        output_path: outputPath,
        video_codec: videoCodec,
        audio_codec: audioCodec,
        crf,
        speed,
      });
      setStatus(result.success ? "ok" : `failed: ${result.message ?? "unknown"}`);
    } catch (err) {
      setStatus(`error: ${String(err)}`);
    }
  };

  return (
    <form className="mx-auto flex w-full max-w-3xl flex-col gap-4 rounded-2xl border border-it-border bg-it-surface p-6 shadow-sm" onSubmit={(event) => { event.preventDefault(); void onSubmit(); }}>
      <header>
        <h2 className="text-lg font-semibold">Codec</h2>
        <p className="mt-1 text-sm text-it-muted-text">Re-encode a video stream. Copy leaves that stream unchanged.</p>
      </header>
      <ThumbnailGallery
        multiple={false}
        extensions={["mp4", "mkv", "webm", "mov", "avi", "wmv"]}
        selected={inputPath ? [inputPath] : []}
        onSelectedChange={(paths) => setInputPath(paths[0] ?? "")}
      />
      <DeskField label="Input">
        <input className={deskControlClass} value={inputPath} onChange={(event) => setInputPath(event.target.value)} />
      </DeskField>
      <DeskField label="Output">
        <input className={deskControlClass} value={outputPath} onChange={(event) => setOutputPath(event.target.value)} />
      </DeskField>
      <DeskField label="Video codec">
        <select className={deskControlClass} value={videoCodec} onChange={(event) => setVideoCodec(event.target.value)}>
          <option value="copy">Keep Original (No Re-encode)</option>
          <option value="h264">H.264</option>
          <option value="hevc">H.265 / HEVC</option>
          <option value="av1">AV1</option>
          <option value="vp9">VP9</option>
        </select>
      </DeskField>
      <DeskField label="Audio codec">
        <select className={deskControlClass} value={audioCodec} onChange={(event) => setAudioCodec(event.target.value)}>
          <option value="copy">Keep Original (No Re-encode)</option>
          <option value="aac">AAC</option>
          <option value="opus">Opus</option>
          <option value="mp3">MP3</option>
          <option value="flac">FLAC</option>
        </select>
      </DeskField>
      <DeskField label="Speed">
        <select className={deskControlClass} value={speed} onChange={(event) => setSpeed(Number(event.target.value))}>
          <option value={0}>Fastest</option>
          <option value={1}>Fast</option>
          <option value={2}>Balanced</option>
          <option value={3}>Slow</option>
          <option value={4}>Best Quality</option>
        </select>
      </DeskField>
      <DeskField label="CRF">
        <input className={deskControlClass} type="number" min={0} max={63} value={crf} onChange={(event) => setCrf(Number(event.target.value))} />
      </DeskField>
      <button type="submit" className={deskButtonClass}>Re-encode</button>
      <p className="text-sm text-it-muted-text">Status: {status}</p>
    </form>
  );
}

function splitInputPaths(value: string): string[] {
  return value
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

function fileName(path: string): string {
  const slash = Math.max(path.lastIndexOf("/"), path.lastIndexOf("\\"));
  return slash >= 0 ? path.slice(slash + 1) : path;
}

/** `{dir}{stem}_resampled{ext}`, keeping the source separator. No extension stays `stem_resampled`. */
function siblingResampled(path: string): string {
  const slash = Math.max(path.lastIndexOf("/"), path.lastIndexOf("\\"));
  const dir = slash >= 0 ? path.slice(0, slash + 1) : "";
  const base = slash >= 0 ? path.slice(slash + 1) : path;
  const dot = base.lastIndexOf(".");
  if (dot <= 0) {
    return `${dir}${base}_resampled`;
  }
  return `${dir}${base.slice(0, dot)}_resampled${base.slice(dot)}`;
}

function pathsEqual(left: string, right: string): boolean {
  const norm = (value: string) => value.replace(/\\/g, "/").replace(/\/+$/, "");
  return norm(left) === norm(right);
}

function resampleDestination(path: string, output: string, count: number): string {
  if (count === 1 && output !== "") {
    return output;
  }
  if (output === "") {
    return siblingResampled(path);
  }
  // `\` only when the directory has backslashes and no forward slashes. One trailing separator is dropped.
  const sep = output.includes("\\") && !output.includes("/") ? "\\" : "/";
  let dir = output;
  if (dir.endsWith("/") || dir.endsWith("\\")) {
    dir = dir.slice(0, -1);
  }
  const base = fileName(path);
  return dir === "" ? `${sep}${base}` : `${dir}${sep}${base}`;
}

export function SamplerPanel() {
  const [selected, setSelected] = useState<string[]>([]);
  const [outputPath, setOutputPath] = useState("");
  const [mode, setMode] = useState<"factor" | "dimensions">("factor");
  const [factor, setFactor] = useState(0.5);
  const [width, setWidth] = useState(1280);
  const [height, setHeight] = useState(720);
  const [algorithm, setAlgorithm] = useState("");
  const [algorithms, setAlgorithms] = useState<ResampleAlgorithm[]>([]);
  const [catalogReady, setCatalogReady] = useState(false);
  const [catalogError, setCatalogError] = useState("");
  const [weightsPolicy, setWeightsPolicy] = useState<WeightsPolicy>(DEFAULT_WEIGHTS_POLICY);
  const [status, setStatus] = useState("ready");
  const [barDone, setBarDone] = useState(0);
  const [barTotal, setBarTotal] = useState(1);
  const [stageLabel, setStageLabel] = useState("");
  const acceptStage = useRef(false);

  const acceptCatalog = useCallback((result: MediaResult | undefined) => {
    const rows = Array.isArray(result?.algorithms) ? result.algorithms : null;
    if (!result || result.success === false || rows === null) {
      setCatalogReady(false);
      setAlgorithms([]);
      setAlgorithm("");
      setCatalogError(result?.message || "could not list resample algorithms");
      return;
    }
    setCatalogReady(true);
    setCatalogError("");
    setAlgorithms(rows);
    if (isWeightsPolicy(result.weights_policy)) {
      setWeightsPolicy(result.weights_policy);
    }
    setAlgorithm((current) => initialAlgorithm(rows, current));
  }, []);

  useEffect(() => {
    let cancelled = false;
    void runMedia("list_resample_algorithms", {}).then((result) => {
      if (!cancelled) {
        acceptCatalog(result);
      }
    }).catch((err: unknown) => {
      if (!cancelled) {
        acceptCatalog({ success: false, message: err instanceof Error ? err.message : String(err) });
      }
    });
    return () => {
      cancelled = true;
    };
  }, [acceptCatalog]);

  const onWeightsPolicy = (value: string) => {
    if (!isWeightsPolicy(value)) {
      return;
    }
    const previous = weightsPolicy;
    setWeightsPolicy(value);
    // The pipeline reads gif_upscale.weights_policy from the device setting, not the resample params.
    void runMedia("set_weights_policy", { weights_policy: value }).then((saved) => {
      if (!saved?.success) {
        setWeightsPolicy(previous);
        setStatus(`failed: ${saved?.message ?? "could not save gif_upscale.weights_policy"}`);
        return;
      }
      if (isWeightsPolicy(saved.weights_policy)) {
        setWeightsPolicy(saved.weights_policy);
      }
      return runMedia("list_resample_algorithms", {}).then(acceptCatalog);
    }).catch((err: unknown) => {
      setWeightsPolicy(previous);
      setStatus(`error: ${String(err)}`);
    });
  };

  useEffect(() => {
    if (typeof listen !== "function") {
      return undefined;
    }
    let stop: (() => void) | undefined;
    let alive = true;
    void listen<MediaProgress>("media-progress", (event) => {
      if (!acceptStage.current) {
        return;
      }
      const payload = event?.payload ?? {};
      const stage = String(payload.stage ?? "");
      const done = Number(payload.done ?? 0);
      const total = Number(payload.total ?? 0);
      setStageLabel(stageText(stage, done, total));
      setBarDone(Number.isFinite(done) ? done : 0);
      setBarTotal(total > 0 ? total : 1);
    }).then((unlisten) => {
      if (!alive) {
        unlisten();
        return;
      }
      stop = unlisten;
    }).catch(() => {
      // Unit tests that only mock invoke, and a plain browser, have no event bus.
    });
    return () => {
      alive = false;
      stop?.();
    };
  }, []);

  const onSubmit = async () => {
    if (selected.length === 0) {
      setStatus("error: input required");
      return;
    }
    const batch = selected.map((input_path) => ({
      input_path,
      output_path: resampleDestination(input_path, outputPath, selected.length),
    }));
    if (batch.some((item) => selected.some((source) => pathsEqual(item.output_path, source)))) {
      setStatus("failed: refusing to replace a selected source");
      return;
    }
    if (batch.some((item, index) => batch.slice(0, index).some((previous) => pathsEqual(previous.output_path, item.output_path)))) {
      setStatus("failed: multiple inputs have the same output path");
      return;
    }
    const kinds = selectionContainers(selected);
    const chosen = algorithms.find((row) => row.id === algorithm);
    if (!catalogReady) {
      setStatus("failed: resample algorithms are not loaded");
      return;
    }
    if (!chosen) {
      setStatus("failed: choose a resample algorithm");
      return;
    }
    if (!chosen.available) {
      setStatus(`failed: ${chosen.reason}`);
      return;
    }
    if (!algorithmFits(chosen, kinds)) {
      setStatus(`failed: ${algorithm} does not apply to every selected file`);
      return;
    }
    setStatus("resampling");
    try {
      setBarTotal(batch.length);
      for (let index = 0; index < batch.length; index += 1) {
        const { input_path: inputPath, output_path: destination } = batch[index];
        setBarDone(index);
        setStageLabel(`File ${index + 1} of ${batch.length}`);
        acceptStage.current = true;
        let result: MediaResult;
        try {
          result = await runMedia("resample", {
            input_path: inputPath,
            output_path: destination,
            batch,
            mode,
            factor,
            width,
            height,
            algorithm,
          });
        } finally {
          acceptStage.current = false;
        }
        if (!result.success) {
          setStatus(`failed: ${result.message ?? "unknown"}`);
          return;
        }
        setBarTotal(batch.length);
        setBarDone(index + 1);
        setStageLabel(`File ${index + 1} of ${batch.length}`);
      }
      setStatus("ok");
    } catch (err) {
      setStatus(`error: ${String(err)}`);
    }
  };

  return (
    <form className="mx-auto flex w-full max-w-3xl flex-col gap-4 rounded-2xl border border-it-border bg-it-surface p-6 shadow-sm" onSubmit={(event) => { event.preventDefault(); void onSubmit(); }}>
      <header>
        <h2 className="text-lg font-semibold">Sampler</h2>
        <p className="mt-1 text-sm text-it-muted-text">Resize an image or GIF. GIF backends are chosen from the registry, including classical scalers and neural models when their weights are available.</p>
      </header>
      <ThumbnailGallery selected={selected} onSelectedChange={setSelected} />
      <DeskField label="Input">
        <textarea
          className={deskControlClass}
          rows={3}
          value={selected.join("\n")}
          onChange={(event) => setSelected(splitInputPaths(event.target.value))}
        />
      </DeskField>
      <DeskField label="Output">
        <input className={deskControlClass} value={outputPath} onChange={(event) => setOutputPath(event.target.value)} />
      </DeskField>
      <DeskField label="Algorithm">
        <select className={deskControlClass} value={algorithm} onChange={(event) => setAlgorithm(event.target.value)}>
          {groupedAlgorithms(algorithms.filter((row) => algorithmFits(row, selectionContainers(selected)))).map((group) => (
            <optgroup key={group.label} label={group.label}>
              {group.rows.map((row) => (
                <option key={row.id} value={row.id} disabled={!row.available} title={row.reason}>
                  {row.available ? row.id : `${row.id} (${row.reason})`}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
      </DeskField>
      {catalogError ? <p role="alert" className="text-sm text-it-muted-text">{catalogError}</p> : null}
      {!catalogError && algorithms.some((row) => row.id === algorithm && !row.available) ? (
        <p className="text-sm text-it-muted-text">{algorithms.find((row) => row.id === algorithm)?.reason}</p>
      ) : null}
      <DeskField label="Weights policy">
        <select className={deskControlClass} value={weightsPolicy} onChange={(event) => onWeightsPolicy(event.target.value)}>
          {WEIGHTS_POLICIES.map((policy) => (
            <option key={policy} value={policy}>{policy}</option>
          ))}
        </select>
      </DeskField>
      <DeskField label="Scale mode">
        <select className={deskControlClass} value={mode} onChange={(event) => setMode(event.target.value as "factor" | "dimensions")}>
          <option value="factor">Scale factor</option>
          <option value="dimensions">Target dimensions</option>
        </select>
      </DeskField>
      {mode === "factor" ? (
        <DeskField label="Factor">
          <input className={deskControlClass} type="number" min={0.01} step={0.1} value={factor} onChange={(event) => setFactor(Number(event.target.value))} />
        </DeskField>
      ) : (
        <>
          <DeskField label="Width">
            <input className={deskControlClass} type="number" min={1} value={width} onChange={(event) => setWidth(Number(event.target.value))} />
          </DeskField>
          <DeskField label="Height">
            <input className={deskControlClass} type="number" min={1} value={height} onChange={(event) => setHeight(Number(event.target.value))} />
          </DeskField>
        </>
      )}
      <button
        type="submit"
        className={deskButtonClass}
        onClick={(event) => {
          event.preventDefault();
          void onSubmit();
        }}
      >
        Resample
      </button>
      <progress role="progressbar" aria-label="Sampler progress" max={Math.max(barTotal, 1)} value={barDone} />
      <p className="text-sm text-it-muted-text">{stageLabel}</p>
      <p className="text-sm text-it-muted-text">Status: {status}</p>
    </form>
  );
}
