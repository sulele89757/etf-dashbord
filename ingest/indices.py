"""指数注册表与别名解析的单一规范源（canonical）。

职责：
- 维护监测/长期台支持的规范指数名 ↔ 指数代码（`INDEX_MAP` 为 13 个监测池默认指数，
  不含基准；`INDEX_REGISTRY` 额外含基准「上证综指 / 000001」，共 14 个支持指数）；
- 提供 `${代码 → 规范名}`、`${规范名/别名 → 代码}`、风格分组、跟踪标的文本归一、
  `policy.targets` key 解析与面板「指数猜测」等统一入口；
- `ingest/watchlist.py`、`ingest/build_db.py`、`server/app.py`、`server/longterm.py` 与
  `ingest/longterm_refresh.py` 全部引用本模块，禁止再各自维护副本导致口径漂移。

使用约定：本模块只含静态常量与纯函数，不读写文件/数据库、不发起网络请求。
"""

from __future__ import annotations

# 基准指数：上证综指（000001）。作为独立基准维护，不进入自选监测池默认 13 类指数。
BENCHMARK_CODE = "000001"
BENCHMARK_NAME = "上证综指"
BENCHMARK: tuple[str, str] = (BENCHMARK_CODE, BENCHMARK_NAME)

# 监测池 / 自选默认指数的规范名 → 代码（13 类；顺序保持既有接口展示顺序）。
# 新增支持指数只在此登记一次；policy.targets、F10 跟踪标的、meta.index_map、面板猜测均由此派生。
INDEX_MAP: dict[str, str] = {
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
}

# 长期持有参考台支持的完整指数集合：13 个监测指数 + 基准上证综指（共 14 个）。
# 只有本集合内的代码才允许被 tracked_index / manual_proxy 纳入聚合（REVIEW_FIX_SPEC §2/§3）。
INDEX_REGISTRY: dict[str, str] = {**INDEX_MAP, BENCHMARK_NAME: BENCHMARK_CODE}

# 代码 → 规范名（反向唯一映射；同一代码只对应一个规范名）。
CODE_TO_NAME: dict[str, str] = {code: name for name, code in INDEX_REGISTRY.items()}

# 展示用风格分组（项目自定，不是官方分类；未登记指数/基准归「未分类」）。
INDEX_STYLE: dict[str, str] = {
    "沪深300": "大盘", "上证50": "大盘", "上证180": "大盘", "上证180金融": "大盘",
    "中证800": "大盘", "中证A500": "大盘", "深证100": "大盘",
    "中证500": "中小盘", "中证1000": "中小盘",
    "科创50": "成长", "科创100": "成长", "创业板指": "成长", "创业板50": "成长",
}
STYLE_ORDER = ("大盘", "中小盘", "成长", "未分类")

# F10「跟踪标的」原始文本 → 规范指数名（实测样本见 LONGTERM_SPEC §1.3；键为真实原文或常见写法）。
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

# 估值快照里的指数名称 → 指数代码（中证官网快照含上证指数、上证380、红利指数等非持仓名称；
# 只登记本页实际会使用的规范名/别名，未登记名称由调用方忽略）。
NAME_TO_CODE: dict[str, str] = dict(INDEX_REGISTRY)
NAME_TO_CODE.update({"上证指数": BENCHMARK_CODE})

# 面板「添加自选」时按基金名称猜测跟踪指数的关键词：全部指向规范名，且按长度降序避免短词误命中。
# 说明：只猜规范注册表内的指数（如「中证2000」未登记则不猜），避免猜出无法保存/映射的指数名；
# 「创业板」是「创业板指」的简称（基金名称常为「创业板ETF…」）。
_GUESS_KEYWORDS: list[tuple[str, str]] = sorted(
    [(name, name) for name in INDEX_MAP]
    + [("A500", "中证A500"), ("创业板", "创业板指")],
    key=lambda kv: -len(kv[0]),
)


def resolve_index_text(text: str | None) -> tuple[str, str] | None:
    """把跟踪标的/指数名称文本归一为 (规范指数名, 指数代码)。

    匹配顺序：精确规范名 → 精确别名 → 关键词最长优先的包含匹配；仍不命中返回 None
    （调用方保留原文并标未识别，绝不猜一个代码）。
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


def resolve_target_key(key: str) -> tuple[str, str] | None:
    """解析 policy.targets 的 key：内置规范指数名或 6 位指数代码 → (规范名, 代码)；无法识别返回 None。"""
    if key in INDEX_REGISTRY:
        return key, INDEX_REGISTRY[key]
    if key in CODE_TO_NAME:
        return CODE_TO_NAME[key], key
    return None


def index_code_of_name(index_name: str) -> str:
    """指数规范名/别名 → 指数代码；无法识别时原样返回输入（兼容既有 index_code_of 回退语义）。"""
    if not isinstance(index_name, str):
        return index_name
    resolved = resolve_index_text(index_name)
    if resolved:
        return resolved[1]
    return INDEX_REGISTRY.get(index_name) or NAME_TO_CODE.get(index_name) or index_name


def guess_index_name(fund_name: str | None) -> str:
    """按基金名称猜测规范跟踪指数名（面板添加自选预览用）；不命中返回空字符串，不猜注册表外指数。"""
    if not fund_name or not isinstance(fund_name, str):
        return ""
    for keyword, index_name in _GUESS_KEYWORDS:
        if keyword in fund_name:
            return index_name
    return ""
