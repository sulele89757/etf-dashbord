"""运行期间只追加的本地快照；按业务结果去重，与行情库分离。

每个看板保留各自的 JSON 索引与不可变记录文件。成功写入索引即视为一条完整快照；
记录文件先原子替换，再追加索引。索引失败留下的无引用记录不回滚或复用。
不自动导入旧数据，不在重启后沿用上一进程历史，不提供历史删除或恢复入口。
"""
from __future__ import annotations

from datetime import date, datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import threading


ROOT = Path(__file__).resolve().parent.parent
HISTORY_DIR = ROOT / "data" / "history"
KINDS = ("market", "longterm")
SCHEMA_VERSION = 1
BEIJING = timezone(timedelta(hours=8))
_locks = {kind: threading.Lock() for kind in KINDS}


class HistoryError(Exception):
    """索引或快照不可读；不把损坏的历史当作空列表。"""


def _encode(value) -> bytes:
    """固定 UTF-8 与紧凑 JSON，保证同一业务快照具有稳定摘要。"""
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _now() -> str:
    return datetime.now(BEIJING).isoformat(timespec="seconds")


def _day(value: str) -> str:
    """按来源时间自带时差归到北京时间自然日，原时间不改，也不推断交易日。"""
    try:
        stamp = datetime.fromisoformat(value)
        # 只按带时区的来源分组；拒绝把仅有业务日期或未来时辰猜成完整时点。
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise HistoryError("快照日期缺少时区")
        return stamp.astimezone(BEIJING).date().isoformat()
    except (TypeError, ValueError) as exc:
        raise HistoryError("快照时间缺少有效的自然日") from exc


def _snapshot_day(kind: str, entry: dict, payload: dict | None = None) -> str:
    """读取归档自然日；旧档按业务结果自带时区补分组，不改原档案。"""
    if entry.get("day"):
        return _day(entry["day"] + "T00:00:00+08:00")
    source = (payload or {}).get("meta", {}) if kind == "market" else (payload or {})
    return _day(source.get("generated_at") or entry.get("observed_at", ""))


def _summarize(entry: dict) -> dict:
    """列表只暴露选择器所需字段，完整口径由显式详情读取返回。"""
    return {key: entry[key] for key in ("id", "observed_at", "day", "identity", "context") if key in entry}


def _identity(kind: str, payload: dict) -> tuple[str, str]:
    """只按业务结果与保存内容判重，不让运行时长或观察时间产生重复记录。"""
    if kind == "longterm":
        state = payload.get("state")
        if state not in ("ready", "empty_config"):
            raise HistoryError("未就绪的总览不生成快照")
        return ("config" if state == "empty_config" else str(payload.get("config_fingerprint", ""))), ""
    overview = payload.get("overview") or {}
    if payload.get("snapshot_ready") is True and overview.get("trade_date") and overview.get("times"):
        return "market", str(overview["trade_date"])
    if isinstance(payload.get("review"), dict) and payload["review"].get("trade_date"):
        return "review", str(payload["review"]["trade_date"])
    raise HistoryError("未就绪的市场结果不生成快照")


def _atomic(path: Path, data: bytes) -> None:
    """在目标旁写完并刷盘后替换，失败不留半文件，不触碰上一份索引。"""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _index_path(kind: str) -> Path:
    return HISTORY_DIR / f"{kind}.json"


def _read_index(kind: str) -> dict:
    """只在持有对应看板锁时读索引，防止观察与追加交错。"""
    if kind not in KINDS:
        raise HistoryError("未知历史类型")
    path = _index_path(kind)
    if not path.exists():
        return {"schema_version": SCHEMA_VERSION, "kind": kind, "generation": None, "snapshots": []}
    try:
        value = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise HistoryError("历史索引无法读取，当前历史不完整") from exc
    if (not isinstance(value, dict) or value.get("schema_version") != SCHEMA_VERSION
            or value.get("kind") != kind or not isinstance(value.get("snapshots"), list)):
        raise HistoryError("历史索引格式无法识别")
    for entry in value["snapshots"]:
        if (not isinstance(entry, dict) or not isinstance(entry.get("id"), str)
                or not isinstance(entry.get("sha256"), str) or len(entry["sha256"]) != 64
                or not isinstance(entry.get("identity"), list)):
            raise HistoryError("历史索引缺少快照标识或摘要")
    return value


def _ensure_dir() -> None:
    """启动、首次读取或写入前创建独立快照目录，不依赖之前已有历史文件。"""
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)


def _start_generation(kind: str) -> str:
    """进程启动时预留独立代次，不在重启后复用任何旧索引中的快照。"""
    generation = os.urandom(12).hex()
    with _locks[kind]:
        # 镜像升级后首次启动可能还没有挂载卷里的 history 子目录。
        _ensure_dir()
        if _index_path(kind).exists():
            # 上次正常退出或残留的旧索引不删除，但也不能成为本进程的活跃历史。
            _read_index(kind)
        _atomic(_index_path(kind), _encode({"schema_version": SCHEMA_VERSION, "kind": kind,
                                            "generation": generation, "snapshots": []}))
    return generation


def begin_session() -> dict[str, str]:
    """由服务生命周期调用；先隔离旧索引，才启动可能追加快照的请求和任务。"""
    return {kind: _start_generation(kind) for kind in KINDS}


