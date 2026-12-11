/**
 * HTTP 数据上传器实现
 *
 * 所有上传共用一个内部函数，避免旧接口与新接口出现两套 JSON 逻辑。
 */

#include "http_uploader.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "cJSON.h"
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

static const char *TAG = "HTTP";

/**
 * 构造并发送一条 IMU 观测。
 *
 * @param request_id 可为 NULL；非 NULL 时作为采集任务关联字段
 * @param meta 可为 NULL；非 NULL 时附加第 10 周时间字段
 * @param replay 第 14 周：true 表示这是本地缓存的补传，服务端据此区分送达状态；
 *               上行字段名用 from_cache，因为服务端里 replay 已表示"演示回放数据"
 */
static esp_err_t send_imu_payload(const qma7981_data_t *data,
                                  uint64_t timestamp,
                                  const char *request_id,
                                  const imu_sample_meta_t *meta,
                                  bool replay)
{
    if (data == NULL) {
        return ESP_ERR_INVALID_ARG;
    }

    /* 构建 JSON 数据 */
    cJSON *root = cJSON_CreateObject();
    if (root == NULL) {
        ESP_LOGE(TAG, "创建 JSON 失败");
        return ESP_FAIL;
    }

    cJSON_AddNumberToObject(root, "timestamp", (double)timestamp);
    cJSON_AddNumberToObject(root, "ax", data->x);
    cJSON_AddNumberToObject(root, "ay", data->y);
    cJSON_AddNumberToObject(root, "az", data->z);

    if (request_id != NULL) {
        cJSON_AddStringToObject(root, "request_id", request_id);
    }

    /* 第 10 周：时间元数据；旧服务端会忽略未知字段。 */
    if (meta != NULL) {
        cJSON_AddNumberToObject(root, "observed_uptime_ms",
                                (double)meta->observed_uptime_ms);
        cJSON_AddNumberToObject(root, "send_uptime_ms",
                                (double)meta->send_uptime_ms);
        if (meta->boot_id != NULL) {
            cJSON_AddStringToObject(root, "boot_id", meta->boot_id);
        }
    }

    /* 第 14 周：补传标记。服务端据此把这条记为"远端稍后收到"，
     * 观测时间仍按 meta 里的原观测时刻解释。 */
    if (replay) {
        cJSON_AddBoolToObject(root, "from_cache", 1);
    }

    char *json_str = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);

    if (json_str == NULL) {
        ESP_LOGE(TAG, "序列化 JSON 失败");
        return ESP_FAIL;
    }

    /* 配置 HTTP 客户端 */
    esp_http_client_config_t config = {
        .url = SERVER_URL,
        .method = HTTP_METHOD_POST,
        .timeout_ms = HTTP_TIMEOUT_MS,
    };

    esp_http_client_handle_t client = esp_http_client_init(&config);
    if (client == NULL) {
        ESP_LOGE(TAG, "初始化 HTTP 客户端失败");
        free(json_str);
        return ESP_FAIL;
    }

    /* 设置请求头和内容（VPS Basic Auth） */
    esp_http_client_set_header(client, "Content-Type", "application/json");
    esp_http_client_set_header(client, "Authorization", VPS_AUTH_TOKEN);
    esp_http_client_set_post_field(client, json_str, strlen(json_str));

    /* 发送请求 */
    esp_err_t err = esp_http_client_perform(client);
    if (err == ESP_OK) {
        int status_code = esp_http_client_get_status_code(client);
        if (status_code == 200 || status_code == 201) {
            if (request_id != NULL) {
                ESP_LOGI(TAG, "采集上传成功 [%s]: %.2f, %.2f, %.2f",
                         request_id, data->x, data->y, data->z);
            } else if (replay) {
                /* 第 14 周：只有拿到 2xx 才可以说"远端已收到" */
                ESP_LOGI(TAG, "补传成功（远端已收到）: %.2f, %.2f, %.2f",
                         data->x, data->y, data->z);
            } else {
                ESP_LOGI(TAG, "上传成功: %.2f, %.2f, %.2f",
                         data->x, data->y, data->z);
            }
        } else {
            ESP_LOGW(TAG, "服务器返回: %d", status_code);
            err = ESP_FAIL;
        }
    } else {
        ESP_LOGE(TAG, "HTTP 请求失败: %s", esp_err_to_name(err));
    }

    esp_http_client_cleanup(client);
    free(json_str);

    return err;
}

esp_err_t http_uploader_send_imu(const qma7981_data_t *data, uint64_t timestamp)
{
    return send_imu_payload(data, timestamp, NULL, NULL, false);
}

esp_err_t http_uploader_send_imu_ex(const qma7981_data_t *data,
                                    uint64_t timestamp,
                                    const imu_sample_meta_t *meta)
{
    return send_imu_payload(data, timestamp, NULL, meta, false);
}

esp_err_t http_uploader_send_imu_with_request(const qma7981_data_t *data,
                                               uint64_t timestamp,
                                               const char *request_id)
{
    if (request_id == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    return send_imu_payload(data, timestamp, request_id, NULL, false);
}

esp_err_t http_uploader_send_imu_with_request_ex(const qma7981_data_t *data,
                                                   uint64_t timestamp,
                                                   const char *request_id,
                                                   const imu_sample_meta_t *meta)
{
    if (request_id == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    return send_imu_payload(data, timestamp, request_id, meta, false);
}

esp_err_t http_uploader_send_imu_replay(const qma7981_data_t *data,
                                        uint64_t timestamp,
                                        const imu_sample_meta_t *meta)
{
    /* 补传不带 request_id：它对应的是周期观测，不是某一次远程采集命令。 */
    return send_imu_payload(data, timestamp, NULL, meta, true);
}
