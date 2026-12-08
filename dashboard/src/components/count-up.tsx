"use client";

import React, { useEffect, useRef, useState } from "react";

export function CountUp({
  value,
  duration = 520,
  formatter = (n) => String(Math.round(n)),
  className,
}: {
  value: number;
  duration?: number;
  formatter?: (n: number) => string;
  className?: string;
}) {
  const [display, setDisplay] = useState<number>(value);
  const animatedOnceRef = useRef(false);

  useEffect(() => {
    const reduced =
      typeof window !== "undefined" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduced || animatedOnceRef.current) {
      setDisplay(value);
      return;
    }

    animatedOnceRef.current = true;
    const target = value;
    const startVal = 0;
    const startTime = performance.now();
    let rafId = 0;

    const tick = (now: number) => {
      const t = Math.min(1, (now - startTime) / duration);
      // ease-out cubic
      const eased = 1 - Math.pow(1 - t, 3);
      setDisplay(Math.round(startVal + (target - startVal) * eased));
      if (t < 1) {
        rafId = requestAnimationFrame(tick);
      } else {
        setDisplay(target);
      }
    };

    rafId = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(rafId);
  }, [value, duration]);

  return <span className={className}>{formatter(display)}</span>;
}
