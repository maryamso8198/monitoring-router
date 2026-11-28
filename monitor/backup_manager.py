"""
مدیریت بکاپ‌های MikroTik

امکانات:
- ساخت Binary Backup و Script Export
- بکاپ دستی و زمان‌بندی‌شده
- ذخیره تاریخچه بکاپ‌ها
- ذخیره بکاپ در مسیر پیش‌فرض یا مسیر سفارشی هر روتر
- ذخیره دائمی تنظیمات مسیر در backup_paths.json
- پشتیبانی از دانلود بکاپ‌های قدیمی
- مدیریت خطاهای اتصال، FTP و ذخیره فایل
"""

import json
import threading
import uuid

from datetime import datetime
from pathlib import Path
from typing import List, Optional

from api.client import MikrotikClient, MikrotikConnectionError
from api.backup import download_file_via_ftp, FtpDownloadError


# حداکثر تعداد رکورد تاریخچه برای تمام روترها
MAX_HISTORY_ENTRIES = 2000


class BackupManager:
    """مدیریت بکاپ روترها و تاریخچه آنها."""

    def __init__(
        self,
        backups_dir: str = "backups",
        history_file: str = "backup_history.json",
        paths_config: str = "monitor/backup_paths.json",
    ):
        # مسیر پیش‌فرض ذخیره بکاپ‌ها
        self.backups_dir = Path(backups_dir).resolve()
        self.backups_dir.mkdir(parents=True, exist_ok=True)

        # فایل تاریخچه بکاپ
        self.history_file = Path(history_file)

        # فایل تنظیمات مسیرهای سفارشی
        self.paths_config = Path(paths_config)

        # Lock برای جلوگیری از تداخل عملیات
        self._lock = threading.Lock()

        # تاریخچه
        self._history: List[dict] = []

        # مسیرهای سفارشی روترها
        self._custom_paths: dict = {}

        # بارگذاری اطلاعات ذخیره‌شده
        self._load_history()
        self._load_custom_paths()

    # --------------------------------------------------
    # HISTORY MANAGEMENT
    # --------------------------------------------------

    def _load_history(self) -> None:
        """بارگذاری تاریخچه از فایل JSON."""

        if not self.history_file.exists():
            return

        try:
            with open(self.history_file, "r", encoding="utf-8") as file:
                data = json.load(file)

            if isinstance(data, list):
                self._history = data
            else:
                self._history = []

        except (json.JSONDecodeError, OSError) as exc:
            print(f"[ERROR] Cannot load backup history: {exc}")
            self._history = []

    def _save_history(self) -> None:
        """ذخیره تاریخچه به صورت اتمیک."""

        try:
            self.history_file.parent.mkdir(parents=True, exist_ok=True)

            temp_file = self.history_file.with_suffix(
                self.history_file.suffix + ".tmp"
            )

            with open(temp_file, "w", encoding="utf-8") as file:
                json.dump(
                    self._history,
                    file,
                    indent=2,
                    ensure_ascii=False,
                )

            temp_file.replace(self.history_file)

        except OSError as exc:
            print(f"[ERROR] Cannot save backup history: {exc}")

    def get_history(
        self,
        router_id: Optional[str] = None,
    ) -> List[dict]:
        """
        دریافت تاریخچه بکاپ‌ها.
        اگر router_id داده شود، فقط تاریخچه همان روتر برمی‌گردد.
        """

        with self._lock:
            if router_id:
                return [
                    entry.copy()
                    for entry in self._history
                    if entry.get("router_id") == router_id
                ]

            return [entry.copy() for entry in self._history]

    # --------------------------------------------------
    # CUSTOM BACKUP PATH MANAGEMENT
    # --------------------------------------------------

    def _load_custom_paths(self) -> None:
        """بارگذاری مسیرهای سفارشی از فایل JSON."""

        if not self.paths_config.exists():
            return

        try:
            with open(self.paths_config, "r", encoding="utf-8") as file:
                data = json.load(file)

            if isinstance(data, dict):
                self._custom_paths = data
            else:
                self._custom_paths = {}

        except (json.JSONDecodeError, OSError) as exc:
            print(f"[ERROR] Cannot load backup paths: {exc}")
            self._custom_paths = {}

    def _save_custom_paths(self) -> None:
        """ذخیره تنظیمات مسیرهای سفارشی به صورت اتمیک."""

        self.paths_config.parent.mkdir(parents=True, exist_ok=True)

        temp_file = self.paths_config.with_suffix(".tmp")

        with open(temp_file, "w", encoding="utf-8") as file:
            json.dump(
                self._custom_paths,
                file,
                indent=2,
                ensure_ascii=False,
            )

        temp_file.replace(self.paths_config)

    def get_router_backup_directory(self, router_id: str) -> Path:
        """دریافت مسیر نهایی ذخیره بکاپ یک روتر."""

        with self._lock:
            custom_path = self._custom_paths.get(router_id)

        if custom_path:
            return Path(custom_path).expanduser()

        return self.backups_dir / router_id

    def get_backup_path_setting(self, router_id: str) -> str:
        """دریافت مسیر فعلی ذخیره‌سازی برای نمایش در رابط وب."""

        with self._lock:
            custom_path = self._custom_paths.get(router_id)

        if custom_path:
            return str(Path(custom_path).expanduser())

        return str((self.backups_dir / router_id).resolve())

    def set_router_backup_directory(
        self,
        router_id: str,
        path: str,
    ) -> str:
        """تعیین مسیر ذخیره بکاپ برای یک روتر."""

        if not router_id:
            raise ValueError("Router ID is required.")

        if not isinstance(path, str) or not path.strip():
            raise ValueError("Storage path is required.")

        new_path = Path(path.strip()).expanduser()

        try:
            # ایجاد مسیر در صورت عدم وجود
            new_path.mkdir(parents=True, exist_ok=True)

            if not new_path.is_dir():
                raise ValueError("Selected path is not a directory.")

            # تست دسترسی نوشتن
            test_file = new_path / f".backup_write_test_{uuid.uuid4().hex}"

            test_file.touch()
            test_file.unlink()

            resolved_path = str(new_path.resolve())

        except OSError as exc:
            raise ValueError(f"Cannot use storage path: {exc}") from exc

        # تغییر تنظیمات به صورت thread-safe
        with self._lock:
            old_path = self._custom_paths.get(router_id)
            self._custom_paths[router_id] = resolved_path

            try:
                self._save_custom_paths()

            except Exception:
                # اگر ذخیره تنظیمات شکست خورد، تغییر را برگردان
                if old_path is None:
                    self._custom_paths.pop(router_id, None)
                else:
                    self._custom_paths[router_id] = old_path

                raise

        return resolved_path

    # --------------------------------------------------
    # BACKUP CREATION
    # --------------------------------------------------

    def create_backup(
        self,
        router_id: str,
        router_cfg: dict,
        backup_type: str,
        triggered_by: str = "manual",
    ) -> dict:
        """
        ایجاد بکاپ Binary یا Script از MikroTik.

        triggered_by:
            manual    -> بکاپ دستی
            scheduled -> بکاپ زمان‌بندی‌شده

        این متد در صورت شکست، یک رکورد failed در History ثبت می‌کند.
        """

        entry_id = uuid.uuid4().hex[:12]

        now = datetime.now()
        created_at = now.strftime("%Y-%m-%d %H:%M:%S")
        timestamp = now.strftime("%Y%m%d_%H%M%S")

        # تعیین پسوند فایل
        if backup_type == "script":
            extension = "rsc"
        elif backup_type == "binary":
            extension = "backup"
        else:
            raise ValueError(
                "backup_type must be 'binary' or 'script'"
            )

        local_filename = f"{timestamp}_{backup_type}.{extension}"

        # مسیر ذخیره‌سازی برای این روتر
        router_dir = self.get_router_backup_directory(router_id)

        # مسیر فایل بکاپ
        local_path = router_dir / local_filename

        entry = {
            "id": entry_id,
            "router_id": router_id,
            "type": backup_type,
            "filename": local_filename,
            "created_at": created_at,
            "triggered_by": triggered_by,
            "status": "success",
            "size_bytes": 0,
            "error": None,
            "file_path": str(local_path.resolve()),
        }

        client = None

        try:
            # ایجاد دایرکتوری
            router_dir.mkdir(parents=True, exist_ok=True)

            # اتصال به MikroTik
            client = MikrotikClient(
                host=router_cfg["host"],
                username=router_cfg["username"],
                password=router_cfg.get("password", ""),
                port=router_cfg.get("port", 8728),
                use_ssl=router_cfg.get("use_ssl", False),
                ssl_port=router_cfg.get("ssl_port", 8729),
                timeout=router_cfg.get("timeout", 10),
            )

            client.connect()

            # ایجاد فایل بکاپ روی روتر
            if backup_type == "script":
                remote_filename = client.create_script_export(
                    name=timestamp
                )
            else:
                remote_filename = client.create_binary_backup(
                    name=timestamp
                )

            # دانلود فایل بکاپ از FTP
            file_bytes = download_file_via_ftp(
                host=router_cfg["host"],
                username=router_cfg["username"],
                password=router_cfg.get("password", ""),
                remote_filename=remote_filename,
                port=router_cfg.get("ftp_port", 25),
            )

            # حذف فایل موقت از روتر
            client.remove_file(remote_filename)

            # ذخیره فایل روی سیستم
            with open(local_path, "wb") as file:
                file.write(file_bytes)

            entry["size_bytes"] = len(file_bytes)

        except (MikrotikConnectionError, FtpDownloadError) as exc:
            entry["status"] = "failed"
            entry["error"] = str(exc)

        except Exception as exc:
            entry["status"] = "failed"
            entry["error"] = f"Unexpected error: {exc}"

        finally:
            if client is not None:
                try:
                    client.close()
                except Exception as exc:
                    print(f"[WARNING] Error closing MikroTik client: {exc}")

        # ثبت در تاریخچه
        with self._lock:
            self._history.insert(0, entry)

            # محدود کردن حجم History
            self._history = self._history[:MAX_HISTORY_ENTRIES]

            self._save_history()

        return entry

    # --------------------------------------------------
    # BACKUP FILE LOOKUP
    # --------------------------------------------------

    def get_backup_file_path(
        self,
        entry_id: str,
    ) -> Optional[Path]:
        """
        پیدا کردن فایل بکاپ بر اساس ID.

        پشتیبانی:
        - فایل‌های جدید در مسیر سفارشی
        - فایل‌های جدید در مسیر پیش‌فرض
        - بکاپ‌های قدیمی که file_path ندارند
        """

        with self._lock:
            for entry in self._history:

                if entry.get("id") != entry_id:
                    continue

                # مسیر ثبت‌شده در History (نسخه‌های جدید)
                saved_path = entry.get("file_path")

                if saved_path:
                    path = Path(saved_path)
                    return path if path.is_file() else None

                # سازگاری با History قدیمی
                legacy_path = (
                    self.backups_dir
                    / entry["router_id"]
                    / entry["filename"]
                )

                return legacy_path if legacy_path.is_file() else None

        return None