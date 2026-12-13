import { useState } from "react";
import { ShieldAlert, CheckCircle2 } from "lucide-react";
import { resolveAssetUrl, type HoldFrame } from "./widgets";
import "./HoldTimelineSlider.css";

export interface HoldTimelineSliderProps {
  title?: string;
  caption?: string;
  /** Real frames in playback order. Omitted: the synthetic seven-frame pan. */
  frames?: HoldFrame[];
}

interface TimelineFrame {
  id: number;
  hold: string | number;
  label: string;
  isKey: boolean;
  celPose?: string;
  src?: string;
}

const SYNTHETIC_FRAMES: TimelineFrame[] = [
  { id: 1, hold: 1, label: "Frame 01 (Hold 1 - Anticipation)", isKey: true, celPose: "pose-a" },
  { id: 2, hold: 1, label: "Frame 02 (Hold 1 - Anticipation)", isKey: false, celPose: "pose-a" },
  { id: 3, hold: 1, label: "Frame 03 (Hold 1 - Selected Key)", isKey: true, celPose: "pose-a" },
  { id: 4, hold: 2, label: "Frame 04 (Hold 2 - In-between)", isKey: false, celPose: "pose-b" },
  { id: 5, hold: 2, label: "Frame 05 (Hold 2 - Extreme)", isKey: true, celPose: "pose-b" },
  { id: 6, hold: 3, label: "Frame 06 (Hold 3 - Settle)", isKey: false, celPose: "pose-c" },
  { id: 7, hold: 3, label: "Frame 07 (Hold 3 - Settle)", isKey: true, celPose: "pose-c" },
];

function toTimeline(frames: HoldFrame[]): TimelineFrame[] {
  return frames.map((f, i) => ({
    id: i + 1,
    hold: f.holdId,
    label: f.label ?? `Frame ${i + 1} (Hold ${f.holdId})`,
    // The first frame of each hold run is its key pose.
    isKey: i === 0 || frames[i - 1].holdId !== f.holdId,
    src: resolveAssetUrl(f.src),
  }));
}

export default function HoldTimelineSlider({
  title = "Interactive Cel-Pose Timeline & Hold Selection",
  caption = "Scrub through animated camera frames to observe how hold block detection isolates clean foreground cels without ghosting.",
  frames: data,
}: HoldTimelineSliderProps) {
  const frames = data?.length ? toTimeline(data) : SYNTHETIC_FRAMES;
  const holds = [...new Set(frames.map((f) => f.hold))];
  const [currentFrame, setCurrentFrame] = useState(() => (data?.length ? 1 : 3));
  const [selectedHold, setSelectedHold] = useState<string | number>(() => frames[0].hold);

  // Clamp: a shorter frames prop must not leave the cursor past the end.
  const activeFrame = frames[Math.min(currentFrame, frames.length) - 1];
  const holdKey = frames.find((f) => f.hold === selectedHold) ?? activeFrame;
  const inHold = activeFrame.hold === selectedHold;

  return (
    <div className="hold-timeline-card">
      <div className="hold-timeline-header">
        <div>
          <span className="hold-timeline-tag">Explorable Explanation</span>
          <h4 className="hold-timeline-title">{title}</h4>
        </div>
        <div className="hold-badge-group">
          <span className={`hold-chip ${inHold ? "active" : "inactive"}`}>
            {inHold ? (
              <>
                <CheckCircle2 size={13} />
                <span>Optimal Hold Selected</span>
              </>
            ) : (
              <>
                <ShieldAlert size={13} />
                <span>Pose Drift Risk</span>
              </>
            )}
          </span>
        </div>
      </div>

      <div className="hold-timeline-preview">
        <div className="canvas-frame-preview">
          <div className="camera-viewport-box">
            <span className="viewport-label">Camera Frame {activeFrame.id}</span>
            {activeFrame.src ? (
              <img className="timeline-photo" src={activeFrame.src} alt={activeFrame.label} />
            ) : (
              <div className={`animated-cel ${activeFrame.celPose}`}>
                <div className="cel-head" />
                <div className="cel-torso" />
                <div className="cel-arm" />
              </div>
            )}
          </div>
          <div className="composite-accumulator-box">
            <span className="viewport-label">Composite Accumulator</span>
            <div className="accumulated-canvas">
              {activeFrame.src ? (
                inHold ? (
                  <img className="timeline-photo" src={activeFrame.src} alt="" />
                ) : (
                  // Averaging across holds: the selected hold's key pose bleeds through.
                  <>
                    <img className="timeline-photo ghost" src={holdKey.src} alt="" />
                    <img className="timeline-photo ghost" src={activeFrame.src} alt="" />
                  </>
                )
              ) : (
                <>
                  <div
                    className="bg-pan-plate"
                    style={{ transform: `translateY(-${(currentFrame - 1) * 20}px)` }}
                  />
                  {inHold ? (
                    <div className="isolated-clean-cel">
                      <div className="cel-head" />
                      <div className="cel-torso" />
                      <div className="cel-arm" />
                    </div>
                  ) : (
                    <div className="ghosted-multi-pose">
                      <div className="ghost-layer pose-a" />
                      <div className="ghost-layer pose-b" />
                    </div>
                  )}
                </>
              )}
            </div>
          </div>
        </div>
      </div>

      <div className="hold-timeline-controls">
        <div className="timeline-track">
          {frames.map((f) => (
            <button
              key={f.id}
              className={`timeline-frame-node ${f.id === activeFrame.id ? "active" : ""} ${f.hold === selectedHold ? "in-hold" : ""}`}
              onClick={() => setCurrentFrame(f.id)}
              title={f.label}
            >
              <span className="frame-num">F{f.id}</span>
              <span className="frame-type">{f.isKey ? "Key" : "Hold"}</span>
            </button>
          ))}
        </div>

        <div className="hold-selector-bar">
          <span className="selector-title">Target Hold Partition:</span>
          <div className="hold-buttons">
            {holds.map((h) => (
              <button
                key={String(h)}
                className={`hold-btn ${selectedHold === h ? "selected" : ""}`}
                onClick={() => setSelectedHold(h)}
              >
                Hold Group #{h}
              </button>
            ))}
          </div>
        </div>

        <p className="hold-caption">{caption}</p>
      </div>
    </div>
  );
}
