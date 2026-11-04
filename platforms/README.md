# 可构建的平台实现

这三个工程由 life-record 的实际采集代码迁入（2026-10-13）。它们是不同 App 的独立适配，
并非同一个通用解析器。根目录 `code/` 仍是讲解用骨架，运行从本目录开始。

## 构建与安装

先准备 Android SDK 35、JDK 和 Python 3.10+，把 platform-tools 加入 PATH。
Android Studio 可分别打开各工程；SDK 路径用自己的 `local.properties` 或 `ANDROID_HOME`。
仓库包含 Gradle wrapper JAR，首次构建需要下载 Gradle、Android 插件及依赖。

- 闲鱼：`xianyu/app/`，Gradle 8.13 / AGP 8.13.1 / Kotlin 2.1.0，使用 JDK 17（本机 JDK 25 与该 Kotlin 工具链不兼容），Android 8+。
- 拼多多：`pinduoduo/app/`，与闲鱼同工具链，Android 8+。
- 美团：`meituan/accessibility-app/`，Gradle 9.5.0 / AGP 9.3.0，建议使用 Android Studio 内置 JDK，Android 10+。

在各工程目录运行（Windows）：

```powershell
.\gradlew.bat assembleDebug
adb devices
adb -s <目标设备序列号> install -r app/build/outputs/apk/debug/app-debug.apk
```

macOS/Linux 使用 `sh gradlew assembleDebug`。安装后手动开启无障碍与悬浮窗权限；
闲鱼还需要主界面提供的文件访问权限。小米/红米可能需要允许 USB 安装、自启动并关闭省电限制。
本次迁移只构建验证，不自动安装、不启动采集、不修改设备权限。

## 闲鱼

包名 `com.ted.xianyucrawler`。开启权限后可从 App 或电脑启动；状态机会导航到「我的」，
依次处理卖出和买入订单，展开订单信息块。详情里已有交易号和付款时间时直接保存，
缺失时才尝试支付宝页面。未付款/关闭的订单允许字段为空，`missing_reason` 记录原因。
交易快照凭证不自动下载。

```powershell
python platforms/xianyu/monitor.py screen
python platforms/xianyu/monitor.py start
python platforms/xianyu/monitor.py status --watch
python platforms/xianyu/monitor.py stop
python platforms/xianyu/monitor.py pull
```

默认电脑端口 8777；输出 `/sdcard/Documents/xianyu_crawler/`，pull 到 `xianyu/output/`。
`keepalive.py` 等价于持续状态监控，每轮重建该设备的转发，不重置 adb server 或其他无障碍服务。
跨轮状态只在当前进程内保留，新进程或重新采集的多个文件需按订单号离线核对去重。

## 拼多多

包名 `com.ted.pinduoduocrawler`。先手动打开「我的订单 → 全部」，再启动采集。
按状态节点定位卡片，打开详情、展开更多订单和优惠信息，多屏累积字段后返回列表。
支持 `PO-` 前缀的历史订单编号；读不到编号时记录失败，不捏造订单。

```powershell
python platforms/pinduoduo/monitor.py start
python platforms/pinduoduo/monitor.py status --watch
python platforms/pinduoduo/monitor.py log
python platforms/pinduoduo/monitor.py pull
```

默认电脑端口 18777，避免与另一台手机的闲鱼控制冲突。设备端同为 8777。
输出 `/sdcard/Android/data/com.ted.pinduoduocrawler/files/Documents/pinduoduo_crawler/`。
卸载会清掉应用专属目录，先 pull。`raw_detail` 过滤姓名/联系方式，独立地址字段仍是个人数据。

定向补采：自备 `repair_targets.jsonl`（每行 `{"title":"示例商品","attempts":1}`）和
`known_order_nos.txt`（每行一个已存订单号），用 `adb -s <序列号> push` 放到上述目录，执行
`python platforms/pinduoduo/monitor.py repair`。标题用于筛选候选，订单号用于判断是否已存在；
标题相同不代表同一订单。当前 `/start` 返回受理成功不代表完成，补采清单错误须看 `/status` 的 `last_error`。

本节的拼多多工程只管**订单**。关键词搜索、结果页初筛与商品详情采集在同一台设备上是另一套东西，
放在仓库根的 [`拼多多自动化/`](../拼多多自动化/README.md)（包名 `com.ted.pddauto`，设备端 8778、电脑端 18778）。
两边都会操作同一个 App，启动任一方前先看对方 `/status`；`拼多多自动化/业务逻辑/console.py start`
默认会因为订单采集器在跑而拒绝启动，除非显式 `--force`。

## 美团

包名 `com.ted.mta11y`。先打开美团「我的 → 全部订单」，再点悬浮窗开始。
主界面可设 `max=5` 试跑，设置 `until` 日期，暂停、停止、抓屏、查看数据和导出。
该 App 没有闲鱼/拼多多的 HTTP 控制端口，使用手机悬浮面板操作。

