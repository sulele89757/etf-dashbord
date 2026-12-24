"""长期持有参考台后端：配置校验、指标计算与只读 API。

职责：
- 读取运行期配置 config/funds.json（每次请求按 mtime 感知变化），只做校验与归一化；
- 提供仅写 config/funds.json 的持仓编辑接口（新增/删除基金、修改权重），不写数据库与缓存；
- 只读本地 data/dashboard.db（SQLite mode=ro）与外部缓存 data/longterm_market.json，
  计算持仓穿透 / 估值赔率 / 回撤风险 / 阶段资金面 / 用户自设纪律状态；
- 提供 GET /api/longterm/overview（别名 /api/longterm）、POST /api/longterm/refresh、
  GET /api/longterm/refresh/status。GET 请求一律不外呼，刷新只写 data/ 下的缓存文件。

合规：只输出公开数据事实与用户自设规则的触发状态，不生成任何交易建议。
口径依据：docs/LONGTERM_SPEC.md。
"""

from __future__ import annotations

import bisect
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import threading
import time
from decimal import Decimal
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction

from fastapi import APIRouter, Body, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from ingest import indices as index_registry
from ingest import longterm_refresh as refresh_mod
from ingest.longterm_sources import SourceError, fetch_fund_basic, validate_fund_holdings
from server.db import DB_PATH, connect
from server import history as history_mod

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_REL = "config/funds.json"
CONFIG_PATH = os.path.join(ROOT, "config", "funds.json")
MARKET_CACHE_PATH = os.path.join(ROOT, "data", "longterm_market.json")
QUANT_CONFIG_PATH = os.path.join(ROOT, "quant", "config.json")

TZ = timezone(timedelta(hours=8))
DISCLAIMER = "本页仅基于公开数据做事实监测与用户自设规则提示，不构成投资建议，也不代表任何机构持仓或交易确认。"
# 判断支持（judgment）固定文案与阈值默认值（REVIEW_FIX_SPEC §1）：
# 只做公开数据档位归纳与用户自设阈值复核，与既有 exposure/valuation/discipline 计算结果并列输出，不改变旧字段。
JUDGMENT_DISCLAIMER = "以下档位、集中度结论与复核提示仅由公开数据与用户自设阈值按固定规则计算，是事实归纳与规则触发结果，不构成投资建议。"
JUDGMENT_REBALANCE_NOTE = "各指数条目相互独立，不汇总为单一组合方向；同一组合可能同时出现触发增加敞口复核与触发降低敞口复核的条目。"
JUDGMENT_THRESHOLD_DEFAULTS: dict[str, float] = {
    "valuation_low_pct": 30.0, "valuation_high_pct": 70.0,
    "duplicate_exposure_review_pct": 50.0, "top1_review_pct": 50.0, "top3_review_pct": 80.0,
}
JUDGMENT_THRESHOLD_FIELDS = tuple(JUDGMENT_THRESHOLD_DEFAULTS.keys())
JUDGMENT_METHOD: dict[str, str] = {
    "valuation": "单指标：分位 ≤ low_pct → 偏低；分位 ≥ high_pct → 偏高；其余中性。综合：可得指标按 偏低=-1、中性=0、偏高=+1 求和；和 ≤ -1 偏低，和 = 0 中性，和 ≥ +1 偏高；无任何可得指标 → 数据不足。缺失指标不参与、不按 0 计。",
    "concentration": "在已解析指数暴露上计算：任一 fund_count≥2 的指数 weight_pct ≥ duplicate_exposure_review_pct，或 top1_index_pct ≥ top1_review_pct，或 top3_index_pct ≥ top3_review_pct → 偏高；否则正常；resolved_weight_pct=0 → 未评估。coverage_pct<100 时结论仅代表已解析部分。",
    "rebalance_review": "高于目标达阈值且（估值偏高或集中度偏高）→ 触发降低敞口复核；低于目标达阈值且估值偏低且集中度正常 → 触发增加敞口复核；其余无规则触发。",
}
TIER_LABELS = {"low": "偏低", "neutral": "中性", "high": "偏高", "insufficient": "数据不足"}
CONCENTRATION_LABELS = {"normal": "正常", "elevated": "偏高", "unevaluated": "未评估"}
REBALANCE_LABELS = {
    "increase_review": "触发增加敞口复核", "decrease_review": "触发降低敞口复核",
    "none": "无规则触发", "not_configured_target": "未配置目标", "insufficient_data": "数据不足",
}
OVERVIEW_TTL_SECONDS = 30

router = APIRouter()

# ---------------------------------------------------------------------------
# 静态指数表统一来自 ingest/indices.py（单一规范源）。
# 此处保留同名模块属性（INDEX_REGISTRY/CODE_TO_NAME/INDEX_STYLE/NAME_TO_CODE/ALIAS_TO_INDEX）
# 与 resolve_index_text/_resolve_target_key 兼容既有调用方与测试；禁止再在别处维护副本。
# 说明：风格是项目自定的展示分组，不是中证/国证官方风格分类，也不复用 /api/review 的两分层。
# ---------------------------------------------------------------------------
INDEX_REGISTRY: dict[str, str] = index_registry.INDEX_REGISTRY
CODE_TO_NAME: dict[str, str] = index_registry.CODE_TO_NAME
INDEX_STYLE: dict[str, str] = index_registry.INDEX_STYLE
STYLE_ORDER = index_registry.STYLE_ORDER
ALIAS_TO_INDEX: dict[str, str] = index_registry.ALIAS_TO_INDEX
NAME_TO_CODE: dict[str, str] = index_registry.NAME_TO_CODE
resolve_index_text = index_registry.resolve_index_text
_resolve_target_key = index_registry.resolve_target_key

PROXY_ASSUMPTIONS: list[str] = [
    "用跟踪指数日收盘价（价格指数，不含分红再投资）代理基金净值，不含管理费、托管费、交易成本、跟踪误差与折溢价。",
    "权重取自配置的相对权重并按指数合并归一化，不是真实持仓市值或成本。",
    "恒定权重、每日再平衡，不是用户真实账户的买入持有路径，也不是实盘再平衡。",
    "历史自 2023-10-09 起，未覆盖更早周期。",
]


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

class ConfigError(ValueError):
    """config/funds.json 校验失败；路由层转换为 HTTP 422。"""


def _warn(code: str, level: str, scope: str, message: str) -> dict:
    """统一构造 warning 对象（code / level / scope / message）。"""
    return {"code": code, "level": level, "scope": scope, "message": message}


def _now_iso() -> str:
    """当前北京时间（ISO 8601，带 +08:00，精确到秒）。"""
    return datetime.now(TZ).isoformat(timespec="seconds")


def _is_num(value) -> bool:
    """有限数值（排除 bool 与 NaN/Inf）。"""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_pos(value) -> bool:
    """有限正数。"""
    return _is_num(value) and value > 0


def _norm_date(value) -> str | None:
    """把 YYYYMMDD / YYYY-MM-DD 统一成 YYYY-MM-DD；无法识别返回 None。"""
    if not isinstance(value, str):
        return None
    text = value.strip()[:10]
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    return None


def _add_years(d: date, years: int) -> date:
    """日期加减整年；2 月 29 日落到非闰年时取 2 月 28 日。"""
    try:
        return d.replace(year=d.year + years)
    except ValueError:
        return d.replace(year=d.year + years, day=28)


def _minus_years_iso(iso: str, years: int) -> str | None:
    """ISO 日期往前推 N 个日历年（分位窗口起点）。"""
    try:
        return _add_years(date.fromisoformat(iso), -years).isoformat()
    except (ValueError, TypeError):
        return None


def _file_sig(path: str):
    """文件 mtime（不存在返回 None），用于缓存失效判断。"""
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


# ---------------------------------------------------------------------------
# 配置校验与归一化
# ---------------------------------------------------------------------------
# 说明：resolve_index_text / _resolve_target_key 已在文件顶部从 ingest/indices.py 绑定为统一实现。


def validate_config(raw) -> dict:
    """校验并归一化 funds.json 内容；任何不合法都抛 ConfigError（中文原因）。

    返回 {"version", "funds":[{code,name,index,index_code,weight}], "policy":{...}, "weight_mode"}。
    """
    if not isinstance(raw, dict):
        raise ConfigError("配置根节点必须是 JSON 对象")
    # version 校验（REVIEW_FIX_SPEC §5）：键缺省允许（向后兼容早期只写 funds 的配置）；
    # 键一旦出现，必须是 JSON 整数 1——null/true/false/1.0/"1"/0/2 等显式非法值一律 422，
    # 不能把「未声明」与「显式 null」混为一谈。用 type(v) is int 同时排除 bool 与 float。
    if "version" in raw:
        version = raw["version"]
        if type(version) is not int or version != 1:
            raise ConfigError(f"version 若出现必须为整数 1（当前：{version!r}）")
    if "funds" not in raw:
        raise ConfigError("缺少必填字段 funds（数组）")
    funds_raw = raw["funds"]
    if not isinstance(funds_raw, list):
        raise ConfigError("funds 必须是数组")

    funds: list[dict] = []
    seen: set[str] = set()
    for i, item in enumerate(funds_raw):
        pos = f"funds[{i}]"
        if not isinstance(item, dict):
            raise ConfigError(f"{pos} 必须是对象")
        code = item.get("code")
        if not isinstance(code, str) or not re.fullmatch(r"\d{6}", code):
            raise ConfigError(f"{pos}.code 必须是 6 位数字字符串（当前：{code!r}）")
        if code in seen:
            raise ConfigError(f"{pos}.code 重复：{code}")
        seen.add(code)

        name = item.get("name")
        if name is not None and (not isinstance(name, str) or not name.strip()):
            raise ConfigError(f"{pos}.name 若提供必须是非空字符串")
        idx = item.get("index")
        if idx is not None and (not isinstance(idx, str) or not idx.strip()):
            raise ConfigError(f"{pos}.index 若提供必须是非空字符串")
        idx_code = item.get("index_code")
        if idx_code is not None and (not isinstance(idx_code, str) or not re.fullmatch(r"\d{6}", idx_code)):
            raise ConfigError(f"{pos}.index_code 若提供必须是 6 位数字字符串")
        # index 与 index_code 同时提供时，index 能解析则必须与 index_code 一致；解析不了则只当展示标签
        if idx is not None and idx_code is not None:
            res = resolve_index_text(idx.strip())
            if res is not None and res[1] != idx_code:
                raise ConfigError(
                    f"INDEX_OVERRIDE_CONFLICT：{pos}.index「{idx}」解析为 {res[1]}，与 index_code {idx_code} 不一致"
                )
        # 仅提供 index（未给 index_code）时必须能按内置别名表解析，否则 422，不静默当作未识别
        if idx is not None and idx_code is None and resolve_index_text(idx.strip()) is None:
            raise ConfigError(f"{pos}.index「{idx}」无法识别（需为内置指数名称或别名）；可改用 index_code 手动指定")
        weight = item.get("weight")
        if weight is not None and not _is_pos(weight):
            raise ConfigError(f"{pos}.weight 若提供必须是有限正数")
        funds.append({
            "code": code,
            "name": name.strip() if isinstance(name, str) else None,
            "index": idx.strip() if isinstance(idx, str) else None,
            "index_code": idx_code,
            "weight": float(weight) if weight is not None else None,
        })

    # 权重全有或全无：只给一部分时 422，避免静默用 1 补齐
    with_weight = [f for f in funds if f["weight"] is not None]
    if with_weight and len(with_weight) != len(funds):
        missing = [f["code"] for f in funds if f["weight"] is None]
        raise ConfigError("weight 必须所有条目都提供或全部省略（当前缺少 weight 的代码：" + "、".join(missing) + "）")
    if not funds:
        weight_mode = None
    elif with_weight:
        weight_mode = "explicit"
    else:
        weight_mode = "equal_default"

    # policy：组合级用户自设规则（全部可选；未配置时只返回未设置状态）。
    # 五个 judgment 阈值字段原样回显用户输入（未配置为 null），生效值与默认值只在 judgment.thresholds 给出。
    policy = {
        "targets": [], "deviation_pp": None, "drawdown_review_pct": None,
        "valuation_low_pct": None, "valuation_high_pct": None,
        "duplicate_exposure_review_pct": None, "top1_review_pct": None, "top3_review_pct": None,
        "configured": False,
    }
    policy_raw = raw.get("policy")
    target_ratio = {}
    if policy_raw is not None:
        if not isinstance(policy_raw, dict):
            raise ConfigError("policy 必须是对象")
        targets_raw = policy_raw.get("targets")
        targets: list[dict] = []
        target_values: list[int | float] = []
        if targets_raw is not None:
            if not isinstance(targets_raw, dict):
                raise ConfigError("policy.targets 必须是对象")
            seen_codes: dict[str, str] = {}
            raw_sum = 0.0
            for key, val in targets_raw.items():
                if not isinstance(key, str) or not key.strip():
                    raise ConfigError("policy.targets 的键必须是指数名称或 6 位指数代码")
                resolved = _resolve_target_key(key.strip())
                if resolved is None:
                    raise ConfigError(f"policy.targets 的键「{key}」无法识别（需为内置指数名称或指数代码）")
                if not _is_pos(val):
                    raise ConfigError(f"policy.targets[{key}] 必须是有限正数")
                name, code = resolved
                if code in seen_codes:
                    raise ConfigError(f"policy.targets 中「{seen_codes[code]}」与「{key}」指向同一指数 {code}")
                seen_codes[code] = key
                targets.append({"key": key, "index": name, "index_code": code, "raw": val})
                target_values.append(val)
                raw_sum += float(val)
            # 目标权重按所给 key 归一化到合计 100%，仅作展示；精确原值在下方约分回填内部指纹字段。
            for t in targets:
                t["target_weight_pct"] = round(100.0 * t.pop("raw") / raw_sum, 2)
        dev = policy_raw.get("deviation_pp")
        if dev is not None and not _is_pos(dev):
            raise ConfigError("policy.deviation_pp 若提供必须是有限正数（单位 pp）")
        dd = policy_raw.get("drawdown_review_pct")
        if dd is not None and not (_is_pos(dd) and dd <= 100):
            raise ConfigError("policy.drawdown_review_pct 若提供必须是有限正数且不超过 100（单位 %）")
        # 五个判断阈值（REVIEW_FIX_SPEC §1.2）：缺省或 null 按默认值生效；显式非法值（非有限数/bool/字符串/越界）一律 422。
        # valuation_low_pct / valuation_high_pct 合法范围 [0, 100]，补默认值后再做 low < high 交叉校验；
        # duplicate/top1/top3 合法范围 (0, 100]。
        threshold_values: dict[str, float | None] = {}
        for name, allow_zero in (
            ("valuation_low_pct", True), ("valuation_high_pct", True),
            ("duplicate_exposure_review_pct", False), ("top1_review_pct", False), ("top3_review_pct", False),
        ):
            raw_v = policy_raw.get(name)
            if raw_v is None:
                threshold_values[name] = None
                continue
            rng = "0 ≤ v ≤ 100" if allow_zero else "0 < v ≤ 100"
            if not _is_num(raw_v):
                raise ConfigError(f"policy.{name} 若提供必须是有限数且满足 {rng}（当前：{raw_v!r}）")
            low_ok = raw_v >= 0 if allow_zero else raw_v > 0
            if not (low_ok and raw_v <= 100):
                raise ConfigError(f"policy.{name} 若提供必须是有限数且满足 {rng}（当前：{raw_v!r}）")
            threshold_values[name] = float(raw_v)
        low_eff = threshold_values["valuation_low_pct"] if threshold_values["valuation_low_pct"] is not None else JUDGMENT_THRESHOLD_DEFAULTS["valuation_low_pct"]
        high_eff = threshold_values["valuation_high_pct"] if threshold_values["valuation_high_pct"] is not None else JUDGMENT_THRESHOLD_DEFAULTS["valuation_high_pct"]
        if not (low_eff < high_eff):
            raise ConfigError(
                f"policy.valuation_low_pct（{low_eff}）必须小于 policy.valuation_high_pct（{high_eff}）"
            )
        policy["targets"] = targets
        policy["deviation_pp"] = float(dev) if dev is not None else None
        policy["drawdown_review_pct"] = float(dd) if dd is not None else None
        for name, value in threshold_values.items():
            policy[name] = value
        policy["configured"] = bool(
            targets or dev is not None or dd is not None or any(v is not None for v in threshold_values.values())
        )

    weight_ratio = None
    if weight_mode == "explicit":
        if all(math.isfinite(float(f["weight"])) for f in funds):
            weight_ratio = _ratio_parts([f["weight"] for f in funds])
    elif funds:
        weight_ratio = [1] * len(funds)
    if policy_raw and targets:
        ordered = [(t["index_code"], value) for t, value in sorted(zip(targets, target_values), key=lambda pair: pair[0]["index_code"])]
        target_ratio = dict(zip((code for code, _ in ordered), _ratio_parts([value for _, value in ordered])))
    else:
        target_ratio = {}
    return {"version": 1, "funds": funds, "policy": policy, "weight_mode": weight_mode,
            "_weight_ratio": weight_ratio, "_target_ratio": target_ratio}


def load_config_file(path: str | None = None) -> dict:
    """读取并校验配置文件。

    返回 {"present": bool, "config": 归一化配置或 None, "empty": bool}；
    文件不存在不算错误（空配置引导）；JSON 语法/结构错误抛 ConfigError。
    """
    path = path or CONFIG_PATH
    if not os.path.exists(path):
        return {"present": False, "config": None, "empty": True, "config_revision": MISSING_CONFIG_REVISION, "raw": None}
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        raw = json.loads(data.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"JSON 语法错误：第 {exc.lineno} 行第 {exc.colno} 列（{exc.msg}）")
    except OSError as exc:
        raise ConfigError(f"读取失败：{exc}")
    cfg = validate_config(raw)
    # 修订号取实际落盘字节摘要：同内容稳定，外部编辑/CLI 写入/同秒双写都会得到不同 token（不依赖 mtime）
    return {"present": True, "config": cfg, "empty": not cfg["funds"],
            "config_revision": config_revision_of(data), "raw": raw}


_config_write_lock = threading.Lock()
MISSING_CONFIG_REVISION = "cfg-v1:missing"


def config_revision_of(data: bytes | None) -> str:
    """把配置文件原始字节映射为不透明修订号；文件缺失使用独立固定 token，与已存在的空配置区分。"""
    if data is None:
        return MISSING_CONFIG_REVISION
    return "cfg-v1:" + hashlib.sha256(data).hexdigest()


