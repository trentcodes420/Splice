import { useEffect, useRef, useState, type ReactNode } from "react";

export type PaneLayout = {
  media: number;
  side: number;
  timeline: number;
  assistant: number;
  collapsed: Record<string, boolean>;
};

const DEFAULT_LAYOUT: PaneLayout = {
  media: 240,
  side: 340,
  timeline: 340,
  assistant: 0,
  collapsed: {},
};

export function usePaneLayout(workspace: string) {
  const key = `splice.layout.v3.${workspace}`;
  const [layout, setLayout] = useState<PaneLayout>(() => {
    try {
      const saved = localStorage.getItem(key);
      if (!saved) return DEFAULT_LAYOUT;
      const parsed = JSON.parse(saved) as PaneLayout;
      return { ...DEFAULT_LAYOUT, ...parsed, collapsed: parsed.collapsed || {} };
    } catch {
      return DEFAULT_LAYOUT;
    }
  });
  useEffect(() => {
    localStorage.setItem(key, JSON.stringify(layout));
  }, [key, layout]);
  return [layout, setLayout] as const;
}

export function Pane({
  title,
  collapsed,
  onToggle,
  children,
  tools,
  flush,
}: {
  title?: string;
  collapsed?: boolean;
  onToggle?: () => void;
  children: ReactNode;
  tools?: ReactNode;
  flush?: boolean;
}) {
  return (
    <section className={collapsed ? "pane collapsed" : "pane"}>
      {(title || tools) && (
        <header className="pane-head" onDoubleClick={onToggle}>
          {title ? <button className="ghost" onClick={onToggle} type="button">{title}</button> : <span />}
          {tools}
        </header>
      )}
      {!collapsed && <div className={flush ? "pane-body flush" : "pane-body"}>{children}</div>}
    </section>
  );
}

export function Gutter({ axis, onStart, onDrag, className = "" }: { axis: "x" | "y"; onStart: () => void; onDrag: (delta: number) => void; className?: string }) {
  const origin = useRef(0);
  return (
    <div
      role="separator"
      aria-orientation={axis === "x" ? "vertical" : "horizontal"}
      className={`${axis === "x" ? "gutter gutter-x" : "gutter gutter-y"} ${className}`}
      onPointerDown={(event) => {
        origin.current = axis === "x" ? event.clientX : event.clientY;
        onStart();
        const move = (ev: PointerEvent) => {
          const current = axis === "x" ? ev.clientX : ev.clientY;
          onDrag(current - origin.current);
        };
        const up = () => {
          window.removeEventListener("pointermove", move);
          window.removeEventListener("pointerup", up);
        };
        window.addEventListener("pointermove", move);
        window.addEventListener("pointerup", up);
      }}
    />
  );
}

export function clamp(value: number, min: number, max: number) {
  return Math.min(max, Math.max(min, value));
}
