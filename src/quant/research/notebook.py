"""个人实验记录。一次提交同时保存输入快照、参数和实际输出，不依赖旧行情仍在线。"""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd

from quant.research.engine import Plan, Result, simulate
from quant.research.markets import Asset, MarketStore

ENGINE_VERSION = "daily-1"
DATA_ERRORS = (ValueError, RuntimeError, OSError, KeyError, sqlite3.Error)


def _json(data) -> str:
    return json.dumps(data, ensure_ascii=False, allow_nan=False)


def _frame(blob: bytes) -> pd.DataFrame:
    return pd.read_parquet(io.BytesIO(blob))


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Experiment:
    id: int
    title: str
    created: str
    demo: bool
    plan: Plan
    sources: dict[str, str]
    digests: dict[str, str]
    metrics: dict
    note: str
    version: str

    @property
    def assets(self) -> list[Asset]:
        return [Asset.from_key(key) for key in self.digests]


@dataclass(frozen=True)
class Monitor:
    run_id: int
    active: bool
    limit_dd: float
    through: str
    metrics: dict
    updated: str
    error: str
    warnings: tuple[str, ...]

    @property
    def breached(self) -> bool:
        return self.metrics.get("max_drawdown", 0) <= -self.limit_dd


def _pack(out: Result) -> tuple:
    curves = pd.DataFrame({"strategy": out.equity, "benchmark": out.benchmark})
    return (_json(out.metrics), _json(out.warnings), curves.to_parquet(),
            out.trades.to_parquet(), out.holdings.to_parquet())


def _unpack(row) -> Result:
    curves = _frame(row["curves"])
    return Result(equity=curves["strategy"], benchmark=curves["benchmark"],
                  trades=_frame(row["trades"]), holdings=_frame(row["holdings"]),
                  metrics=json.loads(row["metrics"]), warnings=json.loads(row["warnings"]))


def _experiment(row) -> Experiment:
    return Experiment(row["id"], row["title"], row["created"], bool(row["demo"]),
                      Plan(**json.loads(row["plan"])), json.loads(row["sources"]),
                      json.loads(row["digests"]), json.loads(row["metrics"]),
                      row["note"], row["version"])


_RUN_FIELDS = "id, title, created, demo, plan, sources, digests, metrics, note, version"


