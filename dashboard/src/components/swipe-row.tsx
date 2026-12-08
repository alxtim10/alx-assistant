"use client";

import React, { useRef, useState } from "react";
import { Pencil, Trash2 } from "lucide-react";

/**
 * Mobile swipe-left wrapper for transaction rows revealing Edit / Hapus actions.
 * Desktop uses normal inline buttons / clicks; mobile swipe activates only on horizontal left swipe.
 */
export function SwipeRow({
  onEdit,
  onDelete,
  children,
}: {
  onEdit: () => void;
  onDelete: () => void;
  children: React.ReactNode;
}) {
  const startX = useRef<number | null>(null);
  const startY = useRef<number | null>(null);
  const locking = useRef<"x" | "y" | null>(null);
  const [offset, setOffset] = useState(0);
  const [dragging, setDragging] = useState(false);

  const MAX_OPEN = -128;

  const onTouchStart = (e: React.TouchEvent) => {
    const t = e.touches[0];
    startX.current = t.clientX;
    startY.current = t.clientY;
    locking.current = null;
    setDragging(true);
  };

  const onTouchMove = (e: React.TouchEvent) => {
    if (startX.current === null || startY.current === null) return;
    const t = e.touches[0];
    const dx = t.clientX - startX.current;
    const dy = t.clientY - startY.current;

    if (!locking.current) {
      if (Math.abs(dx) < 6 && Math.abs(dy) < 6) return;
      locking.current = Math.abs(dx) > Math.abs(dy) ? "x" : "y";
    }
    if (locking.current !== "x") return;

    const clamped = Math.max(MAX_OPEN, Math.min(0, dx));
    setOffset(clamped);
  };

  const onTouchEnd = () => {
    setDragging(false);
    if (locking.current === "x") {
      setOffset((cur) => (cur < -56 ? MAX_OPEN : 0));
    }
    startX.current = null;
    startY.current = null;
    locking.current = null;
  };

  return (
    <div className="relative overflow-hidden">
      {/* Aksi swipe di belakang (hanya tampil di mobile) */}
      <div className="md:hidden absolute inset-y-0 right-0 flex w-32">
        <button
          type="button"
          onClick={() => {
            setOffset(0);
            onEdit();
          }}
          className="flex-1 flex flex-col items-center justify-center gap-0.5 bg-[var(--accent)] text-white text-[12px] font-medium cursor-pointer"
        >
          <Pencil size={15} strokeWidth={1.5} />
          <span>Edit</span>
        </button>
        <button
          type="button"
          onClick={() => {
            setOffset(0);
            onDelete();
          }}
          className="flex-1 flex flex-col items-center justify-center gap-0.5 bg-[var(--negative)] text-white text-[12px] font-medium cursor-pointer"
        >
          <Trash2 size={15} strokeWidth={1.5} />
          <span>Hapus</span>
        </button>
      </div>

      {/* Konten utama */}
      <div
        onTouchStart={onTouchStart}
        onTouchMove={onTouchMove}
        onTouchEnd={onTouchEnd}
        className="relative bg-[var(--surface)]"
        style={{
          transform: offset !== 0 ? `translateX(${offset}px)` : undefined,
          transition: dragging ? "none" : "transform 200ms ease-out",
        }}
      >
        {children}
      </div>
    </div>
  );
}
