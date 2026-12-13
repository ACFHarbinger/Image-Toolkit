# Journal content

Each `*.md` here (except this README) is one article at `/journal/<id>`. The
file name must equal the `id` in the front-matter.

```yaml
---
id: lab-note-03-example
title: "Lab Note 03: ..."
subtitle: "..."
date: "2026-09-01"        # YYYY-MM-DD; index sorts newest first
readTime: 4 min read
category: Lab Note        # Lab Note | Methodology | Case Study
tags: ["#tag"]            # quote tags: an unquoted # starts a YAML comment
excerpt: "..."
authors:
  - name: ...
    role: ...
---
```

The body is markdown (markdown-it, raw HTML allowed) with KaTeX math
(`$...$`, `$$...$$`) and two fenced directives:

- ` ```widget ` holding JSON `{"name": ..., "props": {...}}`. Names:
  `DiffLoupe`, `HoldTimelineSlider` (alias `TimelineScrubber`), `LayerStack3D`.
  Data props (`leftSrc`/`rightSrc`, `frames[{src, holdId, label?}]`,
  `layers[{src, z?, label?, bbox?}]`) replace the synthetic visuals; relative
  `src` paths resolve against the site base, so put assets under `public/`.
  Unknown names or bad props render an error box in place of the widget.
- ` ```callout <note|alert> [icon=flask|alert|shield] [title] ` with a markdown body.
