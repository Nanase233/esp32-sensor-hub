# IoT 监控控制台 — 高保真页面设计方案

> 基于已完成的信息架构重组，本文档定义每个区域的视觉规格、组件样式、交互动效和响应式策略。
> 所有改动仅涉及 CSS 和少量 HTML 结构微调，不改动任何业务 JS 逻辑。

---

## 一、设计令牌（Design Tokens）

### 1.1 色彩系统

保持深色科技基调，扩展语义色层级：

| 令牌 | 当前值 | 新值 | 用途 |
|------|--------|------|------|
| `--bg-base` | `#0f172a` | `#0b1120` | 页面底色，更深以突出卡片 |
| `--bg-card` | `#1e293b` | `#1e293b` | 卡片背景（不变） |
| `--bg-inset` | `#0f172a` | `#0f172a` | 内嵌区域（axis-box, stat-box 等） |
| `--border-default` | `#334155` | `#1e293b` | 卡片边框，降低对比让卡片更"浮" |
| `--border-subtle` | — | `#1e293b` | 分割线、虚线边框 |
| `--text-primary` | `#e2e8f0` | `#f1f5f9` | 正文文字，略微提亮 |
| `--text-secondary` | `#94a3b8` | `#94a3b8` | 标签、描述（不变） |
| `--text-muted` | `#64748b` | `#475569` | 最弱层级文字，进一步弱化 |
| `--accent-blue` | `#3b82f6` | `#3b82f6` | 主色（不变） |
| `--accent-green` | `#6ee7b7` | `#34d399` | 成功/在线，更饱和 |
| `--accent-red` | `#fca5a5` | `#f87171` | 错误/断连，更醒目 |
| `--accent-amber` | `#fcd34d` | `#fbbf24` | 警告/待处理 |

### 1.2 间距系统

采用 4px 基准网格：

| 令牌 | 值 | 用途 |
|------|---|------|
| `--space-1` | 4px | 图标与文字间距 |
| `--space-2` | 8px | 紧凑元素间距 |
| `--space-3` | 12px | 卡片内小组件间距 |
| `--space-4` | 16px | 卡片内标准间距 |
| `--space-5` | 20px | 卡片内边距 |
| `--space-6` | 24px | 区域间距 |
| `--space-8` | 32px | 大区域间距 |

### 1.3 圆角

| 令牌 | 值 | 用途 |
|------|---|------|
| `--radius-sm` | 6px | 按钮、输入框 |
| `--radius-md` | 10px | 内嵌小卡片 |
| `--radius-lg` | 14px | 主卡片 |
| `--radius-xl` | 20px | 浮动面板 |

### 1.4 阴影层级

```
Level 0: 无阴影（内嵌元素 axis-box, stat-box）
Level 1: 0 1px 3px rgba(0,0,0,0.3)（卡片默认）
Level 2: 0 4px 12px rgba(0,0,0,0.4)（卡片 hover）
Level 3: 0 8px 32px rgba(0,0,0,0.5)（浮动面板）
Level 4: 0 12px 48px rgba(0,0,0,0.6)（对话框）
```

### 1.5 字体

```
标题/数字: font-weight: 700, letter-spacing: -0.01em
标签:      font-weight: 600, letter-spacing: 0.04em, text-transform: uppercase, font-size: 0.75em
正文:      font-weight: 400, line-height: 1.6
等宽数字:  font-variant-numeric: tabular-nums（所有实时数据）
```

---

## 二、页面结构总览

