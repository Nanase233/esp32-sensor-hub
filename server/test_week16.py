# -*- coding: utf-8 -*-
"""第 16 周验收测试：真实场景测试的两轮可比较记录与指标计算。

课程问题：改进前后各跑一轮，记录能不能真的对照？指标是怎么算出来的？
失败的尝试和样本数有没有被藏起来？"我觉得挺好"能不能算任务成功？

本脚本注入已知的两轮同伴测试原始记录（round1 改进前 / round2 改进后），
逐条核对 /api/test/metrics 与 /api/test/compare 的计算结果，
并断言失败样本仍在原始记录里、分母（样本数）对外可见、主观评价不参与成功率。

覆盖（15 项）：
  1. test_sessions 表与列齐备；
  2. /api/test/record 正常写入（201 + id）；
  3. round 非 1/2 拒绝（400）；
  4. participant / scenario / success 缺失或越界拒绝（400）；
  5. 第一轮指标：total / success / fail 与注入记录一一对应；
  6. 完成率 completion_rate = 成功数 / 样本数（分母含失败）；
  7. 平均耗时只统计成功样本（失败耗时不拉低均值，口径可复核）；
  8. 错误分布 errors 按 error_type 归类，缺省归入 other；
  9. 第二轮指标同样与库内原始记录一致；
 10. /api/test/compare 按场景给出两轮 success/fail 对照；
 11. 两轮差异可计算（改进后完成率高于改进前，差异留原始数据支撑）；
 12. 失败尝试保留：库内失败记录数 = 指标 fail 数，未被"取最好一次"覆盖；
 13. 样本数保留：每场景 n = success + fail，与原始记录条数一致；
 14. 满意评价不能替代成功证据：note 写"满意"但 success=0 仍计失败；
 15. 空轮次不炸：无记录时 completion_rate=0.0 且 avg_duration_s=null。

运行：
    cd server
    python test_week16.py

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
TMP_DIR = tempfile.mkdtemp(prefix="week16-")
os.environ["INTERACTION_LOG"] = os.path.join(TMP_DIR, "interaction.log")
os.environ["DB_PATH"] = os.path.join(TMP_DIR, "test.db")
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
sys.path.insert(0, HERE)

import app as server_app                  # noqa: E402

EVIDENCE_PATH = os.environ.get("WEEK16_EVIDENCE", "week16_evidence.json").strip()
EVIDENCE = []
PASS_COUNT = 0
FAIL_COUNT = 0


def report(name, ok, detail="", attribution="server", **extra):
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


def raw_sessions(round_n=None, scenario=None):
    conn = db()
    sql = "SELECT * FROM test_sessions WHERE 1=1"
    args = []
    if round_n is not None:
        sql += " AND round=?"
        args.append(round_n)
    if scenario is not None:
        sql += " AND scenario=?"
        args.append(scenario)
    rows = [dict(r) for r in conn.execute(sql + " ORDER BY id ASC", args)]
    conn.close()
    return rows


def add(round_n, participant, scenario, success, duration_s,
        error_type=None, note=None):
    resp = client.post("/api/test/record", json={
        "round": round_n, "participant": participant, "scenario": scenario,
        "success": success, "duration_s": duration_s,
        "error_type": error_type, "note": note})
    return resp


def metrics(round_n):
    return client.get(f"/api/test/metrics?round={round_n}").get_json()


# ==================== 1. 表结构与写入校验 ====================

conn = db()
cols = {r["name"] for r in conn.execute("PRAGMA table_info(test_sessions)")}
conn.close()
report("W16-01 test_sessions 原始记录表齐备",
       {"round", "participant", "scenario", "success", "duration_s",
        "error_type", "note", "created_at"} <= cols,
       f"列集合 {sorted(cols)}", columns=sorted(cols))

ok_resp = add(1, "P01", "S1", 1, 12.0, None, "顺利完成")
report("W16-02 写入一条同伴测试记录",
       ok_resp.status_code == 201 and (ok_resp.get_json() or {}).get("ok"),
       f"HTTP {ok_resp.status_code}，id={(ok_resp.get_json() or {}).get('id')}",
       response=ok_resp.get_json() or {})

bad_round = add(3, "P01", "S1", 1, 10).get_json() or {}
report("W16-03 轮次非 1/2 被拒绝",
       bad_round.get("error"), "round=3 → 400，不污染两轮对照的分母",
       response=bad_round)

bad_fields = [
    add(1, "", "S1", 1, 10).get_json() or {},
    add(1, "P02", "", 1, 10).get_json() or {},
    add(1, "P02", "S1", 2, 10).get_json() or {},
]
report("W16-04 缺参与者/场景/非法 success 均被拒绝",
       all(r.get("error") for r in bad_fields),
       "三类非法入参都返回 error 字段（success 只允许 0/1，避免成功率被脏数据污染）",
       responses=bad_fields)

# ==================== 2. 注入两轮可对照的原始记录 ====================

# 第一轮（改进前）：S1 三人两成一带失败并留错误类型；S2 二人一成一带超时
ROUND1 = [
    (1, "P01", "S1", 1, 12.0, None, "顺利完成"),          # 已写入
    (1, "P02", "S1", 1, 20.0, None, "问了两次才听懂"),
    (1, "P03", "S1", 0, 90.0, "no_response", "设备没响应，放弃"),
    (1, "P01", "S2", 1, 35.0, None, "拍照成功但耗时久"),
    (1, "P04", "S2", 0, 120.0, "timeout", "等到超时"),
    (1, "P05", "S2", 0, 8.0, None, "评价满意但任务其实没完成"),
]
# 第二轮（改进后）：同样两个场景，同批参与者重跑
ROUND2 = [
    (2, "P01", "S1", 1, 6.0, None, "一次说清"),
    (2, "P02", "S1", 1, 7.0, None, "有澄清提示"),
    (2, "P03", "S1", 1, 11.0, None, "上次失败这次成功"),
    (2, "P01", "S2", 1, 14.0, None, "更快"),
    (2, "P04", "S2", 0, 60.0, "no_response", "仍有偶发无响应"),
]
for rec in ROUND1[1:]:
    add(*rec)
for rec in ROUND2:
    add(*rec)

# ==================== 3. 指标计算核对 ====================

m1 = metrics(1)
r1_raw = raw_sessions(round_n=1)
expect1_success = sum(1 for x in r1_raw if x["success"] == 1)
expect1_fail = sum(1 for x in r1_raw if x["success"] == 0)
report("W16-05 第一轮样本数与成功/失败数对应原始记录",
       m1.get("total") == len(r1_raw) == 6
       and m1.get("success") == expect1_success
       and m1.get("fail") == expect1_fail,
       f"原始 {len(r1_raw)} 条 → total={m1.get('total')} "
       f"success={m1.get('success')} fail={m1.get('fail')}",
       metrics=m1, raw=r1_raw)

expect_rate = round(expect1_success / len(r1_raw), 4)
report("W16-06 完成率分母含失败样本",
       abs(m1.get("completion_rate", -1) - expect_rate) < 1e-6,
       f"completion_rate={m1.get('completion_rate')} = {expect1_success}/{len(r1_raw)}"
       f"（不是只按成功记录算的 100%）",
       completion_rate=m1.get("completion_rate"),
       expected=expect_rate, denominator=len(r1_raw))

succ_durations = [x["duration_s"] for x in r1_raw if x["success"] == 1]
expect_avg = round(sum(succ_durations) / len(succ_durations), 1)
report("W16-07 平均耗时口径明确（仅成功样本）",
       abs(m1.get("avg_duration_s", -1) - expect_avg) < 0.05,
       f"成功样本耗时 {succ_durations} → 均值 {m1.get('avg_duration_s')}s；"
       f"失败耗时不计入（口径在证据里可复核）",
       success_durations=succ_durations, avg=m1.get("avg_duration_s"),
       fail_durations=[x["duration_s"] for x in r1_raw if x["success"] == 0])

expect_errs = {}
for x in r1_raw:
    if x["success"] == 0:
        key = x["error_type"] or "other"
        expect_errs[key] = expect_errs.get(key, 0) + 1
report("W16-08 错误分布按类型归类且缺省归入 other",
       m1.get("errors") == expect_errs,
       f"errors={m1.get('errors')} 与原始失败记录一致",
       errors=m1.get("errors"), expected=expect_errs,
       raw_failures=[{k: x[k] for k in ("participant", "scenario", "error_type")}
                     for x in r1_raw if x["success"] == 0])

m2 = metrics(2)
r2_raw = raw_sessions(round_n=2)
report("W16-09 第二轮指标同样与原始记录一致",
       m2.get("total") == len(r2_raw) == 5
       and m2.get("success") == 4 and m2.get("fail") == 1
       and abs(m2.get("completion_rate", -1) - 0.8) < 1e-6,
       f"total={m2.get('total')} success={m2.get('success')} "
       f"fail={m2.get('fail')} rate={m2.get('completion_rate')}",
       metrics=m2, raw=r2_raw)

cmp_json = client.get("/api/test/compare").get_json()
scen = {s["id"]: s for s in cmp_json.get("scenarios", [])}
report("W16-10 两轮对照按场景分组可比",
       scen.get("S1", {}).get("round1", {}).get("success") == 2
       and scen.get("S1", {}).get("round1", {}).get("fail") == 1
       and scen.get("S1", {}).get("round2", {}).get("success") == 3
       and scen.get("S2", {}).get("round2", {}).get("fail") == 1,
       f"compare 输出 {json.dumps(scen, ensure_ascii=False)}",
       compare=cmp_json)

rate1, rate2 = m1.get("completion_rate", 0), m2.get("completion_rate", 0)
report("W16-11 改进前后差异可计算并留原始支撑",
       rate2 > rate1
       and abs((rate2 - rate1) - (round(rate2 - rate1, 4))) < 1e-9
       and len(r1_raw) + len(r2_raw) == 11,
       f"完成率 {rate1} → {rate2}（+{round(rate2 - rate1, 4)}），"
       f"平均耗时 {m1.get('avg_duration_s')}s → {m2.get('avg_duration_s')}s，"
       f"两轮原始记录合计 {len(r1_raw) + len(r2_raw)} 条",
       delta_rate=round(rate2 - rate1, 4),
       round1={k: m1.get(k) for k in ("total", "success", "fail",
                                      "completion_rate", "avg_duration_s")},
       round2={k: m2.get(k) for k in ("total", "success", "fail",
                                      "completion_rate", "avg_duration_s")})

# ==================== 4. 失败尝试与样本数必须保留 ====================

conn = db()
db_fails = conn.execute(
    "SELECT participant, scenario, error_type, note FROM test_sessions "
    "WHERE success=0 ORDER BY id ASC").fetchall()
db_fails = [dict(r) for r in db_fails]
db_total = conn.execute("SELECT COUNT(*) FROM test_sessions").fetchone()[0]
conn.close()
report("W16-12 失败尝试保留在原始记录中（未取最好一次覆盖）",
       len(db_fails) == m1.get("fail", 0) + m2.get("fail", 0) == 4,
       f"库内 success=0 记录 {len(db_fails)} 条，与两轮指标之和一致",
       failures=db_fails)

per_scen = {}
conn = db()
for r in conn.execute("SELECT scenario, round, COUNT(*) n FROM test_sessions "
                      "GROUP BY scenario, round"):
    per_scen[(r[0], r[1])] = r[2]
conn.close()
compare_n_ok = all(
    per_scen.get((sid, 1), 0) ==
    scen.get(sid, {}).get("round1", {}).get("success", 0)
    + scen.get(sid, {}).get("round1", {}).get("fail", 0)
    for sid in scen if (sid, 1) in per_scen)
report("W16-13 每个场景的样本数可核对（n=success+fail）",
       compare_n_ok and db_total == 11,
       f"分场景样本数 {sorted(per_scen.items())}，总记录 {db_total} 条",
       samples={f"{k[0]}-round{k[1]}": v for k, v in per_scen.items()},
       db_total=db_total)

# 主观满意评价不得替代任务成功证据
add(2, "P06", "S1", 0, 5.0, "wrong_result",
    "用户评价：挺满意的，界面很好看")
m2_after = metrics(2)
conn = db()
nice = dict(conn.execute(
    "SELECT * FROM test_sessions WHERE participant='P06'").fetchone())
conn.close()
report("W16-14 满意评价不改变任务成功判定",
       m2_after.get("success") == 4 and m2_after.get("fail") == 2
       and abs(m2_after.get("completion_rate", -1) - round(4 / 6, 4)) < 1e-6,
       "记录 note 写明'满意'但 success=0，仍计入失败并把完成率从 0.8 拉到 "
       f"{m2_after.get('completion_rate')}（指标只认 success 字段）",
       metrics=m2_after, raw=nice)

# ==================== 5. 边界：空轮次不炸 ====================

conn = db()
conn.execute("DELETE FROM test_sessions")
conn.commit()
conn.close()
empty = metrics(1)
report("W16-15 无记录时指标安全返回而非除零",
       empty.get("total") == 0 and empty.get("completion_rate") == 0.0
       and empty.get("avg_duration_s") is None and empty.get("errors") == {},
       f"空轮次 → total={empty.get('total')} "
       f"completion_rate={empty.get('completion_rate')} "
       f"avg_duration_s={empty.get('avg_duration_s')}",
       metrics=empty)

# ==================== 结果输出 ====================

result = {
    "week": 16,
    "title": "两轮可比较记录与指标计算验收",
    "generated_at": time.time(),
    "total": PASS_COUNT + FAIL_COUNT,
    "pass": PASS_COUNT,
    "fail": FAIL_COUNT,
    "injected_round1": ROUND1,
    "injected_round2": ROUND2,
    "cases": EVIDENCE,
}
with open(EVIDENCE_PATH, "w", encoding="utf-8") as f:
    json.dump(result, f, ensure_ascii=False, indent=2)

print(f"\n第 16 周验收：{PASS_COUNT} 通过 / {FAIL_COUNT} 失败，"
      f"证据已写入 {os.path.abspath(EVIDENCE_PATH)}")
shutil.rmtree(TMP_DIR, ignore_errors=True)
sys.exit(0 if FAIL_COUNT == 0 else 1)
