"""
مدیریت مسیر ذخیره‌سازی بکاپ‌ها — به‌عنوان یک «ورودی از کاربر» از طریق داشبورد
وب (نه یک مقدار ثابت توی کد یا config.json).

منطق:
  - کاربر می‌تونه از صفحه‌ی Backup در داشبورد، یک مسیر دلخواه وارد کنه.
  - این مسیر در یک فایل تنظیمات (backup_settings.json) ذخیره می‌شه تا با
    ری‌استارت برنامه از بین نره.
  - اگه کاربر هیچ‌وقت مسیری وارد نکرده باشه (یا فیلد رو خالی بذاره)، پیش‌فرض
    پوشه‌ی «Documents» کاربر ویندوز است (زیرپوشه‌ی MikrotikRouterBackups)،
    نه یک مسیر ثابت هاردکد در کد.
"""

import json
from pathlib import Path
from typing import Optional


def get_default_backups_dir() -> Path:
    """
    پوشه‌ی پیش‌فرض وقتی کاربر هیچ مسیری تعیین نکرده: Documents/MikrotikRouterBackups
    """
    return Path.home() / "Documents" / "MikrotikRouterBackups"


class BackupSettings:
    """نگه‌داری و ذخیره‌ی دائمی مسیر دلخواه کاربر برای ذخیره‌سازی بکاپ‌ها."""

    def __init__(self, settings_file: str = "backup_settings.json"):
        self.settings_file = Path(settings_file)
        self._custom_dir: Optional[str] = None
        self._load()

    def _load(self) -> None:
        if not self.settings_file.exists():
            return
        try:
            data = json.loads(self.settings_file.read_text(encoding="utf-8"))
            custom = data.get("backups_dir")
            self._custom_dir = custom.strip() if custom and custom.strip() else None
        except (OSError, json.JSONDecodeError):
            self._custom_dir = None

    def _save(self) -> None:
        try:
            self.settings_file.write_text(
                json.dumps({"backups_dir": self._custom_dir}, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            pass

    def get_backups_dir(self) -> Path:
        """مسیر فعلی مؤثر: مسیر دلخواه کاربر (اگه تعیین شده) یا پیش‌فرض Documents."""
        if self._custom_dir:
            return Path(self._custom_dir)
        return get_default_backups_dir()

    def is_default(self) -> bool:
        """آیا کاربر هیچ‌وقت مسیر دلخواهی تعیین نکرده."""
        return self._custom_dir is None

    def set_backups_dir(self, path: Optional[str]) -> Path:
        """
        تنظیم مسیر دلخواه کاربر. اگه path خالی/None باشه، برمی‌گرده به پیش‌فرض
        (Documents). مسیر جدید هم روی دیسک ساخته می‌شه (اگه وجود نداشته باشه).
        """
        self._custom_dir = path.strip() if path and path.strip() else None
        self._save()

        resolved = self.get_backups_dir()
        resolved.mkdir(parents=True, exist_ok=True)
        return resolved