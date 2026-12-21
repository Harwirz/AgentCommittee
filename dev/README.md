# 开发与测试

根目录只保留工程入口、应用源码、插件、现行手册和项目治理文件。开发工具与验证材料归入本目录。日常使用见[项目首页](../README.md)。

## 目录归属

| 路径 | 用途 | 版本管理 |
| --- | --- | --- |
| [tests](tests/) | 自动测试、浏览器流程和按需运行的原生探针 | Git |
| [tools](tools/) · [windows](windows/) | 依赖检查、验证、归档工具、Windows 启动器源码和资源 | Git |
| [dependencies](dependencies/) | 运行、开发、构建三组锁文件，逐层引用 | Git |
| [examples](examples/) · [lab](lab/) | 配置示例和未绑定的干净练习模板 | Git |
| [commands](commands/) · [exercises](exercises/) | 手动演练、兼容模式与旧通知入口 | Git |
| [records](records/) | 版本验收、兼容性、可复核的样例与历史说明 | Git |
| `dev/work` | 本地缓存、测试日志、截图、构建文件和源码压缩包 | 本机 |
| `dev/archive` | 历史版本、旧实验、参考快照和文件索引 | 本机 |
| 根目录 `lab` | 当前电脑上的已登记练习项目，可含个人配置和输出 | 本机 |
| 根目录 `release` | 当前便携版、Windows ZIP、校验值和发行说明 | 本机 |

程序主体在 [committee](../committee/)，适配器按客户端拆分，界面、存储和控制台分别在 `ui`、`storage`、`console`。两端可登记的清单位于 [plugins](../plugins/)。
[源码脚本](../scripts/)保留已登记客户端依赖的 `client.cmd`、`quantum.cmd` 以及维护入口。不要把插件路径改为某个测试工作区或单独复制已登记的脚本。

## 运行开发版

在 Windows x64 的项目根目录执行。项目按 CPython 3.10 和名为 `Quantum` 的 Conda 环境验证。已有该环境时直接激活。全新电脑可先执行 `conda create -n Quantum python=3.10 pip tk`。

```powershell
conda activate Quantum
.\scripts\Install.cmd
.\dev\Test.cmd
.\AgentCommittee.cmd
```

`Install.cmd` 安装开发依赖并运行 `pip check`。`Test.cmd` 执行静态检查和自动测试。浏览器测试需要 Chrome、Edge 或 Playwright Chromium，也可以设置 `COMMITTEE_BROWSER` 指向本机浏览器。测试使用独立数据和临时用户目录。

源码入口会尝试激活已安装的 Quantum。多套 Conda 共存时，建议先从目标环境激活后再运行。正常使用便携版无需 Conda、MinGW 或源码。

## 分项验证

```powershell
python -m pytest dev/tests/test_windows.py dev/tests/test_release.py -q
python -m pytest -m browser -q
python -m dev.tools.release --evidence
python -m dev.tools.release
```

第三条只输出新模拟材料到 `dev/work/simulation`。最后一条在 `dev/work/packages` 生成源码包，检查相对链接和凭据特征。更换依赖时先调整 `pyproject.toml` 并验证环境，再用 `python -m dev.tools.lock` 刷新三份锁文件，核对差异。完整打包见[发布流程](../docs/releasing.md)。

## 练习与历史复查

- 新工作区需要演练时，在根目录执行 `python -m dev.tools.prepare_lab`。只在 `lab` 尚不存在时创建副本，避免在可提交的模板里登记个人项目。创建副本不会改动客户端设置。使用前读[演练说明](lab/README.md)。
- 旧入口迁移到 `dev/commands`，包括 `Demo.cmd`、`Access.cmd`、`Review.cmd` 和 `Sidecar.cmd`。`scripts/Connect.cmd`、`Start.cmd`、`Stop.cmd` 仅供源码维护。日常安装和启动使用统一入口。
- [早期联调](records/native-v0.1.md)与[旧运维说明](records/operations-v0.1.md)保留旧菜单的含义。真实发信、变更个人配置、更新绑定和取消投递需要组长明确授权。
- 本机历史索引在 `dev/archive/README.md`。`inventory.csv` 逐文件保留旧位置、实际修改时间、字节数和 SHA-256。`python -m dev.tools.archive_index` 先复算首批归档再刷新索引。目录日期按归档对象分组，嵌套文件以清单时间为准。
- 仅持有原始两轮练习产物的电脑可用 `python -m dev.tools.recheck` 复查。命令优先检查本地 `lab/output`，缺失时才寻找唯一归档副本。仅执行与验收报告摘要相符的文件，归档缺失时会提示。
