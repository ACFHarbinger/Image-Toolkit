import { Component, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { AlertTriangle, FlaskConical, ShieldCheck } from "lucide-react";
import DiffLoupe, { type DiffLoupeProps } from "./DiffLoupe";
import HoldTimelineSlider, { type HoldTimelineSliderProps } from "./HoldTimelineSlider";
import LayerStack3D, { type LayerStack3DProps } from "./LayerStack3D";
import { renderJournalMarkdown, type CalloutIcon, type JournalSlot, type RenderedArticle } from "./markdown";
import type { WidgetName } from "./widgets";

// Props reach here only after validateWidgetProps accepted them, so the casts hold.
const WIDGETS: Record<WidgetName, (props: Record<string, unknown>) => ReactNode> = {
  DiffLoupe: (p) => <DiffLoupe {...(p as DiffLoupeProps)} />,
  HoldTimelineSlider: (p) => <HoldTimelineSlider {...(p as HoldTimelineSliderProps)} />,
  LayerStack3D: (p) => <LayerStack3D {...(p as LayerStack3DProps)} />,
};

const ICONS: Record<CalloutIcon, ReactNode> = {
  flask: <FlaskConical size={18} />,
  alert: <AlertTriangle size={18} />,
  shield: <ShieldCheck size={18} />,
};

class WidgetBoundary extends Component<{ name: string; children: ReactNode }, { error: Error | null }> {
  state: { error: Error | null } = { error: null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="journal-widget-error" role="alert">
        <strong>Widget error:</strong> {this.props.name} failed to render ({this.state.error.message})
      </div>
    );
  }
}

function SlotContent({ slot }: { slot: JournalSlot }) {
  if (slot.kind === "icon") return ICONS[slot.name];
  return <WidgetBoundary name={slot.name}>{WIDGETS[slot.name](slot.props)}</WidgetBoundary>;
}

/**
 * Render journal markdown and mount its widget directives. Portals (rather than
 * nested roots) keep router context and survive StrictMode double effects.
 * Callers key this by article so slot targets never outlive their HTML.
 */
export default function ArticleBody({ source }: { source: string }) {
  // A renderer bug should cost one article body, not crash the whole route.
  const rendered = useMemo((): RenderedArticle & { error?: string } => {
    try {
      return renderJournalMarkdown(source);
    } catch (err) {
      return { html: "", slots: [], error: err instanceof Error ? err.message : String(err) };
    }
  }, [source]);
  const ref = useRef<HTMLDivElement>(null);
  const [targets, setTargets] = useState<HTMLElement[]>([]);

  useLayoutEffect(() => {
    const root = ref.current;
    setTargets(root ? Array.from(root.querySelectorAll<HTMLElement>("[data-journal-slot]")) : []);
  }, [rendered]);

  if (rendered.error) {
    return (
      <div className="journal-widget-error" role="alert">
        <strong>Article error:</strong> failed to render ({rendered.error})
      </div>
    );
  }

  return (
    <>
      <div ref={ref} className="article-body" dangerouslySetInnerHTML={{ __html: rendered.html }} />
      {targets.map((el) => {
        const index = el.dataset.journalSlot ?? "";
        const slot = rendered.slots[Number(index)];
        return slot ? createPortal(<SlotContent slot={slot} />, el, index) : null;
      })}
    </>
  );
}