```
┌──────────────────────────────────────────────────────────────────────┐
│  顶栏 (sticky, 56px)                                                 │
│  [标题] [设备时间] [● 连接状态] [● 送达状态] [采集一次] [刷新]       │
├──────────────────────────────────────────────────────────────────────┤
│                                                                      │
│  ┌─── Hero Section (3 栏, min-height: ~380px) ───────────────────┐  │
│  │  ┌──────────┐  ┌──────────────┐  ┌──────────────┐             │  │
│  │  │ 3D 姿态   │  │ 六轴实时数据  │  │ 统计 + 控制   │             │  │
│  │  │ (蓝色顶条) │  │ (彩虹顶条)   │  │ (绿色顶条)    │             │  │
│  │  │           │  │              │  │              │             │  │
│  │  │  Three.js │  │ Acc X  Y  Z  │  │ 总记录  xxx  │             │  │
│  │  │  3D 模型   │  │ Gyro X Y  Z  │  │ 最新    xxx  │             │  │
│  │  │           │  │              │  │ 采样率  xxx  │             │  │
│  │  │ P  R  Y   │  │ 更新时间     │  │ ─────────── │             │  │
│  │  │           │  │ 补传提示     │  │ [自动刷新]   │             │  │
│  │  │           │  │              │  │ [清空图表]   │             │  │
│  │  └──────────┘  └──────────────┘  └──────────────┘             │  │
│  └────────────────────────────────────────────────────────────────┘  │
│                                                                      │
│  ┌─── 历史趋势 (可折叠) ─────────────────────────────────────────┐  │
│  │  [📈 历史趋势]                                          [▼]   │  │
│  │  ┌──────────────────────────────────────────────────────┐      │  │
│  │  │  Chart.js 六轴折线图 (320px)                         │      │  │
│  │  └──────────────────────────────────────────────────────┘      │  │
│  └────────────────────────────────────────────────────────────────┘  │
│                                                                      │
│  ┌─── Tab 面板 ──────────────────────────────────────────────────┐  │
│  │  [🛰️ 数据源] [🔧 诊断] [🧠 智能助手] [⚙️ 运维]              │  │
│  │  ──────────────────────────────────────────────────────────    │  │
│  │  (当前 Tab 内容)                                               │  │
│  └────────────────────────────────────────────────────────────────┘  │
│                                                                      │
│  ┌─── Footer ────────────────────────────────────────────────────┐  │
│  │  ESP32-S3-EYE IMU 数据采集系统 | QMA7981 加速度计             │  │
│  └────────────────────────────────────────────────────────────────┘  │
│                                                                      │
│  ┌─── 浮动 NL 助手 (fixed, 右下角) ──────────────────────────┐     │
│  │  [🤖] 56x56 圆形按钮                                       │     │
│  │  展开后: 420x520 面板                                       │     │
│  └────────────────────────────────────────────────────────────┘     │
└──────────────────────────────────────────────────────────────────────┘
```

---

## 三、各区域详细设计

### 3.1 顶栏 (Topbar)

**当前问题**: 顶栏元素排列松散，设备时间没有视觉权重。

**改造方案**:

```
┌──────────────────────────────────────────────────────────────────────────┐
│ ESP32-S3 IMU 实时监控    14:32:07   ● 已连通  ● 已送达  [采集一次] [刷新]│
└──────────────────────────────────────────────────────────────────────────┘
```

| 属性 | 规格 |
|------|------|
| 高度 | 56px (固定) |
| 背景 | `#1e293b` + `backdrop-filter: blur(12px)` + `background: rgba(30,41,59,0.85)` |
| 底部边框 | `1px solid rgba(51,65,85,0.5)` |
| 标题 | `font-size: 1.1em`, `font-weight: 700`, 左侧加一个蓝色小竖条装饰（`border-left: 3px solid #3b82f6; padding-left: 12px`） |
| 设备时间 | `font-size: 0.85em`, `color: #94a3b8`, `font-variant-numeric: tabular-nums`, 背景 `#0f172a` 圆角药丸 `padding: 4px 12px; border-radius: 20px` |
| 状态徽标 | 保持现有 pill 样式，但缩小到 `font-size: 0.78em; padding: 3px 10px` |
| 快捷按钮 | 顶栏内按钮使用紧凑样式 `padding: 6px 14px; font-size: 0.8em; border-radius: 8px` |
| 整体间距 | 右侧元素组 `gap: 10px` |

### 3.2 Hero Section（主监控区）

**设计目标**: 首屏即核心，一眼看到设备状态全貌。

#### 3.2.1 整体布局

```css
grid-template-columns: 1fr 1.3fr 0.7fr;
gap: 16px;
padding: 16px 16px 0;
```

三栏比例调整为 `1 : 1.3 : 0.7`，让六轴数据（中间栏）获得更多空间。

#### 3.2.2 卡片通用样式

```
背景: #1e293b
边框: 1px solid rgba(51,65,85,0.6)
圆角: 14px
内边距: 20px
顶部彩色条: 3px 高渐变（保持现有 ::before 伪元素）
卡片标题: font-size: 0.78em, color: #64748b, text-transform: uppercase,
          letter-spacing: 0.06em, font-weight: 700
          icon 用 16px 大小，与文字对齐
```

#### 3.2.3 左栏 — 3D 姿态

