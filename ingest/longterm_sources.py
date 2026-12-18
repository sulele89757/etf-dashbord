"""长期持有参考台 · 外部数据源抓取与解析（仅由离线刷新脚本调用，页面 GET 请求不经过这里）。

覆盖来源（详见 docs/LONGTERM_SPEC.md §3）：
- 中证指数官网：indexValuation 估值快照、indexCsiDsPe 滚动市盈率历史、top10new 前十大成分权重；
- 蛋卷基金估值中心：index_eva/dj 当前估值、pe_history / pb_history（day=all，周频）；
- 天天基金 F10：jbgk_{code}.html 基本概况、FundArchivesDatas.aspx?type=jjcc 季报前十大重仓；
- 东方财富数据中心：RPTA_WEB_TREASURYYIELD 中国 10 年期国债收益率（EMM00166466，分页 500 条）。

约定：所有函数只做抓取/解析并返回纯数据，不写文件、不写库；失败抛 SourceError，
由 ingest/longterm_refresh.py 统一做「沿用旧缓存 + 记录 errors」的降级。
"""

from __future__ import annotations

import html as html_mod
import json
import math
import re
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
REF_CSINDEX = "https://www.csindex.com.cn/"
REF_DANJUAN = "https://danjuanfunds.com/djmodule/value-center"
REF_F10 = "https://fundf10.eastmoney.com/"
REF_TREASURY = "https://data.eastmoney.com/"


class SourceError(RuntimeError):
    """外部数据源请求或解析失败。

    category 为 REVIEW_FIX_SPEC §4.3 的错误分类枚举之一（transport / empty_response / invalid_json /
    rate_limited / business_code / invalid_structure / invalid_value / invalid_metadata / unresolved_index），
    由 longterm_refresh 原样写入 errors[].category，便于读取侧与验收定位失败类型。
    """

    category = "invalid_structure"

    def __init__(self, message: str, category: str | None = None):
        """保存诊断消息并设置 errors 分类 category（缺省用类属性默认分类）。"""
        super().__init__(message)
        if category:
            self.category = category


class HoldingsParseError(SourceError):
    """F10 季报前十大重仓解析失败（表头不识别、列缺失、报告期异常、值域异常等），消息即诊断原因。

    按 REVIEW_FIX_SPEC §4.6 R13 归为 invalid_value（解析结构存在但内容不合法）。
    """

    category = "invalid_value"


# 响应体里常见的限流/登录/验证码标记：JSON 解析失败或 F10 页面不可识别结构时据此区分 rate_limited 与 invalid_json/invalid_structure
_RATE_LIMIT_MARKERS = (
    "验证码", "访问过于频繁", "过于频繁", "频繁", "稍后再试", "请稍后", "系统繁忙",
    "请重新登录", "重新登录", "请登录", "登录",
)


def _is_rate_limited_text(text: str) -> bool:
    """响应文本是否含限流/登录/验证码标记（用于错误分类，不用于正常结构判定）。"""
    return any(marker in (text or "") for marker in _RATE_LIMIT_MARKERS)


# 前十大「占净值比例」合计容差：四舍五入可能让合计略高于 100（每只 2 位小数，最大误差 0.05）
TOP10_SUM_TOLERANCE = 0.5


# ---------------------------------------------------------------------------
# HTTP 基础
# ---------------------------------------------------------------------------

