import MarkdownIt from "markdown-it";
import texmath from "markdown-it-texmath";
import katex from "katex";
import "katex/dist/katex.min.css";
import { resolveWidgetName, validateWidgetProps, widgetNames, type WidgetName } from "./widgets";

export const CALLOUT_ICONS = ["flask", "alert", "shield"] as const;
export type CalloutIcon = (typeof CALLOUT_ICONS)[number];

const CALLOUT_TONES: Record<string, CalloutIcon> = { note: "flask", alert: "alert" };

/** A React mount point left in the HTML; the index is its data-journal-slot. */
export type JournalSlot =
  | { kind: "widget"; name: WidgetName; props: Record<string, unknown> }
  | { kind: "icon"; name: CalloutIcon };

export interface RenderedArticle {
  html: string;
  slots: JournalSlot[];
}

interface RenderEnv extends MarkdownIt.Env {
  slots: JournalSlot[];
}

// Typographer stays off: it would rewrite quotes and dashes in ported text.
const md = new MarkdownIt({ html: true, linkify: true, typographer: false });
// Pass the engine explicitly: texmath's require("katex") fallback is not
// bundled by Vite and would render "No math renderer found." in production.
md.use(texmath, { engine: katex, delimiters: "dollars", katexOptions: { throwOnError: false } });

const esc = md.utils.escapeHtml;

function errorBox(kind: string, message: string): string {
  return `<div class="journal-widget-error" role="alert"><strong>${esc(kind)} error:</strong> ${esc(message)}</div>\n`;
}

function addSlot(env: RenderEnv, slot: JournalSlot): number {
  env.slots.push(slot);
  return env.slots.length - 1;
}

function renderWidget(body: string, env: RenderEnv): string {
  let spec: unknown;
  try {
    spec = JSON.parse(body);
  } catch (err) {
    return errorBox("Widget", `invalid JSON (${(err as Error).message})`);
  }
  if (typeof spec !== "object" || spec === null || Array.isArray(spec)) {
    return errorBox("Widget", 'expected an object like {"name": "DiffLoupe", "props": {}}');
  }
  const { name, props = {}, ...extra } = spec as Record<string, unknown>;
  const unknownKeys = Object.keys(extra);
  if (unknownKeys.length) return errorBox("Widget", `unknown key "${unknownKeys[0]}" (expected name, props)`);
  if (typeof name !== "string") return errorBox("Widget", 'missing string "name"');
  const resolved = resolveWidgetName(name);
  if (!resolved) return errorBox("Widget", `unknown widget "${name}" (known: ${widgetNames().join(", ")})`);
  const problem = validateWidgetProps(resolved, props);
  if (problem) return errorBox("Widget", `${name}: ${problem}`);
  const index = addSlot(env, { kind: "widget", name: resolved, props: props as Record<string, unknown> });
  return `<div class="journal-widget-slot" data-journal-slot="${index}" data-widget="${resolved}"></div>\n`;
}

const CALLOUT_INFO = /^callout\s+(\S+)(?:\s+icon=(\S+))?(?:\s+(.*))?$/;

function renderCallout(info: string, body: string, env: RenderEnv): string {
  const match = CALLOUT_INFO.exec(info);
  if (!match) return errorBox("Callout", "expected ```callout <tone> [icon=<name>] [title]");
  const [, tone, iconName, title] = match;
  if (!Object.hasOwn(CALLOUT_TONES, tone)) {
    return errorBox("Callout", `unknown tone "${tone}" (known: ${Object.keys(CALLOUT_TONES).join(", ")})`);
  }
  const icon = iconName ?? CALLOUT_TONES[tone];
  if (!(CALLOUT_ICONS as readonly string[]).includes(icon)) {
    return errorBox("Callout", `unknown icon "${icon}" (known: ${CALLOUT_ICONS.join(", ")})`);
  }
  const index = addSlot(env, { kind: "icon", name: icon as CalloutIcon });
  const heading = title ? `<strong>${md.renderInline(title, env)}</strong>` : "";
  return (
    `<div class="article-callout ${tone}"><div class="callout-icon" data-journal-slot="${index}"></div>` +
    `<div>${heading}${md.render(body, env)}</div></div>\n`
  );
}

const defaultFence = md.renderer.rules.fence!;
md.renderer.rules.fence = (tokens, idx, options, env, self) => {
  const token = tokens[idx];
  const info = token.info.trim();
  const directive = info.split(/\s+/, 1)[0];
  if (directive === "widget") return renderWidget(token.content, env as RenderEnv);
  if (directive === "callout") return renderCallout(info, token.content, env as RenderEnv);
  return defaultFence(tokens, idx, options, env, self);
};

// Keep the Optic Lab classes the hand-written JSX articles used.
md.renderer.rules.table_open = (tokens, idx, options, _env, self) => {
  tokens[idx].attrJoin("class", "optic-table");
  return `<div class="table-responsive-wrapper">${self.renderToken(tokens, idx, options)}`;
};
md.renderer.rules.table_close = (tokens, idx, options, _env, self) => `${self.renderToken(tokens, idx, options)}</div>\n`;
md.renderer.rules.ordered_list_open = (tokens, idx, options, _env, self) => {
  tokens[idx].attrJoin("class", "article-ordered-list");
  return self.renderToken(tokens, idx, options);
};
for (const rule of ["math_block", "math_block_eqno"]) {
  const base = md.renderer.rules[rule];
  if (base) {
    md.renderer.rules[rule] = (...args) => `<div class="math-display-block">${base(...args)}</div>\n`;
  }
}

/** Render a journal article body; widgets and icons come back as slots to mount. */
export function renderJournalMarkdown(source: string): RenderedArticle {
  const env: RenderEnv = { slots: [] };
  const html = md.render(source, env);
  return { html, slots: env.slots };
}
