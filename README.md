# IPA 更新站

[![自动更新](https://github.com/bbnotcode/ipa-source/actions/workflows/refresh.yml/badge.svg)](https://github.com/bbnotcode/ipa-source/actions/workflows/refresh.yml)

在 LiveContainer 打开「源」，点右上角的加号，粘贴下面的地址并确认。以后在「源」里刷新即可查看版本号和构建号。

```text
https://raw.githubusercontent.com/bbnotcode/ipa-source/main/apps.json
```

| App | 上游发布渠道 |
| --- | --- |
| HentaiPark | [twobirdsfly/Hentai-Park](https://github.com/twobirdsfly/Hentai-Park/releases)（含预发布版） |
| PiliPlus | [bggRGjQaUbCoE/PiliPlus](https://github.com/bggRGjQaUbCoE/PiliPlus/releases/latest) |
| AvPlay | [AvPlay 下载页](https://javrocket.top/) |
| INSAV | 暂停检查，原下载地址失效，暂不列入订阅 |
| TiebaPure | [infinityf4p/TiebaPure-iOS](https://github.com/infinityf4p/TiebaPure-iOS/releases/latest) |
| 抖多 | [81199000/DouDuo](https://github.com/81199000/DouDuo/releases/latest) |
| ReelFlow | [Ryderwe/ReelFlow-Flutter-Releases](https://github.com/Ryderwe/ReelFlow-Flutter-Releases/releases/latest) |
| 知乎-- | [huamurui/zhihu-minus-minus](https://github.com/huamurui/zhihu-minus-minus/releases/latest) |
| Opaline | [verback2308/Opaline](https://github.com/verback2308/Opaline/releases/latest) |
| Bilimusic | [AprDeci/bili-music](https://github.com/AprDeci/bili-music/releases/latest) |
| 虎扑 X（HupuX） | [bidabrain/hupuX](https://github.com/bidabrain/hupuX/releases/latest) |
| JavDB | [bdvajstudio/javdb](https://github.com/bdvajstudio/javdb/releases/latest) |
| One | [One 安装页](https://yu9191.pages.dev/) · [订阅源](https://yu9191.pages.dev/altsource.json) |

ReelFlow 跟踪 Flutter 仓库中包名为 `com.reelflow.app` 的最新正式版。1.x 用户请先保留旧应用和数据，确认新版配置可用后再考虑移除旧版。

## 更新方式

GitHub Actions 计划在北京时间每天 05:23、11:23、17:23、23:23 检查上游，实际运行时间受队列影响。也可以在 [Actions](https://github.com/bbnotcode/ipa-source/actions/workflows/refresh.yml) 里选择 **Run workflow** 手动检查。设备端何时刷新、安装由使用者决定。

默认跟踪正式版。HentaiPark 开启了 `includePrereleases`，按发布时间选择带有 IPA 的最新正式版或预发布版，预发布版会在更新说明中标出。设置 `paused: true` 的应用保留在配置中，暂停请求上游并从订阅列表隐藏。恢复时需先确认发布地址有效，再移除暂停标记。

发现新包时读取 IPA 主应用的 Info.plist，校验包名并记录版本、构建号、最低系统版本和 SHA-256。GitHub 提供文件摘要时会一并核对。版本说明取自发布说明，缺失时提供上游链接。索引保留每个 App 的最新一版，所有 IPA 下载链接均指向上游。仓库不托管安装包。

One 按安装页的规则读取订阅源中 `com.ios151.one` 的首个版本。新安装包的大小、SHA-256、包名、版本号和构建号须与订阅信息一致。

单个项目请求失败、出现多个候选 IPA 或包名变化时，保留该项目上一次成功记录，继续处理其他项目。工作流会标记失败，便于查看日志。上游文件完整性检查无法替代应用安全审查。

## 添加项目

在 [apps.config.json](apps.config.json) 的数组里添加一项，填写显示名、GitHub 仓库和主应用的真实包名。可选的 `icons` 按顺序列出仓库内 PNG 图标路径。有多种 IPA 时，用 `asset` 正则表达式匹配完整文件名，只选一个包。

```json
{
  "name": "Example",
  "repo": "owner/project",
  "bundle": "org.example.app",
  "icons": ["assets/icon.png"],
  "asset": "Example-.*-unsigned[.]ipa"
}
```

提交配置到 main 会触发检查。确认工作流成功，并在 [apps.json](apps.json) 核对新增条目的包名与版本。若 GitHub 因公共仓库长期无活动暂停计划任务，可在 Actions 页面重新启用。

本地调试需要 Python 3.9+、curl 和已登录的 GitHub CLI。运行 `python3 -m unittest -v` 做离线测试，运行 `python3 update.py` 查询上游并生成索引。
