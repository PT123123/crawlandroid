# 拼多多自动化（关键词搜索 → 初筛 → 商品详情）

和 `platforms/pinduoduo`（订单采集）是两套独立工程：这里刷的是**商品**，
不碰订单、不碰账号页面。两边端口不同（本工程设备侧 8778，订单侧 8777）。

## 目录

```
拼多多自动化/
  业务逻辑/            App 源码 + 电脑端控制台（这边是可运行的代码）
    app/               Android 工程（com.ted.pddauto）
    console.py         电脑端唯一入口：起停、改旋钮、读屏、看日志
    ingest.py          手机暂存 → data/raw（按 screen_id 幂等）
    analyze.py         data/raw → data/analysis（只读 raw，可反复重跑）
    store.py           data/raw → data/analysis/pdd.sqlite（规范化存档：建表、定类型、拆子表）+ CSV 导出
    pddparse.py        原始节点树 → 商品字段；改解析只动这里
    report.py          data/analysis/pdd.sqlite → report.html：采到了什么、漏在哪
    audit.py           电脑端体检：复放详情落盘规则、扫门槛、两套实现价对账（只读 raw，不碰设备）
    adb_bridge.py      adb forward + 回环 HTTP，端口被占就报错不抢
    tests/             离线回归，夹具是平板上真实 dump 转的
    defaults/          关键词种子与默认旋钮示例
  data/
    raw/               原始证据：整屏节点树、事件流、关键词流水、配置
    analysis/          分析产物：商品、列表卡片、关键词表、报告
                       + pdd.sqlite（可查询存档）+ csv/（Excel 直接双击）
```

`data/` 整目录被 `.gitignore` 屏蔽——里面是真实商品、店铺与关键词流水。

## 链路

手机上的 `AutoService` 每 550ms 走一次节拍，一个节拍只做一件事：

1. **关键词队列**：种子词（`--keyword` 或 `seeds.txt`）+ 扩展词共用一条队列，深度受限。
2. **搜索页**：深链 `pinduoduo://...search_result.html?search_key=…` 打开结果页，需要时点排序 tab。
   滚动用 `dispatchGesture` 慢拖（700ms 松手，不带惯性），一次走容器高的 35%（≈ 两列瀑布流一行），
   停 3 拍等条目绑定出文字才读——`ACTION_SCROLL_FORWARD` 实测一次翻整屏（2530px），
   中间那一行商品两屏都不在，等于从没被看过。每轮 `list_scan` 事件把当屏卡片数、
   新卡数、与上一屏的重叠卡数、实测位移（同名卡的纵向中位差）和屏幕/容器坐标一起写进 events。
   旋钮：`--scroll-ratio`（0.12–0.60）、`--scroll-ms`（300–1600）、`--list-settle`（1–12）。
3. **初步筛查**（`Screening.kt`）：只判「值不值得点开」——广告位、价格区间、销量下限、
   必含/排除词、定向清单；价格和销量没解析出来时**不排除**，只记原因。
   详情队列满了也继续把这一页滑完，只是不再多开详情。
4. **商品详情**：卡片过筛后先进回找队列——扫描是从上往下滚的，过筛那张多半在视野上方，
   所以先往回滚、滚到顶再掉头朝下；预算按**轮**计（`list_max_screens × 3`，一轮约 0.35 屏，
   换成整屏数还和改慢滚之前一样），点开后的每一屏都落盘（`page=detail`），
   读完 BACK 回列表；回不去就重开深链。
5. **关键词扩展**：输入后的下拉联想、结果页属性 chip 两条**与本轮关键词同源**的通道回灌队列；
   搜索入口页的「最近搜索 / 搜索发现」是这台设备的历史和平台热搜，默认不收，要收加 `--expansion-history`。

**手机只存原始节点树，字段全在电脑上解析**——改口径不用重新装机。

## 常用命令

```powershell
# 起一轮：1 个种子词，最多开 3 个详情，跑完自动停
py -3 业务逻辑\console.py start --serial ***REMOVED*** --keyword 充电宝 `
  --max-products 3 --max-minutes 15 --watch