```
┌─────────────────────────────────┐
│ 🧊 3D 设备空间姿态  yaw 会漂移 │  ← 标题行
│ ┌─────────────────────────────┐ │
│ │                             │ │
│ │     Three.js 3D 模型        │ │  ← 容器高度 280px
│ │     (芯片模型旋转)           │ │     背景 #0b1120
│ │                             │ │     圆角 10px
│ └─────────────────────────────┘ │
│ ┌────────┐ ┌────────┐ ┌──────┐ │
│ │俯仰 P  │ │横滚 R  │ │航向Y │ │  ← 角度数字
│ │ -2.3°  │ │  1.1°  │ │ 0.0° │ │     每个 angle-box:
│ └────────┘ └────────┘ └──────┘ │     bg: #0f172a
│                                 │     border-radius: 8px
└─────────────────────────────────┘     padding: 10px 8px
```

角度数字样式增强：
- 数字 `font-size: 1.5em`（当前 1.4em），增加单位 `°` 后的度数符号用 `color: inherit; opacity: 0.6; font-size: 0.7em`
- 每个角度框底部加 2px 色条：pitch=红, roll=青, yaw=蓝

#### 3.2.4 中栏 — 六轴实时数据

```
┌───────────────────────────────────────────┐
│ 📊 六轴传感器 (Acc / Gyro)                │
│                                           │
│ ┌─── 加速度 (m/s²) ──────────────────┐   │
│ │ ┌────────┐ ┌────────┐ ┌────────┐   │   │
│ │ │ Acc X  │ │ Acc Y  │ │ Acc Z  │   │   │
│ │ │ 0.0123 │ │-0.2345│ │ 9.8102 │   │   │
│ │ └────────┘ └────────┘ └────────┘   │   │
│ └────────────────────────────────────┘   │
│ ┌─── 陀螺仪 (°/s) ───────────────────┐   │
│ │ ┌────────┐ ┌────────┐ ┌────────┐   │   │
│ │ │ Gyro X │ │ Gyro Y │ │ Gyro Z │   │   │
│ │ │ 0.0012 │ │-0.0034│ │ 0.0056 │   │   │
│ │ └────────┘ └────────┘ └────────┘   │   │
│ └────────────────────────────────────┘   │
│ 更新: 14:32:07                            │
│ [补传提示横幅 - 条件显示]                  │
└───────────────────────────────────────────┘
```

关键改进：
- 每个 axis-box 内数字 `font-size: 2em`（当前 1.8em），让数据更醒目
- axis-box 背景改为 `#0b1120`（比页面底色略深），与卡片形成层次
- axis-box 底部加 2px 对应色条（ax=红, ay=青, az=蓝, gx=黄, gy=紫, gz=粉）
- 两组标题行（加速度/陀螺仪）之间用 `border-bottom: 1px dashed #1e293b` 分隔
- `更新: 时间` 使用 `color: #475569; font-size: 0.78em`，弱化

#### 3.2.5 右栏 — 统计 + 控制

```
┌──────────────────────────┐
│ 📈 统计                   │
│ ┌──────────────────────┐ │
│ │ 总记录数        1,234│ │  ← 大号数字
│ └──────────────────────┘ │
│ ┌──────────────────────┐ │
│ │ 最新记录       14:32 │ │
│ └──────────────────────┘ │
│ ┌──────────────────────┐ │
│ │ 采样率         50 Hz │ │
│ └──────────────────────┘ │
│ ──────────────────────── │
│ [自动刷新]  [清空图表]    │
└──────────────────────────┘
```

关键改进：
- stat-box 改为横向布局，label 在左，value 在右（已实现）
- value 数字 `font-size: 1.4em`，label `font-size: 0.8em`
- 总记录数 value 使用 `color: #60a5fa` 蓝色突出
- 控制按钮区域用 `border-top: 1px solid #1e293b` 分隔，`padding-top: 16px`
- 按钮改为 `width: 100%`，每个按钮独占一行，间距 8px

### 3.3 历史趋势（可折叠图表）

```
┌──────────────────────────────────────────────────────────┐
│ 📈 历史趋势                                        [▼]  │  ← 点击折叠
│ ┌──────────────────────────────────────────────────────┐ │
│ │                                                      │ │
│ │   Chart.js 六轴折线图                                │ │
│ │   高度 320px                                         │ │
│ │                                                      │ │
│ └──────────────────────────────────────────────────────┘ │
└──────────────────────────────────────────────────────────┘
```

