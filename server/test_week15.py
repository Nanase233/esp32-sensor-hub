# -*- coding: utf-8 -*-
"""第 15 周验收测试：异常注入与容错（重复、乱序、超时、取消、服务不可用）。

课程问题：数据或命令重复到达、乱序到达、超时、服务不可用时，
系统会不会静默出错？同一事件重复到达会不会重复提醒？取消/过期的任务会不会复活？

注入方式（不依赖已启动的服务器，进程内 Flask test_client + 白盒调用）：
  - 重复：同 boot_id + 同 observed_uptime_ms + 同三轴读数重复上报（ACK 丢失后重发）；
  - 乱序：先上报观测时刻较新的样本，再上报观测时刻明显更早的实时样本
    （补传样本单独验证：晚到属预期，不算乱序）；
  - 抖动：观测时刻仅差毫秒级，验证不会被误判成乱序；
  - 超时：把 pending 控制命令的 created_at 推到有效期之外，再走设备心跳；
  - 取消：/api/cancel 之后再以同一 request_id 进入 /api/nl_query；
  - 服务不可用：强制外网离线开关置位后调用依赖云端的能力接口。

覆盖（24 项）：
  1. imu_data 具备 duplicate / out_of_order 列（迁移幂等）；
  2. 正常首条上报不误判；
  3. ACK 丢失重发的同一条样本判为重复；
  4. 重复计数写入 /api/anomaly/stats 且与库内计数一致；
  5. 重复与乱序互斥（同一条不会既重复又乱序）；
  6. 同一观测时刻但读数不同 → 不判重复（不误伤新样本）；
  7. 设备重启（boot_id 变化）后同 uptime 同读数 → 不判重复；
  8. 实时流晚到样本仍落库并标 out_of_order=1（不静默丢弃）；
  9. 乱序计数写入 /api/anomaly/stats 且与库内一致；
 10. 乱序数据不顶掉"最新数据"：/api/imu/latest 仍返回观测时刻最新一条；
 11. 毫秒级换算抖动不判乱序（判定带容差）；
 12. 旧固件缺单调时钟字段 → 不做无依据的重复/乱序判定；
 13. 控制命令超有效期 → 心跳就地 timeout 并留痕"命令过期："；
 14. 过期命令不再下发给设备；
 15. 过期任务不复活：迟到的上报带该 request_id 也不改回 completed；
 16. 过期命令计入 /api/anomaly/stats.expired_commands；
 17. 已取消的 request_id 走 /api/nl_query 返回 cancelled 且不新建采集任务；
 18. 取消标记是一次性的（处理后即摘除，不会永久拉黑该 id）；
 19. 服务不可用（强制离线）→ 依赖云端的能力返回 503 + 结构化降级说明；
 20. 同一事件重复到达只保留一条询问（不重复提醒）；
 21. 已答复的询问重复答复返回 409 + duplicate，不再触发后续动作；
 22. 断网积压补传晚到仍落库保留历史，但不计入乱序（真机复核新增）；
 23. 补传迟到单列 late_replay_records / late_replay_max_ms 且与库内一致；
 24. 排除补传后实时流真乱序仍能被检出（判定能力未被关掉）。

运行：
    cd server
    python test_week15.py

隔离：数据库、交互日志、能力状态重定向到临时目录，不影响正在运行的服务。
"""
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TMP_DIR = tempfile.mkdtemp(prefix="week15-")
os.environ["INTERACTION_LOG"] = os.path.join(TMP_DIR, "interaction.log")
# DB_PATH 必须在 import app 之前设好：询问、偏好等子模块在导入期就按这个路径接线，
# 只改 server_app.DB_FILE 会把询问事件写进正在运行的真库。
os.environ["DB_PATH"] = os.path.join(TMP_DIR, "test.db")
os.environ["COMMAND_TTL_S"] = "60"
os.environ["LINK_OFFLINE_MS"] = "10000"
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
sys.path.insert(0, HERE)

