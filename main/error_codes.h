/**
 * 结构化错误码定义
 *
 * 第 15 周任务：为关键错误场景定义统一错误码，
 * 便于日志检索、前端展示和测试定位。
 *
 * 错误码分类：
 *   0x01~0x0F  数据异常（重复、乱序等）
 *   0x10~0x1F  命令异常（过期、超时等）
 *   0x20~0x2F  服务异常（不可用、拒绝等）
 */

#ifndef ERROR_CODES_H
#define ERROR_CODES_H

/* ---- 数据异常 ---- */
#define ERR_DUPLICATE       0x01    /* 重复数据（相同设备+时刻+加速度值） */
#define ERR_OUT_OF_ORDER    0x02    /* 乱序到达（observed_at 早于最新一条） */

/* ---- 命令异常 ---- */
#define ERR_EXPIRED         0x10    /* 命令已过期（超过 ttl_s） */
#define ERR_TIMEOUT         0x11    /* 请求超时（网络或服务端无响应） */

/* ---- 服务异常 ---- */
#define ERR_SERVICE_UNAVAIL 0x20    /* 服务不可用（HTTP 5xx 或连接失败） */
#define ERR_REJECTED        0x21    /* 请求被拒绝（HTTP 4xx，如 409 已答复） */

#endif /* ERROR_CODES_H */
