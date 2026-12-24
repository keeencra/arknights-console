# 更新记录

## [v0.1.0](https://github.com/keeencra/arknights-console/releases/tag/v0.1.0) · 2026-12-24

首个 Windows x64 正式版。完整解压 ZIP 后双击 `start.bat`，或先用 `start-demo.bat` 查看示例。日常档案和培养规划无需模型服务或密钥。

### 本次更新

- 按账号导入 MAA 干员、仓库和同步记录，可切换档案、对比库存、创建和提取本地快照。
- 常规培养支持等级、精英化、技能和专精目标。模组按阶段试算，保存前可核对库存与材料缺口。
- 基建可本地排班、检查中枢与生产技能联动，导入并比较外部班表。过期基建数据会阻止按实况调整。
- 分开提供森空岛扫码读取、可露希尔文件交接和 PRTS 联网查询教程。外接服务按需使用。

### 安装与升级

下载附件中带 `windows-x64` 的 ZIP 与同名 `.sha256`。文件名和界面里的 `local` 表示本地版。升级前退出旧后台，备份配置、数据与手记，解压到新的可写目录。

**SHA-256**　`cd648fc78a87cd2d41aaae753ebc1fe2ce78db145e7a034119eb877b1e1401e6`

默认只读。策略仅演练，调度仅使用沙盒。本版不提供自动托管、换班执行、收货、订单交付或无人机加速。

[完整使用教程](https://github.com/keeencra/arknights-console/blob/v0.1.0/docs/USER_GUIDE.md) · [安全说明](https://github.com/keeencra/arknights-console/blob/v0.1.0/SECURITY.md) · [反馈问题](https://github.com/keeencra/arknights-console/issues/new/choose)

### 修复与验证

- 修复 Windows 深层目录中提取快照后可能无法打开培养计划的问题。
- 首次启动独立于开发配置，旧页面不能启动正式版已关闭的任务。过期预览和旧版计划的重复确认会被拦截。
- 发布前通过 455 项自动化测试与 44 项便携包检查，覆盖账号隔离、离线试算、重启回读和实际 PRTS 查询。

## v0.1.0-alpha.1 · 2026-12-16

开发预览版提供本地看板、MAA 导出读取、多账号设置、月卡记录和作业匹配。预览阶段的实机执行功能未进入本次正式版。
