# 架构：adb 与无障碍服务怎么打配合

这是整套方案的地基。核心就一句话：

> **手机端的无障碍服务负责"看"和"动"，PC 端负责"判断"和"观测"，
> 两者之间用 `adb forward` 暴露的一个 HTTP 端口通信。**

---

## 一、为什么必须是这两者配合

### 单用无障碍的困境

无障碍服务能力很强（能读节点树、能发手势），但在手机上跑有三个致命问题：

1. **看不见**：日志在手机里，排查只能靠"看屏幕猜"，或者反复重装。
2. **改不动**：逻辑写在 APK 里，改一个字符就要重新编译 + 安装 + 重启服务。
3. **停不下**：跑飞了只能上手去点，长时间无人值守没保障。

### 单用 adb 的困境

`adb shell` 能做很多事（`input tap/swipe`、`screencap`），但：

1. **读不到内容**：`uiautomator dump` 对 **Flutter / WebView / 自绘界面几乎无效**，
   拿到的是一棵空树或者只有几个壳节点。
   > 这是最容易误判的一点：读不到内容时，第一反应往往是「页面不对 / 页面变了」，
   > 于是去改页面判断逻辑——方向从一开始就错了。
   > 实测对比：同一个订单详情页，`uiautomator dump` 拿不到商品名，
   > 而无障碍节点树里连页面外的内容都读得到。
2. **不知道该点哪**：`input tap` 只知道坐标，不知道坐标上是什么。
   要"点订单卡片"就必须先知道卡片在哪，而这就得读节点树。
3. **脆**：一切依赖 adb 连接，连接一断整个流程停摆。

### 所以：各干各擅长的

| 职责 | 放在哪 | 为什么 |
| --- | --- | --- |
| 遍历节点树、找元素 | 手机（无障碍） | 只有它能读到 Flutter/WebView 内容 |
| 发手势点击/滑动 | 手机（无障碍） | 原生触摸注入，不需要 adb |
| 判断"现在该做什么" | 手机（状态机） | 需要实时读页面，跨进程通信太慢 |
| 看进度、看日志 | PC | 手机上根本没法舒服地看 |
| 启停、拉结果 | PC | 无人值守的关键 |
| 离线调解析规则 | PC | 避免"改代码→装机→跑一遍"的慢循环 |

---

## 二、通道设计

### 数据流

```
PC                                    手机
│                                      │
│  ① 启动/停止                          │
├─── adb forward tcp:8777 ──→ HTTP ───→│  无障碍服务收到指令
│                                      │
│                                      │  ② 自己跑状态机：
│                                      │     读节点 → 决策 → 发手势
│                                      │
│  ③ 读状态 / 读节点树 / 读日志          │
├─── adb forward tcp:8777 ──→ HTTP ───→│  返回当前快照
│                                      │
```

**关键点：判断逻辑（状态机）必须在手机端。**
每一步都要读节点树才能决定下一步，如果做成"PC 读一次 → PC 决策 → 手机执行一次"，
每次往返都要走 adb + HTTP，延迟从毫秒级涨到几百毫秒，而且连接一断就全停。

PC 端只做**低频的观测和控制**（几秒一次），不做实时决策。

### 端口设计

一个极简 HTTP 服务，就几个端点：

| 端点 | 用途 |
| --- | --- |
| `GET /status` | 当前状态快照（JSON）：阶段、已处理数、是否在跑、最近日志 |
| `GET /screen` | **当前页面的无障碍节点树**（排查问题的唯一可靠手段） |
| `GET /tail?n=40` | 最近日志（纯文本，方便 `tail` 式查看） |
| `GET /start` | 启动爬取 |
| `GET /stop` | 停止爬取 |

只用最朴素的 `ServerSocket`，不引任何框架——几百行足够，而且少一层依赖少一层坑。
实现见 [`code/ControlService.kt`](../code/ControlService.kt)。

### PC 端接线

```bash
adb forward tcp:8777 tcp:8777
curl http://127.0.0.1:8777/status
```

`adb forward` 把 PC 的 8777 映射到设备的 8777。
**服务只监听设备回环（`127.0.0.1`），数据走 USB/adb 通道，不经过网络，也不对外网开放。**
这是这套方案在隐私上让人放心的关键。

---

## 三、保活：让它能跑得住

### 不要用前台服务（在国产 ROM 上）

第一直觉是"长时间运行 → 用前台服务"。但在 MIUI 这类 ROM 上：

- 后台启动前台服务会被拒绝；
- 抛出的 `ForegroundServiceDidNotStartInTimeException` 是**系统异步抛的，代码里 `catch` 不住**；
- 结果：5 秒后整个进程被杀。

**正确做法：用普通 `startService`，把服务挂在无障碍服务旁边。**
无障碍服务本身由系统绑定、常驻，同进程的普通服务不会轻易被回收，
不需要前台状态也能长期存活。

```kotlin
// 无障碍服务一连上就把辅助服务拉起来，用户无需手动点
override fun onServiceConnected() {
    super.onServiceConnected()
    instance = this
    launchSupportServices()
}

private fun launchSupportServices() {
    // 用普通 startService。onStartCommand 写成幂等的，随便重复调用
    ensureService(ControlService::class.java)
    ensureService(OverlayService::class.java)
}
```

