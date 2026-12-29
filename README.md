# 明日方舟战术终端 · Arknights Console

从 MAA 导入干员和仓库，把精英化、专精和模组目标放在一起算。按优先级看还缺哪些材料、今天能刷什么、加工站和宿舍怎么排班。支持多个独立档案，日常规划在 Windows 本机完成。

**[v0.1.4 更新亮点](CHANGELOG.md)**　在「作战规划 → 培养总预算」合并两份计划，按截止时间查看每日备料安排，比较刷取、合成和兑换方案。Windows 本地版支持试算、导出和托管演练，主动执行仅限开发版。

## [v0.1.4 正式版](https://github.com/keeencra/arknights-console/releases/tag/v0.1.4) · Windows 10 / 11 x64

**[Windows x64 客户端 ZIP](https://github.com/keeencra/arknights-console/releases/download/v0.1.4/arknights-console-v0.1.4-local-windows-x64.zip) · [SHA-256 校验文件](https://github.com/keeencra/arknights-console/releases/download/v0.1.4/arknights-console-v0.1.4-local-windows-x64.zip.sha256) · [Ed25519 发行签名](https://github.com/keeencra/arknights-console/releases/download/v0.1.4/arknights-console-v0.1.4-local-windows-x64.zip.sig) · [夸克网盘](https://pan.quark.cn/s/1f0e9f9296dd)**

[完整使用教程](docs/USER_GUIDE.md) · [安装与校验](docs/USER_GUIDE.md#安装与校验) · [更新说明](CHANGELOG.md) · [爱发电更新合集](https://afdian.com/album/6c43f84400d811f2ad97525400c8052f)

> **正在用 v0.1.2 或 v0.1.3？** 打开顶部「版本更新」检查新版，客户端会核对 ZIP 摘要和发行签名。
>
> **正在用 v0.1.1？请先[手动升级一次](docs/USER_GUIDE.md#从旧版首次升级)。** 旧版只能提示更新。先导出手记、退出后台，备份 `config.json` 和完整数据目录。将新版解压到新目录，迁移档案后再运行 `start.bat`。以后仍用这个入口启动。
>
> **首次使用**　完整解压 ZIP，双击 `start.bat`。想先体验示例，请打开 `start-demo.bat`。无需 Python、Node.js 或 AI 服务。实机同步需要你另行[下载 MAA](https://github.com/MaaAssistantArknights/MaaAssistantArknights/releases)。

## 选择更新方式

打开正式客户端顶部的「版本更新」，随时可以改选。新安装默认每 24 小时至多自动检查一次 GitHub 正式版。

| 更新方式 | 发现更高的正式版后 | 何时重启 |
| --- | --- | --- |
| **全自动更新（默认）** | 自动下载并核对 SHA-256 和发行签名 | 等待同步、扫码和后台采集结束，备份档案后安装并重启 |
| **确认后更新** | 自动下载并完成同样的校验 | 你点击「安装 v… 并重启」并确认版本后，待任务结束再备份、安装和重启 |
| **仅检查更新** | 显示版本、更新说明和可用的下载链接 | 由你手动下载、校验和安装，客户端不会自行重启 |

如果旧版已关闭「每天自动检查正式版」，迁移后仍保持关闭。需要自动更新时请重新勾选。下载或校验失败会保留当前版本，新版试启动失败会自动回退。[了解备份、授权和回退](docs/USER_GUIDE.md#备份与升级)

**ZIP 的 SHA-256**　`88103e6096e6bb9d616da133941e00301a1f40432fd74cd326d74380bf414398`

![常规培养页面，使用示例档案对照当前练度、培养目标和库存缺口](docs/images/training.png)

## 从第一份档案开始

1. 打开「设置向导」，选择区服，填写账号名称。为每个账号设置独立的 MAA 目录或导出目录，初次使用保留只读模式。
2. 在「新手引导」点击「导入本地数据」，到「运行与档案」核对当前账号、干员数量和仓库更新时间。
3. 在「常规培养」添加一名已有干员，填写目标，查看材料缺口并保存。切换到「模组培养」可以单独规划模组阶段。
4. 打开「作战规划 → [培养总预算](docs/USER_GUIDE.md#培养总预算)」，先选 P1，再逐档加入其他目标。展开缺口可核对哪些目标共用一份材料，确认后导出备料清单。

安装和升级前请阅读[版本说明](https://github.com/keeencra/arknights-console/releases/tag/v0.1.4)。下载区域中的 **Source code** 是源码归档，玩家请选择文件名含 `windows-x64` 的 ZIP。

## 你可以做什么

| 要解决的问题 | 从哪里开始 | 使用条件 |
| --- | --- | --- |
| 多个账号各有什么，最近何时同步 | 战术总览、运行与档案、账号对比 | 本机导出文件 |
| 精英化、专精和模组还缺多少材料 | 常规培养、模组培养 | 干员明细和仓库 |
| 两份计划合起来缺什么，截止日前每天要准备多少 | [培养总预算](docs/USER_GUIDE.md#培养总预算) | 本号已保存的计划与仓库快照 |
| 哪些干员适合一起进驻 | 基建经营中心 | 本地生成或导入班表，可查看技能、时段与空岗 |
| 活动、凭证和日常目标如何安排 | 作战与商店、策略演练、目标手记 | 本机记录与试算 |
| 怎样核对最近变化 | 历史趋势、备份与恢复 | 本机档案和快照 |

## 可选外接服务

- **[森空岛](docs/USER_GUIDE.md#森空岛)**　扫码授权后按角色读取快照，查看心情、房间与更新时间。默认手动刷新。
- **[可露希尔基建终端](docs/USER_GUIDE.md#可露希尔基建终端)**　自行决定是否提交练度文件，在外站求解后把班表导回本机。可独立于森空岛使用。
- **[PRTS 作业查询](docs/USER_GUIDE.md#prts-作业查询)**　手动联网查找作业，也可为[模组任务](docs/LOCAL_FEATURES.md#按目标自动培养模组)开启演练时自动匹配。干员与技能比对在本机完成。

## 正式版的操作范围

客户端默认只读，仅在本机回环地址提供页面。首次实机同步和基建识别需要额外设备配置与本人确认。策略演练不会执行游戏任务，调度仅模拟到本地沙盒。本版没有自动换班、收货、订单交付或无人机加速。

请勿把自己的 `config.json`、`data/`、`.ark-updates/`、登录二维码、账号截图或整份解压目录上传到公开仓库。遇到问题可先查[常见问题](docs/USER_GUIDE.md#常见问题)，再提交[脱敏反馈](https://github.com/keeencra/arknights-console/issues/new/choose)。

[安全说明](SECURITY.md) · [开发与构建](CONTRIBUTING.md) · [下一阶段开发清单](docs/DEVELOPMENT_PLAN.md) · [使用声明](DISCLAIMER.md) · [AGPL-3.0-or-later](LICENSE)

本项目是非官方社区工具，与游戏运营方及 MAA 开发组无隶属关系。
