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
}: {
  data: BarDatum[];
  height?: number;
}) {
  if (data.length === 0) return null;
  const maxVal = Math.max(...data.map((d) => d.value), 1);

  return (
    <div className="w-full overflow-x-auto pb-1">
      <div
        className="flex items-end gap-3 sm:gap-4 min-w-[360px] pt-8 border-b border-[var(--border)]"
        style={{ height }}
      >
        {data.map((d) => {
          const pct = Math.max(4, Math.round((d.value / maxVal) * 100));
          const compact =
            d.value >= 1_000_000
              ? `${(d.value / 1_000_000).toFixed(1).replace(/\.0$/, "")}jt`
              : d.value >= 1_000
              ? `${Math.round(d.value / 1_000)}rb`
              : formatRupiah(d.value);
          return (
            <div key={d.label} className="flex-1 min-w-[44px] flex flex-col items-center h-full justify-end gap-1.5">
              <span className="text-[13px] font-medium text-[var(--muted)] tabular-nums whitespace-nowrap">
                {d.value > 0 ? compact : "-"}
              </span>
              <div
                className="w-full max-w-[40px] rounded-t-lg bg-[var(--accent)] fade-slide"
                style={{ height: d.value > 0 ? `${pct}%` : "2px", opacity: d.value > 0 ? 1 : 0.25 }}
                title={`${d.label}: ${formatRupiah(d.value)}`}
              />
            </div>
          );
        })}
      </div>
      <div className="flex gap-3 sm:gap-4 min-w-[360px] pt-2">
        {data.map((d) => (
          <div key={d.label} className="flex-1 min-w-[44px] text-center text-[13px] text-[var(--muted)]">
            {d.label}
          </div>
        ))}
      </div>
    </div>
  );
}
