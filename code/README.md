# code —— 关键代码

按「可复用程度」排序。所有代码都已脱敏（无设备序列号、无个人数据）。

---

## 建议阅读顺序

| 文件 | 内容 | 可复用度 |
| --- | --- | --- |
| [`配置片段-必看.md`](配置片段-必看.md) | **先看这个。** AndroidManifest 与 accessibility_config 里那几个必填属性，漏了会浪费半天，而且症状像「被系统拦截」 | ★★★★★ |
| [`ControlService.kt`](ControlService.kt) | HTTP 控制端口 + 状态快照。手机端与 PC 端之间唯一的通道 | ★★★★★ |
| [`CrawlerSkeleton.kt`](CrawlerSkeleton.kt) | 状态机骨架：统一 token、手势点击、静止检测、滚动有效性验证、计数清零位置 | ★★★★★ |
| [`Nodes.kt`](Nodes.kt) | 节点操作层 + 零宽字符清洗 | ★★★★☆ |
| [`PageRules.kt`](PageRules.kt) | 页面识别：用特征节点而不是 packageName | ★★★☆☆ |
| [`keepalive.py`](keepalive.py) | PC 侧守护：adb server 会自己挂，转发断了自动重建 | ★★★★☆ |

---

## 几条「抄的时候别抄漏」的点

### 1. `ControlService.kt`

- 幂等判据**只用 `running` 一个变量**。曾经用 `server == null && ...`，
  线程正常退出时没清 `server`，导致**端口再也起不来**。
- 线程退出时 `server = null` 和 `running.set(false)` 必须**一起**复位。
- `reuseAddress = true`，避免 TIME_WAIT 期间 bind 失败。
- JSON 拼接里 `quote()` **自带外层引号** —— 只转义不加引号会拼出 `"side":,` 这种坏 JSON。

### 2. `CrawlerSkeleton.kt`

- **所有阶段跳转共用一个 token**，每次排新任务前 `removeCallbacksAndMessages`。
- **旁路动作（拉起 App）用独立 token**，否则会被紧随其后的跳转取消掉。
- `tapAt` 返回值 `true` **不代表手势生效**，必须用页面变化验证。
- `noteProgress()` **必须在任何提前 `return` 之前调用**（这是最贵的那个 bug）。
- `scrollForward()` 的滑动距离**刻意只走一小段** —— 滑太多会"甩过头"，
  被略过的卡片永远不会再被看到，等于静默丢数据。

### 3. `Nodes.kt`

- `texts()` 保持树的顺序 —— 很多解析依赖「标签和值相邻」这个性质。
- `largestBoundsOf()` 取面积最大的匹配节点。取「第一个」会匹配到状态行，
  算出的点击坐标就错了。
- `TextClean.normalize()` 必须用在**每一处**从节点读到的文本上，
  否则零宽字符会让字符串比较和正则静默失配。

### 4. `配置片段-必看.md`

两处必填属性：

```xml
<!-- AndroidManifest.xml -->
android:permission="android.permission.BIND_ACCESSIBILITY_SERVICE"
android:exported="true"

<!-- accessibility_config.xml -->
android:canPerformGestures="true"   <!-- 漏了 dispatchGesture 会静默失效 -->
```

---

## 依赖

Kotlin 部分需要 Android SDK（`AccessibilityService`）。
`keepalive.py` 只需要标准库 + `adb` 在 PATH 里。

---

## 抄之前先读

`../docs/03-踩坑与铁律.md`。
里面按**浪费的时间**排序列了 10 个坑，每条都附了「症状 / 真因 / 怎么避」。
先读一遍比调试一天便宜得多。
