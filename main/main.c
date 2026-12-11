/**
 * ESP32-S3-EYE IMU 数据采集主程序
 *
 * 功能：
 *   1. 初始化 QMA7981 加速度计
 *   2. 连接 WiFi
 *   3. 持续采集 IMU 数据并上传服务器
 *   4. 串口同步输出（调试用）
 *   5. 按键触发与物理反馈（第 3 周任务）
 *   6. 断网时本地缓存 + 恢复后限速补传（第 14 周任务）
 */

#include <stdio.h>
#include <stdbool.h>
#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "qma7981.h"
#include "wifi_manager.h"
#include "http_uploader.h"
#include "command_handler.h"
#include "button_handler.h"
#include "image_capture.h"
#include "inquiry_handler.h"
#include "sampling_state.h"
#include "offline_buffer.h"

static const char *TAG = "MAIN";

/* 采样间隔（ms），对应约 20Hz 采样率 */
#define SAMPLE_INTERVAL_MS  50

/* 每采集 N 个样本上传一次（减少网络请求频率） */
#define UPLOAD_BATCH_SIZE   10

/* 第 14 周：恢复后每轮最多补发几条，避免积压一次性打爆链路 */
#define REPLAY_MAX_PER_TICK 2

/* 第 14 周：受控重试的退避窗口。
 *
 * 上传失败时 HTTP 会阻塞采样循环近一个超时周期。如果每个批次都照常重试，
 * 缓存增速会退化成"一次失败一条"（实测约 10 秒/条），256 条要几十分钟才写满，
 * offline_buffer 宣称的"约 128 秒断网容量"也就无从验证。
 * 因此失败后进入退避窗口：窗口内只缓存、不发 HTTP，缓存按正常上报速率
 * （2 条/秒）增长；窗口长度从 1 秒起翻倍，最长 8 秒，成功一次立即退出。 */
#define RETRY_BACKOFF_INIT_MS  1000
#define RETRY_BACKOFF_MAX_MS   8000

/* 退避状态：g_backoff_ms 为 0 表示链路正常，不做任何限速 */
static uint32_t g_backoff_ms = 0;
static uint64_t g_retry_after_us = 0;

/**
 * 把一条观测存入本地缓存，并在串口明确告知送达状态（第 14 周）。
 *
 * 文案约束：本地保存成功只能说"远端未收到"，队满丢最旧必须说出来，
 * 两种情况都不允许静默隐藏。
 */
static void buffer_observation(const qma7981_data_t *data, uint64_t observed_us)
{
    offline_record_t rec = {
        .ax = data->x,
        .ay = data->y,
        .az = data->z,
        .observed_uptime_ms = observed_us / 1000,
    };

    offline_push_result_t res = offline_buffer_push(&rec);
    if (res == OFFLINE_PUSH_DROPPED_OLDEST) {
        ESP_LOGW(TAG, "缓存已满，丢弃最旧 1 条：本地已保存 %lu 条，累计丢弃 %lu 条，远端未收到",
                 (unsigned long)offline_buffer_pending(),
                 (unsigned long)offline_buffer_dropped());
    } else {
        ESP_LOGI(TAG, "本地已保存 %lu 条（远端未收到）",
                 (unsigned long)offline_buffer_pending());
    }
}

/**
 * 当前是否允许发起 HTTP（第 14 周：受控重试）。
 *
 * 退避窗口未结束时返回 false，调用方只缓存、不重试。
 */
static bool retry_window_elapsed(void)
{
    if (g_backoff_ms == 0) {
        return true;
    }
    return (uint64_t)esp_timer_get_time() >= g_retry_after_us;
}

/**
 * 记录一次链路失败：延长退避窗口并说明期间的处理方式（第 14 周）。
 */
static void note_link_down(void)
{
    if (g_backoff_ms == 0) {
        g_backoff_ms = RETRY_BACKOFF_INIT_MS;
    } else if (g_backoff_ms < RETRY_BACKOFF_MAX_MS) {
        g_backoff_ms *= 2;
        if (g_backoff_ms > RETRY_BACKOFF_MAX_MS) {
            g_backoff_ms = RETRY_BACKOFF_MAX_MS;
        }
    }
    g_retry_after_us = (uint64_t)esp_timer_get_time() + (uint64_t)g_backoff_ms * 1000ULL;

    ESP_LOGW(TAG, "进入重试退避窗口 %lu 毫秒：期间只本地缓存，远端未收到",
             (unsigned long)g_backoff_ms);
}

/**
 * 记录一次链路成功：立刻退出退避，恢复正常上报节奏（第 14 周）。
 */
static void note_link_up(void)
{
    if (g_backoff_ms != 0) {
        ESP_LOGI(TAG, "链路恢复，退出重试退避窗口");
        g_backoff_ms = 0;
    }
}

/**
 * 实时上传一条观测；失败即转入本地缓存，不丢（第 14 周）。
 *
 * @return true 表示远端已收到，false 表示已转入本地缓存
 */
static bool send_live_observation(const qma7981_data_t *data, uint64_t observed_us)
{
    imu_sample_meta_t meta = {
        .observed_uptime_ms = observed_us / 1000,
        .send_uptime_ms = (uint64_t)(esp_timer_get_time() / 1000),
        .boot_id = sampling_state_boot_id(),
    };

    if (http_uploader_send_imu_ex(data, observed_us, &meta) == ESP_OK) {
        note_link_up();
        return true;
    }

    ESP_LOGW(TAG, "实时上传失败，转入本地缓存等待补传");
    buffer_observation(data, observed_us);
    note_link_down();
    return false;
}

/**
 * 恢复后限速补发积压（第 14 周）。
 *
 * 每条都用原始观测时间发送，服务端据此算出滞留时长；
 * 只有拿到 2xx 才出队，失败则放回队首并停止本轮，留到下次重试。
 */
