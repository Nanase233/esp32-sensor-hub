/**
 * 离线观测缓存（第 14 周）
 *
 * 目的：断网期间把已经观测到的 IMU 数据留在设备本地，恢复后按原观测时间
 * 补传，让"本地已保存"与"远端已收到"成为可以分别回答的两件事。
 *
 * 介质选择（重要边界）：
 *   - 用内部 RAM 环形缓冲，不用 flash（SPIFFS/NVS）。
 *     分区表只保留现有 factory/nvs/phy 布局，改分区属于底层变更；
 *     NVS 是 KV 存储、按扇区写放大，不适合 2Hz 的连续观测流。
 *   - 因此本模块不承诺跨重启保留：设备重启后缓存清空，
 *     缺失区间由服务端按 boot_id 与链路中断时长记账并如实告知，
 *     绝不把缺失的数据补造成"已收到"。
 *   - 所有访问都走本文件的接口；将来若换成 flash 定长记录文件，
 *     只需替换 offline_buffer.c 的内部实现，调用方不需要改动。
 *
 * 队满策略：
 *   丢弃最旧一条并让 dropped 计数递增，调用方必须把丢弃说出来（不静默隐藏）。
 *
 * 时间语义：
 *   记录里只保存 observed_uptime_ms（观测时的开机毫秒），补传时不改；
 *   send_uptime_ms 与 boot_id 在真正发请求前由调用方按当时取值填入，
 *   服务端据此算出"观测→发送"的滞留时长，从而识别这是补传。
 */

#ifndef OFFLINE_BUFFER_H
#define OFFLINE_BUFFER_H

#include <stdbool.h>
#include <stdint.h>

/* 容量：256 条 × 24B ≈ 6KB 内部 RAM。
 * 按上传批次粒度入队（50ms 采样 / 每 10 个样本一次上传机会 = 2 条/秒），
 * 可覆盖约 128 秒断网；超出即丢最旧并计数。 */
#define OFFLINE_BUF_CAPACITY 256

/** 一条待发送的观测记录（只保留原始值与观测时刻）。 */
typedef struct {
    float    ax;                    /* X 轴加速度 m/s²（观测原值，不加工） */
    float    ay;                    /* Y 轴加速度 m/s² */
    float    az;                    /* Z 轴加速度 m/s² */
    uint64_t observed_uptime_ms;    /* 观测完成时的开机毫秒，补传时保持不变 */
} offline_record_t;

/** 入队结果。 */
typedef enum {
    OFFLINE_PUSH_QUEUED = 0,        /* 已本地保存 */
    OFFLINE_PUSH_DROPPED_OLDEST,    /* 队满：丢弃最旧一条后才保存本条 */
} offline_push_result_t;

/** 初始化（清零计数与读写指针）。 */
void offline_buffer_init(void);

/**
 * 保存一条观测。
 *
 * @return OFFLINE_PUSH_QUEUED 正常入队；
 *         OFFLINE_PUSH_DROPPED_OLDEST 队满，已丢弃最旧一条（dropped 计数已加）
 */
offline_push_result_t offline_buffer_push(const offline_record_t *rec);

/**
 * 取出最旧一条（补传时使用）。
 *
 * @param rec 输出：取到的记录
 * @return true 取到；false 缓存为空
 */
bool offline_buffer_pop(offline_record_t *rec);

/**
 * 把刚取出但发送失败的一条放回队首，保持观测顺序。
 *
 * @return true 放回成功；false 缓存已满（调用方应视为丢弃并计数）
 */
bool offline_buffer_unshift(const offline_record_t *rec);

/** 当前待发送条数。 */
uint32_t offline_buffer_pending(void);

/** 本次开机累计因队满被丢弃的条数（不清零，供心跳与页面告警）。 */
uint32_t offline_buffer_dropped(void);

/** 缓存容量（编译期常量，供心跳上报与前端进度条使用）。 */
uint32_t offline_buffer_capacity(void);

/** 最旧待发送记录的观测时刻（开机毫秒）；缓存为空时返回 0。 */
uint64_t offline_buffer_oldest_observed_ms(void);

/** 缓存是否已满（满即意味着后续入队会丢最旧）。 */
bool offline_buffer_is_full(void);

#endif /* OFFLINE_BUFFER_H */
