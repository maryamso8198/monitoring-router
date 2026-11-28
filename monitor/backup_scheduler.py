
"""
زمان‌بندی خودکار بکاپ روترها.

frequency:
- daily: هر روز
- selected_days: روزهای انتخابی هفته
- weekly: یک روز مشخص در هر هفته
- monthly: یک روز مشخص در هر ماه

زمان‌بندی بر اساس ساعت محلی سرور اجراکننده برنامه است.
"""

import json
import threading
import calendar
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

from monitor.backup_manager import BackupManager


DEFAULT_SCHEDULE = {
    "enabled": False,
    "time": "02:00",
    "type": "binary",
    "frequency": "daily",
    "days_of_week": [],
    "weekly_day": 0,
    "month_day": 1,
    "last_run_date": None,
}


VALID_FREQUENCIES = {
    "daily",
    "selected_days",
    "weekly",
    "monthly",
}

VALID_BACKUP_TYPES = {"binary", "script", "both"}

# datetime.weekday(): دوشنبه=0 تا یکشنبه=6
WEEKDAYS = set(range(7))


class BackupScheduler:
    """اجرای بکاپ بر اساس زمان‌بندی ذخیره‌شده برای هر روتر."""

    def __init__(
        self,
        routers_config: Dict[str, dict],
        backup_manager: BackupManager,
        schedule_file: str = "backup_schedules.json",
        check_interval_seconds: int = 60,
    ):
        self.routers_config = routers_config
        self.backup_manager = backup_manager
        self.schedule_file = Path(schedule_file)
        self.check_interval_seconds = check_interval_seconds

        self._lock = threading.Lock()
        self._schedules: Dict[str, dict] = {}
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

        self._load_schedules()

    def _load_schedules(self) -> None:
        if not self.schedule_file.exists():
            return

        try:
            with open(self.schedule_file, "r", encoding="utf-8") as file:
                saved = json.load(file)

            if isinstance(saved, dict):
                for router_id, schedule in saved.items():
                    if isinstance(schedule, dict):
                        # تنظیمات قدیمی هم حفظ می‌شوند.
                        self._schedules[router_id] = {
                            **DEFAULT_SCHEDULE,
                            **schedule,
                        }
        except (json.JSONDecodeError, OSError):
            self._schedules = {}

    def _save_schedules(self) -> None:
        try:
            self.schedule_file.parent.mkdir(parents=True, exist_ok=True)
            temp_file = self.schedule_file.with_suffix(".tmp")

            with open(temp_file, "w", encoding="utf-8") as file:
                json.dump(
                    self._schedules,
                    file,
                    indent=2,
                    ensure_ascii=False,
                )

            temp_file.replace(self.schedule_file)
        except OSError as exc:
            print(f"[ERROR] Cannot save backup schedules: {exc}")

    def get_schedule(self, router_id: str) -> dict:
        with self._lock:
            schedule = {
                **DEFAULT_SCHEDULE,
                **self._schedules.get(router_id, {}),
            }

            # کپی مستقل برای جلوگیری از تغییر ناخواسته تنظیمات داخلی
            schedule["days_of_week"] = list(
                schedule.get("days_of_week") or []
            )
            return schedule

    def get_all_schedules(self) -> Dict[str, dict]:
        with self._lock:
            return {
                router_id: {
                    **DEFAULT_SCHEDULE,
                    **schedule,
                    "days_of_week": list(
                        schedule.get("days_of_week") or []
                    ),
                }
                for router_id, schedule in self._schedules.items()
            }

    def set_schedule(
        self,
        router_id: str,
        enabled: bool,
        time_str: str,
        backup_type: str,
        frequency: str = "daily",
        days_of_week=None,
        weekly_day: int = 0,
        month_day: int = 1,
    ) -> None:
        """اعتبارسنجی و ذخیره تنظیمات زمان‌بندی."""

        try:
            datetime.strptime(time_str, "%H:%M")
        except (ValueError, TypeError):
            raise ValueError("زمان باید با فرمت HH:MM باشد.")

        if frequency not in VALID_FREQUENCIES:
            raise ValueError("نوع زمان‌بندی نامعتبر است.")

        if backup_type not in VALID_BACKUP_TYPES:
            raise ValueError("نوع بکاپ نامعتبر است.")

        try:
            weekly_day = int(weekly_day)
            month_day = int(month_day)
            days = sorted(set(int(day) for day in (days_of_week or [])))
        except (ValueError, TypeError):
            raise ValueError("روز انتخاب‌شده نامعتبر است.")

        if weekly_day not in WEEKDAYS:
            raise ValueError("روز هفته باید بین 0 تا 6 باشد.")

        if not 1 <= month_day <= 31:
            raise ValueError("روز ماه باید بین 1 تا 31 باشد.")

        if any(day not in WEEKDAYS for day in days):
            raise ValueError("روزهای هفته نامعتبر هستند.")

        if frequency == "selected_days" and not days:
            raise ValueError("حداقل یک روز از هفته را انتخاب کن.")

        with self._lock:
            existing = {
                **DEFAULT_SCHEDULE,
                **self._schedules.get(router_id, {}),
            }

            self._schedules[router_id] = {
                "enabled": bool(enabled),
                "time": time_str,
                "type": backup_type,
                "frequency": frequency,
                "days_of_week": days,
                "weekly_day": weekly_day,
                "month_day": month_day,
                "last_run_date": existing.get("last_run_date"),
            }

            self._save_schedules()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name="backup-scheduler",
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._check_and_run()
            except Exception as exc:
                print(f"[ERROR] Backup scheduler error: {exc}")

            self._stop_event.wait(self.check_interval_seconds)

    @staticmethod
    def _is_scheduled_day(schedule: dict, now: datetime) -> bool:
        frequency = schedule.get("frequency", "daily")

        if frequency == "daily":
            return True

        if frequency == "selected_days":
            days = schedule.get("days_of_week") or []
            return now.weekday() in days

        if frequency == "weekly":
            return now.weekday() == int(schedule.get("weekly_day", 0))

        if frequency == "monthly":
            requested_day = int(schedule.get("month_day", 1))
            last_day_of_month = calendar.monthrange(
                now.year, now.month
            )[1]

            # اگر روز 29، 30 یا 31 در ماه وجود نداشته باشد،
            # بکاپ در آخرین روز همان ماه اجرا می‌شود.
            actual_day = min(requested_day, last_day_of_month)
            return now.day == actual_day

        return False

    def _check_and_run(self) -> None:
        now = datetime.now()
        current_time = now.strftime("%H:%M")
        today = now.strftime("%Y-%m-%d")

        with self._lock:
            items = [
                (router_id, dict(schedule))
                for router_id, schedule in self._schedules.items()
            ]

        for router_id, schedule in items:
            if not schedule.get("enabled"):
                continue

            if schedule.get("time") != current_time:
                continue

            if schedule.get("last_run_date") == today:
                continue

            if not self._is_scheduled_day(schedule, now):
                continue

            router_cfg = self.routers_config.get(router_id)
            if not router_cfg:
                continue

            # ثبت تاریخ قبل از اجرا مانع اجرای هم‌زمان دوباره می‌شود.
            with self._lock:
                current = self._schedules.get(router_id)

                if (
                    not current
                    or not current.get("enabled")
                    or current.get("last_run_date") == today
                ):
                    continue

                if (
                    current.get("time") != current_time
                    or not self._is_scheduled_day(current, now)
                ):
                    continue

                current["last_run_date"] = today
                self._save_schedules()

            backup_type = schedule.get("type", "binary")
            types_to_run = (
                ["binary", "script"]
                if backup_type == "both"
                else [backup_type]
            )

            for backup_format in types_to_run:
                if self._stop_event.is_set():
                    break

                print(
                    f"[SCHEDULE] Backup for {router_id} "
                    f"({backup_format}) at {current_time}"
                )

                try:
                    self.backup_manager.create_backup(
                        router_id,
                        router_cfg,
                        backup_format,
                        triggered_by="scheduled",
                    )
                except Exception as exc:
                    print(
                        f"[ERROR] Backup failed for {router_id} "
                        f"({backup_format}): {exc}"
                    )
