"use client";

import React, { useEffect, useRef, useState } from "react";
import { cn } from "@/lib/utils";

/**
 * Desktop-only 3D hover tilt (max 4 deg) following cursor position.
 * Resets smoothly on leave and turns off under prefers-reduced-motion or coarse pointers.
 */
export function TiltCard({
  className,
  children,
  maxTilt = 4,
}: {
  className?: string;
  children: React.ReactNode;
  maxTilt?: number;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [enabled, setEnabled] = useState(false);
  const [tilt, setTilt] = useState<{ rx: number; ry: number; active: boolean }>({
    rx: 0,
    ry: 0,
    active: false,
  });

  useEffect(() => {
    const finePointer = window.matchMedia("(hover: hover) and (pointer: fine)").matches;
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    setEnabled(finePointer && !reduced);
  }, []);

  const handleMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!enabled || !ref.current) return;
    const rect = ref.current.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const nx = (e.clientX - rect.left) / rect.width - 0.5; // -0.5 .. 0.5
    const ny = (e.clientY - rect.top) / rect.height - 0.5;
    const ry = Math.max(-maxTilt, Math.min(maxTilt, nx * 2 * maxTilt));
    const rx = Math.max(-maxTilt, Math.min(maxTilt, -ny * 2 * maxTilt));
    setTilt({ rx, ry, active: true });
  };

  const handleLeave = () => {
    if (!enabled) return;
    setTilt({ rx: 0, ry: 0, active: false });
  };

  return (
    <div
      ref={ref}
      onPointerMove={handleMove}
      onPointerLeave={handleLeave}
      className={cn("will-change-transform", className)}
      style={
        enabled
          ? {
              transform: `perspective(1000px) rotateX(${tilt.rx.toFixed(2)}deg) rotateY(${tilt.ry.toFixed(2)}deg)`,
              transition: tilt.active ? "transform 90ms ease-out" : "transform 260ms ease-out",
            }
          : undefined
      }
    >
      {children}
    </div>
  );
}
