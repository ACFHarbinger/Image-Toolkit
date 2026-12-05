import React, { useState, useRef } from "react";
import { ZoomIn, Layers } from "lucide-react";
import { resolveAssetUrl } from "./widgets";
import "./DiffLoupe.css";

export interface DiffLoupeProps {
  title?: string;
  caption?: string;
  leftLabel?: string;
  rightLabel?: string;
  /** Real before/after images; both or neither. Omitted: synthetic cel model. */
  leftSrc?: string;
  rightSrc?: string;
}

const LOUPE_ZOOM = 2.5;
const LOUPE_SIZE = 140; // matches .diff-magnifier

export default function DiffLoupe({
  title = "Interactive Seam & Flow Comparator",
  caption = "Hover and drag across the canvas to inspect microscopic pixel alignment, seam discontinuities, and optical flow vectors.",
  leftLabel = "Neural ASP (Composite)",
  rightLabel = "Classical SCANS (Stitched)",
  leftSrc,
  rightSrc,
}: DiffLoupeProps) {
  const [sliderPos, setSliderPos] = useState(50);
  const [zoomActive, setZoomActive] = useState(false);
  const [mousePos, setMousePos] = useState({ x: 50, y: 50, w: 0, h: 0 });
  const containerRef = useRef<HTMLDivElement>(null);
  const photo = leftSrc && rightSrc ? { left: resolveAssetUrl(leftSrc), right: resolveAssetUrl(rightSrc) } : null;

  const handleMouseMove = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!containerRef.current) return;
    const rect = containerRef.current.getBoundingClientRect();
    const x = Math.max(0, Math.min(100, ((e.clientX - rect.left) / rect.width) * 100));
    const y = Math.max(0, Math.min(100, ((e.clientY - rect.top) / rect.height) * 100));
    setMousePos({ x, y, w: rect.width, h: rect.height });
  };

  const handleSliderDrag = (e: React.ChangeEvent<HTMLInputElement>) => {
    setSliderPos(Number(e.target.value));
  };

  return (
    <div className="diff-loupe-card">
      <div className="diff-loupe-header">
        <div className="diff-loupe-title-group">
          <span className="diff-loupe-tag">Explorable Explanation</span>
          <h4 className="diff-loupe-title">{title}</h4>
        </div>
        <div className="diff-loupe-actions">
          <button
            className={`diff-mode-btn ${zoomActive ? "active" : ""}`}
            onClick={() => setZoomActive(!zoomActive)}
            title="Toggle Magnifier Loupe"
          >
            <ZoomIn size={14} />
            <span>2.5x Seam Loupe</span>
          </button>
        </div>
      </div>

      <div
        ref={containerRef}
        className={`diff-loupe-viewport ${zoomActive ? "loupe-active" : ""}`}
        onMouseMove={handleMouseMove}
      >
        {/* Left: supplied image, or the synthetic Neural ASP model */}
        <div className="diff-layer diff-left" style={{ clipPath: `inset(0 ${100 - sliderPos}% 0 0)` }}>
          {photo ? (
            <img className="diff-photo" src={photo.left} alt={leftLabel} draggable={false} />
          ) : (
            <div className="synthetic-cel-canvas asp-view">
              <div className="synth-bg-grid" />
              <div className="synth-gradient-pan neural" />
              <div className="synth-character-cel asp-cel">
                <div className="cel-hair" />
                <div className="cel-face" />
                <div className="cel-eye left" />
                <div className="cel-eye right" />
              </div>
              <div className="flow-vectors-overlay">
                <span className="flow-dot" style={{ top: "40%", left: "30%" }} />
                <span className="flow-dot" style={{ top: "60%", left: "55%" }} />
                <span className="flow-dot" style={{ top: "35%", left: "70%" }} />
              </div>
            </div>
          )}
          <span className="view-badge left">{leftLabel}</span>
        </div>

        {/* Right: supplied image, or the synthetic classical SCANS model */}
        <div className="diff-layer diff-right">
          {photo ? (
            <img className="diff-photo" src={photo.right} alt={rightLabel} draggable={false} />
          ) : (
            <div className="synthetic-cel-canvas scans-view">
              <div className="synth-bg-grid" />
              <div className="synth-gradient-pan scans" />
              <div className="synth-character-cel scans-cel torn">
                <div className="cel-hair torn-part" />
                <div className="cel-face torn-part" />
                <div className="cel-eye left" />
                <div className="cel-eye right ghosted" />
              </div>
              <div className="seam-line-indicator" style={{ top: "48%" }} />
            </div>
          )}
          <span className="view-badge right">{rightLabel}</span>
        </div>

        {/* Divider Slider Handle */}
        <div className="diff-slider-line" style={{ left: `${sliderPos}%` }}>
          <div className="diff-slider-knob">
            <Layers size={12} />
          </div>
        </div>

        {/* 2.5x Loupe Magnifier */}
        {zoomActive && (
          <div
            className="diff-magnifier"
            style={{
              left: `${mousePos.x}%`,
              top: `${mousePos.y}%`,
              transform: "translate(-50%, -50%)",
            }}
          >
            {photo ? (
              // Lay the viewport out at LOUPE_ZOOM and shift the cursor point to the loupe centre.
              <div
                className="diff-magnifier-photo"
                style={{
                  width: mousePos.w * LOUPE_ZOOM,
                  height: mousePos.h * LOUPE_ZOOM,
                  left: LOUPE_SIZE / 2 - (mousePos.x / 100) * mousePos.w * LOUPE_ZOOM,
                  top: LOUPE_SIZE / 2 - (mousePos.y / 100) * mousePos.h * LOUPE_ZOOM,
                }}
              >
                <img className="diff-photo" src={mousePos.x <= sliderPos ? photo.left : photo.right} alt="" />
              </div>
            ) : (
              <div
                className="magnifier-content"
                style={{
                  transform: `scale(2.5) translate(${-mousePos.x + 20}%, ${-mousePos.y + 20}%)`,
                }}
              >
                <div className="synthetic-cel-canvas asp-view">
                  <div className="synth-character-cel asp-cel" />
                </div>
              </div>
            )}
            <div className="magnifier-reticle" />
          </div>
        )}
      </div>

      <div className="diff-loupe-footer">
        <div className="slider-control-row">
          <span className="slider-label">{leftLabel}</span>
          <input
            type="range"
            min="0"
            max="100"
            value={sliderPos}
            onChange={handleSliderDrag}
            className="diff-range-slider"
            aria-label="Split Position Slider"
          />
          <span className="slider-label">{rightLabel}</span>
        </div>
        <p className="diff-caption">{caption}</p>
      </div>
    </div>
  );
}
