"use client";

import React from "react";
import { formatRupiah } from "@/lib/format";

export interface BarDatum {
  label: string;
  value: number;
}

export function BarChart({
  data,
  height = 200,
  highlightLast = false,
}: {
  data: BarDatum[];
  height?: number;
  highlightLast?: boolean;
}) {
  if (data.length === 0) return null;
  const maxVal = Math.max(...data.map((d) => d.value), 1);

  return (
    <div className="w-full overflow-x-auto pb-1">
      <div
        className="flex items-end gap-3 sm:gap-4 min-w-[360px] pt-8 border-b border-[var(--border)]"
        style={{ height }}
      >
        {data.map((d, idx) => {
          const pct = Math.max(5, Math.round((d.value / maxVal) * 100));
          const compact =
            d.value >= 1_000_000
              ? `${(d.value / 1_000_000).toFixed(1).replace(/\.0$/, "")}jt`
              : d.value >= 1_000
              ? `${Math.round(d.value / 1_000)}rb`
              : formatRupiah(d.value);
          const isLast = highlightLast && idx === data.length - 1;
          return (
            <div
              key={d.label}
              className="flex-1 min-w-[48px] flex flex-col items-center h-full justify-end gap-1.5"
            >
              <span className="text-[12px] sm:text-[13px] font-medium text-[var(--muted)] tabular-nums whitespace-nowrap">
                {d.value > 0 ? compact : "-"}
              </span>
              <div
                className="w-full max-w-[42px] h-full flex items-end"
                title={`${d.label}: ${formatRupiah(d.value)}`}
              >
                <div
                  className="bar-grow w-full rounded-t-lg"
                  style={{
                    height: d.value > 0 ? `${pct}%` : "3px",
                    opacity: d.value > 0 ? 1 : 0.25,
                    backgroundColor: isLast ? "var(--positive)" : "var(--accent)",
                    animationDelay: `${Math.min(idx, 8) * 45}ms`,
                  }}
                />
              </div>
            </div>
          );
        })}
      </div>
      <div className="flex gap-3 sm:gap-4 min-w-[360px] pt-2">
        {data.map((d, idx) => {
          const isLast = highlightLast && idx === data.length - 1;
          return (
            <div key={d.label} className="flex-1 min-w-[48px] text-center space-y-0.5">
              <div
                className={`text-[13px] ${
                  isLast ? "font-semibold text-[var(--positive)]" : "text-[var(--muted)]"
                }`}
              >
                {d.label}
              </div>
              {isLast && (
                <div className="inline-block rounded-full bg-[var(--positive)]/12 px-1.5 py-0.2 text-[11px] font-medium text-[var(--positive)]">
                  Lunas
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
