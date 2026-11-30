"""独占维护窗口安全 GC CLI（python3 -m mica.gc preview|run）。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from mica.knowledge.storage import StorageService
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore

DEFAULT_DATA = Path(__file__).resolve().parents[2] / "workspace-data"


def main() -> int:
    parser = argparse.ArgumentParser(description="Mica 单机独占维护窗口 GC")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("preview", help="只读生成无引用对象清理预览")
    sub.add_parser("run", help="在独占维护锁下执行清理")
    args = parser.parse_args()

    ws = WorkspaceStore(args.data_dir)
    ws.open()
    storage = StorageService(ws)
    storage.open()
    try:
        plan = storage.gc_preview()
        if args.cmd == "preview":
            print(json.dumps(plan, ensure_ascii=False, indent=2))
            return 0
        res = storage.gc_execute(plan["id"], confirm=True)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    except WorkspaceError as exc:
        parser.exit(1, f"GC 操作失败：{exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
