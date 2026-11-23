"""运行 python -m mealdesk 启动桌面程序。"""

import argparse
from pathlib import Path

from mealdesk.services import TakeoutService


def main():
    parser = argparse.ArgumentParser(description="食途外卖桌面应用")
    parser.add_argument(
        "--data", type=Path, default=Path("data/mealdesk.sqlite3"), help="SQLite 数据文件，业务操作自动保存"
    )
    arguments = parser.parse_args()
    # 延迟导入使无图形环境仍可导入和测试全部业务服务。
    from mealdesk.ui import TakeoutApp  # pylint: disable=import-outside-toplevel

    TakeoutApp(TakeoutService(arguments.data)).mainloop()


if __name__ == "__main__":
    main()
