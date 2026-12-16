"""长期持有参考台后端：配置校验、指标计算与只读 API。

职责：
- 读取运行期配置 config/funds.json（每次请求按 mtime 感知变化），只做校验与归一化；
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
import json
import math
import os
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException

from ingest import longterm_refresh as refresh_mod
from ingest.longterm_sources import validate_fund_holdings
from server.db import DB_PATH, connect

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_REL = "config/funds.json"
CONFIG_PATH = os.path.join(ROOT, "config", "funds.json")
MARKET_CACHE_PATH = os.path.join(ROOT, "data", "longterm_market.json")
QUANT_CONFIG_PATH = os.path.join(ROOT, "quant", "config.json")

TZ = timezone(timedelta(hours=8))
DISCLAIMER = "本页仅基于公开数据做事实监测与用户自设规则提示，不构成投资建议，也不代表任何机构持仓或交易确认。"
OVERVIEW_TTL_SECONDS = 30

router = APIRouter()

# ---------------------------------------------------------------------------
# 静态指数表：规范名 → 指数代码（含基准上证综指，用于目标权重 key 识别与基准计算）
# 说明：这是项目自定的展示分组，不是中证/国证官方风格分类，也不复用 /api/review 的两分层。
# ---------------------------------------------------------------------------
INDEX_REGISTRY: dict[str, str] = {
    "沪深300": "000300",
    "上证50": "000016",
    "中证500": "000905",
    "中证1000": "000852",
    "中证A500": "000510",
    "科创50": "000688",
    "创业板指": "399006",
    "科创100": "000698",
    "创业板50": "399673",
    "上证180": "000010",
    "上证180金融": "000018",
    "深证100": "399330",
    "中证800": "000906",
    "上证综指": "000001",
}
CODE_TO_NAME: dict[str, str] = {v: k for k, v in INDEX_REGISTRY.items()}

INDEX_STYLE: dict[str, str] = {
    "沪深300": "大盘", "上证50": "大盘", "上证180": "大盘", "上证180金融": "大盘",
    "中证800": "大盘", "中证A500": "大盘", "深证100": "大盘",
    "中证500": "中小盘", "中证1000": "中小盘",
    "科创50": "成长", "科创100": "成长", "创业板指": "成长", "创业板50": "成长",
}
STYLE_ORDER = ("大盘", "中小盘", "成长", "未分类")

# F10「跟踪标的」原始文本 → 规范指数名（实测样本见规格 §1.3）
_ALIAS_PAIRS: list[tuple[str, str]] = [
    ("沪深300指数", "沪深300"), ("上证50指数", "上证50"), ("中证500指数", "中证500"),
    ("中证1000指数", "中证1000"), ("中证A500指数", "中证A500"),
    ("上证科创板50成份指数", "科创50"), ("上证科创板50成分指数", "科创50"), ("科创板50指数", "科创50"),
    ("创业板指数(价格)", "创业板指"), ("创业板指数（价格）", "创业板指"), ("创业板指数", "创业板指"),
    ("上证科创板100指数", "科创100"), ("科创板100指数", "科创100"),
    ("创业板50指数", "创业板50"), ("上证180指数", "上证180"), ("上证180金融股指数", "上证180金融"),
    ("深证100指数(价格)", "深证100"), ("深证100指数（价格）", "深证100"), ("深证100指数", "深证100"),
    ("中证800指数", "中证800"), ("上证综指", "上证综指"), ("上证指数", "上证综指"),
]
ALIAS_TO_INDEX: dict[str, str] = dict(_ALIAS_PAIRS)
# 关键词包含匹配：按关键词长度降序，保证「上证180金融」先于「上证180」、「创业板50」先于「创业板」
_KEYWORDS: list[tuple[str, str]] = sorted(
    [(k, v) for k, v in _ALIAS_PAIRS]
    + [(name, name) for name in INDEX_REGISTRY]
    + [("A500", "中证A500"), ("科创板50", "科创50"), ("科创板100", "科创100")],
    key=lambda kv: -len(kv[0]),
)

# 估值快照里的指数名称 → 指数代码（中证官网快照含上证指数、上证380、红利指数等非持仓名称）
NAME_TO_CODE: dict[str, str] = dict(INDEX_REGISTRY)
NAME_TO_CODE.update({"上证指数": "000001"})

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

def resolve_index_text(text: str | None) -> tuple[str, str] | None:
    """把跟踪标的文本归一为 (规范指数名, 指数代码)。

    先查精确别名/规范名；未命中再用关键词最长优先的包含匹配；仍不命中返回 None
    （调用方保留原文并标 unresolved，绝不猜一个代码）。
    """
    if not text or not isinstance(text, str):
        return None
    t = text.strip()
    if t in INDEX_REGISTRY:
        return t, INDEX_REGISTRY[t]
    if t in ALIAS_TO_INDEX:
        name = ALIAS_TO_INDEX[t]
        return name, INDEX_REGISTRY[name]
    for keyword, name in _KEYWORDS:
        if keyword in t:
            return name, INDEX_REGISTRY[name]
    return None


def _resolve_target_key(key: str) -> tuple[str, str] | None:
    """policy.targets 的 key：内置规范指数名或 6 位指数代码 → (规范名, 代码)。"""
    if key in INDEX_REGISTRY:
        return key, INDEX_REGISTRY[key]
    if key in CODE_TO_NAME:
        return CODE_TO_NAME[key], key
    return None


def validate_config(raw) -> dict:
    """校验并归一化 funds.json 内容；任何不合法都抛 ConfigError（中文原因）。

    返回 {"version", "funds":[{code,name,index,index_code,weight}], "policy":{...}, "weight_mode"}。
    """
    if not isinstance(raw, dict):
        raise ConfigError("配置根节点必须是 JSON 对象")
    if "version" in raw and raw["version"] is not None:
        if isinstance(raw["version"], bool) or raw["version"] != 1:
            raise ConfigError("version 若出现必须等于 1")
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

    # policy：组合级用户自设规则（全部可选；未配置时只返回未设置状态）
    policy = {"targets": [], "deviation_pp": None, "drawdown_review_pct": None, "configured": False}
    policy_raw = raw.get("policy")
    if policy_raw is not None:
        if not isinstance(policy_raw, dict):
            raise ConfigError("policy 必须是对象")
        targets_raw = policy_raw.get("targets")
        targets: list[dict] = []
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
                targets.append({"key": key, "index": name, "index_code": code, "raw": float(val)})
                raw_sum += float(val)
            # 目标权重按所给 key 归一化到合计 100%
            for t in targets:
                t["target_weight_pct"] = round(100.0 * t.pop("raw") / raw_sum, 2)
        dev = policy_raw.get("deviation_pp")
        if dev is not None and not _is_pos(dev):
            raise ConfigError("policy.deviation_pp 若提供必须是有限正数（单位 pp）")
        dd = policy_raw.get("drawdown_review_pct")
        if dd is not None and not (_is_pos(dd) and dd <= 100):
            raise ConfigError("policy.drawdown_review_pct 若提供必须是有限正数且不超过 100（单位 %）")
        policy["targets"] = targets
        policy["deviation_pp"] = float(dev) if dev is not None else None
        policy["drawdown_review_pct"] = float(dd) if dd is not None else None
        policy["configured"] = bool(targets or dev is not None or dd is not None)

    return {"version": 1, "funds": funds, "policy": policy, "weight_mode": weight_mode}


def load_config_file(path: str | None = None) -> dict:
    """读取并校验配置文件。

    返回 {"present": bool, "config": 归一化配置或 None, "empty": bool}；
    文件不存在不算错误（空配置引导）；JSON 语法/结构错误抛 ConfigError。
    """
    path = path or CONFIG_PATH
    if not os.path.exists(path):
        return {"present": False, "config": None, "empty": True}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"JSON 语法错误：第 {exc.lineno} 行第 {exc.colno} 列（{exc.msg}）")
    except OSError as exc:
        raise ConfigError(f"读取失败：{exc}")
    cfg = validate_config(raw)
    return {"present": True, "config": cfg, "empty": not cfg["funds"]}


# ---------------------------------------------------------------------------
# 基金 → 指数解析
# ---------------------------------------------------------------------------

def resolve_tracking(cfg_fund: dict, cache_fund: dict | None, local_index_name: str | None = None,
                     index_map: dict | None = None) -> tuple[str | None, str | None, str]:
    """逐字段解析基金跟踪指数，返回 (指数名, 指数代码, 来源)。

    优先级：配置 index_code/index → 缓存 F10（tracked_index_raw 归一）→ 本地 etf_basic.index_name
    + meta.index_map → 未识别。来源取值 config / auto / local_db / unresolved。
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


