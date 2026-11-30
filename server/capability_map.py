# -*- coding: utf-8 -*-
"""第 13 周：连接目标端推理与联网服务——运行位置清单与能力路由。

本周要回答的问题：
  1. 系统里每一项能力（imu_sample / intent_llm / stt / target_inference …）
     到底跑在 device / edge / cloud 哪个位置？
  2. 当前网络是否可达外网？不可达时哪些能力自动降级、降级到哪条备用路径？
  3. 每一次实际路由决策（走了哪条路、为什么走这条路）能否 append-only 留痕？

本模块是「运行位置与能力路由」的唯一权威，只做四件事：

  1. 运行位置清单（CAPABILITIES）：19 条能力，每条标注 runtime / needs_net /
     local_fallback / unavailable_hint / code_ref。清单是静态声明，不依赖运行时。

  2. 外网可达性判定（get_outbound_state）：
       - auto 模式：TCP 探测 LLM_API_URL → TARGET_MODEL_URL → TEACHER_MODEL_URL
         → 114.114.114.114:53，任一成功即 online；全部失败即 offline。
         结果缓存 5 秒，避免每次请求都探测。
       - on 模式（OFFLINE_MODE=on）：强制视为 online，跳过探测。
       - off 模式（OFFLINE_MODE=off）：强制视为 offline，跳过探测。

  3. 能力路由决策（resolve）：给定 cap_id，返回
     {available, runtime, degraded_to, hint, net_state, basis}。
     需要外网但外网不可达 → 降级到 local_fallback（若有）或标记不可用。

  4. 路由记录（capability_records 表）：append-only 记录每次实际路由决策，
     便于事后审计"这次走了哪条路"。

与既有代码的分工（严格增量，不重写底层）：

  * 第 8 周 vision/models.py 的 TeacherBaselineModel（HTTP 优先 + ONNX 兜底）
    保持原样；本周只是给它加 TARGET_MODEL_URL 环境变量和 runtime/latency 标注。
  * 第 5 周 stt/tts 的配置检查保持原样；本周只是在降级文案里附上 hint。
  * 第 10 周 source_state 的"设备↔服务器内网心跳"与本周的"外网可达性"是两件事，
    互不覆盖。
  * 不写 imu_data / image_records / inference_results / human_feedbacks。

运行位置：服务端（与 app.py 同进程）。
测试：server/test_week13.py（固定 now + 临时库 + 环境变量压参）。
"""

import logging
import os
import socket
import sqlite3
import time
import uuid

from flask import Blueprint, jsonify, request

# ==================== 版本与常量 ====================

CAPABILITY_VERSION = "week13-capability@1.0.0"

# 三种运行位置
RUNTIMES = {"device", "edge", "cloud"}

# ==================== 外网探测参数 ====================

# OFFLINE_MODE: auto（默认，按探测结果）/ on（强制在线）/ off（强制离线）
OFFLINE_MODE = os.environ.get("OFFLINE_MODE", "auto").lower()

# TCP 探测超时（秒）
NET_PROBE_TIMEOUT_S = float(os.environ.get("NET_PROBE_TIMEOUT_S", "1.5"))

# 探测结果缓存时长（秒）
NET_STATE_CACHE_S = float(os.environ.get("NET_STATE_CACHE_S", "5.0"))

# ==================== 能力清单（19 条） ====================
# 每条能力：
#   name           中文短名
#   runtime        默认运行位置 device/edge/cloud
#   needs_net      是否需要外网
#   local_fallback 外网不可用时的降级能力（cap_id 或 None）
#   unavailable_hint 不可用时的对外文案
#   code_ref       代码位置（便于前端/文档跳转）

