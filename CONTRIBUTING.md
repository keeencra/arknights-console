# Contributing to Arknights Console

欢迎提交 Issue 和 Pull Request！

## 本地开发流程

1. 克隆仓库并安装 Python 开发依赖：
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -e ".[dev]"
   ```
2. 运行单元测试与代码检查：
   ```powershell
   .\.venv\Scripts\python.exe -m pytest
   .\.venv\Scripts\ruff.exe check core server tests
   ```
3. 前端开发：
   ```powershell
   cd web
   npm install
   npm run dev
   ```

## 提交规范
- 严禁提交任何个人真实配置（`config.json`）、账号 Box 数据、日志或 SQLite 文件。
- 所有新增的自动化执行动作必须同时提供 `dry_run` 预览路径，并遵守全局 `safety.read_only_mode` 护栏。
- 修改 `core/config.py` 的配置模型后，运行 `python -m core.config --export` 生成 `config/config.schema.json` 与 `config/config.example.json`，再运行 `python -m pytest tests/test_config_consistency.py` 检查默认值和旧配置兼容性。生成过程不读取个人配置。
- 调度测试使用临时目录中的沙盒或模拟的 Windows 任务列表，覆盖预览、确认与回读。请勿在开发机上注册、清除或替换真实任务。

## Windows 便携包隔离验收

在安装了开发依赖、简体中文 OCR 和微软雅黑字体的 Windows 电脑上，选用可信构建的 ZIP 和对应的 SHA256。校验值应来自构建记录。以下命令在仓库根目录运行，将两个参数替换为实际路径和校验值。

```powershell
.\.venv\Scripts\python.exe -B scripts\verify_portable.py "测试包.zip" --sha256 "预期的64位十六进制摘要"
```

脚本会解压到新建临时目录，用虚构双账号、只读模式、空 MAA 路径、无模拟器和文件调度沙盒启动 EXE。只访问本次进程自己监听的回环端口。验证包含档案、抽数、排班、收藏、快照、沙盒、合成图片 OCR、四种策略推演和退出重启。追加 `--prts` 可向作业站查询公开关卡 `1-7` 并在本机匹配。默认不查询外部服务。

这些检查不验证 ADB、实际游戏结算或真实系统任务。游戏实例联调按[独立游戏实例验收顺序](./docs/LOCAL_FEATURES.md#独立游戏实例验收顺序)执行。

## 正式版构建与固定启动入口

在新的工作副本内使用 Python 3.12、Node.js 22 和与该版本匹配的 Node.js 许可文件。检查 Windows 简体中文 OCR、微软雅黑字体和 Node.js 签名。先完成上述开发测试，再执行以下构建。

```powershell
$version = .\.venv\Scripts\python.exe -c "from core import __version__; print(__version__)"
.\scripts\build_portable.ps1 -Version "$version-local" -NodeLicense 'C:\Program Files\nodejs\LICENSE'
```

请将许可文件路径换成当前 Node.js 版本实际的 LICENSE。构建生成 ZIP 和 SHA-256 后自动运行独立的便携包验收，成功才会切换 `dist/latest/start.bat`。该入口按版本与摘要分目录，复用 `dist/latest/profile/` 中的个人配置。解压版的相对数据路径以配置文件目录为准。升级时先退出旧后台。不会常驻监控，也不会建立系统任务。

打包版本使用本地版限制。开发版接口和页面仅供隔离测试。发布时提交经过核查的源码，自 v0.1.2 起，正式发行附件须同时上传本轮验收的 ZIP、同名 `.zip.sha256` 和 `.zip.sig`。不要上传 dist 目录、工作配置、运行资料或测试目录。手动运行的 GitHub Actions 工作流只产出候选文件，打标签不会覆盖已验收的附件。

## 更新签名与回退验证

正式打包请用 `-SigningKey` 传入当前 Windows 用户保护的发行密钥文件。若当前副本有 `.release-signing/windows.signing.dpapi`，打包命令会自动使用。只在本机保管和备份此目录，不要把密钥放入源码、附件或 CI。公开包只内置公钥。未提供密钥时生成的无签名包只用于本地测试。

签名覆盖固定产品标识、版本化的 ZIP 文件名和 SHA-256，客户端会在解压前及执行前复核。发布时先在草稿中附齐三个文件，再设为最新正式版。缺少任一附件、版本不符、签名错误或校验失败时，不能自动安装。不可用新密钥覆盖原密钥，否则既有客户端无法信任后续更新。

隔离验收使用临时密钥、模拟发布源与虚构账号。检查三种模式、关闭与取消、错误签名、篡改文件、启动失败及回退后原端口、加密授权和账号文件。不得在公开包中添加测试源或跳过验签的开关。
