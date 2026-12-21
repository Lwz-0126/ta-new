"""清理过期的 Agent 运行记录与消息（运维工具，不属于应用运行时）。

用途：agent_run / agent_message 会随对话无限增长。本脚本按 created_at 删除超过
保留期的明细行，会话本身保留（标题轻量，且是历史列表入口）。

用法：
    uv run purge-agent-data                 # 用 .env 里的 AGENT_RETENTION_DAYS
    uv run purge-agent-data --days 30       # 命令行覆盖保留天数
    uv run purge-agent-data --days 0        # 不清理（默认配置也是 0）

建议用系统定时任务每日执行；单 worker 部署下与在线请求共用同一个 SQLite 文件即可。
"""

import argparse

from core.config import settings
from core.database import Session, enging
from modules.agent.service import purge_old_data


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="purge-agent-data",
        description="删除超过保留期的 Agent 运行记录与消息",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=settings.agent_retention_days,
        help=f"保留天数，<=0 表示不清理（默认 {settings.agent_retention_days}）",
    )
    args = parser.parse_args()

    if args.days <= 0:
        print("保留天数 <= 0，未执行清理（如需清理请设置 --days 或 AGENT_RETENTION_DAYS）")
        return

    with Session(enging) as db:
        removed = purge_old_data(db, args.days)
    print(
        f"已清理 {args.days} 天前的数据："
        f"运行记录 {removed['runs']} 条，消息 {removed['messages']} 条"
    )


if __name__ == "__main__":
    main()