CAPABILITIES = {
    # ---- device（5 条）：跑在 ESP32 上 ----
    "imu_sample": {
        "name": "IMU 采样",
        "runtime": "device",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "设备 IMU 未就绪或读取失败",
        "code_ref": "main/sampling_task.c",
    },
    "image_capture": {
        "name": "图像采集",
        "runtime": "device",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "设备摄像头未就绪",
        "code_ref": "main/image_capture.c",
    },
    "inquiry_key_feedback": {
        "name": "按键反馈",
        "runtime": "device",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "设备按键或 LED 未就绪",
        "code_ref": "main/inquiry_handler.c",
    },
    "help_button": {
        "name": "求助按键",
        "runtime": "device",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "设备求助按键未就绪",
        "code_ref": "main/command_handler.c",
    },
    "led_status": {
        "name": "LED 状态指示",
        "runtime": "device",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "设备 LED 未就绪",
        "code_ref": "main/command_handler.c",
    },

    # ---- edge（8 条）：跑在本地服务器 ----
    "vision_onnx": {
        "name": "本地视觉推理（ONNX）",
        "runtime": "edge",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "本地 ONNX 模型不可用（模型文件缺失或 onnxruntime 未安装）",
        "code_ref": "server/vision/models.py",
    },
    "usability_check": {
        "name": "画面可用性检查",
        "runtime": "edge",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "画面检查不可用",
        "code_ref": "server/vision/models.py",
    },
    "reject_decision": {
        "name": "拒识判定",
        "runtime": "edge",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "拒识判定不可用",
        "code_ref": "server/vision/models.py",
    },
    "inquiry_gating": {
        "name": "询问门控（G1–G6）",
        "runtime": "edge",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "询问门控不可用",
        "code_ref": "server/inquiry.py",
    },
    "context_engine": {
        "name": "上下文引擎（R1–R10）",
        "runtime": "edge",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "上下文引擎不可用",
        "code_ref": "server/context_engine.py",
    },
    "reminder_pref": {
        "name": "提醒偏好（F1–F5）",
        "runtime": "edge",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "提醒偏好不可用",
        "code_ref": "server/reminder_pref.py",
    },
    "source_state": {
        "name": "多来源状态聚合",
        "runtime": "edge",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "来源状态聚合不可用",
        "code_ref": "server/source_state.py",
    },
    "storage": {
        "name": "数据存储（SQLite）",
        "runtime": "edge",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "数据库不可用",
        "code_ref": "server/app.py",
    },

    # ---- cloud（6 条）：需要外网 ----
    "dashboard": {
        "name": "Web 仪表盘",
        "runtime": "edge",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "仪表盘不可用",
        "code_ref": "server/templates/index.html",
    },
    "intent_llm": {
        "name": "意图识别（LLM）",
        "runtime": "cloud",
        "needs_net": True,
        "local_fallback": "intent_rules",
        "unavailable_hint": "语言服务不可用，已回退到规则匹配",
        "code_ref": "server/app.py",
    },
    "intent_rules": {
        "name": "意图识别（规则）",
        "runtime": "edge",
        "needs_net": False,
        "local_fallback": None,
        "unavailable_hint": "规则匹配不可用",
        "code_ref": "server/app.py",
    },
    "stt": {
        "name": "语音识别（STT）",
        "runtime": "cloud",
        "needs_net": True,
        "local_fallback": None,
        "unavailable_hint": "语音识别服务未配置或网络不可达，请使用文字输入",
        "code_ref": "server/app.py",
    },
    "tts": {
        "name": "语音合成（TTS）",
        "runtime": "cloud",
        "needs_net": True,
        "local_fallback": None,
        "unavailable_hint": "语音合成服务未配置或网络不可达，请查看文字结果",
        "code_ref": "server/app.py",
    },
    "target_inference": {
        "name": "目标端推理（教师 HTTP）",
        "runtime": "cloud",
        "needs_net": True,
        "local_fallback": "vision_onnx",
        "unavailable_hint": "目标端推理不可用，已回退到本地 ONNX",
        "code_ref": "server/vision/models.py",
    },
    "intent_llm_full": {
        "name": "语言增强（LLM 完整服务）",
        "runtime": "cloud",
        "needs_net": True,
        "local_fallback": "intent_rules",
        "unavailable_hint": "语言增强不可用，已回退到规则匹配",
        "code_ref": "server/app.py",
    },
    "vlm": {
        "name": "视觉语言模型（VLM）",
        "runtime": "cloud",
        "needs_net": True,
        "local_fallback": "vision_onnx",
        "unavailable_hint": "VLM 不可用，已回退到本地视觉推理",
        "code_ref": "server/vision/models.py",
    },
}


# ==================== 外网可达性探测 ====================

_logger = logging.getLogger("capability_map")
_logger.setLevel(logging.INFO)
_logger.propagate = False
if not _logger.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("[CAP] %(message)s"))
    _logger.addHandler(_h)

_db_file = "imu_data.db"
_log = None

# 探测结果缓存
_cache = {"state": None, "ts": 0.0, "detail": {}}


