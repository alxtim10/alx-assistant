"use client";

import React, { useEffect, useMemo } from "react";
import { CheckCircle2 } from "lucide-react";

const COLORS = ["#635bff", "#a960ee", "#00d4ff", "#ffcb57", "#ff6b9d", "#15803d"];

export function ConfettiBurst({
  active,
  onDone,
}: {
  active: boolean;
  onDone?: () => void;
}) {
  const pieces = useMemo(() => {
    return Array.from({ length: 36 }).map((_, i) => {
      const left = 10 + ((i * 37) % 80);
      const tx = ((i % 9) - 4) * 32;
      const ty = 180 + ((i * 29) % 140);
      const rot = (i % 2 === 0 ? 1 : -1) * (180 + ((i * 53) % 360));
      const delay = (i % 6) * 35;
      const color = COLORS[i % COLORS.length];
      return { id: i, left, tx, ty, rot, delay, color };
    });
  }, []);

  useEffect(() => {
    if (!active) return;
    const t = setTimeout(() => onDone?.(), 1300);
    return () => clearTimeout(t);
  }, [active, onDone]);

  if (!active) return null;
  if (typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    return null;
  }

  return (
    <div className="pointer-events-none fixed inset-0 z-[70] overflow-hidden" aria-hidden="true">
      {pieces.map((p) => (
        <span
          key={p.id}
          className="confetti-piece absolute top-14 h-2.5 w-1.5 rounded-sm"
          style={
            {
              left: `${p.left}%`,
              backgroundColor: p.color,
              animationDelay: `${p.delay}ms`,
              "--tx": `${p.tx}px`,
              "--ty": `${p.ty}px`,
              "--rot": `${p.rot}deg`,
            } as React.CSSProperties
          }
        />
      ))}
    </div>
  );
}

export function Toast({
  message,
  onClose,
}: {
  message: string | null;
  onClose?: () => void;
}) {
  useEffect(() => {
    if (!message) return;
    const t = setTimeout(() => onClose?.(), 3400);
    return () => clearTimeout(t);
  }, [message, onClose]);

  if (!message) return null;

  return (
    <div className="fixed bottom-20 md:bottom-6 right-4 left-4 md:left-auto z-[60] flex justify-center md:justify-end pointer-events-none">
      <div className="fade-slide pointer-events-auto inline-flex items-center gap-2.5 rounded-full border border-[var(--border)] bg-[var(--bg)] px-4 py-2.5 text-[14px] font-medium text-[var(--text)] shadow-sm">
        <CheckCircle2 size={18} strokeWidth={1.75} className="text-[var(--positive)] shrink-0" />
        <span>{message}</span>
      </div>
    </div>
  );
}
