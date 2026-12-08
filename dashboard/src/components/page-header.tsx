"use client";

import React, { useEffect, useState } from "react";
import { cn } from "@/lib/utils";

/**
 * Large page header that smoothly collapses into a compact sticky bar on mobile scroll
 * using transform + opacity only (60 fps).
 */
export function PageHeader({
  title,
  subtitle,
  action,
}: {
  title: string;
  subtitle?: string;
  action?: React.ReactNode;
}) {
  const [collapsed, setCollapsed] = useState(false);

  useEffect(() => {
    const onScroll = () => {
      setCollapsed(window.scrollY > 44);
    };
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  return (
    <>
      {/* Mobile sticky compact header */}
      <div
        className={cn(
          "md:hidden fixed top-12 inset-x-0 z-30 border-b border-[var(--border)]/70 bg-[var(--nav-bg)] backdrop-blur-md px-4 py-2 flex items-center justify-between transition-all duration-200 ease-out pointer-events-none",
          collapsed ? "opacity-100 translate-y-0 pointer-events-auto" : "opacity-0 -translate-y-2"
        )}
        aria-hidden={!collapsed}
      >
        <span className="text-[17px] font-semibold title-tight text-[var(--text)]">{title}</span>
        {action && <div className="scale-90 origin-right">{action}</div>}
      </div>

      {/* Large title */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div
          className={cn(
            "transition-all duration-200 ease-out origin-left md:!opacity-100 md:!scale-100",
            collapsed ? "opacity-25 scale-95" : "opacity-100 scale-100"
          )}
        >
          <h1 className="text-[32px] font-semibold title-tight">{title}</h1>
          {subtitle && <p className="text-[15px] text-[var(--muted)]">{subtitle}</p>}
        </div>
        {action}
      </div>
    </>
  );
}
