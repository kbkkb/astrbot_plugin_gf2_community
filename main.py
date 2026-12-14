# -*- coding: utf-8 -*-
"""《少女前线2：追放》官方社区自动签到与积分兑换 AstrBot 插件。"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, register

from .crypto_utils import DEFAULT_ENCRYPTION_KEY
from .gf2_client import (
    GF2APIError,
    GF2AuthError,
    GF2CommunityClient,
    format_daily_report,
    format_exchange_list,
    normalize_token,
    parse_exchange_ids,
    summarize_sign_in_record,
)

BEIJING_TZ = timezone(timedelta(hours=8))

HELP_TEXT = """【少前2社区助手 · 指令说明】
/gf2 或 /gf2 每日 — 执行完整流程（签到 + 每日任务 + 自动兑换）
/gf2 签到 — 仅执行社区每日签到
/gf2 状态 — 查看社区等级、积分、今日任务进度与定时状态
/gf2 兑换 — 查看积分商城全部商品及 ID
/gf2 兑换 <ID> — 手动兑换指定商品（例如 /gf2 兑换 1）
/gf2 兑换 自动 — 按配置顺序执行一次自动兑换
/gf2 绑定推送 — 将当前会话设为定时任务推送目标
/gf2 解绑推送 — 取消定时任务结果推送
/gf2 帮助 — 查看本说明