### 观测通道要能自愈

**这一条是踩过大坑才明白的**：控制端口是唯一的远程观测通道，
它一旦静默失效，你就瞎了——看不到日志、看不到节点树、也无法启停。
更糟的是，**它挂掉的样子和应用崩溃一模一样**，极容易误判。

所以给它两层保护：

**第一层：幂等判据要干净。**
只在 `running` 一个变量上做判断，线程退出时把相关状态**一起**复位。

```kotlin
@Synchronized
private fun ensureListening() {
    if (!running.compareAndSet(false, true)) return
    Thread {
        runCatching {
            server = ServerSocket().apply {
                reuseAddress = true                     // 避免 TIME_WAIT 冲突
                bind(InetSocketAddress(PORT))
            }
            while (!stopRequested) {
                val c = server?.accept() ?: break
                runCatching { c.use { handle(it) } }
            }
        }
        // 线程退出：两个字段一起复位，保证下次还能起来
        runCatching { server?.close() }
        server = null
        running.set(false)
    }.apply { isDaemon = true }.start()
}
```

> 反面教材：判据写成 `if (server == null && running.compareAndSet(...))`。
> 线程正常退出时只复位了 `running`、没清 `server`，
> 下次进来看到 `server != null` 直接跳过 —— **端口从此再也起不来**。

**第二层：定期兜底重启。**
在无障碍服务里挂一个看护任务，周期性重新 `startService`（`onStartCommand` 幂等）：

```kotlin
private val portWatchdog = object : Runnable {
    override fun run() {
        runCatching { startService(Intent(this@CrawlerService, ControlService::class.java)) }
        handler.postDelayed(this, 15_000L)
    }
}
```

### PC 侧守护

**PC 上的 adb server 会自己退出**（不是被杀的）。
daemon 一死，`adb forward` 全部失效，报：

```
WinError 10061 目标计算机积极拒绝，无法连接
```

**这和「手机掉线 / 应用崩溃」在表面上完全一样。**

所以长时间跑的时候，PC 侧挂一个守护脚本：发现连不上就重建转发，同时把进度打到日志。
见 [`code/keepalive.py`](../code/keepalive.py)。

```python
def heal():
    if status():                      # 先探一次
        return True
    if SERIAL not in sh("devices"):   # 设备在不在？
        sh("wait-for-device")
    sh("-s", SERIAL, "forward", f"tcp:{PORT}", f"tcp:{PORT}")   # 转发在不在？
    return status() is not None
```

**遇到「连不上」的正确顺序（分层确认，成本极低）：**

```
设备在不在？    adb devices
转发在不在？    adb forward --list
端口在不在？    adb shell cat /proc/net/tcp | grep 2249   （8777 = 0x2249）
应用活不活？    adb shell pidof <包名>
```

这四步能在一分钟内把「手机掉线」「转发丢了」「服务没监听」「应用死了」区分开，
不要一上来就重插 USB 或杀 adb server。

> **绝对不要 `adb kill-server`。** 它会打断 USB 枚举，让手机真的掉线，
> 然后你会基于自己造成的现象去排查「手机为什么掉线」。这个操作在这套流程里应该被禁掉。

---

## 四、手机端还要一个悬浮窗（可选但强烈建议）

跑无人值守时，你不在旁边，但**用户（或你自己路过时）需要一眼看到它在干什么**。

要点：

- **纯显示，完全触摸穿透**（`FLAG_NOT_FOCUSABLE or FLAG_NOT_TOUCHABLE`）。
  这条是硬要求：悬浮窗通常压在 App 的底部操作栏上，
  只要它自己接收触摸，爬虫就点不到 App 的按钮了。
  而带 `FLAG_NOT_TOUCHABLE` 的窗口**触摸会穿透到下层**——
  视觉上遮住不影响点击操作。
- **不要放"开始/停止"按钮**：只要按钮存在，那块区域就必须可触摸，就会挡住下面的 App。
  控制一律走 PC 端的 HTTP 接口。
- 显示内容：运行状态 + 已处理数 + 最近一两行日志。

> 常见误区：以为 `FLAG_NOT_FOCUSABLE` 能穿透触摸——它只管键盘焦点，不管触摸。

---

## 五、这套架构的边界与代价

**适合：**

- Flutter / WebView / 自绘界面（`uiautomator` 失效的场景）
- 需要真实点击、真实登录态
- 流程长、要无人值守
- 无 root 环境

**不适合：**

- 有现成 API 的：直接调 API，别做这个
- 纯原生 Android 界面：`uiautomator` + adb 就够了，不必写无障碍服务
- 需要极高稳定性的生产任务：这套方案里「手势偶发丢失」「页面加载慢」都需要额外容错，
  本质是**用工程手段对抗不确定性**，不是精密方案

**要接受的事实：**

1. 手势会偶发丢失，所有动作都必须**验证 + 重试**；
2. 页面加载时间不确定，所有等待都必须**轮询式**，不能写死固定 sleep；
3. 观测通道会挂，必须有**自愈**；
4. 目标 App 改版会让所有解析失效，解析规则要**集中在少数几个文件里**，方便重调。
