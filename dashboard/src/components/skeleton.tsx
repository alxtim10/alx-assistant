"use client";

import React from "react";
import { cn } from "@/lib/utils";

export function SkeletonBox({ className }: { className?: string }) {
  return (
    <div
      className={cn("skeleton-pulse rounded-xl bg-[var(--border)]/65", className)}
      aria-hidden="true"
    />
  );
}

export function OverviewSkeleton() {
  return (
    <div className="grid grid-cols-1 lg:grid-cols-4 gap-5">
      {/* Hero 3-col */}
      <div className="lg:col-span-3 rounded-[20px] bg-[var(--surface)] p-7 space-y-5 border border-[var(--border)]/70">
        <SkeletonBox className="h-4 w-36" />
        <SkeletonBox className="h-12 w-64" />
        <SkeletonBox className="h-14 w-full" />
        <SkeletonBox className="h-4 w-56" />
      </div>
      {/* Payday ring 1-col */}
      <div className="lg:col-span-1 rounded-[20px] bg-[var(--surface)] p-7 flex flex-col items-center justify-center gap-4 border border-[var(--border)]/70">
        <SkeletonBox className="h-24 w-24 rounded-full" />
        <SkeletonBox className="h-4 w-28" />
      </div>
      {/* Cycle expense & debt payoff */}
      <div className="lg:col-span-2 rounded-[20px] bg-[var(--surface)] p-7 space-y-4 border border-[var(--border)]/70">
        <SkeletonBox className="h-5 w-44" />
        <SkeletonBox className="h-9 w-48" />
        <SkeletonBox className="h-3 w-full rounded-full" />
        <div className="space-y-2.5 pt-2">
          <SkeletonBox className="h-4 w-full" />
          <SkeletonBox className="h-4 w-5/6" />
          <SkeletonBox className="h-4 w-4/6" />
        </div>
      </div>
      <div className="lg:col-span-2 rounded-[20px] bg-[var(--surface)] p-7 space-y-4 border border-[var(--border)]/70">
        <SkeletonBox className="h-5 w-36" />
        <SkeletonBox className="h-9 w-40" />
        <SkeletonBox className="h-3 w-full rounded-full" />
        <SkeletonBox className="h-4 w-52" />
      </div>
      {/* Bills + Accounts */}
      <div className="lg:col-span-2 rounded-[20px] bg-[var(--surface)] p-7 space-y-3 border border-[var(--border)]/70">
        <SkeletonBox className="h-5 w-40" />
        <SkeletonBox className="h-10 w-full" />
        <SkeletonBox className="h-10 w-full" />
      </div>
      <div className="lg:col-span-2 rounded-[20px] bg-[var(--surface)] p-7 space-y-3 border border-[var(--border)]/70">
        <SkeletonBox className="h-5 w-32" />
        <SkeletonBox className="h-9 w-full" />
        <SkeletonBox className="h-9 w-full" />
      </div>
    </div>
  );
}

export function TransactionsSkeleton() {
  return (
    <div className="space-y-4">
      {[0, 1].map((g) => (
        <div
          key={g}
          className="rounded-[20px] bg-[var(--surface)] p-5 space-y-3.5 border border-[var(--border)]/70"
        >
          <div className="flex justify-between">
            <SkeletonBox className="h-4 w-28" />
            <SkeletonBox className="h-4 w-24" />
          </div>
          {[0, 1, 2].map((r) => (
            <div key={r} className="flex items-center justify-between gap-3 py-1.5">
              <div className="flex items-center gap-3">
                <SkeletonBox className="h-9 w-9 rounded-full" />
                <div className="space-y-1.5">
                  <SkeletonBox className="h-4 w-36" />
                  <SkeletonBox className="h-3 w-24" />
                </div>
              </div>
              <SkeletonBox className="h-4 w-24" />
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

export function InstallmentsSkeleton() {
  return (
    <div className="space-y-6">
      <div className="rounded-[20px] bg-[var(--surface)] p-7 space-y-4 border border-[var(--border)]/70">
        <SkeletonBox className="h-5 w-48" />
        <SkeletonBox className="h-40 w-full" />
      </div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
        {[0, 1].map((i) => (
          <div
            key={i}
            className="rounded-[20px] bg-[var(--surface)] p-7 space-y-4 border border-[var(--border)]/70"
          >
            <div className="flex items-center gap-4">
              <SkeletonBox className="h-20 w-20 rounded-full shrink-0" />
              <div className="space-y-2 flex-1">
                <SkeletonBox className="h-5 w-40" />
                <SkeletonBox className="h-4 w-28" />
              </div>
            </div>
            <SkeletonBox className="h-9 w-full" />
            <SkeletonBox className="h-9 w-full" />
          </div>
        ))}
      </div>
    </div>
  );
}