def _ratio_parts(raw_values: list[int | float]) -> list[int]:
    """用输入十进制字面值求归一后的互素整数比例；指数跨度过大时限定精度，避免中间数溢出。"""
    # 模拟编辑器的 JSON 数字只有有限位数；JSON 整数字面值不取 str(float) 的舍入结果。
    decimals = [Decimal(v) if isinstance(v, int) else Decimal(str(v)) for v in raw_values]
    magnitudes = [abs(d) for d in decimals if d]
    # 常见有限数值保留精确比例；极小值不能下溢归零，也不会为极大分母分配无界内存。
    if magnitudes and min(magnitudes) >= Decimal("1e-300") and max(magnitudes) <= Decimal("1e300"):
        try:
            exact = [Fraction(d) for d in decimals]
            common = math.lcm(*(part.denominator for part in exact))
            integers = [int(part * common) for part in exact]
            divisor = math.gcd(*integers)
            return [part // divisor for part in integers]
        except (OverflowError, ValueError, MemoryError):
            pass
    largest = max(abs(d) for d in decimals)
    if largest == 0:
        return [1] * len(decimals)
    # 极端指数在共同十进制刻度上消公因子，保留可表示的字面值；无需构造公分母乘积。
    exponents = [Decimal(str(v)).as_tuple().exponent for v in raw_values]
    common_exponent = min(exponents)
    integer_parts = []
    for decimal in decimals:
        tup = decimal.as_tuple()
        mantissa = int("".join(map(str, tup.digits)))
        scaled = mantissa * 10 ** int(tup.exponent - common_exponent)
        integer_parts.append(-scaled if tup.sign else scaled)
    if len(str(abs(max(integer_parts)))) <= 4300:
        common = math.gcd(*integer_parts)
        return [part // common for part in integer_parts]
    # 大跨度量化到固定相对精度；极小但非零项独立保留，不能被浮点舍去。
    parts = []
    for value in decimals:
        scaled = abs(value) * Decimal(10**16) / largest
        part = max(1, int(scaled.to_integral_value(rounding="ROUND_HALF_UP"))) if scaled else 1
        parts.append(part if value > 0 else -part)
    common = math.gcd(*parts)
    return [part // common for part in parts]


class ConfigRevisionError(Exception):
    """保存时的并发冲突（HTTP 409）；与 422 校验失败分开，latest 为冲突时读取到的最新版本。"""

    def __init__(self, code: str, message: str, revision: str, latest: dict | None, reason: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.revision = revision
        self.latest = latest
        self.reason = reason


class ConfigHTTPError(Exception):
    """路由内业务错误（409 版本冲突 / 422 校验失败）统一转换，保证机器可读 error.code 稳定。"""

    def __init__(self, status: int, code: str, detail: str, reason: str | None = None,
                 revision: str | None = None, latest: dict | None = None):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.reason = reason
        self.revision = revision
        self.latest = latest


def _config_http_error_handler(request: Request, exc: ConfigHTTPError):
    """把业务错误转成中文原因与机器码；409 另带冲突原因、最新配置与修订号供差异展示。"""
    content = {"detail": exc.detail, "error": {"code": exc.code}}
    if exc.reason:
        content["reason"] = exc.reason
    if exc.revision is not None:
        content.update({
            "config_revision": exc.revision,
            "config": exc.latest,
            "indexes": [{"name": name, "code": code} for name, code in index_registry.INDEX_MAP.items()],
            "path": CONFIG_REL,
        })
    return JSONResponse(status_code=exc.status, content=content)


def _strip_etag(value: str) -> str:
    """兼容 If-Match 的弱/强引号：W/"cfg-v1:..." 与 "cfg-v1:..." 都还原为裸 token。"""
    value = value.strip()
    if value.startswith("W/") or value.startswith("w/"):
        value = value[2:].strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        value = value[1:-1]
    return value


def _revision_conflict(expect: str | None, actual: str) -> None:
    """校验客户端期望版本；缺失/过期/两处不一致统一 409，绝不替客户端取最新版本盲写。"""
    if not expect:
        raise ConfigRevisionError("CONFIG_REVISION_REQUIRED", "保存配置必须携带当前 config_revision（或 If-Match）。",
                                  actual, None, reason="missing")
    same = hmac.compare_digest(expect.encode("utf-8"), actual.encode("utf-8"))
    if same is not True and not same:
        raise ConfigRevisionError(
            "CONFIG_REVISION_CONFLICT",
            "配置在打开后已被修改，草稿尚未保存。请重新读取最新配置，或合并后带新版本重试。",
            actual, None, reason="stale")


def _latest_config_snapshot() -> tuple[str, dict | None]:
    """读取冲突时的最新修订号与可展示配置；外部编辑非法时配置给 null，不让坏状态进草稿。"""
    try:
        with open(CONFIG_PATH, "rb") as fh:
            data = fh.read()
    except FileNotFoundError:
        return MISSING_CONFIG_REVISION, {"version": 1, "funds": []}
    except OSError:
        return config_revision_of(None), None
    revision = config_revision_of(data)
    try:
        return revision, load_config_file(CONFIG_PATH)["raw"]
    except ConfigError:
        return revision, None


def sanitize_config_for_storage(raw) -> dict:
    """校验并剥除未声明字段，返回可写回 config/funds.json 的规范对象。

    仅保留公开配置 schema 字段（version/funds/policy），避免把未知字段写进运行期配置；
    校验失败抛 ConfigError，由路由层转 422。
    """
    validate_config(raw)
    clean: dict = {"version": 1, "funds": []}
    for item in raw["funds"]:
        entry = {"code": item["code"]}
        for key in ("name", "index", "index_code", "weight"):
            value = item.get(key)
            if value is None:
                continue
            if key in ("name", "index"):
                entry[key] = value.strip()
            elif key == "weight":
                entry[key] = float(value)
            else:
                entry[key] = value
        clean["funds"].append(entry)
    policy_raw = raw.get("policy")
    if isinstance(policy_raw, dict):
        policy = {}
        targets = policy_raw.get("targets")
        if isinstance(targets, dict) and targets:
            policy["targets"] = {str(k): v for k, v in targets.items()}
        for key in (
            "deviation_pp", "drawdown_review_pct",
            "valuation_low_pct", "valuation_high_pct",
            "duplicate_exposure_review_pct", "top1_review_pct", "top3_review_pct",
        ):
            value = policy_raw.get(key)
            if value is not None:
                policy[key] = value
        # 请求里显式提交了 policy（即使为空对象/仅 null 字段）就原样保留为 {} 或过滤后的声明字段，
        # 不把它当「未提交」丢掉；仅请求完全省略 policy 时保存结果也不添该键（REVIEW_FIX2_SPEC §1.2）
        clean["policy"] = policy
    return clean


def save_editable_config(raw, expected_revision: str | None = None) -> dict:
    """带乐观并发的原子保存：锁内重读旧字节、比较修订号后才写临时文件并替换。

    期望修订号为空视为冲突；冲突/校验失败不改旧文件、不清总览缓存、不触发刷新。
    进程内锁只支持单应用实例写（部署文档限定），跨进程编辑由内容摘要识别。
    """
    clean = sanitize_config_for_storage(raw)
    directory = os.path.dirname(CONFIG_PATH)
    tmp_path = CONFIG_PATH + ".tmp"
    with _config_write_lock:
        try:
            with open(CONFIG_PATH, "rb") as fh:
                old_bytes = fh.read()
        except FileNotFoundError:
            old_bytes = None
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"读取基金配置失败：{exc}")
        actual = config_revision_of(old_bytes)
        try:
            _revision_conflict(expected_revision, actual)
        except ConfigRevisionError as exc:
            # 冲突响应携带最新可读配置供差异展示；坏文件不灌入草稿，只给 null
            try:
                latest = load_config_file(CONFIG_PATH)["raw"] if old_bytes is not None else None
            except ConfigError:
                latest = None
            exc.latest = latest
            raise
        # 锁内还须确认旧文件本身可校验：损坏/非法旧配置即使字节摘要匹配也不允许被覆盖（先修原文件，返回 422）
        if old_bytes is not None:
            load_config_file(CONFIG_PATH)
        try:
            os.makedirs(directory, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(clean, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            with open(tmp_path, "rb") as fh:
                new_bytes = fh.read()
            os.replace(tmp_path, CONFIG_PATH)
        except OSError as exc:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            raise HTTPException(status_code=500, detail=f"保存基金配置失败：{exc}")
    clear_overview_cache()
    return {"config": clean, "config_revision": config_revision_of(new_bytes)}


# ---------------------------------------------------------------------------
# 基金 → 指数解析
# ---------------------------------------------------------------------------

def resolve_tracking(cfg_fund: dict, cache_fund: dict | None, local_index_name: str | None = None,
                     index_map: dict | None = None) -> tuple[str | None, str | None, str]:
    """逐字段解析基金跟踪指数，返回 (指数名, 指数代码, 来源)。

    优先级：配置 index_code/index → 缓存 F10（tracked_index_raw 归一）→ 本地 etf_basic.index_name
     meta.index_map → 未识别。来源取值 config / auto / local_db / unresolved。
    """
    cfg_index = cfg_fund.get("index")
    cfg_code = cfg_fund.get("index_code")
    if cfg_code:
        name = CODE_TO_NAME.get(cfg_code) or cfg_index or cfg_code
        return name, cfg_code, "config"
    if cfg_index:
        res = resolve_index_text(cfg_index)
        if res:
            return res[0], res[1], "config"
        return cfg_index, None, "unresolved"
    cache_fund = cache_fund or {}
    if cache_fund.get("index_code"):
        code = str(cache_fund["index_code"])
        return cache_fund.get("index") or CODE_TO_NAME.get(code) or code, code, "auto"
    raw = cache_fund.get("tracked_index_raw") or cache_fund.get("index")
    if raw:
        res = resolve_index_text(raw)
        if res:
            return res[0], res[1], "auto"
    if local_index_name:
        res = resolve_index_text(local_index_name)
        if res:
            return res[0], res[1], "local_db"
        code = (index_map or {}).get(local_index_name)
        if isinstance(code, str) and re.fullmatch(r"\d{6}", code):
            return CODE_TO_NAME.get(code) or local_index_name, code, "local_db"
    if cache_fund.get("tracked_index_raw"):
        return str(cache_fund["tracked_index_raw"]), None, "unresolved"
    return None, None, "unresolved"


# 唯一纳入条件（REVIEW_FIX_SPEC §2.1）：所有聚合消费点都必须以 mapping_mode 是否在此集合为准，
# 不得只判 supported 或 index_code——元数据不可信/未知指数时 index_code 可能仅作展示保留。
INCLUDED_MAPPING_MODES = ("tracked_index", "manual_proxy")
INDEX_FUND_TYPE_MARKER = "指数型-股票"


def metadata_trusted(code: str, cache_fund: dict | None) -> bool:
    """F10 元数据是否可信（REVIEW_FIX_SPEC §2.1；读取侧与刷新侧共用）。

    仅以 F10 缓存字段为准：name 必须是 strip 后非空且不等于基金代码本身的字符串，
    type 必须是 strip 后非空且不为 "unknown" 的字符串；配置 name、本地 etf_basic.name
    或代码回退都不能让元数据变可信。
    """
    if not isinstance(cache_fund, dict):
        return False
    name = cache_fund.get("name")
    fund_type = cache_fund.get("type")
    if not isinstance(name, str) or not name.strip() or name.strip() == code:
        return False
    if not isinstance(fund_type, str) or not fund_type.strip() or fund_type.strip() == "unknown":
        return False
    return True


def resolve_fund_mapping(cfg_fund: dict, cache_fund: dict | None, code: str,
                         local_index_name: str | None = None,
                         index_map: dict | None = None) -> dict:
    """判定单只基金的元数据可信度、映射模式与状态（REVIEW_FIX_SPEC §2/§3）。

    返回 index/index_code/index_source（可能仅用于展示）、mapping_mode、supported、status、
    metadata_valid、fund_type、index_fund、manual_override、index_in_registry。
    纳入不变量：status=="ok" ⇔ supported ⇔ mapping_mode ∈ INCLUDED_MAPPING_MODES，
    且纳入时 index_code 必在规范指数注册表（CODE_TO_NAME）内。
    """
    cf = cache_fund if isinstance(cache_fund, dict) else {}
    trusted = metadata_trusted(code, cf)
    index, index_code, index_source = resolve_tracking(cfg_fund, cf, local_index_name, index_map)
    manual_override = bool(cfg_fund.get("index") or cfg_fund.get("index_code"))
    index_in_registry = bool(index_code and index_code in CODE_TO_NAME)
    out = {
        "index": index, "index_code": index_code, "index_source": index_source,
        "metadata_valid": trusted, "fund_type": "unknown", "index_fund": False,
        "manual_override": manual_override, "index_in_registry": index_in_registry,
        "mapping_mode": None, "supported": False, "status": "degraded",
    }
    if not trusted:
        # 元数据不可信：不论本地池或配置能否解析指数，一律只展示不参与聚合，主状态恒为 degraded
        return out
    fund_type = str(cf.get("type")).strip()
    index_fund = INDEX_FUND_TYPE_MARKER in fund_type
    out["fund_type"] = fund_type
    out["index_fund"] = index_fund
    if index_fund:
        # 指数型基金：按跟踪指数（或配置手动覆盖的跟踪指数）纳入，代码必须在规范注册表内
        if index_code is None:
            out["status"] = "degraded"
        elif index_in_registry:
            out.update(status="ok", supported=True, mapping_mode="tracked_index")
        else:
            out["status"] = "unsupported"
        return out
    # 已知非指数型（主动/货币/债券等）：默认不纳入；仅配置显式参考指数且在注册表内时按代理口径纳入
    if not manual_override:
        # 未配置参考指数时输出 index/index_code 为 null（解析结果不代表可代理，不作为参考口径展示）
        out.update(index=None, index_code=None, index_source="unresolved", status="unsupported")
        return out
    if index_in_registry:
        out.update(status="ok", supported=True, mapping_mode="manual_proxy")
    else:
        out["status"] = "unsupported"
    return out


def _resolve_funds(cfg: dict, cache: dict | None, local: dict,
                   mapping_plan: list[dict] | None = None) -> list[dict]:
    """逐条解析基金元数据（名称/类型/指数/风格/权重/状态），无效条目不阻塞其他条目。

    元数据可信度与映射判定统一委托 resolve_fund_mapping（REVIEW_FIX_SPEC §2/§3）：
    不可信元数据即使本地池/配置能解析指数也 mapping_mode=null、不参与任何聚合。
    """
    funds_cfg = cfg["funds"]
    weight_mode = cfg["weight_mode"]
    cache_funds = (cache or {}).get("funds") or {}
    basic = local.get("etf_basic") or {}
    index_map = local.get("index_map") or {}
    raw_weights = [float(f["weight"]) if weight_mode == "explicit" else 1.0 for f in funds_cfg]
    wsum = sum(raw_weights) or 1.0
    out: list[dict] = []
    for i, (f, w) in enumerate(zip(funds_cfg, raw_weights)):
        code = f["code"]
        cf = cache_funds.get(code) or {}
        lf = basic.get(code) or {}
        warnings: list[dict] = []
        # 名称展示优先级不变：配置 name → F10 缓存 name → 本地 etf_basic.name → 代码本身
        if f.get("name"):
            name, name_source = f["name"], "config"
        elif cf.get("name"):
            name, name_source = str(cf["name"]), "eastmoney_f10"
        elif lf.get("name"):
            name, name_source = str(lf["name"]), "local_db"
        else:
            name, name_source = code, "code_fallback"

        # 读取侧只解析一次；刷新传入同一次有效映射计划，不能由展示值反推有效映射。
        m = (mapping_plan[i]["resolution"] if mapping_plan is not None
             else resolve_fund_mapping(f, cf, code, lf.get("index_name"), index_map))
        trusted = m["metadata_valid"]
        fund_type = m["fund_type"]
        index, index_code, index_source = m["index"], m["index_code"], m["index_source"]
        index_in_registry = m["index_in_registry"]
        manual_override = m["manual_override"]
        index_fund = m["index_fund"]
        mapping_mode = m["mapping_mode"]
        supported = m["supported"]
        status = m["status"]
        style = INDEX_STYLE.get(index, "未分类") if index else "未分类"

        if not trusted:
            # 元数据不可信（缺有效简称/类型缺失或 unknown）：类型统一展示为 unknown，
            # 不输出 FUND_TYPE_UNSUPPORTED/INDEX_UNRESOLVED/INDEX_FUND_PROXY_CALIBER/REFERENCE_INDEX_PROXY
            warnings.append(_warn(
                "METADATA_MISSING", "warn", f"fund:{code}",
                f"{code} 缺少有效的 F10 基金简称或基金类型，元数据不可信：mapping_mode=null，"
                "不参与任何聚合（暴露/估值/风险/资金面/纪律/重叠均不计入）；配置或本地监测池解析出的指数不生效，仅作展示。",
            ))
            if lf:
                warnings.append(_warn(
                    "METADATA_FALLBACK_LOCAL", "info", f"fund:{code}",
                    f"缓存中暂无 {code} 可信元数据，名称/跟踪指数仅回退本地监测池用于展示，不参与聚合。",
                ))
            if manual_override:
                warnings.append(_warn(
                    "INDEX_OVERRIDE_IGNORED", "warn", f"fund:{code}",
                    "配置的 index/index_code 因 F10 元数据不可信未生效，仅作展示；该基金 mapping_mode=null，不参与任何聚合。",
                ))
            if index_code is not None and not index_in_registry:
                warnings.append(_warn(
                    "INDEX_UNSUPPORTED", "warn", f"fund:{code}",
                    f"{code} 解析出的指数代码「{index_code}」不在已支持指数映射内，不纳入任何聚合；该代码仅作展示。",
                ))
        elif index_fund:
            if status == "ok":
                # 场外 ETF 联接 / 普通指数 / 指数增强 / LOF 按跟踪指数代理，给中性口径说明
                if index_code is not None and not (("ETF" in name) and ("联接" not in name)):
                    warnings.append(_warn(
                        "INDEX_FUND_PROXY_CALIBER", "info", f"fund:{code}",
                        f"{code}（{name}）按跟踪指数「{index}」（{index_code}）作为代理口径；ETF联接/场外指数/指数增强/LOF "
                        "按跟踪指数代理，非真实持仓穿透，也不代表基金净值。",
                    ))
            elif status == "degraded":
                warnings.append(_warn(
                    "INDEX_UNRESOLVED", "warn", f"fund:{code}",
                    f"{code} 跟踪指数未识别，已归入未识别权重；可在配置中手动填写 index/index_code。",
                ))
            else:  # unsupported：跟踪/配置代码不在注册表，仅展示诊断
                warnings.append(_warn(
                    "INDEX_UNSUPPORTED", "warn", f"fund:{code}",
                    f"{code} 的指数「{index or index_code}」（{index_code}）不在已支持指数映射内，"
                    "不纳入任何聚合；index/index_code 仅作展示。",
                ))
        else:
            # 元数据可信的已知非指数型基金
            if status == "ok":  # manual_proxy
                warnings.append(_warn(
                    "REFERENCE_INDEX_PROXY", "warn", f"fund:{code}",
                    f"{code} 为「{fund_type}」非指数型基金，已按配置的参考指数「{index}」（{index_code}）作为代理口径"
                    "（manual_proxy）纳入暴露/估值/回撤/纪律；这是参考指数代理，不代表基金真实持仓穿透或净值。",
                ))
            else:
                if manual_override and not index_in_registry:
                    warnings.append(_warn(
                        "INDEX_UNSUPPORTED", "warn", f"fund:{code}",
                        f"{code} 手动指定的参考指数（{index or index_code or '未识别'}，{index_code}）不在已支持指数映射内，"
                        "仍按不支持处理；index/index_code 仅作展示。",
                    ))
                warnings.append(_warn(
                    "FUND_TYPE_UNSUPPORTED", "warn", f"fund:{code}",
                    f"{code} 为「{fund_type}」非指数型基金（名称「{name}」），默认不计入暴露/估值/风险/资金面聚合；"
                    "如需按参考指数代理，可在配置中显式填写 index 或 index_code。",
                ))

        out.append({
            "code": code, "name": name, "type": fund_type, "supported": bool(supported), "status": status,
            # mapping_mode：tracked_index（按跟踪指数口径）/ manual_proxy（主动基金按配置参考指数代理）/ null（未参与）
            "mapping_mode": mapping_mode,
            # 只读派生标记：供 presentation 角色判定与诊断使用，不改变任何既有聚合口径
            "metadata_valid": bool(trusted),
            "weight_raw": round(w, 4),
            "weight_basis": "equal_default" if weight_mode == "equal_default" else "explicit",
            "weight_pct": round(100.0 * w / wsum, 4),
            "_frac": w / wsum,
            "index": index, "index_code": index_code, "style": style,
            "name_source": name_source, "index_source": index_source, "warnings": warnings,
        })
    return out


def _public_funds(funds: list[dict]) -> list[dict]:
    """去掉内部权重字段后的基金列表（对外 JSON 用）。"""
    return [{k: v for k, v in f.items() if not k.startswith("_")} for f in funds]


def _held_indices(funds: list[dict]) -> list[dict]:
    """已纳入聚合的指数暴露（按指数合并，按权重降序、代码升序）。

    唯一纳入条件为 mapping_mode ∈ INCLUDED_MAPPING_MODES（REVIEW_FIX_SPEC §2.1）：
    元数据不可信/未知指数的基金即使带展示用 index_code 也不得进入聚合。
    """
    groups: dict[str, dict] = {}
    for f in funds:
        if f.get("mapping_mode") not in INCLUDED_MAPPING_MODES or not f.get("index_code"):
            continue
        code = f["index_code"]
        g = groups.get(code)
        if g is None:
            name = CODE_TO_NAME.get(code) or f["index"]
            g = groups[code] = {
                "index": name, "index_code": code, "style": INDEX_STYLE.get(name, "未分类"),
                "weight_pct": 0.0, "funds": [],
            }
        g["weight_pct"] += f["_frac"] * 100.0
        g["funds"].append(f)
    out = list(groups.values())
    for g in out:
        g["funds"].sort(key=lambda f: (-f["_frac"], f["code"]))
    out.sort(key=lambda g: (-g["weight_pct"], g["index_code"]))
    return out


CONFIG_FINGERPRINT_VERSION = "lm-config-v3"
CACHE_SCHEMA_VERSION = 2


def _finance_mapping_plan(cfg: dict, cache: dict | None, local: dict) -> list[dict]:
    """由权威元数据解析有效映射，供聚合和缓存换算共用；不能由调用方注入结果。"""
    basic = local.get("etf_basic") or {}
    plan = []
    for f in cfg["funds"]:
        code = f["code"]
        cf = ((cache or {}).get("funds") or {}).get(code)
        m = resolve_fund_mapping(f, cf, code, (basic.get(code) or {}).get("index_name"), (local or {}).get("index_map"))
        active = (m["mapping_mode"] in INCLUDED_MAPPING_MODES and m["index_code"] in CODE_TO_NAME
                  and metadata_trusted(code, cf))
        plan.append({
            "code": code, "weight": float(f["weight"]) if cfg["weight_mode"] == "explicit" else 1.0,
            "index_code": m["index_code"] if active else None, "mapping_mode": m["mapping_mode"] if active else None,
            "resolution": m,
        })
    return plan


def config_fingerprint(plan: list[dict]) -> str:
    """从已规范化配置与有效计划生成 lm-config-v3:<64 位小写 SHA-256>。"""
    # 仅携实际有效映射及该代码的规范名；新增其它指数或修改显示标签不影响指纹。
    policy = plan["policy"]
    mapping = [{"code": f["code"], "index_code": f["index_code"], "mapping": f["mapping_mode"]}
               for f in plan["mapping_plan"] if f["mapping_mode"] in INCLUDED_MAPPING_MODES and f["index_code"]]
    # 显式权重保留配置的基金顺序与全部基金（含未可信项），基金 HHI 的分子/分母也使用此序。
    # 归一后的比例/目标及默认阈值体现实际规则；同比例缩放、十进制等值与省略默认项等价。
    weights = plan["_weight_ratio"]
    targets = plan["_target_ratio"]
    effective = sorted(({**f, "registry_name": CODE_TO_NAME[f["index_code"]]} for f in mapping), key=lambda f: f["code"])
    payload = {
        "effective_mapping": effective,
        "weights": weights, "policy_targets": targets,
        "deviation_pp": float(policy["deviation_pp"]) if policy["deviation_pp"] is not None else None,
        "drawdown_review_pct": float(policy["drawdown_review_pct"]) if policy["drawdown_review_pct"] is not None else None,
        "thresholds": {k: float(policy.get(k)) if policy.get(k) is not None else float(JUDGMENT_THRESHOLD_DEFAULTS[k])
                       for k in JUDGMENT_THRESHOLD_FIELDS},
    }
    return CONFIG_FINGERPRINT_VERSION + ":" + hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 本地库只读加载
# ---------------------------------------------------------------------------

def _load_local(conn: sqlite3.Connection) -> dict:
    """一次性只读加载长期台需要的本地表（index_daily / etf_daily / etf_share / etf_basic / meta）。"""
    data: dict = {
        "index_series": {}, "etf_close": {}, "shares": {}, "etf_basic": {},
        "index_map": {}, "meta": {}, "calendar": [], "as_of": None, "benchmark_code": "000001",
    }
    for r in conn.execute("SELECT index_code, trade_date, close FROM index_daily ORDER BY index_code, trade_date"):
        data["index_series"].setdefault(r["index_code"], []).append((r["trade_date"], float(r["close"])))
    # etf_basic 一并读出 grp（core / watch），供「场内 ETF 指数代理口径」选代理 ETF：优先核心池，无核心则观察池
    for r in conn.execute("SELECT ts_code, name, index_name, grp FROM etf_basic"):
        data["etf_basic"][r["ts_code"]] = {"name": r["name"], "index_name": r["index_name"], "grp": r["grp"]}
    for r in conn.execute("SELECT key, value FROM meta"):
        data["meta"][r["key"]] = r["value"]
    try:
        loaded_map = json.loads(data["meta"].get("index_map") or "{}")
        data["index_map"] = loaded_map if isinstance(loaded_map, dict) else {}
    except ValueError:
        data["index_map"] = {}
    for r in conn.execute("SELECT ts_code, trade_date, close FROM etf_daily"):
        data["etf_close"].setdefault(r["ts_code"], {})[r["trade_date"]] = float(r["close"])
    # 份额只取仍在 etf_basic 中的标的：已移出监测池的孤儿快照不得计入任何口径
    for r in conn.execute(
        "SELECT s.ts_code AS ts_code, s.trade_date AS trade_date, s.share_fen AS share_fen "
        "FROM etf_share s JOIN etf_basic b ON b.ts_code = s.ts_code"
    ):
        data["shares"].setdefault(r["ts_code"], {})[r["trade_date"]] = float(r["share_fen"])
    bench = data["meta"].get("benchmark_code") or "000001"
    data["benchmark_code"] = bench
    cal = [d for d, _ in data["index_series"].get(bench, [])]
    if not cal:
        cal = sorted({d for series in data["index_series"].values() for d, _ in series})
    data["calendar"] = cal
    all_dates = [d for series in data["index_series"].values() for d, _ in series]
    data["as_of"] = max(all_dates) if all_dates else (data["meta"].get("trade_date") or None)
    return data


def _load_local_safe() -> tuple[dict, str | None]:
    """只读加载本地库；库缺失/损坏时降级为空数据 + 错误原因，不抛 5xx。"""
    try:
        conn = connect(readonly=True)
    except (FileNotFoundError, sqlite3.Error) as exc:
        return _empty_local(), f"本地数据库不可读：{exc}"
    try:
        return _load_local(conn), None
    except sqlite3.Error as exc:
        return _empty_local(), f"本地数据库读取失败：{exc}"
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _empty_local() -> dict:
    """本地库不可用时的空数据结构（所有读数返回 null 而不是编造）。"""
    return {
        "index_series": {}, "etf_close": {}, "shares": {}, "etf_basic": {},
        "index_map": {}, "meta": {}, "calendar": [], "as_of": None, "benchmark_code": "000001",
    }


# ---------------------------------------------------------------------------
# 缓存读取
# ---------------------------------------------------------------------------

def _read_market_cache() -> tuple[dict | None, str | None]:
    """读取外部缓存 data/longterm_market.json；缺失或损坏返回 (None, 原因)。"""
    if not os.path.exists(MARKET_CACHE_PATH):
        return None, "missing"
    try:
        with open(MARKET_CACHE_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        return None, f"invalid: {exc}"
    if not isinstance(data, dict):
        return None, "invalid: 根节点不是对象"
    return data, None


def _parse_iso_dt(value) -> datetime | None:
    """解析 ISO 时间戳；无时区按北京时间处理。"""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt


# ---------------------------------------------------------------------------
# ① 持仓穿透与重叠
# ---------------------------------------------------------------------------

def _build_exposure(funds: list[dict], cfg: dict) -> dict:
    """指数暴露、风格分组、同指数重复与集中度（配置快照口径）。"""
    policy = cfg["policy"]
    target_by_code = {t["index_code"]: t["target_weight_pct"] for t in policy.get("targets") or []}
    held = _held_indices(funds)
    resolved = sum(h["weight_pct"] for h in held)

    by_index = []
    for h in held:
        target = target_by_code.get(h["index_code"])
        by_index.append({
            "index": h["index"], "index_code": h["index_code"], "style": h["style"],
            "weight_pct": round(h["weight_pct"], 2),
            "fund_codes": [f["code"] for f in h["funds"]], "fund_count": len(h["funds"]),
            "duplicate": len(h["funds"]) >= 2,
            "target_weight_pct": target,
            "deviation_pp": round(h["weight_pct"] - target, 2) if target is not None else None,
        })

    # 风格分组固定四项返回，权重之和恒为 100%（未识别/unsupported 权重落入未分类）
    by_style = []
    others_rounded = 0.0
    for style in ("大盘", "中小盘", "成长"):
        members = [h for h in held if h["style"] == style]
        w = round(sum(h["weight_pct"] for h in members), 2)
        others_rounded += w
        by_style.append({
            "style": style, "weight_pct": w,
            # 指数代码按暴露权重降序、同权重按代码升序（与 by_index 顺序一致）
            "index_codes": [h["index_code"] for h in members],
        })
    by_style.append({
        "style": "未分类", "weight_pct": round(100.0 - others_rounded, 2),
        "index_codes": [h["index_code"] for h in held if h["style"] == "未分类"],
    })

    duplicates = []
    for h in held:
        if len(h["funds"]) >= 2:
            duplicates.append({
                "index": h["index"], "index_code": h["index_code"],
                "weight_pct": round(h["weight_pct"], 2), "fund_count": len(h["funds"]),
                "funds": [{"code": f["code"], "weight_pct": round(f["_frac"] * 100.0, 4)} for f in h["funds"]],
            })
    duplicate_exposure_pct = round(sum(h["weight_pct"] for h in held if len(h["funds"]) >= 2), 2)

    # 基金集中度只统计已纳入映射（mapping_mode 非 null）的基金：不可信/未支持基金不进入 concentration
    # 基金层 HHI 用全部配置权重的平方和（未解析/不可信基金同样参与），与指数层分母分开（REVIEW_FIX2_SPEC §2）
    fund_hhi = None
    if funds:
        frac_sum = sum(f["_frac"] for f in funds)
        fund_hhi = round(min(1.0, max(0.0, sum((f["_frac"] / frac_sum) ** 2 for f in funds))), 4)
    fund_count = len(funds)
    resolved_fund_count = sum(1 for f in funds if f.get("mapping_mode") in INCLUDED_MAPPING_MODES)
    fund_hhi_fields = {
        "fund_hhi_basis": "configured_weight_funds",
        "fund_hhi_coverage_pct": 100 if funds else None,
        "fund_count": fund_count,
        "resolved_fund_count": resolved_fund_count,
    }
    if resolved > 0:
        ps = [h["weight_pct"] / resolved for h in held]
        hhi = sum(p * p for p in ps)
        ranked = sorted(held, key=lambda h: (-h["weight_pct"], h["index_code"]))
        top3 = ranked[:3]
        concentration = {
            "basis": "resolved_index_exposure",
            "status": "ok" if 100.0 - resolved <= 0.005 else "partial",
            "index_hhi": round(hhi, 4),
            "effective_n": round(1.0 / hhi, 2) if hhi > 0 else None,
            "top1_index_pct": round(ranked[0]["weight_pct"], 2),
            "top3_index_pct": round(sum(h["weight_pct"] for h in top3), 2),
            "top3_indices": [h["index"] for h in top3],
            "fund_hhi": fund_hhi,
            "coverage_pct": round(resolved, 2),
            **fund_hhi_fields,
        }
    else:
        concentration = {
            "basis": "resolved_index_exposure", "status": "unavailable",
            "index_hhi": None, "effective_n": None, "top1_index_pct": None,
            "top3_index_pct": None, "top3_indices": [], "fund_hhi": fund_hhi, "coverage_pct": 0.0,
            **fund_hhi_fields,
        }

    return {
        "total_weight_pct": 100.0,
        "resolved_weight_pct": round(resolved, 2),
        "unresolved_weight_pct": round(100.0 - resolved, 2),
        "by_index": by_index,
        "by_style": by_style,
        "duplicates": duplicates,
        "duplicate_exposure_pct": duplicate_exposure_pct,
        "concentration": concentration,
    }


def _build_overlap(funds: list[dict], cache: dict | None) -> dict:
    """股票级重叠（增强、可降级）：指数前十大成分与基金季报前十大重仓两套口径分开返回。"""
    held = _held_indices(funds)
    cs = (cache or {}).get("csindex") or {}
    top10 = cs.get("top10") or {}

    # 口径 1：中证官网指数前十大成分权重（仅覆盖中证/上证系列，未覆盖指数不猜）
    idx_entries = []
    uncovered: list[str] = []
    covered_idx: list[tuple[str, dict]] = []
    for h in held:
        item = top10.get(h["index_code"])
        stocks = (item or {}).get("stocks") or []
        if item and stocks:
            stock_map = {
                str(s.get("code")): {
                    "rank": s.get("rank"), "code": s.get("code"), "name": s.get("name"),
                    "weight_pct": s.get("weight_pct"), "industry": s.get("industry"),
                }
                for s in stocks if s.get("code")
            }
            covered_idx.append((h["index_code"], {"name": h["index"], "stocks": stock_map}))
            idx_entries.append({
                "index": h["index"], "index_code": h["index_code"], "as_of": item.get("as_of"),
                "top10_weight_pct": item.get("top10_sum_pct"),
                "stocks": list(stock_map.values()),
            })
        else:
            uncovered.append(h["index_code"])
    idx_pairs = []
    for i in range(len(covered_idx)):
        for j in range(i + 1, len(covered_idx)):
            code_a, ga = covered_idx[i]
            code_b, gb = covered_idx[j]
            sa, sb = ga["stocks"], gb["stocks"]
            common = [c for c in sa if c in sb]
            common.sort(key=lambda c: (-(sa[c].get("weight_pct") or 0), c))
            idx_pairs.append({
                "a_index_code": code_a, "b_index_code": code_b,
                "a_index": ga["name"], "b_index": gb["name"],
                "common_count": len(common),
                "common_stocks": [
                    {"code": c, "name": sa[c].get("name") or sb[c].get("name"),
                     "a_weight_pct": sa[c].get("weight_pct"), "b_weight_pct": sb[c].get("weight_pct")}
                    for c in common
                ],
                "weighted_overlap_pct": round(sum(
                    min(sa[c].get("weight_pct") or 0.0, sb[c].get("weight_pct") or 0.0) for c in common
                ), 2),
            })
    idx_status = "unavailable" if not idx_entries else ("ok" if not uncovered else "partial")
    idx_as_of = max([e["as_of"] for e in idx_entries if e.get("as_of")], default=None)
    index_top10 = {
        "source": "csindex_official_top10", "as_of": idx_as_of, "status": idx_status,
        "indices": idx_entries, "pairs": idx_pairs, "uncovered_index_codes": uncovered,
    }

    # 口径 2：天天基金 F10 季报前十大重仓（占净值比例，报告期滞后一个季度）
    # t9 修复 F2：读取缓存前先做值域校验；异常值（如旧版解析错列产生的 4122829.66）不展示、不参与重叠，记入 invalid 列表并给 warning
    fh = (cache or {}).get("fund_holdings") or {}
    f_entries = []
    f_uncovered: list[str] = []
    invalid_holdings: list[dict] = []
    covered_funds: list[tuple[str, dict]] = []
    for f in funds:
        if f.get("mapping_mode") not in INCLUDED_MAPPING_MODES or not f.get("index_code"):
            continue
        item = fh.get(f["code"])
        if item is not None:
            valid, reason = validate_fund_holdings(item)
            if not valid:
                invalid_holdings.append({"fund_code": f["code"], "reason": reason})
                item = None
        stocks = (item or {}).get("stocks") or []
        if item and stocks:
            stock_map = {
                str(s.get("code")): {
                    "rank": s.get("rank"), "code": s.get("code"), "name": s.get("name"),
                    "weight_pct": s.get("weight_pct"),
                }
                for s in stocks if s.get("code")
            }
            covered_funds.append((f["code"], {"name": f["name"], "stocks": stock_map}))
            f_entries.append({
                "fund_code": f["code"], "report_date": item.get("report_date"),
                "top10_weight_pct": item.get("top10_weight_pct"), "stocks": list(stock_map.values()),
            })
        else:
            f_uncovered.append(f["code"])
    f_pairs = []
    for i in range(len(covered_funds)):
        for j in range(i + 1, len(covered_funds)):
            code_a, ga = covered_funds[i]
            code_b, gb = covered_funds[j]
            sa, sb = ga["stocks"], gb["stocks"]
            common = [c for c in sa if c in sb]
            common.sort(key=lambda c: (-(sa[c].get("weight_pct") or 0), c))
            f_pairs.append({
                "a_fund_code": code_a, "b_fund_code": code_b,
                "common_count": len(common),
                "common_stocks": [
                    {"code": c, "name": sa[c].get("name") or sb[c].get("name"),
                     "a_weight_pct": sa[c].get("weight_pct"), "b_weight_pct": sb[c].get("weight_pct")}
                    for c in common
                ],
                "weighted_overlap_nav_pct": round(sum(
                    min(sa[c].get("weight_pct") or 0.0, sb[c].get("weight_pct") or 0.0) for c in common
                ), 2),
            })
    f_status = "unavailable" if not f_entries else ("ok" if not f_uncovered else "partial")
    fund_top10 = {
        "source": "eastmoney_f10_jjcc",
        "as_of": max([e["report_date"] for e in f_entries if e.get("report_date")], default=None),
        "status": f_status, "funds": f_entries, "pairs": f_pairs, "uncovered_fund_codes": f_uncovered,
        # 缓存值域异常被忽略的基金（不展示、不参与重叠）
        "invalid_fund_codes": [x["fund_code"] for x in invalid_holdings],
        "invalid_holdings": invalid_holdings,
    }
    return {"stock_level": {"index_top10": index_top10, "fund_top10": fund_top10}}


# ---------------------------------------------------------------------------
# ② 估值与赔率
# ---------------------------------------------------------------------------

def _clean_points(points, positive: bool = True) -> list[tuple[str, float]]:
    """清洗历史点序列为按日期升序的 (YYYY-MM-DD, float)；无效点直接丢弃。"""
    out: list[tuple[str, float]] = []
    if not isinstance(points, list):
        return out
    for p in points:
        if not isinstance(p, (list, tuple)) or len(p) < 2:
            continue
        d = _norm_date(p[0])
        v = p[1]
        if d is None or not _is_num(v):
            continue
        if positive and v <= 0:
            continue
        out.append((d, float(v)))
    out.sort(key=lambda x: x[0])
    return out


def _percentile_block(series: list[tuple[str, float]], current, win_start: str | None,
                      win_end: str | None, frequency: str | None) -> tuple[float | None, dict | None]:
    """历史分位：pct = #(窗口内 v < 当前值) / 窗口内样本数 × 100（严格小于，含当前观测在分母）。

    窗口 = [win_end 往前 10 个日历年, win_end]；序列起始晚于窗口起点时用可得全部样本。
    """
    if current is None or not series or not win_start or not win_end:
        return None, None
    pts = [(d, v) for d, v in series if win_start <= d <= win_end]
    n = len(pts)
    if n == 0:
        return None, None
    pct = round(sum(1 for _, v in pts if v < current) / n * 100.0, 1)
    return pct, {
        "start": max(win_start, pts[0][0]), "end": win_end, "sample_n": n, "frequency": frequency,
    }


def _erp_series(pe_series: list[tuple[str, float]], tr_points: list[tuple[str, float]],
                tr_dates: list[str]) -> list[tuple[str, float]]:
    """按 PE 历史逐点对齐当日可得的最近 10Y 国债（间隔 >10 自然日丢弃），生成 ERP 历史序列。"""
    out: list[tuple[str, float]] = []
    for d, pe in pe_series:
        if pe <= 0:
            continue
        idx = bisect.bisect_right(tr_dates, d) - 1
        if idx < 0:
            continue
        td, ty = tr_points[idx]
        if (date.fromisoformat(d) - date.fromisoformat(td)).days > 10:
            continue
        out.append((d, 100.0 / pe - ty))
    return out


def _build_valuation(funds: list[dict], cache: dict | None, as_of: str | None) -> tuple[list[dict], dict]:
    """逐持有指数计算 PE(TTM)/PB/股息率/ROE/ERP 与历史分位；缺失字段返回 null + missing。"""
    held = _held_indices(funds)
    cs = (cache or {}).get("csindex") or {}
    dj = (cache or {}).get("danjuan") or {}
    tr = (cache or {}).get("treasury") or {}
    cs_val = cs.get("valuation") or {}
    cs_val_by_code: dict[str, dict] = {}
    for it in cs_val.get("items") or []:
        code = NAME_TO_CODE.get(it.get("indexName"))
        if code:
            cs_val_by_code[code] = it
    cs_hist = cs.get("pe_history") or {}
    dj_current = dj.get("current") or {}
    dj_pe_hist = dj.get("pe_history") or {}
    dj_pb_hist = dj.get("pb_history") or {}

    # 10Y 国债：取 ≤ as_of 的最新有效值，距 as_of 超过 10 个自然日视为缺失
    tr_points = sorted(
        (_norm_date(p[0]), float(p[1])) for p in (tr.get("points") or [])
        if isinstance(p, (list, tuple)) and len(p) >= 2 and _is_num(p[1]) and _norm_date(p[0])
    )
    tr_dates = [p[0] for p in tr_points]
    ref_date = as_of or _norm_date(cs_val.get("as_of")) or _norm_date(dj.get("as_of"))
    y10 = None
    y10_date = None
    if ref_date and tr_points:
        idx = bisect.bisect_right(tr_dates, ref_date) - 1
        if idx >= 0:
            gap = (date.fromisoformat(ref_date) - date.fromisoformat(tr_dates[idx])).days
            if gap <= 10:
                y10 = tr_points[idx][1]
                y10_date = tr_dates[idx]

    out: list[dict] = []
    for h in held:
        code = h["index_code"]
        scope = f"valuation:{code}"
        warnings: list[dict] = []
        win_end = ref_date
        win_start = _minus_years_iso(win_end, 10) if win_end else None

        # --- PE(TTM)：中证官网优先（快照 peg → 历史最后一点），未覆盖/失败回退蛋卷 pe ---
        it = cs_val_by_code.get(code) or {}
        pe = pe_source = pe_as_of = None
        if _is_pos(it.get("peg")):
            pe = float(it["peg"])
            pe_source = "csindex_official"
            pe_as_of = _norm_date(it.get("tradeDate")) or _norm_date(cs_val.get("as_of"))
        if pe is None:
            pts = _clean_points((cs_hist.get(code) or {}).get("points"))
            if pts:
                pe = pts[-1][1]
                pe_source = "csindex_official"
                pe_as_of = pts[-1][0]
        cur = dj_current.get(code) or {}
        if pe is None and _is_pos(cur.get("pe")):
            pe = float(cur["pe"])
            pe_source = "danjuan"
            pe_as_of = _norm_date(dj.get("as_of")) or _norm_date(cur.get("as_of"))
        # 注意：分位比较用未四舍五入的原始值，展示时才 round（避免临界点被舍入翻转）

        # 分位所用历史序列与 PE 同源：中证日频 / 蛋卷周频
        pe_series: list[tuple[str, float]] = []
        pe_freq = None
        if pe_source == "csindex_official":
            pe_series = _clean_points((cs_hist.get(code) or {}).get("points"))
            pe_freq = "daily"
        elif pe_source == "danjuan":
            pe_series = _clean_points((dj_pe_hist.get(code) or {}).get("points"))
            pe_freq = "weekly"
        pe_pct, pe_win = _percentile_block(pe_series, pe, win_start, win_end, pe_freq)

        # --- PB：蛋卷为主源，中证快照仅作回退 ---
        pb = pb_source = pb_as_of = None
        if _is_pos(cur.get("pb")):
            pb = float(cur["pb"])
            pb_source = "danjuan"
            pb_as_of = _norm_date(dj.get("as_of"))
        elif _is_pos(it.get("pb")):
            pb = float(it["pb"])
            pb_source = "csindex_official"
            pb_as_of = _norm_date(it.get("tradeDate")) or _norm_date(cs_val.get("as_of"))
        pb_series = _clean_points((dj_pb_hist.get(code) or {}).get("points"))
        pb_pct, pb_win = _percentile_block(pb_series, pb, win_start, win_end, "weekly")

        # --- 股息率：蛋卷 yeild（小数→%）为主源，中证 dp（已是 %）回退；历史分位恒为 null ---
        dy = dy_source = dy_as_of = None
        if _is_pos(cur.get("yeild")):
            dy = float(cur["yeild"]) * 100.0
            dy_source = "danjuan"
            dy_as_of = _norm_date(dj.get("as_of"))
        elif _is_pos(it.get("dp")):
            dy = float(it["dp"])
            dy_source = "csindex_official"
            dy_as_of = _norm_date(it.get("tradeDate")) or _norm_date(cs_val.get("as_of"))

        # --- ROE（辅助）：蛋卷 roe（小数→%） ---
        roe = roe_source = None
        if _is_pos(cur.get("roe")):
            roe = float(cur["roe"]) * 100.0
            roe_source = "danjuan"

        pe_pct_src = pe_pct_fb = None
        if pe_pct is not None:
            # 中证源分位依赖中证 PE 历史；蛋卷源分位依赖蛋卷 PE 历史
            pe_pct_src, pe_pct_fb = ("csindex.pe_history", None) if pe_source == "csindex_official" else ("danjuan.pe_history", None)
        pb_pct_src = pb_pct_fb = None
        if pb_pct is not None:
            # PB 历史只来自蛋卷：蛋卷 PB 缺失而用中证 PB 回退时，分位也是蛋卷历史口径
            pb_pct_src = "danjuan.pb_history" if pb_source == "danjuan" else None
            pb_pct_fb = "danjuan.pb_history" if pb_source == "csindex_official" else None
        # --- 盈利收益率 / ERP（100/PE − 10Y 国债；蛋卷 bond_yeild 是模型常数，绝不使用） ---
        # 分位比较用未舍入的原始 ERP，输出字段再四舍五入
        ey_raw = 100.0 / pe if (pe is not None and pe > 0) else None
        erp_raw = (100.0 / pe - y10) if (pe is not None and pe > 0 and y10 is not None) else None
        erp_source = None
        erp_pct = None
        erp_win = None
        if erp_raw is not None:
            erp_source = (
                "computed_csindex_daily_pe_minus_treasury_10y" if pe_source == "csindex_official"
                else "computed_danjuan_weekly_pe_minus_treasury_10y"
            )
            if pe_series:
                erp_series = _erp_series(pe_series, tr_points, tr_dates)
                erp_pct, erp_win = _percentile_block(erp_series, erp_raw, win_start, win_end, pe_freq)

        # 对外字段：统一在此处四舍五入（PE/PB/股息率/ROE 保留 4 位，收益率与 ERP 保留 2 位）
        pe_out = round(pe, 4) if pe is not None else None
        pb_out = round(pb, 4) if pb is not None else None
        dy_out = round(dy, 4) if dy is not None else None
        roe_out = round(roe, 4) if roe is not None else None
        ey_out = round(ey_raw, 2) if ey_raw is not None else None
        erp_out = round(erp_raw, 2) if erp_raw is not None else None

        missing = [k for k, v in (("pe_ttm", pe), ("pb", pb), ("dividend_yield_pct", dy), ("erp_pct", erp_raw)) if v is None]
        if pe is None and pb is None and dy is None:
            status = "unavailable"
            warnings.append(_warn("VALUATION_UNAVAILABLE", "info", scope, "暂无估值：公开数据源未覆盖该指数或缓存缺失。"))
        elif pe is not None and erp_raw is not None and (pb is not None or dy is not None):
            status = "ok"
        else:
            status = "partial"
            warnings.append(_warn("VALUATION_PARTIAL", "info", scope, "估值字段部分缺失：" + "、".join(missing) + "。"))
        if dy is not None:
            warnings.append(_warn("DIVIDEND_PERCENTILE_UNAVAILABLE", "info", scope, "股息率历史分位暂无可靠公开源，仅展示当前股息率。"))

        dates = [d for d in (pe_as_of, pb_as_of, dy_as_of) if d]
        out.append({
            "index": h["index"], "index_code": code, "style": h["style"], "status": status,
            "as_of": max(dates) if dates else None,
            "pe_ttm": pe_out, "pe_source": pe_source, "pe_as_of": pe_as_of,
            "pe_percentile_pct": pe_pct, "pe_percentile_window": pe_win,
            "pb": pb_out, "pb_source": pb_source, "pb_as_of": pb_as_of,
            "pb_percentile_pct": pb_pct, "pb_percentile_window": pb_win,
            "dividend_yield_pct": dy_out, "dividend_yield_source": dy_source, "dividend_yield_as_of": dy_as_of,
            "dividend_yield_percentile_pct": None,
            "roe_pct": roe_out, "roe_source": roe_source,
            "earnings_yield_pct": ey_out,
            "treasury_10y_pct": round(y10, 4) if y10 is not None else None,
            "treasury_as_of": y10_date,
            "erp_pct": erp_out,
            "erp_source": erp_source,
            "erp_percentile_pct": erp_pct, "erp_percentile_window": erp_win,
            "_percentile_sources": {"pe_percentile_pct": pe_pct_src, "pb_percentile_pct": pb_pct_src},
            "_percentile_fallbacks": {"pe_percentile_pct": pe_pct_fb, "pb_percentile_pct": pb_pct_fb},
            # 该指数 ERP 是否实际用了缓存里的 10Y 国债读数（未取到/超期则不算沿用）
            "_erp_from_treasury": erp_raw is not None and y10 is not None,
            "missing": missing, "warnings": warnings,
        })

    summary = {
        "valuation_as_of": _norm_date(cs_val.get("as_of")) or _norm_date(dj.get("as_of")),
        "treasury_10y_pct": round(y10, 4) if y10 is not None else None,
        "treasury_as_of": y10_date,
    }
    # 沿用判定需要读取内部下划线标记（分位来源/回退与国债使用情况），由 build_overview 在判定后统一剥离。
    return out, summary


# ---------------------------------------------------------------------------
# ③ 回撤与风险
# ---------------------------------------------------------------------------

def _compute_risk_metrics(dates: list[date], vals: list[float], scope: str) -> dict:
    """对按日期升序的 (date, value) 序列计算回撤 / MA200 偏离 / 已实现波动率。

    所有窗口以序列最后一日为终点；样本不足的字段返回 null 并附 RISK_HISTORY_SHORT warning。
    """
    n = len(vals)
    out: dict = {
        "drawdown_1y_pct": None, "drawdown_1y_peak_date": None,
        "drawdown_3y_pct": None, "drawdown_3y_peak_date": None, "drawdown_3y_full_window": None,
        "max_drawdown_pct": None, "max_drawdown_peak_date": None,
        "max_drawdown_trough_date": None, "max_drawdown_recovery_date": None,
        "ma200": None, "ma200_deviation_pct": None,
        "vol_20_pct": None, "vol_60_pct": None, "vol_250_pct": None,
        "warnings": [],
    }
    if n == 0:
        return out
    t, last = dates[-1], vals[-1]

    def drawdown_window(days: int):
        """距 N 个自然日窗口内最高收盘的回撤（≤0，%）与最高收盘日（并列取最后一日）。"""
        cutoff = t - timedelta(days=days)
        seg = [(d, v) for d, v in zip(dates, vals) if d >= cutoff]
        if len(seg) < 2:
            return None, None
        mx = max(v for _, v in seg)
        peak_d = max(d for d, v in seg if v == mx)
        return round((last / mx - 1.0) * 100.0, 2), peak_d.isoformat()

    out["drawdown_1y_pct"], out["drawdown_1y_peak_date"] = drawdown_window(365)
    if out["drawdown_1y_pct"] is None:
        out["warnings"].append(_warn("RISK_HISTORY_SHORT", "warn", scope, "日线样本不足 2 个观测，无法计算距 1 年高点回撤。"))
    out["drawdown_3y_pct"], out["drawdown_3y_peak_date"] = drawdown_window(1095)
    full3 = t >= _add_years(dates[0], 3)
    out["drawdown_3y_full_window"] = full3
    if not full3:
        out["warnings"].append(_warn(
            "RISK_HISTORY_SHORT", "warn", scope,
            f"本地日线自 {dates[0].isoformat()} 起，不足 3 年，距 3 年高点回撤使用可得全部样本。",
        ))

    # 全样本最大回撤：水下前高取达到该高点的最后一日；谷底取最深回撤首次出现日；收复=谷底后首个 ≥ 前高的交易日
    if n >= 2:
        peak = vals[0]
        peak_d = dates[0]
        min_dd = 0.0
        trough_d = dates[0]
        trough_peak_val = vals[0]
        trough_peak_d = dates[0]
        for d, v in zip(dates, vals):
            if v >= peak:
                peak = v
                peak_d = d
            dd = v / peak - 1.0
            if dd < min_dd:
                min_dd = dd
                trough_d = d
                trough_peak_val = peak
                trough_peak_d = peak_d
        recovery = None
        if min_dd == 0.0:
            # 区间内没有回撤：峰谷都记为最后一个创新高日
            trough_d = peak_d
            trough_peak_d = peak_d
            trough_peak_val = peak
        else:
            after = False
            for d, v in zip(dates, vals):
                if d == trough_d:
                    after = True
                    continue
                if after and v >= trough_peak_val:
                    recovery = d.isoformat()
                    break
        out["max_drawdown_pct"] = round(min_dd * 100.0, 2)
        out["max_drawdown_peak_date"] = trough_peak_d.isoformat()
        out["max_drawdown_trough_date"] = trough_d.isoformat()
        out["max_drawdown_recovery_date"] = recovery

    if n >= 200:
        ma = sum(vals[-200:]) / 200.0
        out["ma200"] = round(ma, 2)
        out["ma200_deviation_pct"] = round((last / ma - 1.0) * 100.0, 2)
    else:
        out["warnings"].append(_warn("RISK_HISTORY_SHORT", "warn", scope, f"日线仅 {n} 个观测，不足 200 日，MA200 偏离返回 null。"))

    # 已实现波动率：对数收益样本标准差（ddof=1）× √252 × 100%
    rets = [math.log(vals[i] / vals[i - 1]) for i in range(1, n) if vals[i] > 0 and vals[i - 1] > 0]
    for window in (20, 60, 250):
        key = f"vol_{window}_pct"
        if len(rets) >= window:
            seg = rets[-window:]
            mean = sum(seg) / window
            var = sum((x - mean) ** 2 for x in seg) / (window - 1)
            out[key] = round(math.sqrt(var) * math.sqrt(252.0) * 100.0, 2)
        else:
            out["warnings"].append(_warn(
                "RISK_HISTORY_SHORT", "warn", scope,
                f"日收益样本 {len(rets)} 个，不足 {window} 日，{key} 返回 null。",
            ))
    return out


def _build_proxy(held: list[dict], local: dict) -> dict:
    """组合指数代理：恒定权重、每日再平衡的指数价格收益合成（不是用户真实账户收益）。"""
    proxy: dict = {
        "status": "unavailable", "method": "constant_weight_daily_rebalanced_index_proxy",
        "weights_basis": "actual_weight", "weights": [], "excluded_index_codes": [],
        "start_date": None, "as_of": None, "trading_days": 0, "base_level": 1000.0,
        "last_level": None, "return_since_start_pct": None,
        "drawdown_1y_pct": None, "drawdown_1y_peak_date": None,
        "drawdown_3y_pct": None, "drawdown_3y_peak_date": None, "drawdown_3y_full_window": None,
        "max_drawdown_pct": None, "max_drawdown_peak_date": None,
        "max_drawdown_trough_date": None, "max_drawdown_recovery_date": None,
        "ma200_deviation_pct": None, "vol_250_pct": None,
        "assumptions": list(PROXY_ASSUMPTIONS), "series": [], "warnings": [],
    }
    series_map = local.get("index_series") or {}
    included = [h for h in held if series_map.get(h["index_code"])]
    excluded = [h["index_code"] for h in held if not series_map.get(h["index_code"])]
    proxy["excluded_index_codes"] = excluded
    if not included:
        proxy["warnings"].append(_warn(
            "INDEX_DAILY_MISSING" if held else "PROXY_PARTIAL", "warn", "risk:portfolio_proxy",
            "无已解析指数具备本地日线，组合指数代理不可用。" if held else "无可用的已解析指数，组合指数代理不可用。",
        ))
        return proxy

    total_w = sum(h["weight_pct"] for h in included) or 1.0
    # 被剔除的指数不参与代理，对其余权重重新归一化
    weights = [h["weight_pct"] / total_w for h in included]
    proxy["weights"] = [
        {"index_code": h["index_code"], "index": h["index"],
         "weight_pct": round(h["weight_pct"] / total_w * 100.0, 2)}
        for h in included
    ]
    codes = [h["index_code"] for h in included]
    by_code = {
        c: {date.fromisoformat(d): v for d, v in series_map[c]} for c in codes
    }
    # 交易日历：纳入指数日期的并集；t0 = 所有纳入指数都有收盘价的第一天
    calendar = sorted({d for s in by_code.values() for d in s})
    t0 = None
    for d in calendar:
        if all(d in by_code[c] for c in codes):
            t0 = d
            break
    if t0 is None:
        proxy["warnings"].append(_warn("INDEX_DAILY_MISSING", "warn", "risk:portfolio_proxy", "纳入指数没有共同交易日，组合指数代理不可用。"))
        return proxy

    last: dict[str, float] = {}
    prev_used: dict[str, float] = {}
    level = 1000.0
    out_dates: list[date] = []
    out_levels: list[float] = []
    for d in calendar:
        if d < t0:
            continue
        # 中间缺失按前值填充（t0 之前不补）
        for c in codes:
            if d in by_code[c]:
                last[c] = by_code[c][d]
        if any(c not in last for c in codes):
            continue
        if out_dates:
            r = sum(w * (last[c] / prev_used[c] - 1.0) for c, w in zip(codes, weights))
            level = level * (1.0 + r)
        prev_used = dict(last)
        out_dates.append(d)
        out_levels.append(level)

    scope = "risk:portfolio_proxy"
    metrics = _compute_risk_metrics(out_dates, out_levels, scope)
    proxy.update({
        "status": "partial" if excluded else "ok",
        "start_date": out_dates[0].isoformat(), "as_of": out_dates[-1].isoformat(),
        "trading_days": len(out_dates),
        "last_level": round(out_levels[-1], 2),
        "return_since_start_pct": round((out_levels[-1] / 1000.0 - 1.0) * 100.0, 2),
        "drawdown_1y_pct": metrics["drawdown_1y_pct"], "drawdown_1y_peak_date": metrics["drawdown_1y_peak_date"],
        "drawdown_3y_pct": metrics["drawdown_3y_pct"], "drawdown_3y_peak_date": metrics["drawdown_3y_peak_date"],
        "drawdown_3y_full_window": metrics["drawdown_3y_full_window"],
        "max_drawdown_pct": metrics["max_drawdown_pct"], "max_drawdown_peak_date": metrics["max_drawdown_peak_date"],
        "max_drawdown_trough_date": metrics["max_drawdown_trough_date"],
        "max_drawdown_recovery_date": metrics["max_drawdown_recovery_date"],
        "ma200_deviation_pct": metrics["ma200_deviation_pct"], "vol_250_pct": metrics["vol_250_pct"],
        "series": [{"trade_date": d.isoformat(), "level": round(v, 2)} for d, v in zip(out_dates, out_levels)],
        "warnings": metrics["warnings"],
    })
    if excluded:
        proxy["warnings"].append(_warn(
            "PROXY_PARTIAL", "warn", scope,
            "以下指数无本地日线，已从组合指数代理剔除并对其余权重重新归一化：" + "、".join(excluded) + "。",
        ))
    return proxy


def _build_risk(funds: list[dict], local: dict) -> dict:
    """各持有指数的回撤/均线偏离/波动率读数 + 组合指数代理。"""
    held = _held_indices(funds)
    series_map = local.get("index_series") or {}
    indices = []
    for h in held:
        code = h["index_code"]
        scope = f"risk:{code}"
        series = series_map.get(code) or []
        if not series:
            indices.append({
                "index": h["index"], "index_code": code, "status": "unavailable", "as_of": None,
                "close": None, "sample_days": 0,
                "drawdown_1y_pct": None, "drawdown_1y_peak_date": None,
                "drawdown_3y_pct": None, "drawdown_3y_peak_date": None, "drawdown_3y_full_window": None,
                "max_drawdown_pct": None, "max_drawdown_peak_date": None,
                "max_drawdown_trough_date": None, "max_drawdown_recovery_date": None,
                "ma200": None, "ma200_deviation_pct": None,
                "vol_20_pct": None, "vol_60_pct": None, "vol_250_pct": None,
                "warnings": [_warn("INDEX_DAILY_MISSING", "warn", scope, "本地 index_daily 缺少该指数日线，无法计算回撤/风险读数。")],
            })
            continue
        pairs = [(date.fromisoformat(d), v) for d, v in series]
        metrics = _compute_risk_metrics([p[0] for p in pairs], [p[1] for p in pairs], scope)
        entry = {
            "index": h["index"], "index_code": code, "status": "ok",
            "as_of": pairs[-1][0].isoformat(), "close": round(pairs[-1][1], 3), "sample_days": len(pairs),
        }
        entry.update(metrics)
        indices.append(entry)
    return {"indices": indices, "portfolio_proxy": _build_proxy(held, local)}


# ---------------------------------------------------------------------------
# ④ 阶段资金面
# ---------------------------------------------------------------------------

def _span_days(calendar: list[str], prev: str, day: str) -> int:
    """prev < d ≤ day 的交易日个数（以基准指数交易日历为准）。"""
    return bisect.bisect_right(calendar, day) - bisect.bisect_right(calendar, prev)


def _trust_for_pair(shares: dict, basic_codes: list[str], prev: str, day: str) -> dict:
    """份额可信度 70% 规则（对单个快照区间）：同市场未变占比 ≥70% → stale；无样本 → unknown。"""
    counts = {"sh": [0, 0], "sz": [0, 0]}
    for code in basic_codes:
        series = shares.get(code)
        if not series:
            continue
        a = series.get(prev)
        b = series.get(day)
        if a is None or b is None:
            continue
        market = "sh" if code.startswith("5") else "sz"
        counts[market][1] += 1
        if abs(b - a) < 1000:  # 差异 <1000 份视为未变
            counts[market][0] += 1
    flags = {}
    for market in ("sh", "sz"):
        same, total = counts[market]
        if total == 0:
            flags[market] = "unknown"
        elif same / total >= 0.7:
            flags[market] = "stale"
        else:
            flags[market] = "ok"
    return flags


def _excluded_day(day: str, periods: list) -> bool:
    """是否落在 topup_excluded_periods 内（沿用主看板的 {start,end} 区间格式）。"""
    for p in periods or []:
        if isinstance(p, dict) and p.get("start") and p.get("end"):
            if p["start"] <= day <= p["end"]:
                return True
        elif isinstance(p, str) and p == day:
            return True
    return False


def _index_return(series: list[tuple[str, float]], n: int, as_of: str | None) -> float | None:
    """指数 N 个交易日区间收益（%，未四舍五入）：(P_t / P_{t−N} − 1) × 100；样本不足返回 None。"""
    pts = [(d, v) for d, v in series if as_of is None or d <= as_of]
    if len(pts) < n + 1:
        return None
    base = pts[-1 - n][1]
    if base <= 0:
        return None
    return (pts[-1][1] / base - 1.0) * 100.0


# ---------------------------------------------------------------------------
# 资金面共享口径助手（_build_flows 直接口径与 _build_etf_proxy 代理口径共用，保证同一套 span/可信度/累计/连续/trust）
# ---------------------------------------------------------------------------

def _flow_intervals(codes: list[str], shares: dict, closes: dict, basic_codes: list[str], calendar: list[str],
                    snapshot_dates: list[str], threshold: float | None, excluded_periods: list,
                    flags_by_day: dict[str, dict] | None = None, skip_if_empty: bool = False,
                    valid_dates: set[str] | None = None) -> dict:
    """逐快照区间计算单日/跨期净申赎与可信度上下文（直接口径与代理口径共用同一实现）。

    参数：
    - codes：参与合计的标的代码（直接口径=已纳入配置基金代码；代理口径=代理 ETF 并集代码）；
    - shares/closes：本地只读份额与收盘价 {code: {date: value}}；basic_codes：监测池全部标的（70% 份额可信度样本）；
    - snapshot_dates：快照日升序；threshold/excluded_periods：托底日阈值与排除区间；
    - flags_by_day：可传入已算好的逐日可信度字典（代理口径复用直接口径结果）；skip_if_empty：codes 为空时不生成区间条目
      （代理口径无代理 ETF 时整体 unavailable；直接口径保留原有空范围日度条目）。

    返回 {"daily","bridged","ctx","flags_by_day"}：ctx[day] 仅含单日区间（span==1），带 entry/prev/flags/valid/valid_span/flows，
    供累计、连续天数、广度与按指数/按标的明细复用；跨期区间只进 bridged，永不进单日/累计/托底/广度。
    """
    daily: list[dict] = []
    bridged: list[dict] = []
    ctx: dict[str, dict] = {}
    flags_map = flags_by_day if flags_by_day is not None else {}
    total = len(codes)
    # 代理口径无任何标的时不给区间条目；直接口径即使没有已纳入基金也保留原有空范围日度条目（旧契约）
    for i in (range(1, len(snapshot_dates)) if (total > 0 or not skip_if_empty) else []):
        prev, day = snapshot_dates[i - 1], snapshot_dates[i]
        span = _span_days(calendar, prev, day)
        if valid_dates is not None:
            # 代理口径直接复用直接口径的逐日份额可信度结论（同批快照同一规则），不再用代理池重算
            flags = flags_map.get(day) or {"sh": "unknown", "sz": "unknown"}
            # 直接口径无已纳入基金时其可信度结论恒为不可用，不能外溢到仍有代理 ETF 可读的场内参考
            if total > 0 and any(flags.get("sh" if c.startswith("5") else "sz") != "ok" for c in codes):
                flags = _trust_for_pair(shares, basic_codes, prev, day)
        else:
            flags = flags_map.get(day) or _trust_for_pair(shares, basic_codes, prev, day)
            flags_map[day] = flags
        covered = 0
        flows: dict[str, float] = {}
        for code in codes:
            a = shares.get(code, {}).get(prev)
            b = shares.get(code, {}).get(day)
            cl = closes.get(code, {}).get(day)
            if a is not None and b is not None and cl is not None:
                covered += 1
                flows[code] = (b - a) * cl / 1e8
        complete = total > 0 and covered == total
        # 所属市场全部 ok 才可信（stale/unknown 都不产生有效单日估算）
        trusted = total > 0 and all(flags.get("sh" if c.startswith("5") else "sz") == "ok" for c in codes)
        if span == 1:
            valid = complete and trusted
            net = round(sum(flows.values()), 2) if valid else None
            status = "ok" if valid else ("stale" if complete and not trusted else "partial")
            is_topup = bool(
                valid and net is not None and threshold is not None
                and net > threshold and not _excluded_day(day, excluded_periods)
            )
            entry = {
                "trade_date": day, "net_flow_yi": net, "span_days": 1,
                "covered_funds": covered, "total_funds": total,
                "complete": complete, "trusted": bool(trusted), "is_topup": is_topup, "status": status,
            }
            daily.append(entry)
            ctx[day] = {"entry": entry, "prev": prev, "flags": flags, "valid": valid,
                        "valid_span": True, "flows": flows}
        else:
            net = round(sum(flows.values()), 2) if complete else None
            bridged.append({
                "from_date": prev, "trade_date": day, "net_flow_yi": net, "span_days": span,
                "covered_funds": covered, "total_funds": total, "complete": complete,
                "status": "ok" if complete else "partial",
                "note": f"跨 {span} 个交易日的累计差额，不是单日流量，不参与单日/累计/托底判定。",
            })
    return {"daily": daily, "bridged": bridged, "ctx": ctx, "flags_by_day": flags_map}


def _flow_cumulative(ctx: dict[str, dict], calendar: list[str], n: int, as_of: str | None, valid_total: int) -> dict:
    """N 日累计净申赎：窗口内每个交易日都有有效完整单日估算才给数值，否则 null + stale/insufficient_history。"""
    window = calendar[-n:] if len(calendar) >= n else []
    covered_days = sum(1 for d in window if ctx.get(d, {}).get("entry", {}).get("net_flow_yi") is not None)
    if len(window) == n and covered_days == n:
        total = round(sum(ctx[d]["entry"]["net_flow_yi"] for d in window), 2)
        return {
            "status": "ok", "net_flow_yi": total, "window_start": window[0], "window_end": window[-1],
            "required_days": n, "covered_days": n,
        }
    stale_hit = any(ctx.get(d, {}).get("entry", {}).get("status") == "stale" for d in window)
    return {
        "status": "stale" if stale_hit else "insufficient_history", "net_flow_yi": None,
        "window_start": None, "window_end": as_of, "required_days": n,
        "covered_days": covered_days, "observed_total_days": valid_total,
    }


def _flow_streak(ctx: dict[str, dict], calendar: list[str], as_of: str | None) -> dict:
    """连续净申购天数：从最新交易日向前逐日检查，遇 ≤0 / 缺口 / 无效日即停；最新日无有效单日估算则 unavailable。"""
    latest_ok = bool(as_of) and ctx.get(as_of, {}).get("entry", {}).get("net_flow_yi") is not None
    if not latest_ok:
        return {"status": "unavailable", "days": None, "from_date": None, "to_date": None}
    streak_days = 0
    from_date = None
    for d in reversed(calendar):
        if d > as_of:
            continue
        e = ctx.get(d, {}).get("entry")
        if not e or e["net_flow_yi"] is None or e["net_flow_yi"] <= 0:
            break
        streak_days += 1
        from_date = d
    return {"status": "ok", "days": streak_days, "from_date": from_date, "to_date": as_of}


def _latest_trust(flags_by_day: dict[str, dict], snapshot_dates: list[str]) -> tuple[dict, dict]:
    """最新快照区间的市场可信度（70% 份额未变规则）：返回 (trust 对象, latest_flags 市场标记字典)。"""
    if len(snapshot_dates) >= 2:
        latest_flags = flags_by_day.get(snapshot_dates[-1], {"sh": "unknown", "sz": "unknown"})
        trust = {"rule": "same_market_unchanged_ratio_ge_70pct", "markets": latest_flags, "latest_pair": snapshot_dates[-2:]}
    else:
        latest_flags = {"sh": "unknown", "sz": "unknown"}
        trust = {"rule": "same_market_unchanged_ratio_ge_70pct", "markets": latest_flags, "latest_pair": []}
    return trust, latest_flags


def _topup_summary(daily: list[dict], threshold: float | None, excluded_periods: list, note: str) -> dict:
    """托底日摘要：沿用 quant/config.json 阈值，只统计本次 daily 中 is_topup 的单日条目；未配置阈值时样本为 0。"""
    if threshold is None:
        return {"threshold_yi": None, "threshold_source": "quant/config.json:topup_threshold",
                "excluded_periods": excluded_periods, "sample_count": 0, "days": [], "note": note}
    top_days = [{"trade_date": e["trade_date"], "net_flow_yi": e["net_flow_yi"]} for e in daily if e["is_topup"]]
    return {"threshold_yi": float(threshold), "threshold_source": "quant/config.json:topup_threshold",
            "excluded_periods": excluded_periods, "sample_count": len(top_days), "days": top_days, "note": note}


def _with_latest_interval(codes: list[str], shares: dict, snapshot_dates: list[str]) -> int:
    """最近两个快照日都有份额记录的标的只数（直接口径=配置基金；代理口径=代理 ETF）。"""
    if len(snapshot_dates) < 2:
        return 0
    last_two = snapshot_dates[-2:]
    return sum(
        1 for c in codes
        if shares.get(c, {}).get(last_two[0]) is not None and shares.get(c, {}).get(last_two[1]) is not None
    )


def _flow_sum_on(day: str, codes: list[str], ctx: dict[str, dict], flow_on) -> float | None:
    """某单日区间若干标的的估算净申赎合计（未舍入）；任一标的不可得返回 None；codes 为空返回 None。"""
    if not codes:
        return None
    vals = [flow_on(day, c) for c in codes]
    if any(v is None for v in vals):
        return None
    return sum(vals)


def _window_flow_sum(window: list[str], n: int, codes: list[str], ctx: dict[str, dict], flow_on) -> tuple[float | None, str]:
    """若干标的的 N 日累计净申赎：窗口内每天每个标的都必须有效齐全才给数值，否则 null + stale/insufficient_history。"""
    if len(window) != n or not codes:
        return None, "insufficient_history"
    total = 0.0
    ok = True
    stale_hit = False
    for d in window:
        c = ctx.get(d)
        if c is None or not c.get("valid_span"):
            ok = False
            if c and c["entry"]["status"] == "stale":
                stale_hit = True
            continue
        if c["entry"]["status"] == "stale":
            stale_hit = True
        for code in codes:
            v = flow_on(d, code)
            if v is None:
                ok = False
            else:
                total += v
    if ok:
        return round(total, 2), "ok"
    return None, ("stale" if stale_hit else "insufficient_history")


def _breadth_counts(codes: list[str], shares: dict, closes: dict, latest_ctx: dict, as_of: str | None) -> tuple[int, int]:
    """最新有效单日区间内份额增加只数与有效只数（份额/收盘齐全且所属市场可信）；返回 (subs, valid_funds)。"""
    subs = valid = 0
    for c in codes:
        a = shares.get(c, {}).get(latest_ctx["prev"])
        b = shares.get(c, {}).get(as_of)
        cl = closes.get(c, {}).get(as_of)
        market = "sh" if c.startswith("5") else "sz"
        if a is not None and b is not None and cl is not None and latest_ctx["flags"].get(market) == "ok":
            valid += 1
            if b > a:
                subs += 1
    return subs, valid


ETF_PROXY_LABEL = "场内 ETF 指数代理口径"
ETF_PROXY_BASIS = (
    "按你持有基金跟踪的指数（含主动基金手动指定的参考指数），用本地监测池中跟踪该指数的场内 ETF 的真实份额变化×当日收盘估算净申赎；"
    "优先核心池（grp=core），该指数没有核心池标的时用观察池全部；每只 ETF 只计一次。"
)
ETF_PROXY_NOTICE = (
    "场内 ETF 份额代理：仅反映你持有基金所跟踪指数的场内 ETF 份额变化，不代表你持有的场外基金真实申赎，"
    "也不是你的账户收益或交易确认。"
)


def _build_etf_proxy(funds: list[dict], local: dict, threshold: float | None, excluded_periods: list,
                     snapshot_dates: list[str], flags_by_day: dict[str, dict],
                     direct_dates: set[str] | None = None) -> tuple[dict, list[dict]]:
    """阶段资金面 · 场内 ETF 指数代理口径（t8），与直接口径 configured_funds 并列、互不覆盖。

    规则：
    - 取 mapping_mode 非 null 基金映射到的 distinct 指数（tracked_index 与 manual_proxy 均计入；未纳入/未支持不计）；
    - 每个指数从本地 etf_basic 监测池选跟踪它的场内 ETF：优先 grp=core；该指数没有 core 时用其余（watch）全部；
      没有对应 ETF 的指数 status=unavailable，不阻塞其它指数；代理 ETF 跨指数去重，每只只算一次；
    - 用代理 ETF 的真实 etf_share 份额变化×当日 etf_daily.close 估算净申赎（亿元），沿用 70% 份额可信度规则；
      单日 span==1 才进 daily/累计/广度/托底，跨期进 bridged；
    - 合计只对「全部代理 ETF 份额与收盘齐全且所属市场可信」的单日有效样本给数值；覆盖不全/无数据返回 null +
      status partial/unavailable，不把不完整当完整；每个指数的单日/累计同样只在该指数代理 ETF 齐全时给出。
    """
    warnings: list[dict] = []
    shares = local.get("shares") or {}
    closes = local.get("etf_close") or {}
    calendar = local.get("calendar") or []
    as_of = local.get("as_of")
    basic = local.get("etf_basic") or {}
    index_map = local.get("index_map") or {}
    held = _held_indices(funds)

    def index_code_of_basic(info: dict) -> str | None:
        """etf_basic.index_name → 规范指数代码（先走 canonical 注册表/别名，再兼容旧库 meta.index_map 自定义项）。"""
        name = info.get("index_name")
        if not name:
            return None
        res = resolve_index_text(name)
        if res:
            return res[1]
        code = index_map.get(name)
        if isinstance(code, str) and re.fullmatch(r"\d{6}", code):
            return code
        return None

    # ---- 1) 每个跟踪指数选代理 ETF，并记录覆盖明细 ----
    index_rows: list[dict] = []
    union_set: set[str] = set()
    for h in held:
        code = h["index_code"]
        members = [(c, info) for c, info in basic.items() if index_code_of_basic(info) == code]
        core = sorted(c for c, info in members if (info.get("grp") or "") == "core")
        watch = sorted(c for c, info in members if (info.get("grp") or "") != "core")
        if core:
            pool, codes = "core", core
        elif watch:
            pool, codes = "watch_only", watch
        else:
            pool, codes = "none", []
        union_set.update(codes)
        etfs: list[dict] = []
        missing: list[str] = []
        insufficient: list[str] = []
        for c in codes:
            series = shares.get(c) or {}
            rows = len(series)
            if rows == 0:
                missing.append(c)
            elif rows < 2:
                insufficient.append(c)
            etfs.append({
                "code": c, "name": (basic.get(c) or {}).get("name"), "grp": (basic.get(c) or {}).get("grp"),
                "share_rows": rows,
                "share_start": min(series) if rows else None,
                "share_end": max(series) if rows else None,
                "status": "ok" if rows >= 2 else ("insufficient_history" if rows == 1 else "missing"),
            })
        total = len(codes)
        covered = sum(1 for c in codes if len(shares.get(c) or {}) >= 2)
        with_share = sum(1 for c in codes if shares.get(c))
        if total > 0 and covered == total:
            cov_status = "ok"
        elif with_share > 0:
            cov_status = "partial"
        else:
            cov_status = "unavailable"
        index_rows.append({
            "index": h["index"], "index_code": code, "style": h["style"],
            "weight_pct": round(h["weight_pct"], 2),
            "pool": pool, "etf_codes": codes, "etfs": etfs,
            "total": total, "covered": covered, "with_share_series": with_share,
            "missing": missing, "insufficient_history": insufficient, "status": cov_status,
        })
    union_codes = sorted(union_set)
    proxy_total = len(union_codes)
    proxy_missing = [c for c in union_codes if not shares.get(c)]
    proxy_insufficient = [c for c in union_codes if shares.get(c) and len(shares[c]) < 2]
    proxy_with_series = sum(1 for c in union_codes if shares.get(c))
    proxy_with_history = sum(1 for c in union_codes if len(shares.get(c) or {}) >= 2)
    proxy_with_latest = _with_latest_interval(union_codes, shares, snapshot_dates)

    # ---- 2) 逐快照区间计算代理 ETF 合计净申赎（复用 _flow_intervals 同一套 span / 可信度规则）----
    # 没有任何代理 ETF（未支持基金/无跟踪指数/监测池无对应 ETF）时 skip_if_empty=True 不给单日/跨期条目，整体 unavailable
    # 沿用直接口径已求得的份额可信度（同一批快照、同一阈值），避免两边重复判定不一致
    interval = _flow_intervals(
        union_codes, shares, closes, list(basic.keys()), calendar, snapshot_dates,
        threshold, excluded_periods, flags_by_day=flags_by_day, skip_if_empty=True,
        valid_dates=direct_dates,
    )
    daily = interval["daily"]
    bridged = interval["bridged"]
    ctx = interval["ctx"]
    flags_by_day = interval["flags_by_day"]
    valid_days = [e for e in daily if e["net_flow_yi"] is not None]
    valid_total = len(valid_days)

    # ---- 3) 5/20 日累计（共享 _flow_cumulative：窗口内每个交易日都有有效完整单日估算才给数值）----
    cum5 = _flow_cumulative(ctx, calendar, 5, as_of, valid_total)
    cum20 = _flow_cumulative(ctx, calendar, 20, as_of, valid_total)

    # ---- 4) 连续净申购天数（共享 _flow_streak）----
    streak = _flow_streak(ctx, calendar, as_of)

    # ---- 5) 净申购广度：代理 ETF 层面 + 有完整有效代理数据的跟踪指数层面 ----
    latest_ctx = ctx.get(as_of) if as_of else None
    if latest_ctx and latest_ctx["entry"]["net_flow_yi"] is not None:
        subs, valid_funds = _breadth_counts(union_codes, shares, closes, latest_ctx, as_of)
        idx_subs = idx_valid = 0
        for row in index_rows:
            if row["status"] != "ok" or not row["etf_codes"]:
                continue
            vals = [latest_ctx["flows"].get(c) for c in row["etf_codes"]]
            if all(v is not None for v in vals):
                idx_valid += 1
                if sum(vals) > 0:
                    idx_subs += 1
        breadth = {
            "status": "ok", "trade_date": as_of, "basis": "proxy_etfs",
            "net_subscribe_funds": subs, "valid_funds": valid_funds,
            "breadth_pct": round(subs / valid_funds * 100.0, 1) if valid_funds else None,
            "net_subscribe_indices": idx_subs, "valid_indices": idx_valid,
        }
    elif latest_ctx and latest_ctx["entry"]["status"] == "stale":
        breadth = {"status": "stale", "trade_date": as_of, "basis": "proxy_etfs", "net_subscribe_funds": None,
                   "valid_funds": None, "breadth_pct": None, "net_subscribe_indices": None, "valid_indices": None}
    else:
        breadth = {"status": "unavailable", "trade_date": as_of, "basis": "proxy_etfs", "net_subscribe_funds": None,
                   "valid_funds": None, "breadth_pct": None, "net_subscribe_indices": None, "valid_indices": None}

    # ---- 6) 托底日：沿用 quant/config.json 阈值，按代理 ETF 合计估算净申赎判断 ----
    topup_note = (
        "托底日沿用主看板阈值口径的观察标签：代理 ETF 单日份额净申购估算额合计超过阈值，不代表任何机构行为确认，"
        "也不代表你持有的场外基金真实申赎。"
    )
    topup = _topup_summary(daily, threshold, excluded_periods, topup_note)

    # ---- 7) 按指数：每指数代理 ETF 的单日 / 5 日 / 20 日估算与状态 ----
    # 说明：单个指数的数值只取决于「该指数自己的代理 ETF 是否齐全、所属市场是否可信」，不因其它指数缺数据而被阻塞；
    # 合计（daily/累计/托底/广度/连续）仍要求全部跟踪指数的代理 ETF 都完整，否则按不完整处理。
    window5 = calendar[-5:] if len(calendar) >= 5 else []
    window20 = calendar[-20:] if len(calendar) >= 20 else []

    def proxy_code_flow(day: str, code: str) -> float | None:
        """单只代理 ETF 在某个单日区间的估算净申赎（亿元，未舍入）；缺数据或所属市场不可信返回 None。"""
        c = ctx.get(day)
        if not c or not c.get("valid_span"):
            return None
        if c["flags"].get("sh" if code.startswith("5") else "sz") != "ok":
            return None
        return c["flows"].get(code)

    by_index: list[dict] = []
    for row in index_rows:
        codes = row["etf_codes"]
        # 该指数自己的最新有效单日（不依赖其它指数是否完整）
        latest_day = None
        for e in reversed(daily):
            if _flow_sum_on(e["trade_date"], codes, ctx, proxy_code_flow) is not None:
                latest_day = e["trade_date"]
                break
        latest_val = None
        if latest_day is not None and codes:
            v = _flow_sum_on(latest_day, codes, ctx, proxy_code_flow)
            if v is not None:
                latest_val = round(v, 2)
        five, five_status = _window_flow_sum(window5, 5, codes, ctx, proxy_code_flow)
        twenty, twenty_status = _window_flow_sum(window20, 20, codes, ctx, proxy_code_flow)
        if row["status"] != "ok":
            entry_status = row["status"]
        elif latest_val is None:
            entry_status = "stale" if (as_of and ctx.get(as_of, {}).get("entry", {}).get("status") == "stale") else "unavailable"
        else:
            entry_status = "ok"
        by_index.append({
            "index": row["index"], "index_code": row["index_code"], "etf_codes": codes, "pool": row["pool"],
            "status": entry_status, "coverage_status": row["status"],
            "covered": row["covered"], "total": row["total"],
            "missing": row["missing"], "insufficient_history": row["insufficient_history"],
            "latest_trade_date": latest_day if latest_val is not None else None,
            "latest_net_flow_yi": latest_val,
            "net_flow_5d_yi": five, "cumulative_5d_status": five_status,
            "net_flow_20d_yi": twenty, "cumulative_20d_status": twenty_status,
        })

    # ---- 8) 合计状态 / 信任 / 样本 / 覆盖 / warnings ----
    indices_ok = bool(index_rows) and all(r["status"] == "ok" for r in index_rows)
    any_history = any(len(shares.get(c) or {}) >= 2 for c in union_codes)
    if not any_history:
        status = "unavailable"
    elif indices_ok and valid_days:
        status = "ok"
    else:
        status = "partial"

    trust, latest_flags = _latest_trust(flags_by_day, snapshot_dates)

    short_sample = valid_total < 20
    if snapshot_dates:
        notice = (
            f"场内 ETF 指数代理口径：份额快照仅自 {snapshot_dates[0]} 至 {snapshot_dates[-1]}"
            f"（{len(snapshot_dates)} 个快照日、{len(daily)} 个相邻单日区间）"
        )
        if short_sample:
            notice += "；20 日累计样本不足"
        notice += "；净申赎为份额变动×收盘价估算，非官方申赎确认；仅反映所跟踪指数的场内 ETF，不代表你持有的场外基金真实申赎。"
    else:
        notice = "本地 etf_share 暂无份额快照，场内 ETF 指数代理口径不可用；仅反映所跟踪指数的场内 ETF，不代表你持有的场外基金真实申赎。"
    sample = {
        "start": snapshot_dates[0] if snapshot_dates else None,
        "end": snapshot_dates[-1] if snapshot_dates else None,
        "snapshot_dates": len(snapshot_dates), "valid_single_day_days": valid_total,
        "required_for_20d": 20, "short_sample": short_sample, "notice": notice,
    }
    coverage = {
        "tracked_indices": len(index_rows),
        "indices_ok": sum(1 for r in index_rows if r["status"] == "ok"),
        "indices_partial": sum(1 for r in index_rows if r["status"] == "partial"),
        "indices_unavailable": sum(1 for r in index_rows if r["status"] == "unavailable"),
        "proxy_etfs": proxy_total, "with_share_series": proxy_with_series, "with_history": proxy_with_history,
        "with_latest_interval": proxy_with_latest, "missing": proxy_missing, "insufficient_history": proxy_insufficient,
    }

    if index_rows:
        warnings.append(_warn(
            "ETF_PROXY_CALIBER", "info", "flows:etf_proxy",
            "阶段资金面提供「场内 ETF 指数代理口径」：" + ETF_PROXY_NOTICE + " 口径说明：" + ETF_PROXY_BASIS,
        ))
    if status == "partial":
        bad = [r for r in index_rows if r["status"] != "ok"]
        parts: list[str] = []
        for r in bad:
            txt = f"{r['index']}（{r['index_code']}）"
            if not r["etf_codes"]:
                txt += "：本地监测池无跟踪该指数的场内 ETF"
            else:
                txt += f"：代理 ETF 覆盖 {r['covered']}/{r['total']}"
                if r["missing"]:
                    txt += "，无份额数据：" + "、".join(r["missing"])
                if r["insufficient_history"]:
                    txt += "，份额历史不足：" + "、".join(r["insufficient_history"])
            parts.append(txt)
        if parts:
            msg = "场内 ETF 指数代理口径覆盖不全，合计按不完整处理（不进入累计/托底/广度）：" + "；".join(parts)
        else:
            msg = "场内 ETF 指数代理口径暂无有效完整单日样本（份额快照跨期或份额源未日更），累计/托底/广度不判定。"
        warnings.append(_warn("ETF_PROXY_COVERAGE_PARTIAL", "warn", "flows:etf_proxy", msg))
    elif status == "unavailable":
        warnings.append(_warn(
            "ETF_PROXY_UNAVAILABLE", "warn", "flows:etf_proxy",
            "场内 ETF 指数代理口径不可用：所跟踪指数在本地监测池中没有具备份额历史的场内 ETF，或本地暂无份额快照。",
        ))
    if status != "unavailable" and short_sample:
        warnings.append(_warn("ETF_PROXY_SAMPLE_SHORT", "info", "flows:etf_proxy", notice))
    stale_days_p = [e["trade_date"] for e in daily if e["status"] == "stale"]
    stale_markets_p = [m for m, flag in latest_flags.items() if flag == "stale"]
    if stale_days_p or stale_markets_p:
        msg = "场内 ETF 代理口径份额源未日更"
        if stale_days_p:
            msg += "（单日区间：" + "、".join(stale_days_p) + "）"
        if stale_markets_p:
            msg += "；最新区间 stale 市场：" + "、".join(stale_markets_p)
        msg += "；对应区间不产生有效单日净申赎，不当作 0。"
        warnings.append(_warn("ETF_PROXY_STALE", "warn", "flows:etf_proxy", msg))

    etf_proxy = {
        "scope": "tracked_index_etf_proxy",
        "label": ETF_PROXY_LABEL,
        "basis": ETF_PROXY_BASIS,
        "notice": ETF_PROXY_NOTICE,
        "status": status,
        "as_of": as_of,
        "valuation": "close",
        "valuation_label": "按估算日 ETF 收盘价近似净值（未扣费用；折溢价未计）",
        "indices": index_rows,
        "etf_codes": union_codes,
        "etf_count": proxy_total,
        "sample": sample, "trust": trust, "coverage": coverage,
        "daily": daily, "bridged": bridged,
        "cumulative": {"5d": cum5, "20d": cum20},
        "net_subscription_streak": streak, "breadth": breadth, "topup": topup,
        "by_index": by_index, "warnings": warnings,
    }
    return etf_proxy, warnings


def _build_flows(funds: list[dict], local: dict, threshold: float | None, excluded_periods: list) -> tuple[dict, list[dict]]:
    """阶段资金面：配置基金直接口径（configured_funds）+ 场内 ETF 指数代理口径（etf_proxy，t8 新增）。

    直接口径字段与既有降级行为保持不变；etf_proxy 仅作指数层面的场内 ETF 代理参考，不覆盖直接口径。
    """
    warnings: list[dict] = []
    # 直接口径只统计已纳入映射（tracked_index/manual_proxy）的基金；不可信元数据与未知指数不计入
    scope_funds = [f for f in funds if f.get("mapping_mode") in INCLUDED_MAPPING_MODES and f.get("index_code")]
    # 覆盖主分母恒为全部配置基金（去重保序）；scope_funds 只是可进入直接口径的子集 S（REVIEW_FIX2_SPEC §2.2）
    configured_codes: list[str] = []
    for f in funds:
        if f["code"] not in configured_codes:
            configured_codes.append(f["code"])
    scope_codes = {f["code"] for f in scope_funds}
    total_funds = len(configured_codes)
    shares = local.get("shares") or {}
    closes = local.get("etf_close") or {}
    calendar = local.get("calendar") or []
    as_of = local.get("as_of")
    basic_codes = list((local.get("etf_basic") or {}).keys())

    # 快照日：仅统计仍在 etf_basic 中的标的（孤儿数据不计）
    snapshot_dates = sorted({d for code in basic_codes for d in shares.get(code, {})})
    snap_count = len(snapshot_dates)

    # 直接口径逐区间计算：复用 _flow_intervals（与代理口径同一套 span/可信度/托底判定与跨期隔离）
    interval = _flow_intervals(
        [f["code"] for f in scope_funds], shares, closes, basic_codes, calendar, snapshot_dates,
        threshold, excluded_periods, skip_if_empty=False,
    )
    daily = interval["daily"]
    bridged = interval["bridged"]
    daily_ctx = interval["ctx"]
    flags_by_day = interval["flags_by_day"]

    valid_days = [e for e in daily if e["net_flow_yi"] is not None]
    valid_total = len(valid_days)

    # ---- 5 日 / 20 日累计（共享 _flow_cumulative：窗口内每个交易日都有有效完整单日估算才返回数值）----
    cum5 = _flow_cumulative(daily_ctx, calendar, 5, as_of, valid_total)
    cum20 = _flow_cumulative(daily_ctx, calendar, 20, as_of, valid_total)

    # ---- 连续净申购天数（共享 _flow_streak：从最新交易日向前逐日检查，遇 ≤0 / 缺口 / 无效日即停）----
    streak = _flow_streak(daily_ctx, calendar, as_of)

    # ---- 净申购广度：最新有效完整单日中份额增加的配置基金占比 ----
    latest_ctx = daily_ctx.get(as_of) if as_of else None
    if latest_ctx and latest_ctx["entry"]["net_flow_yi"] is not None:
        subs, valid_funds = _breadth_counts([f["code"] for f in scope_funds], shares, closes, latest_ctx, as_of)
        breadth = {
            "status": "ok", "trade_date": as_of, "net_subscribe_funds": subs, "valid_funds": valid_funds,
            "breadth_pct": round(subs / valid_funds * 100.0, 1) if valid_funds else None,
        }
    elif latest_ctx and latest_ctx["entry"]["status"] == "stale":
        breadth = {"status": "stale", "trade_date": as_of, "net_subscribe_funds": None, "valid_funds": None, "breadth_pct": None}
    else:
        breadth = {"status": "unavailable", "trade_date": as_of, "net_subscribe_funds": None, "valid_funds": None, "breadth_pct": None}

    # ---- 托底日：配置基金单日估算净申赎 > 阈值（跨期 bridged 永不参与） ----
    topup_note = "托底日沿用主看板阈值口径的观察标签：配置基金单日份额净申购估算额超过阈值，不代表任何机构行为确认。"
    topup = _topup_summary(daily, threshold, excluded_periods, topup_note)

    # ---- 按指数资金流 ----
    held = _held_indices(funds)
    latest_day = valid_days[-1]["trade_date"] if valid_days else None
    window5 = calendar[-5:] if len(calendar) >= 5 else []

    def fund_flow_on(day: str, code: str) -> float | None:
        """单只基金在某个单日区间的估算净申赎（亿元）；数据不全或市场不可信返回 None。"""
        ctx = daily_ctx.get(day)
        if not ctx or not ctx["valid"]:
            return None
        market = "sh" if code.startswith("5") else "sz"
        if ctx["flags"].get(market) != "ok":
            return None
        a = shares.get(code, {}).get(ctx["prev"])
        b = shares.get(code, {}).get(day)
        c = closes.get(code, {}).get(day)
        if a is None or b is None or c is None:
            return None
        return (b - a) * c / 1e8

    by_index = []
    for h in held:
        code = h["index_code"]
        fs = [f["code"] for f in scope_funds if f["index_code"] == code]
        latest_val = None
        if latest_day is not None:
            raw_latest = _flow_sum_on(latest_day, fs, daily_ctx, fund_flow_on)
            if raw_latest is not None:
                latest_val = round(raw_latest, 2)
        five, five_status = _window_flow_sum(window5, 5, fs, daily_ctx, fund_flow_on)
        by_index.append({
            "index": h["index"], "index_code": code, "fund_codes": fs,
            "status": "ok" if latest_val is not None else "unavailable",
            "latest_trade_date": latest_day if latest_val is not None else None,
            "latest_net_flow_yi": latest_val, "net_flow_5d_yi": five, "cumulative_5d_status": five_status,
        })

    # ---- 风格相对强弱（价格口径，等权组收益 vs 上证综指；不是资金流强弱） ----
    series_map = local.get("index_series") or {}
    bench_series = series_map.get("000001") or []
    bench_rets = {n: _index_return(bench_series, n, as_of) for n in (5, 20, 60)}
    if not bench_series:
        warnings.append(_warn("INDEX_DAILY_MISSING", "info", "flows:style_strength", "本地缺少基准上证综指（000001）日线，风格相对强弱仅返回组收益。"))
    groups = []
    for style in ("大盘", "中小盘", "成长"):
        members = [h for h in held if h["style"] == style]
        idx_out = []
        for h in members:
            s = series_map.get(h["index_code"]) or []
            if not s:
                continue
            raw = {n: _index_return(s, n, as_of) for n in (5, 20, 60)}
            idx_out.append({
                "index_code": h["index_code"], "index": h["index"],
                "return_5d_pct": round(raw[5], 2) if raw[5] is not None else None,
                "return_20d_pct": round(raw[20], 2) if raw[20] is not None else None,
                "return_60d_pct": round(raw[60], 2) if raw[60] is not None else None,
                "_raw": raw,
            })
        grp: dict = {"style": style, "index_codes": [x["index_code"] for x in idx_out]}
        for n in (5, 20, 60):
            # 组收益 = 组内可得指数收益的等权平均；用未舍入的原始收益求均值后再四舍五入
            vals = [x["_raw"][n] for x in idx_out if x["_raw"][n] is not None]
            r_raw = sum(vals) / len(vals) if vals else None
            b_raw = bench_rets[n]
            grp[f"return_{n}d_pct"] = round(r_raw, 2) if r_raw is not None else None
            if r_raw is not None and b_raw is not None:
                rel = round(r_raw - b_raw, 2)
                grp[f"relative_{n}d_pp"] = 0.0 if rel == 0 else rel  # 避免出现 -0.0
            else:
                grp[f"relative_{n}d_pp"] = None
        for x in idx_out:
            x.pop("_raw", None)
        grp["indices"] = idx_out
        grp["status"] = "empty" if not idx_out else ("ok" if any(grp[f"return_{n}d_pct"] is not None for n in (5, 20, 60)) else "partial")
        groups.append(grp)
    # 排名：按各窗口相对强弱降序，1 为最强；相对值缺失不参与排名
    for n in (5, 20, 60):
        key = f"relative_{n}d_pp"
        order = sorted([g for g in groups if g[key] is not None], key=lambda g: -g[key])
        for g in groups:
            g[f"rank_{n}d"] = None
        for rank, g in enumerate(order, 1):
            g[f"rank_{n}d"] = rank
    style_strength = {
        "benchmark": {
            "index_code": "000001", "index_name": "上证综指",
            "return_5d_pct": round(bench_rets[5], 2) if bench_rets[5] is not None else None,
            "return_20d_pct": round(bench_rets[20], 2) if bench_rets[20] is not None else None,
            "return_60d_pct": round(bench_rets[60], 2) if bench_rets[60] is not None else None,
        },
        "windows": [5, 20, 60], "groups": groups,
    }

    # ---- 样本说明与提示 ----
    short_sample = valid_total < 20
    if snapshot_dates:
        # snapshot_dates 是日历快照数；valid_total 才是有效完整单日数，两者不可混用标签
        notice = (
            f"份额快照样本仅自 {snapshot_dates[0]} 至 {snapshot_dates[-1]}"
            f"（{snap_count} 个日历快照日、{len(daily)} 个相邻单日区间、{valid_total} 个有效完整单日）"
        )
        if short_sample:
            notice += "；20 日累计样本不足"
        notice += "；净申赎为份额变动×收盘价估算，非官方申赎确认。"
    else:
        notice = "本地 etf_share 暂无份额快照，阶段资金面不可用；净申赎为份额变动×收盘价估算，非官方申赎确认。"
    sample = {
        "start": snapshot_dates[0] if snapshot_dates else None,
        "end": snapshot_dates[-1] if snapshot_dates else None,
        "snapshot_dates": snap_count, "valid_single_day_days": valid_total,
        "adjacent_single_day_intervals": len(daily),
        "required_for_20d": 20, "short_sample": short_sample, "notice": notice,
    }

    missing_share = [f["code"] for f in scope_funds if not shares.get(f["code"])]
    # REVIEW_FIX2_SPEC §2.2：covered/with_share_series/with_latest_interval 均按全部配置基金 D 的
    # 本地份额序列存在性 A 计数；不能只统计直接口径范围 S，也不能用“最近两日交集”冒充序列存在性。
    with_share = sum(1 for f in funds if shares.get(f["code"]))
    with_latest = with_share
    # D∖S：未进入直接口径的配置基金逐只给原因（只引用该基金实际 warning，不推断）
    out_of_scope: list[dict] = []
    for f in funds:
        if f["code"] in scope_codes:
            continue
        if f["code"] in [x["code"] for x in out_of_scope]:
            continue
        codes = [w["code"] for w in f["warnings"] if w["code"] in ("METADATA_MISSING", "INDEX_UNSUPPORTED", "INDEX_UNRESOLVED", "FUND_TYPE_UNSUPPORTED")]
        out_of_scope.append({"code": f["code"], "reason": codes[0] if codes else "not_in_direct_scope"})
    covered = with_share
    uncovered = total_funds - covered
    if not scope_funds:
        coverage_message = "无适用基金；先补齐可信指数映射，不能用代理数据补数。"
    else:
        coverage_message = f"配置基金已覆盖 {covered}/{total_funds} 只"
        if uncovered > 0:
            detail = []
            if missing_share:
                detail.append(f"{len(missing_share)} 只为可纳入指数映射但缺份额")
            out_missing = [x for x in out_of_scope if not shares.get(x["code"])]
            if out_missing:
                detail.append(f"{len(out_missing)} 只不在直接资金口径")
            if detail:
                coverage_message += f"；未覆盖 {uncovered} 只中，" + "，".join(detail)
        coverage_message += f"；直接资金口径适用基金为 {len(scope_funds)}/{total_funds} 只"
    coverage = {
        "configured": total_funds, "total": total_funds, "covered": covered, "eligible": len(scope_funds),
        "with_share_series": with_share, "with_latest_interval": with_latest,
        "missing": missing_share, "not_in_direct_scope": out_of_scope, "message": coverage_message,
    }

    trust, latest_flags = _latest_trust(flags_by_day, snapshot_dates)

    # ---- 顶部 warnings ----
    if short_sample:
        warnings.append(_warn("SHARE_SAMPLE_SHORT", "warn", "flows", notice))
    if bridged:
        warnings.append(_warn(
            "SHARE_GAP_BRIDGED", "info", "flows",
            f"存在 {len(bridged)} 个跨期快照区间（" + "、".join(f"{b['from_date']}→{b['trade_date']}" for b in bridged) + "），仅作区间累计差额展示，不参与单日/累计/托底判定。",
        ))
    incomplete_days = [e["trade_date"] for e in daily if e["status"] == "partial"]
    if scope_funds and (missing_share or incomplete_days):
        # 仅可纳入直接口径的基金未覆盖才叫份额覆盖不全；纯 scope 排除另用 info 提示
        msg = f"配置基金份额覆盖不全：已覆盖 {covered}/{total_funds} 只"
        if missing_share:
            msg += "；无份额数据：" + "、".join(missing_share)
        if incomplete_days:
            msg += f"；{len(incomplete_days)} 个单日区间覆盖不完整"
        msg += "；不完整合计不进入累计、托底判定与广度。"
        warnings.append(_warn("SHARE_COVERAGE_PARTIAL", "warn", "flows", msg))
    if out_of_scope:
        warnings.append(_warn(
            "FUNDS_NOT_IN_DIRECT_SCOPE", "info", "flows",
            "不在直接资金口径的配置基金：" + "、".join(f"{x['code']}（{x['reason']}）" for x in out_of_scope)
            + "；不计入份额覆盖缺口，也不以代理数据补数。",
        ))
    stale_days = [e["trade_date"] for e in daily if e["status"] == "stale"]
    stale_markets = [m for m, flag in latest_flags.items() if flag == "stale"]
    if stale_days or stale_markets:
        msg = "份额源未日更"
        if stale_days:
            msg += "（单日区间：" + "、".join(stale_days) + "）"
        if stale_markets:
            msg += "；最新区间 stale 市场：" + "、".join(stale_markets)
        msg += "；对应区间不产生有效单日净申赎，不当作 0。"
        warnings.append(_warn("SHARE_STALE", "warn", "flows", msg))
    if cum20["status"] == "insufficient_history":
        warnings.append(_warn(
            "HISTORY_INSUFFICIENT", "info", "flows",
            f"20 日累计净申赎样本不足：窗口内有效单日估算 {cum20['covered_days']}/20 个，不输出数值。",
        ))
    if threshold is None:
        warnings.append(_warn("TOPUP_THRESHOLD_MISSING", "info", "flows", "quant/config.json 缺少有效的 topup_threshold，托底日不判定。"))

    # 场内 ETF 指数代理口径（t8）：与直接口径并列追加，不覆盖上面的 configured_funds 字段
    etf_proxy, proxy_warnings = _build_etf_proxy(
        funds, local, threshold, excluded_periods, snapshot_dates, flags_by_day,
        direct_dates={e["trade_date"] for e in daily if e["status"] == "valid"},
    )
    warnings.extend(proxy_warnings)

    flows = {
        "scope": "configured_funds", "valuation": "close",
        "valuation_label": "按估算日 ETF 收盘价近似净值（未扣费用；折溢价未计）",
        "as_of": as_of,
        "sample": sample, "trust": trust, "coverage": coverage,
        "daily": daily, "bridged": bridged,
        "cumulative": {"5d": cum5, "20d": cum20},
        "net_subscription_streak": streak, "breadth": breadth, "topup": topup,
        "by_index": by_index, "style_strength": style_strength,
        # 场内 ETF 指数代理口径：场外基金配置下阶段资金面的可用参考（显著标注为代理，不代表场外基金真实申赎）
        "etf_proxy": etf_proxy,
    }
    # 主次判定只读派生（REVIEW_FIX2_SPEC §4）：不改两套独立口径数值，前端只消费本块决定展示顺序
    flows["presentation"] = _build_flow_presentation(funds, flows, etf_proxy)
    return flows, warnings


def _flow_has_readable_single_day(section: dict | None) -> bool:
    """是否有可读单日读数（net_flow_yi 为有限数且该日有效：span_days=1、complete=true、trusted=true）。"""
    if not isinstance(section, dict):
        return False
    daily = section.get("daily")
    if not isinstance(daily, list):
        return False
    for d in daily:
        if (isinstance(d, dict) and _is_num(d.get("net_flow_yi")) and d.get("complete") is True
                and d.get("trusted") is True and d.get("span_days") == 1
                and d.get("status") in ("ok", "valid")):
            return True
    return False


def _fund_market_role(f: dict) -> str:
    """从可信配置基金类型/名称/对象身份判定市场角色（offsite/onsite/unknown）；不得用指数或份额/权重猜。"""
    # 可信基金类型（来自 F10）与基金名称（F10/本地解析展示名）才用于判定；未纳入聚合的基金也保留可信类型但需看可信度
    if not f.get("metadata_valid", True):
        return "unknown"
    fund_type = str(f.get("type") or "")
    name = str(f.get("name") or "")
    is_active = "指数型-股票" not in fund_type
    # 场外（联接/普通场外指数/LOF/主动基金等没有场内 ETF 份额形态的）：以可信类型 + 名称/基金身份证据
    if is_active:
        return "offsite" if fund_type and fund_type != "unknown" else "unknown"
    if any(k in name for k in ("联接", "LOF", "增强")):
        return "offsite"
    if "ETF" in name and "联接" not in name:
        return "onsite"
    # 指数型-股票但名称不含 ETF 联接/LOF/增强，也没有明确 ETF 字样：无法确认是否场内 → unknown（不硬称场外）
    return "unknown"


def _build_flow_presentation(funds: list[dict], flows: dict, etf_proxy: dict) -> dict:
    """阶段资金面主次只读派生（REVIEW_FIX2_SPEC §4）：根据可信配置角色与实际可读性决定位置，不改原始口径。"""
    roles = [_fund_market_role(f) for f in funds]
    has_offsite = any(r == "offsite" for r in roles)
    has_onsite = any(r == "onsite" for r in roles)
    # 混合持仓（同时有可信场内与场外证据）必须归 basis="mixed"（REVIEW_FIX2_SPEC §4.1 冻结枚举），
    # 不能再按「offsite 优先」误归 offsite；仅场外→offsite、仅场内→onsite、均无确认证据→unknown。
    is_mixed = bool(has_offsite and has_onsite)
    basis = "mixed" if is_mixed else ("offsite" if has_offsite else ("onsite" if has_onsite else "unknown"))
    proxy_readable = _flow_has_readable_single_day(etf_proxy)
    direct_readable = _flow_has_readable_single_day(flows)
    reason_codes: list[str] = []
    reason = ""
    if basis == "mixed":
        # 场内/场外分别登记：代理供场外主要参考，直接供场内读数，两者独立不可相加。
        # proxy_role/direct_role 是配置用途的角色声明（仅场内或仅场外时对应角色由各自分支决定），
        # 可读性用 summary_key/reason_codes/reason/message 明确，不篡改金额/状态旧字段。
        primary, proxy_role, direct_role = "mixed", "mixed_reference", "independent"
        reason_codes.extend(["config_role_mixed", "config_role_offsite", "config_role_onsite"])
        if proxy_readable:
            summary_key = "mixed_proxy_reference"
            text = "场内/场外分别：代理供场外主要参考、直接供场内读数，仍为独立、不可相加。"
            if not direct_readable:
                reason_codes.append("direct_not_readable")
        elif direct_readable:
            # 混合且代理不可读、直接可读：仍不得把直接升格为整体主读数；解释缺失原因，直接口径保持独立可见
            summary_key = "no_flow_data"
            reason_codes.append("proxy_not_readable")
            reason = "暂无可展示的场内代理数据"
            text = "场内/场外分别：同源场内 ETF 代理暂无可用数据（%s），不能显示代理金额；配置基金直接口径（场内 ETF 读数）独立完整列示，不把其视为场外代理整体。"
            text = text % reason
        else:
            # 混合且两者都无有效单日读数：仅说明缺失原因，不填 0，不假定完整
            summary_key = "no_flow_data"
            reason_codes.extend(["proxy_not_readable", "direct_not_readable"])
            reason = "暂无可展示的场内代理数据"
            text = "场内/场外分别：同源场内 ETF 代理与配置基金直接口径均暂无可用单日读数；原因见各口径，不填 0，也不假定完整。"
    elif basis == "offsite":
        # 纯场外配置：场内 ETF 代理为主要可读参考块；即使直接有一笔完整单日也不改变主次（REVIEW_FIX2_SPEC §4.1 F1）
        if proxy_readable:
            primary, proxy_role, direct_role = "etf_proxy", "primary", "supplementary"
            summary_key = "offsite_proxy_primary"
            text = "场外配置资金面：场内 ETF 指数代理为主要可读参考（非真实申赎）；配置基金直接口径独立列示，不代表场外基金真实申赎或整体。"
            reason_codes.append("config_role_offsite")
        else:
            primary, proxy_role, direct_role = "etf_proxy", "primary", "supplementary"
            summary_key = "no_flow_data"
            reason = "暂无可展示的场内代理数据"
            reason_codes.extend(["config_role_offsite", "proxy_not_readable"])
            text = "场外配置资金面：场内 ETF 指数代理暂无可用数据，暂无可展示的场内代理数据；配置基金直接口径仍独立列示。"
    elif basis == "onsite":
        reason_codes.append("config_role_onsite")
        if direct_readable:
            primary, proxy_role, direct_role = "direct", "supplementary", "primary"
            summary_key = "onsite_direct_primary"
            text = "直接口径为主；场内 ETF 代理为独立对照，两套口径不可相加。"
        elif proxy_readable:
            # 纯场内配置但直接无有效读数：不得把代理改判为『主要』，按无证据处理（§4.1）
            reason_codes.append("direct_not_readable")
            primary, proxy_role, direct_role = "etf_proxy", "supplementary", "unavailable"
            summary_key = "proxy_only_unknown"
            text = "直接口径暂无有效读数；未确认配置类型或仅作代理参考，场内代理仅作参考，不建立主要新结论。"
        else:
            reason_codes.extend(["direct_not_readable", "proxy_not_readable"])
            primary, proxy_role, direct_role = "none", "unavailable", "unavailable"
            summary_key = "no_flow_data"
            text = "暂无可用资金面读数，原因见各口径；不填 0，也不假定完整。"
    elif basis == "unknown":
        if proxy_readable and not direct_readable:
            primary, proxy_role, direct_role = "etf_proxy", "supplementary", "unavailable"
            summary_key = "proxy_only_unknown"
            reason_codes.extend(["unknown_config_role", "direct_not_readable"])
            text = "未确认配置类型，场内代理仅作参考。"
        elif direct_readable and proxy_readable:
            primary, proxy_role, direct_role = "direct", "supplementary", "primary"
            summary_key = "onsite_direct_primary"
            reason_codes.append("unknown_config_role")
            text = "未确认配置类型；直接口径可读列示为主，场内代理仅作参考。"
        elif direct_readable:
            primary, proxy_role, direct_role = "direct", "unavailable", "primary"
            summary_key = "onsite_direct_primary"
            reason_codes.extend(["unknown_config_role", "proxy_not_readable"])
            text = "未确认配置类型；直接口径可读，场内代理暂无数据。"
        else:
            primary, proxy_role, direct_role = "none", "unavailable", "unavailable"
            summary_key = "no_flow_data"
            reason_codes.extend(["unknown_config_role", "proxy_not_readable", "direct_not_readable"])
            text = "未确认配置类型，场内代理与直接口径均暂无可用读数；原因见各口径，不填 0。"
    else:
        primary, proxy_role, direct_role = "none", "unavailable", "unavailable"
        summary_key = "no_flow_data"
        text = "暂无可用资金面读数，原因见各口径；不填 0，也不假定完整。"
    templates = {
        "offsite_proxy_primary": "场外配置资金面：场内 ETF 指数代理为主要可读参考（非真实申赎）。",
        "mixed_proxy_reference": "场内/场外分别：代理供场外主要参考、直接供场内读数，仍为独立、不可相加。",
        "onsite_direct_primary": "直接口径为主；场内 ETF 代理为独立对照。",
        "proxy_only_unknown": "未确认配置类型，场内代理仅作参考。",
        "no_flow_data": "暂无可用资金面读数，原因见各口径；不填 0，也不假定完整。",
    }
    return {
        "primary": primary, "proxy_role": proxy_role, "direct_role": direct_role, "basis": basis,
        "summary_key": summary_key, "reason_codes": reason_codes, "reason": reason,
        "message": text, "templates": templates,
    }


# ---------------------------------------------------------------------------
# ⑤ 纪律 / 再平衡提醒（只陈述事实与用户自设规则状态）
# ---------------------------------------------------------------------------

def _signed(value: float) -> str:
    """偏离 pp 的展示：0 显示 0.00，正数带 +，负数带 -。"""
    if value > 0:
        return f"+{value:.2f}"
    return f"{value:.2f}"


def _build_discipline(funds: list[dict], exposure: dict, risk: dict, policy: dict) -> list[dict]:
    """按配置 policy 输出偏离与回撤复核条目；未配置的规则返回 not_configured，不做默认判定。"""
    items: list[dict] = []
    targets = {t["index_code"]: t for t in policy.get("targets") or []}
    thr = policy.get("deviation_pp")
    dd_thr = policy.get("drawdown_review_pct")

    # 1) 再平衡偏离：每个已解析且被持有的指数一条
    for e in exposure.get("by_index") or []:
        code = e["index_code"]
        actual = e["weight_pct"]
        t = targets.get(code)
        target = t["target_weight_pct"] if t else None
        dev = round(actual - target, 2) if target is not None else None
        if not targets or thr is None:
            status = "not_configured"
            rule = "未配置目标权重" if not targets else "未配置偏离容忍度"
            target_txt = f"自设目标 {target:.1f}%" if target is not None else "未设置自设目标"
            dev_txt = f"偏离 {_signed(dev)}pp" if dev is not None else "偏离未评估"
            message = (
                f"指数暴露「{e['index']}」实际 {actual:.1f}%，{target_txt}，{dev_txt}；"
                f"用户规则：{rule}。当前状态：未配置（用户自设规则）。"
            )
        elif target is None:
            status = "not_evaluated"
            message = (
                f"指数暴露「{e['index']}」实际 {actual:.1f}%，未设置该指数的自设目标权重；"
                f"用户规则：偏离绝对值达到 {thr:.1f}pp 时复核。当前状态：未评估（用户自设规则）。"
            )
        else:
            triggered = abs(dev) >= thr - 1e-9
            status = "triggered" if triggered else "ok"
            message = (
                f"指数暴露「{e['index']}」实际 {actual:.1f}%，自设目标 {target:.1f}%，偏离 {_signed(dev)}pp；"
                f"用户规则：偏离绝对值达到 {thr:.1f}pp 时复核。当前状态：{'触发' if triggered else '未触发'}（用户自设规则）。"
            )
        items.append({
            "kind": "deviation", "scope": "index", "index": e["index"], "index_code": code,
            "status": status, "actual_pct": actual, "target_pct": target, "deviation_pp": dev,
            "threshold_pp": thr, "message": message,
        })

    # 2) 回撤复核：以跟踪指数（或组合指数代理）距 1 年高点回撤为代理，不是个人账户持有收益回撤
    risk_by_code = {r["index_code"]: r for r in (risk.get("indices") or [])}

    def review_message(subject: str, dd: float, threshold: float | None, prefix: str = "") -> tuple[str, str]:
        """生成回撤复核文案与状态；subject 为「510300 跟踪的沪深300」或「组合指数代理」。"""
        amp = -dd
        # 基金条目为「510300 跟踪的沪深300 距…」，组合代理为「组合指数代理距…」（无前缀时不加空格）
        joiner = " " if prefix else ""
        if threshold is None:
            return "not_configured", (
                f"{prefix}{subject}{joiner}距 1 年高点回撤 {amp:.2f}%；用户规则：未配置回撤复核阈值。"
                "当前状态：未配置（用户自设规则）。"
            )
        triggered = amp >= threshold - 1e-9
        return ("triggered" if triggered else "ok"), (
            f"{prefix}{subject}{joiner}距 1 年高点回撤 {amp:.2f}%，{'达到' if triggered else '未达到'}用户自设复核阈值 {threshold:.1f}%。"
            f"当前状态：{'触发' if triggered else '未触发'}（用户自设规则，仅陈述事实，不构成投资建议）。"
        )

    for f in funds:
        if f.get("mapping_mode") not in INCLUDED_MAPPING_MODES or not f.get("index_code"):
            continue
        r = risk_by_code.get(f["index_code"])
        dd = r.get("drawdown_1y_pct") if r else None
        if dd is None:
            continue
        # 文案对象：「510300 跟踪的沪深300」或「组合指数代理」
        subject = f"跟踪的{f['index']}"
        status, message = review_message(subject, dd, dd_thr, prefix=f"{f['code']} ")
        items.append({
            "kind": "drawdown_review", "scope": "holding", "fund_code": f["code"],
            "index": f["index"], "index_code": f["index_code"], "status": status,
            "metric": "drawdown_from_1y_high", "drawdown_pct": dd, "threshold_pct": dd_thr,
            "message": message,
        })

    proxy = risk.get("portfolio_proxy") or {}
    dd = proxy.get("drawdown_1y_pct") if proxy.get("status") in ("ok", "partial") else None
    if dd is not None:
        status, message = review_message("组合指数代理", dd, dd_thr)
    else:
        status = "not_evaluated"
        message = "组合指数代理暂无可用回撤读数；用户规则：未配置或无法评估回撤复核。当前状态：未评估（用户自设规则）。"
    items.append({
        "kind": "drawdown_review", "scope": "portfolio_proxy", "index": None, "index_code": None,
        "status": status, "metric": "drawdown_from_1y_high", "drawdown_pct": dd,
        "threshold_pct": dd_thr, "message": message,
    })
    return items


# ---------------------------------------------------------------------------
# ⑥ 判断支持（judgment）：估值档位、集中度结论、增减仓复核（REVIEW_FIX_SPEC §1）
# ---------------------------------------------------------------------------

def _judgment_threshold(policy: dict, field: str) -> dict:
    """单个判断阈值的生效值与来源：policy 显式提供 → {值, "policy"}；缺省/null → {默认值, "default"}。"""
    value = policy.get(field)
    if value is not None:
        return {"value": float(value), "source": "policy"}
    return {"value": float(JUDGMENT_THRESHOLD_DEFAULTS[field]), "source": "default"}


def _threshold_source_text(field: str, source: str) -> str:
    """文案中阈值来源的展示：默认 或 policy.<字段名>（与机器可读 thresholds 的 source 对应）。"""
    return "默认" if source == "default" else f"policy.{field}"


def _valuation_indicator(key: str, v: dict, low: float, high: float) -> dict:
    """单指标（pe/pb）估值档位：当前值或历史分位缺失一律 insufficient，绝不按 0/50 代入。"""
    cur = v.get("pe_ttm") if key == "pe" else v.get("pb")
    pct = v.get("pe_percentile_pct") if key == "pe" else v.get("pb_percentile_pct")
    source = v.get("pe_source") if key == "pe" else v.get("pb_source")
    as_of = v.get("pe_as_of") if key == "pe" else v.get("pb_as_of")
    window = v.get("pe_percentile_window") if key == "pe" else v.get("pb_percentile_window")
    if cur is None:
        tier, reason, available = "insufficient", "value_missing", False
    elif pct is None:
        tier, reason, available = "insufficient", "percentile_missing", False
    elif pct <= low:
        tier, reason, available = "low", None, True
    elif pct >= high:
        tier, reason, available = "high", None, True
    else:
        tier, reason, available = "neutral", None, True
    return {
        "available": available, "percentile_pct": pct, "tier": tier, "tier_label": TIER_LABELS[tier],
        "reason": reason, "current": cur, "source": source, "as_of": as_of, "window": window,
    }


def _valuation_message(index: str, tier_label: str, pe: dict, pb: dict, score: int | None,
                       low_t: dict, high_t: dict) -> str:
    """生成综合估值档位文案：含指数名、综合档位、各指标分位/档位或数据不足+原因、阈值来源、固定免责短语。"""
    pieces: list[str] = []
    for key, ind in (("pe", pe), ("pb", pb)):
        name = key.upper()
        if ind["available"]:
            pieces.append(f"{name} 分位 {ind['percentile_pct']:.1f}%（{ind['tier_label']}）")
        else:
            reason_txt = "当前值缺失" if ind["reason"] == "value_missing" else "历史分位缺失"
            pieces.append(f"{name} 数据不足（{reason_txt}）")
    msg = f"「{index}」综合估值档位：{tier_label}。{'、'.join(pieces)}"
    if score is not None:
        score_txt = f"+{score}" if score > 0 else str(score)
        msg += f"；按可得指标打分求和为 {score_txt}"
    else:
        msg += "；可得指标不足，不计算综合得分"
    if pe["available"] and pb["available"] and {pe["tier"], pb["tier"]} == {"low", "high"}:
        msg += "；PE 与 PB 档位方向分歧，综合档位取中性"
    low_src = _threshold_source_text("valuation_low_pct", low_t["source"])
    high_src = _threshold_source_text("valuation_high_pct", high_t["source"])
    msg += (
        f"。阈值：偏低 ≤{low_t['value']:.1f}%（{low_src}）、偏高 ≥{high_t['value']:.1f}%（{high_src}）。"
        "分位为近 10 年可得历史的公开数据归纳，不构成投资建议。"
    )
    return msg


def _build_judgment_valuation(valuation: list[dict], policy: dict) -> list[dict]:
    """逐已纳入持有指数生成综合估值档位（顺序同 exposure.by_index），只读现有 valuation[] 分位字段。"""
    low_t = _judgment_threshold(policy, "valuation_low_pct")
    high_t = _judgment_threshold(policy, "valuation_high_pct")
    low, high = low_t["value"], high_t["value"]
    out: list[dict] = []
    for v in valuation:
        pe = _valuation_indicator("pe", v, low, high)
        pb = _valuation_indicator("pb", v, low, high)
        basis: list[str] = []
        score = 0
        for key, ind in (("pe", pe), ("pb", pb)):
            if ind["available"]:
                basis.append(key)
                score += {"low": -1, "neutral": 0, "high": 1}[ind["tier"]]
        missing = [k for k in ("pe", "pb") if k not in basis]
        if not basis:
            tier, score = "insufficient", None
        elif score <= -1:
            tier = "low"
        elif score == 0:
            tier = "neutral"
        else:
            tier = "high"
        tier_label = TIER_LABELS[tier]
        as_of_candidates = [
            ind["as_of"] for ind in (pe, pb)
            if ind["available"] and isinstance(ind.get("as_of"), str) and ind["as_of"]
        ]
        as_of = max(as_of_candidates) if as_of_candidates else None
        out.append({
            "index": v["index"], "index_code": v["index_code"],
            "tier": tier, "tier_label": tier_label, "score": score, "method": "pe_pb_score_sum",
            "basis": basis, "missing": missing,
            "pe": pe, "pb": pb,
            "thresholds": {
                "low_pct": {"value": low_t["value"], "source": low_t["source"]},
                "high_pct": {"value": high_t["value"], "source": high_t["source"]},
            },
            "as_of": as_of,
            "message": _valuation_message(v["index"], tier_label, pe, pb, score, low_t, high_t),
        })
    return out


def _build_judgment_concentration(exposure: dict, policy: dict) -> dict:
    """集中度结论：在已解析指数暴露上按单指数重复暴露/Top1/Top3 阈值判定（不使用合计重复暴露代替单指数）。"""
    dup_t = _judgment_threshold(policy, "duplicate_exposure_review_pct")
    top1_t = _judgment_threshold(policy, "top1_review_pct")
    top3_t = _judgment_threshold(policy, "top3_review_pct")
    thresholds = {
        "duplicate_exposure_review_pct": dup_t, "top1_review_pct": top1_t, "top3_review_pct": top3_t,
    }
    conc = exposure.get("concentration") or {}
    if conc.get("status") == "unavailable":
        # 无可解析暴露：未评估，不触发任何阈值，也不追加部分覆盖 warning（partial_coverage=false）
        return {
            "status": "unevaluated", "status_label": CONCENTRATION_LABELS["unevaluated"],
            "reason": "no_resolved_exposure",
            "method": "resolved_index_concentration_thresholds", "disclaimer": JUDGMENT_DISCLAIMER,
            "metrics": {
                "duplicate_exposure_pct": None, "max_duplicate_index_pct": None,
                "top1_index_pct": None, "top3_index_pct": None, "top3_indices": [],
                "index_hhi": None, "effective_n": None, "coverage_pct": 0.0,
            },
            "partial_coverage": False, "thresholds": thresholds, "triggers": [],
            "message": "集中度结论：未评估。暂无可解析的指数暴露（已解析权重 0.0%）。",
        }
    by_index = exposure.get("by_index") or []
    dup_entries = [e for e in by_index if (e.get("fund_count") or 0) >= 2]
    max_dup = max((e["weight_pct"] for e in dup_entries), default=None)
    coverage_pct = conc.get("coverage_pct")
    metrics = {
        "duplicate_exposure_pct": exposure.get("duplicate_exposure_pct"),
        "max_duplicate_index_pct": max_dup,
        "top1_index_pct": conc.get("top1_index_pct"),
        "top3_index_pct": conc.get("top3_index_pct"),
        "top3_indices": list(conc.get("top3_indices") or []),
        "index_hhi": conc.get("index_hhi"),
        "effective_n": conc.get("effective_n"),
        "coverage_pct": coverage_pct,
    }
    triggers: list[dict] = []
    # 重复触发按单个指数判断（含等号，容差 1e-9），按暴露权重降序、代码升序；合计值只展示不参与触发
    for e in sorted(dup_entries, key=lambda x: (-x["weight_pct"], x["index_code"])):
        if e["weight_pct"] >= dup_t["value"] - 1e-9:
            src_txt = _threshold_source_text("duplicate_exposure_review_pct", dup_t["source"])
            triggers.append({
                "rule": "duplicate_index", "index": e["index"], "index_code": e["index_code"],
                "value_pct": e["weight_pct"], "threshold_pct": dup_t["value"], "threshold_source": dup_t["source"],
                "message": (
                    f"同一指数重复暴露：{e['index']} 合计暴露 {e['weight_pct']:.1f}%（{e['fund_count']} 只基金），"
                    f"达到复核阈值 {dup_t['value']:.1f}%（{src_txt}）。"
                ),
            })
    top1_val = conc.get("top1_index_pct")
    if top1_val is not None and top1_val >= top1_t["value"] - 1e-9:
        top1_entry = by_index[0] if by_index else {}
        top1_index, top1_code = top1_entry.get("index"), top1_entry.get("index_code")
        src_txt = _threshold_source_text("top1_review_pct", top1_t["source"])
        triggers.append({
            "rule": "top1", "index": top1_index, "index_code": top1_code,
            "value_pct": top1_val, "threshold_pct": top1_t["value"], "threshold_source": top1_t["source"],
            "message": (
                f"第一大指数「{top1_index}」暴露 {top1_val:.1f}%，达到复核阈值 {top1_t['value']:.1f}%（{src_txt}）。"
            ),
        })
    top3_val = conc.get("top3_index_pct")
    if top3_val is not None and top3_val >= top3_t["value"] - 1e-9:
        src_txt = _threshold_source_text("top3_review_pct", top3_t["source"])
        triggers.append({
            "rule": "top3", "index": None, "index_code": None,
            "value_pct": top3_val, "threshold_pct": top3_t["value"], "threshold_source": top3_t["source"],
            "message": f"前三大指数合计暴露 {top3_val:.1f}%，达到复核阈值 {top3_t['value']:.1f}%（{src_txt}）。",
        })
    status = "elevated" if triggers else "normal"
    status_label = CONCENTRATION_LABELS[status]
    partial_coverage = bool(coverage_pct is not None and coverage_pct < 100)
    if triggers:
        summaries: list[str] = []
        for t in triggers:
            if t["rule"] == "duplicate_index":
                src_txt = _threshold_source_text("duplicate_exposure_review_pct", t["threshold_source"])
                summaries.append(f"同一指数重复暴露（{t['index']} {t['value_pct']:.1f}% ≥ {t['threshold_pct']:.1f}%，{src_txt}）")
            elif t["rule"] == "top1":
                src_txt = _threshold_source_text("top1_review_pct", t["threshold_source"])
                summaries.append(f"第一大指数暴露（{t['index']} {t['value_pct']:.1f}% ≥ {t['threshold_pct']:.1f}%，{src_txt}）")
            else:
                src_txt = _threshold_source_text("top3_review_pct", t["threshold_source"])
                summaries.append(f"前三大指数合计 {t['value_pct']:.1f}% ≥ {t['threshold_pct']:.1f}%（{src_txt}）")
        msg = f"集中度结论：{status_label}。触发原因：{'；'.join(summaries)}。"
    else:
        msg = f"集中度结论：{status_label}。未达到任何复核阈值。"
    msg += f"基于已解析指数暴露，覆盖 {coverage_pct:.1f}%。"
    if partial_coverage:
        msg += (
            f"注意：仅基于已解析指数暴露（覆盖 {coverage_pct:.1f}%），"
            "未解析权重不计入分子与分母，结论不代表整体组合。"
        )
    return {
        "status": status, "status_label": status_label, "reason": None,
        "method": "resolved_index_concentration_thresholds", "disclaimer": JUDGMENT_DISCLAIMER,
        "metrics": metrics, "partial_coverage": partial_coverage,
        "thresholds": thresholds, "triggers": triggers, "message": msg,
    }


def _build_judgment_rebalance(exposure: dict, judgment_valuation: list[dict],
                              judgment_concentration: dict, policy: dict) -> dict:
    """逐指数增减仓复核（R1/R2/R3 固定规则 + 用户自设目标/偏离阈值），只输出复核状态，不输出交易指令。"""
    by_code = {v["index_code"]: v for v in judgment_valuation}
    t_dev = policy.get("deviation_pp")
    item_thresholds = {
        "deviation_pp": {"value": float(t_dev) if t_dev is not None else None,
                         "source": "policy" if t_dev is not None else None},
        **{field: _judgment_threshold(policy, field) for field in JUDGMENT_THRESHOLD_FIELDS},
    }
    conc_status = judgment_concentration["status"]
    conc_label = judgment_concentration["status_label"]
    conc_metrics = judgment_concentration["metrics"]
    conc_partial = bool(judgment_concentration["partial_coverage"])
    items: list[dict] = []
    for e in exposure.get("by_index") or []:
        index, code = e["index"], e["index_code"]
        actual = e["weight_pct"]
        target = e.get("target_weight_pct")
        dev = e.get("deviation_pp") if target is not None else None
        val_item = by_code.get(code) or {"tier": "insufficient", "tier_label": TIER_LABELS["insufficient"]}
        v_tier, v_label = val_item["tier"], val_item["tier_label"]
        matched: list[str] = []
        missing: list[str] = []
        if target is None:
            # 无目标优先：不做个性化方向判定（即使估值/集中度缺失也归 not_configured_target）
            status = "not_configured_target"
            message = (
                f"指数「{index}」实际暴露 {actual:.1f}%；未配置该指数的自设目标权重（policy.targets），"
                # 禁用词扫描：不得出现「减仓」等子串，故用「增减规则复核」而非「增减仓规则复核」
                "不进行增减规则复核。当前状态：未配置目标（仅按用户自设规则生成的复核提示，不构成投资建议）。"
            )
        else:
            if t_dev is None:
                missing.append("deviation_pp")
            if v_tier == "insufficient":
                missing.append("valuation")
            if conc_status == "unevaluated":
                missing.append("concentration")
            if missing:
                missing_map = {
                    "deviation_pp": "未配置偏离容忍度 policy.deviation_pp",
                    "valuation": "估值档位数据不足",
                    "concentration": "集中度结论未评估",
                }
                status = "insufficient_data"
                message = (
                    f"指数「{index}」实际暴露 {actual:.1f}%，自设目标 {target:.1f}%，偏离 {_signed(dev)}pp；"
                    f"判定所需输入不足：{'、'.join(missing_map[m] for m in missing)}。"
                    "当前状态：数据不足，不输出方向性复核提示（仅按用户自设规则生成的复核提示，不构成投资建议）。"
                )
            else:
                # 输入齐全：按固定规则判定（R1/R2/R3），阈值含等号
                over = dev >= t_dev - 1e-9
                under = dev <= -t_dev + 1e-9
                if over and v_tier == "high":
                    matched.append("overweight_and_high_valuation")
                if over and conc_status == "elevated":
                    matched.append("overweight_and_elevated_concentration")
                if under and v_tier == "low" and conc_status == "normal":
                    matched.append("underweight_low_valuation_normal_concentration")
                r1 = "overweight_and_high_valuation" in matched
                r2 = "overweight_and_elevated_concentration" in matched
                r3 = "underweight_low_valuation_normal_concentration" in matched
                if r1 or r2:
                    status = "decrease_review"
                    if r1 and r2:
                        criteria = "高于目标达到偏离阈值、估值档位偏高且集中度偏高"
                    elif r1:
                        criteria = "高于目标达到偏离阈值且估值档位偏高"
                    else:
                        criteria = "高于目标达到偏离阈值且集中度偏高"
                    tail = (
                        f"按用户自设规则：{criteria} → 触发降低敞口复核。"
                        "当前状态：触发降低敞口复核（仅按用户自设规则生成的复核提示，不构成投资建议）。"
                    )
                elif r3:
                    status = "increase_review"
                    tail = (
                        "按用户自设规则：低于目标达到偏离阈值、估值档位偏低且集中度正常 → 触发增加敞口复核。"
                        "当前状态：触发增加敞口复核（仅按用户自设规则生成的复核提示，不构成投资建议）。"
                    )
                else:
                    status = "none"
                    matched = []
                    tail = (
                        "按用户自设规则未命中任何复核条件。"
                        "当前状态：无规则触发（仅按用户自设规则生成的复核提示，不构成投资建议）。"
                    )
                msg = (
                    f"指数「{index}」实际暴露 {actual:.1f}%，自设目标 {target:.1f}%，偏离 {_signed(dev)}pp"
                    f"（偏离阈值 ±{t_dev:.1f}pp，来源：policy.deviation_pp）；综合估值档位「{v_label}」；"
                    f"集中度结论「{conc_label}」（Top1 {conc_metrics['top1_index_pct']:.1f}%、"
                    f"Top3 {conc_metrics['top3_index_pct']:.1f}%、同指数重复暴露 {conc_metrics['duplicate_exposure_pct']:.1f}%，"
                    f"覆盖 {conc_metrics['coverage_pct']:.1f}%"
                )
                # 仅在方向性复核（增加/降低敞口复核）且集中度部分覆盖时加注口径限制
                if status in ("increase_review", "decrease_review") and conc_partial:
                    msg += "，集中度仅基于已解析指数暴露"
                message = msg + f"）。{tail}"
        items.append({
            "index": index, "index_code": code,
            "status": status, "status_label": REBALANCE_LABELS[status],
            "actual_pct": actual, "target_pct": target, "deviation_pp": dev,
            "deviation_threshold_pp": float(t_dev) if t_dev is not None else None,
            "valuation_tier": v_tier, "valuation_tier_label": v_label,
            "concentration_status": conc_status, "concentration_status_label": conc_label,
            "coverage_pct": conc_metrics["coverage_pct"],
            "thresholds": item_thresholds,
            "matched_rules": matched, "missing": missing, "message": message,
        })
    summary = {
        "total": len(items), "increase_review": 0, "decrease_review": 0, "none": 0,
        "not_configured_target": 0, "insufficient_data": 0,
    }
    for item in items:
        summary[item["status"]] += 1
    return {
        "method": "target_deviation_valuation_concentration", "disclaimer": JUDGMENT_DISCLAIMER,
        "note": JUDGMENT_REBALANCE_NOTE, "items": items, "summary": summary,
    }


def _build_judgment(exposure: dict, valuation: list[dict], policy: dict) -> dict:
    """组装顶层 judgment：方法说明 + 生效阈值 + 估值档位 + 集中度结论 + 增减仓复核（纯新增，不改旧模块口径）。"""
    thresholds = {field: _judgment_threshold(policy, field) for field in JUDGMENT_THRESHOLD_FIELDS}
    judgment_valuation = _build_judgment_valuation(valuation, policy)
    judgment_concentration = _build_judgment_concentration(exposure, policy)
    rebalance = _build_judgment_rebalance(exposure, judgment_valuation, judgment_concentration, policy)
    return {
        "disclaimer": JUDGMENT_DISCLAIMER,
        "method": dict(JUDGMENT_METHOD),
        # 显式方法标识（供前端/摘要按子块取对应方法说明；与 method 文本同源，不新增计算方法）
        "method_ids": {
            "valuation": "pe_pb_score_sum",
            "concentration": "resolved_index_concentration_thresholds",
            "rebalance_review": "target_deviation_valuation_concentration",
        },
        "notes": [JUDGMENT_DISCLAIMER, JUDGMENT_REBALANCE_NOTE],
        "thresholds": thresholds,
        "valuation": judgment_valuation,
        "concentration": judgment_concentration,
        "rebalance_review": rebalance,
    }


# ---------------------------------------------------------------------------
# quant 配置（托底阈值）
# ---------------------------------------------------------------------------

def _load_quant_config() -> tuple[float | None, list, str | None]:
    """读取 quant/config.json 的 topup_threshold 与 topup_excluded_periods；失败返回原因。"""
    try:
        with open(QUANT_CONFIG_PATH, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        return None, [], "quant/config.json 读取失败，托底日阈值不可得。"
    if not isinstance(cfg, dict):
        return None, [], "quant/config.json 格式无效，托底日阈值不可得。"
    thr = cfg.get("topup_threshold")
    excl = cfg.get("topup_excluded_periods")
    excl = excl if isinstance(excl, list) else []
    if not _is_pos(thr):
        return None, excl, "quant/config.json 缺少有效的 topup_threshold，托底日阈值不可得。"
    return float(thr), excl, None


# ---------------------------------------------------------------------------
# 总装：GET /api/longterm/overview
# ---------------------------------------------------------------------------

def _empty_overview(generated_at: str, as_of: str | None, present: bool, warnings: list[dict]) -> dict:
    """空配置响应：不返回半成品指标，只给引导所需结构。"""
    return {
        "state": "empty_config", "as_of": as_of, "generated_at": generated_at, "disclaimer": DISCLAIMER,
        "sources": [], "warnings": warnings,
        "config": {
            "path": CONFIG_REL, "present": present, "weight_mode": None,
            "policy": {
                "configured": False, "targets": [], "deviation_pp": None, "drawdown_review_pct": None,
                "valuation_low_pct": None, "valuation_high_pct": None,
                "duplicate_exposure_review_pct": None, "top1_review_pct": None, "top3_review_pct": None,
            },
        },
        "meta": {"local_db_latest_trade_date": as_of},
        "funds": [], "exposure": None, "overlap": None, "valuation": [], "risk": None, "flows": None,
        "discipline": [], "judgment": None,
    }


CARRIED_PARTITIONS = (
    "funds", "csindex.valuation", "csindex.pe_history", "csindex.top10", "danjuan.current",
    "danjuan.pe_history", "danjuan.pb_history", "fund_holdings", "treasury",
)


def format_carried_key(item: dict | None) -> str:
    """唯一文本键格式（REVIEW_FIX2_SPEC §6）：整块只写分区名，子项写 分区[原key]；非法分区给 source_error 占位。

    输入必须是缓存/API 的 {partition, key} 二字段结构，显示结果只用于展示，绝不反向解析回结构。
    """
    if not isinstance(item, dict):
        return "source_error"
    partition = item.get("partition")
    key = item.get("key")
    if partition not in CARRIED_PARTITIONS or not isinstance(key, str) or not key.strip():
        return "source_error"
    if key == "-":
        return partition
    # 原始键只应是代码/标识（以字母/数字/下划线/点开头），括号、空白、"-300" 等疑似显示串/垃圾文本不当作合法新键
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*", key):
        return "source_error"
    return f"{partition}[{key}]"


def _market_cache_carried(cache: dict | None) -> list[dict]:
    """扫描缓存中带非空字符串 carried_from 的旧值证据（未经「当前是否在用」筛选，只作候选）。

    返回元素 {"partition","key","carried_from"}；非 dict / 非字符串标记（如数组、布尔）忽略；
    carried_from 必须是非空字符串，沿用原时点不推进。
    """
    out: list[dict] = []
    cache = cache if isinstance(cache, dict) else {}

    def carried_of(item) -> str | None:
        if isinstance(item, dict) and isinstance(item.get("carried_from"), str) and item["carried_from"].strip():
            return item["carried_from"]
        return None

    def add_nested(partition: str, mapping) -> None:
        if not isinstance(mapping, dict):
            return
        for name in sorted(mapping):
            if not isinstance(name, str) or not name.strip() or name == "-" or re.search(r"[\[\]\s]", name):
                continue
            cf = carried_of(mapping[name])
            if cf:
                out.append({"partition": partition, "key": name, "carried_from": cf})

    add_nested("funds", cache.get("funds"))
    cs = cache.get("csindex") if isinstance(cache.get("csindex"), dict) else {}
    val = cs.get("valuation")
    if carried_of(val):
        out.append({"partition": "csindex.valuation", "key": "-", "carried_from": val["carried_from"]})
    add_nested("csindex.pe_history", cs.get("pe_history"))
    add_nested("csindex.top10", cs.get("top10"))
    dj = cache.get("danjuan") if isinstance(cache.get("danjuan"), dict) else {}
    # 蛋卷当前值沿用整块 as_of，沿用标记在 danjuan.carried_from 上，按整分区（key="-")呈现
    if carried_of(dj):
        out.append({"partition": "danjuan.current", "key": "-", "carried_from": dj["carried_from"]})
    add_nested("danjuan.pe_history", dj.get("pe_history"))
    add_nested("danjuan.pb_history", dj.get("pb_history"))
    add_nested("fund_holdings", cache.get("fund_holdings"))
    tr = cache.get("treasury")
    if carried_of(tr):
        out.append({"partition": "treasury", "key": "-", "carried_from": tr["carried_from"]})
    return out


def _carried_used_for(partition: str, key: str, funds: list[dict], valuation: list[dict],
                      overlap: dict, val_summary: dict, cache: dict | None = None) -> list[str]:
    """按本次实际计算结果列出旧缓存被用于的读数路径；空列表表示当前结果未使用该旧值。

    valuation 必须是 _build_valuation 返回的带 _ 前缀内部标记的原始列表；build_overview 在沿用判定后再剥离这些字段。
    """
    used: list[str] = []
    if partition in ("csindex.valuation", "danjuan.current"):
        # 分区级携带标记：只有该分区确有当前使用的读数字段才算沿用（如中证块全部无有效字段不算）
        block_key = "valuation" if partition == "csindex.valuation" else "current"
        if not isinstance((((cache or {}).get("csindex" if partition == "csindex.valuation" else "danjuan") or {}).get(block_key)), dict):
            return []
    by_code = {f["code"]: f for f in funds}
    val_by_code = {v["index_code"]: v for v in valuation}
    fh = overlap["stock_level"]["fund_top10"]
    top10 = overlap["stock_level"]["index_top10"]
    if partition == "funds":
        f = by_code.get(key)
        if not f:
            return []
        if f["name_source"] == "eastmoney_f10":
            used.append("funds[].name")
        if f["index_source"] == "auto":
            used.append("funds[].index")
    elif partition == "fund_holdings":
        # 只认实际进入 fund_top10 的基金读数；已移除/不可信/被值域校验忽略的旧缓存不算沿用
        if any(e["fund_code"] == key and e.get("stocks") for e in fh["funds"]):
            used.append("overlap.stock_level.fund_top10")
    elif partition == "csindex.valuation":
        for v in valuation:
            if v["pe_source"] == "csindex_official" or v["pb_source"] == "csindex_official" \
                    or v["dividend_yield_source"] == "csindex_official":
                used.append(f"valuation[{v['index_code']}]")
    elif partition == "csindex.pe_history":
        v = val_by_code.get(key)
        if v and v["pe_source"] == "csindex_official" and v["pe_percentile_pct"] is not None:
            used.append(f"valuation[{key}].pe_percentile_pct")
    elif partition == "csindex.top10":
        if any(e["index_code"] == key and e.get("stocks") for e in top10["indices"]):
            used.append("overlap.stock_level.index_top10")
    elif partition == "danjuan.current":
        for v in valuation:
            if v["pe_source"] == "danjuan" or v["pb_source"] == "danjuan" \
                    or v["dividend_yield_source"] == "danjuan" or v["roe_source"] == "danjuan":
                used.append(f"valuation[{v['index_code']}]")
    elif partition in ("danjuan.pe_history", "danjuan.pb_history"):
        # 分位读数只有在同源历史实际参与时才算沿用；缺失/不足时由下一行以回退读数体现
        v = val_by_code.get(key)
        field = "pe_percentile_pct" if partition == "danjuan.pe_history" else "pb_percentile_pct"
        if v and v[field] is not None and v["_percentile_sources"].get(field) == partition:
            used.append(f"valuation[{key}].{field}")
        elif v and v["_percentile_fallbacks"].get(field):
            used.append(f"valuation[{key}].{field}_fallback")
    elif partition == "treasury":
        if any(v["_erp_from_treasury"] for v in valuation):
            used.append("valuation[].erp_pct")
    return used


def _carried_warning_text(items: list[dict]) -> str:
    """CACHE_CARRIED 统一文案：逐项保留原缓存时点，明确不是本次刷新成功。"""
    txt = "；".join(
        f"{format_carried_key(c)} 沿用自 {c['carried_from']}（用于 {'、'.join(c['used_for'])}）"
        for c in items
    )
    return f"以下读数沿用旧缓存，不代表本次刷新成功，原始时点保留：{txt}。"


def build_overview() -> dict:
    """组装长期持有台总览（不做进程内缓存；缓存由 get_overview 负责）。"""
    generated_at = _now_iso()
    try:
        cfg_state = load_config_file(CONFIG_PATH)
    except ConfigError as exc:
        raise HTTPException(status_code=422, detail=f"config/funds.json 校验失败：{exc}")

    local, db_err = _load_local_safe()
    as_of = local.get("as_of")

    # ---- 空配置：文件不存在或 funds=[] ----
    if cfg_state["empty"]:
        if not cfg_state["present"]:
            warnings = [_warn(
                "CONFIG_MISSING", "info", "config",
                "未找到 config/funds.json。请复制 config/funds.example.json 为 config/funds.json，填入基金代码后刷新长期数据。",
            )]
        else:
            warnings = [_warn(
                "CONFIG_EMPTY", "info", "config",
                "config/funds.json 的 funds 为空。请填入至少一只基金代码后刷新长期数据。",
            )]
        if db_err:
            warnings.append(_warn("INDEX_DAILY_MISSING", "error", "local_db", db_err))
        empty = _empty_overview(generated_at, as_of, bool(cfg_state["present"]), warnings)
        # 空配置/缺失配置也给出可比较的稳定修订号，供首次保存做乐观并发
        empty["config"]["config_revision"] = cfg_state["config_revision"]
        empty["config_revision"] = cfg_state["config_revision"]
        return empty

    cfg = cfg_state["config"]
    policy = cfg["policy"]
    cache, cache_err = _read_market_cache()
    warnings: list[dict] = []
    if db_err:
        warnings.append(_warn("INDEX_DAILY_MISSING", "error", "local_db", db_err + "；相关读数返回 null。"))

    # ---- 缓存新鲜度 / 指纹 ----
    cache_funds = (cache or {}).get("funds") or {}
    fetched_at_dt = _parse_iso_dt((cache or {}).get("fetched_at"))
    age_seconds = None
    if fetched_at_dt is not None:
        age_seconds = max(0, int((datetime.now(TZ) - fetched_at_dt).total_seconds()))
    valuation_as_of = _norm_date(((cache or {}).get("csindex") or {}).get("valuation", {}).get("as_of")) \
        or _norm_date(((cache or {}).get("danjuan") or {}).get("as_of"))
    stale = bool(cache is None or age_seconds is None or age_seconds > 3 * 86400
                 or (valuation_as_of and as_of and valuation_as_of < as_of))
    mapping_plan = _finance_mapping_plan(cfg, cache, local)
    fingerprint = config_fingerprint({**cfg, "mapping_plan": mapping_plan})
    config_match = bool(cache is not None and cache.get("config_fingerprint") == fingerprint)
    carried_candidates = _market_cache_carried(cache)
    market_cache_meta = {
        "present": cache is not None, "fetched_at": (cache or {}).get("fetched_at"),
        "age_seconds": age_seconds, "stale": stale, "config_match": config_match,
        # 在解析实际读数后再填入「当前结果真正沿用的旧缓存项」（REVIEW_FIX2_SPEC §3）
        "carried": [], "raw_carried": carried_candidates,
    }
    if cache is None:
        warnings.append(_warn(
            "CACHE_MISSING", "warn", "cache",
            "长期数据缓存 data/longterm_market.json 缺失或损坏：估值与股票级重叠暂无数据；请运行 python -m ingest.longterm_refresh 或点击刷新。",
        ))
    else:
        if stale:
            warnings.append(_warn(
                "CACHE_STALE", "warn", "cache",
                f"估值缓存截至 {valuation_as_of or '未知日期'}，可能不是最新交易日（本地库 {as_of or '未知'}）；仍展示旧值并标注 as_of。",
            ))
        if not config_match:
            warnings.append(_warn(
                "CACHE_CONFIG_MISMATCH", "warn", "cache",
                "可确认配置已变，缓存指纹不匹配，未确认新值已入库；既有或缺失读数请刷新后核对。",
            ))

    # ---- 逐模块计算 ----
    funds = _resolve_funds(cfg, cache, local, mapping_plan)
    exposure = _build_exposure(funds, cfg)
    overlap = _build_overlap(funds, cache)
    valuation, val_summary = _build_valuation(funds, cache, as_of)
    # 沿用判定必须在解析实际结果之后：只列当前计算确实使用了旧缓存的项，按原键保留原始时点
    carried_items: list[dict] = []
    for c in carried_candidates:
        used = _carried_used_for(c["partition"], c["key"], funds, valuation, overlap, val_summary, cache)
        if used:
            carried_items.append({**c, "reason": "source_failed_kept_previous", "used_for": used})
    market_cache_meta["carried"] = carried_items
    if carried_items:
        # 不以「上次刷新失败」措辞；沿用可能来自历史失败或配置变更后尚未刷新，原时点不改
        warnings.append(_warn("CACHE_CARRIED", "warn", "cache", _carried_warning_text(carried_items)))
    # 内部沿用标记只供本函数判定，不进入 API 响应；后续 judgment 与响应使用剥离后的估值列表。
    valuation = [{k: v for k, v in x.items() if not k.startswith("_")} for x in valuation]
    risk = _build_risk(funds, local)
    threshold, excluded, quant_err = _load_quant_config()
    flows, flow_warnings = _build_flows(funds, local, threshold, excluded)
    discipline = _build_discipline(funds, exposure, risk, policy)
    # 判断支持（纯新增层）：只读 exposure/valuation/policy 的既有结果，不重算分位、不改旧字段口径
    judgment = _build_judgment(exposure, valuation, policy)

    # ---- 汇总 warnings ----
    for f in funds:
        warnings.extend(f["warnings"])
    for v in valuation:
        if v["status"] == "unavailable":
            warnings.append(_warn("VALUATION_UNAVAILABLE", "info", f"valuation:{v['index_code']}", f"「{v['index']}」暂无估值：公开数据源未覆盖该指数或缓存缺失。"))
        elif v["status"] == "partial":
            warnings.append(_warn("VALUATION_PARTIAL", "info", f"valuation:{v['index_code']}", f"「{v['index']}」估值字段部分缺失：{'、'.join(v['missing'])}。"))
    if val_summary["treasury_10y_pct"] is None:
        warnings.append(_warn("TREASURY_UNAVAILABLE", "info", "valuation", "10 年期国债收益率暂不可得，ERP 与 ERP 分位返回 null。"))
    top10 = overlap["stock_level"]["index_top10"]
    if top10["status"] in ("partial", "unavailable"):
        warnings.append(_warn(
            "CONSTITUENTS_UNAVAILABLE", "info", "overlap:index_top10",
            "指数前十大成分披露不完整或不可得" + ("；未覆盖指数：" + "、".join(top10["uncovered_index_codes"]) if top10["uncovered_index_codes"] else "") + "。",
        ))
    ftop = overlap["stock_level"]["fund_top10"]
    if ftop["status"] in ("partial", "unavailable"):
        warnings.append(_warn(
            "FUND_HOLDINGS_UNAVAILABLE", "info", "overlap:fund_top10",
            "基金季报前十大重仓披露不完整或不可得" + ("；未覆盖基金：" + "、".join(ftop["uncovered_fund_codes"]) if ftop["uncovered_fund_codes"] else "") + "。",
        ))
    if ftop.get("invalid_holdings"):
        # 旧缓存/损坏缓存中的重仓值域异常（如历史错列数据）：不展示、不参与重叠，明确告知原因
        warnings.append(_warn(
            "FUND_HOLDINGS_INVALID", "warn", "overlap:fund_top10",
            "基金季报前十大重仓缓存值域异常，已忽略不参与重叠：" + "；".join(
                f"{x['fund_code']}（{x['reason']}）" for x in ftop["invalid_holdings"]
            ) + "。请刷新长期数据以重新抓取。",
        ))
    missing_risk = [r["index_code"] for r in risk["indices"] if r["status"] == "unavailable"]
    if missing_risk:
        warnings.append(_warn("INDEX_DAILY_MISSING", "warn", "risk", "本地 index_daily 缺少指数日线：" + "、".join(missing_risk) + "，相关回撤/波动率返回 null。"))
    proxy = risk["portfolio_proxy"]
    if proxy["status"] == "partial":
        warnings.append(_warn("PROXY_PARTIAL", "warn", "risk", "组合指数代理缺少部分指数日线，已剔除并对其余权重重新归一化：" + "、".join(proxy["excluded_index_codes"]) + "。"))
    warnings.extend(flow_warnings)
    if quant_err:
        warnings.append(_warn("TOPUP_THRESHOLD_MISSING", "info", "flows", quant_err))
    targets = policy.get("targets") or []
    if targets:
        held_codes = [e["index_code"] for e in exposure["by_index"]]
        target_codes = {t["index_code"] for t in targets}
        uncovered_targets = [e["index"] for e in exposure["by_index"] if e["index_code"] not in target_codes]
        if uncovered_targets:
            warnings.append(_warn("POLICY_PARTIAL_TARGETS", "warn", "discipline", "自设目标权重未覆盖以下持有指数：" + "、".join(uncovered_targets) + "，其偏离状态为未评估。"))
        extra_targets = [t["index"] for t in targets if t["index_code"] not in held_codes]
        if extra_targets:
            warnings.append(_warn("POLICY_PARTIAL_TARGETS", "info", "discipline", "自设目标权重包含当前未持有的指数：" + "、".join(extra_targets) + "，不参与偏离判定。"))
    judgment_conc = judgment["concentration"]
    if judgment_conc.get("partial_coverage"):
        # 仅当集中度可评估且仅覆盖已解析指数暴露时提示口径限制，避免把部分覆盖当成整体组合
        cov = judgment_conc["metrics"]["coverage_pct"]
        warnings.append(_warn(
            "JUDGMENT_COVERAGE_PARTIAL", "warn", "judgment:concentration",
            f"集中度结论仅基于已解析指数暴露（覆盖 {cov:.1f}%），未解析权重不计入分子与分母，结论不代表整体组合。",
        ))

    # ---- 来源清单 ----
    fh = (cache or {}).get("fund_holdings") or {}
    f10_as_of = max([v.get("report_date") for v in fh.values() if isinstance(v, dict) and v.get("report_date")], default=None)
    if f10_as_of is None and fetched_at_dt is not None:
        f10_as_of = fetched_at_dt.date().isoformat()
    sources = [
        {"id": "local_db", "name": "本地 dashboard.db（只读）：index_daily / etf_daily / etf_share", "as_of": as_of},
        {"id": "csindex_official", "name": "中证指数官网：估值快照 / 滚动市盈率历史 / 前十大权重", "as_of": _norm_date(((cache or {}).get("csindex") or {}).get("valuation", {}).get("as_of"))},
        {"id": "danjuan", "name": "蛋卷基金估值中心：PB / 股息率 / ROE / PE-PB 周频历史", "as_of": _norm_date(((cache or {}).get("danjuan") or {}).get("as_of"))},
        {"id": "eastmoney_f10", "name": "天天基金 F10：基本概况 / 季报前十大重仓", "as_of": f10_as_of},
        {"id": "eastmoney_treasury", "name": "东方财富数据中心：中国 10 年期国债收益率（中国债券信息网）", "as_of": val_summary["treasury_as_of"]},
    ]

    calendar = local.get("calendar") or []
    meta = {
        "local_db_latest_trade_date": as_of,
        "risk_window": {
            "start": calendar[0] if calendar else None, "end": as_of, "trading_days": len(calendar),
        },
        "market_cache": market_cache_meta,
        "valuation_as_of": val_summary["valuation_as_of"],
        "treasury_as_of": val_summary["treasury_as_of"],
        "share_sample": {
            "start": flows["sample"]["start"], "end": flows["sample"]["end"],
            "snapshot_dates": flows["sample"]["snapshot_dates"],
            "valid_single_day_days": flows["sample"]["valid_single_day_days"],
            "required_for_20d": flows["sample"]["required_for_20d"],
            "short_sample": flows["sample"]["short_sample"],
        },
    }

    return {
        "state": "ready", "as_of": as_of, "generated_at": generated_at, "disclaimer": DISCLAIMER,
        "sources": sources, "warnings": warnings,
        "config": {
            "path": CONFIG_REL, "present": True, "weight_mode": cfg["weight_mode"],
            "config_revision": cfg_state["config_revision"],
            "policy": {
                "configured": policy["configured"], "targets": policy["targets"],
                "deviation_pp": policy["deviation_pp"], "drawdown_review_pct": policy["drawdown_review_pct"],
                # 五个判断阈值原样回显用户输入（未设置为 null）；生效值与来源见 judgment.thresholds
                "valuation_low_pct": policy["valuation_low_pct"], "valuation_high_pct": policy["valuation_high_pct"],
                "duplicate_exposure_review_pct": policy["duplicate_exposure_review_pct"],
                "top1_review_pct": policy["top1_review_pct"], "top3_review_pct": policy["top3_review_pct"],
            },
        },
        "config_revision": cfg_state["config_revision"], "meta": meta,
        "funds": _public_funds(funds),
        "exposure": exposure, "overlap": overlap, "valuation": valuation,
        "risk": risk, "flows": flows, "discipline": discipline, "judgment": judgment,
    }


# 进程内 30 秒缓存：以配置文件、数据库（含 -wal）与外部缓存的 mtime 变化立即失效
_ov_lock = threading.Lock()
_ov_cache: dict = {"entry": None}


def _overview_key() -> tuple:
    """缓存键：配置 / 主库 / WAL / 外部缓存的 mtime。"""
    return (
        _file_sig(CONFIG_PATH), _file_sig(DB_PATH), _file_sig(DB_PATH + "-wal"), _file_sig(MARKET_CACHE_PATH),
    )


def get_overview() -> dict:
    """带 30 秒 TTL 与文件 mtime 失效的总览缓存。"""
    key = _overview_key()
    now = time.time()
    with _ov_lock:
        hit = _ov_cache.get("entry")
        if hit and hit["key"] == key and now - hit["ts"] < OVERVIEW_TTL_SECONDS:
            return hit["value"]
    value = build_overview()
    with _ov_lock:
        _ov_cache["entry"] = {"key": key, "ts": now, "value": value}
    return value


def clear_overview_cache() -> None:
    """清空总览缓存（测试与刷新完成后使用）。"""
    with _ov_lock:
        _ov_cache["entry"] = None


def _record_overview(result: dict, *, refresh: dict | None = None, source: str = "overview") -> None:
    """仅保存已经生成的原始总览；空配置也留时点，未就绪或写盘失败不改变响应。"""
    if result.get("state") not in ("ready", "empty_config"):
        return
    policy = (result.get("config") or {}).get("policy") or {}
    context = {
        "funds": [{"code": f.get("code"), "name": f.get("name"), "weight_pct": f.get("weight_pct"),
                   "mapping_mode": f.get("mapping_mode"), "index_code": f.get("index_code")}
                  for f in (result.get("funds") or [])],
        "policy": policy, "judgment_thresholds": (result.get("judgment") or {}).get("thresholds", []),
        "market_cache": (result.get("meta") or {}).get("market_cache") or {},
        "refresh": refresh or {}, "source": source,
    }
    try:
        history_mod.record("longterm", result, context=context, refresh=refresh, source=source)
    except (history_mod.HistoryError, OSError, ValueError):
        return


def capture_overview() -> dict | None:
    """刷新完成后记录新总览；失败轮次不能把旧缓存伪装成新快照。"""
    try:
        with open(_refresh_status_path(), "r", encoding="utf-8") as fh:
            status = json.load(fh)
        if not isinstance(status, dict) or status.get("cache_written") is not True:
            return None
        partial = status.get("partial") is True
        result = get_overview()
    except (ConfigError, OSError, ValueError, RuntimeError, TypeError):
        return None
    if result.get("state") not in ("ready", "empty_config"):
        return None
    _record_overview(result, refresh={"outcome": "partial" if partial else "cache_written", "cache_written": True})
    return result


def _refresh_status_path() -> str:
    """状态路径优先沿用刷新模块实际写入位置，兼容独立采集进程。"""
    return getattr(refresh_mod, "STATUS_PATH_REF", None) or refresh_mod.STATUS_PATH


@router.get("/api/longterm/history")
def api_longterm_history(response: Response):
    """只读列表；不触发长期源刷新或额外生成总览。"""
    try:
        result = history_mod.list_snapshots("longterm")
    except history_mod.HistoryError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/api/longterm/history/days/{day}")
def api_longterm_history_day(day: str, response: Response):
    """同自然日回看只读，不建立新快照，也不从现存配置推算当时结果。"""
    if len(day) != 10:
        raise HTTPException(status_code=404, detail="该自然日本次运行没有可回看记录")
    try:
        datetime.strptime(day, "%Y-%m-%d")
        group = next((g for g in history_mod.list_snapshots("longterm")["days"] if g["day"] == day), None)
        if group is None:
            raise HTTPException(status_code=404, detail="该自然日本次运行没有可回看记录")
        items = [history_mod.load_snapshot("longterm", item["id"])["snapshot"] for item in group["snapshots"]]
    except history_mod.HistoryError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ValueError:
        raise HTTPException(status_code=404, detail="该自然日本次运行没有可回看记录")
    response.headers["Cache-Control"] = "no-store"
    return {"day": day, "snapshots": items}


@router.get("/api/longterm/history/{snapshot_id}")
def api_longterm_history_get(snapshot_id: str, response: Response):
    """只读原总览（含历史生效阈值、名单、估值/风险原始读数）。"""
    try:
        result = history_mod.load_snapshot("longterm", snapshot_id)
    except history_mod.HistoryError as exc:
        raise HTTPException(status_code=404 if "不存在" in str(exc) else 503, detail=str(exc))
    response.headers["Cache-Control"] = "no-store"
    return result


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------

# 进程内刷新状态（与文件状态合并，供 status 路由读取）
_refresh_lock = threading.Lock()
_refresh_state: dict = {
    "running": False, "started_at": None, "finished_at": None, "ok": None, "message": "",
    "partial": False, "cache_written": False, "errors_count": 0,
}

# ---------------------------------------------------------------------------
# 长期台写闸门（REVIEW_FIX2_SPEC §7）：模式由应用配置决定，不信任客户端来源头
# ---------------------------------------------------------------------------
# 未配置 LONGTERM_WRITE_POLICY 时只允许回环本机直连可写；家庭/Caddy 部署需显式 trusted_proxy + 独立写口令。
WRITE_SESSION_TTL_SECONDS = 300
WRITE_SESSION_HEADER = "X-Longterm-Write-Session"
WRITE_PASSWORD_HEADER = "X-Longterm-Write-Password"
PROXY_TOKEN_HEADER = "X-Longterm-Proxy-Token"


def _write_policy() -> str:
    """当前写策略：local | trusted_proxy | off；未知取值按 off 处理（fail-closed）。"""
    value = os.environ.get("LONGTERM_WRITE_POLICY", "local").strip()
    return value if value in ("local", "trusted_proxy", "off") else "off"


def _write_policy_view() -> dict:
    """下发给前端的写能力描述；不包含任何口令或内部令牌。"""
    policy = _write_policy()
    return {
        "policy": policy,
        "requires_password": policy == "trusted_proxy",
        "session_ttl_seconds": WRITE_SESSION_TTL_SECONDS,
        "session_header": WRITE_SESSION_HEADER,
        "password_header": WRITE_PASSWORD_HEADER,
    }


def _is_loopback_host(value: str) -> bool:
    host = value.strip().lower()
    return host in ("localhost", "127.0.0.1", "::1", "[::1]")


def _host_name(host: str) -> str:
    """从 Host 头取主机名（去端口），IPv6 方括号形式原样保留。"""
    host = host.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        return host[:end + 1] if end > 0 else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def _write_forbidden(detail: str, code: str) -> HTTPException:
    """403：已识别环境但当前禁止写（只读/来源不受信/租约无效）；不伪装为 409/422。"""
    return HTTPException(status_code=403, detail={"code": code, "message": detail})


_write_sessions: dict[str, dict] = {}
_write_sessions_lock = threading.Lock()


def clear_write_sessions() -> None:
    """清空全部写会话（测试隔离用；生产由进程重启/租约到期自然失效）。"""
    with _write_sessions_lock:
        _write_sessions.clear()


def _issue_write_session(request: Request) -> JSONResponse:
    """校验独立写口令后签发短期内存租约；口令不落盘、不写日志，off 模式无口令可升级。"""
    policy = _write_policy()
    if policy != "trusted_proxy":
        raise _write_forbidden("当前写策略未启用独立写口令会话", "WRITE_DISABLED")
    expected = os.environ.get("LONGTERM_WRITE_PASSWORD", "")
    if not expected.strip():
        # 显式 trusted_proxy 但缺独立写口令：fail-closed，不回退 BasicAuth 口令
        raise _write_forbidden("写服务未配置独立写口令，已拒绝写操作", "WRITE_DISABLED")
    if not _proxy_verified(request):
        raise _write_forbidden("请求不来自受信任的写入入口", "WRITE_FORBIDDEN")
    supplied = request.headers.get(WRITE_PASSWORD_HEADER, "")
    if not supplied or not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
        # 口令错误 401 带机器错误码；不告诉调用方口令长度/是否存在等信息
        return JSONResponse(status_code=401, content={"detail": "写口令不正确", "error": {"code": "WRITE_AUTH_FAILED"}})
    lease = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _write_sessions_lock:
        # 顺手清理过期租约，避免内存字典无界增长
        for k in [k for k, v in _write_sessions.items() if v["expires"] <= now]:
            _write_sessions.pop(k, None)
        _write_sessions[lease] = {"expires": now + WRITE_SESSION_TTL_SECONDS, "binding": None}
    return JSONResponse(content={"ok": True, "lease": lease, "expires_in": WRITE_SESSION_TTL_SECONDS,
                                 "session_header": WRITE_SESSION_HEADER}, headers={"Cache-Control": "no-store"})


def _proxy_verified(request: Request) -> bool:
    """可信网关判定：真实 TCP peer 在固定白名单内且携带网关注入的内部令牌（常量时间比较）。"""
    peer = request.client.host if request.client else ""
    return peer in _trusted_proxy_ips() and _proxy_token_ok(request)


def _trusted_proxy_ips() -> set[str]:
    return {ip.strip() for ip in os.environ.get("LONGTERM_TRUSTED_PROXY_IPS", "").split(",") if ip.strip()}


def _proxy_token_ok(request: Request) -> bool:
    """网关内部令牌校验；不看 X-Forwarded-For / Origin / Referer / Host 等客户端可自报内容。"""
    token = os.environ.get("LONGTERM_PROXY_TOKEN", "")
    supplied = request.headers.get(PROXY_TOKEN_HEADER, "")
    return bool(token.strip()) and bool(supplied) and hmac.compare_digest(supplied.encode("utf-8"), token.encode("utf-8"))


def _check_write_request(request: Request, method: str, path: str) -> None:
    """统一写闸门（captain t3 裁定唯一矩阵）：

    - off：所有非只读请求一律 403 WRITE_DISABLED（长期台与 legacy 自选写均只读）；
    - local：仅回环 peer+回环 Host 放行，既有写路由（长期台与 /api/watchlist）均沿用原有逻辑、无需长期台写口令；
    - trusted_proxy：先验固定网关 peer+内部令牌；legacy 写点（POST /api/watchlist）沿用入口既有行为、不要求长期台
      写会话，也不因未配 LONGTERM_WRITE_PASSWORD 被阻断；长期台写点（PUT config / POST refresh）必须已配独立写口令
      且带有效写会话（缺则 fail-closed）；其它未知非只读路由一律 403。
    """
    # 长期台对外写点（不含 write_session 签发入口）；会话只授予这两个资源，未知写路由不得凭租约绕过
    longterm_write_points = {("PUT", "/api/longterm/config"), ("POST", "/api/longterm/refresh")}
    # legacy 既有写路由：自选管理不并入长期台独立写会话，保持旧入口行为（仅受网关注入与策略模式约束）
    legacy_write_points = {("POST", "/api/watchlist")}
    # 长期台会话签发入口只要求受信网关与已配置写口令，口令校验在路由内完成
    if method == "POST" and path == "/api/longterm/write_session":
        if _write_policy() != "trusted_proxy":
            raise _write_forbidden("当前写策略未启用独立写口令会话", "WRITE_DISABLED")
        if not _proxy_verified(request):
            raise _write_forbidden("请求不来自受信任的写入入口", "WRITE_FORBIDDEN")
        if not os.environ.get("LONGTERM_WRITE_PASSWORD", "").strip():
            raise _write_forbidden("写服务未配置独立写口令，已拒绝签发写会话", "WRITE_DISABLED")
        return
    policy = _write_policy()
    if policy == "off":
        raise _write_forbidden("当前为只读模式，禁止写入", "WRITE_DISABLED")
    if policy == "local":
        peer = request.client.host if request.client else ""
        host = _host_name(request.headers.get("host", ""))
        # 必须真实 socket peer 回环且 Host 为回环正常形式；代理转发/局域网来源/伪造 Host 一律拒绝
        if peer not in ("127.0.0.1", "::1") or not _is_loopback_host(host):
            raise _write_forbidden("仅允许本机回环直连写入（local 模式）", "WRITE_FORBIDDEN")
        # 回环直连下既有写路由（长期台 config/refresh 与 legacy 自选 POST /api/watchlist）均沿用各自原行为
        return
    if policy == "trusted_proxy":
        # 所有非只读请求先验受信网关来源；自选保存也绝不接受非网关直连或伪造头
        if not _proxy_verified(request):
            raise _write_forbidden("写入口来源不受信", "WRITE_FORBIDDEN")
        if (method, path) in legacy_write_points:
            # 既有自选保存：沿用入口 BasicAuth 既有行为，不要求长期台写会话/采集口令，缺 LONGTERM_WRITE_PASSWORD 也照常
            return
        if (method, path) not in longterm_write_points:
            # 未注册的其它写资源 fail-closed：即使带有效长期台租约也不授予，避免任意写路由借会话绕过
            raise _write_forbidden("该写入资源不在授权范围内", "WRITE_SESSION_INVALID")
        expected = os.environ.get("LONGTERM_WRITE_PASSWORD", "")
        if not expected.strip():
            # 长期台写入口在缺独立写口令时 fail-closed（自选 legacy 写点已在上方放行，不受此影响）
            raise _write_forbidden("长期台写服务未启用，禁止写入（请配置 LONGTERM_WRITE_PASSWORD）", "WRITE_DISABLED")
        lease = request.headers.get(WRITE_SESSION_HEADER, "")
        now = time.monotonic()
        with _write_sessions_lock:
            sess = _write_sessions.get(lease)
            if not sess or sess["expires"] <= now:
                _write_sessions.pop(lease, None)
                raise _write_forbidden("写会话缺失或已过期，请重新验证写口令", "WRITE_SESSION_INVALID")
        return
    raise _write_forbidden("未知写策略，已拒绝写入", "WRITE_DISABLED")


class WriteGateMiddleware:
    """全局写闸门（注册在 server.app 上）：所有非只读请求先验写权限，含未知写路由 fail-closed。

    以纯 ASGI 中间件实现，拒绝时不进入路由/不触发副作用；GET/HEAD/OPTIONS 一律放行供只读访问。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        method = scope.get("method", "GET").upper()
        if method in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        request = Request(scope, receive)
        try:
            _check_write_request(request, method, scope.get("path", ""))
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"code": "WRITE_FORBIDDEN", "message": str(exc.detail)}
            response = JSONResponse(status_code=exc.status_code,
                                    content={"detail": detail["message"], "error": {"code": detail["code"]}})
            return await response(scope, receive, send)
        return await self.app(scope, receive, send)


@router.get("/api/longterm/write_policy")
def api_longterm_write_policy(request: Request):
    """返回当前写策略与前端所需头名称；同时给出当前请求是否具备写入入口资格。"""
    view = _write_policy_view()
    policy = view["policy"]
    if policy == "local":
        peer = request.client.host if request.client else ""
        view["writable"] = peer in ("127.0.0.1", "::1") and _is_loopback_host(_host_name(request.headers.get("host", "")))
    elif policy == "trusted_proxy":
        view["writable"] = bool(os.environ.get("LONGTERM_WRITE_PASSWORD", "").strip()) and _proxy_verified(request)
    else:
        view["writable"] = False
    return view


@router.post("/api/longterm/write_session")
def api_longterm_write_session(request: Request):
    """用独立写口令换取短期写会话租约（仅可信代理模式）；其它模式 403。"""
    return _issue_write_session(request)


@router.get("/api/longterm/overview")
@router.get("/api/longterm")
def api_longterm_overview():
    """长期持有参考台总览：只读本地库与缓存，一次返回页面全部数据。"""
    result = get_overview()
    _record_overview(result)
    return result


@router.get("/api/longterm/refresh/status")
def api_longterm_refresh_status():
    """刷新任务状态：优先返回本进程正在运行的任务状态，否则读 data/longterm_refresh_status.json。"""
    cache_mtime = refresh_mod.cache_mtime_iso()
    with _refresh_lock:
        if _refresh_state["running"]:
            return {
                "running": True, "started_at": _refresh_state["started_at"], "finished_at": None,
                "ok": None, "message": _refresh_state["message"], "cache_mtime": cache_mtime,
                "partial": False, "cache_written": False, "errors_count": 0,
            }
        inproc = dict(_refresh_state)
    file_state = refresh_mod.read_status_file()
    if inproc.get("finished_at") and (not file_state or (file_state.get("finished_at") or "") <= inproc["finished_at"]):
        state = inproc
    elif file_state:
        state = file_state
    else:
        state = {"running": False, "started_at": None, "finished_at": None, "ok": None, "message": "尚未刷新", "cache_mtime": None}
    running = bool(state.get("running"))
    ok_value = state.get("ok")
    message = state.get("message") or ""
    # 状态文件写着 running 但文件锁已不存在（且本进程没有在跑）→ 上次刷新进程异常退出，不无限显示「刷新中」
    if running and not os.path.exists(getattr(refresh_mod, "LOCK_PATH_REF", None) or refresh_mod.LOCK_PATH):
        running = False
        ok_value = False
        message = "上次刷新未正常结束（旧缓存保留），请重新刷新"
    return {
        "running": running,
        "started_at": state.get("started_at"),
        "finished_at": state.get("finished_at"),
        "ok": ok_value,
        "message": message,
        "cache_mtime": cache_mtime,
        # REVIEW_FIX_SPEC §4.4：补齐部分失败/缓存写入/失败计数语义；旧状态文件缺字段按 false/0 容错
        "partial": bool(state.get("partial", False)),
        "cache_written": bool(state.get("cache_written", False)),
        "errors_count": int(state.get("errors_count") or 0),
    }


def _editable_resolution(cfg_state: dict) -> list[dict]:
    """逐码只读派生「自动解析结果」：来自解析缓存/本地库，绝不回写配置草稿（REVIEW_FIX2_SPEC §1.1）。"""
    cache, _ = _read_market_cache()
    local, _ = _load_local_safe()
    out: list[dict] = []
    for f in cfg_state["config"]["funds"]:
        code = f["code"]
        cf = ((cache or {}).get("funds") or {}).get(code) or {}
        lf = (local.get("etf_basic") or {}).get(code) or {}
        m = resolve_fund_mapping({"code": code}, cf, code, lf.get("index_name"), local.get("index_map") or {})
        out.append({
            "code": code, "index": m["index"], "index_code": m["index_code"], "source": m["index_source"],
            "status": m["status"], "mapping_mode": m["mapping_mode"],
        })
    return out


@router.get("/api/longterm/config")
def api_longterm_config_get():
    """返回可编辑的当前 config/funds.json（剥除未知字段）、支持指数列表与配置修订号。"""
    if not os.path.exists(CONFIG_PATH):
        clean = {"version": 1, "funds": []}
        revision = MISSING_CONFIG_REVISION
        resolution: list[dict] = []
    else:
        try:
            with open(CONFIG_PATH, "rb") as fh:
                data = fh.read()
            raw = json.loads(data.decode("utf-8"))
            revision = config_revision_of(data)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"config/funds.json 语法错误：第 {exc.lineno} 行第 {exc.colno} 列（{exc.msg}）",
            )
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"读取基金配置失败：{exc}")
        try:
            clean = sanitize_config_for_storage(raw)
        except ConfigError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        resolution = _editable_resolution({"config": validate_config(raw)})
    indexes = [{"name": name, "code": code} for name, code in index_registry.INDEX_MAP.items()]
    return JSONResponse(
        content={"config": clean, "config_revision": revision, "indexes": indexes,
                 "resolution": resolution, "path": CONFIG_REL},
        headers={"ETag": f'"{revision}"', "Cache-Control": "no-store"},
    )


@router.put("/api/longterm/config")
def api_longterm_config_save(request: Request, payload: dict = Body(...)):
    """保存页面编辑的持仓配置：必须带 config_revision 或 If-Match，冲突 409 并携带最新版本。"""
    # 期望版本可来自 JSON 字段或 If-Match；两处同时出现且不一致一律 409，不猜
    body_rev = payload.get("config_revision") if isinstance(payload, dict) else None
    header_rev = request.headers.get("if-match")
    if header_rev is not None and header_rev.strip() != "*":
        header_rev = _strip_etag(header_rev)
    else:
        header_rev = None
    if body_rev is not None and not isinstance(body_rev, str):
        revision, latest = _latest_config_snapshot()
        raise ConfigHTTPError(409, "CONFIG_REVISION_REQUIRED", "config_revision 必须是非空字符串，请重新读取配置版本。",
                              reason="missing", revision=revision, latest=latest)
    if body_rev is not None and header_rev is not None and body_rev != header_rev:
        revision, latest = _latest_config_snapshot()
        raise ConfigHTTPError(409, "CONFIG_REVISION_CONFLICT", "请求体 config_revision 与 If-Match 不一致，请确认草稿基于的配置版本。",
                              reason="mismatch", revision=revision, latest=latest)
    expected = body_rev or header_rev
    body = {k: v for k, v in payload.items() if k != "config_revision"} if isinstance(payload, dict) else payload
    if "config" in body and isinstance(body.get("config"), dict) and "funds" in body["config"]:
        # 允许直接回传 GET 响应形状 {config:{...}, config_revision}；只应用 config 部分
        body = body["config"]
    try:
        saved = save_editable_config(body, expected_revision=expected)
    except ConfigError as exc:
        raise ConfigHTTPError(422, "CONFIG_VALIDATION_FAILED", str(exc))
    except ConfigRevisionError as exc:
        indexes = [{"name": name, "code": code} for name, code in index_registry.INDEX_MAP.items()]
        return JSONResponse(status_code=409, content={
            "detail": exc.message, "error": {"code": exc.code}, "reason": exc.reason or exc.code,
            "config_revision": exc.revision, "config": exc.latest, "indexes": indexes, "path": CONFIG_REL,
        })
    revision = saved["config_revision"]
    return JSONResponse(
        content={"ok": True, "config": saved["config"], "config_revision": revision, "path": CONFIG_REL,
                 "message": "持仓配置已保存"},
        headers={"ETag": f'"{revision}"', "Cache-Control": "no-store"},
    )


@router.get("/api/longterm/fund_lookup")
def api_longterm_fund_lookup(code: str):
    """按 6 位基金代码查询 F10 名称/类型，并尝试归一跟踪指数（页面添加基金用）。"""
    code = code.strip()
    if not re.fullmatch(r"\d{6}", code):
        raise HTTPException(status_code=400, detail="基金代码必须是 6 位数字")
    try:
        basic = fetch_fund_basic(code)
    except SourceError as exc:
        raise HTTPException(status_code=502, detail=f"查询基金 {code} 失败：{exc}（请稍后重试）")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"查询基金 {code} 失败：{exc}")
    name = basic.get("name")
    fund_type = basic.get("type")
    if not (isinstance(name, str) and name.strip() and isinstance(fund_type, str)
            and fund_type.strip() and fund_type.strip() != "unknown"):
        raise HTTPException(status_code=404, detail=f"未找到 {code} 的有效基金简称/类型，请确认基金代码")
    raw_index = basic.get("tracked_index_raw")
    resolved = resolve_index_text(raw_index) if isinstance(raw_index, str) and raw_index else None
    is_index = "指数型-股票" in fund_type
    return {
        "code": code,
        "name": name.strip(),
        "type": fund_type.strip(),
        "tracked_index_raw": raw_index,
        "kind": "index" if is_index else "active",
        "index": resolved[0] if (is_index and resolved) else None,
        "index_code": resolved[1] if (is_index and resolved) else None,
    }


@router.post("/api/longterm/refresh")
def api_longterm_refresh():
    """启动后台刷新（与 CLI 同一实现）；已有刷新在跑时返回 started=false，不报错。"""
    with _refresh_lock:
        if _refresh_state["running"]:
            return {"ok": True, "started": False, "message": "已有刷新任务在运行", "status_url": "/api/longterm/refresh/status"}
        lock_fd = refresh_mod.acquire_file_lock()
        if lock_fd is None:
            return {"ok": True, "started": False, "message": "已有刷新任务在运行", "status_url": "/api/longterm/refresh/status"}
        _refresh_state.update(running=True, started_at=_now_iso(), finished_at=None, ok=None,
                              partial=False, cache_written=False, errors_count=0,
                              message="正在刷新长期持有数据（基金元数据 / 估值 / 成分 / 持仓）…")
    try:
        threading.Thread(target=_run_refresh_bg, args=(lock_fd,), daemon=True, name="longterm-refresh").start()
    except Exception as exc:  # noqa: BLE001 - 线程启动失败需释放锁并复位状态，返回 500
        refresh_mod.release_file_lock(lock_fd)
        with _refresh_lock:
            _refresh_state.update(running=False, finished_at=_now_iso(), ok=False, partial=False,
                                  cache_written=False, errors_count=0, message=f"刷新任务启动失败：{exc}")
        raise HTTPException(status_code=500, detail=f"刷新任务启动失败：{exc}")
    return {
        "ok": True, "started": True,
        "message": "正在刷新长期持有数据（基金元数据 / 估值 / 成分 / 持仓）…",
        "status_url": "/api/longterm/refresh/status",
    }


def _run_refresh_bg(lock_fd: int) -> None:
    """后台线程入口：执行刷新并在结束后更新进程内状态（文件状态由 refresh 模块写）。"""
    try:
        status = refresh_mod.run_refresh(lock_fd=lock_fd)
    except Exception as exc:  # noqa: BLE001
        status = {"running": False, "ok": False, "finished_at": _now_iso(), "message": f"刷新失败：{exc}（旧缓存保留）"}
    with _refresh_lock:
        _refresh_state.update(
            running=False, finished_at=status.get("finished_at") or _now_iso(),
            ok=status.get("ok"), message=status.get("message") or "",
            partial=bool(status.get("partial", False)),
            cache_written=bool(status.get("cache_written", False)),
            errors_count=int(status.get("errors_count") or 0),
        )
    clear_overview_cache()
    # 只记录真正写入了新缓存且没有致命失败的轮次；partial 仍明确标记。
    if status.get("cache_written") is True:
        capture_overview()