【如何获取浏览器 Token（推荐）】
1. 浏览器登录 https://gf2-bbs.exiliumgf.com/
2. 按 F12 打开开发者工具 -> Console（控制台）
3. 执行 localStorage.getItem('key') 并复制输出结果
4. 在 AstrBot 插件配置中填入 auth_token（也可同时填写账号密码作为 Token 过期自动续登备选）"""


def parse_schedule_time(raw: str) -> Optional[Tuple[int, int]]:
    """解析 HH:MM 格式的定时时间，无效时返回 None。"""
    text = str(raw or "").strip().replace("：", ":")
    parts = text.split(":")
    if len(parts) != 2:
        return None
    if not (parts[0].isdigit() and parts[1].isdigit()):
        return None
    hour, minute = int(parts[0]), int(parts[1])
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


@register(
    "astrbot_plugin_gf2_community",
    "Custom",
    "《少女前线2：追放》官方社区自动签到、每日任务与积分商城兑换插件",
    "1.0.0",
)
class GF2CommunityPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self._run_lock = asyncio.Lock()
        self._cached_token: str = normalize_token(str(config.get("auth_token", "")))
        self._cached_account: str = str(config.get("account", "")).strip()
        self._scheduler_task: Optional[asyncio.Task] = None
        self._last_scheduled_date: Optional[str] = None
        self._ensure_scheduler_started()

    async def initialize(self) -> None:
        """AstrBot 异步初始化钩子（兼容 v3.5+ / v4.x）。"""
        self._ensure_scheduler_started()

    def _ensure_scheduler_started(self) -> None:
        if self._scheduler_task is not None and not self._scheduler_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._scheduler_task = loop.create_task(self._schedule_loop())
        logger.info("少前2社区助手：定时调度协程已启动。")

    async def terminate(self) -> None:
        """插件重载或卸载时清理后台定时任务。"""
        if self._scheduler_task is not None and not self._scheduler_task.done():
            self._scheduler_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._scheduler_task
            self._scheduler_task = None
            logger.info("少前2社区助手：定时调度协程已停止。")

    def _build_client(self) -> GF2CommunityClient:
        config_token = normalize_token(str(self.config.get("auth_token", "")))
        account = str(self.config.get("account", "")).strip()
        password = str(self.config.get("password", ""))

        # 纯账号密码模式下若更换了账号，清空旧账号的内存缓存 Token
        if not config_token and account != self._cached_account:
            self._cached_token = ""
            self._cached_account = account

        # 若用户在 WebUI 更新了 auth_token，则优先采用新配置；否则复用内存刷新后的 Token
        effective_token = config_token or self._cached_token
        if config_token and self._cached_token and config_token != self._cached_token:
            effective_token = config_token
            self._cached_token = config_token
        encryption_key = (
            str(self.config.get("encryption_key", DEFAULT_ENCRYPTION_KEY)).strip()
            or DEFAULT_ENCRYPTION_KEY
        )
        try:
            interval = float(self.config.get("request_interval_sec", 0.8))
        except (TypeError, ValueError):
            interval = 0.8

        return GF2CommunityClient(
            auth_token=effective_token,
            account=account,
            password=password,
            encryption_key=encryption_key,
            request_interval_sec=interval,
        )

    def _remember_refreshed_token(self, new_token: Optional[str]) -> None:
        if not new_token:
            return
        self._cached_token = new_token
        # 仅当用户原本填写过 auth_token 时同步写回配置，避免打扰纯账号密码模式
        if normalize_token(str(self.config.get("auth_token", ""))):
            try:
                self.config["auth_token"] = new_token
                self._save_config_safely()
            except Exception as exc:
                logger.warning(f"少前2社区助手：回写刷新后的 Token 失败: {exc}")

    def _save_config_safely(self) -> None:
        save_fn = getattr(self.config, "save_config", None)
        if callable(save_fn):
            save_fn()

    def _has_credentials(self) -> bool:
        token = normalize_token(str(self.config.get("auth_token", ""))) or self._cached_token
        account = str(self.config.get("account", "")).strip()
        password = str(self.config.get("password", ""))
        return bool(token or (account and password))

    async def _execute_daily_and_format(self) -> str:
        async with self._run_lock:
            enable_tasks = bool(self.config.get("enable_daily_tasks", True))
            enable_exchange = bool(self.config.get("enable_auto_exchange", True))
            exchange_ids = parse_exchange_ids(self.config.get("exchange_ids", "1,2,3,4,5"))
            auto_limited = bool(self.config.get("auto_exchange_limited", True))
            show_exhausted = bool(self.config.get("show_exhausted_items", False))

            async with self._build_client() as client:
                report = await client.run_daily_routine(
                    enable_daily_tasks=enable_tasks,
                    enable_auto_exchange=enable_exchange,
                    exchange_ids=exchange_ids,
                    auto_exchange_limited=auto_limited,
                    show_exhausted_items=show_exhausted,
                )
                self._remember_refreshed_token(report.refreshed_token)
                return format_daily_report(report)

    async def _schedule_loop(self) -> None:
        """每 20 秒检查一次北京时间，动态适配 WebUI 配置变更且每日最多触发一次。"""
        while True:
            try:
                await asyncio.sleep(20)
                if not bool(self.config.get("enable_schedule", True)):
                    continue
                if not self._has_credentials():
                    continue

                parsed = parse_schedule_time(str(self.config.get("schedule_time", "08:10")))
                if parsed is None:
                    continue

                now_bj = datetime.now(BEIJING_TZ)
                today_key = now_bj.strftime("%Y-%m-%d")
                if self._last_scheduled_date == today_key:
                    continue

                target_h, target_m = parsed
                if now_bj.hour == target_h and now_bj.minute == target_m:
                    self._last_scheduled_date = today_key
                    logger.info(f"少前2社区助手：触发每日定时任务（北京时间 {today_key} {target_h:02d}:{target_m:02d}）。")
                    try:
                        text = await self._execute_daily_and_format()
                    except (GF2AuthError, GF2APIError) as exc:
                        text = f"【少前2社区每日助手 · 定时执行失败】\n❌ {exc}"
                    except Exception as exc:
                        logger.error(f"少前2社区助手：定时任务异常: {exc}")
                        text = f"【少前2社区每日助手 · 定时执行异常】\n❌ {type(exc).__name__}: {exc}"

                    logger.info(f"少前2社区助手定时结果：\n{text}")
                    await self._push_schedule_result(text)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error(f"少前2社区助手：调度循环出现异常: {exc}")

    async def _push_schedule_result(self, text: str) -> None:
        push_umo = str(self.config.get("push_umo", "")).strip()
        if not push_umo:
            return
        try:
            chain = MessageChain().message(text)
            await self.context.send_message(push_umo, chain)
        except Exception as exc:
            logger.error(f"少前2社区助手：推送定时结果到 {push_umo} 失败: {exc}")

    @filter.command("gf2")
    async def cmd_gf2(self, event: AstrMessageEvent):
        """少前2官方社区助手主命令，发送 /gf2 帮助 查看全部子指令。"""
        self._ensure_scheduler_started()

        parts = (event.message_str or "").strip().split()
        sub = parts[1] if len(parts) >= 2 else "每日"
        arg2 = parts[2] if len(parts) >= 3 else ""

        if sub in {"帮助", "help", "-h"}:
            yield event.plain_result(HELP_TEXT)
            return

        if sub in {"绑定推送", "绑定"}:
            umo = getattr(event, "unified_msg_origin", "")
            if not umo:
                yield event.plain_result("❌ 未能获取当前会话标识（unified_msg_origin）。")
                return
            self.config["push_umo"] = umo
            self._save_config_safely()
            schedule_on = bool(self.config.get("enable_schedule", True))
            sched_time = str(self.config.get("schedule_time", "08:10"))
            yield event.plain_result(
                f"✅ 已将当前会话绑定为少前2社区定时推送目标。\n"
                f"定时开关：{'开启' if schedule_on else '关闭'}（每日北京时间 {sched_time}）"
            )
            return

        if sub in {"解绑推送", "解绑"}:
            self.config["push_umo"] = ""
            self._save_config_safely()
            yield event.plain_result("✅ 已取消少前2社区定时任务消息推送。")
            return

        if not self._has_credentials():
            yield event.plain_result(
                "❌ 尚未配置少前2社区鉴权信息。\n"
                "请在 AstrBot 插件管理中填写 auth_token（推荐）或 社区账号与密码，发送 /gf2 帮助 查看获取方法。"
            )
            return

        # --- 只读指令（不占用互斥锁） ---
        if sub in {"状态", "status"}:
            try:
                async with self._build_client() as client:
                    profile, auth_mode, refreshed = await client.ensure_authenticated()
                    self._remember_refreshed_token(refreshed)
                    tasks = await client.get_task_list()
                    record = await client.get_sign_in_record()
            except (GF2AuthError, GF2APIError) as exc:
                yield event.plain_result(f"❌ 查询失败：{exc}")
                return

            lines = [
                "【少前2社区状态】",
                f"指挥官：{profile.nick_name}（Lv.{profile.level}）",
                f"当前积分：{profile.score}",
                f"鉴权方式：{'浏览器 Token' if auth_mode == 'token' else '账号密码登录'}",
            ]
            rec_summary = summarize_sign_in_record(record)
            if rec_summary:
                lines.append(f"签到记录：{rec_summary}")
            if tasks:
                lines.append("今日任务：")
                for t in tasks:
                    mark = "✅" if t.done else "▫️"
                    lines.append(f"  {mark} {t.task_name}：{t.complete_count}/{t.max_complete_count}")
            sched_on = bool(self.config.get("enable_schedule", True))
            sched_time = str(self.config.get("schedule_time", "08:10"))
            push_bound = "已绑定" if str(self.config.get("push_umo", "")).strip() else "未绑定"
            lines.append(f"定时任务：{'开启' if sched_on else '关闭'}（北京时间 {sched_time}，推送{push_bound}）")
            yield event.plain_result("\n".join(lines))
            return

        if sub in {"兑换", "商城", "shop"} and not arg2:
            try:
                async with self._build_client() as client:
                    profile, _, refreshed = await client.ensure_authenticated()
                    self._remember_refreshed_token(refreshed)
                    items = await client.get_exchange_list()
            except (GF2AuthError, GF2APIError) as exc:
                yield event.plain_result(f"❌ 获取商品列表失败：{exc}")
                return
            yield event.plain_result(format_exchange_list(items, current_score=profile.score))
            return

        # --- 写操作指令（需要互斥锁避免并发重复执行） ---
        if self._run_lock.locked():
            yield event.plain_result("⏳ 当前已有少前2社区任务正在运行，请稍后再试。")
            return

        if sub in {"签到", "signin"}:
            async with self._run_lock:
                try:
                    async with self._build_client() as client:
                        profile, _, refreshed = await client.ensure_authenticated()
                        self._remember_refreshed_token(refreshed)
                        res = await client.sign_in()
                except (GF2AuthError, GF2APIError) as exc:
                    yield event.plain_result(f"❌ 签到失败：{exc}")
                    return

                icon = "✅" if res.success else "❌"
                extra = f"（{res.rewards_text}）" if res.rewards_text else ""
                yield event.plain_result(f"{icon} [{profile.nick_name}] {res.message}{extra}")
                return

        if sub in {"兑换", "商城", "shop"} and arg2:
            async with self._run_lock:
                if arg2 in {"自动", "auto"}:
                    try:
                        exchange_ids = parse_exchange_ids(self.config.get("exchange_ids", "1,2,3,4,5"))
                        auto_limited = bool(self.config.get("auto_exchange_limited", True))
                        show_exhausted = bool(self.config.get("show_exhausted_items", False))
                        async with self._build_client() as client:
                            profile, _, refreshed = await client.ensure_authenticated()
                            self._remember_refreshed_token(refreshed)
                            logs = await client.run_auto_exchange(
                                exchange_ids,
                                include_limited=auto_limited,
                                current_score=profile.score,
                                show_exhausted=show_exhausted,
                            )
                            after = await client.get_user_info()
                    except (GF2AuthError, GF2APIError) as exc:
                        yield event.plain_result(f"❌ 自动兑换失败：{exc}")
                        return

                    if not logs:
                        yield event.plain_result(f"ℹ️ 当前没有可自动兑换的商品（剩余积分：{after.score}）。")
                        return
                    out = ["【少前2社区自动兑换】"]
                    for log in logs:
                        if log.status == "success":
                            out.append(
                                f"✅ {log.item_name}×{log.item_count * log.times}（消耗 {log.use_score} 积分，{log.message}）"
                            )
                        elif log.status == "exhausted":
                            out.append(f"➖ {log.item_name}：{log.message}")
                        elif log.status == "insufficient_score":
                            out.append(f"⏳ {log.item_name}：{log.message}")
                        else:
                            out.append(f"❌ {log.item_name}：{log.message}")
                    out.append(f"💰 剩余积分：{after.score}")
                    yield event.plain_result("\n".join(out))
                    return

                if not arg2.isdigit():
                    yield event.plain_result("❌ 用法错误：请发送 /gf2 兑换 <商品ID> 或 /gf2 兑换 自动")
                    return

                eid = int(arg2)
                try:
                    async with self._build_client() as client:
                        _, _, refreshed = await client.ensure_authenticated()
                        self._remember_refreshed_token(refreshed)
                        ok, msg, _ = await client.exchange_item(eid)
                        after = await client.get_user_info()
                except (GF2AuthError, GF2APIError) as exc:
                    yield event.plain_result(f"❌ 兑换失败：{exc}")
                    return

                icon = "✅" if ok else "❌"
                yield event.plain_result(f"{icon} 商品 ID:{eid} {msg}（当前剩余积分：{after.score}）")
                return

        if sub in {"每日", "daily", "任务", "run"}:
            try:
                text = await self._execute_daily_and_format()
            except (GF2AuthError, GF2APIError) as exc:
                yield event.plain_result(f"❌ 执行失败：{exc}")
                return
            except Exception as exc:
                logger.error(f"少前2社区助手执行异常: {exc}")
                yield event.plain_result(f"❌ 执行出现未知异常：{type(exc).__name__}: {exc}")
                return
            yield event.plain_result(text)
            return

        yield event.plain_result(f"❓ 未识别的子指令 `{sub}`，请发送 /gf2 帮助 查看可用命令。")