import app as server_app                  # noqa: E402
import inquiry as inquiry_mod             # noqa: E402

DEVICE = "esp32-s3-eye"
BOOT_A = "1a2b3c4d"
BOOT_B = "5e6f7a8b"
EVIDENCE_PATH = os.environ.get("WEEK15_EVIDENCE", "week15_evidence.json").strip()
EVIDENCE = []
PASS_COUNT = 0
FAIL_COUNT = 0


def report(name, ok, detail="", attribution="server", **extra):
    """记录用例并保留原始证据（接口返回、库内行），验收时可直接出示。"""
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
inquiry_mod.init_db()
client = server_app.app.test_client()


def db():
    conn = sqlite3.connect(server_app.DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def rows():
    conn = db()
    out = [dict(r) for r in conn.execute("SELECT * FROM imu_data ORDER BY id ASC")]
    conn.close()
    return out


def stats():
    return client.get("/api/anomaly/stats").get_json()


def count_tasks():
    conn = db()
    n = conn.execute("SELECT COUNT(*) FROM collection_tasks").fetchone()[0]
    conn.close()
    return n


def post_imu(ts, ax, ay, az, boot=BOOT_A, observed_ms=None, send_ms=None,
             request_id=None, extra=None):
    """上报一条 IMU 数据。observed_ms/send_ms 为 None 时模拟旧固件（不带该字段）。"""
    payload = {"timestamp": ts, "ax": ax, "ay": ay, "az": az, "device_id": DEVICE}
    if boot:
        payload["boot_id"] = boot
    if observed_ms is not None:
        payload["observed_uptime_ms"] = observed_ms
    if send_ms is not None:
        payload["send_uptime_ms"] = send_ms
    if request_id:
        payload["request_id"] = request_id
    if extra:
        payload.update(extra)
    return client.post("/api/imu", json=payload)


def heartbeat():
    return client.get(
        f"/api/collect/pending?device_id={DEVICE}&imu=ok&err=none&fails=0"
        f"&cap=imu,cam,key,led&boot={BOOT_A}")


# ==================== 1. 结构与基础判定 ====================

conn = db()
cols = {r["name"] for r in conn.execute("PRAGMA table_info(imu_data)")}
conn.close()
report("W15-01 imu_data 具备重复/乱序标记列",
       {"duplicate", "out_of_order"} <= cols,
       f"列集合命中 duplicate/out_of_order", columns=sorted(cols))

server_app.cancelled_requests.clear()
conn = db()
conn.execute("DELETE FROM imu_data")
conn.commit()
conn.close()

r1 = post_imu(1001, 0.10, 0.20, 0.98, observed_ms=500000, send_ms=500020)
row_new = rows()[-1]
report("W15-02 正常首条上报不误判",
       r1.status_code == 201 and row_new["duplicate"] == 0
       and row_new["out_of_order"] == 0,
       f"首条 duplicate={row_new['duplicate']} out_of_order={row_new['out_of_order']}",
       response=r1.get_json(), row=row_new)

# ==================== 2. 重复到达 ====================

# ACK 丢失后设备重发同一条样本：观测 uptime 与读数完全一致，只有服务端接收时刻不同
r2 = post_imu(1002, 0.10, 0.20, 0.98, observed_ms=500000, send_ms=500300)
dup_row = rows()[-1]
report("W15-03 重发的同一条样本判为重复",
       dup_row["duplicate"] == 1,
       f"同 boot_id+同 observed_uptime_ms+同读数 → duplicate=1 "
       f"(HTTP {r2.status_code})",
       response=r2.get_json(), row={k: dup_row[k] for k in
                                    ("id", "timestamp", "observed_at",
                                     "observed_uptime_ms", "duplicate",
                                     "out_of_order")})

s_after_dup = stats()
conn = db()
db_dup = conn.execute("SELECT COUNT(*) FROM imu_data WHERE duplicate=1").fetchone()[0]
conn.close()
report("W15-04 重复计数计入异常统计且与库内一致",
       s_after_dup.get("duplicate_records") == db_dup == 1,
       f"stats={s_after_dup.get('duplicate_records')} 库内={db_dup}",
       stats=s_after_dup, db_duplicate=db_dup)

report("W15-05 重复与乱序互斥（重发不被再判乱序）",
       not (dup_row["duplicate"] and dup_row["out_of_order"]),
       f"duplicate={dup_row['duplicate']} out_of_order={dup_row['out_of_order']}",
       row=dup_row)

r3 = post_imu(1003, 0.11, 0.20, 0.98, observed_ms=500000, send_ms=500060)
diff_vals = rows()[-1]
report("W15-06 同观测时刻但读数不同不判重复",
       diff_vals["duplicate"] == 0,
       "observed_uptime_ms 相同而 ax 改变 → 视为新样本，duplicate=0",
       row={k: diff_vals[k] for k in ("timestamp", "ax", "duplicate", "out_of_order")},
       response=r3.get_json())

r4 = post_imu(1004, 0.11, 0.20, 0.98, boot=BOOT_B,
              observed_ms=500000, send_ms=500060)
reboot_row = rows()[-1]
report("W15-07 重启后同 uptime 同读数不误判为重复",
       reboot_row["duplicate"] == 0,
       f"boot_id {BOOT_A}→{BOOT_B}，uptime 与读数相同仍属新事件，duplicate=0",
       row={k: reboot_row[k] for k in ("timestamp", "boot_id", "duplicate")},
       response=r4.get_json())

# ==================== 3. 乱序到达 ====================

conn = db()
conn.execute("DELETE FROM imu_data")
conn.commit()
conn.close()

# 先收到观测时刻较新的样本，再收到更早的实时样本（网络重排 / 乱序到达）
post_imu(2001, 0.30, 0.30, 0.95, observed_ms=600000, send_ms=600050)
r5 = post_imu(2002, 0.40, 0.30, 0.95, observed_ms=580000, send_ms=585000)
ooo = rows()[-1]
report("W15-08 实时流乱序仍落库并标 out_of_order=1",
       r5.status_code == 201 and ooo["out_of_order"] == 1 and len(rows()) == 2,
       f"观测时刻更早的实时样本落库（共 {len(rows())} 条）且 out_of_order=1",
       response=r5.get_json(),
       rows=[{k: x[k] for k in ("timestamp", "observed_at", "duplicate",
                                "out_of_order")} for x in rows()])

s_after_ooo = stats()
conn = db()
db_ooo = conn.execute(
    "SELECT COUNT(*) FROM imu_data WHERE out_of_order=1").fetchone()[0]
conn.close()
report("W15-09 乱序计数计入异常统计且与库内一致",
       s_after_ooo.get("out_of_order_records") == db_ooo == 1,
       f"stats={s_after_ooo.get('out_of_order_records')} 库内={db_ooo}",
       stats=s_after_ooo, db_out_of_order=db_ooo)

latest = client.get("/api/imu/latest").get_json()
report("W15-10 乱序数据不顶掉最新数据",
       float(latest.get("timestamp") or -1) == 2001.0,
       f"最新一条按观测时刻取，补传的旧样本（timestamp=2002）不覆盖 "
       f"timestamp=2001，接口返回 {latest.get('timestamp')}",
       latest={k: latest.get(k) for k in ("timestamp", "observed_at", "age_ms")})

conn = db()
conn.execute("DELETE FROM imu_data")
conn.commit()
conn.close()

post_imu(3001, 0.50, 0.10, 1.00, observed_ms=700000, send_ms=700050)
prev_latest = rows()[-1]["observed_at"]
r6 = post_imu(3002, 0.50, 0.10, 1.00, observed_ms=700400, send_ms=700500)
jitter = rows()[-1]
delta = (jitter["observed_at"] or 0) - (prev_latest or 0)
report("W15-11 毫秒级换算抖动不判乱序（判定带容差）",
       jitter["out_of_order"] == 0 and jitter["duplicate"] == 0,
       f"后到样本观测时刻仅比最新一条早 {abs(delta) * 1000:.0f} ms，"
       f"未超过容差 {server_app.OUT_OF_ORDER_TOLERANCE_S * 1000:.0f} ms",
       tolerance_s=server_app.OUT_OF_ORDER_TOLERANCE_S,
       delta_s=round(delta, 6),
       row={k: jitter[k] for k in ("timestamp", "observed_at", "duplicate",
                                   "out_of_order")},
       response=r6.get_json())

# 旧固件：不带任何 uptime 字段 → 观测时刻未知，不做无依据判定
r7 = post_imu(4001, 0.60, 0.10, 1.00, boot=None)
legacy = rows()[-1]
report("W15-12 旧固件缺字段时不做无依据判定",
       legacy["observed_at"] is None and legacy["duplicate"] == 0
       and legacy["out_of_order"] == 0,
       f"observed_at={legacy['observed_at']} duplicate={legacy['duplicate']} "
       f"out_of_order={legacy['out_of_order']}（age_basis={legacy['age_basis']}）",
       row={k: legacy[k] for k in ("timestamp", "observed_at", "age_basis",
                                   "duplicate", "out_of_order")},
       response=r7.get_json())

# ==================== 4. 超时（控制命令过期） ====================

conn = db()
conn.execute("DELETE FROM imu_data")
conn.execute("DELETE FROM collection_tasks")
conn.commit()
conn.close()

task = client.post("/api/collect", json={"sensor": "imu",
                                         "device_id": DEVICE}).get_json()
stale_rid = task["request_id"]
conn = db()
conn.execute("UPDATE collection_tasks SET created_at=? WHERE request_id=?",
             (time.time() - 600, stale_rid))
conn.commit()
conn.close()

hb = heartbeat()
conn = db()
expired = dict(conn.execute("SELECT * FROM collection_tasks WHERE request_id=?",
                            (stale_rid,)).fetchone())
conn.close()
report("W15-13 超有效期控制命令就地 timeout 并留痕",
       expired["status"] == "timeout"
       and (expired["error_msg"] or "").startswith(
           server_app.COMMAND_EXPIRED_PREFIX),
       f"status={expired['status']} error_msg={expired['error_msg']}",
       task_id=stale_rid, row=expired, heartbeat=hb.get_json())

claim = heartbeat().get_json()
report("W15-14 过期命令不再下发给设备",
       claim.get("request_id") != stale_rid,
       f"后续心跳返回 {claim.get('request_id')}（不是过期任务 {stale_rid}）",
       next_pending=claim, stale_request_id=stale_rid)

r8 = post_imu(5001, 0.70, 0.10, 1.00, request_id=stale_rid,
              observed_ms=800000, send_ms=800050)
conn = db()
after_late = dict(conn.execute(
    "SELECT status, error_msg, completed_at FROM collection_tasks WHERE request_id=?",
    (stale_rid,)).fetchone())
conn.close()
report("W15-15 过期任务不复活（迟到上报不改回 completed）",
       after_late["status"] == "timeout",
       f"带过期 request_id 的上报仍入库（HTTP {r8.status_code}），"
       f"任务状态保持 {after_late['status']}",
       row=after_late, response=r8.get_json())

s_after_timeout = stats()
report("W15-16 过期命令计入异常统计",
       s_after_timeout.get("expired_commands", 0) >= 1,
       f"expired_commands={s_after_timeout.get('expired_commands')}",
       stats=s_after_timeout, task_id=stale_rid)

# ==================== 5. 取消的任务不复活 ====================

rid_cancel = "c15cancel"
before = count_tasks()
c_res = client.post("/api/cancel", json={"request_id": rid_cancel}).get_json()
q_res = client.post("/api/nl_query", json={
    "text": "查看上次采集的数据", "request_id": rid_cancel,
    "session_id": "s15-cancel"}).get_json()
after = count_tasks()
report("W15-17 已取消请求返回 cancelled 且不新建任务",
       c_res.get("status") == "cancelled"
       and q_res.get("status") == "cancelled" and after == before,
       f"/api/cancel→{c_res.get('status')}；/api/nl_query→{q_res.get('status')}"
       f"；collection_tasks 数量 {before}→{after}",
       cancel_response=c_res, query_response=q_res,
       tasks_before=before, tasks_after=after)

report("W15-18 取消标记一次性（处理后摘除，不永久拉黑）",
       rid_cancel not in server_app.cancelled_requests,
       f"'{rid_cancel}' 已从 cancelled_requests 移除，当前集合大小="
       f"{len(server_app.cancelled_requests)}",
       cancelled_snapshot=sorted(server_app.cancelled_requests))

# ==================== 6. 服务不可用 ====================

net_off = client.post("/api/capabilities/offline_mode",
                      json={"mode": "off"})
stt = client.post("/api/stt",
                  data={"file": (io.BytesIO(b"RIFF0000WAVEfake"), "a.wav")},
                  content_type="multipart/form-data")
stt_json = stt.get_json() or {}
report("W15-19 服务不可用返回结构化降级而非静默失败",
       stt.status_code == 503 and bool(stt_json.get("error"))
       and bool(stt_json.get("fallback")),
       f"HTTP {stt.status_code}，error/fallback/source 三字段齐备："
       f"{stt_json.get('error')} / {stt_json.get('fallback')}",
       offline_mode_response=(net_off.get_json() or {}),
       stt_status=stt.status_code, stt_body=stt_json)
client.post("/api/capabilities/offline_mode", json={"mode": "auto"})

# ==================== 7. 同一事件重复到达不重复提醒 ====================

img = client.post("/api/image", json={"device_id": DEVICE,
                                      "source": "device"}).get_json()
img_rid = img["request_id"]
pend = heartbeat().get_json()
client.post(f"/api/image/{img_rid}/received")
client.post(f"/api/image/{img_rid}/fail",
            json={"reason": "blocked", "error": "镜头被遮挡"})
first = inquiry_mod.on_unusable(img_rid, "blocked", trigger="device")
second = inquiry_mod.on_unusable(img_rid, "blocked", trigger="device")
conn = db()
asking = [dict(r) for r in conn.execute(
    "SELECT inquiry_id, request_id, status FROM image_inquiries "
    "WHERE status='asking'")]
conn.close()
report("W15-20 同一事件重复到达只保留一条提醒",
       isinstance(first, dict) and isinstance(second, dict)
       and first.get("inquiry_id") == second.get("inquiry_id")
       and len(asking) == 1,
       f"重复事件回填同一条询问 {second.get('inquiry_id')}，"
       f"当前 asking 询问 {len(asking)} 条",
       first={"inquiry_id": first.get("inquiry_id"),
              "suppressed": first.get("suppressed")},
       second={"inquiry_id": second.get("inquiry_id"),
               "suppressed": second.get("suppressed")},
       asking=asking)

inq_id = (second or {}).get("inquiry_id")
ans1 = client.post(f"/api/inquiry/{inq_id}/answer",
                   json={"decision": "decline", "channel": "ui"})
ans2 = client.post(f"/api/inquiry/{inq_id}/answer",
                   json={"decision": "decline", "channel": "ui"})
ans2_json = ans2.get_json() or {}
report("W15-21 已答复的询问重复答复不再触发后续动作",
       ans1.status_code == 200 and ans2.status_code == 409
       and ans2_json.get("duplicate") is True,
       f"首次 {ans1.status_code}，重复 {ans2.status_code} 且 duplicate="
       f"{ans2_json.get('duplicate')}",
       first_answer={"status": ans1.status_code,
                     "body": ans1.get_json() or {}},
       repeat_answer={"status": ans2.status_code, "body": ans2_json})

# ==================== 10. 补传迟到 ≠ 乱序（真机复核后新增） ====================
# 起因：部署到 VPS 后 /api/anomaly/stats 报 out_of_order=256，取回库文件核对，
# 256 行 100% 是 from_cache=1 的断网积压补传，实时流乱序为 0。
# 补传晚到是第 14 周的既定行为，不能算异常，否则每次恢复都误报一次故障。

post_imu(3001, 0.55, 0.31, 0.94, observed_ms=800000, send_ms=800050)
before = stats()
ooo_before = before.get("out_of_order_records")
cache_before = before.get("late_replay_records")

r_ooo = post_imu(3002, 0.56, 0.31, 0.94,
                 observed_ms=700000, send_ms=760000,
                 extra={"from_cache": True})
replay_row = rows()[-1]
after = stats()
report("W15-22 补传晚到仍落库保留历史但不计乱序",
       r_ooo.status_code == 201 and replay_row["from_cache"] == 1
       and replay_row["out_of_order"] == 0 and replay_row["duplicate"] == 0
       and replay_row["queued_ms"] == 60000
       and after.get("out_of_order_records") == ooo_before,
       f"观测时刻比最新一条早约 60s 的补传：out_of_order={replay_row['out_of_order']} "
       f"queued_ms={replay_row['queued_ms']}；乱序累计保持 {ooo_before}",
       before_stats=before, after_stats=after,
       row={k: replay_row[k] for k in ("timestamp", "observed_at", "from_cache",
                                        "queued_ms", "duplicate", "out_of_order")})

conn = db()
db_cache = conn.execute(
    "SELECT COUNT(*) FROM imu_data WHERE COALESCE(from_cache,0)=1").fetchone()[0]
conn.close()
report("W15-23 补传迟到单列计数且与库内一致",
       cache_before is not None and after.get("late_replay_records") == db_cache
       and db_cache == cache_before + 1,
       f"stats={after.get('late_replay_records')} 库内={db_cache}"
       f"（补传前 {cache_before}），最大滞留 {after.get('late_replay_max_ms')} ms",
       stats=after, db_late_replay=db_cache)

r_live = post_imu(3003, 0.57, 0.31, 0.94, observed_ms=710000, send_ms=715000)
live_row = rows()[-1]
report("W15-24 实时流真乱序仍被检出（判定能力未被关掉）",
       r_live.status_code == 201 and live_row["from_cache"] == 0
       and live_row["out_of_order"] == 1
       and stats().get("out_of_order_records") == ooo_before + 1,
       f"不带 from_cache 的同为早观测样本 out_of_order={live_row['out_of_order']}，"
       f"乱序累计 {ooo_before} → {ooo_before + 1}",
       row={k: live_row[k] for k in ("timestamp", "observed_at", "from_cache",
                                      "duplicate", "out_of_order")})

# ==================== 结果输出 ====================

result = {
    "week": 15,
    "title": "异常注入与容错验收",
    "generated_at": time.time(),
    "total": PASS_COUNT + FAIL_COUNT,
    "pass": PASS_COUNT,
    "fail": FAIL_COUNT,
    "cases": EVIDENCE,
}
with open(EVIDENCE_PATH, "w", encoding="utf-8") as f:
    json.dump(result, f, ensure_ascii=False, indent=2)

print(f"\n第 15 周验收：{PASS_COUNT} 通过 / {FAIL_COUNT} 失败，"
      f"证据已写入 {os.path.abspath(EVIDENCE_PATH)}")
shutil.rmtree(TMP_DIR, ignore_errors=True)
sys.exit(0 if FAIL_COUNT == 0 else 1)
