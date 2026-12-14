# -*- coding: utf-8 -*-
"""独立命令行调试工具：在装入 AstrBot 前，可直接本地测试 Token/账号登录、签到与商城兑换。

示例：
    python cli.py status --token "<localStorage.key>"
    python cli.py daily --account 13800138000 --password "your_pass"
    python cli.py shop --token "<localStorage.key>"
    python cli.py exchange 1 --token "<localStorage.key>"

也支持通过环境变量传入凭据：
    GF2_AUTH_TOKEN / GF2_ACCOUNT / GF2_PASSWORD / GF2_EXCHANGE_IDS
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from crypto_utils import DEFAULT_ENCRYPTION_KEY
from gf2_client import (
    GF2APIError,
    GF2AuthError,
    GF2CommunityClient,
    format_daily_report,
    format_exchange_list,
    parse_exchange_ids,
    summarize_sign_in_record,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="《少女前线2：追放》官方社区本地调试 CLI")
    parser.add_argument(
        "action",
        choices=["daily", "signin", "status", "shop", "exchange", "auto-exchange"],
        help="执行动作：daily(全流程) / signin(签到) / status(状态) / shop(商城) / exchange(兑换指定ID) / auto-exchange(自动兑换)",
    )
    parser.add_argument("item_id", nargs="?", type=int, help="当 action=exchange 时的商品 ID")
    parser.add_argument("--token", default=os.getenv("GF2_AUTH_TOKEN", ""), help="浏览器 Authorization Token")
    parser.add_argument("--account", default=os.getenv("GF2_ACCOUNT", ""), help="社区账号（手机号或邮箱）")
    parser.add_argument("--password", default=os.getenv("GF2_PASSWORD", ""), help="社区密码")
    parser.add_argument("--key", default=os.getenv("GF2_ENCRYPTION_KEY", DEFAULT_ENCRYPTION_KEY), help="AES 加密密钥")
    parser.add_argument("--exchange-ids", default=os.getenv("GF2_EXCHANGE_IDS", "1,2,3,4,5"), help="自动兑换商品 ID（逗号分隔）")
    parser.add_argument("--no-tasks", action="store_true", help="daily 模式下跳过浏览/点赞/分享任务")
    parser.add_argument("--no-exchange", action="store_true", help="daily 模式下跳过自动兑换")
    parser.add_argument("--no-limited", action="store_true", help="不自动兑换限时商品")
    parser.add_argument("--interval", type=float, default=0.8, help="请求间隔秒数（默认 0.8）")
    return parser


async def run_cli(args: argparse.Namespace) -> int:
    try:
        import aiohttp  # noqa: F401
    except ImportError:
        print("错误：当前 Python 环境未安装 aiohttp，请先执行 `pip install aiohttp`。", file=sys.stderr)
        return 2

    client = GF2CommunityClient(
        auth_token=args.token,
        account=args.account,
        password=args.password,
        encryption_key=args.key,
        request_interval_sec=args.interval,
    )

    try:
        async with client:
            if args.action == "daily":
                report = await client.run_daily_routine(
                    enable_daily_tasks=not args.no_tasks,
                    enable_auto_exchange=not args.no_exchange,
                    exchange_ids=parse_exchange_ids(args.exchange_ids),
                    auto_exchange_limited=not args.no_limited,
                    show_exhausted_items=True,
                )
                print(format_daily_report(report))
                return 0

            profile, auth_mode, _ = await client.ensure_authenticated()

            if args.action == "signin":
                res = await client.sign_in()
                icon = "✅" if res.success else "❌"
                extra = f"（{res.rewards_text}）" if res.rewards_text else ""
                print(f"{icon} [{profile.nick_name}] {res.message}{extra}")
                return 0 if res.success else 1

            if args.action == "status":
                tasks = await client.get_task_list()
                record = await client.get_sign_in_record()
                print(f"指挥官：{profile.nick_name}（Lv.{profile.level}） | 当前积分：{profile.score} | 鉴权：{auth_mode}")
                rec_str = summarize_sign_in_record(record)
                if rec_str:
                    print(f"签到记录：{rec_str}")
                for t in tasks:
                    mark = "✅" if t.done else "▫️"
                    print(f"  {mark} {t.task_name}: {t.complete_count}/{t.max_complete_count}")
                return 0

            if args.action == "shop":
                items = await client.get_exchange_list()
                print(format_exchange_list(items, current_score=profile.score))
                return 0

            if args.action == "exchange":
                if not args.item_id:
                    print("错误：action=exchange 需要提供商品 ID，例如 `python cli.py exchange 1`", file=sys.stderr)
                    return 2
                ok, msg, _ = await client.exchange_item(args.item_id)
                print(f"{'✅' if ok else '❌'} 商品 ID:{args.item_id} {msg}")
                return 0 if ok else 1

            if args.action == "auto-exchange":
                logs = await client.run_auto_exchange(
                    parse_exchange_ids(args.exchange_ids),
                    include_limited=not args.no_limited,
                    current_score=profile.score,
                    show_exhausted=True,
                )
                for log in logs:
                    print(f"[{log.status}] ID:{log.exchange_id} {log.item_name} -> {log.message}")
                return 0
    except (GF2AuthError, GF2APIError) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1

    return 0


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_cli(args)))


if __name__ == "__main__":
    main()
