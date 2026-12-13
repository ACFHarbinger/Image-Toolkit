---
id: lab-note-01-metric-inversion
title: "Lab Note 01: Metric Inversion & Failure-Mode Anatomy in Multi-Frame Cel Alignment"
subtitle: "Why classical CV sharpness anti-correlates with human visual coherence on animated frames, and how seam tearing masquerades as edge fidelity."
date: "2026-08-15"
readTime: 7 min read
category: Lab Note
tags: ["#methodology", "#cv-metrics", "#anime-stitch", "#failure-analysis"]
excerpt: "Automated image metrics (SSIM, Sobel gradient sharpness, SIQE ghosting) systematically fail on anime pan sequences. A torn character cel introduces razor-sharp high-frequency seam lines that inflate Sobel filters while producing catastrophic visual distortion. This note breaks down the empirical evidence from our 97-case M0 relabeling audit."
authors:
  - name: ACFHarbinger
    role: Principal Investigator
  - name: Optic Lab Team
    role: CV & Benchmark Engineering
---

```callout note Lab Note Scope & Public Policy (§O1):
This document is a technical lab note documenting algorithm telemetry and metric validation. In accordance with the ASP Outreach Roadmap (§O1), performance claims are gated behind preregistered complementary splits. Third-party raw frames are excluded in favor of synthetic test fixtures and verified derived telemetry.
```

## 1. The Paradox of Automated Computer Vision Metrics

In natural scene stitching (such as landscape or architectural panoramas), edge sharpness and gradient energy are reliable proxies for alignment quality. When two camera poses are correctly registered with sub-pixel homography, high-frequency details (foliage, brickwork, texture) align constructively, maximizing the Sobel sharpness index:

$$
\text{Sobel Sharpness}(I) = \frac{1}{N} \sum_{x,y} \sqrt{G_x(x,y)^2 + G_y(x,y)^2}
$$

On 2D hand-drawn and cel-shaded animation, however, this metric undergoes a **pathological inversion**. Anime sequences feature large flat-shaded color regions bounded by discrete ink lines. When classical phase correlation (SCANS) stitches adjacent frames across an animating character, character limbs or eyes get sliced into staggered strips.

```callout alert The Artificial Sharpness Trap:
Each sliced seam step introduces artificial 255-unit step edges between mismatched palette colors. The automated Sobel filter detects hundreds of new high-energy edge pixels, reporting a *higher sharpness score* for a ruined, mangled image than for a seamless, continuous blend!
```

## 2. Conceptual Failure-Mode Simulation

Below is an interactive conceptual model comparing ideal foreground cel separation against the primary failure mode of classical phase correlation (seam striping). As documented in §5 below, achieving this ideal in practice remains an open research challenge on our 43 true raw ASP test cases (current human mean coherence: 1.33 / 4.00):

```widget
{
  "name": "DiffLoupe",
  "props": {
    "title": "Conceptual Seam & Flow Simulation (Synthesized Pan Model)",
    "caption": "Drag the divider to observe how unsegmented phase correlation tears moving cels into discrete bands. Click '2.5x Seam Loupe' to inspect artificial step-edge boundaries.",
    "leftLabel": "Target Cel Isolation",
    "rightLabel": "Classical Seam Slicing"
  }
}
```

## 3. Keyframe Hold Deconstruction

Anime frames rarely pan across a static painting; characters animate on 2s and 3s while the camera scrolls continuously. If the compositing engine does not detect *hold blocks* (static pose spans), temporal averaging causes severe multi-image ghosting.

```widget
{
  "name": "HoldTimelineSlider",
  "props": {
    "title": "Cel-Pose Hold Selection & Ghosting Prevention",
    "caption": "Scrub through the timeline nodes. Observe how selecting a unified hold block isolates the character cel without multiple ghosted exposure layers."
  }
}
```

## 4. 2.5D Layer Stack Synthesis

The core architecture of Anime Stitch Pipeline separates background plate synthesis from semantic character cel registration:

```widget
{
  "name": "LayerStack3D",
  "props": {
    "title": "Exploded 2.5D Layer Decomposition Stack",
    "caption": "Click and drag to orbit the conceptual 3D scene. The temporal median renders a background candidate while a segmentation mask isolates the foreground cel before seam blending."
  }
}
```

## 5. The 97-Case M0 Relabeling Audit

Our recent M0 relabeling run (`relabel.py`) across the full 97-test benchmark checkpoint established the authoritative ground truth:

<div class="table-responsive-wrapper my-6">
<table class="optic-table">
<thead>
<tr><th>Partition Category</th><th>Case Count</th><th>Mean Human Score</th><th>Primary Characteristics</th></tr>
</thead>
<tbody>
<tr><td class="font-medium text-cyan-300">True Raw ASP Composites</td><td class="font-mono">43</td><td class="font-mono">1.33 / 4.00</td><td>Complex dynamic pans, severe non-rigid motion, cel isolation required</td></tr>
<tr><td class="font-medium text-emerald-300">Safety Fallbacks to SCANS</td><td class="font-mono">54</td><td class="font-mono">2.56 / 4.00</td><td>Rigid static camera translations, clean background pans without character crossings</td></tr>
</tbody>
</table>
</div>

This 43 / 54 split demonstrates that the legacy benchmark scores were carried by safety fallbacks. Milestones M2 through M5 directly target improving the 43 true neural composite cases to reach our target coherence threshold of &ge; 3.20.