# 只看状态、不动页面
py -3 业务逻辑\console.py status --serial ***REMOVED*** --watch --pull-every 6

# 人工介入前先停（不要用电源键，会丢最后一屏）
py -3 业务逻辑\console.py stop --serial ***REMOVED*** --reason 要看一眼页面

# 手机暂存 → data/raw → data/analysis
py -3 业务逻辑\console.py pull --serial ***REMOVED***
py -3 业务逻辑\console.py analyze

# 规范化存档：重建 SQLite（含对账门），顺带导出 Excel 用的 CSV
py -3 业务逻辑\console.py store --csv

# 一页 HTML：采到了多少、每个词覆盖、漏在哪（丢卡/详情没读完/重复开/字段缺）
py -3 业务逻辑\report.py --rebuild --open      # → data/analysis/report.html

# 直接在存档上问一句（只读，不重建）
py -3 业务逻辑\console.py store --query "SELECT title, price, sales_count, shop FROM product WHERE price BETWEEN 100 AND 400 ORDER BY sales_count DESC LIMIT 20"

# 电脑端体检（只读 data/raw，不碰设备）
py -3 业务逻辑\audit.py --sweep        # 扫详情落盘门槛，找零损失里省帧最多的一档
py -3 业务逻辑\audit.py --reconcile    # 设备初筛价 vs 电脑列表卡价对账
py -3 业务逻辑\audit.py --cadence      # 结果页单轮位移：超过半屏判红（旧会话当 control 会 FAIL）

