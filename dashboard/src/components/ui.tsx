"use client";

import React from "react";
import { ArrowRight, X } from "lucide-react";
import { cn } from "@/lib/utils";

type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";

export function Button({
  variant = "primary",
  size = "md",
  className,
  children,
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: ButtonVariant;
  size?: "sm" | "md";
}) {
  const base =
    "group fade-slide inline-flex items-center justify-center gap-1.5 font-medium cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed";
  const sizes = {
    sm: "h-8 px-3.5 text-[13px]",
    md: "h-9 px-4 text-[15px]",
  }[size];
  const variants: Record<ButtonVariant, string> = {
    primary: "rounded-full bg-[var(--accent)] text-white hover:bg-[var(--accent-hover)]",
    secondary:
      "rounded-full bg-[var(--surface)] text-[var(--text)] border border-[var(--border)] hover:bg-[var(--surface-hover)]",
    ghost: "rounded-lg text-[var(--accent)] hover:bg-[var(--surface)]",
    danger: "rounded-full bg-[var(--negative)] text-white hover:opacity-90",
  };
  return (
    <button className={cn(base, sizes, variants[variant], className)} {...props}>
      {children}
    </button>
  );
}

export function TextLink({
  href,
  children,
  className,
}: {
  href: string;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <a
      href={href}
      className={cn(
        "group inline-flex items-center gap-1 text-[14px] font-medium text-[var(--accent)] hover:text-[var(--accent-hover)]",
        className
      )}
    >
      <span>{children}</span>
      <ArrowRight
        size={15}
        strokeWidth={1.75}
        className="transition-transform duration-200 ease-out group-hover:translate-x-1"
      />
    </a>
  );
}

export function Card({
  className,
  interactive = true,
  style,
  children,
}: {
  className?: string;
  interactive?: boolean;
  style?: React.CSSProperties;
  children: React.ReactNode;
}) {
  return (
    <div
      style={style}
      className={cn(
        "rounded-[20px] bg-[var(--surface)] p-6 sm:p-7 border border-[var(--border)]/70",
        interactive && "card-hover",
        className
      )}
    >
      {children}
    </div>
  );
}

export function Field({
  label,
  children,
  className,
}: {
  label: string;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <label className={cn("block space-y-1.5", className)}>
      <span className="block text-[13px] font-medium text-[var(--muted)]">{label}</span>
      {children}
    </label>
  );
}

const controlClass =
  "fade-slide w-full rounded-xl border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-[15px] text-[var(--text)] outline-none focus:border-[var(--accent)] focus:ring-2 focus:ring-[var(--accent)]/20";

export function Input({
  className,
  ...props
}: React.InputHTMLAttributes<HTMLInputElement>) {
  return <input className={cn(controlClass, className)} {...props} />;
}

export function Select({
  className,
  children,
  ...props
}: React.SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select className={cn(controlClass, className)} {...props}>
      {children}
    </select>
  );
}

export function Textarea({
  className,
  ...props
}: React.TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea className={cn(controlClass, "min-h-[120px] resize-y", className)} {...props} />;
}

export function Badge({
  tone = "neutral",
  className,
  children,
}: {
  tone?: "neutral" | "positive" | "negative" | "accent" | "warning";
  className?: string;
  children: React.ReactNode;
}) {
  const styles = {
    neutral: "bg-[var(--bg)] text-[var(--muted)] border border-[var(--border)]",
    positive: "bg-[var(--positive)]/12 text-[var(--positive)]",
    negative: "bg-[var(--negative)]/12 text-[var(--negative)]",
    accent: "bg-[var(--accent)]/12 text-[var(--accent)]",
    warning: "bg-[var(--warning-bg)] text-[var(--warning)]",
  }[tone];
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-full px-2.5 py-0.5 text-[13px] font-medium",
        styles,
        className
      )}
    >
      {children}
    </span>
  );
}

export function EmptyState({
  message,
  action,
}: {
  message: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="py-10 text-center space-y-3">
      <p className="text-[15px] text-[var(--muted)]">{message}</p>
      {action}
    </div>
  );
}

export function Modal({
  open,
  title,
  onClose,
  children,
}: {
  open: boolean;
  title: string;
  onClose: () => void;
  children: React.ReactNode;
}) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-end sm:items-center justify-center bg-black/40 backdrop-blur-[2px] p-0 sm:p-4">
      <div className="fade-slide w-full sm:max-w-lg rounded-t-[20px] sm:rounded-[20px] bg-[var(--bg)] border border-[var(--border)] p-6 space-y-5 max-h-[90vh] overflow-y-auto">
        <div className="flex items-center justify-between">
          <h2 className="text-[20px] font-semibold title-tight">{title}</h2>
          <button
            onClick={onClose}
            className="rounded-full p-1.5 text-[var(--muted)] hover:bg-[var(--surface)] cursor-pointer"
            aria-label="Tutup"
          >
            <X size={18} strokeWidth={1.5} />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}