def configure(db_file, log=None):
    """注入数据库路径与日志回调（与 reminder_pref.configure 同一风格）。"""
    global _db_file, _log
    _db_file = db_file
    _log = log


def init_db():
    """建 capability_records 表（append-only 路由记录）。"""
    conn = sqlite3.connect(_db_file)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS capability_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            record_id TEXT NOT NULL,
            request_id TEXT,
            capability TEXT NOT NULL,
            runtime TEXT NOT NULL,
            backend TEXT,
            degraded INTEGER NOT NULL DEFAULT 0,
            net_state TEXT,
            latency_ms REAL,
            detail TEXT,
            recorded_at REAL NOT NULL
        )
    """)
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_cap_records_cap
        ON capability_records(capability, recorded_at)
    """)
    conn.commit()
    conn.close()


def _parse_host(url):
    """从 URL 里提取 (host, port)，仅用于 TCP 探测。

    不做完整 URL 解析，只处理 http(s)://host:port/path 的常见形式。
    """
    if not url:
        return None, None
    s = url.strip()
    for prefix in ("https://", "http://"):
        if s.lower().startswith(prefix):
            s = s[len(prefix):]
            break
    # 去掉 path / query
    s = s.split("/")[0].split("?")[0]
    if ":" in s:
        host, port_s = s.rsplit(":", 1)
        try:
            port = int(port_s)
        except ValueError:
            return host, None
        return host, port
    return s, None


def _tcp_probe(host, port, timeout):
    """TCP 连接探测，成功返回 True，失败返回 False。"""
    if not host:
        return False
    if port is None:
        port = 443  # 默认 HTTPS 端口
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.close()
        return True
    except Exception:
        return False


def _detect_outbound():
    """探测外网可达性。

    按优先级依次尝试：
      1. LLM_API_URL（语言服务）
      2. TARGET_MODEL_URL（目标端推理）
      3. TEACHER_MODEL_URL（教师基线 HTTP）
      4. 114.114.114.114:53（DNS 兜底）
    任一成功即 online；全部失败即 offline。
    结果缓存 NET_STATE_CACHE_S 秒。
    """
    now = time.time()
    if _cache["state"] is not None and (now - _cache["ts"]) < NET_STATE_CACHE_S:
        return _cache["state"], _cache["detail"]

    detail = {"probes": [], "result": "offline"}
    targets = []

    llm_url = os.environ.get("LLM_API_URL", "").strip()
    if llm_url:
        targets.append(("llm_api", llm_url))

    target_url = os.environ.get("TARGET_MODEL_URL", "").strip()
    if target_url:
        targets.append(("target_model", target_url))

    teacher_url = os.environ.get("TEACHER_MODEL_URL", "").strip()
    if teacher_url:
        targets.append(("teacher_model", teacher_url))

    # DNS 兜底
    targets.append(("dns_fallback", "114.114.114.114:53"))

    state = "offline"
    for label, url_or_addr in targets:
        if ":" in url_or_addr and not url_or_addr.startswith("http"):
            # 直接 host:port 形式
            parts = url_or_addr.rsplit(":", 1)
            host = parts[0]
            port = int(parts[1]) if len(parts) > 1 else 443
        else:
            host, port = _parse_host(url_or_addr)
        ok = _tcp_probe(host, port, NET_PROBE_TIMEOUT_S)
        detail["probes"].append({
            "label": label,
            "target": url_or_addr,
            "ok": ok,
        })
        if ok:
            state = "online"
            break  # 任一成功即可

    detail["result"] = state
    _cache["state"] = state
    _cache["ts"] = now
    _cache["detail"] = detail
    return state, detail


def get_outbound_state():
    """获取当前外网状态（尊重 OFFLINE_MODE 强制开关）。

    返回 {"state": "online"|"offline", "mode": "auto"|"on"|"off", "detail": {...}}
    """
    mode = OFFLINE_MODE
    if mode == "on":
        return {"state": "online", "mode": "on", "detail": {"forced": True}}
    if mode == "off":
        return {"state": "offline", "mode": "off", "detail": {"forced": True}}

    state, detail = _detect_outbound()
    return {"state": state, "mode": "auto", "detail": detail}