class Notebook:
    def __init__(self, root: Path):
        self.path = root / "data" / "research" / "notebook.sqlite3"

    @contextmanager
    def _connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.executescript("""
                CREATE TABLE IF NOT EXISTS snapshots(digest TEXT PRIMARY KEY, bars BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS runs(
                    id INTEGER PRIMARY KEY, title TEXT, created TEXT, demo INTEGER, plan TEXT,
                    sources TEXT, digests TEXT, metrics TEXT, note TEXT, version TEXT,
                    warnings TEXT, curves BLOB, trades BLOB, holdings BLOB);
                CREATE TABLE IF NOT EXISTS tracks(
                    run_id INTEGER PRIMARY KEY, active INTEGER, limit_dd REAL, through TEXT,
                    updated TEXT, error TEXT DEFAULT '', metrics TEXT DEFAULT '{}',
                    warnings TEXT, curves BLOB, trades BLOB, holdings BLOB);
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
            """)
            with db:
                yield db

    def setting(self, key: str, fallback=None):
        if not self.path.exists():
            return fallback
        with self._connection() as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else fallback

    def set_setting(self, key: str, value) -> None:
        with self._connection() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, _json(value)))

    def runs(self, demo: bool) -> list[Experiment]:
        if not self.path.exists():
            return []
        with self._connection() as db:
            return [_experiment(row) for row in db.execute(
                f"SELECT {_RUN_FIELDS} FROM runs WHERE demo=? ORDER BY id DESC", (demo,))]

    def save(self, plan: Plan, bars: dict[Asset, pd.DataFrame], *, demo: bool,
             title: str, sources: dict[str, str], note: str = "") -> Experiment:
        # 截止日以后的数据不能写进实验快照。早于起点的日线保留给指标预热。
        data = {a: frame.loc[:plan.end] for a, frame in bars.items()}
        out = simulate(plan, data)
        blobs = {a.key: frame.to_parquet() for a, frame in data.items()}
        digests = {key: hashlib.sha256(blob).hexdigest() for key, blob in blobs.items()}
        metrics, *tables = _pack(out)
        with self._connection() as db:
            db.executemany("INSERT OR IGNORE INTO snapshots VALUES(?,?)",
                           [(digests[key], blob) for key, blob in blobs.items()])
            cur = db.execute(f"INSERT INTO runs({_RUN_FIELDS},warnings,curves,trades,holdings) "
                             "VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (title, _now(), demo, _json(asdict(plan)), _json(sources),
                              _json(digests), metrics, note, ENGINE_VERSION, *tables))
            return _experiment(db.execute(f"SELECT {_RUN_FIELDS} FROM runs WHERE id=?",
                                          (cur.lastrowid,)).fetchone())

    def annotate(self, run_id: int, note: str):
        with self._connection() as db:
            db.execute("UPDATE runs SET note=? WHERE id=?", (note, run_id))

    def snapshot(self, run: Experiment) -> dict[Asset, pd.DataFrame]:
        data = {}
        with self._connection() as db:
            for key, digest in run.digests.items():
                row = db.execute("SELECT bars FROM snapshots WHERE digest=?", (digest,)).fetchone()
                if not row or hashlib.sha256(row[0]).hexdigest() != digest:
                    raise ValueError(f"{key} 的快照缺失或损坏")
                data[Asset.from_key(key)] = _frame(row[0])
        return data

    def result(self, run_id: int, *, tracking: bool = False) -> Result:
        with self._connection() as db:
            sql = "SELECT * FROM tracks WHERE run_id=?" if tracking else "SELECT * FROM runs WHERE id=?"
            row = db.execute(sql, (run_id,)).fetchone()
            if row is None or row["curves"] is None:
                raise ValueError("还没有这次实验的净值记录")
            return _unpack(row)

    def monitors(self, demo: bool) -> dict[int, Monitor]:
        if not self.path.exists():
            return {}
        with self._connection() as db:
            rows = db.execute("""
                SELECT run_id, active, limit_dd, through, t.metrics, updated, error, t.warnings
                FROM tracks t JOIN runs r ON t.run_id=r.id WHERE r.demo=? ORDER BY run_id DESC
            """, (demo,))
            return {r[0]: Monitor(r[0], bool(r[1]), r[2], r[3], json.loads(r[4]), r[5], r[6],
                                  tuple(json.loads(r[7] or "[]")))
                    for r in rows}

    def watch(self, run: Experiment, limit_dd: float, active: bool = True):
        if not 0 < limit_dd <= 1:
            raise ValueError("回撤提醒阈值应在 0 到 100% 之间")
        with self._connection() as db:
            db.execute("""
                INSERT INTO tracks(run_id,active,limit_dd,through,updated) VALUES(?,?,?,?,?)
                ON CONFLICT(run_id) DO UPDATE SET active=excluded.active, limit_dd=excluded.limit_dd
            """, (run.id, active, limit_dd, run.plan.end, _now()))

    def mark_error(self, run_id: int, message: str):
        with self._connection() as db:
            db.execute("UPDATE tracks SET error=?, updated=? WHERE run_id=? AND active=1",
                       (message, _now(), run_id))

    def advance(self, run: Experiment, store: MarketStore):
        """从回测之后另起本金，使用最新数据重放。重复运行替换报表，不叠加订单。"""
        with self._connection() as db:
            row = db.execute("SELECT active,through FROM tracks WHERE run_id=?", (run.id,)).fetchone()
        if row is None or not row[0]:
            raise ValueError("请先启用模拟跟踪")
        try:
            if run.version != ENGINE_VERSION:
                raise ValueError("引擎已升级，请复核参数并新建实验")
            for asset in run.assets:
                if asset.key in run.sources and store.source(asset, run.demo) != run.sources[asset.key]:
                    raise ValueError(f"{asset.label} 行情来源已变，请重新回测")
            current = {a: store.load(a, run.demo) for a in run.assets}
            # 仅推进到各标的都已覆盖的日期。一只标的仍在等待收盘时避免提前生成轮动单。
            if any(frame.empty for frame in current.values()):
                raise ValueError("有标的还没有行情")
            coverage = {a.symbol: frame.index[-1].date().isoformat() for a, frame in current.items()}
            through, latest = min(coverage.values()), max(coverage.values())
            warnings = []
            if through < latest:
                behind = "、".join(f"{s}（{day}）" for s, day in coverage.items() if day < latest)
                warnings.append(f"组合内最新日线已到 {latest}，{behind} 的行情仍未同步。"
                                f"全部标的共同覆盖到 {through}，请检查行情更新或停牌情况。")
            if max(through, run.plan.end) < row[1]:
                raise ValueError("行情日期早于上次跟踪结果，请检查本地数据")
            if through <= run.plan.end:
                through = run.plan.end
                values = None
            else:
                start = (pd.Timestamp(run.plan.end) + timedelta(days=1)).date().isoformat()
                plan = replace(run.plan, start=start, end=through)
                # 复权源可能整体重定基，统一用当前版本重算预热和跟踪期，避免拼接两套复权因子。
                if any(current[a].index[0] > f.index[0] for a, f in self.snapshot(run).items()):
                    raise ValueError("更新后的行情缺少原有预热区间，已保留上次结果")
                out = simulate(plan, current)
                out.warnings.extend(warnings)
                values = _pack(out)
            with self._connection() as db:
                if values is None:
                    db.execute("UPDATE tracks SET updated=?,error='',warnings=? "
                               "WHERE run_id=? AND active=1 AND through=?",
                               (_now(), _json(warnings), run.id, through))
                else:
                    db.execute("""UPDATE tracks SET metrics=?,warnings=?,curves=?,trades=?,holdings=?,
                                  through=?,updated=?,error='' WHERE run_id=? AND active=1 AND through<=?""",
                               (*values, through, _now(), run.id, through))
        except DATA_ERRORS as exc:
            self.mark_error(run.id, str(exc))
            raise
