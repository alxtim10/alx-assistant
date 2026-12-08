const MONTHS = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"];

export function formatRupiah(amount: number, opts?: { signed?: boolean }): string {
  const n = Math.trunc(amount);
  const abs = Math.abs(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  if (n < 0) return `-Rp${abs}`;
  if (opts?.signed && n > 0) return `+Rp${abs}`;
  return `Rp${abs}`;
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  // Gunakan zona Asia/Jakarta
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Jakarta",
    year: "numeric",
    month: "numeric",
    day: "numeric",
  }).formatToParts(d);
  const get = (t: string) => Number(parts.find((p) => p.type === t)?.value || 0);
  return `${get("day")} ${MONTHS[get("month") - 1]} ${get("year")}`;
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const time = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Jakarta",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(d);
  return `${formatDate(iso)} ${time}`;
}

export function wibGreeting(): string {
  const hourStr = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Jakarta",
    hour: "numeric",
    hour12: false,
  }).format(new Date());
  const h = Number(hourStr);
  if (h >= 4 && h < 11) return "Selamat pagi";
  if (h >= 11 && h < 15) return "Selamat siang";
  if (h >= 15 && h < 18) return "Selamat sore";
  return "Selamat malam";
}

export function wibDateKey(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Jakarta",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(d);
}

export function formatDayHeading(iso: string): string {
  const key = wibDateKey(iso);
  const nowKey = wibDateKey(new Date().toISOString());
  const yestKey = wibDateKey(new Date(Date.now() - 86_400_000).toISOString());
  if (key === nowKey) return `Hari ini · ${formatDate(iso)}`;
  if (key === yestKey) return `Kemarin · ${formatDate(iso)}`;
  return formatDate(iso);
}