def _resolve_cloud_configured(cap_id):
    """检查某个 cloud 能力是否有具体配置（URL / Key）。

    返回 (configured: bool, hint: str)。
    """
    if cap_id in ("intent_llm", "intent_llm_full"):
        url = os.environ.get("LLM_API_URL", "").strip()
        key = os.environ.get("LLM_API_KEY", "").strip()
        if url and key:
            return True, ""
        return False, "LLM_API_URL 或 LLM_API_KEY 未配置"
    if cap_id == "stt":
        url = os.environ.get("STT_API_URL", "").strip()
        key = os.environ.get("STT_API_KEY", "").strip()
        if url and key:
            return True, ""
        return False, "STT_API_URL 或 STT_API_KEY 未配置"
    if cap_id == "tts":
        url = os.environ.get("TTS_API_URL", "").strip()
        key = os.environ.get("TTS_API_KEY", "").strip()
        if url and key:
            return True, ""
        return False, "TTS_API_URL 或 TTS_API_KEY 未配置"
    if cap_id == "target_inference":
        target_url = os.environ.get("TARGET_MODEL_URL", "").strip()
        teacher_url = os.environ.get("TEACHER_MODEL_URL", "").strip()
        if target_url or teacher_url:
            return True, ""
        return False, "TARGET_MODEL_URL 与 TEACHER_MODEL_URL 均未配置"
    if cap_id == "vlm":
        return False, "VLM 尚未接入"
    return False, f"未知 cloud 能力: {cap_id}"


def resolve(cap_id):
    """能力路由决策。

    给定 cap_id，返回：
      available     当前是否可用
      runtime       实际运行位置
      degraded_to   降级到的备用能力（cap_id 或 None）
      hint          对外文案（降级/不可用时的说明）
      net_state     当前外网状态（online/offline/forced_on/forced_off）
      basis         决策依据（configured/probed/fallback/forced）
    """
    cap = CAPABILITIES.get(cap_id)
    if cap is None:
        return {
            "available": False,
            "runtime": None,
            "degraded_to": None,
            "hint": f"未知能力: {cap_id}",
            "net_state": "unknown",
            "basis": "unknown_cap",
        }

    outbound = get_outbound_state()
    net_state = outbound["state"]
    if outbound["mode"] == "on":
        net_state = "forced_on"
    elif outbound["mode"] == "off":
        net_state = "forced_off"

    # 不需要外网的能力：直接可用
    if not cap["needs_net"]:
        return {
            "available": True,
            "runtime": cap["runtime"],
            "degraded_to": None,
            "hint": "",
            "net_state": net_state,
            "basis": "local_no_net_needed",
        }

    # 需要外网的能力：检查配置 + 网络
    configured, config_hint = _resolve_cloud_configured(cap_id)
    if not configured:
        # 未配置 → 降级或不可用
        fallback = cap.get("local_fallback")
        if fallback:
            return {
                "available": True,
                "runtime": CAPABILITIES.get(fallback, {}).get("runtime", "edge"),
                "degraded_to": fallback,
                "hint": cap["unavailable_hint"],
                "net_state": net_state,
                "basis": "not_configured_fallback",
            }
        return {
            "available": False,
            "runtime": None,
            "degraded_to": None,
            "hint": config_hint or cap["unavailable_hint"],
            "net_state": net_state,
            "basis": "not_configured_no_fallback",
        }

    # 已配置但网络不可达 → 降级或不可用
    if outbound["state"] == "offline":
        fallback = cap.get("local_fallback")
        if fallback:
            return {
                "available": True,
                "runtime": CAPABILITIES.get(fallback, {}).get("runtime", "edge"),
                "degraded_to": fallback,
                "hint": cap["unavailable_hint"],
                "net_state": net_state,
                "basis": "net_offline_fallback",
            }
        return {
            "available": False,
            "runtime": None,
            "degraded_to": None,
            "hint": cap["unavailable_hint"],
            "net_state": net_state,
            "basis": "net_offline_no_fallback",
        }

    # 已配置且网络可达 → 正常可用
    return {
        "available": True,
        "runtime": cap["runtime"],
        "degraded_to": None,
        "hint": "",
        "net_state": net_state,
        "basis": "configured_and_online",
    }


# ==================== 路由记录（append-only） ====================