| 属性 | 规格 |
|------|------|
| 卡片背景 | `#1e293b` |
| 卡片圆角 | 14px |
| 折叠头部 | `padding: 14px 20px`, hover 时 `background: rgba(255,255,255,0.02)` |
| 折叠图标 | `▼` 改为 SVG 箭头，`transition: transform 0.25s ease` |
| 折叠动画 | `max-height` 过渡 0.3s ease-in-out |
| 图表容器 | 高度保持 320px，`padding: 0 20px 20px` |

### 3.4 Tab 面板系统

#### 3.4.1 Tab 导航栏

```
┌──────────────────────────────────────────────────────────┐
│ [🛰️ 数据源]  [🔧 诊断]  [🧠 智能助手]  [⚙️ 运维]      │
│ ─────────────────────────────────────────────────────── │
│                                                         │
│ (当前选中 Tab 的内容)                                    │
│                                                         │
└──────────────────────────────────────────────────────────┘
```

| 属性 | 规格 |
|------|------|
| Tab 容器 | 背景透明，底部 `1px solid #1e293b` |
| Tab 按钮 | `padding: 12px 24px`, `font-size: 0.85em`, `font-weight: 600` |
| 默认状态 | `color: #475569`, `border-bottom: 2px solid transparent` |
| Hover 状态 | `color: #94a3b8`, `background: rgba(255,255,255,0.02)` |
| 激活状态 | `color: #e2e8f0`, `border-bottom: 2px solid #3b82f6` |
| Tab 图标 | emoji 改为 16px，与文字 `gap: 6px` |
| 切换动画 | Tab panel 使用 `opacity` + `transform: translateY(4px)` 过渡 |

#### 3.4.2 Tab 内部卡片间距

```
每个 Tab 内的卡片:
  margin-bottom: 12px
  最后一张卡片: margin-bottom: 0
  卡片之间无额外间距（由 margin 控制）
```

#### 3.4.3 Tab「数据源」内部布局

三张卡片（来源状态、送达状态、异常统计）纵向排列，每张卡片内部使用各自的网格布局：
- `sources-grid`: `grid-template-columns: repeat(4, 1fr)` → 响应式 2列/1列
- `delivery-grid`: `grid-template-columns: repeat(4, 1fr)` → 响应式 2列/1列
- `anomaly-grid`: `grid-template-columns: repeat(4, 1fr)` → 响应式 2列/1列

#### 3.4.4 Tab「诊断」内部布局

两张卡片（可用性测试、联网能力）纵向排列。

#### 3.4.5 Tab「智能助手」内部布局

三张卡片（上下文解释、环境图像、提醒偏好）纵向排列。

#### 3.4.6 Tab「运维」内部布局

两张卡片（采集任务、求助请求）改为**左右两栏**：
```css
grid-template-columns: 1fr 1fr;
gap: 12px;
```
两张卡片并排，利用横向空间。

### 3.5 浮动 NL 助手

#### 3.5.1 收起状态

```
     ┌────┐
     │ 🤖 │  56x56 圆形
     └────┘
```

| 属性 | 规格 |
|------|------|
| 位置 | `fixed; bottom: 24px; right: 24px` |
| 背景 | `#3b82f6`，hover `#2563eb` |
| 阴影 | `0 4px 20px rgba(59,130,246,0.35)` |
| 动画 | hover 时 `transform: scale(1.08)`, `transition: all 0.2s` |
| 未读提示 | 如有新回复，右上角显示 8px 绿色圆点（`::after` 伪元素） |

#### 3.5.2 展开状态

```
┌────────────────────────────────┐
│ 🤖 自然语言助手          [✕]  │  ← header, border-bottom
├────────────────────────────────┤
│                                │
│  [助手消息气泡]                │  ← 左对齐, 绿色底
│                                │
│        [用户消息气泡]          │  ← 右对齐, 蓝色底
│                                │
│  (聊天区域, 可滚动)            │
│                                │
├────────────────────────────────┤
│ [查看上次] [重新采集] [最近..] │  ← 示例按钮, 可横向滚动
├────────────────────────────────┤
│ [输入请求...           ] [发送]│  ← 输入行
├────────────────────────────────┤
│ [🎙️] [⏹️] 点击麦克风开始...   │  ← 语音区
└────────────────────────────────┘
```

