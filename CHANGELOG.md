# 更新记录

## [v0.1.1](https://github.com/keeencra/arknights-console/releases/tag/v0.1.1) · 2026-12-24

[Windows x64 客户端](https://github.com/keeencra/arknights-console/releases/download/v0.1.1/arknights-console-v0.1.1-local-windows-x64.zip) · [SHA-256 文件](https://github.com/keeencra/arknights-console/releases/download/v0.1.1/arknights-console-v0.1.1-local-windows-x64.zip.sha256) · [夸克网盘](https://pan.quark.cn/s/b3c12b06b63f) · [使用教程](https://github.com/keeencra/arknights-console/blob/v0.1.1/docs/USER_GUIDE.md)

### 同步、识别与排班

- 首次同步完成仓库采集后自动回到首页。导航前核对页面和 UID，识别失败时停止后续操作。
- 修正凭证余额和剿灭周进度识别，支持零进度与不同周上限。用首页精确金额核对当次龙门币，保留 MAA 原始导出。
- 修正两班排班中重复安排休息挤占床位的问题，床位不足时保留提示。

### 版本检查与升级

- 新增「版本更新」。正式页面默认每天检查 GitHub 正式版，可关闭或手动检查，不自动安装。MAA 仍需单独下载。
- 从 v0.1.0 升级时请手动下载，先导出手记、退出后台并备份配置和数据，校验后解压到新目录。无需 AI 服务。
- 通过 486 项自动化测试和 43 项便携包检查。实机核对覆盖首次同步、基建房间及心情读取，班表验证覆盖两班与三班预览。正式版不执行换班、收货、订单交付或无人机加速。

**ZIP 的 SHA-256**　`4d19ab7ba8898920227f62c22a5341333ef0578213f5d3e651a5447d3e2c74b6`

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