def record_capability(capability, runtime, backend=None, degraded=False,
                      net_state=None, latency_ms=None, detail=None,
                      request_id=None):
    """写入一条路由记录到 capability_records 表。"""
    try:
        conn = sqlite3.connect(_db_file)
        c = conn.cursor()
        c.execute("""
            INSERT INTO capability_records
            (record_id, request_id, capability, runtime, backend, degraded,
             net_state, latency_ms, detail, recorded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            "rec-" + uuid.uuid4().hex[:12],
            request_id,
            capability,
            runtime,
            backend,
            1 if degraded else 0,
            net_state,
            latency_ms,
            detail,
            time.time(),
        ))
        conn.commit()
        conn.close()
    except Exception as e:
        _logger.warning(f"路由记录写入失败（不影响主流程）: {e}")


# ==================== 报告 ====================

def capability_report():
    """生成能力报告（三视图：运行位置清单 + 本地 vs 云端 + 网络状态）。"""
    outbound = get_outbound_state()

    # 视图 1：运行位置清单（按 runtime 分组）
    by_runtime = {"device": [], "edge": [], "cloud": []}
    for cap_id, cap in CAPABILITIES.items():
        r = resolve(cap_id)
        by_runtime[cap["runtime"]].append({
            "cap_id": cap_id,
            "name": cap["name"],
            "available": r["available"],
            "degraded_to": r["degraded_to"],
            "hint": r["hint"],
            "code_ref": cap["code_ref"],
        })

    # 视图 2：本地 vs 云端对照
    local_count = sum(1 for c in CAPABILITIES.values() if not c["needs_net"])
    cloud_count = sum(1 for c in CAPABILITIES.values() if c["needs_net"])
    cloud_available = sum(
        1 for cap_id, c in CAPABILITIES.items()
        if c["needs_net"] and resolve(cap_id)["available"]
    )

    # 视图 3：网络状态
    net = {
        "state": outbound["state"],
        "mode": outbound["mode"],
        "probes": outbound["detail"].get("probes", []),
    }

    return {
        "version": CAPABILITY_VERSION,
        "runtime_inventory": by_runtime,
        "local_vs_cloud": {
            "local_count": local_count,
            "cloud_count": cloud_count,
            "cloud_available": cloud_available,
        },
        "net": net,
    }


# ==================== Blueprint ====================

bp = Blueprint("capability_map", __name__)


@bp.route("/api/capabilities", methods=["GET"])
def api_capabilities():
    """GET /api/capabilities —— 返回完整能力报告。"""
    return jsonify(capability_report())


@bp.route("/api/capabilities/net", methods=["GET"])
def api_net_state():
    """GET /api/capabilities/net —— 返回当前外网状态。"""
    return jsonify(get_outbound_state())


@bp.route("/api/capabilities/offline_mode", methods=["POST"])
def api_set_offline_mode():
    """POST /api/capabilities/offline_mode —— 运行时切换 OFFLINE_MODE。

    请求体：{"mode": "auto"|"on"|"off"}
    注意：只改运行时状态，不写配置文件；重启服务后恢复环境变量默认值。
    """
    global OFFLINE_MODE
    data = request.get_json(silent=True) or {}
    mode = str(data.get("mode", "")).strip().lower()
    if mode not in ("auto", "on", "off"):
        return jsonify({"error": "mode 必须是 auto / on / off"}), 400
    OFFLINE_MODE = mode
    # 清缓存，让下次 get_outbound_state 重新探测
    _cache["state"] = None
    _cache["ts"] = 0.0
    _cache["detail"] = {}
    return jsonify({"mode": mode, "ok": True})


@bp.route("/api/capabilities/records", methods=["GET"])
def api_records():
    """GET /api/capabilities/records?limit=50 —— 返回最近的路由记录。"""
    limit = request.args.get("limit", 50, type=int)
    limit = max(1, min(limit, 500))
    conn = sqlite3.connect(_db_file)
    c = conn.cursor()
    c.execute("""
        SELECT record_id, request_id, capability, runtime, backend, degraded,
               net_state, latency_ms, detail, recorded_at
        FROM capability_records
        ORDER BY recorded_at DESC
        LIMIT ?
    """, (limit,))
    rows = c.fetchall()
    conn.close()
    return jsonify({
        "records": [
            {
                "record_id": r[0],
                "request_id": r[1],
                "capability": r[2],
                "runtime": r[3],
                "backend": r[4],
                "degraded": bool(r[5]),
                "net_state": r[6],
                "latency_ms": r[7],
                "detail": r[8],
                "recorded_at": r[9],
            }
            for r in rows
        ],
    })
