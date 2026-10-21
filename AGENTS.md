# crawlandroid 项目指导

适用于本仓库的 Android 订单采集代码、工具和文档维护。

- 处理采集、设备适配、解析、补采或运行排障时，先读
  [.agents/skills/android-order-crawler/SKILL.md](.agents/skills/android-order-crawler/SKILL.md)，
  再按平台读取所需文档。`platforms/` 是完整实现，`code/` 是教学片段。
- 设备按本次任务指定；实际操作 adb 时显式带 `-s`。历史的“只碰手机”不适用于拼多多平板。
  不执行 `adb kill-server`；不要用覆盖整个系统无障碍列表的方式恢复单个服务。
- 先核对当前页面证据和代码，再应用历史经验；旧交接中的服务状态、数量和缺陷结论不能直接当作现状。
- 使用 Mobile MCP 时先读 [Android 接入说明](docs/10-Mobile-MCP接入.md)，只选择本轮指定的 Android 设备。
  现有采集器运行时不并发调用页面操作工具；介入前停采/暂停并确认状态，尚无自动互斥。
- 保留原始采集证据；解析修复写入持久代码，补采限定受影响记录。不要用降质记录覆盖已有好记录。
- 修改解析或状态机时跑相关离线回归；修改 Android 代码时构建对应工程。
  构建、离线测试、安装、实机短跑、全量验证分别报告，不相互代替。
- 提交前检查真实订单号、地址、昵称、账号凭据、原始快照和本机路径。
  本仓库已按用户授权保留的设备默认标识/坐标可继续保留；不要因此附带提交其他个人数据。

提示词入口：[prompts/README.md](prompts/README.md)。文档筛选与来源：[docs/README.md](docs/README.md)。