def _resolve_funds(cfg: dict, cache: dict | None, local: dict) -> list[dict]:
    """逐条解析基金元数据（名称/类型/指数/风格/权重/状态），无效条目不阻塞其他条目。"""
    funds_cfg = cfg["funds"]
    weight_mode = cfg["weight_mode"]
    cache_funds = (cache or {}).get("funds") or {}
    basic = local.get("etf_basic") or {}
    index_map = local.get("index_map") or {}
    raw_weights = [float(f["weight"]) if weight_mode == "explicit" else 1.0 for f in funds_cfg]
    wsum = sum(raw_weights) or 1.0
    out: list[dict] = []
    for f, w in zip(funds_cfg, raw_weights):
        code = f["code"]
        cf = cache_funds.get(code) or {}
        lf = basic.get(code) or {}
        warnings: list[dict] = []
        # 名称：配置 name → 缓存 F10 → 本地 etf_basic.name → 代码本身
        if f.get("name"):
            name, name_source = f["name"], "config"
        elif cf.get("name"):
            name, name_source = str(cf["name"]), "eastmoney_f10"
        elif lf.get("name"):
            name, name_source = str(lf["name"]), "local_db"
        else:
            name, name_source = code, "code_fallback"
        # 元数据可信度（t9 修复 F4）：F10 元数据必须以解析到有效基金简称为前提。
        # 只有类型、没有简称的缓存（如无效代码 999999 的页面会返回「货币型」）不可信 → 按类型未知（unknown）处理，
        # 走 degraded（指数未识别、排除聚合）而不是被标成确定类型的 unsupported；
        # 有有效简称的真实非指数基金（如货币基金、主动基金）仍按已知类型判断（默认 unsupported）。
        cache_name = str(cf.get("name") or "").strip()
        metadata_valid = bool(cache_name)
        fund_type = str(cf.get("type") or "unknown") if metadata_valid else "unknown"
        index, index_code, index_source = resolve_tracking(f, cf, lf.get("index_name"), index_map)
        style = INDEX_STYLE.get(index, "未分类") if index else "未分类"

        # 类型兼容性（t5 修订：用户买的是场外相关基金，不能只认场内 ETF）
        # - 「指数型-股票」：场内 ETF、场外 ETF 联接、普通场外指数、LOF、指数增强一律视为指数基金，
        #   按跟踪指数口径（mapping_mode="tracked_index"）参与暴露/重叠/估值/回撤/资金面/纪律聚合；
        #   不再因名称含「联接/LOF/增强」或不是 ETF 而排除。
        # - 非指数型（股票型/混合型/债券型/货币型等主动基金）：默认 unsupported；
        #   仅当配置显式填写 index/index_code 且能归一为已支持指数时，作为「参考指数代理」
        #   （mapping_mode="manual_proxy"）纳入，并给 REFERENCE_INDEX_PROXY 警告说明不代表真实持仓穿透。
        # - 类型未知（元数据缓存缺失）：沿用旧逻辑，解析出指数即参与并标 degraded。
        manual_override = bool(f.get("index") or f.get("index_code"))
        supported_index = bool(index_code and index_code in CODE_TO_NAME)
        if not metadata_valid or fund_type == "unknown":
            known_type = False
            index_fund = False
            supported = True  # 元数据缺失/类型未知：不直接判 unsupported，仍尝试按解析出的指数参与（指数未识别则 degraded、排除聚合）
        else:
            known_type = True
            index_fund = "指数型-股票" in fund_type
            supported = index_fund or (manual_override and supported_index)

        # 映射模式：tracked_index（按跟踪指数）/ manual_proxy（主动基金按配置参考指数代理）/ null（不参与）
        mapping_mode = None
        if supported and index_code is not None:
            if index_fund:
                mapping_mode = "tracked_index"
            elif manual_override and supported_index:
                mapping_mode = "manual_proxy"
            elif not known_type:
                mapping_mode = "tracked_index"

        if not supported:
            status = "unsupported"
            if known_type:
                if manual_override and not supported_index:
                    warnings.append(_warn(
                        "PROXY_INDEX_UNSUPPORTED", "warn", f"fund:{code}",
                        f"{code} 手动指定的参考指数（{index or index_code or '未识别'}）不在已支持指数映射内，仍按不支持处理。",
                    ))
                warnings.append(_warn(
                    "FUND_TYPE_UNSUPPORTED", "warn", f"fund:{code}",
                    f"{code} 为「{fund_type}」非指数型基金（名称「{name}」），默认不计入暴露/估值/风险/资金面聚合；"
                    "如需按参考指数代理，可在配置中显式填写 index 或 index_code。",
                ))
        elif index_code is None or not known_type:
            status = "degraded"
        else:
            status = "ok"

        # 中性口径说明：场外 ETF 联接 / 普通指数 / 指数增强 / LOF 按跟踪指数代理，不是真实持仓穿透或净值
        if supported and index_fund and index_code is not None and not (("ETF" in name) and ("联接" not in name)):
            warnings.append(_warn(
                "INDEX_FUND_PROXY_CALIBER", "info", f"fund:{code}",
                f"{code}（{name}）按跟踪指数「{index}」（{index_code}）作为代理口径；ETF联接/场外指数/指数增强/LOF "
                "按跟踪指数代理，非真实持仓穿透，也不代表基金净值。",
            ))
        # 主动基金手动参考指数代理：明确映射模式，避免被误读为真实持仓穿透
        if supported and mapping_mode == "manual_proxy":
            warnings.append(_warn(
                "REFERENCE_INDEX_PROXY", "warn", f"fund:{code}",
                f"{code} 为「{fund_type}」非指数型基金，已按配置的参考指数「{index}」（{index_code}）作为代理口径"
                "（manual_proxy）纳入暴露/估值/回撤/纪律；这是参考指数代理，不代表基金真实持仓穿透或净值。",
            ))

        if not cf:
            if lf:
                warnings.append(_warn(
                    "METADATA_FALLBACK_LOCAL", "info", f"fund:{code}",
                    f"缓存中暂无 {code} 元数据，名称/跟踪指数已回退本地监测池。",
                ))
            else:
                warnings.append(_warn(
                    "METADATA_MISSING", "warn", f"fund:{code}",
                    "元数据缓存缺失，请刷新长期数据或在配置中手动填写名称/指数。",
                ))
        elif not metadata_valid:
            # 有缓存条目但没有有效基金简称（如无效代码/页面改版）：类型不可信，已按 unknown/degraded 处理
            warnings.append(_warn(
                "METADATA_MISSING", "warn", f"fund:{code}",
                "缓存元数据缺少有效基金简称（类型不可信，已按未知类型处理）；请刷新长期数据或在配置中手动填写名称/指数。",
            ))
        if index_code is None and supported:
            warnings.append(_warn(
                "INDEX_UNRESOLVED", "warn", f"fund:{code}",
                f"{code} 跟踪指数未识别，已归入未识别权重；可在配置中手动填写 index/index_code。",
            ))
        out.append({
            "code": code, "name": name, "type": fund_type, "supported": bool(supported), "status": status,
            # mapping_mode：tracked_index（按跟踪指数口径）/ manual_proxy（主动基金按配置参考指数代理）/ null（未参与）
            "mapping_mode": mapping_mode,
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
    """已解析且支持参与聚合的指数暴露（按指数合并，按权重降序、代码升序）。"""
    groups: dict[str, dict] = {}
    for f in funds:
        if not (f["supported"] and f["index_code"]):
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


def config_fingerprint(funds_meta: list[dict]) -> str:
    """缓存指纹：排序后的「基金代码 + 解析指数代码」做 sha256。

    刷新侧与读取侧共用同一实现；新增代码/指数变化后指纹不一致 → CACHE_CONFIG_MISMATCH。
    """
    parts = sorted(f"{f.get('code')}:{f.get('index_code') or ''}" for f in funds_meta)
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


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

    fund_hhi = round(sum(f["_frac"] ** 2 for f in funds), 4)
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
        }
    else:
        concentration = {
            "basis": "resolved_index_exposure", "status": "unavailable",
            "index_hhi": None, "effective_n": None, "top1_index_pct": None,
            "top3_index_pct": None, "top3_indices": [], "fund_hhi": fund_hhi, "coverage_pct": 0.0,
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
        if not (f["supported"] and f["index_code"]):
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
            "missing": missing, "warnings": warnings,
        })

    summary = {
        "valuation_as_of": _norm_date(cs_val.get("as_of")) or _norm_date(dj.get("as_of")),
        "treasury_10y_pct": round(y10, 4) if y10 is not None else None,
        "treasury_as_of": y10_date,
    }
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
                     snapshot_dates: list[str], flags_by_day: dict[str, dict]) -> tuple[dict, list[dict]]:
    """阶段资金面 · 场内 ETF 指数代理口径（t8），与直接口径 configured_funds 并列、互不覆盖。

    规则：
    - 取 supported 基金映射到的 distinct 指数（tracked_index 与 manual_proxy 均计入；未识别/unsupported 不计）；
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
        """etf_basic.index_name → 规范指数代码（先查 meta.index_map，再用别名表兜底）。"""
        name = info.get("index_name")
        if not name:
            return None
        code = index_map.get(name)
        if isinstance(code, str) and re.fullmatch(r"\d{6}", code):
            return code
        res = resolve_index_text(name)
        return res[1] if res else None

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
    proxy_with_latest = 0
    if len(snapshot_dates) >= 2:
        last_two = snapshot_dates[-2:]
        proxy_with_latest = sum(
            1 for c in union_codes
            if shares.get(c, {}).get(last_two[0]) is not None and shares.get(c, {}).get(last_two[1]) is not None
        )

    # ---- 2) 逐快照区间计算代理 ETF 合计净申赎（与直接口径同一套 span / 可信度规则）----
    daily: list[dict] = []
    bridged: list[dict] = []
    ctx: dict[str, dict] = {}
    # 没有任何代理 ETF（未支持基金/无跟踪指数/监测池无对应 ETF）时不给单日/跨期条目，整体 unavailable
    for i in (range(1, len(snapshot_dates)) if proxy_total > 0 else []):
        prev, day = snapshot_dates[i - 1], snapshot_dates[i]
        span = _span_days(calendar, prev, day)
        flags = flags_by_day.get(day) or _trust_for_pair(shares, list(basic.keys()), prev, day)
        covered = 0
        etf_flows: dict[str, float] = {}
        for c in union_codes:
            a = shares.get(c, {}).get(prev)
            b = shares.get(c, {}).get(day)
            cl = closes.get(c, {}).get(day)
            if a is not None and b is not None and cl is not None:
                covered += 1
                etf_flows[c] = (b - a) * cl / 1e8
        complete = proxy_total > 0 and covered == proxy_total
        trusted = proxy_total > 0 and all(flags.get("sh" if c.startswith("5") else "sz") == "ok" for c in union_codes)
        if span == 1:
            valid = complete and trusted
            net = round(sum(etf_flows.values()), 2) if valid else None
            status = "ok" if valid else ("stale" if complete and not trusted else "partial")
            is_topup = bool(
                valid and net is not None and threshold is not None
                and net > threshold and not _excluded_day(day, excluded_periods)
            )
            entry = {
                "trade_date": day, "net_flow_yi": net, "span_days": 1,
                "covered_funds": covered, "total_funds": proxy_total,
                "complete": complete, "trusted": bool(trusted), "is_topup": is_topup, "status": status,
            }
            daily.append(entry)
            # valid_span：单日区间（span==1）标记，供按指数口径判断；valid 仍表示「合计完整且可信」
            ctx[day] = {"entry": entry, "prev": prev, "flags": flags, "valid": valid, "valid_span": True, "flows": etf_flows}
        else:
            net = round(sum(etf_flows.values()), 2) if complete else None
            bridged.append({
                "from_date": prev, "trade_date": day, "net_flow_yi": net, "span_days": span,
                "covered_funds": covered, "total_funds": proxy_total, "complete": complete,
                "status": "ok" if complete else "partial",
                "note": f"跨 {span} 个交易日的累计差额，不是单日流量，不参与单日/累计/托底判定。",
            })
    valid_days = [e for e in daily if e["net_flow_yi"] is not None]
    valid_total = len(valid_days)

    # ---- 3) 5/20 日累计：窗口内每个交易日都有有效完整单日估算才给数值 ----
    def cumulative(n: int) -> dict:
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

    cum5, cum20 = cumulative(5), cumulative(20)

    # ---- 4) 连续净申购天数 ----
    latest_ok = bool(as_of) and ctx.get(as_of, {}).get("entry", {}).get("net_flow_yi") is not None
    if not latest_ok:
        streak = {"status": "unavailable", "days": None, "from_date": None, "to_date": None}
    else:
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
        streak = {"status": "ok", "days": streak_days, "from_date": from_date, "to_date": as_of}

    # ---- 5) 净申购广度：代理 ETF 层面 + 有完整有效代理数据的跟踪指数层面 ----
    latest_ctx = ctx.get(as_of) if as_of else None
    if latest_ctx and latest_ctx["entry"]["net_flow_yi"] is not None:
        subs = valid_funds = 0
        for c in union_codes:
            a = shares.get(c, {}).get(latest_ctx["prev"])
            b = shares.get(c, {}).get(as_of)
            cl = closes.get(c, {}).get(as_of)
            market = "sh" if c.startswith("5") else "sz"
            if a is not None and b is not None and cl is not None and latest_ctx["flags"].get(market) == "ok":
                valid_funds += 1
                if b > a:
                    subs += 1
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
    if threshold is None:
        topup = {"threshold_yi": None, "threshold_source": "quant/config.json:topup_threshold",
                 "excluded_periods": excluded_periods, "sample_count": 0, "days": [], "note": topup_note}
    else:
        top_days = [{"trade_date": e["trade_date"], "net_flow_yi": e["net_flow_yi"]} for e in daily if e["is_topup"]]
        topup = {"threshold_yi": float(threshold), "threshold_source": "quant/config.json:topup_threshold",
                 "excluded_periods": excluded_periods, "sample_count": len(top_days), "days": top_days, "note": topup_note}

    # ---- 7) 按指数：每指数代理 ETF 的单日 / 5 日 / 20 日估算与状态 ----
    # 说明：单个指数的数值只取决于「该指数自己的代理 ETF 是否齐全、所属市场是否可信」，不因其它指数缺数据而被阻塞；
    # 合计（daily/累计/托底/广度/连续）仍要求全部跟踪指数的代理 ETF 都完整，否则按不完整处理。
    window5 = calendar[-5:] if len(calendar) >= 5 else []
    window20 = calendar[-20:] if len(calendar) >= 20 else []

    def index_flow_raw(day: str, codes: list[str]) -> float | None:
        """某指数代理 ETF 在某个单日区间的合计净申赎（亿元，未舍入）；该指数任一代理 ETF 缺数据或市场不可信返回 None。"""
        c = ctx.get(day)
        if not c or not c["valid_span"] or not codes:
            return None
        flags = c["flags"]
        for x in codes:
            if x not in c["flows"]:
                return None
            if flags.get("sh" if x.startswith("5") else "sz") != "ok":
                return None
        return sum(c["flows"][x] for x in codes)

    def window_sum(window: list[str], n: int, codes: list[str]) -> tuple[float | None, str]:
        """指数代理 ETF 的 N 日累计：窗口内每天该指数代理 ETF 都有效齐全才给数值，否则 null + 状态。"""
        if len(window) != n or not codes:
            return None, "insufficient_history"
        total = 0.0
        ok = True
        stale_hit = False
        for d in window:
            c = ctx.get(d)
            if c is None or not c["valid_span"]:
                ok = False
                continue
            if c["entry"]["status"] == "stale":
                stale_hit = True
            v = index_flow_raw(d, codes)
            if v is None:
                ok = False
            else:
                total += v
        if ok:
            return round(total, 2), "ok"
        return None, ("stale" if stale_hit else "insufficient_history")

    by_index: list[dict] = []
    for row in index_rows:
        codes = row["etf_codes"]
        # 该指数自己的最新有效单日（不依赖其它指数是否完整）
        latest_day = None
        for e in reversed(daily):
            if index_flow_raw(e["trade_date"], codes) is not None:
                latest_day = e["trade_date"]
                break
        latest_val = None
        if latest_day is not None and codes:
            v = index_flow_raw(latest_day, codes)
            if v is not None:
                latest_val = round(v, 2)
        five, five_status = window_sum(window5, 5, codes)
        twenty, twenty_status = window_sum(window20, 20, codes)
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

    if len(snapshot_dates) >= 2:
        latest_flags = flags_by_day.get(snapshot_dates[-1], {"sh": "unknown", "sz": "unknown"})
        trust = {"rule": "same_market_unchanged_ratio_ge_70pct", "markets": latest_flags, "latest_pair": snapshot_dates[-2:]}
    else:
        latest_flags = {"sh": "unknown", "sz": "unknown"}
        trust = {"rule": "same_market_unchanged_ratio_ge_70pct", "markets": latest_flags, "latest_pair": []}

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
    scope_funds = [f for f in funds if f.get("supported") and f.get("index_code")]
    total_funds = len(scope_funds)
    shares = local.get("shares") or {}
    closes = local.get("etf_close") or {}
    calendar = local.get("calendar") or []
    as_of = local.get("as_of")
    basic_codes = list((local.get("etf_basic") or {}).keys())

    # 快照日：仅统计仍在 etf_basic 中的标的（孤儿数据不计）
    snapshot_dates = sorted({d for code in basic_codes for d in shares.get(code, {})})
    snap_count = len(snapshot_dates)

    daily: list[dict] = []
    bridged: list[dict] = []
    daily_ctx: dict[str, dict] = {}
    flags_by_day: dict[str, dict] = {}
    for i in range(1, snap_count):
        prev, day = snapshot_dates[i - 1], snapshot_dates[i]
        span = _span_days(calendar, prev, day)
        flags = _trust_for_pair(shares, basic_codes, prev, day)
        flags_by_day[day] = flags
        covered = 0
        fund_flows: dict[str, float] = {}
        for f in scope_funds:
            code = f["code"]
            s_prev = shares.get(code, {}).get(prev)
            s_day = shares.get(code, {}).get(day)
            close = closes.get(code, {}).get(day)
            if s_prev is not None and s_day is not None and close is not None:
                covered += 1
                fund_flows[code] = (s_day - s_prev) * close / 1e8
        complete = total_funds > 0 and covered == total_funds
        # 所属市场全部 ok 才可信（stale/unknown 都不产生有效单日估算）
        trusted = total_funds > 0 and all(
            flags["sh" if f["code"].startswith("5") else "sz"] == "ok" for f in scope_funds
        )
        if span == 1:
            valid = complete and trusted
            net = round(sum(fund_flows.values()), 2) if valid else None
            status = "ok" if valid else ("stale" if complete and not trusted else "partial")
            is_topup = bool(
                valid and net is not None and threshold is not None
                and net > threshold and not _excluded_day(day, excluded_periods)
            )
            entry = {
                "trade_date": day, "net_flow_yi": net, "span_days": 1,
                "covered_funds": covered, "total_funds": total_funds,
                "complete": complete, "trusted": bool(trusted), "is_topup": is_topup, "status": status,
            }
            daily.append(entry)
            daily_ctx[day] = {"entry": entry, "prev": prev, "flags": flags, "valid": valid}
        else:
            net = round(sum(fund_flows.values()), 2) if complete else None
            bridged.append({
                "from_date": prev, "trade_date": day, "net_flow_yi": net, "span_days": span,
                "covered_funds": covered, "total_funds": total_funds, "complete": complete,
                "status": "ok" if complete else "partial",
                "note": f"跨 {span} 个交易日的累计差额，不是单日流量，不参与单日/累计/托底判定。",
            })

    valid_days = [e for e in daily if e["net_flow_yi"] is not None]
    valid_total = len(valid_days)

    # ---- 5 日 / 20 日累计：窗口内每个交易日都有有效完整单日估算才返回数值 ----
    def cumulative(n: int) -> dict:
        window = calendar[-n:] if len(calendar) >= n else []
        covered_days = sum(1 for d in window if daily_ctx.get(d, {}).get("entry", {}).get("net_flow_yi") is not None)
        if len(window) == n and covered_days == n:
            total = round(sum(daily_ctx[d]["entry"]["net_flow_yi"] for d in window), 2)
            return {
                "status": "ok", "net_flow_yi": total, "window_start": window[0], "window_end": window[-1],
                "required_days": n, "covered_days": n,
            }
        stale_hit = any(daily_ctx.get(d, {}).get("entry", {}).get("status") == "stale" for d in window)
        return {
            "status": "stale" if stale_hit else "insufficient_history", "net_flow_yi": None,
            "window_start": None, "window_end": as_of, "required_days": n,
            "covered_days": covered_days, "observed_total_days": valid_total,
        }

    cum5, cum20 = cumulative(5), cumulative(20)

    # ---- 连续净申购天数：从最新交易日向前逐日检查，遇 ≤0 / 缺口 / 无效日即停 ----
    latest_ok = bool(as_of) and daily_ctx.get(as_of, {}).get("entry", {}).get("net_flow_yi") is not None
    if not latest_ok:
        streak = {"status": "unavailable", "days": None, "from_date": None, "to_date": None}
    else:
        streak_days = 0
        from_date = None
        for d in reversed(calendar):
            if d > as_of:
                continue
            e = daily_ctx.get(d, {}).get("entry")
            if not e or e["net_flow_yi"] is None or e["net_flow_yi"] <= 0:
                break
            streak_days += 1
            from_date = d
        streak = {"status": "ok", "days": streak_days, "from_date": from_date, "to_date": as_of}

    # ---- 净申购广度：最新有效完整单日中份额增加的配置基金占比 ----
    latest_ctx = daily_ctx.get(as_of) if as_of else None
    if latest_ctx and latest_ctx["entry"]["net_flow_yi"] is not None:
        subs = 0
        valid_funds = 0
        for f in scope_funds:
            code = f["code"]
            a = shares.get(code, {}).get(latest_ctx["prev"])
            b = shares.get(code, {}).get(as_of)
            c = closes.get(code, {}).get(as_of)
            market = "sh" if code.startswith("5") else "sz"
            if a is not None and b is not None and c is not None and latest_ctx["flags"].get(market) == "ok":
                valid_funds += 1
                if b > a:
                    subs += 1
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
    if threshold is None:
        topup = {"threshold_yi": None, "threshold_source": "quant/config.json:topup_threshold",
                 "excluded_periods": excluded_periods, "sample_count": 0, "days": [], "note": topup_note}
    else:
        top_days = [{"trade_date": e["trade_date"], "net_flow_yi": e["net_flow_yi"]} for e in daily if e["is_topup"]]
        topup = {"threshold_yi": float(threshold), "threshold_source": "quant/config.json:topup_threshold",
                 "excluded_periods": excluded_periods, "sample_count": len(top_days), "days": top_days, "note": topup_note}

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
        if latest_day is not None and fs:
            vals = [fund_flow_on(latest_day, fc) for fc in fs]
            if all(v is not None for v in vals):
                latest_val = round(sum(vals), 2)
        five = None
        five_status = "insufficient_history"
        if len(window5) == 5 and fs:
            vals5: list[float] = []
            ok5 = True
            stale_hit = False
            for d in window5:
                ctx = daily_ctx.get(d)
                if ctx is None or not ctx["valid"]:
                    ok5 = False
                    if ctx and ctx["entry"]["status"] == "stale":
                        stale_hit = True
                    continue
                for fc in fs:
                    v = fund_flow_on(d, fc)
                    if v is None:
                        ok5 = False
                    else:
                        vals5.append(v)
            if ok5:
                five = round(sum(vals5), 2)
                five_status = "ok"
            elif stale_hit:
                five_status = "stale"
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
        notice = (
            f"份额快照样本仅自 {snapshot_dates[0]} 至 {snapshot_dates[-1]}"
            f"（{snap_count} 个快照日、{len(daily)} 个相邻单日区间）"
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
        "required_for_20d": 20, "short_sample": short_sample, "notice": notice,
    }

    missing_share = [f["code"] for f in scope_funds if not shares.get(f["code"])]
    with_share = sum(1 for f in scope_funds if shares.get(f["code"]))
    with_latest = 0
    if snap_count >= 2:
        last_two = snapshot_dates[-2:]
        with_latest = sum(
            1 for f in scope_funds
            if shares.get(f["code"], {}).get(last_two[0]) is not None
            and shares.get(f["code"], {}).get(last_two[1]) is not None
        )
    coverage = {"configured": total_funds, "with_share_series": with_share, "with_latest_interval": with_latest, "missing": missing_share}

    if snap_count >= 2:
        latest_flags = flags_by_day.get(snapshot_dates[-1], {"sh": "unknown", "sz": "unknown"})
        trust = {"rule": "same_market_unchanged_ratio_ge_70pct", "markets": latest_flags, "latest_pair": snapshot_dates[-2:]}
    else:
        latest_flags = {"sh": "unknown", "sz": "unknown"}
        trust = {"rule": "same_market_unchanged_ratio_ge_70pct", "markets": latest_flags, "latest_pair": []}

    # ---- 顶部 warnings ----
    if short_sample:
        warnings.append(_warn("SHARE_SAMPLE_SHORT", "warn", "flows", notice))
    if bridged:
        warnings.append(_warn(
            "SHARE_GAP_BRIDGED", "info", "flows",
            f"存在 {len(bridged)} 个跨期快照区间（" + "、".join(f"{b['from_date']}→{b['trade_date']}" for b in bridged) + "），仅作区间累计差额展示，不参与单日/累计/托底判定。",
        ))
    incomplete_days = [e["trade_date"] for e in daily if e["status"] == "partial"]
    if missing_share or incomplete_days:
        msg = f"配置基金份额覆盖不全：已覆盖 {with_latest}/{total_funds} 只"
        if missing_share:
            msg += "；无份额数据：" + "、".join(missing_share)
        if incomplete_days:
            msg += f"；{len(incomplete_days)} 个单日区间覆盖不完整"
        msg += "；不完整合计不进入累计、托底判定与广度。"
        warnings.append(_warn("SHARE_COVERAGE_PARTIAL", "warn", "flows", msg))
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
    return flows, warnings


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
        if not (f["supported"] and f["index_code"]):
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
            "policy": {"configured": False, "targets": [], "deviation_pp": None, "drawdown_review_pct": None},
        },
        "meta": {"local_db_latest_trade_date": as_of},
        "funds": [], "exposure": None, "overlap": None, "valuation": [], "risk": None, "flows": None, "discipline": [],
    }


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
        return _empty_overview(generated_at, as_of, bool(cfg_state["present"]), warnings)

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
    fingerprint = config_fingerprint([
        {"code": f["code"], "index_code": resolve_tracking(f, cache_funds.get(f["code"]) or {}, None, None)[1]}
        for f in cfg["funds"]
    ])
    config_match = bool(cache is not None and cache.get("config_fingerprint") == fingerprint)
    market_cache_meta = {
        "present": cache is not None, "fetched_at": (cache or {}).get("fetched_at"),
        "age_seconds": age_seconds, "stale": stale, "config_match": config_match,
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
                "配置已变更，部分新代码/指数暂无缓存，请刷新长期数据。",
            ))

    # ---- 逐模块计算 ----
    funds = _resolve_funds(cfg, cache, local)
    exposure = _build_exposure(funds, cfg)
    overlap = _build_overlap(funds, cache)
    valuation, val_summary = _build_valuation(funds, cache, as_of)
    risk = _build_risk(funds, local)
    threshold, excluded, quant_err = _load_quant_config()
    flows, flow_warnings = _build_flows(funds, local, threshold, excluded)
    discipline = _build_discipline(funds, exposure, risk, policy)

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
            "policy": {
                "configured": policy["configured"], "targets": policy["targets"],
                "deviation_pp": policy["deviation_pp"], "drawdown_review_pct": policy["drawdown_review_pct"],
            },
        },
        "meta": meta,
        "funds": _public_funds(funds),
        "exposure": exposure, "overlap": overlap, "valuation": valuation,
        "risk": risk, "flows": flows, "discipline": discipline,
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


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------

# 进程内刷新状态（与文件状态合并，供 status 路由读取）
_refresh_lock = threading.Lock()
_refresh_state: dict = {"running": False, "started_at": None, "finished_at": None, "ok": None, "message": ""}


@router.get("/api/longterm/overview")
@router.get("/api/longterm")
def api_longterm_overview():
    """长期持有参考台总览：只读本地库与缓存，一次返回页面全部数据。"""
    return get_overview()


@router.get("/api/longterm/refresh/status")
def api_longterm_refresh_status():
    """刷新任务状态：优先返回本进程正在运行的任务状态，否则读 data/longterm_refresh_status.json。"""
    cache_mtime = refresh_mod.cache_mtime_iso()
    with _refresh_lock:
        if _refresh_state["running"]:
            return {
                "running": True, "started_at": _refresh_state["started_at"], "finished_at": None,
                "ok": None, "message": _refresh_state["message"], "cache_mtime": cache_mtime,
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
    if running and not os.path.exists(refresh_mod.LOCK_PATH):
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
                              message="正在刷新长期持有数据（基金元数据 / 估值 / 成分 / 持仓）…")
    try:
        threading.Thread(target=_run_refresh_bg, args=(lock_fd,), daemon=True, name="longterm-refresh").start()
    except Exception as exc:  # noqa: BLE001 - 线程启动失败需释放锁并复位状态，返回 500
        refresh_mod.release_file_lock(lock_fd)
        with _refresh_lock:
            _refresh_state.update(running=False, finished_at=_now_iso(), ok=False, message=f"刷新任务启动失败：{exc}")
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
        )
    clear_overview_cache()
