# -*- coding: utf-8 -*-
"""第 14 周：送达状态与缺口记账（断网明确告知、恢复受控补传）。

要回答的课程问题是：
  「没有网络时，用户怎样知道操作已在本地记录、远端还没收到？」

本模块把「一条观测有没有到服务器」拆成两个互相独立的事实，绝不合并成一个
"在线/离线" 布尔值：

  本地状态（设备侧）  saved / lost        —— 由设备心跳自报的缓存计数得出
  远端状态（服务器侧）received / pending  —— 服务器只承认自己写入库的行

因此 "远端已收到" 只能由 HTTP 2xx + 落库成功证明；设备说"我发了"不算，
服务器说"库里有"才算。反过来，服务器看不到某条数据也不能说设备没记下来。

数据来源（全部是已有表 + 本模块新增的两张表，不改写第 10 周的观测语义）：
  device_status   设备心跳自报的缓存计数（pending / capacity / dropped / oldest）
  delivery_gaps   链路中断区间（缺口）：估计缺失、实际补传、确定丢失
  imu_data.from_cache 补传标记：原始观测时间保留，另外记录到达时间

三条不能含糊的规则（对应任务"当堂验证"三项）：
  1. 缓存中的数据不能显示成"远端已收到"   → pending 只报 local_saved；
  2. 缓存满 / 掉电导致丢失不能静默隐藏     → dropped_count 与 boot 变化都记账；
  3. 恢复后旧数据不能冒充实时             → from_cache 行保留原观测时间，
     另外记 queued_ms（设备内排队时长），且 /api/imu/latest 按观测时间取数
     （第 10 周已实现），本模块再显式标注送达状态。

控制命令与原始观测的保留策略不同（任务要求显式区分）：
  - 原始观测：越旧越有价值，允许延迟补传，不改观测时间；
  - 控制命令：过期就失去意义，必须在服务端判过期并丢弃，
    不允许设备恢复后"补执行"。有效期见 COMMAND_TTL_S。
"""

from __future__ import annotations

import os
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

# ==================== 可调参数 ====================

# 设备端节拍：SAMPLE_INTERVAL_MS=50、UPLOAD_BATCH_SIZE=10
# → 每 500ms 形成一次上传机会，即每秒 2 条记录。用于把"断网秒数"
# 换算成"估计缺失条数"。设备侧若改批次，这里要一起改。
RECORDS_PER_SECOND = 2.0

# 链路离线判定沿用第 10 周口径（LINK_OFFLINE_MS，默认 10s = 5 个轮询周期）。
DEFAULT_LINK_TTL_MS = 10000

# 控制命令有效期（秒）：超过即过期，服务端不再下发，设备恢复后也不补执行。
# 取 60s 是因为课程里的"取一次数据/拍一张图"是即时动作；
# 可用 COMMAND_TTL_S 覆盖，便于测试注入。
DEFAULT_COMMAND_TTL_S = 60

# 缺口最长统计窗口：超过 24 小时的区间按 24 小时截断并标注，
# 避免设备长期关机时估出一个荒谬的缺失条数。
MAX_GAP_SECONDS = 86400

GAP_STATUS_LABELS = {
    "recovering": "恢复中（等待补传）",
    "closed": "已补齐",
    "partial": "部分补回",
    "lost": "确认丢失",
    "open": "仍在中断",
}

DELIVERY_LABELS = {
    "remote_received": "远端已收到",
    "remote_received_late": "远端已收到（补传）",
    "local_saved": "本地已保存 · 远端待接收",
    "lost_dropped": "本地丢弃（缓存溢出）",
    "lost_reboot": "本地丢失（设备重启，缓存未持久化）",
    "unknown": "状态未知",
}

CACHE_LABELS = {
    "empty": "无待发送数据",
    "filling": "有数据待发送",
    "full": "缓存已满",
    "overflow": "缓存溢出中",
    "unknown": "设备未上报",
}


