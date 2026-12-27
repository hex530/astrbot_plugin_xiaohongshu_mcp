"""面板用的小型 JSON 数据存储。"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any


class JsonStore:
    """在插件数据目录里读写几个小 JSON 文件，写入用临时文件替换。"""

    def __init__(self, base_dir: str | os.PathLike[str]) -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _path(self, name: str) -> Path:
        safe_name = Path(str(name)).name
        if not safe_name or safe_name != str(name) or safe_name in (".", ".."):
            raise ValueError("数据文件名不合法。")
        return self.base_dir / safe_name

    def read(self, name: str, default: Any) -> Any:
        path = self._path(name)
        with self._lock:
            try:
                raw = path.read_text(encoding="utf-8-sig")
                if not raw.strip():
                    return default
                return json.loads(raw)
            except FileNotFoundError:
                return default
            except (OSError, json.JSONDecodeError):
                return default

    def write(self, name: str, data: Any) -> None:
        path = self._path(name)
        temp = path.with_name(path.name + ".tmp")
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with temp.open("w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(temp, path)
