---
id: lab-note-02-evidence-backed-dual-veto
title: "Lab Note 02: Evidence-Backed Dual-Veto Gates for Public Benchmark Promotion (§C0.5)"
subtitle: "Designing a one-sided acceptance policy with controlled provenance, minor-presenting hard vetoes, and reproducible anonymized telemetry sidecars."
date: "2026-08-15"
readTime: 5 min read
category: Methodology
tags: ["#governance", "#sfw-corpus", "#dual-veto", "#provenance"]
excerpt: "To ensure public documentation and interactive benchmarks remain strictly safe for work (SFW) while maintaining complete scientific integrity, ASP implements a dual-assessor veto policy with machine-readable provenance metadata."
authors:
  - name: ACFHarbinger
    role: Principal Investigator
  - name: Security & Governance Subsystem
    role: Policy Compliance
---

```callout note icon=shield Public Safety & Content Architecture:
Any future public showcase case is eligible only after the §C0.5
audit records `web_redistribution_ok = true` and the
required safety disposition. This note contains no third-party
showcase frames; the C0.5 SFW audit is still in progress.
```

## 1. The Dual-Veto Governance Framework

Under §C0.5 (Issue #41), every candidate has independent human and
automated assessments. A high-likelihood high-risk finding from
either assessor is a permanent exclusion; uncertainty is routed to
an evidence-backed disposition rather than silently treated as a
confirmed risk.

1. **Automated evidence:** Board metadata, official
   ratings, and optional classifiers may flag high risk. A
   high-likelihood flag is an immediate, non-overridable veto; an
   uncertain result is retained for review rather than treated as a
   verdict.
2. **Human review and adjudication:** Evaluators assign
   content tags and safety tiers (`tier_g`,
   `tier_pg13`, `tier_mature_sfw`). A
   one-sided acceptance, when allowed by the active policy, requires
   an explicit justification and attached provenance (for example,
   PEGI-3 or CERO metadata); it never overrides a high-risk veto.

## 2. Machine-Readable Telemetry Sidecars

Every published evaluation artifact in `docs/website/public/data/` exposes structured JSON telemetry alongside human-facing charts. This ensures autonomous AI agents and human researchers share an identical, verifiable ground-truth data layer.
