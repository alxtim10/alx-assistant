"use client";

import React from "react";

export interface SparklinePoint {
  date: string;
  label: string;
  value: number;
}

export function Sparkline({
  data,
  height = 56,
  stroke = "#00d4ff",
  fill = "rgba(0, 212, 255, 0.18)",
  className,
}: {
  data: SparklinePoint[];
  height?: number;
  stroke?: string;
  fill?: string;
  className?: string;
}) {
  if (!data || data.length < 2) return null;

  const width = 260;
  const padY = 6;
  const values = data.map((d) => d.value);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;

  const coords = data.map((d, idx) => {
    const x = (idx / (data.length - 1)) * width;
    const y = padY + (1 - (d.value - min) / span) * (height - padY * 2);
    return { x, y };
  });

  const linePath = coords
    .map((p, idx) => `${idx === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`)
    .join(" ");
  const areaPath = `${linePath} L${width},${height} L0,${height} Z`;
  const last = coords[coords.length - 1];

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className={className}
      preserveAspectRatio="none"
      role="img"
      aria-label="Tren net worth 30 hari"
    >
      <path d={areaPath} fill={fill} className="sparkline-area" />
      <path
        d={linePath}
        fill="none"
        stroke={stroke}
        strokeWidth={2}
        strokeLinecap="round"
        strokeLinejoin="round"
        pathLength={1}
        className="sparkline-draw"
      />
      <circle cx={last.x} cy={last.y} r={3} fill="#ffffff" stroke={stroke} strokeWidth={1.5} />
    </svg>
  );
}
