# Windows 本地发布流程

目标是从一个固定的源码提交得到一份可核对、可试用、可回溯的 Windows x64 产品。以下流程只在本机运行，不需要 GitHub 登录、远程仓库或联网发布。

工程入口参照 [GitHub 仓库管理建议](https://docs.github.com/en/repositories/creating-and-managing-repositories/best-practices-for-repositories)。版本采用 `v主版本.次版本.修订号`，不兼容变更提高主版本，兼容的新能力提高次版本，修复提高修订号。发布使用对应的本地 Git 标签。GitHub 的[版本发布说明](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)区分标签对应的源码快照和单独上传的产品附件，本文沿用这一划分。

## 一次性准备

使用 Windows x64、Git、Conda Quantum、CPython 3.10、Tk、MinGW-w64 x64 的 `gcc` 和 `windres`。测试需要 Chrome、Edge 或 Chromium 和本机 Codex 桌面端可执行程序。当前验证环境使用 GCC 14.2.0、PyInstaller 6.22.3。以下命令均在仓库根目录运行。

```powershell
conda activate Quantum
python -m pip install -r dev/dependencies/requirements-release.lock
python -m pip check
```

## 候选版本

1. 同步 `pyproject.toml`、`committee/__init__.py` 与[版本记录](../CHANGELOG.md)首段。版本记录标题格式为 `## v1.2.3 · 2026-12-21`。插件使用各自的版本，仅在插件实际变化时更新。
2. 核对 `git status --short` 与 `git diff --cached --check`。确认干净模板、样例和测试证据可随源码分享。完成本地提交，检查提交内容和作者信息。
3. 执行 `.\dev\Package.cmd`。校验会检查受版本管理的文件与源码清单、相对链接、环境依赖、应用版本、静态检查、格式与完整测试。漏测、失败或未提交的改动会停止正式构建。
4. 构建器从现有应用标志生成 Windows 图标，编译无控制台启动器，打包运行库及插件。用临时用户目录验证中文路径、登记与撤销、应用入口、服务重启、准则、导出和 MCP。测试只操作独立资料和虚构会话，不能证明真实聊天的自动唤醒表现。
5. 程序核对每个解压文件和 ZIP，复查构建期间的源码一致性后，才将候选目录切换到 `release`。已有旧版本先保留到 `dev/archive/releases/日期/v版本`。同版本不覆盖，遇到额外文件或内容差异会停下。失败时先查 `dev/work/logs` 和命令输出。
6. 使用 `.\dev\Package.cmd --verify` 单独复验当前版本。确认后为该提交创建同名本地注释标签，记下 Windows 包和源码包的校验值。已发布的标签和附件不覆盖，修复另增版本。若持有本机首次迁移清单，可用 `python -m dev.tools.archive_index` 刷新历史目录索引。

以下示例适用于已完成复验、尚未打标签的版本。将版本号换成本次发布号，核实当前提交与 `release/README.md` 相同后再运行。

```powershell
$version = '1.1.1'
$product = (Get-FileHash -LiteralPath "release\AgentCommittee-$version-windows-x64.zip").Hash.ToLowerInvariant()
$source = (Get-FileHash -LiteralPath "dev\work\packages\AgentCommittee-$version-source.zip").Hash.ToLowerInvariant()
git tag -a "v$version" -m "Agent Committee $version" -m "Windows x64 SHA-256 $product" -m "Source SHA-256 $source"
```

复验已打标签的产品时，工具使用标签指向的提交，并比对标签中记录的 Windows 包摘要。后续只改开发工具也可复验该产品。正式构建仍要求新版本对应干净提交。项目未配置代码签名，只有本地标签和摘要不能证明发布者身份。

## 交付物

| 路径 | 用途 |
| --- | --- |
| `release/README.md` | 当前版本、变更、提交、大小、校验值与打开方式 |
| `release/AgentCommittee/` | 可直接打开的 Windows 产品。安装后请保留完整目录 |
| `release/AgentCommittee-版本号-windows-x64.zip` | 对外提供的原始压缩包 |
| `release/SHA256SUMS.txt` | 用 `Get-FileHash` 比对原始 ZIP |
| `dev/work/packages/` | 开发者源码快照与校验值，含测试和历史验证资料 |
| `dev/work/logs/release-tests.xml` | 本次测试明细，仅本机留存 |

SHA-256 用于核对内容。当前 Windows 程序未做代码签名，构建过程也未承诺跨机器逐字节一致。保留实际发布文件与对应提交，不用重新构建的同名文件代替原件。

## 升级与回退

产品使用 `%LOCALAPPDATA%\AgentCommittee`。构建、解压和试验不迁移真实数据。正式切换前等收发完成，按[运行手册](operations.md)停服，保留旧版本与账户数据。已登记的客户端和快捷方式会引用原位置。需要改变路径时，按[插件手册](native.md#登记范围与撤销)处理。回退先查[数据版本限制](storage.md)，不要直接拿旧程序打开新数据。

## 公开前另行决定

- 由项目持有人确定项目许可、署名和第三方分发范围，参见 [GitHub 项目许可说明](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository)。包内依赖声明与本项目许可分别管理。
- 在本地核对完整 Git 历史、截图、测试产物和作者邮箱。当前的工作树检查不覆盖历史提交。
- 公开仓库、上传附件、签名和外部发布均需单独安排。此流程不创建远程仓库、推送或发起公开发布。
