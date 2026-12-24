# 明日方舟战术终端 · Arknights Console

从 MAA 导入干员和仓库，算清一个培养目标还差哪些材料，排好下一班基建人员。支持多个独立档案，日常规划在 Windows 本机完成。

**[下载 v0.1.1 正式版 · Windows x64](https://github.com/keeencra/arknights-console/releases/download/v0.1.1/arknights-console-v0.1.1-local-windows-x64.zip)**　·　[夸克网盘备用下载](https://pan.quark.cn/s/b3c12b06b63f)　·　[SHA-256 校验文件](https://github.com/keeencra/arknights-console/releases/download/v0.1.1/arknights-console-v0.1.1-local-windows-x64.zip.sha256)　·　[完整使用教程](docs/USER_GUIDE.md)　·　[更新说明](CHANGELOG.md)

两个下载入口提供同一份 ZIP 和校验文件。夸克无需提取码，网页提示文件超限时请用夸克网盘客户端下载。[查看正式版摘要和安装步骤](docs/USER_GUIDE.md#安装与校验)。

> 完整解压后双击 `start.bat`。想先体验，请打开 `start-demo.bat`。便携版已包含运行环境，无需安装 Python、Node.js 或配置模型服务。
>
> **安装包不含 MAA。** 体验示例或导入已有导出文件无需安装 MAA。首次实机同步请自行[下载 MAA](https://github.com/MaaAssistantArknights/MaaAssistantArknights/releases)，解压到独立、长期保留的目录。

## v0.1.1 更新亮点

首次同步在仓库采集后会自动返回首页，核对凭证、剿灭周进度和精确龙门币。两班排班会优先为还没休息的干员安排床位，床位不足时给出提示。

**从 v0.1.0 升级**　请先[备份档案与手记](docs/USER_GUIDE.md#备份与升级)，手动下载并解压到新目录。新版顶部的「版本更新」默认每 24 小时至多自动查询一次 GitHub 正式版，可以关闭或手动检查。不上传游戏资料，不自动安装。

**ZIP 的 SHA-256**　`4d19ab7ba8898920227f62c22a5341333ef0578213f5d3e651a5447d3e2c74b6`

![常规培养页面，使用示例档案对照当前练度、培养目标和库存缺口](docs/images/training.png)

## 从第一份档案开始

1. 打开「设置向导」，选择区服，填写账号名称。为每个账号设置独立的 MAA 目录或导出目录，初次使用保留只读模式。
2. 在「新手引导」点击「导入本地数据」，到「运行与档案」核对当前账号、干员数量和仓库更新时间。
3. 在「常规培养」添加一名已有干员，填写目标，查看材料缺口并保存。切换到「模组培养」可以单独规划模组阶段。

安装和升级前请阅读[版本说明](https://github.com/keeencra/arknights-console/releases/tag/v0.1.1)。下载区域中的 **Source code** 是源码归档，玩家请选择文件名含 `windows-x64` 的 ZIP。

## 你可以做什么

| 要解决的问题 | 从哪里开始 | 使用条件 |
| --- | --- | --- |
| 多个账号各有什么，最近何时同步 | 战术总览、运行与档案、账号对比 | 本机导出文件 |
| 精英化、专精和模组还缺多少材料 | 常规培养、模组培养 | 干员明细和仓库 |
| 哪些干员适合一起进驻 | 基建经营中心 | 本地生成或导入班表，可查看技能、时段与空岗 |
| 活动、凭证和日常目标如何安排 | 作战与商店、策略演练、目标手记 | 本机记录与试算 |
| 怎样核对最近变化 | 历史趋势、备份与恢复 | 本机档案和快照 |

## 可选外接服务

- **[森空岛](docs/USER_GUIDE.md#森空岛)**　扫码授权后按角色读取快照，查看心情、房间与更新时间。默认手动刷新。
- **[可露希尔基建终端](docs/USER_GUIDE.md#可露希尔基建终端)**　自行决定是否提交练度文件，在外站求解后把班表导回本机。可独立于森空岛使用。
- **[PRTS 作业查询](docs/USER_GUIDE.md#prts-作业查询)**　手动联网查找关卡作业，在本机比对干员、技能和模组。

## 正式版的操作范围

客户端默认只读，仅在本机回环地址提供页面。首次实机同步和基建识别需要额外设备配置与本人确认。策略演练不会执行游戏任务，调度仅模拟到本地沙盒。本版没有自动换班、收货、订单交付或无人机加速。

请勿把自己的 `config.json`、`data/`、登录二维码、账号截图或整份解压目录上传到公开仓库。遇到问题可先查[常见问题](docs/USER_GUIDE.md#常见问题)，再提交[脱敏反馈](https://github.com/keeencra/arknights-console/issues/new/choose)。

[安全说明](SECURITY.md) · [开发与构建](CONTRIBUTING.md) · [使用声明](DISCLAIMER.md) · [AGPL-3.0-or-later](LICENSE)

本项目是非官方社区工具，与游戏运营方及 MAA 开发组无隶属关系。
