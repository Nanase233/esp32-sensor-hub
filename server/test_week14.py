# -*- coding: utf-8 -*-
"""第 14 周验收测试：断网明确告知，恢复后正确补传。

课程问题：没有网络时，用户怎样知道操作已在本地记录、远端还没收到？

覆盖（24 项）：
  1. 建表幂等：ensure_schema 可重复执行，第 14 周列与表齐备；
  2. 旧固件兼容：心跳不带缓存参数 → 状态"未知"，服务器不谎称"本地已保存"；
  3. 实时上报：from_cache 默认 0，queued_ms 为空；
  4. 补传上报：from_cache=1，queued_ms=设备内排队时长；
  5. 补传不改写观测时间（沿用第 10 周单调时钟换算式）；
  6. /api/imu/latest 暴露 from_cache；
  7. /api/imu/history 暴露 from_cache / queued_ms；
  8. 断网重连自动开账：reason=link_down，expected≈中断秒数×每秒条数；
  9. 中断区间在写库前量出：gap_seconds 贴近注入值（不被本次心跳覆盖）；
 10. 补传落库逐条计入 replayed_count；
 11. 队列排空且全部补回 → 缺口结算 closed，still_missing=0；
 12. 队满丢弃有账：dropped_delta 记录，结算 partial，缺失量不为 0；
 13. 一条都没补回 → 结算 lost，缺失量等于估算值；
 14. boot_id 变化且重启后无新缓存 → reason=reboot、status=lost，明确"不做补传承诺"；
 15. 上一段未补齐的 recovering 被新中断收尾，不会永远挂着；
 16. /api/delivery 报告结构完整（link/cache/latest/gaps/loss/policy）；
 17. 有丢失时 loss.silent=false —— 缓存满/掉电不得静默隐藏；
 18. 控制命令超有效期 → 就地 timeout + "命令过期：" 留痕，恢复后不补执行；
 19. 原始观测不受命令有效期约束：断网 3 分钟后补传仍落库并标 from_cache；
 20. /api/delivery 纯读：反复刷新不改变任何账目；
 21. 跨重启仍带新缓存 → 缺口记 recovering，补传照常计入 replayed_count；
 22. 上述缺口排空后结算 partial，缺失量扣除已补回条数（不高估丢失）；
 23. 恢复后第一个请求是上报（不带缓存计数）也要量出中断，缺口不得漏记；
 24. 上报先开账的缺口仍由后续心跳结算，不会永远挂着。

运行（不依赖已启动的服务器，进程内 Flask test_client）：
    cd server
    python test_week14.py

隔离：数据库与交互日志重定向到临时目录，不影响正在运行的服务。
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TMP_DIR = tempfile.mkdtemp(prefix="week14-")
os.environ["INTERACTION_LOG"] = os.path.join(TMP_DIR, "interaction.log")
os.environ["COMMAND_TTL_S"] = "60"
os.environ["LINK_OFFLINE_MS"] = "10000"
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
sys.path.insert(0, HERE)

import app as server_app                 # noqa: E402
import delivery_state as delivery_mod     # noqa: E402

DEVICE = "esp32-s3-eye"
BUFCAP = 256
# 设备端 boot_id 由 sampling_state.c 用 "%08lx" 生成，是 8 位十六进制；
# 服务端也按这个格式校验（非法值一律当"未知"），测试必须用同形状的值。
BOOT_1 = "1a2b3c4d"
BOOT_2 = "5e6f7a8b"
BOOT_3 = "c0ffee00"
BOOT_4 = "a1b2c3d4"
BOOT_5 = "deadbeef"
BOOT_6 = "b00b1e0f"
BOOT_7 = "feedf00d"
BOOT_8 = "0ff1ce00"
EVIDENCE_PATH = os.environ.get("WEEK14_EVIDENCE", "week14_evidence.json").strip()
EVIDENCE = []
PASS_COUNT = 0
FAIL_COUNT = 0


def report(name, ok, detail="", attribution="server", **extra):
    """记录用例并写入原始证据（验收时可直接出示）。"""
    global PASS_COUNT, FAIL_COUNT
    if ok:
        PASS_COUNT += 1
        print(f"[PASS] {name}" + (f"  -- {detail}" if detail else ""))
    else:
        FAIL_COUNT += 1
        print(f"[FAIL] {name}" + (f"  -- {detail}" if detail else ""))
    EVIDENCE.append({
        "case": name,
        "pass": bool(ok),
        "detail": detail,
        "attribution": attribution,
        "recorded_at": time.time(),
        **extra,
    })


# ==================== 测试环境 ====================

server_app.DB_FILE = os.path.join(TMP_DIR, "test.db")
server_app.IMAGE_DIR = os.path.join(TMP_DIR, "images")
os.makedirs(server_app.IMAGE_DIR, exist_ok=True)
server_app.init_db()
client = server_app.app.test_client()


def db():
    conn = sqlite3.connect(server_app.DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def heartbeat(boot=None, pend=None, bufcap=None, drop=None, oldest=None, up=None):
    """模拟设备 2s 轮询心跳；None 表示该参数不发（旧固件行为）。"""
    parts = [f"device_id={DEVICE}", "imu=ok", "err=none", "fails=0",
             "cap=imu,cam,key,led"]
    for key, value in (("boot", boot), ("pend", pend), ("bufcap", bufcap),
                       ("drop", drop), ("oldest", oldest), ("up", up)):
        if value is not None:
            parts.append(f"{key}={value}")
    return client.get("/api/collect/pending?" + "&".join(parts))


def backdate_last_seen(seconds):
    """把上次心跳时间往前推，模拟设备断网了若干秒。"""
    conn = db()
    conn.execute("UPDATE device_status SET last_seen_at=? WHERE device_id=?",
                 (time.time() - seconds, DEVICE))
    conn.commit()
    conn.close()


def gaps():
    conn = db()
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM delivery_gaps ORDER BY detected_at ASC")]
    conn.close()
    return rows


def reset_records():
    """清掉观测与缺口账，让每个用例从干净状态开始（不动 device_status）。"""
    conn = db()
    conn.execute("DELETE FROM imu_data")
    conn.execute("DELETE FROM delivery_gaps")
    conn.commit()
    conn.close()


def post_imu(**fields):
    payload = {"timestamp": int(time.time() * 1000), "ax": 0.02,
               "ay": 0.01, "az": 1.0}
    payload.update(fields)
    return client.post("/api/imu", json=payload)


def report_json():
    return client.get("/api/delivery").get_json()


# ==================== T1 建表幂等 ====================

conn = db()
cur = conn.cursor()
before = {r[0] for r in cur.execute("SELECT id FROM delivery_gaps")}
delivery_mod.ensure_schema(cur)
delivery_mod.ensure_schema(cur)          # 第二次也不能报 duplicate column
after = {r[0] for r in cur.execute("SELECT id FROM delivery_gaps")}
imu_cols = {r[1] for r in cur.execute("PRAGMA table_info(imu_data)")}
ds_cols = {r[1] for r in cur.execute("PRAGMA table_info(device_status)")}
conn.commit()
conn.close()

need_imu = {"from_cache", "queued_ms", "gap_id"}
need_ds = {"pending_count", "buffer_capacity", "dropped_count",
           "oldest_observed_uptime_ms", "cache_updated_at", "reported_boot_id"}
report("T1 ensure_schema 幂等且第 14 周列/表齐备",
       before == after and need_imu <= imu_cols and need_ds <= ds_cols,
       f"imu_data+{sorted(need_imu & imu_cols)} device_status+{len(need_ds & ds_cols)} 列")

# ==================== T2 旧固件心跳不谎称"本地已保存" ====================

resp = heartbeat()                       # 只有 imu/err/fails/cap，无 pend/boot
body = report_json()
cache = body["cache"]
report("T2 旧固件无缓存参数 → cache.state=unknown，不臆断本地已保存",
       resp.status_code == 200 and cache["state"] == "unknown"
       and cache["pending"] is None and cache["capacity"] is None,
       f"state={cache['state']} pending={cache['pending']} label={cache['label']}",
       cache=cache)

# ==================== T3 实时上报 from_cache=0 ====================

resp = post_imu(observed_uptime_ms=100000, send_uptime_ms=100060, boot_id=BOOT_1)
body = resp.get_json()
conn = db()
row = conn.execute("SELECT * FROM imu_data WHERE id=?", (body["data_id"],)).fetchone()
conn.close()
report("T3 实时上报不带 from_cache → 落库 from_cache=0、queued_ms 为空",
       resp.status_code == 201 and body["from_cache"] is False
       and row["from_cache"] == 0 and row["queued_ms"] is None,
       f"from_cache={row['from_cache']} queued_ms={row['queued_ms']}",
       attribution="device+server")

# ==================== T4 补传上报 from_cache=1 + queued_ms ====================

resp = post_imu(observed_uptime_ms=100000, send_uptime_ms=130000,
                boot_id=BOOT_1, from_cache=True)
body = resp.get_json()
conn = db()
row = conn.execute("SELECT * FROM imu_data WHERE id=?", (body["data_id"],)).fetchone()
conn.close()
report("T4 from_cache=true → 落库标记 1，queued_ms=send-observed（设备内排队 30s）",
       resp.status_code == 201 and body["from_cache"] is True
       and row["from_cache"] == 1 and row["queued_ms"] == 30000,
       f"queued_ms={row['queued_ms']}",
       attribution="device+server")

# ==================== T5 补传不改写观测时间 ====================

live = post_imu(observed_uptime_ms=200000, send_uptime_ms=200050,
                boot_id=BOOT_1).get_json()
late = post_imu(observed_uptime_ms=100000, send_uptime_ms=200050,
                boot_id=BOOT_1, from_cache=True).get_json()
drift = abs((live["observed_at"] - late["observed_at"]) - 100.0)
report("T5 补传保留原始观测时间（观测差=设备单调时钟差，不被到达时间顶掉）",
       drift <= 0.5 and late["received_at"] > live["received_at"],
       f"observed_at 差={live['observed_at'] - late['observed_at']:.3f}s（应为 100s）",
       live_observed=live["observed_at"], late_observed=late["observed_at"])

# ==================== T6 /api/imu/latest 暴露 from_cache ====================

# 恢复后缓存里最新那条的观测时间可能比"实时"那条还新；
# 这样的行必须显式标成补传，不能因为观测时间新就被当成实时数据。
# 设备端排队极短（50ms）的补传：观测时间就是全场最新，最容易冒充实时。
late2 = post_imu(observed_uptime_ms=400000, send_uptime_ms=400050,
                 boot_id=BOOT_1, from_cache=True).get_json()
body = client.get("/api/imu/latest").get_json()
view = report_json()["latest"]
report("T6 /api/imu/latest 暴露 from_cache；观测最新的补传行仍标为补传",
       body.get("from_cache") == 1 and body.get("queued_ms") == 50
       and body.get("age_basis") == "device_transit"
       and view["id"] == late2["data_id"]
       and view["delivery_state"] == "remote_received_late"
       and view["is_current"] is False,
       f"from_cache={body.get('from_cache')} queued_ms={body.get('queued_ms')} "
       f"delivery_state={view['delivery_state']} is_current={view['is_current']}",
       latest=body, latest_view=view)

# ==================== T7 /api/imu/history 暴露补传字段 ====================

body = client.get("/api/imu/history?limit=50").get_json()
rows = body.get("data", [])
cached = [r for r in rows if r.get("from_cache") == 1]
report("T7 /api/imu/history 每条都带 from_cache/queued_ms，可筛出补传",
       all("from_cache" in r and "queued_ms" in r for r in rows)
       and len(cached) >= 2,
       f"共 {len(rows)} 条，其中补传 {len(cached)} 条",
       history_counts={"total": len(rows), "from_cache": len(cached)})

# ==================== T8/T9 断网重连开账 ====================

reset_records()
conn = db()
conn.execute("UPDATE device_status SET pending_count=NULL, cache_updated_at=NULL,"
             " reported_boot_id=NULL, dropped_count=NULL WHERE device_id=?", (DEVICE,))
conn.commit()
conn.close()
heartbeat(boot=BOOT_2, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=1000)
backdate_last_seen(30)                   # 断网 30 秒
resp = heartbeat(boot=BOOT_2, pend=20, bufcap=BUFCAP, drop=0, oldest=8000, up=99000)
gap = gaps()[-1]
expected = int(round(30 * delivery_mod.RECORDS_PER_SECOND))
report("T8 断网 30s 重连自动开账：reason=link_down，expected≈秒数×2",
       resp.status_code == 200 and gap["reason"] == "link_down"
       and gap["status"] == "recovering" and gap["expected_count"] == expected
       and gap["pending_at_reconnect"] == 20,
       f"expected={gap['expected_count']} pending_at_reconnect="
       f"{gap['pending_at_reconnect']}",
       gap=dict(gap))
report("T9 中断区间在写库前量出：中断时长贴近注入的 30s",
       29.5 <= (gap["detected_at"] - gap["started_at"]) <= 31.0,
       f"detected-started={gap['detected_at'] - gap['started_at']:.2f}s"
       f"（注入 30s；若 last_seen 先被本次心跳刷掉就会≈0s）",
       gap_seconds=round(gap["detected_at"] - gap["started_at"], 3))

# ==================== T10 补传逐条计数（少补不得判"已补齐"） ====================

for i in range(20):
    post_imu(observed_uptime_ms=8000 + i * 500, send_uptime_ms=40000,
             boot_id=BOOT_2, from_cache=True)
heartbeat(boot=BOOT_2, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=50000)
gap = gaps()[-1]
report("T10 每条补传落库都计入 replayed_count；只补回一部分不得判 closed",
       gap["replayed_count"] == 20 and gap["status"] == "partial"
       and gap["still_missing"] == gap["expected_count"] - 20,
       f"replayed={gap['replayed_count']} / expected={gap['expected_count']} "
       f"status={gap['status']} still_missing={gap['still_missing']}",
       attribution="device+server", partial_gap=dict(gap))

# ==================== T11 全部补齐 → closed，still_missing=0 ====================

# 换一个物理自洽的场景：断网 11s × 2 条/s = 22 条，设备确实缓存 22 条并全部补回。
# （T8/T10 那种 pending 远小于 expected 的组合，按设计就只能判 partial。）
reset_records()
heartbeat(boot=BOOT_2, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=1000)
backdate_last_seen(11)
heartbeat(boot=BOOT_2, pend=22, bufcap=BUFCAP, drop=0, oldest=6000, up=20000)
for i in range(22):
    post_imu(observed_uptime_ms=6000 + i * 500, send_uptime_ms=14000 + i * 500,
             boot_id=BOOT_2, from_cache=True)
heartbeat(boot=BOOT_2, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=35000)
gap = gaps()[-1]
report("T11 队列排空且补回达标 → 缺口结算 closed，still_missing=0",
       gap["status"] == "closed" and gap["still_missing"] == 0
       and gap["closed_at"] is not None and gap["replayed_count"] == 22,
       f"expected={gap['expected_count']} replayed={gap['replayed_count']} "
       f"status={gap['status']} still_missing={gap['still_missing']}",
       closed_gap=dict(gap))

# ==================== T12 队满丢弃有账 → partial，缺失不静默 ====================

reset_records()
heartbeat(boot=BOOT_2, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=1000)
backdate_last_seen(60)                   # 断网 60s → 估算 120 条，其中 10 条队满丢弃
heartbeat(boot=BOOT_2, pend=BUFCAP, bufcap=BUFCAP, drop=10, oldest=1000, up=70000)
gap = gaps()[-1]
for i in range(100):                     # 只补回 100 条，其余因队满永久丢弃
    post_imu(observed_uptime_ms=1000 + i * 500, send_uptime_ms=80000,
             boot_id=BOOT_2, from_cache=True)
heartbeat(boot=BOOT_2, pend=0, bufcap=BUFCAP, drop=10, oldest=0, up=81000)
gap = gaps()[-1]
report("T12 队满丢弃计入 dropped_delta，结算 partial 且 still_missing>0",
       gap["dropped_delta"] == 10 and gap["status"] == "partial"
       and gap["replayed_count"] == 100 and gap["still_missing"] == 20,
       f"expected={gap['expected_count']} dropped={gap['dropped_delta']} "
       f"replayed={gap['replayed_count']} still_missing={gap['still_missing']}",
       overflow_gap=dict(gap))

# ==================== T13 一条都没补回 → lost ====================

reset_records()
heartbeat(boot=BOOT_3, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=1000)
backdate_last_seen(20)
# 重连时设备说缓存空了（例如已被人为清空）：一条也没补上来
heartbeat(boot=BOOT_3, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=30000)
gap = gaps()[-1]
report("T13 重连后队列为空且零补传 → 结算 lost，缺失量等于估算值",
       gap["status"] == "lost" and gap["replayed_count"] == 0
       and gap["still_missing"] == gap["expected_count"],
       f"status={gap['status']} expected={gap['expected_count']} "
       f"still_missing={gap['still_missing']}")

# ==================== T14 boot_id 变化 → 重启判定，不做补传承诺 ====================

reset_records()
heartbeat(boot=BOOT_4, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=1000)
backdate_last_seen(25)
# 重启后设备也没有待发送数据（pend=0）：这一段确实一条都回不来
heartbeat(boot=BOOT_5, pend=0, bufcap=BUFCAP, drop=0, oldest=1000, up=2000)
gap = gaps()[-1]
report("T14 boot_id 变化且无新缓存判为重启：reason=reboot、status=lost、不承诺补传",
       gap["reason"] == "reboot" and gap["status"] == "lost"
       and gap["boot_id_before"] == BOOT_4 and gap["boot_id_after"] == BOOT_5
       and gap["still_missing"] == gap["expected_count"]
       and "重启" in (gap["note"] or "") and "不做补传承诺" in (gap["note"] or ""),
       f"reason={gap['reason']} status={gap['status']} "
       f"boot {gap['boot_id_before']}->{gap['boot_id_after']}",
       reboot_gap=dict(gap))

# ==================== T15 上一段未补齐的 recovering 被新中断收尾 ====================

reset_records()
heartbeat(boot=BOOT_6, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=1000)
backdate_last_seen(15)
heartbeat(boot=BOOT_6, pend=30, bufcap=BUFCAP, drop=0, oldest=1000, up=30000)
first = gaps()[0]
backdate_last_seen(40)                   # 第一次中断没补传就再次断网
heartbeat(boot=BOOT_6, pend=30, bufcap=BUFCAP, drop=0, oldest=1000, up=90000)
now_first = [g for g in gaps() if g["id"] == first["id"]][0]
report("T15 上一段未补齐的 recovering 被新中断收尾为 partial，不会永远挂着",
       now_first["status"] == "partial"
       and now_first["still_missing"] == now_first["expected_count"]
       and len(gaps()) == 2,
       f"旧段 status={now_first['status']} still_missing="
       f"{now_first['still_missing']}，新段已开账")

# ==================== T16 /api/delivery 结构完整 ====================

body = report_json()
keys = {"server_time", "generated_at", "device_id", "ttl", "link", "cache",
        "latest", "open_gap", "gaps", "recovered", "overall", "loss", "policy"}
missing = keys - set(body.keys())
report("T16 /api/delivery 返回完整双重状态报告",
       not missing and "state" in body["overall"] and "label" in body["overall"]
       and body["policy"].get("raw_observation")
       and body["policy"].get("control_command"),
       f"缺失字段={sorted(missing) or '无'}，overall={body['overall']['state']}",
       overall=body["overall"], policy=body["policy"])

# ==================== T17 有丢失时不得静默 ====================

body = report_json()
loss = body["loss"]
total_missing = sum(g["still_missing"] or 0 for g in body["gaps"])
report("T17 存在缺失时 loss.silent=false，缺失量与丢弃量分别列明",
       total_missing > 0 and loss["silent"] is False
       and loss["gap_missing_recorded"] == total_missing
       and "静默" in loss["note"],
       f"dropped_reported={loss['dropped_reported']} "
       f"gap_missing_recorded={loss['gap_missing_recorded']} silent={loss['silent']}",
       loss=loss)

# ==================== T18 控制命令有效期（过期不补执行） ====================

resp = client.post("/api/collect", json={"sensor": "imu", "device_id": DEVICE})
req_id = resp.get_json()["request_id"]
conn = db()
conn.execute("UPDATE collection_tasks SET created_at=? WHERE request_id=?",
             (time.time() - 300, req_id))     # 这条命令已经躺在队列里 5 分钟
conn.commit()
conn.close()
heartbeat(boot=BOOT_6, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=100000)
conn = db()
task = conn.execute("SELECT status, error_msg FROM collection_tasks "
                    "WHERE request_id=?", (req_id,)).fetchone()
conn.close()
report("T18 超有效期的控制命令就地 timeout + 留痕，设备恢复后不补执行",
       task["status"] == "timeout"
       and (task["error_msg"] or "").startswith(server_app.COMMAND_EXPIRED_PREFIX),
       f"status={task['status']} error_msg={task['error_msg']}",
       attribution="server", command_ttl=delivery_mod.config()["command_ttl_s"])

# ==================== T19 原始观测不受命令有效期约束 ====================

reset_records()
heartbeat(boot=BOOT_7, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=1000)
backdate_last_seen(180)                  # 断网 3 分钟，远超命令有效期
# 设备重连先走 2s 轮询心跳（此时服务端开账），再补传缓存里那条旧观测
heartbeat(boot=BOOT_7, pend=1, bufcap=BUFCAP, drop=0, oldest=5000, up=185000)
resp = post_imu(observed_uptime_ms=5000, send_uptime_ms=185000,
                boot_id=BOOT_7, from_cache=True)
body = resp.get_json()
heartbeat(boot=BOOT_7, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=186000)
gap = gaps()[-1]
conn = db()
row = conn.execute("SELECT observed_at, received_at FROM imu_data WHERE id=?",
                   (body["data_id"],)).fetchone()
conn.close()
stale_s = row["received_at"] - row["observed_at"]
# 同样 180 秒前的东西：观测照收，控制命令必须作废
cmd = delivery_mod.command_expiry(row["received_at"] - 180, time.time(),
                                  delivery_mod.config()["command_ttl_s"])
report("T19 旧观测仍可补传且不改观测时间；同龄控制命令判过期（保留策略不同）",
       resp.status_code == 201 and body["from_cache"] is True
       and body["queued_ms"] == 180000 and 179.0 <= stale_s <= 181.0
       and gap["replayed_count"] == 1 and cmd["expired"] is True,
       f"补传观测滞留 {stale_s:.1f}s 仍落库；同龄命令 expired={cmd['expired']}"
       f"（{cmd['reason']}），gap.replayed_count={gap['replayed_count']}",
       attribution="device+server", observed_stale_s=round(stale_s, 1),
       command_expiry=cmd, policy_diff=report_json()["policy"])

# ==================== T20 /api/delivery 纯读 ====================

conn = db()
snap_gap = [(r["id"], r["status"], r["replayed_count"], r["still_missing"])
            for r in conn.execute("SELECT * FROM delivery_gaps ORDER BY id")]
snap_imu = conn.execute("SELECT COUNT(*) FROM imu_data").fetchone()[0]
conn.close()
for _ in range(5):
    report_json()
    client.get("/api/sources")
conn = db()
after_gap = [(r["id"], r["status"], r["replayed_count"], r["still_missing"])
             for r in conn.execute("SELECT * FROM delivery_gaps")]
after_imu = conn.execute("SELECT COUNT(*) FROM imu_data").fetchone()[0]
conn.close()
report("T20 /api/delivery 与 /api/sources 纯读，反复刷新不改动任何账目",
       snap_gap == after_gap and snap_imu == after_imu,
       f"缺口账本 {len(after_gap)} 段不变，imu_data {after_imu} 行不变")

# ==================== T21 跨重启仍带新缓存：不得整段判为丢失 ====================

reset_records()
heartbeat(boot=BOOT_4, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=1000)
backdate_last_seen(30)                    # 重启 + 断网 30 秒（估算 60 条）
heartbeat(boot=BOOT_5, pend=8, bufcap=BUFCAP, drop=0, oldest=20000, up=20000)
gap = gaps()[-1]
opened = (gap["reason"] == "reboot" and gap["status"] == "recovering"
          and gap["closed_at"] is None and gap["still_missing"] is None
          and gap["pending_at_reconnect"] == 8
          and "不做补传承诺" in (gap["note"] or "")
          and "仍会补传" in (gap["note"] or ""))
posted = [post_imu(observed_uptime_ms=19000 - 100 * i,
                   send_uptime_ms=20000 + 300 * i,
                   boot_id=BOOT_5, from_cache=True) for i in range(8)]
gap = gaps()[-1]
report("T21 跨重启缺口保留 recovering：重启前判丢失、重启后新缓存照常补传记账",
       opened and all(r.status_code == 201 for r in posted)
       and gap["replayed_count"] == 8,
       f"reason={gap['reason']} status={gap['status']} "
       f"expected={gap['expected_count']} pend@rc={gap['pending_at_reconnect']} "
       f"replayed={gap['replayed_count']}",
       reboot_recovering_gap=dict(gap))

# ==================== T22 该缺口排空后结算，缺失量扣除已补回条数 ====================

heartbeat(boot=BOOT_5, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=30000)
gap = gaps()[-1]
expected = gap["expected_count"]
report("T22 重启缺口排空结算 partial：still_missing=估算-已补回，不高估丢失",
       gap["status"] == "partial" and gap["closed_at"] is not None
       and gap["still_missing"] == expected - 8,
       f"status={gap['status']} expected={expected} "
       f"replayed={gap['replayed_count']} still_missing={gap['still_missing']}",
       settled_gap=dict(gap))

# ==================== T23 恢复后第一个请求是上报也要量出中断 ====================
# 真实设备节拍：心跳 2s 一次、上报 0.5s 一批，两者先后没有保证。
# 若只在心跳路径开账，上报先刷新 last_seen_at，随后的心跳只量到 ~2s，
# 于是"设备确实断网 43 秒、缺口账本一条都没记"——正是任务禁止的静默丢失。
reset_records()
heartbeat(boot=BOOT_8, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=1000)
backdate_last_seen(20)                    # 断网 20 秒
resp = post_imu(observed_uptime_ms=10000, send_uptime_ms=30000,
                boot_id=BOOT_8, from_cache=True)   # 恢复后第一个请求=上报
gap = gaps()[-1]
report("T23 恢复后第一个请求是上报（无缓存计数）也自动开账，缺口不漏记",
       resp.status_code == 201 and len(gaps()) == 1
       and gap["reason"] == "link_down" and gap["status"] == "recovering"
       and gap["pending_at_reconnect"] is None
       and gap["expected_count"] == int(round(20 * delivery_mod.RECORDS_PER_SECOND))
       and gap["replayed_count"] == 1,
       f"reason={gap['reason']} status={gap['status']} "
       f"expected={gap['expected_count']} pend@rc={gap['pending_at_reconnect']} "
       f"replayed={gap['replayed_count']}",
       attribution="device+server", imu_first_gap=dict(gap))

# ==================== T24 上报先开账的缺口仍由心跳结算 ====================

for i in range(39):                       # 再补回 39 条，共 40 条=估算值
    post_imu(observed_uptime_ms=10000 + 500 * (i + 1),
             send_uptime_ms=31000 + 500 * i,
             boot_id=BOOT_8, from_cache=True)
heartbeat(boot=BOOT_8, pend=0, bufcap=BUFCAP, drop=0, oldest=0, up=40000)
gap = gaps()[-1]
report("T24 上报开的账仍由后续心跳排空结算，不会永远挂着 recovering",
       gap["status"] == "closed" and gap["closed_at"] is not None
       and gap["replayed_count"] == 40 and gap["still_missing"] == 0,
       f"status={gap['status']} replayed={gap['replayed_count']} "
       f"expected={gap['expected_count']} still_missing={gap['still_missing']}",
       imu_opened_settled=dict(gap))

# ==================== 汇总 ====================

print("-" * 64)
print(f"第 14 周验收：PASS {PASS_COUNT} / FAIL {FAIL_COUNT} / 共 {len(EVIDENCE)} 项")
if EVIDENCE_PATH:
    path = EVIDENCE_PATH if os.path.isabs(EVIDENCE_PATH) else os.path.join(HERE, EVIDENCE_PATH)
    with open(path, "w", encoding="utf-8") as fp:
        json.dump({"week": 14, "topic": "offline-buffer-and-delivery-state",
                   "totals": {"pass": PASS_COUNT, "fail": FAIL_COUNT},
                   "cases": EVIDENCE}, fp, ensure_ascii=False, indent=2)
    print(f"原始证据已写入：{path}")
shutil.rmtree(TMP_DIR, ignore_errors=True)
sys.exit(1 if FAIL_COUNT else 0)