def now_epoch() -> float:
    """当前服务器时间（单独封装，便于测试注入）。"""
    return time.time()


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def config() -> Dict[str, int]:
    """本模块的两个阈值（毫秒 / 秒），可用环境变量覆盖。"""
    return {
        "link_ms": _env_int("LINK_OFFLINE_MS", DEFAULT_LINK_TTL_MS),
        "command_ttl_s": _env_int("COMMAND_TTL_S", DEFAULT_COMMAND_TTL_S),
    }


# ==================== 建表（幂等，只新增不改旧列） ====================

def ensure_schema(c: sqlite3.Cursor) -> None:
    """补齐第 14 周需要的列与表。

    与 init_db() 一样遵循"旧库升级不重建表、不丢历史数据"的原则：
      - imu_data 只加补传标记相关列；
      - device_status 只加缓存计数列；
      - delivery_gaps 是新表，独立于既有链路。
    """
    for table, column, decl in [
        # 补传标记：0=实时上报，1=断网期间存进设备缓存、恢复后补传。
        # 刻意不叫 replay：本仓库里 replay 已经表示"服务端演示回放数据"
        # （image_records.source='replay'），两种来源不能混为一谈。
        ("imu_data", "from_cache", "INTEGER NOT NULL DEFAULT 0"),
        # 设备本地滞留时长（send_uptime_ms - observed_uptime_ms），
        # 补传时它就是排队等待时间，单独存一列方便直接查 Top-N。
        ("imu_data", "queued_ms", "INTEGER"),
        # 该条所属缺口区间（delivery_gaps.id），无则为 NULL
        ("imu_data", "gap_id", "INTEGER"),
        # 设备心跳自报的缓存计数
        ("device_status", "pending_count", "INTEGER"),
        ("device_status", "buffer_capacity", "INTEGER"),
        ("device_status", "dropped_count", "INTEGER"),
        ("device_status", "oldest_observed_uptime_ms", "INTEGER"),
        ("device_status", "cache_updated_at", "REAL"),
        ("device_status", "reported_boot_id", "TEXT"),
    ]:
        existing = {row[1] for row in c.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    c.execute("""
        CREATE TABLE IF NOT EXISTS delivery_gaps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT NOT NULL,
            started_at REAL NOT NULL,      -- 最后一次确认链路可达的时刻
            detected_at REAL NOT NULL,     -- 服务器发现中断的时刻（=设备重连）
            closed_at REAL,                -- 补传结束（或判定丢失）的时刻
            status TEXT NOT NULL DEFAULT 'recovering',
            reason TEXT NOT NULL,          -- link_down / reboot
            expected_count INTEGER,        -- 按节拍估算的中断期观测条数
            pending_at_reconnect INTEGER,  -- 重连瞬间设备本地还留了多少条
            dropped_delta INTEGER DEFAULT 0, -- 期间设备自报的队满丢弃增量
            replayed_count INTEGER DEFAULT 0, -- 实际补传落库条数
            still_missing INTEGER,         -- 关闭时的净缺失（未保留、未补回）
            boot_id_before TEXT,
            boot_id_after TEXT,
            note TEXT
        )
    """)
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_gap_status
        ON delivery_gaps(status)
    """)


# ==================== 写入侧（由 app.py 在心跳/上报里调用） ====================

def _clamp_uint(value: Any, ceiling: int = 10 ** 9) -> Optional[int]:
    """心跳里的非负整数参数：非法值返回 None，绝不因脏数据拒绝请求。"""
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number < 0:
        return None
    return min(number, ceiling)


def record_cache_state(c: sqlite3.Cursor, device_id: str, now: float, *,
                       pending: Any, capacity: Any, dropped: Any,
                       oldest_uptime_ms: Any, boot_id: Optional[str]) -> None:
    """记录设备自报的缓存计数（只在设备真的上报了这些字段时调用）。

    这一组数字是服务器唯一能知道"本地已保存、远端未收到"的渠道，
    因此必须带时间戳（cache_updated_at）；超过链路 TTL 就按过期处理，
    不能拿旧心跳的 pending 当现状。
    """
    c.execute("""
        UPDATE device_status
        SET pending_count = ?,
            buffer_capacity = ?,
            dropped_count = ?,
            oldest_observed_uptime_ms = ?,
            cache_updated_at = ?,
            reported_boot_id = ?
        WHERE device_id = ?
    """, (_clamp_uint(pending), _clamp_uint(capacity), _clamp_uint(dropped),
          _clamp_uint(oldest_uptime_ms), now, boot_id, device_id))


def update_link_accounting(c: sqlite3.Cursor, device_id: str, now: float, *,
                           last_seen_at: Optional[float],
                           boot_id: Optional[str],
                           pending: Optional[int],
                           dropped: Optional[int],
                           link_ms: int) -> Optional[int]:
    """发现链路中断区间并开账；顺带关闭上一段已补齐的缺口。

    服务器无法在设备断网期间做任何事（请求根本进不来），
    所以"发现中断"必然发生在设备重新连上的这一次请求里：
    用上一次心跳时间与本次的差值回溯出中断起点。

    心跳与上报谁先到没有保证（心跳 2s 一次、上报 0.5s 一批），
    因此两条路径都要调用本函数：漏一边就会出现"断网 43 秒但缺口账本
    一条没有"的静默丢失。pending/dropped 只有心跳才带得上，上报路径
    传 None，表示"这一刻不知道设备手里还剩几条"，不猜。

    Args:
        last_seen_at: 本次请求之前记录的最后一次可达时间（必须在写库前读）
        pending: 设备自报的待发送条数；None 表示本次请求没带这个数
        dropped: 设备自报的累计队满丢弃；None 表示没带

    Returns:
        本次新开的缺口 id；没有新开（链路一直可达）时返回 None。
    """
    if last_seen_at is None:
        return None

    # 调用方在写库前读取上一次的 last_seen_at，同样在这里读到的是上一次心跳
    # 留下的 boot_id / dropped_count（record_cache_state 还没跑）。
    prior = c.execute(
        "SELECT boot_id, dropped_count FROM device_status WHERE device_id = ?",
        (device_id,),
    ).fetchone()
    prior_boot = prior[0] if prior else None
    prior_dropped = prior[1] if prior and prior[1] is not None else 0

    gap_s = now - float(last_seen_at)
    new_gap_id: Optional[int] = None

    if gap_s * 1000.0 > link_ms:
        # 上一段的 pending 如果没补完，先按"确认丢失"关掉，避免永远挂着。
        c.execute("""
            UPDATE delivery_gaps
            SET status = 'partial',
                closed_at = ?,
                still_missing = MAX(expected_count - replayed_count, 0)
            WHERE device_id = ? AND status = 'recovering'
        """, (now, device_id))

        capped = min(gap_s, MAX_GAP_SECONDS)
        expected = int(round(capped * RECORDS_PER_SECOND))
        reboot = bool(prior_boot and boot_id and prior_boot != boot_id)
        dropped_delta = 0
        if dropped is not None and dropped >= prior_dropped:
            dropped_delta = dropped - prior_dropped

        if reboot and pending == 0:
            # RAM 环形缓冲掉电即失；重启前待发送的数据一条都回不来，必须直说。
            # 仅当设备确认重启后也没有待发送数据时，本段缺口才当场就是终态：
            # closed_at 与 still_missing 必须随本条 INSERT 一起写下去，否则
            # 报告里会显示"缺失 0 条"，等于把掉电丢失静默隐藏。
            status, reason = "lost", "reboot"
            note = ("设备重启（boot_id 变化）：RAM 缓存不持久化，"
                    "重启前待发送的观测确认丢失，不做补传承诺。")
            still_missing = expected
            closed_at = now
        elif reboot:
            # 重启前的部分确实不可恢复，但如果本次还带得出 pending，说明重启后
            # 又攒了新的内存缓存，这些仍会补传。此时若整段判 lost，等于把还能
            # 补回的条数也算成丢失（缺失量虚高、replayed 永远是 0）。
            # pending 为 None（本次请求不带缓存计数）时同样先记 recovering，
            # 等后续心跳报出条数再由 close_gap_if_drained 结算。
            status, reason = "recovering", "reboot"
            if pending:
                unrecoverable = max(expected - int(pending), 0)
                note = (f"设备重启（boot_id 变化）：重启前 RAM 缓存不持久化，"
                        f"约 {unrecoverable} 条确认丢失、不做补传承诺；"
                        f"重启后新缓存的 {int(pending)} 条仍会补传，"
                        f"队列排空后结算。")
            else:
                note = ("设备重启（boot_id 变化）：重启前 RAM 缓存不持久化，"
                        "该部分观测确认丢失、不做补传承诺；本次请求未带缓存"
                        "计数，待心跳报出待发送条数后再结算。")
            still_missing = None
            closed_at = None
        else:
            status, reason = "recovering", "link_down"
            note = ("链路中断；设备侧缓存的条数将在恢复后补传，"
                    "溢出丢弃部分不可恢复。")
            still_missing = None
            closed_at = None

        c.execute("""
            INSERT INTO delivery_gaps (
                device_id, started_at, detected_at, closed_at, status, reason,
                expected_count, pending_at_reconnect, dropped_delta,
                still_missing, boot_id_before, boot_id_after, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (device_id, float(last_seen_at), now, closed_at, status, reason,
              expected, pending, dropped_delta, still_missing,
              prior_boot, boot_id, note))
        new_gap_id = c.lastrowid
    elif dropped is not None and dropped > prior_dropped:
        # 链路本次可达（没有新开缺口），但设备自报的累计丢弃比上次心跳大了。
        # 缺口往往是被"上报"先开账的（上报路径不带缓存计数，dropped_delta 只能
        # 记 0），若不在这里补记，队满丢掉的 N 条在缺口账本里就永远是 0——
        # 正是任务禁止的"队列异常静默隐藏"。增量挂到最近一个仍在恢复中的缺口；
        # 写库顺序上 record_cache_state 在本函数之后，所以不会与开账那次重复计算。
        row = c.execute("""
            SELECT id FROM delivery_gaps
            WHERE device_id = ? AND status = 'recovering'
            ORDER BY detected_at DESC LIMIT 1
        """, (device_id,)).fetchone()
        if row:
            c.execute("""
                UPDATE delivery_gaps
                SET dropped_delta = COALESCE(dropped_delta, 0) + ?
                WHERE id = ?
            """, (int(dropped) - int(prior_dropped), row[0]))
    return new_gap_id


def register_cache_arrival(c: sqlite3.Cursor, device_id: str, now: float,
                           gap_id: Optional[int]) -> Optional[int]:
    """缓存补传落库一条，就在当前恢复中的缺口上记一笔。

    只有真正写进 imu_data 的补传才计数；设备说"我发了一条"而服务器没落库，
    不算远端已收到。

    Returns:
        实际记账的缺口 id，供 imu_data.gap_id 反查；没有恢复中的缺口返回 None。
    """
    if gap_id is None:
        row = c.execute("""
            SELECT id FROM delivery_gaps
            WHERE device_id = ? AND status = 'recovering'
            ORDER BY detected_at DESC LIMIT 1
        """, (device_id,)).fetchone()
        if not row:
            return None
        gap_id = row[0]
    c.execute(
        "UPDATE delivery_gaps SET replayed_count = replayed_count + 1 WHERE id = ?",
        (gap_id,),
    )
    return gap_id


def close_gap_if_drained(c: sqlite3.Cursor, device_id: str, now: float,
                         pending: Optional[int]) -> None:
    """设备报告队列为空时结算缺口：区分"补齐 / 部分补回 / 确认丢失"。

    账目关系（缺一不可，否则就是静默隐藏丢失）：
      expected_count  = 缺口时长 × 每秒记录数（估算，不是承诺）
      dropped_delta   = 设备自报的队满丢弃，永久不可恢复
      recoverable     = expected_count - dropped_delta
      replayed_count  = 真正补传落库的条数
      still_missing   = expected_count - replayed_count（含丢弃与估算误差）
    """
    if pending is None or pending > 0:
        return
    rows = c.execute("""
        SELECT id, expected_count, dropped_delta, replayed_count
        FROM delivery_gaps WHERE device_id = ? AND status = 'recovering'
    """, (device_id,)).fetchall()
    for gap in rows:
        expected = int(gap[1] or 0)
        dropped = int(gap[2] or 0)
        replayed = int(gap[3] or 0)
        recoverable = max(expected - dropped, 0)
        still_missing = max(expected - replayed, 0)
        if replayed == 0:
            status = "lost"
        elif replayed >= recoverable:
            # 补回量达到可恢复上限；剩余缺口全部由已记账的丢弃解释。
            status = "closed" if still_missing == 0 else "partial"
        else:
            status = "partial"
        c.execute("""
            UPDATE delivery_gaps
            SET status = ?, closed_at = ?, still_missing = ?
            WHERE id = ?
        """, (status, now, still_missing, gap[0]))


# ==================== 控制命令有效期 ====================

def command_expiry(created_at: Optional[float], now: float,
                   ttl_s: int) -> Dict[str, Any]:
    """判断一条控制命令是否仍在有效期内。

    原始观测允许过期补传，控制命令不行——断网期间攒下的"取一次数据"
    在恢复后再执行，拿到的会是与当时意图无关的新数据，必须丢弃。
    缺 created_at 时判为过期（宁可不执行，也不执行一条意图不明的命令）。
    """
    if created_at is None:
        return {
            "expired": True,
            "reason": "no_created_at",
            "age_s": None,
            "ttl_s": ttl_s,
            "remaining_s": 0,
            "message": "命令缺少创建时间，无法判断有效期；不执行。",
        }
    age_s = max(0.0, now - float(created_at))
    remaining = ttl_s - age_s
    if remaining <= 0:
        return {
            "expired": True,
            "reason": "ttl_expired",
            "age_s": round(age_s, 1),
            "ttl_s": ttl_s,
            "remaining_s": 0,
            "message": (f"命令已创建 {age_s:.0f} 秒，超过 {ttl_s} 秒有效期；"
                        "过期控制命令不补执行。"),
        }
    return {
        "expired": False,
        "reason": "valid",
        "age_s": round(age_s, 1),
        "ttl_s": ttl_s,
        "remaining_s": round(remaining, 1),
        "message": f"命令有效，剩余 {remaining:.0f} 秒。",
    }


# ==================== 读取侧：报告 ====================

def _cache_state(ds: sqlite3.Row, now: float, link_ms: int) -> Dict[str, Any]:
    """把心跳自报的缓存计数翻译成给用户看的话。

    心跳过期时一律降级为 unknown：旧数字不代表现在还有数据待发送。
    """
    cache_at = ds["cache_updated_at"] if "cache_updated_at" in ds.keys() else None
    pending = ds["pending_count"] if "pending_count" in ds.keys() else None
    capacity = ds["buffer_capacity"] if "buffer_capacity" in ds.keys() else None
    dropped = ds["dropped_count"] if "dropped_count" in ds.keys() else None
    oldest = (ds["oldest_observed_uptime_ms"]
              if "oldest_observed_uptime_ms" in ds.keys() else None)

    if pending is None or cache_at is None or (now - float(cache_at)) * 1000.0 > link_ms:
        return {
            "state": "unknown",
            "label": CACHE_LABELS["unknown"],
            "pending": None,
            "capacity": capacity,
            "dropped": dropped,
            "oldest_observed_uptime_ms": oldest,
            "reported_at": cache_at,
            "stale": cache_at is not None,
        }

    if dropped is not None and dropped > 0:
        state = "overflow" if (capacity and pending >= capacity) else "filling"
    elif capacity and pending >= capacity:
        state = "full"
    elif pending > 0:
        state = "filling"
    else:
        state = "empty"

    return {
        "state": state,
        "label": CACHE_LABELS[state],
        "pending": pending,
        "capacity": capacity,
        "dropped": dropped,
        "oldest_observed_uptime_ms": oldest,
        "reported_at": cache_at,
        "stale": False,
    }


def _latest_delivery(conn: sqlite3.Connection, now: float) -> Optional[Dict[str, Any]]:
    """最新一条已落库观测的送达状态（按观测时间，不是按 id）。"""
    row = conn.execute("""
        SELECT * FROM imu_data
        ORDER BY COALESCE(observed_at, received_at, 0) DESC, id DESC
        LIMIT 1
    """).fetchone()
    if row is None:
        return None

    keys = row.keys()
    cached = bool(row["from_cache"]) if "from_cache" in keys else False
    observed_at = row["observed_at"] if "observed_at" in keys else None
    received_at = row["received_at"] if "received_at" in keys else None
    queued_ms = row["queued_ms"] if "queued_ms" in keys else None

    age_ms = None if observed_at is None else max(0.0, (now - float(observed_at)) * 1000.0)
    return {
        "id": row["id"],
        "observed_at": observed_at,
        "received_at": received_at,
        "from_cache": cached,
        "queued_ms": queued_ms,
        "age_ms": None if age_ms is None else int(round(age_ms)),
        # 补传行即使"观测时间最新"也必须显式标注，避免 UI 把旧数据当实时。
        "delivery_state": "remote_received_late" if cached else "remote_received",
        "delivery_label": DELIVERY_LABELS["remote_received_late" if cached
                                           else "remote_received"],
        "is_current": (not cached) and age_ms is not None and age_ms <= 5000.0,
    }


def _gaps(conn: sqlite3.Connection, limit: int = 10) -> List[Dict[str, Any]]:
    rows = conn.execute("""
        SELECT * FROM delivery_gaps ORDER BY detected_at DESC LIMIT ?
    """, (limit,)).fetchall()
    out = []
    for g in rows:
        status = g["status"]
        out.append({
            "id": g["id"],
            "started_at": g["started_at"],
            "detected_at": g["detected_at"],
            "closed_at": g["closed_at"],
            "status": status,
            "status_label": GAP_STATUS_LABELS.get(status, status),
            "reason": g["reason"],
            "gap_seconds": round(g["detected_at"] - g["started_at"], 1),
            "expected_count": g["expected_count"],
            "pending_at_reconnect": g["pending_at_reconnect"],
            "dropped_delta": g["dropped_delta"],
            "replayed_count": g["replayed_count"],
            "still_missing": g["still_missing"],
            "boot_id_before": g["boot_id_before"],
            "boot_id_after": g["boot_id_after"],
            "note": g["note"],
        })
    return out


def _recovered_summary(conn: sqlite3.Connection) -> Dict[str, Any]:
    """补传数据总量与最长排队时长——证明"原始时间保留、另记补传时间"。"""
    row = conn.execute("""
        SELECT COUNT(*) AS n,
               MAX(COALESCE(queued_ms, 0)) AS max_q,
               AVG(COALESCE(queued_ms, 0)) AS avg_q
        FROM imu_data WHERE COALESCE(from_cache, 0) = 1
    """).fetchone()
    count = row[0] or 0
    return {
        "count": count,
        "max_queued_ms": int(row[1]) if count else 0,
        "avg_queued_ms": int(round(row[2])) if count else 0,
        "note": "补传行的观测时间未被改写，received_at 即补传到达时间。",
    }


def build_report(db_path: str, now: Optional[float] = None,
                 ttl: Optional[Dict[str, int]] = None,
                 device_id: str = "esp32-s3-eye") -> Dict[str, Any]:
    """构造送达状态报告；纯读，不改任何观测。

    Args:
        db_path: SQLite 路径
        now: 测试注入的服务器时间
        ttl: 覆盖阈值（link_ms / command_ttl_s）
        device_id: 目标设备
    """
    now = now_epoch() if now is None else float(now)
    cfg = config() if ttl is None else {**config(), **ttl}
    link_ms = cfg["link_ms"]

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        ds = None
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                        "AND name='device_status'").fetchone():
            ds = conn.execute(
                "SELECT * FROM device_status WHERE device_id = ?",
                (device_id,)).fetchone()

        cache = _cache_state(ds, now, link_ms) if ds is not None else {
            "state": "unknown", "label": CACHE_LABELS["unknown"],
            "pending": None, "capacity": None, "dropped": None,
            "oldest_observed_uptime_ms": None, "reported_at": None,
            "stale": False,
        }

        last_seen = ds["last_seen_at"] if ds is not None else None
        link_age_ms = None if last_seen is None else (now - float(last_seen)) * 1000.0
        online = link_age_ms is not None and link_age_ms <= link_ms

        has_gaps = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                "AND name='delivery_gaps'").fetchone() is not None
        gaps = _gaps(conn) if has_gaps else []
        latest = _latest_delivery(conn, now)
        replay_summary = _recovered_summary(conn)
    finally:
        conn.close()

    # 双重状态表达：本地与远端各说一件事，拼起来才是完整答案。
    if cache["pending"]:
        overall = "local_saved"
        overall_label = DELIVERY_LABELS["local_saved"]
    elif latest and latest["delivery_state"] == "remote_received_late":
        overall = "recovering"
        overall_label = "已恢复，正在补传历史数据"
    elif online and latest:
        overall = "remote_received"
        overall_label = DELIVERY_LABELS["remote_received"]
    elif not online:
        overall = "offline"
        overall_label = "链路离线；本地是否已记录取决于设备缓存状态"
    else:
        overall = "unknown"
        overall_label = DELIVERY_LABELS["unknown"]

    lost_total = cache["dropped"] or 0
    gap_missing = sum(g["still_missing"] or 0 for g in gaps)
    open_gap = next((g for g in gaps if g["status"] in ("recovering", "open")), None)

    return {
        "server_time": now,
        "generated_at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
        "device_id": device_id,
        "ttl": cfg,
        "link": {
            "online": bool(online),
            "last_seen_at": last_seen,
            "age_ms": None if link_age_ms is None else int(round(link_age_ms)),
            "note": "在线只代表服务器近期收到过设备请求，不代表每条观测都已落库。",
        },
        "cache": cache,
        "latest": latest,
        "open_gap": open_gap,
        "gaps": gaps,
        "recovered": replay_summary,
        "overall": {"state": overall, "label": overall_label},
        "loss": {
            "dropped_reported": lost_total,
            "gap_missing_recorded": gap_missing,
            "silent": bool(lost_total == 0 and gap_missing == 0),
            "note": ("缓存溢出与重启丢失都会在这里累计；"
                     "只要不是 0，页面必须显式提示，不能静默隐藏。"),
        },
        "policy": {
            "raw_observation": "允许延迟补传；观测时间以设备单调时钟为准，补传不改写。",
            "control_command": (f"有效期 {cfg['command_ttl_s']} 秒；过期命令在服务端判过期，"
                                "设备恢复后不补执行。"),
            "buffer_media": "设备侧为 RAM 环形缓冲，掉电/重启不保留（已在缺口账目中如实标注）。",
            "dual_link": "本项目无 4G 模组，双链路切换未验证；断网/恢复用受控事件注入覆盖。",
        },
    }


def pending_commands(db_path: str, now: Optional[float] = None,
                     ttl: Optional[Dict[str, int]] = None) -> List[Dict[str, Any]]:
    """列出待下发命令及其有效期判定（供状态页与测试使用）。

    只读：真正把过期命令就地置为 timeout（并在 error_msg 里写明"命令过期"）
    的动作留在 app.py 的心跳路径上，这样状态页刷新多少次都不会改变任务结果。
    """
    now = now_epoch() if now is None else float(now)
    cfg = config() if ttl is None else {**config(), **ttl}
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("""
            SELECT request_id, sensor, status, created_at FROM collection_tasks
            WHERE status IN ('pending', 'sent')
            ORDER BY created_at ASC LIMIT 20
        """).fetchall()
    finally:
        conn.close()

    out = []
    for row in rows:
        info = command_expiry(row["created_at"], now, cfg["command_ttl_s"])
        out.append({
            "request_id": row["request_id"],
            "sensor": row["sensor"],
            "status": row["status"],
            **info,
        })
    return out
