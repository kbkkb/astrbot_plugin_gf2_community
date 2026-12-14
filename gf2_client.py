# -*- coding: utf-8 -*-
"""《少女前线2：追放》官方社区（gf2-bbs.exiliumgf.com）异步客户端与任务编排。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:
    from .crypto_utils import (
        DEFAULT_ENCRYPTION_KEY,
        detect_login_source,
        encrypt_field,
        hash_password_md5,
    )
except ImportError:  # 兼容作为脚本直接运行
    from crypto_utils import (  # type: ignore
        DEFAULT_ENCRYPTION_KEY,
        detect_login_source,
        encrypt_field,
        hash_password_md5,
    )

logger = logging.getLogger("astrbot_plugin_gf2_community")

BASE_API = "https://gf2-bbs-api.exiliumgf.com"
BBS_ORIGIN = "https://gf2-bbs.exiliumgf.com"
BBS_REFERER = "https://gf2-bbs.exiliumgf.com/"

SIGNIN_ALREADY_CODE = 30010
DEFAULT_TIMEOUT_SEC = 20

COMMON_HEADERS: Dict[str, str] = {
    "Accept": "application/json",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Origin": BBS_ORIGIN,
    "Referer": BBS_REFERER,
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
}

CYCLE_LABEL_MAP: Dict[str, str] = {
    "day": "每日",
    "week": "每周",
    "month": "每月",
    "life": "限时",
}


class GF2APIError(Exception):
    """少前2社区接口调用异常。"""


class GF2AuthError(GF2APIError):
    """鉴权失败、Token 过期或未配置凭据。"""


@dataclass
class UserProfile:
    nick_name: str = "未知指挥官"
    uid: str = ""
    game_uid: str = ""
    level: int = 0
    score: int = 0
    exp: int = 0
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class SignInResult:
    success: bool
    already_signed: bool
    message: str
    rewards_text: str = ""
    code: Optional[int] = None
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TaskItem:
    task_name: str
    complete_count: int
    max_complete_count: int
    task_context: str = ""

    @property
    def remaining(self) -> int:
        return max(0, self.max_complete_count - self.complete_count)

    @property
    def done(self) -> bool:
        return self.remaining == 0


@dataclass
class ExchangeItem:
    exchange_id: int
    item_name: str
    item_count: int
    use_score: int
    cycle: str
    exchange_count: int
    max_exchange_count: int
    raw: Dict[str, Any] = field(default_factory=dict)

    @property
    def remaining(self) -> int:
        return max(0, self.max_exchange_count - self.exchange_count)

    @property
    def cycle_label(self) -> str:
        return CYCLE_LABEL_MAP.get(self.cycle, self.cycle or "其他")

    @property
    def is_limited(self) -> bool:
        return self.cycle == "life" or (self.cycle not in {"day", "week", "month"} and bool(self.cycle))


@dataclass
class ExchangeActionLog:
    exchange_id: int
    item_name: str
    item_count: int
    use_score: int
    status: str  # "success" | "exhausted" | "insufficient_score" | "failed"
    message: str
    times: int = 1


@dataclass
class DailyRunReport:
    auth_mode: str = ""
    refreshed_token: Optional[str] = None
    profile_before: Optional[UserProfile] = None
    profile_after: Optional[UserProfile] = None
    sign_in: Optional[SignInResult] = None
    task_logs: List[str] = field(default_factory=list)
    tasks_after: List[TaskItem] = field(default_factory=list)
    exchange_logs: List[ExchangeActionLog] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def normalize_token(raw_token: str) -> str:
    """清理用户从浏览器控制台复制 Token 时可能带入的引号和首尾空白。"""
    token = (raw_token or "").strip()
    if len(token) >= 2 and token[0] == token[-1] and token[0] in {"'", '"'}:
        token = token[1:-1].strip()
    return token


def parse_exchange_ids(raw: Any) -> List[int]:
    """解析逗号分隔的商品 ID 列表，保持顺序并去重。"""
    if isinstance(raw, (list, tuple)):
        candidates = raw
    else:
        text = str(raw or "").replace("，", ",").replace(" ", ",")
        candidates = text.split(",")

    seen: set[int] = set()
    result: List[int] = []
    for part in candidates:
        s = str(part).strip()
        if not s:
            continue
        if s.isdigit():
            val = int(s)
            if val > 0 and val not in seen:
                seen.add(val)
                result.append(val)
    return result


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _format_signin_rewards(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    parts: List[str] = []
    if data.get("get_score"):
        parts.append(f"社区积分+{data['get_score']}")
    if data.get("get_exp"):
        parts.append(f"社区经验+{data['get_exp']}")
    if data.get("item_name"):
        cnt = data.get("item_count") or data.get("count") or 1
        parts.append(f"{data['item_name']}×{cnt}")
    rewards = data.get("rewards") or data.get("reward_list") or data.get("items")
    if isinstance(rewards, list):
        for r in rewards:
            if not isinstance(r, dict):
                continue
            name = r.get("item_name") or r.get("name") or r.get("title")
            cnt = r.get("item_count") or r.get("count") or r.get("num")
            if name:
                parts.append(f"{name}×{cnt}" if cnt else str(name))
    return "、".join(parts)


class GF2CommunityClient:
    """少前2官方社区异步客户端。

    支持：
    - Token 鉴权（优先）与账号密码自动登录回退；
    - 每日签到、签到记录、任务进度、官方帖浏览/点赞/分享；
    - 积分商城列表查询、手动单次兑换、按顺序自动兑换。
    """

    def __init__(
        self,
        *,
        auth_token: str = "",
        account: str = "",
        password: str = "",
        encryption_key: str = DEFAULT_ENCRYPTION_KEY,
        request_interval_sec: float = 0.8,
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        session: Any = None,
    ) -> None:
        self.auth_token = normalize_token(auth_token)
        self.account = (account or "").strip()
        self.password = password or ""
        self.encryption_key = (encryption_key or DEFAULT_ENCRYPTION_KEY).strip()
        self.request_interval_sec = max(0.0, float(request_interval_sec))
        self.timeout_sec = max(3.0, float(timeout_sec))

        self._external_session = session
        self._session = session
        self._active_token: str = self.auth_token
        self.auth_mode: str = ""

    async def __aenter__(self) -> "GF2CommunityClient":
        if self._session is None:
            import aiohttp

            timeout = aiohttp.ClientTimeout(total=self.timeout_sec)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def close(self) -> None:
        if self._session is not None and self._external_session is None:
            await self._session.close()
            self._session = None

    @property
    def active_token(self) -> str:
        return self._active_token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        use_auth: bool = True,
        extra_headers: Optional[Dict[str, str]] = None,
        retry_on_429: int = 1,
    ) -> Tuple[int, Optional[Dict[str, Any]]]:
        if self._session is None:
            import aiohttp

            timeout = aiohttp.ClientTimeout(total=self.timeout_sec)
            self._session = aiohttp.ClientSession(timeout=timeout)

        url = f"{BASE_API}{path}"
        headers = dict(COMMON_HEADERS)
        if json_body is not None or method.upper() == "POST":
            headers["Content-Type"] = "application/json"
        if use_auth and self._active_token:
            headers["Authorization"] = self._active_token
        if extra_headers:
            headers.update(extra_headers)

        attempt = 0
        while True:
            try:
                kwargs: Dict[str, Any] = {"headers": headers}
                if params:
                    kwargs["params"] = params
                if method.upper() == "POST":
                    kwargs["json"] = json_body if json_body is not None else {}

                async with self._session.request(method.upper(), url, **kwargs) as resp:
                    status = resp.status
                    try:
                        payload = await resp.json(content_type=None)
                    except Exception:
                        payload = None

                    if status == 429 and attempt < retry_on_429:
                        attempt += 1
                        backoff = max(2.0, self.request_interval_sec * 2.5)
                        logger.warning("GF2 API 触发 429 限流，%.1f 秒后重试: %s", backoff, path)
                        await asyncio.sleep(backoff)
                        continue

                    if isinstance(payload, dict):
                        return status, payload
                    return status, None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("GF2 API 网络请求异常 (%s %s): %s", method, path, type(exc).__name__)
                raise GF2APIError(f"网络请求失败（{type(exc).__name__}）") from exc

    async def login_with_password(self) -> str:
        """使用账号密码按官网流程登录（MD5 + AES-128-CBC），返回 JWT Token。"""
        if not self.account or not self.password:
            raise GF2AuthError("未配置社区账号或密码，无法执行账号登录。")

        source = detect_login_source(self.account)
        passwd_md5 = hash_password_md5(self.password)
        payload = {
            "account_name": encrypt_field(self.account, self.encryption_key),
            "passwd": encrypt_field(passwd_md5, self.encryption_key),
            "source": source,
        }

        status, data = await self._request(
            "POST",
            "/login/account",
            json_body=payload,
            use_auth=False,
        )
        if status != 200 or not data:
            raise GF2AuthError(f"账号登录请求失败（HTTP {status}）。")

        code = data.get("Code")
        if code != 0:
            msg = data.get("Message") or data.get("msg") or f"错误码 {code}"
            raise GF2AuthError(f"账号登录失败：{msg}")

        token = (
            data.get("data", {}).get("account", {}).get("token")
            if isinstance(data.get("data"), dict)
            else None
        )
        if not token or not isinstance(token, str):
            raise GF2AuthError("登录响应缺少 Token，可能是官网接口结构已调整。")

        self._active_token = normalize_token(token)
        return self._active_token

    async def get_user_info(self) -> UserProfile:
        """获取当前登录用户的社区资料（昵称、等级、积分等）。"""
        status, data = await self._request("POST", "/community/member/info", json_body={})
        if status in (401, 403):
            raise GF2AuthError("Token 无效或已过期（HTTP %d）。" % status)
        if status != 200 or not data:
            raise GF2APIError(f"获取用户信息失败（HTTP {status}）。")
        if data.get("Code") != 0:
            msg = data.get("Message") or data.get("msg") or f"错误码 {data.get('Code')}"
            if status in (401, 403) or "登录" in str(msg) or "token" in str(msg).lower():
                raise GF2AuthError(f"鉴权失效：{msg}")
            raise GF2APIError(f"获取用户信息失败：{msg}")

        user = data.get("data", {}).get("user") if isinstance(data.get("data"), dict) else {}
        if not isinstance(user, dict):
            user = {}

        return UserProfile(
            nick_name=str(user.get("nick_name") or user.get("nickname") or "指挥官"),
            uid=str(user.get("uid") or user.get("user_id") or ""),
            game_uid=str(user.get("game_uid") or ""),
            level=_safe_int(user.get("level") or user.get("lv"), 0),
            score=_safe_int(user.get("score"), 0),
            exp=_safe_int(user.get("exp") or user.get("experience"), 0),
            raw=user,
        )

    async def ensure_authenticated(self) -> Tuple[UserProfile, str, Optional[str]]:
        """执行双鉴权：优先验证 Token；若未提供或已失效且配置了账号密码，则自动回退登录。

        Returns:
            (profile, auth_mode, refreshed_token_or_None)
        """
        if self._active_token:
            try:
                profile = await self.get_user_info()
                self.auth_mode = "token"
                return profile, "token", None
            except GF2AuthError as token_err:
                if self.account and self.password:
                    logger.info("GF2 Token 已失效，自动回退账号密码重新登录。")
                    new_token = await self.login_with_password()
                    profile = await self.get_user_info()
                    self.auth_mode = "account_fallback"
                    return profile, "account_fallback", new_token
                raise GF2AuthError(
                    f"{token_err} 请在官网重新复制 localStorage.getItem('key')，或补充账号密码以支持自动续登。"
                ) from token_err

        if self.account and self.password:
            new_token = await self.login_with_password()
            profile = await self.get_user_info()
            self.auth_mode = "account"
            return profile, "account", new_token

        raise GF2AuthError("尚未配置鉴权凭据，请在插件配置中填写 auth_token 或 社区账号与密码。")

    async def sign_in(self) -> SignInResult:
        """执行社区每日签到（POST /community/task/common_sign_in）。"""
        status, data = await self._request("POST", "/community/task/common_sign_in", json_body={})
        if status in (401, 403):
            raise GF2AuthError("签到鉴权失效，请重新登录或更新 Token。")
        if not data or not isinstance(data.get("Code"), int):
            return SignInResult(
                success=False,
                already_signed=False,
                message=f"签到接口响应异常（HTTP {status}）",
            )

        code = data["Code"]
        msg = str(data.get("Message") or data.get("msg") or "").strip()
        sign_data = data.get("data") if isinstance(data.get("data"), dict) else {}

        if code == 0:
            rewards_text = _format_signin_rewards(sign_data)
            return SignInResult(
                success=True,
                already_signed=False,
                message="签到成功",
                rewards_text=rewards_text,
                code=code,
                raw=sign_data,
            )
        if code == SIGNIN_ALREADY_CODE or "已签到" in msg:
            return SignInResult(
                success=True,
                already_signed=True,
                message="今日已签到",
                code=code,
                raw=sign_data,
            )
        return SignInResult(
            success=False,
            already_signed=False,
            message=msg or f"签到失败（错误码 {code}）",
            code=code,
            raw=sign_data,
        )

    async def get_sign_in_record(self) -> Dict[str, Any]:
        """获取签到记录（POST /community/task/sign_in_record）。"""
        status, data = await self._request("POST", "/community/task/sign_in_record", json_body={})
        if status == 200 and data and data.get("Code") == 0 and isinstance(data.get("data"), dict):
            return data["data"]
        return {}

    async def get_task_list(self) -> List[TaskItem]:
        """获取当日社区任务列表（GET /community/task/get_current_task_list）。"""
        status, data = await self._request("GET", "/community/task/get_current_task_list")
        if status in (401, 403):
            raise GF2AuthError("获取任务列表时鉴权失效。")
        if status != 200 or not data or data.get("Code") != 0:
            return []

        raw_data = data.get("data")
        raw_tasks: Any = None
        if isinstance(raw_data, dict):
            for key in ("daily_task", "task_list", "tasks", "list"):
                if isinstance(raw_data.get(key), list):
                    raw_tasks = raw_data[key]
                    break
        elif isinstance(raw_data, list):
            raw_tasks = raw_data

        items: List[TaskItem] = []
        if isinstance(raw_tasks, list):
            for item in raw_tasks:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("task_name") or item.get("name") or item.get("title") or "未知任务")
                complete = _safe_int(item.get("complete_count"), 0)
                max_cnt = _safe_int(item.get("max_complete_count"), 0)
                ctx = str(item.get("task_context") or "")
                items.append(
                    TaskItem(
                        task_name=name,
                        complete_count=complete,
                        max_complete_count=max_cnt,
                        task_context=ctx,
                    )
                )
        return items

    async def get_official_topics(self, limit: int = 10) -> List[Dict[str, Any]]:
        """获取官方板块最新帖子列表（失败或为空时自动回退综合最新列表）。"""
        params_official = {
            "sort_type": 2,
            "category_id": 5,
            "query_type": 1,
            "last_tid": 0,
            "pub_time": 0,
            "reply_time": 0,
            "hot_value": 0,
        }
        status, data = await self._request("GET", "/community/topic/list", params=params_official)
        topics = self._extract_topic_list(status, data)
        if not topics:
            status, data = await self._request("GET", "/community/topic/list", params={"sort_type": 2})
            topics = self._extract_topic_list(status, data)
        return topics[:limit]

    @staticmethod
    def _extract_topic_list(status: int, data: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if status != 200 or not data or data.get("Code") != 0:
            return []
        raw = data.get("data")
        if isinstance(raw, dict) and isinstance(raw.get("list"), list):
            return [t for t in raw["list"] if isinstance(t, dict) and t.get("topic_id")]
        return []

    async def view_topic(self, topic_id: int) -> bool:
        status, data = await self._request(
            "GET", f"/community/topic/{topic_id}", params={"id": topic_id}
        )
        return status == 200 and bool(data and data.get("Code") == 0)

    async def like_topic(self, topic_id: int) -> bool:
        status, data = await self._request(
            "GET", f"/community/topic/like/{topic_id}", params={"id": topic_id}
        )
        return status == 200 and bool(data and data.get("Code") == 0)

    async def share_topic(self, topic_id: int) -> bool:
        status, data = await self._request(
            "GET", f"/community/topic/share/{topic_id}", params={"id": topic_id}
        )
        return status == 200 and bool(data and data.get("Code") == 0)

    async def get_exchange_list(self) -> List[ExchangeItem]:
        """查询积分商城可兑换商品列表（GET /community/item/exchange_list）。"""
        status, data = await self._request("GET", "/community/item/exchange_list")
        if status in (401, 403):
            raise GF2AuthError("查询兑换列表时鉴权失效。")
        if status != 200 or not data or data.get("Code") != 0:
            return []

        raw = data.get("data")
        raw_list = raw.get("list") if isinstance(raw, dict) else []
        if not isinstance(raw_list, list):
            return []

        items: List[ExchangeItem] = []
        for entry in raw_list:
            if not isinstance(entry, dict):
                continue
            eid = _safe_int(entry.get("exchange_id"), 0)
            if eid <= 0:
                continue
            items.append(
                ExchangeItem(
                    exchange_id=eid,
                    item_name=str(entry.get("item_name") or f"商品#{eid}"),
                    item_count=_safe_int(entry.get("item_count"), 1),
                    use_score=_safe_int(entry.get("use_score"), 0),
                    cycle=str(entry.get("cycle") or ""),
                    exchange_count=_safe_int(entry.get("exchange_count"), 0),
                    max_exchange_count=_safe_int(entry.get("max_exchange_count"), 0),
                    raw=entry,
                )
            )
        return items

    async def exchange_item(self, exchange_id: int) -> Tuple[bool, str, Optional[int]]:
        """手动或自动兑换单次指定商品（POST /community/item/exchange）。"""
        status, data = await self._request(
            "POST",
            "/community/item/exchange",
            json_body={"exchange_id": int(exchange_id)},
        )
        if status in (401, 403):
            raise GF2AuthError("兑换商品时鉴权失效。")
        if not data:
            return False, f"请求失败（HTTP {status}）", None

        code = data.get("Code")
        msg = str(data.get("Message") or data.get("msg") or "").strip()
        if status == 200 and code == 0:
            return True, "兑换成功", 0
        return False, msg or f"兑换失败（错误码 {code}）", code if isinstance(code, int) else None

    async def complete_daily_tasks(self) -> Tuple[List[str], List[TaskItem]]:
        """检查每日任务进度并严格按剩余次数完成浏览/点赞/分享官方帖。"""
        logs: List[str] = []
        tasks = await self.get_task_list()
        if not tasks:
            logs.append("⚠️ 未获取到每日任务列表（可能接口临时无返回）")
            return logs, tasks

        view_need = 0
        like_need = 0
        share_need = 0
        for task in tasks:
            if task.done:
                continue
            if "浏览" in task.task_name:
                view_need = max(view_need, task.remaining)
            elif "点赞" in task.task_name:
                like_need = max(like_need, task.remaining)
            elif "分享" in task.task_name or "转发" in task.task_name:
                share_need = max(share_need, task.remaining)

        if view_need == 0 and like_need == 0 and share_need == 0:
            logs.append("今日社区任务均已完成，无需重复操作")
            return logs, tasks

        max_topics = max(view_need, like_need, share_need, 5)
        topics = await self.get_official_topics(limit=max_topics + 3)
        if not topics:
            logs.append("⚠️ 未能拉取到官方板块帖子，跳过互动任务")
            return logs, tasks

        # 1. 浏览帖子
        if view_need > 0:
            ok_cnt = 0
            for topic in topics[:view_need]:
                tid = _safe_int(topic.get("topic_id"))
                if tid and await self.view_topic(tid):
                    ok_cnt += 1
                await self._sleep_interval()
            logs.append(f"浏览官方帖：完成 {ok_cnt}/{view_need} 次")

        # 2. 点赞帖子（优先挑未点赞的官方帖，避免无谓取消再赞）
        if like_need > 0:
            unliked = [t for t in topics if not t.get("is_like")]
            already_liked = [t for t in topics if t.get("is_like")]
            ordered = unliked + already_liked
            ok_cnt = 0
            for topic in ordered[:like_need]:
                tid = _safe_int(topic.get("topic_id"))
                if not tid:
                    continue
                if topic.get("is_like"):
                    await self.like_topic(tid)
                    await asyncio.sleep(0.15)
                    if await self.like_topic(tid):
                        ok_cnt += 1
                else:
                    if await self.like_topic(tid):
                        ok_cnt += 1
                await self._sleep_interval()
            logs.append(f"点赞官方帖：完成 {ok_cnt}/{like_need} 次")

        # 3. 分享帖子
        if share_need > 0:
            ok_cnt = 0
            for topic in topics[:share_need]:
                tid = _safe_int(topic.get("topic_id"))
                if tid and await self.share_topic(tid):
                    ok_cnt += 1
                await self._sleep_interval()
            logs.append(f"分享官方帖：完成 {ok_cnt}/{share_need} 次")

        # 重新查询任务列表用于结果展示
        updated_tasks = await self.get_task_list()
        return logs, updated_tasks or tasks

    async def run_auto_exchange(
        self,
        target_ids: Sequence[int],
        *,
        include_limited: bool = True,
        current_score: Optional[int] = None,
        show_exhausted: bool = False,
    ) -> List[ExchangeActionLog]:
        """按顺序自动兑换配置的商品与可选限时商品。"""
        items = await self.get_exchange_list()
        if not items:
            return [
                ExchangeActionLog(
                    exchange_id=0,
                    item_name="积分商城",
                    item_count=0,
                    use_score=0,
                    status="failed",
                    message="未获取到可兑换商品列表",
                )
            ]

        item_map = {item.exchange_id: item for item in items}
        plan_ids: List[int] = []
        for eid in target_ids:
            if eid in item_map and eid not in plan_ids:
                plan_ids.append(eid)

        if include_limited:
            for item in items:
                if item.is_limited and item.exchange_id not in plan_ids:
                    plan_ids.append(item.exchange_id)

        if not plan_ids:
            return []

        score_left = current_score
        action_logs: List[ExchangeActionLog] = []

        for eid in plan_ids:
            item = item_map[eid]
            if item.remaining <= 0:
                if show_exhausted:
                    action_logs.append(
                        ExchangeActionLog(
                            exchange_id=item.exchange_id,
                            item_name=item.item_name,
                            item_count=item.item_count,
                            use_score=item.use_score,
                            status="exhausted",
                            message=f"{item.cycle_label}已达上限",
                            times=0,
                        )
                    )
                continue

            success_times = 0
            fail_reason = ""
            insufficient = False

            for _ in range(item.remaining):
                if score_left is not None and item.use_score > 0 and score_left < item.use_score:
                    insufficient = True
                    fail_reason = f"积分不足（需 {item.use_score}，剩余 {score_left}）"
                    break

                ok, msg, _ = await self.exchange_item(item.exchange_id)
                if ok:
                    success_times += 1
                    if score_left is not None:
                        score_left = max(0, score_left - item.use_score)
                else:
                    if "积分" in msg and "不足" in msg:
                        insufficient = True
                    fail_reason = msg
                    break

                await self._sleep_interval()

            if success_times > 0:
                action_logs.append(
                    ExchangeActionLog(
                        exchange_id=item.exchange_id,
                        item_name=item.item_name,
                        item_count=item.item_count,
                        use_score=item.use_score * success_times,
                        status="success",
                        message=f"成功兑换 {success_times} 次",
                        times=success_times,
                    )
                )
            if fail_reason:
                action_logs.append(
                    ExchangeActionLog(
                        exchange_id=item.exchange_id,
                        item_name=item.item_name,
                        item_count=item.item_count,
                        use_score=item.use_score,
                        status="insufficient_score" if insufficient else "failed",
                        message=fail_reason,
                        times=0,
                    )
                )

        return action_logs

    async def run_daily_routine(
        self,
        *,
        enable_daily_tasks: bool = True,
        enable_auto_exchange: bool = True,
        exchange_ids: Sequence[int] = (1, 2, 3, 4, 5),
        auto_exchange_limited: bool = True,
        show_exhausted_items: bool = False,
    ) -> DailyRunReport:
        """执行完整每日自动化流程：鉴权 -> 签到 -> 每日任务 -> 自动积分兑换 -> 汇总。"""
        report = DailyRunReport()

        profile_before, auth_mode, refreshed_token = await self.ensure_authenticated()
        report.profile_before = profile_before
        report.auth_mode = auth_mode
        report.refreshed_token = refreshed_token

        # 1. 每日签到
        report.sign_in = await self.sign_in()
        await self._sleep_interval()

        # 2. 社区每日任务
        if enable_daily_tasks:
            task_logs, tasks_after = await self.complete_daily_tasks()
            report.task_logs = task_logs
            report.tasks_after = tasks_after
        else:
            report.task_logs = ["已关闭自动每日任务"]

        # 刷新最新积分，为自动兑换做判断
        current_score: Optional[int] = None
        try:
            mid_profile = await self.get_user_info()
            current_score = mid_profile.score
            report.profile_after = mid_profile
        except GF2APIError:
            current_score = profile_before.score

        # 3. 积分商城自动兑换
        if enable_auto_exchange:
            report.exchange_logs = await self.run_auto_exchange(
                exchange_ids,
                include_limited=auto_exchange_limited,
                current_score=current_score,
                show_exhausted=show_exhausted_items,
            )
            # 兑换后再刷新一次最终积分
            if any(log.status == "success" for log in report.exchange_logs):
                try:
                    report.profile_after = await self.get_user_info()
                except GF2APIError:
                    pass

        return report

    async def _sleep_interval(self) -> None:
        if self.request_interval_sec > 0:
            await asyncio.sleep(self.request_interval_sec)


def format_daily_report(report: DailyRunReport) -> str:
    """将完整执行结果格式化为适合群聊/私聊推送的简洁中文消息。"""
    lines: List[str] = ["【少前2社区每日助手】"]

    profile = report.profile_after or report.profile_before
    if profile:
        lines.append(f"指挥官：{profile.nick_name}（Lv.{profile.level}）")
    if report.auth_mode == "account_fallback":
        lines.append("🔑 原 Token 已过期，已自动使用账号密码刷新登录")

    if report.sign_in:
        icon = "✅" if report.sign_in.success else "❌"
        sign_line = f"{icon} 每日签到：{report.sign_in.message}"
        if report.sign_in.rewards_text:
            sign_line += f"（{report.sign_in.rewards_text}）"
        lines.append(sign_line)

    if report.task_logs:
        lines.append("📋 社区任务：")
        for tlog in report.task_logs:
            lines.append(f"  · {tlog}")

    if report.tasks_after:
        summary = " / ".join(
            f"{t.task_name} {t.complete_count}/{t.max_complete_count}"
            for t in report.tasks_after
        )
        lines.append(f"📊 任务进度：{summary}")

    if report.exchange_logs:
        lines.append("🎁 积分兑换：")
        for elog in report.exchange_logs:
            if elog.status == "success":
                total_cnt = elog.item_count * elog.times
                lines.append(
                    f"  · ✅ {elog.item_name}×{total_cnt}（消耗 {elog.use_score} 积分，{elog.message}）"
                )
            elif elog.status == "exhausted":
                lines.append(f"  · ➖ {elog.item_name}：{elog.message}")
            elif elog.status == "insufficient_score":
                lines.append(f"  · ⏳ {elog.item_name}：{elog.message}")
            else:
                lines.append(f"  · ❌ {elog.item_name}：{elog.message}")

    if report.profile_before and report.profile_after:
        delta = report.profile_after.score - report.profile_before.score
        delta_str = f"（{'+' if delta >= 0 else ''}{delta}）" if delta != 0 else ""
        lines.append(f"💰 当前积分：{report.profile_after.score}{delta_str}")
    elif profile:
        lines.append(f"💰 当前积分：{profile.score}")

    for warn in report.warnings:
        lines.append(f"⚠️ {warn}")

    return "\n".join(lines)


def format_exchange_list(items: Iterable[ExchangeItem], current_score: Optional[int] = None) -> str:
    """格式化积分商城商品清单。"""
    item_list = list(items)
    lines: List[str] = ["【少前2社区积分商城】"]
    if current_score is not None:
        lines.append(f"当前可用积分：{current_score}")
    if not item_list:
        lines.append("暂无可兑换商品。")
        return "\n".join(lines)

    for item in item_list:
        status = f"剩余 {item.remaining}/{item.max_exchange_count}" if item.remaining > 0 else "已兑完"
        lines.append(
            f"ID:{item.exchange_id} | {item.item_name}×{item.item_count} | "
            f"{item.use_score}积分 | {item.cycle_label} | {status}"
        )
    lines.append("提示：发送 /gf2 兑换 <ID> 可手动兑换，或 /gf2 兑换 自动 触发一键兑换。")
    return "\n".join(lines)


def summarize_sign_in_record(record: Dict[str, Any]) -> str:
    """从 /community/task/sign_in_record 返回体中尽量提取当月签到进度。"""
    if not isinstance(record, dict) or not record:
        return ""

    normal = record.get("normal") if isinstance(record.get("normal"), dict) else record
    if not isinstance(normal, dict):
        return ""

    signed_count = normal.get("signed_count") or normal.get("sign_in_count") or normal.get("total_days")
    if signed_count is None and isinstance(normal.get("list"), list):
        signed_count = sum(
            1 for d in normal["list"]
            if isinstance(d, dict) and (d.get("is_sign") or d.get("status") == 1 or d.get("signed"))
        )

    parts: List[str] = []
    if signed_count is not None:
        parts.append(f"常规签到累计 {signed_count} 天")

    limited = record.get("limited")
    if isinstance(limited, dict):
        detail = limited.get("detail") if isinstance(limited.get("detail"), dict) else limited
        lim_cnt = detail.get("signed_count") or detail.get("sign_in_count")
        if lim_cnt is not None:
            parts.append(f"限时活动签到 {lim_cnt} 天")

    return "，".join(parts)