| 属性 | 规格 |
|------|------|
| 面板尺寸 | `width: 400px; max-height: 540px` |
| 位置 | `fixed; bottom: 90px; right: 24px` |
| 背景 | `#1e293b` |
| 圆角 | 16px |
| 阴影 | `0 8px 40px rgba(0,0,0,0.5)` |
| 打开动画 | `opacity 0→1 + translateY(8px→0)`, 0.2s ease |
| Header | `padding: 14px 16px`, 标题 `font-size: 0.85em` |
| 聊天区 | `padding: 12px`, `min-height: 140px`, `max-height: 280px` |
| 消息气泡 | 圆角 10px, 用户气泡 `margin-left: 48px`, 助手气泡 `margin-right: 48px` |
| 示例按钮 | `padding: 4px 12px`, `border-radius: 16px`, `font-size: 0.78em`, 单行横向滚动 `overflow-x: auto` |
| 输入行 | `padding: 10px 16px`, 输入框 `border-radius: 8px` |
| 语音区 | `padding: 8px 16px 12px`, 按钮缩小到 40x40 |

### 3.6 Footer

```
ESP32-S3-EYE IMU 数据采集系统 | QMA7981 加速度计
```

| 属性 | 规格 |
|------|------|
| 文字 | `color: #334155`, `font-size: 0.75em` |
| 间距 | `padding: 20px 16px`, `text-align: center` |
| 上边框 | `border-top: 1px solid #1e293b` |

---

## 四、组件级样式规范

### 4.1 按钮系统

| 类型 | 背景 | 边框 | 文字 | 圆角 | 内边距 |
|------|------|------|------|------|--------|
| Default | `#1e293b` | `1px solid #334155` | `#e2e8f0` | 8px | `8px 16px` |
| Primary | `#3b82f6` | `none` | `white` | 8px | `8px 16px` |
| Success | `#059669` | `none` | `white` | 8px | `8px 16px` |
| Danger | `#dc2626` | `none` | `white` | 8px | `8px 16px` |
| Ghost | `transparent` | `none` | `#94a3b8` | 6px | `6px 12px` |

Hover 效果：`filter: brightness(1.15)`, `transition: all 0.15s`
Active 效果：`transform: scale(0.97)`

### 4.2 状态徽标

| 状态 | 背景 | 文字 | 圆点颜色 |
|------|------|------|---------|
| 已连通 | `rgba(6,78,59,0.6)` | `#6ee7b7` | `#6ee7b7` + `animation: pulse 2s infinite` |
| 未连通 | `rgba(127,29,29,0.6)` | `#fca5a5` | `#fca5a5` |
| 已送达 | `rgba(6,78,59,0.6)` | `#6ee7b7` | `#6ee7b7` |
| 未送达 | `rgba(127,29,29,0.6)` | `#fca5a5` | `#fca5a5` |

连接成功时状态徽标增加呼吸动画：
```css
.status.connected .status-dot {
    animation: pulse-dot 2s ease-in-out infinite;
}
@keyframes pulse-dot {
    0%, 100% { box-shadow: 0 0 0 0 rgba(110,231,183,0.4); }
    50% { box-shadow: 0 0 0 4px rgba(110,231,183,0); }
}
```

### 4.3 数据卡片（source-card / delivery-card）

```
┌────────────────────────────┐
│ Device IMU     [● 正常]    │  ← source-name + source-badge
│ 12s          数据年龄       │  ← source-age (1.5em, bold) + label
│ 观测: 14:31:55             │  ← source-meta
│ 接收: 14:32:07             │
│ 来源: device               │
└────────────────────────────┘
```

- 卡片左侧加 3px 色条表示状态（已有 `border-left` 方案，保持）
- 数据年龄数字 `font-size: 1.5em; font-weight: 700; font-variant-numeric: tabular-nums`
- 状态徽标使用 pill 样式，与顶栏统一

### 4.4 列表项（任务/求助）

```
┌────────────────────────────────────────┐
│ 定时采集 (50Hz, 5s)     [已完成]      │
│ 2024-01-01 12:00:00                   │
└────────────────────────────────────────┘
```

- 背景 `#0f172a`, 边框 `1px solid #1e293b`
- 圆角 `8px`
- 状态 badge 使用 pill 样式，颜色与全局一致
- hover 时 `border-color: #334155`

### 4.5 输入框