static void replay_pending_observations(void)
{
    for (int i = 0; i < REPLAY_MAX_PER_TICK; i++) {
        offline_record_t rec;
        if (!offline_buffer_pop(&rec)) {
            return;     /* 已清空 */
        }

        qma7981_data_t data = { .x = rec.ax, .y = rec.ay, .z = rec.az };
        imu_sample_meta_t meta = {
            .observed_uptime_ms = rec.observed_uptime_ms,
            .send_uptime_ms = (uint64_t)(esp_timer_get_time() / 1000),
            .boot_id = sampling_state_boot_id(),
        };
        uint64_t observed_us = rec.observed_uptime_ms * 1000ULL;

        if (http_uploader_send_imu_replay(&data, observed_us, &meta) != ESP_OK) {
            if (!offline_buffer_unshift(&rec)) {
                ESP_LOGW(TAG, "补传失败且缓存已满，本条丢弃；累计丢弃 %lu 条",
                         (unsigned long)offline_buffer_dropped());
            }
            ESP_LOGW(TAG, "补传中断，仍有 %lu 条待发送（远端未收到）",
                     (unsigned long)offline_buffer_pending());
            note_link_down();    /* 补传失败同样说明链路不可用，进入退避 */
            return;
        }

        ESP_LOGI(TAG, "待发送剩余 %lu 条", (unsigned long)offline_buffer_pending());
    }
}

void app_main(void)
{
    ESP_LOGI(TAG, "===== ESP32-S3-EYE IMU 数据采集 + HTTP 上传 =====");

    /* 0. 生成本次开机的 boot_id，并初始化采样状态（第 10 周）+ 离线缓存（第 14 周） */
    sampling_state_init();
    offline_buffer_init();

    /* 1. 初始化 QMA7981 */
    esp_err_t ret = qma7981_init(QMA7981_RANGE_2G);
    if (ret != ESP_OK) {
        ESP_LOGE(TAG, "QMA7981 初始化失败，程序停止");
        ESP_LOGE(TAG, "排错步骤：");
        ESP_LOGE(TAG, "  1. 确认 I2C 接线：SDA=GPIO4, SCL=GPIO5");
        ESP_LOGE(TAG, "  2. 确认 I2C 上拉电阻已连接");
        ESP_LOGE(TAG, "  3. 用万用表测量 SDA/SCL 空闲时是否为高电平");
        ESP_LOGE(TAG, "  4. 尝试降低 I2C 频率（修改 qma7981.h 中 QMA7981_I2C_FREQ_HZ）");
        return;
    }

    /* 2. 连接 WiFi */
    ESP_LOGI(TAG, "正在连接 WiFi...");
    ret = wifi_manager_init();
    if (ret != ESP_OK) {
        ESP_LOGE(TAG, "WiFi 连接失败，仅本地串口输出");
        ESP_LOGE(TAG, "请修改 wifi_manager.h 中的 WIFI_SSID 和 WIFI_PASS");
        /* WiFi 失败不退出，继续本地采集 */
    }

    /* 3. 启动远程采集命令处理器 */
    ESP_LOGI(TAG, "启动命令处理器...");
    command_handler_init();

    /* 4. 启动按键处理器（第 3 周任务） */
    ESP_LOGI(TAG, "启动按键处理器...");
    button_handler_init();

    /* 5. 初始化主动询问模块（第 9 周任务：询问经命令通道下发，无独立任务） */
    ESP_LOGI(TAG, "初始化主动询问模块...");
    inquiry_handler_init();

    /* 6. 主循环：采集 + 上传 */
    qma7981_data_t accel;
    uint32_t sample_count = 0;
    uint32_t upload_count = 0;

    ESP_LOGI(TAG, "开始数据采集...");

    while (1) {
        /* 图像采集期间 I2C 总线被摄像头占用，暂停 IMU 采样（第 7 周） */
        if (image_capture_is_busy()) {
            sampling_state_note_imu_busy();
            vTaskDelay(pdMS_TO_TICKS(SAMPLE_INTERVAL_MS));
            continue;
        }

        ret = qma7981_read_accel(&accel);
        if (ret == ESP_OK) {
            /* 读取完成即观测时刻；微秒原样保留在 timestamp，毫秒用于年龄计算 */
            uint64_t timestamp_us = esp_timer_get_time();
            sampling_state_note_imu_ok();

            /* 串口输出 */
            printf("[%06lu] ax=%.4f, ay=%.4f, az=%.4f m/s²\n",
                   sample_count, accel.x, accel.y, accel.z);

            /* 第 14 周：每 UPLOAD_BATCH_SIZE 个样本形成一次上传机会。
             *   在线 → 先发实时观测，再限速补发积压（旧数据按原观测时间走）
             *   离线 → 存入本地缓存，并在串口明确告知"远端未收到"
             * 两种情况下观测值都不会被静默丢弃：丢不起就计数说出来。 */
            upload_count++;
            if (upload_count >= UPLOAD_BATCH_SIZE) {
                upload_count = 0;
                if (wifi_manager_is_connected() && retry_window_elapsed()) {
                    /* 实时观测成功后才顺手补发积压，避免一个批次里连吃两次超时 */
                    if (send_live_observation(&accel, timestamp_us)) {
                        replay_pending_observations();
                    }
                } else {
                    buffer_observation(&accel, timestamp_us);
                }
            }

            sample_count++;
        } else {
            sampling_state_note_imu_fail(ret);
            ESP_LOGW(TAG, "读取失败，跳过本次采样");
        }

        vTaskDelay(pdMS_TO_TICKS(SAMPLE_INTERVAL_MS));
    }
}
