# Mobile MCP 与 Android 采集器配合

本次引入的是通用设备工具入口。闲鱼、拼多多、美团的采集器仍按
[平台说明](../platforms/README.md) 运行，现有 HTTP 服务没有自动转换为 MCP 工具。
美团也尚未新增电脑 HTTP 控制接口。

## 依赖与来源

- 项目：[mobile-next/mobile-mcp](https://github.com/mobile-next/mobile-mcp)。
- npm 包：`@mobilenext/mobile-mcp@1.0.12`，通过根目录 `package.json` 和 `package-lock.json` 固定依赖。
- 发布版本对应源码：[`6d60c458f9451824dd7c11355b92b2ad316c04c6`](https://github.com/mobile-next/mobile-mcp/tree/6d60c458f9451824dd7c11355b92b2ad316c04c6)。
- 上游许可：[Apache-2.0](https://github.com/mobile-next/mobile-mcp/blob/6d60c458f9451824dd7c11355b92b2ad316c04c6/LICENSE)。
- 本仓库只增加集成脚本，依赖内的上游实现和许可文件保留在安装包中。

依赖各自保留许可：其中 `mobilewright` 为 Apache-2.0，其依赖 `mobilecli@1.0.21` 声明为
FSL-1.1-ALv2，见 [mobilecli 上游许可](https://github.com/mobile-next/mobilecli/blob/main/LICENSE)。
Mobile MCP 的 Apache-2.0 声明不代表所有传递依赖使用同一许可。

Node.js 至少 22.12（由 mobilewright 依赖要求），推荐 24 LTS。执行 `npm ci` 安装锁定版本，后续升级时显式修改依赖和锁文件并重跑检查，
不要把启动命令改成每次拉取 `@latest`。

## 启动与客户端配置

在仓库根目录执行：

```powershell
npm ci
npm run mobile:check
npm run mobile:smoke
npm run mobile:configure
```

配置生成器只写项目 `.codex/config.toml`，追加一个服务段，不改其他服务；已有同名段时不覆盖。
移动仓库或更换 Node.js 路径后，先检查该本地文件并移除旧的 `crawlandroid_mobile` 段，再重新生成。
文件含本机路径，已加入 `.gitignore`。Codex 只在可信项目中加载项目配置，重新打开会话后确认工具可见。

其他支持 stdio 的 MCP 客户端可使用下面的配置，并将两处占位路径改成自己的绝对路径：

```json
{
  "mcpServers": {
    "crawlandroid_mobile": {
      "command": "node",
      "args": ["<仓库绝对路径>/tools/mobile-mcp/cli.mjs", "start"],
      "cwd": "<仓库绝对路径>"
    }
  }
}
```

也可用 `npm run --silent mobile:mcp` 手动启动，启动后等待 MCP 客户端在 stdin 发送协议消息，
没有交互式命令提示符是正常现象。脚本仅使用 stdio，不开放 HTTP 端口，并设置
`MOBILEMCP_DISABLE_TELEMETRY=1` 关闭上游声明的匿名遥测。启动不自动开启采集。

生成的 Codex 配置禁用四个云设备工具；其他客户端需要自行限制云设备工具。
上游仍可能返回 iOS 等设备，Agent 必须只选择本轮指定的 Android 设备。
本集成没有增加服务端 Android 过滤器，也没有自动设备授权或锁。

## 与三平台采集器交接

1. 调用 `mobile_list_available_devices`，从 Android 设备中确认目标 ID，不根据旧日志猜设备。
2. 用 `mobile_take_screenshot`、`mobile_list_elements_on_screen` 检查当前页面。
   节点缺失不等于数据不存在；保留原有无障碍读屏通道，必要时比较截图和节点证据。
3. 由现有采集器运行批量任务。运行期间不要调用会改变设备页面或焦点的 Mobile MCP 工具。
   通用读屏也未做并发兼容验证，排障时先停采更稳妥。
4. 需要人工/Agent 介入时，闲鱼、拼多多先通过 monitor 停采，再查询状态确认已经停止。
   美团在悬浮面板暂停，并确认不再自动操作。接口不可达时不能当作已停止。
5. 介入结束后回到平台要求的起始页，再启动采集。停止后重新启动不承诺原地续跑；
   各平台的续采与跨轮去重限制仍以平台说明为准。补采按受影响记录限定范围。

闲鱼电脑侧命令（将占位 serial 换成已确认的手机 ID）：

```powershell
python platforms/xianyu/monitor.py status --serial <手机ID>
python platforms/xianyu/monitor.py stop --serial <手机ID>
python platforms/xianyu/monitor.py status --serial <手机ID>
python platforms/xianyu/monitor.py screen --serial <手机ID>
# Mobile MCP 排障并恢复页面后再启动
python platforms/xianyu/monitor.py start --serial <手机ID>
```

拼多多平板同理，换用 `platforms/pinduoduo/monitor.py` 和本轮平板 ID，
重新启动前恢复到「我的订单 → 全部」。定向补采继续用该脚本的 `repair` 命令。
美团仍通过悬浮面板启动、暂停和导出。

实际执行 adb 设备命令时始终使用 `adb -s <已确认ID> ...`；不杀 adb server，
不覆盖系统无障碍服务列表。截图、元素和日志可能含订单及地址等个人数据，保留在受忽略的
`snapshots/` 或各平台输出目录，不提交到 Git。

## 验证边界

- `mobile:check`：依赖版本和 `adb version` 检查，不验证设备连接和授权。
- `mobile:smoke`：启动安装好的上游服务，完成 MCP initialize 和 tools/list，
  检查设备发现、截图、元素读取与点击工具已注册；不调用这些设备工具。
- `mobile:configure`：生成本机项目配置，不保证当前运行中的会话已重载配置。
- 真机验证仍需在指定 Android 设备上分别检查读屏、操作、采集交接和落盘数据。
  握手通过不能替代实机短跑或全量完整性验证。

尚未实现：自动控制权互斥、统一三平台业务 MCP 工具、美团电脑控制接口、通用字段解析。
这些可在现有集成基础上继续扩展。
