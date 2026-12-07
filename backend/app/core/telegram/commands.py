from __future__ import annotations

# Command M0: hanya /start dan /help. Command modul (mis. /today) didaftarkan modul lewat
# Module.commands di milestone berikutnya. Command dijalankan TANPA LLM.


def parse_command(text: str) -> str:
    """'/Help@xander_bot arg' -> 'help'"""
    first = text.strip().split(maxsplit=1)[0]
    return first.lstrip("/").split("@", 1)[0].lower()


def run_command(name: str, bot_name: str, help_lines: list[str] | None = None) -> str:
    if name in ("start", "help"):
        if help_lines:
            return (
                f"Halo, aku {bot_name}. Ngobrol aja seperti biasa, mis. 'nasgor 20k'.\n"
                "Perintah:\n" + "\n".join(help_lines)
            )
        return (
            f"Halo, aku {bot_name}. Ngobrol aja seperti biasa.\n"
            "Untuk saat ini aku baru bisa mengobrol; fitur lain (keuangan, reminder, "
            "notes) menyusul."
        )
    return "Perintah itu belum tersedia."
