/**
 * 离线观测缓存实现（第 14 周）
 *
 * 单写单读为主，但心跳读取来自命令处理任务，因此统一用临界区保护
 * 一个小结构（24B 记录 + 三个计数），拷贝耗时可忽略。
 *
 * 指针约定：
 *   s_head 指向下一个写入位置，s_tail 指向最旧（下一个读出）位置，
 *   s_count 记录有效条数；满即 s_count == OFFLINE_BUF_CAPACITY。
 */

#include "offline_buffer.h"
#include "freertos/FreeRTOS.h"
#include <string.h>

static portMUX_TYPE s_lock = portMUX_INITIALIZER_UNLOCKED;

static offline_record_t s_buf[OFFLINE_BUF_CAPACITY];
static uint32_t s_head;        /* 下一个写入位置 */
static uint32_t s_tail;        /* 最旧（下一个读出）位置 */
static uint32_t s_count;       /* 当前待发送条数 */
static uint32_t s_dropped;     /* 本次开机累计丢弃条数 */

void offline_buffer_init(void)
{
    taskENTER_CRITICAL(&s_lock);
    memset(s_buf, 0, sizeof(s_buf));
    s_head = 0;
    s_tail = 0;
    s_count = 0;
    s_dropped = 0;
    taskEXIT_CRITICAL(&s_lock);
}

offline_push_result_t offline_buffer_push(const offline_record_t *rec)
{
    offline_push_result_t result;

    if (rec == NULL) {
        return OFFLINE_PUSH_QUEUED;
    }

    taskENTER_CRITICAL(&s_lock);
    if (s_count >= OFFLINE_BUF_CAPACITY) {
        /* 队满：覆盖最旧一条。丢弃必须留痕，不能静默吞掉。 */
        s_buf[s_tail] = *rec;
        s_tail = (s_tail + 1) % OFFLINE_BUF_CAPACITY;
        if (s_dropped < UINT32_MAX) {
            s_dropped++;
        }
        result = OFFLINE_PUSH_DROPPED_OLDEST;
    } else {
        s_buf[s_head] = *rec;
        s_head = (s_head + 1) % OFFLINE_BUF_CAPACITY;
        s_count++;
        result = OFFLINE_PUSH_QUEUED;
    }
    taskEXIT_CRITICAL(&s_lock);

    return result;
}

bool offline_buffer_pop(offline_record_t *rec)
{
    bool ok = false;

    taskENTER_CRITICAL(&s_lock);
    if (rec != NULL && s_count > 0) {
        *rec = s_buf[s_tail];
        s_tail = (s_tail + 1) % OFFLINE_BUF_CAPACITY;
        s_count--;
        ok = true;
    }
    taskEXIT_CRITICAL(&s_lock);

    return ok;
}

bool offline_buffer_unshift(const offline_record_t *rec)
{
    bool ok = false;

    if (rec == NULL) {
        return false;
    }

    taskENTER_CRITICAL(&s_lock);
    if (s_count < OFFLINE_BUF_CAPACITY) {
        /* 回退 tail 一格，把这条放回队首，保持观测顺序不变。 */
        s_tail = (s_tail + OFFLINE_BUF_CAPACITY - 1) % OFFLINE_BUF_CAPACITY;
        s_buf[s_tail] = *rec;
        s_count++;
        ok = true;
    } else {
        /* 理论上进不到这里（pop 之后必有空位）；真发生就是丢了，同样计数。 */
        if (s_dropped < UINT32_MAX) {
            s_dropped++;
        }
    }
    taskEXIT_CRITICAL(&s_lock);

    return ok;
}

uint32_t offline_buffer_pending(void)
{
    uint32_t count;
    taskENTER_CRITICAL(&s_lock);
    count = s_count;
    taskEXIT_CRITICAL(&s_lock);
    return count;
}

uint32_t offline_buffer_dropped(void)
{
    uint32_t dropped;
    taskENTER_CRITICAL(&s_lock);
    dropped = s_dropped;
    taskEXIT_CRITICAL(&s_lock);
    return dropped;
}

uint32_t offline_buffer_capacity(void)
{
    return OFFLINE_BUF_CAPACITY;
}

uint64_t offline_buffer_oldest_observed_ms(void)
{
    uint64_t observed_ms = 0;

    taskENTER_CRITICAL(&s_lock);
    if (s_count > 0) {
        observed_ms = s_buf[s_tail].observed_uptime_ms;
    }
    taskEXIT_CRITICAL(&s_lock);

    return observed_ms;
}

bool offline_buffer_is_full(void)
{
    return offline_buffer_pending() >= OFFLINE_BUF_CAPACITY;
}
