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
    """外部数据源请求或解析失败。"""


class HoldingsParseError(SourceError):
    """F10 季报前十大重仓解析失败（表头不识别、列缺失、报告期异常、值域异常等），消息即诊断原因。"""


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
    raise SourceError(f"{type(last).__name__}: {last}")


def http_get_text(url: str, referer: str, timeout: float = 15, retries: int = 2) -> str:
    """GET 文本（UTF-8，替换非法字节）。"""
    return _http_get(url, referer, timeout, retries).decode("utf-8", "replace")


def http_get_json(url: str, referer: str, timeout: float = 15, retries: int = 2):
    """GET JSON；解析失败同样视为源失败。"""
    text = http_get_text(url, referer, timeout, retries)
    try:
        return json.loads(text)
    except ValueError as exc:
        raise SourceError(f"JSON 解析失败：{exc}")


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
    """数值或 None（bool 不算数值）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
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
    """抓取并解析单只基金 F10 基本概况。"""
    url = f"https://fundf10.eastmoney.com/jbgk_{code}.html"
    text = http_get_text(url, REF_F10, timeout=15, retries=2)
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
    不静默回退、不返回坏数据；两年都没有数据返回 None。
    """
    for y in (year, year - 1):
        url = (
            "https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=jjcc"
            f"&code={code}&topline=10&year={y}&month="
        )
        text = http_get_text(url, REF_F10, timeout=20, retries=2)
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
    """中证官网指数估值快照（仅 8 只指数）；peg 字段是滚动市盈率 PE(TTM)，不是 PEG。"""
    url = "https://www.csindex.com.cn/csindex-home/data-service/indexValuation"
    data = http_get_json(url, REF_CSINDEX, timeout=15, retries=2)
    body = data.get("data") or {}
    items = []
    for it in body.get("indexValuations") or []:
        items.append({
            "indexName": it.get("indexName"),
            "pe": _num(it.get("pe")),
            "peg": _num(it.get("peg")),
            "pb": _num(it.get("pb")),
            "dp": _num(it.get("dp")),
            "tradeDate": _norm_date(it.get("tradeDate")),
        })
    return {"as_of": _norm_date(body.get("tradeDate")), "items": items}


def fetch_csindex_pe_history(code: str) -> dict | None:
    """中证官网滚动市盈率历史（日频，单只响应可达 300KB+，超时给足 45s）。

    返回 {"as_of", "points":[[date, pe], ...]}；data 为空视为数据源未覆盖，返回 None。
    """
    url = f"https://www.csindex.com.cn/csindex-home/perf/indexCsiDsPe?indexCode={code}"
    data = http_get_json(url, REF_CSINDEX, timeout=45, retries=2)
    points = []
    for row in data.get("data") or []:
        d = _norm_date(row.get("tradeDate"))
        v = _num(row.get("peg"))
        if d and v is not None and v > 0:
            points.append([d, v])
    if not points:
        return None
    points.sort(key=lambda p: p[0])
    return {"as_of": points[-1][0], "points": points}


def fetch_csindex_top10(code: str) -> dict | None:
    """中证官网指数前十大成分权重；weightList 为空视为未覆盖（深证系 399006 等），返回 None。"""
    url = f"https://www.csindex.com.cn/csindex-home/index/weight/top10new/{code}"
    data = http_get_json(url, REF_CSINDEX, timeout=20, retries=2)
    body = data.get("data") or {}
    weight_list = body.get("weightList") or []
    if not weight_list:
        return None
    stocks = []
    for idx, row in enumerate(weight_list[:10]):
        weight = _num(row.get("weight"))
        if weight is None:
            weight = _num(row.get("preciseWeight"))
        if weight is None:
            continue
        try:
            rank = int(str(row.get("rowNum") or (idx + 1)).strip())
        except ValueError:
            rank = idx + 1
        stocks.append({
            "rank": rank,
            "code": str(row.get("securityCode") or "").strip(),
            "name": row.get("securityName"),
            "weight_pct": round(weight, 4),
            "industry": row.get("csiTypeL1"),
        })
    if not stocks:
        return None
    top10_sum = _num(body.get("top10Sum"))
    return {
        "as_of": _norm_date(body.get("updateDate")),
        "top10_sum_pct": round(top10_sum, 2) if top10_sum is not None else round(sum(s["weight_pct"] for s in stocks), 2),
        "stocks": stocks,
    }


# ---------------------------------------------------------------------------
# 蛋卷基金估值中心
# ---------------------------------------------------------------------------

def fetch_danjuan_current() -> dict:
    """蛋卷估值列表（63 条）：按 6 位代码存当前 PE/PB/股息率/ROE 与蛋卷自身代码（如 SH000300）。"""
    url = "https://danjuanfunds.com/djapi/index_eva/dj"
    data = http_get_json(url, REF_DANJUAN, timeout=15, retries=2)
    items = ((data.get("data") or {}).get("items")) or []
    current: dict[str, dict] = {}
    latest_date = None
    for it in items:
        full_code = str(it.get("index_code") or "")
        m = re.fullmatch(r"(SH|SZ)(\d{6})", full_code)
        if not m:
            continue
        code = m.group(2)
        as_of = _ms_to_date(it.get("ts"))
        if as_of and (latest_date is None or as_of > latest_date):
            latest_date = as_of
        current[code] = {
            "danjuan_code": full_code,
            "pe": _num(it.get("pe")),
            "pb": _num(it.get("pb")),
            "yeild": _num(it.get("yeild")),
            "roe": _num(it.get("roe")),
            "pe_percentile": _num(it.get("pe_percentile")),
            "pb_percentile": _num(it.get("pb_percentile")),
            "as_of": as_of,
        }
    return {"as_of": latest_date, "current": current}


def fetch_danjuan_history(kind: str, danjuan_code: str) -> dict | None:
    """蛋卷 PE / PB 历史（必须 day=all，返回周频点）；无数据返回 None。

    kind = "pe" | "pb"；danjuan_code 形如 SH000300 / SZ399006。
    """
    key = "index_eva_pe_growths" if kind == "pe" else "index_eva_pb_growths"
    field = "pe" if kind == "pe" else "pb"
    url = f"https://danjuanfunds.com/djapi/index_eva/{kind}_history/{danjuan_code}?day=all"
    data = http_get_json(url, REF_DANJUAN, timeout=20, retries=2)
    rows = ((data.get("data") or {}).get(key)) or []
    points = []
    for row in rows:
        d = _ms_to_date(row.get("ts"))
        v = _num(row.get(field))
        if d and v is not None and v > 0:
            points.append([d, v])
    if not points:
        return None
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
    """
    first = _treasury_page(1)
    result = first.get("result") or {}
    pages = int(result.get("pages") or 1)
    rows = list(result.get("data") or [])
    for page in range(2, pages + 1):
        body = _treasury_page(page)
        rows.extend(((body.get("result") or {}).get("data")) or [])
    points: dict[str, float] = {}
    for row in rows:
        d = _norm_date(row.get("SOLAR_DATE"))
        v = _num(row.get("EMM00166466"))
        if d and v is not None:
            points[d] = v
    if not points:
        raise SourceError("国债收益率接口未返回有效数据")
    ordered = sorted(points.items())
    return {"as_of": ordered[-1][0], "points": [[d, v] for d, v in ordered], "pages": pages}
