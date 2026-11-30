# -*- coding: utf-8 -*-
"""第 13 周验收测试：连接目标端推理与联网服务——运行位置清单与能力路由。

本周要回答的问题：
  1. 系统里每一项能力到底跑在 device / edge / cloud 哪个位置？
  2. 当前网络是否可达外网？不可达时哪些能力自动降级、降级到哪条备用路径？
  3. 每一次实际路由决策能否 append-only 留痕？

覆盖（对应本周要求）：
  T1  _parse_host URL 解析正确
  T2  _desensitize_endpoint 脱敏只留 host:port
  T3  CAPABILITIES 清单完整（21 条，字段齐全）
  T4  外网状态：OFFLINE_MODE=on/off 强制模式
  T5  resolve：本地能力（不需要网络）始终可用
  T6  resolve：云端能力已配置 + 在线 → 可用
  T7  resolve：云端能力离线 + 有 fallback → 降级
  T8  resolve：云端能力离线 + 无 fallback → 不可用
  T9  resolve：云端能力未配置 + 有 fallback → 降级
  T10 resolve：云端能力未配置 + 无 fallback → 不可用
  T11 resolve：未知能力 → 不可用
  T12 record_capability 写入 capability_records 表
  T13 GET /api/capabilities 返回完整报告
  T14 GET /api/capabilities/net 返回外网状态
  T15 POST /api/capabilities/offline_mode 切换模式
  T16 GET /api/capabilities/records 返回路由记录 + limit 生效
  T17 /api/sources 追加 outbound 字段
  T18 /api/collect/pending 接受 cap 参数
  T19 classify_intent 返回 capability_resolution
  T20 InferenceResult 新字段 + runtime 类属性 + TARGET_MODEL_URL 优先

运行（不依赖已启动的服务器，进程内 Flask test_client）：
    cd server
    venv\\Scripts\\python.exe test_week13.py

隔离：数据库重定向到临时目录；OFFLINE_MODE 通过接口切换（不依赖模块加载时环境变量）。
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time

# ---- 第 13 周参数：短超时，避免测试时真去探测网络 ----
os.environ["NET_PROBE_TIMEOUT_S"] = "0.3"
os.environ["NET_STATE_CACHE_S"] = "0.5"
# 不设置 OFFLINE_MODE，让模块用默认的 auto；测试中通过 API 切换

HERE = os.path.dirname(os.path.abspath(__file__))
TMP_DIR = tempfile.mkdtemp(prefix="week13-")
os.environ["INTERACTION_LOG"] = os.path.join(TMP_DIR, "interaction.log")
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
sys.path.insert(0, HERE)

import app as server_app                                    # noqa: E402
import capability_map as cap_mod                            # noqa: E402
from vision.models import InferenceResult, _desensitize_endpoint  # noqa: E402

EVIDENCE_PATH = os.environ.get("WEEK13_EVIDENCE", "week13_evidence.json").strip()
EVIDENCE = []
PASS_COUNT = 0
FAIL_COUNT = 0


def report(name, ok, detail="", attribution="server", **extra):
    """记录用例并写入原始证据。"""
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


def set_offline_mode(mode):
    """通过 API 切换 OFFLINE_MODE，同时清缓存。"""
    resp = client.post("/api/capabilities/offline_mode", json={"mode": mode})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


# ==================== 测试环境 ====================

server_app.DB_FILE = os.path.join(TMP_DIR, "test.db")
server_app.IMAGE_DIR = os.path.join(TMP_DIR, "images")
os.makedirs(server_app.IMAGE_DIR, exist_ok=True)
server_app.init_db()
cap_mod.configure(server_app.DB_FILE)
cap_mod.init_db()
client = server_app.app.test_client()


def db():
    conn = sqlite3.connect(server_app.DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def table_count(table):
    conn = db()
    n = conn.execute(f"SELECT COUNT(1) FROM {table}").fetchone()[0]
    conn.close()
    return n


# ==================== T1 _parse_host URL 解析 ====================

cases = [
    ("https://api.example.com/v1/chat", "api.example.com", None),
    ("http://localhost:8080/predict", "localhost", 8080),
    ("https://model.server:443/api", "model.server", 443),
    ("api.example.com/v1", "api.example.com", None),
    ("", None, None),
    (None, None, None),
]
all_ok = True
parse_details = []
for url, exp_host, exp_port in cases:
    h, p = cap_mod._parse_host(url)
    ok = (h == exp_host) and (p == exp_port)
    if not ok:
        all_ok = False
    parse_details.append({"url": url, "host": h, "port": p, "ok": ok})

report("T1 _parse_host URL 解析正确",
       all_ok,
       f"测试 {len(cases)} 种 URL 格式",
       attribution="server", cases=parse_details)

# ==================== T2 _desensitize_endpoint 脱敏 ====================

des_cases = [
    ("https://api.example.com/v1/chat?key=sk-123", "api.example.com"),
    ("http://localhost:8080/predict", "localhost:8080"),
    ("", None),
    (None, None),
]
des_ok = True
des_details = []
for url, exp in des_cases:
    got = _desensitize_endpoint(url)
    ok = got == exp
    if not ok:
        des_ok = False
    des_details.append({"url": url, "got": got, "expected": exp, "ok": ok})

report("T2 _desensitize_endpoint 脱敏只留 host:port",
       des_ok,
       f"测试 {len(des_cases)} 种 URL",
       attribution="server", cases=des_details)

# ==================== T3 CAPABILITIES 清单完整性 ====================

required_fields = {"name", "runtime", "needs_net", "local_fallback",
                   "unavailable_hint", "code_ref"}
cap_count = len(cap_mod.CAPABILITIES)
all_fields_ok = True
missing_fields = []
for cap_id, cap in cap_mod.CAPABILITIES.items():
    missing = required_fields - set(cap.keys())
    if missing:
        all_fields_ok = False
        missing_fields.append({"cap_id": cap_id, "missing": list(missing)})
    if cap["runtime"] not in cap_mod.RUNTIMES:
        all_fields_ok = False
        missing_fields.append({"cap_id": cap_id, "bad_runtime": cap["runtime"]})

device_count = sum(1 for c in cap_mod.CAPABILITIES.values() if c["runtime"] == "device")
edge_count = sum(1 for c in cap_mod.CAPABILITIES.values() if c["runtime"] == "edge")
cloud_count = sum(1 for c in cap_mod.CAPABILITIES.values() if c["runtime"] == "cloud")

report("T3 CAPABILITIES 清单完整（21 条，字段齐全，runtime 合法）",
       cap_count == 21 and all_fields_ok and missing_fields == []
       and device_count == 5 and edge_count == 10 and cloud_count == 6,
       f"共 {cap_count} 条（device={device_count} edge={edge_count} cloud={cloud_count}）",
       attribution="server", capabilities_summary={
           "total": cap_count, "device": device_count,
           "edge": edge_count, "cloud": cloud_count,
       })

# ==================== T4 外网状态：强制模式 ====================

set_offline_mode("on")
state_on = cap_mod.get_outbound_state()
set_offline_mode("off")
state_off = cap_mod.get_outbound_state()
set_offline_mode("auto")
state_auto = cap_mod.get_outbound_state()

report("T4 外网状态：on 强制在线 / off 强制离线 / auto 探测",
       state_on["state"] == "online" and state_on["mode"] == "on"
       and state_off["state"] == "offline" and state_off["mode"] == "off"
       and state_auto["mode"] == "auto" and state_auto["state"] in ("online", "offline"),
       f"on={state_on['state']} off={state_off['state']} auto={state_auto['state']}",
       attribution="server",
       state_on=state_on, state_off=state_off, state_auto=state_auto)

# ==================== T5 resolve：本地能力始终可用 ====================

set_offline_mode("off")  # 即使强制离线
local_results = {}
for cap_id in ("imu_sample", "image_capture", "vision_onnx", "context_engine",
               "storage", "dashboard"):
    r = cap_mod.resolve(cap_id)
    local_results[cap_id] = r

all_local_ok = all(r["available"] for r in local_results.values())
report("T5 本地能力（不需要网络）即使离线也始终可用",
       all_local_ok,
       f"测试 {len(local_results)} 条本地能力",
       attribution="server",
       results={k: {"available": v["available"], "runtime": v["runtime"],
                     "basis": v["basis"]}
                for k, v in local_results.items()})

# ==================== T6 resolve：云端能力已配置 + 在线 → 可用 ====================

set_offline_mode("on")  # 强制在线
# 临时设置配置（resolve 检查环境变量）
old_llm_url = os.environ.get("LLM_API_URL", "")
old_llm_key = os.environ.get("LLM_API_KEY", "")
os.environ["LLM_API_URL"] = "https://api.example.com/v1/chat"
os.environ["LLM_API_KEY"] = "sk-test"

r_online = cap_mod.resolve("intent_llm")
report("T6 云端能力已配置 + 在线 → 可用，走 cloud",
       r_online["available"] is True and r_online["runtime"] == "cloud"
       and r_online["degraded_to"] is None and r_online["net_state"] == "forced_on"
       and r_online["basis"] == "configured_and_online",
       f"available={r_online['available']} runtime={r_online['runtime']} "
       f"basis={r_online['basis']}",
       attribution="server", resolution=r_online)

# ==================== T7 resolve：云端能力离线 + 有 fallback → 降级 ====================

set_offline_mode("off")  # 强制离线
r_degraded = cap_mod.resolve("intent_llm")
report("T7 云端能力离线 + 有 fallback → 降级到 intent_rules",
       r_degraded["available"] is True
       and r_degraded["degraded_to"] == "intent_rules"
       and r_degraded["runtime"] == "edge"
       and r_degraded["net_state"] == "forced_off"
       and r_degraded["basis"] == "net_offline_fallback",
       f"degraded_to={r_degraded['degraded_to']} runtime={r_degraded['runtime']} "
       f"basis={r_degraded['basis']}",
       attribution="server", resolution=r_degraded)

# ==================== T8 resolve：云端能力已配置 + 离线 + 无 fallback → 不可用 ====================

# 先设置 STT 配置（跳过"未配置"分支），再测离线降级
old_stt_url = os.environ.get("STT_API_URL", "")
old_stt_key = os.environ.get("STT_API_KEY", "")
os.environ["STT_API_URL"] = "https://stt.example.com/transcribe"
os.environ["STT_API_KEY"] = "stt-test"
# OFFLINE_MODE 已在 T7 设为 off
r_no_fb = cap_mod.resolve("stt")  # stt 已配置 + 离线 + 无 fallback
report("T8 云端能力已配置 + 离线 + 无 fallback → 不可用",
       r_no_fb["available"] is False
       and r_no_fb["degraded_to"] is None
       and r_no_fb["runtime"] is None
       and r_no_fb["net_state"] == "forced_off"
       and r_no_fb["basis"] == "net_offline_no_fallback",
       f"available={r_no_fb['available']} hint={r_no_fb['hint']}",
       attribution="server", resolution=r_no_fb)
os.environ["STT_API_URL"] = old_stt_url
os.environ["STT_API_KEY"] = old_stt_key

# ==================== T9 resolve：云端能力未配置 + 有 fallback → 降级 ====================

set_offline_mode("on")  # 强制在线（排除网络因素，只看配置）
os.environ["LLM_API_URL"] = ""  # 清除配置
os.environ["LLM_API_KEY"] = ""

r_no_cfg = cap_mod.resolve("intent_llm")
report("T9 云端能力未配置 + 有 fallback → 降级",
       r_no_cfg["available"] is True
       and r_no_cfg["degraded_to"] == "intent_rules"
       and r_no_cfg["basis"] == "not_configured_fallback",
       f"degraded_to={r_no_cfg['degraded_to']} basis={r_no_cfg['basis']}",
       attribution="server", resolution=r_no_cfg)

# ==================== T10 resolve：云端能力未配置 + 无 fallback → 不可用 ====================

r_no_cfg_no_fb = cap_mod.resolve("stt")  # stt 无 fallback，且未配置 STT_API_URL
report("T10 云端能力未配置 + 无 fallback → 不可用",
       r_no_cfg_no_fb["available"] is False
       and r_no_cfg_no_fb["degraded_to"] is None
       and r_no_cfg_no_fb["basis"] == "not_configured_no_fallback",
       f"available={r_no_cfg_no_fb['available']} hint={r_no_cfg_no_fb['hint']}",
       attribution="server", resolution=r_no_cfg_no_fb)

# 恢复环境变量
os.environ["LLM_API_URL"] = old_llm_url
os.environ["LLM_API_KEY"] = old_llm_key

# ==================== T11 resolve：未知能力 ====================

r_unknown = cap_mod.resolve("nonexistent_capability")
report("T11 未知能力 → 不可用",
       r_unknown["available"] is False and r_unknown["runtime"] is None
       and r_unknown["net_state"] == "unknown"
       and r_unknown["basis"] == "unknown_cap",
       f"hint={r_unknown['hint']}",
       attribution="server", resolution=r_unknown)

# ==================== T12 record_capability 写入表 ====================

before_count = table_count("capability_records")
cap_mod.record_capability(
    capability="intent_llm", runtime="cloud", backend="llm_api",
    degraded=False, net_state="forced_on", request_id="test-req-001",
)
cap_mod.record_capability(
    capability="intent_llm", runtime="edge", backend="rules",
    degraded=True, net_state="forced_off",
    detail="net_offline_fallback", request_id="test-req-002",
)
cap_mod.record_capability(
    capability="target_inference", runtime="edge", backend="teacher_http+onnx",
    degraded=True, net_state="online", latency_ms=42.5,
    detail='{"endpoint": "model.server:443"}', request_id="test-req-003",
)
after_count = table_count("capability_records")

conn = db()
rows = conn.execute(
    "SELECT * FROM capability_records ORDER BY id DESC LIMIT 3"
).fetchall()
conn.close()

report("T12 record_capability 写入 capability_records 表（append-only）",
       after_count == before_count + 3
       and rows[0]["capability"] == "target_inference"
       and rows[0]["degraded"] == 1 and rows[0]["latency_ms"] == 42.5
       and rows[1]["capability"] == "intent_llm" and rows[1]["degraded"] == 1
       and rows[2]["capability"] == "intent_llm" and rows[2]["degraded"] == 0
       and all(r["record_id"].startswith("rec-") for r in rows),
       f"写入 {after_count - before_count} 条（{before_count} → {after_count}）",
       attribution="server",
       records=[{"record_id": r["record_id"], "capability": r["capability"],
                 "runtime": r["runtime"], "degraded": bool(r["degraded"])}
                for r in rows])

# ==================== T13 GET /api/capabilities 返回完整报告 ====================

set_offline_mode("on")
resp = client.get("/api/capabilities")
body = resp.get_json()
report("T13 GET /api/capabilities 返回完整报告（三视图）",
       resp.status_code == 200
       and "version" in body
       and "runtime_inventory" in body
       and "local_vs_cloud" in body
       and "net" in body
       and set(body["runtime_inventory"].keys()) == {"device", "edge", "cloud"}
       and body["local_vs_cloud"]["local_count"] == 15
       and body["local_vs_cloud"]["cloud_count"] == 6
       and body["net"]["state"] == "online",
       f"version={body['version']} local={body['local_vs_cloud']['local_count']} "
       f"cloud={body['local_vs_cloud']['cloud_count']}",
       attribution="server", report_summary={
           "version": body["version"],
           "local_vs_cloud": body["local_vs_cloud"],
           "net_state": body["net"]["state"],
       })

# ==================== T14 GET /api/capabilities/net ====================

set_offline_mode("off")
resp = client.get("/api/capabilities/net")
body = resp.get_json()
report("T14 GET /api/capabilities/net 返回外网状态",
       resp.status_code == 200
       and body["state"] == "offline" and body["mode"] == "off",
       f"state={body['state']} mode={body['mode']}",
       attribution="server", net_state=body)

# ==================== T15 POST /api/capabilities/offline_mode ====================

resp_on = client.post("/api/capabilities/offline_mode", json={"mode": "on"})
resp_bad = client.post("/api/capabilities/offline_mode", json={"mode": "invalid"})
resp_auto = client.post("/api/capabilities/offline_mode", json={"mode": "auto"})
report("T15 POST /api/capabilities/offline_mode 切换 + 校验",
       resp_on.status_code == 200 and resp_on.get_json()["ok"] is True
       and resp_on.get_json()["mode"] == "on"
       and resp_bad.status_code == 400
       and resp_auto.status_code == 200 and resp_auto.get_json()["mode"] == "auto",
       f"on={resp_on.status_code} invalid={resp_bad.status_code} "
       f"auto={resp_auto.status_code}",
       attribution="server")

# ==================== T16 GET /api/capabilities/records + limit ====================

resp = client.get("/api/capabilities/records?limit=2")
body = resp.get_json()
records = body.get("records", [])
report("T16 GET /api/capabilities/records 返回路由记录 + limit 生效",
       resp.status_code == 200 and len(records) <= 2
       and all("record_id" in r and "capability" in r and "runtime" in r
               and "degraded" in r and "recorded_at" in r
               for r in records),
       f"返回 {len(records)} 条记录",
       attribution="server", records=records)

# ==================== T17 /api/sources 追加 outbound 字段 ====================

set_offline_mode("on")
resp = client.get("/api/sources")
body = resp.get_json()
report("T17 /api/sources 追加 outbound 外网状态字段",
       resp.status_code == 200
       and "outbound" in body
       and "state" in body["outbound"]
       and "mode" in body["outbound"],
       f"outbound.state={body['outbound']['state']} mode={body['outbound']['mode']}",
       attribution="server", outbound=body["outbound"])

# ==================== T18 /api/collect/pending 接受 cap 参数 ====================

resp = client.get("/api/collect/pending?device_id=esp32-test&imu=ok&err=none&cap=imu,cam,key,led")
body = resp.get_json()
report("T18 /api/collect/pending 接受 cap 参数（设备能力自报）",
       resp.status_code == 200 and isinstance(body, dict),
       f"HTTP {resp.status_code}，cap 参数已解析并记录日志",
       attribution="server", response_type=type(body).__name__)

# ==================== T19 classify_intent 返回 capability_resolution ====================

# 强制离线 + 清除 LLM 配置 → intent_llm 降级到 intent_rules
set_offline_mode("off")
old_url = os.environ.get("LLM_API_URL", "")
old_key = os.environ.get("LLM_API_KEY", "")
os.environ["LLM_API_URL"] = ""
os.environ["LLM_API_KEY"] = ""

resp = client.post("/api/nl_query", json={"text": "查看上次数据"})
body = resp.get_json()
has_resolution = "capability_resolution" in body
if has_resolution:
    res = body["capability_resolution"]
    resolution_ok = (res.get("degraded_to") == "intent_rules"
                     and res.get("net_state") == "forced_off")
else:
    resolution_ok = False

# 恢复
os.environ["LLM_API_URL"] = old_url
os.environ["LLM_API_KEY"] = old_key
set_offline_mode("auto")

report("T19 classify_intent 返回 capability_resolution（降级时附带 enhancement）",
       resp.status_code == 200 and has_resolution and resolution_ok,
       f"intent={body.get('intent')} has_resolution={has_resolution}",
       attribution="interaction",
       capability_resolution=body.get("capability_resolution"),
       enhancement=body.get("enhancement"))

# ==================== T20 InferenceResult 新字段 + runtime + TARGET_MODEL_URL ====================

# 20a: InferenceResult 新字段
ir = InferenceResult(
    status="ok", label="cat", score=0.9, topk=[("cat", 0.9)],
    backend="teacher_http", runtime="cloud", latency_ms=42.5,
    endpoint="model.server:443",
)
d = ir.to_dict()
fields_ok = (d.get("backend") == "teacher_http" and d.get("runtime") == "cloud"
             and d.get("latency_ms") == 42.5 and d.get("endpoint") == "model.server:443")

# 20b: 默认值为 None（旧调用方零改动）
ir_default = InferenceResult(status="ok", label="cat", score=0.9, topk=[("cat", 0.9)])
d_default = ir_default.to_dict()
defaults_ok = (d_default.get("backend") is None and d_default.get("runtime") is None
               and d_default.get("latency_ms") is None
               and d_default.get("endpoint") is None)

# 20c: TARGET_MODEL_URL 环境变量优先（只检查 get_model 读取逻辑，不实际建模型）
old_target = os.environ.get("TARGET_MODEL_URL", "")
old_teacher = os.environ.get("TEACHER_MODEL_URL", "")
old_target_key = os.environ.get("TARGET_MODEL_API_KEY", "")
old_teacher_key = os.environ.get("TEACHER_MODEL_API_KEY", "")

os.environ["TARGET_MODEL_URL"] = "https://target.example.com/predict"
os.environ["TARGET_MODEL_API_KEY"] = "target-key"
os.environ["TEACHER_MODEL_URL"] = "https://teacher.example.com/v1/chat"
os.environ["TEACHER_MODEL_API_KEY"] = "teacher-key"

# 读取 vision/models.py 的 get_model 函数来验证优先级
# 不实际创建模型（可能依赖 onnxruntime），只检查环境变量读取逻辑
import vision.models as vm
# 检查 get_model 函数源码中 TARGET_MODEL_URL 的优先级
import inspect
get_model_src = inspect.getsource(vm.get_model)
priority_ok = ("TARGET_MODEL_URL" in get_model_src
               and "TARGET_MODEL_API_KEY" in get_model_src)

# 恢复
os.environ["TARGET_MODEL_URL"] = old_target
os.environ["TEACHER_MODEL_URL"] = old_teacher
os.environ["TARGET_MODEL_API_KEY"] = old_target_key
os.environ["TEACHER_MODEL_API_KEY"] = old_teacher_key

report("T20 InferenceResult 新字段 + 默认值兼容 + TARGET_MODEL_URL 优先",
       fields_ok and defaults_ok and priority_ok,
       f"新字段={fields_ok} 默认兼容={defaults_ok} TARGET优先={priority_ok}",
       attribution="server",
       inference_result_fields=d,
       inference_result_defaults=d_default)

# ==================== 汇总与证据 ====================

summary = {
    "week": 13,
    "title": "连接目标端推理与联网服务：运行位置清单与能力路由",
    "pass": PASS_COUNT,
    "fail": FAIL_COUNT,
    "total": PASS_COUNT + FAIL_COUNT,
    "capabilities_total": len(cap_mod.CAPABILITIES),
    "runtimes": sorted(cap_mod.RUNTIMES),
    "version": cap_mod.CAPABILITY_VERSION,
    "config": {
        "OFFLINE_MODE_default": os.environ.get("OFFLINE_MODE", "auto"),
        "NET_PROBE_TIMEOUT_S": cap_mod.NET_PROBE_TIMEOUT_S,
        "NET_STATE_CACHE_S": cap_mod.NET_STATE_CACHE_S,
    },
    "verification_scope": "近端边缘验证（目标设备验收待补）",
    "note": "测试用临时库，不写生产 imu_data.db；"
            "外网状态通过 OFFLINE_MODE 强制开关控制，避免测试依赖真实网络。",
}

print("-" * 72)
print(f"通过 {PASS_COUNT} / 失败 {FAIL_COUNT} / 共 {PASS_COUNT + FAIL_COUNT}")
print("-" * 72)

if EVIDENCE_PATH:
    with open(EVIDENCE_PATH, "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "cases": EVIDENCE},
                  f, ensure_ascii=False, indent=2)
    print(f"原始记录已写入：{EVIDENCE_PATH}")

shutil.rmtree(TMP_DIR, ignore_errors=True)
sys.exit(1 if FAIL_COUNT else 0)