| 属性 | 规格 |
|------|------|
| 背景 | `#0f172a` |
| 边框 | `1px solid #334155` |
| 圆角 | 8px |
| 文字 | `#e2e8f0`, `font-size: 0.85em` |
| Placeholder | `#475569` |
| Focus | `border-color: #3b82f6`, `box-shadow: 0 0 0 2px rgba(59,130,246,0.15)` |

### 4.6 表格

| 属性 | 规格 |
|------|------|
| 表头背景 | `#0f172a` |
| 表头文字 | `#64748b`, `font-weight: 600`, `font-size: 0.78em` |
| 单元格边框 | `border-bottom: 1px solid #1e293b` |
| 行 hover | `background: rgba(255,255,255,0.02)` |
| 单元格内边距 | `8px 10px` |

---

## 五、动效规范

### 5.1 页面加载

```css
/* 卡片依次淡入 */
.hero-card:nth-child(1) { animation: fadeInUp 0.4s ease 0.05s both; }
.hero-card:nth-child(2) { animation: fadeInUp 0.4s ease 0.1s both; }
.hero-card:nth-child(3) { animation: fadeInUp 0.4s ease 0.15s both; }

@keyframes fadeInUp {
    from { opacity: 0; transform: translateY(8px); }
    to { opacity: 1; transform: translateY(0); }
}
```

### 5.2 Tab 切换

```css
.tab-panel.active {
    animation: tabFadeIn 0.2s ease;
}
@keyframes tabFadeIn {
    from { opacity: 0; transform: translateY(4px); }
    to { opacity: 1; transform: translateY(0); }
}
```

### 5.3 浮动面板

```css
.nl-float-panel.open {
    animation: panelSlideUp 0.25s ease;
}
@keyframes panelSlideUp {
    from { opacity: 0; transform: translateY(12px) scale(0.95); }
    to { opacity: 1; transform: translateY(0) scale(1); }
}
```

### 5.4 数据更新闪烁

当六轴数据更新时，数字短暂闪烁高亮：
```css
@keyframes dataFlash {
    0% { color: #f1f5f9; }
    30% { color: #60a5fa; }
    100% { color: #f1f5f9; }
}
.value.updated {
    animation: dataFlash 0.6s ease;
}
```

### 5.5 图表折叠

保持现有 `max-height` 过渡，增加 `opacity` 配合：
```css
.chart-body {
    transition: max-height 0.3s ease-in-out, opacity 0.2s ease, padding 0.3s ease;
}
```

---

## 六、响应式策略

### 6.1 断点定义

| 断点 | 宽度 | 说明 |
|------|------|------|
| Desktop XL | > 1400px | 三栏 Hero，Tab 全显示 |
| Desktop | 1024-1400px | 三栏 Hero（比例调整），Tab 全显示 |
| Tablet | 768-1024px | Hero 2+1 布局，Tab 可横向滚动 |
| Mobile | < 768px | Hero 单列，Tab 横向滚动 |

### 6.2 各断点布局

**Desktop XL (>1400px)**:
```
Hero: 1fr 1.3fr 0.7fr (max-width: 1600px, centered)
Tab 内部网格: sources/delivery/anomaly 4列
运维 Tab: 2列
```

**Desktop (1024-1400px)**:
```
Hero: 1fr 1.3fr 0.7fr
Tab 内部网格: sources/delivery/anomaly 3列
运维 Tab: 2列
```

**Tablet (768-1024px)**:
```
Hero: 1fr 1fr (3D + 六轴并排，统计独占一行)
      .hero-stats { grid-column: 1 / -1; }
Tab 内部网格: sources/delivery/anomaly 2列
运维 Tab: 1列
NL 面板: width: 380px
```

**Mobile (<768px)**:
```
Hero: 1fr (全部单列)
顶栏: 设备时间隐藏，按钮缩小为图标
Tab: overflow-x: auto, 可横向滚动
NL 面板: width: calc(100vw - 32px), right: 16px
运维 Tab: 1列
```

### 6.3 移动端特殊处理

```css
@media (max-width: 768px) {
    .topbar-device-time { display: none; }
    .topbar-actions button { padding: 6px 10px; font-size: 0.75em; }
    .hero-section { grid-template-columns: 1fr; }
    .hero-attitude .attitude-3d-container { height: 200px; }
    .axis-box .value { font-size: 1.5em; }
    .nl-float-panel { width: calc(100vw - 32px); right: 16px; }
}
```