def _generation(kind: str) -> str:
    """未进入生命周期（如测试只调用路由）时按需建立，已进入则不能换回旧代次。"""
    index = _read_index(kind)
    if not isinstance(index.get("generation"), str) or len(index["generation"]) < 8:
        return _start_generation(kind)
    return index["generation"]


def record(kind: str, payload: dict, *, context: dict | None = None,
           source: str = "overview", refresh: dict | None = None) -> dict | None:
    """保存已成功读取的业务结果；幂等失败安全地返回，不覆盖任何已完成快照。

    长期总览记录完整服务端结果、生效规则及必要缓存元数据；市场快照还须包含
    当日复盘与各指数明细，缺一项不建立看似完整的快照。源失败原因仅作为
    观察备注，不混入业务结果或改变其判重。
    """
    if kind not in KINDS:
        raise HistoryError("未知历史类型")
    if kind == "market":
        if source not in ("overview", "refresh") or not isinstance(payload, dict):
            raise HistoryError("市场快照类型错误")
        if source == "overview" and payload.get("snapshot_ready") is not True:
            raise HistoryError("市场快照尚不完整")
    try:
        encoded = _encode(payload)
    except (TypeError, ValueError) as exc:
        raise HistoryError("结果无法序列化") from exc
    digest = hashlib.sha256(encoded).hexdigest()
    with _locks[kind]:
        generation = _generation(kind)
        index = _read_index(kind)
        identity = _identity(kind, payload)
        same = [item for item in index["snapshots"] if item["identity"] == list(identity)]
        if same and same[-1]["sha256"] == digest:
            return None
        observed = _now()
        day = _day(observed)
        if not same:
            number = len(index["snapshots"]) + 1
            snapshot_id = f"{generation[:12]}-{number:04d}"
        else:
            snapshot_id = f"{generation[:12]}-{digest[:12]}"
        entry = {"id": snapshot_id, "observed_at": observed, "day": day, "sha256": digest, "identity": list(identity)}
        if context:
            entry["context"] = context
        if refresh:
            entry["refresh"] = refresh
        # 旧文件先于索引落盘；同摘要不同上下文不覆盖原文件。
        _ensure_dir()
        name = f"{kind}-{snapshot_id}-{digest}.json"
        path = HISTORY_DIR / name
        if path.exists():
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise HistoryError("快照文件与索引摘要不一致")
        else:
            _atomic(path, encoded)
        index["snapshots"].append(entry)
        _atomic(_index_path(kind), _encode(index))
        return entry


def save_safely(kind: str, payload: dict, **kwargs) -> dict | None:
    """读取页的快照记录不允许破坏当前展示；由调用方另留错误日志。"""
    try:
        return record(kind, payload, **kwargs)
    except (HistoryError, OSError):
        return None


def list_snapshots(kind: str) -> dict:
    """返回本次运行按日月的轻量索引；日期只为分组，某日未留档不补造记录。"""
    with _locks[kind]:
        index = _read_index(kind)
        generation = _generation(kind)
        groups = {}
        try:
            for entry in reversed(index["snapshots"]):
                if not entry["id"].startswith(generation[:12] + "-"):
                    continue
                item = _summarize(entry)
                matched = _load_snapshot_core(kind, entry["id"], index, generation)
                day = matched["snapshot"]["day"]
                day_group = groups.setdefault(day, {"day": day, "snapshots": [], "review_ids": []})
                day_group["snapshots"].append({**item, "day": day})
                if kind == "market" and list(entry["identity"]) == ["review", day]:
                    day_group["review_ids"].append(entry["id"])
        except HistoryError:
            raise
        return {"schema_version": SCHEMA_VERSION, "kind": kind, "days": list(groups.values())}


def load_snapshot(kind: str, snapshot_id: str) -> dict:
    """严格读取不可变文件并核对 SHA-256，不按调用方给出的路径或类型切换看板。"""
    with _locks[kind]:
        return _load_snapshot_core(kind, snapshot_id, _read_index(kind), _generation(kind))


def _load_snapshot_core(kind: str, snapshot_id: str, index: dict, generation: str) -> dict:
    """核对同代索引中的原档与 sha；调用方须持有该类型读锁。"""
    entry = next((item for item in index["snapshots"]
                  if item["id"] == snapshot_id and item["id"].startswith(generation[:12] + "-")), None)
    if not entry:
        raise HistoryError("快照不存在，或不属于本次运行")
    path = HISTORY_DIR / f"{kind}-{entry['id']}-{entry['sha256']}.json"
    try:
        encoded = path.read_bytes()
    except OSError as exc:
        raise HistoryError("快照内容无法读取") from exc
    if hashlib.sha256(encoded).hexdigest() != entry["sha256"]:
        raise HistoryError("快照摘要校验失败，内容可能已改变")
    try:
        payload = json.loads(encoded.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise HistoryError("快照内容无法解析") from exc
    if not isinstance(payload, dict):
        raise HistoryError("快照内容格式错误")
    # 返回索引中的原始归档时点，不把原始数据的生成时间误当文件保存时间。
    day = _snapshot_day(kind, entry, payload)
    return {"snapshot": {**entry, "day": day}, "payload": payload}