手机端只采外卖详情；团购/到店应使用电脑端 `code/scrape.py --tg`。
`via:"a11y"`、机型、费用组合与质量标记保留；断点在应用自己的 `work/`，
导出到 `/sdcard/Download/meituan-a11y/` 后可拉取到 `platforms/meituan/data/a11y-raw/`。

```powershell
adb -s <手机序列号> pull /sdcard/Download/meituan-a11y platforms/meituan/data/a11y-raw/download
python platforms/meituan/accessibility-app/import_a11y.py --dry-run
python platforms/meituan/accessibility-app/import_a11y.py
```

导入器只操作本仓库 `platforms/meituan/data/`。默认生成独立 `*-a11y.jsonl`；
`--merge-into` 才追加新单到主文件。要求 `via=a11y`，订单号及店名/金额/日期匹配用于防重；
无订单号的近似匹配有误合并风险，重要结果须对照原始证据。

电脑端完整旧路线也保留在 `meituan/code/`（标准库 adb/UIA、网页控制台、H5 与 OCR 实验）：

```powershell
python platforms/meituan/code/scrape.py --serial <手机序列号> --max 5
python platforms/meituan/code/console.py
python platforms/meituan/code/mt_html_state.py --files <自己保存的订单页.html>
```

控制台默认 `127.0.0.1:8765`。Android 路线不依赖 crawlbase；H5 实验依赖另行准备的
crawlbase，通过 `CRAWBASE_HOME` 指定目录（默认当前用户桌面下的 crawlbase），
其中需要对应 tier1/tier2 能力。OCR 需 Pillow、rapidocr/运行后端，后台详情还需 Windows 的
`uiautomation`；这些依赖和浏览器登录态没有随本仓库打包。
部分能力来自当时本地扩展的 crawlbase，只有上游基础版本时可能缺动作。

H5 历史实验遇到过详情页 403、商品折叠、OCR 金额小数点错误，以及补采用更差原文覆盖旧记录的风险。
遇到 403 应停止，保留原文；重要数据先备份。不要把列表金额、商品行和详情完成度当成一回事。
`mt_html_state.py` 可离线提取保存页中的 `__INITIAL_STATE__`，但快照只覆盖当时已加载的订单，
缺配送/包装/优惠信息，不能据此宣称全量完成。

## 设备、坐标与修改入口

保留作者实机配置，便于复现实验：闲鱼/美团使用红米手机（美团记录机型 ***REMOVED***），
闲鱼默认 serial 为 `***REMOVED***`；拼多多使用 Lenovo ***REMOVED*** 平板，serial 为 `***REMOVED***`。
这些是 USB 设备标识，不是登录凭据；换设备请覆盖：

```powershell
$env:XIANYU_ADB_SERIAL='<你的手机>'
$env:PDD_ADB_SERIAL='<你的设备>'
python platforms/xianyu/monitor.py status --serial <你的手机> --local-port 28777
```

美团电脑采集通过 `--serial` 或 `MT_ADB_SERIAL` 指定设备。默认自动选手机是当时观察到
平板显示的订单历史更短，不能据此推断所有账号/版本都如此。同一台设备上两个控制服务都用 8777，
不能同时监听；换电脑转发端口仅解决不同设备的电脑侧冲突。

坐标是当前代码的适配条件，后续可修改，并不保证任意手机通用：

- 闲鱼 `CrawlerService.kt`：卡片点击带 `CLICK_BAND_RATIO=0.56`，完整卡高阈值 450px，
  信息块箭头偏移 118/90px，兜底 `(118,1089)`；部分分支还有 1080px 边界。
  `Nodes.kt` 也读取实时屏幕宽高，但不能消除所有固定像素假设。
- 美团 `Lines/ParseList/ParseDetail/MtService`：按屏幕比例分带，解析样本基准 1080×2460，
  服务还有 1080×2400 的初值/兜底；电脑端参数在 `scrape.py` 的 `KNOB_DEFAULTS/set_bands`。
- 拼多多 `ListParser/Nodes/CrawlerService`：优先使用节点边界，手势仍按当时平板页面设计。

换机、字体/DPI、方向或 App 版本后，先取 `/screen` 或美团「抓屏」查看节点及边界，
校准点击、滑动和页判定，只试几单后核对订单号、状态和字段，再长跑。
未付款/退款/未发货可以天然缺字段，超时失败则必须另记；不得以文件行数宣称完整率。

## 验证与维护

```powershell
python -m unittest discover -s tests -v
python platforms/meituan/code/work_tools/test_resume.py
python platforms/meituan/code/work_tools/test_knobs.py
python platforms/meituan/code/work_tools/test_detail_read.py
python platforms/meituan/code/work_tools/test_console_h5ocr.py
```

美团 `tools/SelfTest.java` 和 `xml_to_lines.py` 用于离线重放，真实节点样本未随仓库提交。
`test_h5ocr_parse.py` 另需 OCR 和 Windows 中文字体，不属于零依赖测试。
本次提交的构建/离线验证记录见 `docs/06-平台代码回流.md`；迁移后未重新进行三平台实机长跑。
