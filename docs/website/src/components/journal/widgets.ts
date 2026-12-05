// Widget directive specs, kept free of React so the markdown renderer can
// validate ```widget blocks at render time and the tests can run in node.

/** Normalised box inside a layer plane: fractions (0-1) of the plane. */
export interface LayerBox {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** One exported layer, listed back to front. */
export interface StackLayer {
  src: string;
  /** Exploded translateZ in px; evenly spaced when omitted. */
  z?: number;
  label?: string;
  bbox?: LayerBox;
}

export interface HoldFrame {
  src: string;
  holdId: string | number;
  label?: string;
}

type Check = (value: unknown) => string | null;

const isString: Check = (v) => (typeof v === "string" ? null : "must be a string");
const isFiniteNumber: Check = (v) =>
  typeof v === "number" && Number.isFinite(v) ? null : "must be a finite number";
const isHoldId: Check = (v) =>
  typeof v === "string" || (typeof v === "number" && Number.isFinite(v)) ? null : "must be a string or number";
const isFraction: Check = (v) =>
  typeof v === "number" && v >= 0 && v <= 1 ? null : "must be a number between 0 and 1";

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function shape(required: Record<string, Check>, optional: Record<string, Check> = {}): Check {
  return (v) => {
    if (!isRecord(v)) return "must be an object";
    for (const key of Object.keys(v)) {
      if (!(key in required) && !(key in optional)) return `has unknown key "${key}"`;
    }
    for (const [key, check] of Object.entries(required)) {
      if (!(key in v)) return `is missing "${key}"`;
      const err = check(v[key]);
      if (err) return `.${key} ${err}`;
    }
    for (const [key, check] of Object.entries(optional)) {
      if (!(key in v)) continue;
      const err = check(v[key]);
      if (err) return `.${key} ${err}`;
    }
    return null;
  };
}

function nonEmptyArrayOf(item: Check): Check {
  return (v) => {
    if (!Array.isArray(v) || v.length === 0) return "must be a non-empty array";
    for (let i = 0; i < v.length; i++) {
      const err = item(v[i]);
      if (err) return `[${i}] ${err}`;
    }
    return null;
  };
}

interface WidgetSpec {
  props: Record<string, Check>;
  /** Cross-prop rule the per-prop checks cannot express. */
  refine?: (props: Record<string, unknown>) => string | null;
}

export const WIDGET_SPECS = {
  DiffLoupe: {
    props: {
      title: isString,
      caption: isString,
      leftLabel: isString,
      rightLabel: isString,
      leftSrc: isString,
      rightSrc: isString,
    },
    refine: (p) => (("leftSrc" in p) !== ("rightSrc" in p) ? "leftSrc and rightSrc must be given together" : null),
  },
  HoldTimelineSlider: {
    props: {
      title: isString,
      caption: isString,
      frames: nonEmptyArrayOf(shape({ src: isString, holdId: isHoldId }, { label: isString })),
    },
  },
  LayerStack3D: {
    props: {
      title: isString,
      caption: isString,
      layers: nonEmptyArrayOf(
        shape(
          { src: isString },
          {
            z: isFiniteNumber,
            label: isString,
            bbox: shape({ x: isFraction, y: isFraction, w: isFraction, h: isFraction }),
          },
        ),
      ),
    },
  },
} satisfies Record<string, WidgetSpec>;

export type WidgetName = keyof typeof WIDGET_SPECS;

/** The O0 roadmap calls the hold slider "TimelineScrubber". */
const ALIASES: Record<string, WidgetName> = { TimelineScrubber: "HoldTimelineSlider" };

export function resolveWidgetName(name: string): WidgetName | null {
  if (Object.hasOwn(WIDGET_SPECS, name)) return name as WidgetName;
  // hasOwn: a bare lookup resolves "constructor" or "__proto__" to Object.prototype members.
  return Object.hasOwn(ALIASES, name) ? ALIASES[name] : null;
}

export function widgetNames(): string[] {
  return [...Object.keys(WIDGET_SPECS), ...Object.keys(ALIASES)];
}

/** Return the first problem with `props`, or null when they are usable. */
export function validateWidgetProps(name: WidgetName, props: unknown): string | null {
  if (!isRecord(props)) return "props must be an object";
  const spec: WidgetSpec = WIDGET_SPECS[name];
  for (const [key, value] of Object.entries(props)) {
    const check = spec.props[key];
    if (!check) return `unknown prop "${key}" (expected one of: ${Object.keys(spec.props).join(", ")})`;
    const err = check(value);
    if (err) return `prop "${key}" ${err}`;
  }
  return spec.refine?.(props) ?? null;
}

/** Resolve a content-relative asset path against the site base (SITE_BASE deploys). */
export function resolveAssetUrl(src: string): string {
  if (/^([a-z][a-z0-9+.-]*:|\/|#)/i.test(src)) return src;
  return `${import.meta.env.BASE_URL}${src.replace(/^\.\//, "")}`;
}