---

## 七、CSS 改造清单

### 7.1 需要修改的现有 CSS 规则

| 选择器 | 改动内容 |
|--------|---------|
| `body` | `background: #0b1120` |
| `.topbar` | 加 `backdrop-filter`, 改半透明背景 |
| `.topbar-title` | 加 `border-left` 装饰 |
| `.card` | `border-radius: 14px`, `border-color: rgba(51,65,85,0.6)`, 加 `box-shadow: Level 1` |
| `.card-title` | `font-size: 0.78em`, `color: #64748b` |
| `.axis-box` | `background: #0b1120`, 加底部色条 |
| `.axis-box .value` | `font-size: 2em` |
| `.angle-box .value` | `font-size: 1.5em` |
| `.stat-box` | 保持现有样式，微调 `border-radius: 8px` |
| `.footer` | `color: #334155`, 加 `border-top` |
| `button` | `border-radius: 8px`, hover 改 `filter: brightness(1.15)` |
| `.btn-primary` | 保持蓝色，hover 用 `filter` |
| `input` | 加 focus `box-shadow` |
| `.status.connected .status-dot` | 加 `pulse-dot` 动画 |
| `.sources-section` | 移除 `grid-column: 1 / -1`（已在 Tab 内） |
| `.context-section` | 移除 `grid-column: 1 / -1`（已在 Tab 内） |
| `.cap-section` | 移除 `grid-column: 1 / -1`（已在 Tab 内） |
| `.delivery-section` | 移除 `grid-column: 1 / -1`（已在 Tab 内） |
| `.nl-full` | 移除 `grid-column: 1 / -1`（不再需要） |
| `.dashboard` | 可移除（已不使用） |
| `.col-left` / `.col-right` | 可移除（已不使用） |

### 7.2 需要新增的 CSS 规则

| 规则 | 用途 |
|------|------|
| `:root { --bg-base: ... }` | CSS 变量定义（可选，也可直接写值） |
| `.hero-card:hover` | 卡片 hover 效果 `border-color: #334155` |
| `.axis-box::after` | 底部 2px 色条伪元素 |
| `.angle-box::after` | 底部 2px 色条伪元素 |
| `@keyframes fadeInUp` | 页面加载动画 |
| `@keyframes tabFadeIn` | Tab 切换动画 |
| `@keyframes panelSlideUp` | 浮动面板打开动画 |
| `@keyframes dataFlash` | 数据更新闪烁 |
| `@keyframes pulse-dot` | 状态点呼吸动画 |
| `.nl-float-panel` | 打开/关闭过渡 |
| `.tab-panel.active` | 切换动画 |
| `#tab-ops > .card:first-child` + 相邻选择器 | 运维 Tab 两栏布局 |
| 响应式媒体查询 | 1024px / 768px 断点 |

### 7.3 需要修改的 HTML（仅结构微调）

| 位置 | 改动 |
|------|------|
| 运维 Tab 内 | 两张卡片外包一个 `<div class="ops-grid">` 实现两栏 |
| 顶栏标题 | 可选：加 `<span class="topbar-accent"></span>` 装饰竖条 |
| 浮动面板 | 可选：在 `nl-float-btn` 上加 `::after` 未读指示器 |

---

## 八、不改动的内容

- 所有 JavaScript 逻辑（数据获取、WebSocket、Chart.js、Three.js、语音识别、NL 查询）
- 所有 DOM 元素 ID
- 所有 onclick 事件绑定
- Chart.js 图表配置（颜色、线型、数据点）
- Three.js 3D 场景配置
- 服务端 API 调用

---

## 九、执行顺序建议

1. **修改 CSS 变量和基础样式** — body 背景、卡片样式、按钮系统
2. **优化顶栏视觉** — backdrop-filter、装饰竖条、紧凑间距
3. **增强 Hero Section** — axis-box 色条、数字放大、stat-box 微调
4. **优化图表折叠区** — 折叠动画、hover 效果
5. **美化 Tab 系统** — 切换动画、内部卡片间距、运维两栏
6. **完善浮动 NL 助手** — 打开动画、气泡样式、未读指示器
7. **添加页面加载动画** — Hero 卡片依次淡入
8. **添加数据更新闪烁** — 六轴数字更新高亮
9. **响应式适配** — 1024px / 768px 断点
10. **最终检查** — 所有功能正常、所有 ID 完整
