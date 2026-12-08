"use client";

import React, { useEffect, useState } from "react";
import { cn } from "@/lib/utils";

/**
 * Stripe-inspired multi-layered radial gradient mesh using palette:
 * #635bff, #a960ee, #00d4ff, #ffcb57, #ff6b9d.
 * Pauses automatically on tab hide (visibilitychange) and disables animation
 * under prefers-reduced-motion.
 */
export function MeshGradient({
  className,
  children,
  scrimOpacity = 0.34,
}: {
  className?: string;
  children?: React.ReactNode;
  scrimOpacity?: number;
}) {
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    const syncVisibility = () => setPaused(document.hidden);
    syncVisibility();
    document.addEventListener("visibilitychange", syncVisibility);
    return () => document.removeEventListener("visibilitychange", syncVisibility);
  }, []);

  return (
    <div
      className={cn(
        "relative overflow-hidden bg-[#121036]",
        paused && "mesh-paused",
        className
      )}
    >
      <div className="pointer-events-none absolute inset-0 overflow-hidden" aria-hidden="true">
        <div
          className="mesh-blob-1 absolute -top-1/3 -left-1/4 h-[95%] w-[85%] rounded-full"
          style={{
            background: "radial-gradient(circle at center, #635bff 0%, rgba(99, 91, 255, 0) 68%)",
          }}
        />
        <div
          className="mesh-blob-2 absolute -top-1/4 -right-1/4 h-[95%] w-[85%] rounded-full"
          style={{
            background: "radial-gradient(circle at center, #00d4ff 0%, rgba(0, 212, 255, 0) 66%)",
          }}
        />
        <div
          className="mesh-blob-3 absolute -bottom-1/3 left-[12%] h-[95%] w-[85%] rounded-full"
          style={{
            background: "radial-gradient(circle at center, #a960ee 0%, rgba(169, 96, 238, 0) 68%)",
          }}
        />
        <div
          className="mesh-blob-4 absolute -bottom-1/3 -right-[12%] h-[85%] w-[75%] rounded-full"
          style={{
            background: "radial-gradient(circle at center, #ff6b9d 0%, rgba(255, 107, 157, 0) 68%)",
          }}
        />
        <div
          className="mesh-blob-5 absolute top-[18%] left-[28%] h-[75%] w-[65%] rounded-full"
          style={{
            background: "radial-gradient(circle at center, #ffcb57 0%, rgba(255, 203, 87, 0) 64%)",
            opacity: 0.72,
          }}
        />
        {/* Lapisan gelap tipis supaya teks putih tetap kontras dan terbaca */}
        <div
          className="absolute inset-0"
          style={{ backgroundColor: `rgba(10, 20, 42, ${scrimOpacity})` }}
        />
      </div>

      <div className="relative z-10 h-full">{children}</div>
    </div>
  );
}