def _http_get(url: str, referer: str, timeout: float, retries: int) -> bytes:
    """GET 并返回原始字节；失败按指数退避重试 retries 次，最终抛 SourceError。

    代理沿用环境变量 HTTPS_PROXY / HTTP_PROXY（urllib 默认行为），不在代码里写死。
    """
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Referer": referer, "Accept": "*/*",
            })
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001 - 网络异常种类多，统一转 SourceError
            last = exc
            if attempt < retries:
                time.sleep(0.6 * (2 ** attempt))
    # 非 2xx（HTTPError）、超时、连接/DNS/TLS 等统一归 transport（REVIEW_FIX_SPEC §4.2 统一 HTTP 层）
    detail = f"{type(last).__name__}: {last}"
    status = getattr(last, "code", None)
    if status is not None:
        detail = f"HTTP {status}：{last}"
    raise SourceError(f"HTTP 请求失败：{detail}", category="transport")


def http_get_text(url: str, referer: str, timeout: float = 15, retries: int = 2) -> str:
    """GET 文本（UTF-8，替换非法字节）；HTTP 200 但 body 为空/全空白 → empty_response。"""
    text = _http_get(url, referer, timeout, retries).decode("utf-8", "replace")
    if not text.strip():
        raise SourceError("响应体为空（HTTP 200 但 body 为空或全空白）", category="empty_response")
    return text


def http_get_json(url: str, referer: str, timeout: float = 15, retries: int = 2):
    """GET JSON；解析失败按是否含限流/登录标记归 rate_limited 或 invalid_json。"""
    text = http_get_text(url, referer, timeout, retries)
    try:
        return json.loads(text)
    except ValueError as exc:
        if _is_rate_limited_text(text):
            raise SourceError(f"响应被限流或需登录（非 JSON）：{exc}", category="rate_limited") from exc
        raise SourceError(f"JSON 解析失败：{exc}", category="invalid_json") from exc


def _ms_to_date(ms) -> str | None:
    """毫秒时间戳 → 北京时间 YYYY-MM-DD。"""
    if not isinstance(ms, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(ms / 1000.0, TZ).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _norm_date(value) -> str | None:
    """YYYYMMDD / YYYY-MM-DD → YYYY-MM-DD。"""
    if not isinstance(value, str):
        return None
    text = value.strip()[:10]
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    return None


def _num(value) -> float | None:
    """有限数值或 None（bool 不算数值；NaN/Inf 视为无效）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def _strip_tags(text: str) -> str:
    """去掉 HTML 标签、反转义实体并压缩空白。"""
    plain = re.sub(r"<[^>]+>", "", text or "")
    plain = html_mod.unescape(plain).replace("\xa0", " ")
    return re.sub(r"\s+", " ", plain).strip()


# ---------------------------------------------------------------------------
# 天天基金 F10
# ---------------------------------------------------------------------------

def parse_f10_jbgk(text: str, code: str) -> dict:
    """解析 F10 基本概况 HTML：基金简称 / 基金类型 / 跟踪标的。

    标题必须带「(代码)」才算有效简称；非指数基金「该基金无跟踪标的」→ tracked_index_raw=None。
    HTML 改版导致字段缺失时对应字段返回 None，不抛异常。
    """
    name = None
    m = re.search(r"<title[^>]*>(.*?)</title>", text or "", re.S | re.I)
    if m:
        title = _strip_tags(m.group(1))
        # 标题形如「沪深300ETF华泰柏瑞(510300)基金基本概况 _ 基金档案 _ 天天基金网」
        tm = re.match(r"^(.*?)[\(（]" + re.escape(code) + r"[\)）]", title)
        if tm:
            candidate = tm.group(1).strip()
            if candidate and "基金基本概况" not in candidate:
                name = candidate
    fund_type = None
    m = re.search(r"<th[^>]*>\s*基金类型\s*</th>\s*<td[^>]*>(.*?)</td>", text or "", re.S)
    if m:
        fund_type = _strip_tags(m.group(1)) or None
    tracked = None
    m = re.search(r"<th[^>]*>\s*跟踪标的\s*</th>\s*<td[^>]*>(.*?)</td>", text or "", re.S)
    if m:
        raw = _strip_tags(m.group(1))
        if raw and "无跟踪标的" not in raw:
            tracked = raw
    return {"name": name, "type": fund_type, "tracked_index_raw": tracked}


def fetch_fund_basic(code: str) -> dict:
    """抓取并解析单只基金 F10 基本概况。

    成功判据（REVIEW_FIX_SPEC §4.2）：HTTP 200（空 body 由 http_get_text 抛 empty_response）且页面含
    可识别结构（「基金类型」行或含「基金基本概况」的 title）即返回解析对象；不可识别结构时含限流/
    验证码/登录标记归 rate_limited，否则 invalid_structure。name/type 的有效性由刷新侧按
    invalid_metadata 判定（有效结构但无有效简称/类型仍属失败，不在此处猜值）。
    """
    url = f"https://fundf10.eastmoney.com/jbgk_{code}.html"
    text = http_get_text(url, REF_F10, timeout=15, retries=2)
    title_ok = bool(re.search(r"<title[^>]*>[^<]*基金基本概况", text, re.S | re.I))
    type_row_ok = bool(re.search(r"<th[^>]*>\s*基金类型\s*</th>\s*<td[^>]*>", text, re.S))
    if not (title_ok or type_row_ok):
        if _is_rate_limited_text(text):
            raise SourceError(f"F10 基本概况页面被限流或需登录（code={code}）", category="rate_limited")
        raise SourceError(
            f"F10 基本概况页面结构不可识别（code={code}：缺少基金类型行，标题不含基金基本概况）",
            category="invalid_structure",
        )
    parsed = parse_f10_jbgk(text, code)
    parsed["source_url"] = url
    return parsed


def _norm_header(text: str) -> str:
    """表头归一：去掉全部空白、统一全/半角括号与百分号，便于按列名匹配（不依赖列位置）。"""
    t = re.sub(r"\s+", "", text or "")
    return t.replace("（", "(").replace("）", ")").replace("％", "%")


def _parse_ratio(raw: str) -> float:
    """解析「占净值比例」单元格：允许 %、千分位逗号、空白；非数字/非有限数抛 ValueError。"""
    text = (raw or "").replace("%", "").replace("％", "").replace(",", "").strip()
    if not text:
        raise ValueError("空值")
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("非有限数")
    return value


def _map_stock_columns(ths: list[str]) -> dict[str, int]:
    """按表头列名定位需要的列（序号/股票代码/股票名称/占净值比例/持仓市值）；缺必需列即抛 HoldingsParseError。

    兼容旧年度七列（序号、股票代码、股票名称、相关资讯、占净值比例、持股数、持仓市值）与当期九列
    （多出 最新价、涨跌幅 两列）：一律以「占净值比例」列名为准，绝不按固定下标取第 7 列。
    """
    cols: dict[str, int] = {}
    for i, h in enumerate(_norm_header(x) for x in ths):
        if h.startswith("序号"):
            cols.setdefault("rank", i)
        elif h.startswith("股票代码"):
            cols.setdefault("code", i)
        elif h.startswith("股票名称"):
            cols.setdefault("name", i)
        elif "占净值比例" in h:
            cols.setdefault("weight", i)
        elif "持仓市值" in h:
            cols.setdefault("market_value", i)
    missing = [label for key, label in (("code", "股票代码"), ("name", "股票名称"), ("weight", "占净值比例")) if key not in cols]
    if missing:
        raise HoldingsParseError(f"股票投资明细表头无法识别：缺少列 {'、'.join(missing)}（实际表头：{ths}）")
    return cols


def validate_fund_holdings(item) -> tuple[bool, str]:
    """校验单只基金季报前十大重仓（解析结果与旧缓存读取共用）的值域；返回 (是否有效, 原因)。

    规则：report_date 为 YYYY-MM-DD；stocks 为 1..10 条、6 位股票代码且不重复；
    每只 weight_pct 为有限数且 0 < w <= 100；top10_weight_pct 为有限数、0 < top <= 100+容差，
    且与个股权重之和一致（误差 <= 0.1）。任何异常都判无效，由调用方忽略/不写缓存并记录原因。
    """
    if not isinstance(item, dict):
        return False, "重仓条目不是对象"
    report_date = item.get("report_date")
    if not isinstance(report_date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", report_date):
        return False, f"报告期无效：{report_date!r}"
    try:
        date.fromisoformat(report_date)
    except ValueError:
        return False, f"报告期日期无效：{report_date!r}"
    stocks = item.get("stocks")
    if not isinstance(stocks, list) or not stocks:
        return False, "stocks 为空或不是数组"
    if len(stocks) > 10:
        return False, f"股票条数 {len(stocks)} 超过前十大上限 10"
    seen: set[str] = set()
    total = 0.0
    for i, s in enumerate(stocks):
        if not isinstance(s, dict):
            return False, f"stocks[{i}] 不是对象"
        code = s.get("code")
        if not isinstance(code, str) or not re.fullmatch(r"\d{6}", code):
            return False, f"stocks[{i}].code 无效：{code!r}"
        if code in seen:
            return False, f"股票代码重复：{code}"
        seen.add(code)
        w = s.get("weight_pct")
        if isinstance(w, bool) or not isinstance(w, (int, float)) or not math.isfinite(w):
            return False, f"{code} 占净值比例不是有限数：{w!r}"
        if not (0 < w <= 100):
            return False, f"{code} 占净值比例超出 (0, 100]：{w}"
        total += float(w)
    top = item.get("top10_weight_pct")
    if isinstance(top, bool) or not isinstance(top, (int, float)) or not math.isfinite(top):
        return False, f"top10_weight_pct 不是有限数：{top!r}"
    if not (0 < top <= 100 + TOP10_SUM_TOLERANCE):
        return False, f"top10_weight_pct 超出 (0, 100]：{top}"
    if abs(float(top) - round(total, 2)) > 0.1:
        return False, f"top10_weight_pct={top} 与个股权重合计 {round(total, 2)} 不一致"
    return True, ""


def parse_jjcc(text: str) -> dict | None:
    """解析 F10 季报前十大重仓 JS 文本，取报告期最新的一个「股票投资明细」季度块。

    要点（t9 修复 F2：曾把旧年度七列表格的「持仓市值」当「占净值比例」）：
    - 只解析标题含「股票投资明细」的块（债券/资产等其它明细块跳过）；
    - 按 <thead> 表头列名映射列位置（股票代码/股票名称/占净值比例/序号等），兼容旧年度七列与当期九列、
      空白/换行/百分比/千分位，不按固定下标猜列；
    - 报告期取「截止至：<font>YYYY-MM-DD</font>」，若标题带「YYYY年N季度」则交叉校验；
    - 严格值域：每只 0 < weight <= 100 的有限数、前十大合计 0 < sum <= 100+容差；
      表头不识别/列缺失/单元格不足/代码无效/权重非数字或越界/报告期异常 → 抛 HoldingsParseError（带原因）；
    - 页面没有任何股票投资明细数据（当年为空）→ 返回 None（不是错误，由 fetch_fund_holdings 回退上一年）。
    返回 {"report_date", "top10_weight_pct", "stocks":[{rank, code, name, weight_pct}]}。
    """
    if not text:
        return None
    best: dict | None = None
    for block in re.split(r"<div\s+class=['\"]boxitem", text)[1:]:
        hm = re.search(r"<h4[^>]*>(.*?)</h4>", block, re.S | re.I)
        heading = _strip_tags(hm.group(1)) if hm else ""
        if "股票投资明细" not in heading:
            continue  # 只解析股票投资明细表
        dm = re.search(r"截止至：\s*<font[^>]*>\s*(\d{4}-\d{2}-\d{2})\s*</font>", block)
        if not dm:
            raise HoldingsParseError(f"股票投资明细块缺少报告期（截止至）：{heading or '（无标题）'}")
        report_date = dm.group(1)
        try:
            report_day = date.fromisoformat(report_date)
        except ValueError as exc:
            raise HoldingsParseError(f"报告期日期无效：{report_date}") from exc
        qm = re.search(r"(\d{4})\s*年\s*(\d)\s*季度", heading)
        if qm:
            year_h, quarter_h = int(qm.group(1)), int(qm.group(2))
            if not (1 <= quarter_h <= 4) or report_day.year != year_h or (report_day.month - 1) // 3 + 1 != quarter_h:
                raise HoldingsParseError(f"报告期 {report_date} 与标题「{qm.group(0)}」不一致")
        thead = re.search(r"<thead[^>]*>(.*?)</thead>", block, re.S | re.I)
        if not thead:
            raise HoldingsParseError(f"股票投资明细（{report_date}）缺少表头 thead，无法按列名解析")
        ths = [_strip_tags(x) for x in re.findall(r"<th[^>]*>(.*?)</th>", thead.group(1), re.S | re.I)]
        cols = _map_stock_columns(ths)
        bm = re.search(r"<tbody[^>]*>(.*?)</tbody>", block, re.S | re.I)
        if not bm:
            continue
        need = max(cols["code"], cols["name"], cols["weight"]) + 1
        if "rank" in cols:
            need = max(need, cols["rank"] + 1)
        stocks: list[dict] = []
        for row_no, row in enumerate(re.findall(r"<tr[^>]*>(.*?)</tr>", bm.group(1), re.S | re.I), 1):
            cells = [_strip_tags(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S | re.I)]
            if not cells or all(not c for c in cells):
                continue
            joined = " ".join(cells)
            if "暂无" in joined or "无数据" in joined:
                continue
            if len(cells) < need:
                raise HoldingsParseError(
                    f"股票投资明细（{report_date}）第 {row_no} 行单元格不足：需要至少 {need} 列，实际 {len(cells)} 列（{cells[:4]}…）"
                )
            code = cells[cols["code"]].strip()
            if not re.fullmatch(r"\d{6}", code):
                raise HoldingsParseError(f"股票投资明细（{report_date}）第 {row_no} 行股票代码无效：{code!r}")
            name = cells[cols["name"]].strip()
            if not name:
                raise HoldingsParseError(f"股票投资明细（{report_date}）第 {row_no} 行（{code}）股票名称为空")
            raw_weight = cells[cols["weight"]]
            try:
                weight = _parse_ratio(raw_weight)
            except ValueError as exc:
                raise HoldingsParseError(
                    f"股票投资明细（{report_date}）第 {row_no} 行（{code}）占净值比例不是有效数字：{raw_weight!r}"
                ) from exc
            if not (0 < weight <= 100):
                raise HoldingsParseError(
                    f"股票投资明细（{report_date}）第 {row_no} 行（{code}）占净值比例超出 (0, 100]：{raw_weight!r} → {weight}（疑似错列/脏数据）"
                )
            if "rank" in cols:
                try:
                    rank = int(re.sub(r"\D", "", cells[cols["rank"]]) or (len(stocks) + 1))
                except ValueError:
                    rank = len(stocks) + 1
            else:
                rank = len(stocks) + 1
            stocks.append({"rank": rank, "code": code, "name": name, "weight_pct": weight})
        if not stocks:
            continue
        stocks = stocks[:10]
        total = round(sum(s["weight_pct"] for s in stocks), 2)
        if not (0 < total <= 100 + TOP10_SUM_TOLERANCE):
            raise HoldingsParseError(f"股票投资明细（{report_date}）前十大占净值比例合计超出 (0, 100]：{total}")
        candidate = {"report_date": report_date, "top10_weight_pct": total, "stocks": stocks}
        valid, reason = validate_fund_holdings(candidate)
        if not valid:
            raise HoldingsParseError(f"股票投资明细（{report_date}）值域校验失败：{reason}")
        if best is None or report_date > best["report_date"]:
            best = candidate
    return best


def fetch_fund_holdings(code: str, year: int) -> dict | None:
    """抓取基金季报前十大重仓；当年页面为空（无股票投资明细数据）时回退上一年。

    只有解析成功才采用：当年为空不是错误，继续尝试上一年；任一年页面解析失败
    （表头不识别/列缺失/值域异常等）立即抛 HoldingsParseError（带 code/year/原因），
    不静默回退、不返回坏数据；两年都合法为空返回 None（合法未覆盖）。
    响应必须为 F10 的 `var apidata={...content:"..."...}` JS 外层结构（REVIEW_FIX_SPEC §4.2）：
    缺该结构时限流/登录页归 rate_limited，否则 invalid_structure；空 body 由 http_get_text 抛 empty_response。
    """
    for y in (year, year - 1):
        url = (
            "https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=jjcc"
            f"&code={code}&topline=10&year={y}&month="
        )
        text = http_get_text(url, REF_F10, timeout=20, retries=2)
        # 外层结构校验：缺少 var apidata / content 不得当作「无数据」，否则限流页会把旧持仓误判为合法未覆盖
        has_wrapper = bool(re.search(r"var\s+apidata\s*=\s*\{", text)) and "content" in text
        if not has_wrapper:
            if _is_rate_limited_text(text):
                raise SourceError(f"F10 季报持仓响应被限流或需登录（code={code}, year={y}）", category="rate_limited")
            raise SourceError(
                f"F10 季报持仓响应缺少 var apidata/content 结构（code={code}, year={y}）",
                category="invalid_structure",
            )
        try:
            parsed = parse_jjcc(text)
        except HoldingsParseError as exc:
            raise HoldingsParseError(f"F10 季报前十大重仓解析失败（code={code}, year={y}）：{exc}") from exc
        if parsed:
            return parsed
    return None


# ---------------------------------------------------------------------------
# 中证指数官网
# ---------------------------------------------------------------------------

def fetch_csindex_valuation() -> dict:
    """中证官网指数估值快照（仅 8 只指数）；peg 字段是滚动市盈率 PE(TTM)，不是 PEG。

    成功判据（REVIEW_FIX_SPEC §4.2）：JSON 对象；code 为 "200"/200；data 为对象；tradeDate 可归一为日期；
    indexValuations 为非空数组且至少 1 条含 indexName 与至少一个有限正数 peg/pb/dp。该源没有「合法未覆盖」：
    业务码非 200 → business_code，data/indexValuations 缺失或类型不符 → invalid_structure，
    空数组/全无效/日期无效 → invalid_value；任何失败都抛 SourceError，绝不返回半成品。
    """
    url = "https://www.csindex.com.cn/csindex-home/data-service/indexValuation"
    data = http_get_json(url, REF_CSINDEX, timeout=15, retries=2)
    if not isinstance(data, dict):
        raise SourceError("中证估值快照响应不是 JSON 对象", category="invalid_structure")
    code = data.get("code")
    if code not in ("200", 200):
        raise SourceError(
            f"中证估值快照业务码异常：code={code!r} msg={data.get('msg') or data.get('message')!r}",
            category="business_code",
        )
    body = data.get("data")
    if not isinstance(body, dict):
        raise SourceError("中证估值快照缺少 data 对象（data 缺失/null/类型不符）", category="invalid_structure")
    as_of = _norm_date(body.get("tradeDate"))
    if not as_of:
        raise SourceError(f"中证估值快照 tradeDate 无效：{body.get('tradeDate')!r}", category="invalid_value")
    valuations = body.get("indexValuations")
    if not isinstance(valuations, list):
        raise SourceError("中证估值快照缺少 indexValuations 数组", category="invalid_structure")
    items = []
    valid_count = 0
    for it in valuations:
        if not isinstance(it, dict):
            continue
        index_name = it.get("indexName")
        if not isinstance(index_name, str) or not index_name.strip():
            continue
        row = {
            "indexName": index_name.strip(),
            "pe": _num(it.get("pe")),
            "peg": _num(it.get("peg")),
            "pb": _num(it.get("pb")),
            "dp": _num(it.get("dp")),
            "tradeDate": _norm_date(it.get("tradeDate")),
        }
        # 有效条目：至少一个有限正数估值字段（peg/pb/dp）
        if any(isinstance(row[k], float) and row[k] > 0 for k in ("peg", "pb", "dp")):
            valid_count += 1
        items.append(row)
    if not valuations or not items or valid_count == 0:
        raise SourceError("中证估值快照 indexValuations 为空或无有效条目", category="invalid_value")
    return {"as_of": as_of, "items": items}


def fetch_csindex_pe_history(code: str) -> dict | None:
    """中证官网滚动市盈率历史（日频，单只响应可达 300KB+，超时给足 45s）。

    返回 {"as_of", "points":[[date, pe], ...]}。
    契约（REVIEW_FIX_SPEC §4.2）：code 必须为 200；data 必须存在且为数组（缺失/null/非数组 → invalid_structure）；
    code 200 且 data==[] 才是合法未覆盖（返回 None）；非空但零有效点 → invalid_value；业务码非 200 → business_code。
    """
    url = f"https://www.csindex.com.cn/csindex-home/perf/indexCsiDsPe?indexCode={code}"
    data = http_get_json(url, REF_CSINDEX, timeout=45, retries=2)
    if not isinstance(data, dict):
        raise SourceError(f"中证 PE 历史响应不是 JSON 对象（code={code}）", category="invalid_structure")
    if data.get("code") not in ("200", 200):
        raise SourceError(
            f"中证 PE 历史业务码异常（indexCode={code}）：code={data.get('code')!r} msg={data.get('msg') or data.get('message')!r}",
            category="business_code",
        )
    if "data" not in data or data.get("data") is None:
        raise SourceError(f"中证 PE 历史缺少 data 数组（indexCode={code}）", category="invalid_structure")
    rows = data.get("data")
    if not isinstance(rows, list):
        raise SourceError(f"中证 PE 历史 data 不是数组（indexCode={code}）", category="invalid_structure")
    if not rows:
        return None  # code=200 且 data=[]：数据源明确未覆盖
    points = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        d = _norm_date(row.get("tradeDate"))
        v = _num(row.get("peg"))
        if d and v is not None and v > 0:
            points.append([d, v])
    if not points:
        raise SourceError(f"中证 PE 历史非空但无有效数据点（indexCode={code}）", category="invalid_value")
    points.sort(key=lambda p: p[0])
    return {"as_of": points[-1][0], "points": points}


def fetch_csindex_top10(code: str) -> dict | None:
    """中证官网指数前十大成分权重。

    契约（REVIEW_FIX_SPEC §4.2）：code 必须 200；data 必须为对象；仅当 weightList 键存在且为 null 或 []
    （深证系 399006 等实测）才是合法未覆盖返回 None；weightList 键缺失、data 缺失/null → invalid_structure；
    非空但零有效条、updateDate 无效、top10Sum 存在但非有限正数 → invalid_value。
    """
    url = f"https://www.csindex.com.cn/csindex-home/index/weight/top10new/{code}"
    data = http_get_json(url, REF_CSINDEX, timeout=20, retries=2)
    if not isinstance(data, dict):
        raise SourceError(f"中证 top10 响应不是 JSON 对象（{code}）", category="invalid_structure")
    if data.get("code") not in ("200", 200):
        raise SourceError(
            f"中证 top10 业务码异常（{code}）：code={data.get('code')!r} msg={data.get('msg') or data.get('message')!r}",
            category="business_code",
        )
    body = data.get("data")
    if not isinstance(body, dict):
        raise SourceError(f"中证 top10 缺少 data 对象（{code}）", category="invalid_structure")
    if "weightList" not in body:
        raise SourceError(f"中证 top10 缺少 weightList 字段（{code}）", category="invalid_structure")
    weight_list = body.get("weightList")
    if weight_list is None or weight_list == []:
        return None  # 键存在且为 null/[]：数据源明确未覆盖
    if not isinstance(weight_list, list):
        raise SourceError(f"中证 top10 weightList 不是数组（{code}）", category="invalid_structure")
    as_of = _norm_date(body.get("updateDate"))
    if not as_of:
        raise SourceError(f"中证 top10 updateDate 无效（{code}）：{body.get('updateDate')!r}", category="invalid_value")
    stocks = []
    for idx, row in enumerate(weight_list[:10]):
        if not isinstance(row, dict):
            continue
        weight = _num(row.get("weight"))
        if weight is None:
            weight = _num(row.get("preciseWeight"))
        if weight is None or weight <= 0:
            continue
        stock_code = str(row.get("securityCode") or "").strip()
        if not re.fullmatch(r"\d{6}", stock_code):
            continue
        try:
            rank = int(str(row.get("rowNum") or (idx + 1)).strip())
        except ValueError:
            rank = idx + 1
        stocks.append({
            "rank": rank,
            "code": stock_code,
            "name": row.get("securityName"),
            "weight_pct": round(weight, 4),
            "industry": row.get("csiTypeL1"),
        })
    if not stocks:
        raise SourceError(f"中证 top10 weightList 非空但无有效成分条（{code}）", category="invalid_value")
    raw_sum = body.get("top10Sum")
    top10_sum = _num(raw_sum)
    if raw_sum is not None and (top10_sum is None or top10_sum <= 0):
        raise SourceError(f"中证 top10 top10Sum 非有限正数（{code}）：{raw_sum!r}", category="invalid_value")
    return {
        "as_of": as_of,
        "top10_sum_pct": round(top10_sum, 2) if top10_sum is not None else round(sum(s["weight_pct"] for s in stocks), 2),
        "stocks": stocks,
    }


# ---------------------------------------------------------------------------
# 蛋卷基金估值中心
# ---------------------------------------------------------------------------

def fetch_danjuan_current() -> dict:
    """蛋卷估值列表（63 条）：按 6 位代码存当前 PE/PB/股息率/ROE 与蛋卷自身代码（如 SH000300）。

    成功判据（REVIEW_FIX_SPEC §4.2）：JSON 对象；result_code 为整数 0；data 为对象；items 为非空数组；
    至少 1 条能解析出合法 index_code（SH/SZ+6 位）、有效 ts 日期与至少一个有限正数估值字段（pe/pb/yeild）；
    as_of 非空。items 空数组 → invalid_value；业务码非 0/缺失 → business_code；HTML/限流 → rate_limited/invalid_json。
    该源返回整体有效的响应；所需代码不在响应中属于覆盖缺口，由 longterm_refresh 记 not_covered。
    """
    url = "https://danjuanfunds.com/djapi/index_eva/dj"
    data = http_get_json(url, REF_DANJUAN, timeout=15, retries=2)
    if not isinstance(data, dict):
        raise SourceError("蛋卷当前估值响应不是 JSON 对象", category="invalid_structure")
    result_code = data.get("result_code")
    if isinstance(result_code, bool) or not isinstance(result_code, int) or result_code != 0:
        raise SourceError(
            f"蛋卷当前估值业务码异常：result_code={result_code!r} message={data.get('message')!r}",
            category="business_code",
        )
    body = data.get("data")
    if not isinstance(body, dict):
        raise SourceError("蛋卷当前估值缺少 data 对象（data 缺失/null/类型不符）", category="invalid_structure")
    items = body.get("items")
    if items is None or not isinstance(items, list):
        raise SourceError("蛋卷当前估值缺少 items 数组（items 缺失/null/类型不符）", category="invalid_structure")
    if not items:
        raise SourceError("蛋卷当前估值 items 为空数组（该接口常态返回数十条，视为异常）", category="invalid_value")
    current: dict[str, dict] = {}
    latest_date = None
    for it in items:
        if not isinstance(it, dict):
            continue
        full_code = str(it.get("index_code") or "")
        m = re.fullmatch(r"(SH|SZ)(\d{6})", full_code)
        if not m:
            continue
        code = m.group(2)
        as_of = _ms_to_date(it.get("ts"))
        if not as_of:
            continue
        fields = {
            "danjuan_code": full_code,
            "pe": _num(it.get("pe")),
            "pb": _num(it.get("pb")),
            "yeild": _num(it.get("yeild")),
            "roe": _num(it.get("roe")),
            "pe_percentile": _num(it.get("pe_percentile")),
            "pb_percentile": _num(it.get("pb_percentile")),
            "as_of": as_of,
        }
        # 有效条目：至少一个有限正数估值字段
        if not any(isinstance(fields[k], float) and fields[k] > 0 for k in ("pe", "pb", "yeild")):
            continue
        if latest_date is None or as_of > latest_date:
            latest_date = as_of
        current[code] = fields
    if not current or not latest_date:
        raise SourceError("蛋卷当前估值 items 非空但无有效条目", category="invalid_value")
    return {"as_of": latest_date, "current": current}


def fetch_danjuan_history(kind: str, danjuan_code: str) -> dict | None:
    """蛋卷 PE / PB 历史（必须 day=all，返回周频点）。

    kind = "pe" | "pb"；danjuan_code 形如 SH000300 / SZ399006。
    契约（REVIEW_FIX_SPEC §4.2）：result_code 必须为整数 0（缺失或 300001/200007/999001/600001 等一律 business_code，
    绝不当无数据）；data 必须为对象；对应键必须存在且非 null（缺失/null → invalid_structure）；
    键为 [] 才是合法未覆盖返回 None；非空但零有效点 → invalid_value。
    """
    key = "index_eva_pe_growths" if kind == "pe" else "index_eva_pb_growths"
    field = "pe" if kind == "pe" else "pb"
    url = f"https://danjuanfunds.com/djapi/index_eva/{kind}_history/{danjuan_code}?day=all"
    data = http_get_json(url, REF_DANJUAN, timeout=20, retries=2)
    if not isinstance(data, dict):
        raise SourceError(f"蛋卷 {kind} 历史响应不是 JSON 对象（{danjuan_code}）", category="invalid_structure")
    result_code = data.get("result_code")
    if isinstance(result_code, bool) or not isinstance(result_code, int) or result_code != 0:
        raise SourceError(
            f"蛋卷 {kind} 历史业务码异常（{danjuan_code}）：result_code={result_code!r} message={data.get('message')!r}",
            category="business_code",
        )
    body = data.get("data")
    if not isinstance(body, dict):
        raise SourceError(f"蛋卷 {kind} 历史缺少 data 对象（{danjuan_code}）", category="invalid_structure")
    if key not in body or body.get(key) is None:
        raise SourceError(f"蛋卷 {kind} 历史缺少 {key} 数组（{danjuan_code}）", category="invalid_structure")
    rows = body.get(key)
    if not isinstance(rows, list):
        raise SourceError(f"蛋卷 {kind} 历史 {key} 不是数组（{danjuan_code}）", category="invalid_structure")
    if not rows:
        return None  # result_code=0 且对应数组为 []：数据源明确未覆盖
    points = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        d = _ms_to_date(row.get("ts"))
        v = _num(row.get(field))
        if d and v is not None and v > 0:
            points.append([d, v])
    if not points:
        raise SourceError(f"蛋卷 {kind} 历史非空但无有效数据点（{danjuan_code}）", category="invalid_value")
    points.sort(key=lambda p: p[0])
    return {"as_of": points[-1][0], "points": points}


# ---------------------------------------------------------------------------
# 东方财富数据中心 · 10 年期国债收益率
# ---------------------------------------------------------------------------

def _treasury_page(page: int) -> dict:
    """抓取一页国债收益率数据（每页最多 500 条，全量 19 页）。"""
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPTA_WEB_TREASURYYIELD"
        f"&columns=ALL&sortColumns=SOLAR_DATE&sortTypes=-1&pageSize=500&pageNumber={page}"
    )
    return http_get_json(url, REF_TREASURY, timeout=20, retries=2)


def fetch_treasury(log=None) -> dict:
    """抓取全量中国 10 年期国债收益率（EMM00166466，单位 %），返回 {"as_of","points","pages"}。

    任一分页重试后仍失败则整块失败（调用方沿用旧缓存），不返回残缺序列。
    契约（REVIEW_FIX_SPEC §4.2）：每页 JSON 对象且 success 为 True（或等价成功标志且 result 存在）；
    result 为对象；pages 为正整数；result.data 为数组；全部分页成功后有效点（有效日期 + 有限数 EMM00166466）
    非空。success=false / result 缺失 / pages 缺失或非正整数 / data 非数组 / 零有效点均为失败。
    """
    def parse_page(body, page_no: int) -> tuple[int, list]:
        """校验单页响应并返回 (pages, rows)；任何结构/业务标志异常都抛 SourceError。"""
        if not isinstance(body, dict):
            raise SourceError(f"国债接口第 {page_no} 页响应不是 JSON 对象", category="invalid_structure")
        result = body.get("result")
        success = body.get("success")
        # 成功标志：success is True；或缺失 success 但 result 存在且带等价成功 code（兼容字段差异）
        success_ok = success is True or (success is None and isinstance(result, dict))
        if not success_ok:
            raise SourceError(
                f"国债接口第 {page_no} 页业务失败：success={success!r} message={body.get('message')!r}",
                category="business_code",
            )
        if not isinstance(result, dict):
            raise SourceError(f"国债接口第 {page_no} 页缺少 result 对象", category="invalid_structure")
        pages_value = result.get("pages")
        if isinstance(pages_value, bool) or not isinstance(pages_value, int) or pages_value <= 0:
            raise SourceError(f"国债接口第 {page_no} 页 pages 缺失或非正整数：{pages_value!r}", category="invalid_structure")
        rows_value = result.get("data")
        if not isinstance(rows_value, list):
            raise SourceError(f"国债接口第 {page_no} 页 result.data 缺失或不是数组", category="invalid_structure")
        return pages_value, rows_value

    first = _treasury_page(1)
    pages, rows = parse_page(first, 1)
    rows = list(rows)
    for page in range(2, pages + 1):
        body = _treasury_page(page)
        page_pages, page_rows = parse_page(body, page)
        if page_pages != pages:
            raise SourceError(
                f"国债接口分页数不一致：第 1 页 pages={pages}，第 {page} 页 pages={page_pages}",
                category="invalid_structure",
            )
        rows.extend(page_rows)
    points: dict[str, float] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        d = _norm_date(row.get("SOLAR_DATE"))
        v = _num(row.get("EMM00166466"))
        if d and v is not None:
            points[d] = v
    if not points:
        raise SourceError("国债收益率接口未返回有效数据点", category="invalid_value")
    ordered = sorted(points.items())
    return {"as_of": ordered[-1][0], "points": [[d, v] for d, v in ordered], "pages": pages}
