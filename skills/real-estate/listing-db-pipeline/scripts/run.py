#!/usr/bin/env python3
"""housedb 入口。不需要安裝套件，直接執行：

    python /path/to/scripts/run.py --db ~/housedb/houses.db report

會把本檔所在目錄加入 sys.path，再呼叫 housedb.cli.main。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from housedb.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
