"""视频发布用的小工具：把 AstrBot 下载的临时文件映射到主服务能读到的路径。"""

from __future__ import annotations

from pathlib import Path


def map_video_path_for_service(
    local_path: str,
    *,
    local_data_root: str,
    service_data_dir: str,
) -> str:
    """把 AstrBot data 目录下的文件换成 xiaohongshu-mcp 看到的路径。

    只有路径确实在 AstrBot data 目录下面时才换；其他路径原样返回，
    方便用户直接传主服务能读到的绝对路径。
    """

    raw = str(local_path or "").strip()
    if not raw:
        return ""
    path = Path(raw).expanduser()
    try:
        resolved = path.resolve(strict=False)
    except (OSError, RuntimeError):
        resolved = path

    service_root_text = str(service_data_dir or "").strip()
    local_root_text = str(local_data_root or "").strip()
    if not service_root_text or not local_root_text:
        return str(resolved)

    try:
        local_root = Path(local_root_text).expanduser().resolve()
    except (OSError, RuntimeError):
        local_root = Path(local_root_text)
    try:
        relative = resolved.relative_to(local_root)
    except ValueError:
        return str(resolved)

    return str(Path(service_root_text).expanduser() / relative)