# 弹出 / 收起屏幕底部的进度条
py -3 业务逻辑\console.py overlay --serial ***REMOVED***
py -3 业务逻辑\console.py overlay --serial ***REMOVED*** --hide
```

旋钮都能事后改，下一轮生效：`console.py knobs --price-min 20 --price-max 200 --min-sales 1000`。
`--mode expand` 只扩关键词不开详情，`--mode focus --file 定向清单.txt` 只采清单里的商品。
换一批选品时用 `start --fresh --keyword ...`：只跑这次点名的词，设备侧记的「已采完」和上轮扩展词都不带进来。
扩展只收「和本轮关键词同源」的两条通道（下拉联想、结果页属性 chip）；要把入口页的
「最近搜索 / 搜索发现」也当种子词，加 `--expansion-history`——实测那两栏会把选品跑成扫热搜。

## 电脑端规范化保存（store.py）

`data/raw` 是唯一真源，`data/analysis/pdd.sqlite` 是它的**可重建视图**：每跑一次 `store` 就从 raw
全量重建成临时库、原子替换，所以库里既长不出 raw 里没有的行，也不会留着旧包写的脏行。
同一份 raw 连建两次，`iterdump()` 逐行相同（库里不放构建时刻，构建时间只打在终端）。

| 表 | 一行代表 | 关键约束 |
| --- | --- | --- |
| `session` | 一轮采集（= 一份 `screens_*.jsonl`） | `session_id` 主键，记屏数/事件数/涉及关键词数/屏幕尺寸 |
| `keyword` | 一个关键词 | 主键词本身；状态取最后一条流水，另记 `queued_count`/`first_ts`/`last_ts` |
| `screen` | 一屏原始 dump 的**索引**（节点树不进库，留在 raw） | `screen_id` 主键 + `source_file` 回溯 |
| `event` | 设备上报的一条事件 | 自增主键，`payload` 存原始 JSON 全文，常用字段抽成列 |
| `list_card` | 搜索页看到的一张卡（可重复出现在多屏） | 标量列，bounds 拆成 `x_left/y_top/x_right/y_bottom` |
| `list_card_tag` | 一张卡上的一个角标/卖点 | `(card_id, text)` 主键 |
| `product` | 一件商品（按 `card_key` 归并多屏） | `card_key` 主键，`session_count`/`screen_count` 看得出重复点开 |
| `product_hit` | 这件商品在哪一屏被读过 | `(card_key, screen_id)` 主键 |
| `product_param` / `product_tag` | 参数行 / 促销·服务·评价·店铺统计 | 列表拆成子表，主表全是标量 |

规范化只动形状，不动口径（口径仍归 `pddparse.py` + `analyze.py`）：

- 价格 → `REAL` 两位小数，销量 → `INTEGER`，广告位 → `0/1`，卡片 bounds 字符串 → 四个整数列；
- **缺就是 `NULL`**，不补 0、不拿创建时间顶别的字段；缺价的商品必须同时出现在 `missing_fields` 里，
  对账门就是照这条查的；
- 时间戳 → 校验过的 `ts` + `date` + 本地 `ts_epoch`（设备与电脑同时区），认不出格式的原样留文本、
  `date`/`ts_epoch` 给 `NULL`，绝不猜；
- 每行都带 `session_id` / `source_file`，能从库里走回原始证据。

`store --check`（`console.py store` 默认带）是三件事：库里的行数 = 现算的 `analyze` 口径、
每屏时间戳都规范化了、缺价的都记在 `missing_fields`。`tests/test_offline.py` 的 `StoreTest`
用真夹具跑 9 条，其中「库里删掉一行商品 → `--check` 必须报红」是这道门的 control。

`store --csv` 导出的四张表（`products.csv`/`list_cards.csv`/`keywords.csv`/`sessions.csv`）
全部是 `SELECT` 出来的，UTF-8 BOM，Excel 双击就是中文。

商品身份仍只用 `card_key`（由标题派生）：标题被改版或被截断成两样，就会被存成两件商品；
`title_norm`（去空格小写）建了索引，怀疑重复时按它自己查一遍再下结论。

## 悬浮进度条

底部一条，纯展示、触摸全穿透（`FLAG_NOT_TOUCHABLE`），里面不放按钮，启停一律走电脑端：

```
● 拼多多自动化 读取商品详情｜48v锂电池｜词 7/49(14%)｜剩 28 分
卡片 65 过筛 38｜详情 15｜扩展 42｜待采 42｜写队列 0｜已跑 7 分
16:38:53 关键词扩展：联想 18 条，待采队列 4
```

- 文案没变就不重设 TextView，避免条子每半秒重排一次。
- 要授权悬浮窗：`MainActivity` 里点「授权并显示悬浮条」，或电脑端 `console.py overlay`（前提是系统已允许该应用显示悬浮窗）。
- 无障碍没开、被暂停、最近错误都会直接写在条上，不用回电脑看日志。

## 不阻塞设备上的其他操作

- 落盘走单线程队列（`AutoStore`），节拍不等磁盘；控制线程只置位要快照，遍历仍在主线程。
- 停采后节拍仍保留读屏循环，`console.py screen` 随时能看当前页面。
- 启动前会问一次订单采集器（8777）是否在跑，它在跑就拒绝启动，除非 `--force`。
- 采集期间不要用 Mobile MCP / 手点去改页面焦点；要介入先 `stop`，确认状态再动手。

## 已知边界

- 设备端最小初筛和电脑端解析是两套实现，故意分开；两边数字对不上时以 `data/raw` 的原始 dump 为准，
  跑 `audit.py --reconcile` 按 (关键词, card_key) 列出差异，别凭印象改。
  搜索卡的价区在无障碍树里常拆成「11.11券后」「¥」「78.8」三个格子，
  两套实现都要按「¥ 同一行右边的裸数字」拼回来，否则价格旋钮拿到的是空值、等于没设。
  `--reconcile` 的**放行判据只看最新一轮**（不一致=0 且设备漏读=0），历史轮是旧包留下的账、只报不拦；
  `tests` 里的 `ReconcileGateTest` 用同一份夹具跑出「一致放行／漏读拦下／读歪拦下」三条，证明这道门真的会红。
- 设备端切卡片带区有两条实机钉下来的规矩：**两列瀑布流必须按列切带**（不分列时右列标题会把左列那张的
  带子在价行之前截断，实机 12/257 张读成无价）；**贴着列表底缘半露的卡要往下放宽 480px**（父节点 bottom
  被裁到 2530、它自己的价行在 2796；标题切带那一支也一样——列内最后一张的价行实测落在 2540~2810，
  截在容器底就整屏最下面那行读成无价，一轮真采里 16 张卡是这么漏的，放宽后 `--reconcile` 的设备漏读归零）。
  反过来，标题已经排到屏幕外（top ≥ 屏高）的 RecyclerView 条目直接丢弃——它点不到，进队列只会让回找白滚十几轮。
- 结果页的滚动节拍由 `--cadence` 拦：单轮位移超过容器高 55% 判红，相邻两屏一张同名卡都对不上的会话
  直接按最坏判红（那种页面每一滑都把中间整屏商品跳过去了）。改之前实测中位 100%（整屏翻），
  改之后最新一轮 150 对里 0 对超门槛、中位 40%、最大 48%；全库可量的 378 步里 0 步超限。
- 详情参数表有两条版式，都要收：
  1. **横向**「左边短标签 + 右边一类值」；右边横着排三四个格子的（三包承诺、731人好评那一类徽章条）
     是售后/店铺标签条，`services` 已经收过，不进参数表；价格说明浮层（被比较价格、单独购买价、
     发起拼单价、特别提示）、翻页行（查看详细内容 `1/12`）和促销/评价标签（立享9.5折、满80减10、
     464人好评）也按标签词挡掉；
  2. **多列竖排**：三列并排、每列标签在上值在下（少数反过来），实拍 614 屏详情里 125 屏是这种版式。
     只认常见规格标签（`SPEC_LABELS` 白名单 + 类型/材质/型号/规格…后缀），同一行至少并排两组；
     不设白名单的话，详情页顶部两行卖点文案会被逐行拆成「采用碳 / 素钢材质打造」这种假参数。
  补上竖排后，126 件商品里 108 件至少读到一条参数（413 行）；剩下 18 件抽查过是页面真没有规格表
  （电池盒、电瓶锁、钢丝球这类），不是解析漏读。
- `report.py` 的「漏」按证据链分开列，不合成一个总数：`card_gone`（过筛卡回找丢失）、
  `detail_open` 无 `detail_done`（详情没读完）、关键词零详情（应开数 = 过筛数与每词上限取小，
  减去开过和报丢的，剩下的才叫没解释）、跨会话重复开、`missing_fields`、参数空、队列里 pending 的扩展词。
  零详情词现在都能被丢卡/详情失败/每词上限解释；报告里会写明「未解释 0」。
- 旋钮会持久化在设备上：上一轮加过 `--no-expansion`，这一轮不加 `--expansion` 就还是关着
  （启动日志第一行会打「扩展=false」）。换一批词重跑时把要用的旋钮一次给全。
- 停止后重新启动不承诺原地续跑，补采按受影响关键词限定范围。
  同一件商品在多个会话里被反复点开，设备侧没有卡片级去重；存档里 `product.session_count > 1`
  就是这批重复（实测 86 件里 7 件），先用它衡量浪费，别当成两件商品。
- 风控/验证码文案出现即自动暂停并 dump 当屏，需要人工过一次。
- `adb install -r` 重装会断掉无障碍绑定，`/start` 会回「无障碍服务未连接」，
  要人工在「设置 → 无障碍 → 已下载的服务」重新勾选；不用覆盖整份系统无障碍列表的方式恢复。
- 详情页只采得出文字：图文详情是长图，滚进去后坐标在动、文案一条不加，
  所以按「相比已落盘屏有新增文案就落一屏、连续 4 屏没有新增就收工」决定采多少（`readDetail`）。
  这两个数不是拍脑袋：`audit.py --sweep` 在 35 件商品 205 屏真实 dump 上复放，
  该档留 121 屏跳 84 屏，只剩 1 件差一条——差的是被裁出屏幕、几何塌陷后才凑成一行「消费提醒」正文，
  不是参数表；实测放宽成「标签行 + 下一行」后 8 个候选里 7 个是「商品详情/举报」噪声，所以不放宽。
- 联想词与「最近搜索」bounds 完全重叠，靠带父下标的扁平树 + 最小 section 祖先排除；
  拼多多改版时先重跑 `tests/fixture_build.py` 换夹具再看解析。
