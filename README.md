# MAD方舟日常托管（MaaAutomatesDailies）

**MAD方舟日常托管（MaaAutomatesDailies）** 是一个 Windows 上的《明日方舟》国服日常托管工具。启动后，它会自动检查 MAA 和游戏更新，启动指定的 MuMu 模拟器，调用 MaaCore 跑完日常，再关闭模拟器。定时执行由 Windows 任务计划程序负责。

- **国内直连官网（推荐）：[https://mad.kalts.it](https://mad.kalts.it)**（国内直连下载 · 界面预览 · 免登录问题反馈）
- **GitHub Releases 备选下载**：[直接下载 Windows x64 安装程序（EXE）](https://github.com/JohnSmith-dink/MaaAutomatesDailies/releases/latest/download/MaaAutomatesDailies-windows-x64.exe) · [所有发布版本](https://github.com/JohnSmith-dink/MaaAutomatesDailies/releases/latest)

![MAD方舟日常托管主界面](docs/screenshot-home.png)

## Windows 版

前往 **[https://mad.kalts.it](https://mad.kalts.it)**（国内直连）或 [GitHub Releases](https://github.com/JohnSmith-dink/MaaAutomatesDailies/releases/latest) 下载 `MaaAutomatesDailies-windows-x64.exe`。适用于 64 位 Windows 10 / 11，内含 Python 运行环境与零额外依赖的原生 WPF 界面。

1. 双击下载的 `MaaAutomatesDailies-windows-x64.exe`。安装完成后会自动打开启动器，并在桌面和开始菜单创建 **MAD方舟日常托管** 快捷方式（手动删掉桌面快捷方式的话，下次更新会重新创建）。
2. 第一次打开会进入对话式的首次设置：启动器同时检查 MAA、MuMu 和游戏，缺的自己下载；接着让你选模拟器、把分辨率改成 `1920×1080`、在模拟器里登录，最后问两个问题——什么时候自动运行（默认 **「开机后自动运行」**：开机 5 分钟后执行，长期不关机则每天 **12:30** 补跑；也可以选每天固定时间或不自动运行）、理智拿来刷什么。
3. 设好后可以马上清一次日常。当天已经完成的日常会自动跳过。

首次使用时，启动器按本机情况继续：

| 本机情况 | 需要你做什么 |
| --- | --- |
| 已有 MAA、MuMu，只有一个模拟器且游戏已登录 | 跟着对话回答两个问题即可。以后电脑开机登录或到点会自动执行。 |
| 缺少 MAA 或 MuMu | MAA 会优先从国内镜像（验签校验，异常自动回退 GitHub 官方源）下载并安装到 `%LOCALAPPDATA%\MAA-Daily\components\MAA`；电脑上已有的 MAA 版本太旧时也会另装一份到这里，原来那份不动。缺少 MuMu 时，在弹出的网易官方向导中完成安装，明日方舟安装包会同时开始下载。检测到 MuMu 就绪后会自动继续。 |
| 有多个模拟器 | 对话里会列出各个模拟器的名称、是否在运行、有没有装明日方舟，点选你平时用的那个，以后会记住。 |
| 模拟器分辨率不是 1920×1080 | 模拟器没开时直接改；开着时会先问你，因为改完要重启模拟器（不影响游戏数据）。 |
| 模拟器中还没有登录官服游戏 | 启动器会自动下载安装官服 APK 并打开模拟器和游戏；在模拟器里登录后，公告和签到由 MAA 关掉，进到首页会自动继续（也可点「我登录好了」立即检测）。 |

### 主界面

设好之后，启动器是一个带左侧菜单的窗口：

| 页面 | 内容 |
| --- | --- |
| 首页 | 今天的日常状态和 **「立即清日常」**；运行中显示每一步的进度，自己点开始的可以 **「停止」**；出错时显示原因和处理办法。下面是常用操作（刷 1-7 用完理智、只领奖励、按上次的设置一键打集成战略）、日常会做什么和最近 7 天。左侧菜单下方和运行进度里都能打开模拟器窗口。最下面是助手（见下）。 |
| 日常 | 自动运行方式；每项日常单独开关，并可调整无人机用在哪里、公招次数、信用商店买不买、领不领邮件、刷图目标和临期理智药。改完马上保存，只有每天的时间和唤醒要点「保存时间」。 |
| 刷图 | 选关卡和次数现在就刷，也可以 **「设为日常的刷图目标」**。要用普通理智药或源石时，开始前会再确认一次。 |
| 集成战略 | 选主题（傀影到黑流树海）和玩法（刷等级、刷源石锭、凹开局）、局数，按 MAA 默认分队和阵容自动打，打满局数就停，最长跑 12 小时。 |
| 生息演算 | 在「沙洲遗闻」刷点数：进出关卡或做道具，选 1、2 或 4 小时，到时间自动停。 |
| 记录 | 最近 7 天每天的结果和详细记录，可以打开日志目录、导出诊断包。 |
| 设置 | 模拟器、游戏、MAA、启动器的状态；「高级」里可以改目录、换模拟器、看运行日志、停止自动运行。 |

### 助手

首页最下面可以直接打字，比如“帮我清日常”“刷1-7用完理智”“吃2瓶药刷CE-6”“领一下奖励”“打5局萨卡兹刷源石锭”“刷2小时生息演算”“今天日常做完了吗”“停”。

- 常用说法在本机按规则理解，不联网。没听懂的才会发到 `mad.kalts.it`，交给云端模型理解（见[隐私与联网](#隐私与联网)）。不收费，但每天有次数上限；连不上或次数用完时，常用说法照样能用。
- 集成战略、生息演算没说的设置，按上次在对应页面里的选择来。
- 要用理智药或源石时，会先在对话里问你，点「确定」或回“好”才会用。
- 说“不要清日常”就不会动；说了以后的时间、像在提问，或句子里有没听懂的话时，会先问一句再开始。
- 也可以问安装、连接和报错的问题，比如“模拟器连不上怎么办”“日志在哪”。常见问题有写好的答案，都来自本页和随包附带的 MAA 文档，并写明出处；没把握时列出最接近的几条让你回数字选，查不到就直说。这些都在本机完成。
- 可以一句话连着做几件事，比如“先领奖励，再刷1-7用完理智”“清完日常打3局萨卡兹”“CE-6和LS-6各刷3次”，一次最多 6 步。前一步做完才开始下一步；哪一步没做完、被停下或没能开始，后面的都不再做，助手会列出每一步的实际结果。其中有要用理智药或源石的，开始第一步之前就一起问。中途想取消后面的，说“后面的不做了”。
- 开始的任务和按钮开始的一样：首页显示进度、可以停止，结束后助手会说一声。

### 默认刷理智策略与资源安全

在「日常」页点「刷理智」旁的 **「设置」** 即可随时调整理智作战目标：

- **上次作战（默认）**：接着刷游戏里最近打过的关卡（含当期活动关）；若关卡不可用或活动已关服，自动回退刷 `1-7`。
- **龙门币 / 经验**：按北京时间 04:00 换日后的星期自动轮换——周二/四/六/日刷龙门币 `CE-6`（不可用依次回退 `LS-6` → `1-7`），周一/三/五刷作战记录 `LS-6`（不可用回退 `1-7`）。
- **固定 1-7**：消耗当前理智重复刷主线 `1-7`（适合攒固源岩）。
- **固定某一关**：在「刷图」页选好关卡后点「设为日常的刷图目标」；关卡没开放的日子回退刷 `1-7`。
- **48 小时临期理智药（默认关闭）**：勾选后自动吃掉 48 小时内快过期的理智药（`medicine_expire_days = 2`）。**所有内置方案均强制绝不碎源石（`stone = 0`）、绝不消耗普通非临期理智药（`medicine = 0`）。**
- **老用户自定义配置零破坏**：如果你此前手动修改过 `daily_tasks.json` 中的 `Fight` 参数，启动器会自动识别为「自定义」模式并原样保留，直到你在界面中主动点选内置方案保存。

若全部目标及回退关卡均尚未解锁或还不能代理指挥，会自动跳过作战并完成其余日常，首页会写明原因，最近 7 天里那天会标 `!`。遇到问题时，首页会直接展示中文原因、处理建议、一键 **「导出诊断包」**（脱敏打包至桌面，不会自动上传）以及 **「问题反馈」** 入口（直达 [https://mad.kalts.it/#feedback](https://mad.kalts.it/#feedback)）。「设置 › 高级」里可以手动选择目录、换模拟器、看运行日志或打开日志目录。

空闲时点 **×** 即可退出。检测、下载或日常执行期间点 **×**，会先弹窗问你要不要中断；按 Esc 或点「继续运行」就接着跑。计划任务由 Windows 独立管理，关闭启动器后仍会按已设置的方式自动执行。

安装版的程序目录是 `%LOCALAPPDATA%\Programs\MaaAutomatesDailies`。任务清单在程序目录下的 `app\daily_tasks.json`，本机路径、定时与刷图设置保存在 `app\config.local.json`。重装会保留这两个文件。

### 启动器自动更新

安装版会在打开窗口时后台检查最新正式版（国内镜像优先，异常自动回退 GitHub 官方源）。保持窗口打开时，每 12 小时再查一次。使用安装版登记的计划任务也会在本次日常结束后检查，平时可以一直关着启动器。网络或校验失败时会继续使用当前版本。国内镜像超过两天没更新时，会先问 GitHub。安装中断会记录到日志，后续检查会重试。

发现新版后，程序会核对离线公钥验签后的清单与安装包大小、SHA-256，再静默覆盖安装。日常运行中、等待登录、修改设置或有未保存修改时会等候。空闲窗口更新后会自动重开。如果你自己关闭了窗口，或由后台计划触发更新，更新后窗口会保持关闭。原配置和计划方式会完整保留。更新记录位于 `%LOCALAPPDATA%\MAA-Daily\launcher-updates\update.log`。

从旧版本升级，只需覆盖安装新版即可。需要便携版时，可以在 [https://mad.kalts.it](https://mad.kalts.it) 或 [GitHub Releases](https://github.com/JohnSmith-dink/MaaAutomatesDailies/releases/latest) 下载以 `windows-x64.zip` 结尾的压缩包，完整解压后打开 `MaaAutomatesDailies.exe`。从旧便携版换到安装版时，可先关闭启动器，将旧目录中的 `app\config.local.json` 和自定义的 `app\daily_tasks.json` 复制到安装版的对应位置，再打开新版，在「日常」页重新点一次自动运行方式，即可将 Windows 计划任务切换到新位置。

从源码版迁移时，这两个 JSON 文件在原仓库根目录。迁移计划时，程序会核对旧任务的所有者、项目文件和启动命令。如果旧目录已被删除，请先在 Windows 任务计划程序中确认旧任务属于本项目，再手动移除并重新注册。

## 从源码运行

准备一台已登录 Windows 的 x64 电脑，安装 **64 位 CPython 3.10 或更高的 3.x 版本**、MuMu 模拟器和 Windows x64 版 MAA。以下命令使用已实测的 Python 3.13。MuMu 的安装目录需要包含 `mumu-cli.exe` 和 `adb.exe`。脚本使用 Python 标准库、Windows 自带的 `curl.exe` 和 MAA 安装包里的 Python 接口。[MAA 下载](https://github.com/MaaAssistantArknights/MaaAssistantArknights/releases/latest) · [MuMu 官网](https://mumu.163.com/)

脚本支持**鹰角官服安卓客户端**，会在目标实例缺少游戏时下载安装。把模拟器设为横屏 16:9，推荐 **1920×1080**。运行日常时请退出 MAA 桌面程序，让脚本独占该实例。[明日方舟官方下载](https://ak.hypergryph.com/download)

### 1. 填写本机路径

在 PowerShell 中执行。

```powershell
git clone https://github.com/JohnSmith-dink/MaaAutomatesDailies.git
cd MaaAutomatesDailies
Copy-Item config.example.json config.local.json
notepad config.local.json
```

| 字段 | 填什么 |
| --- | --- |
| `maa_dir` | 已解压的 MAA 目录，里面应能看到 `MAA.exe`、`MaaCore.dll` 和 `Python` 文件夹。更新时需要能写入该目录及其上一级。 |
| `mumu_dir` | 同时包含 `mumu-cli.exe` 和 `adb.exe` 的目录，通常名为 `nx_main`。 |
| `instance` | MuMu 多开实例的数字编号。用下面的命令列出所有实例，按名称找到目标编号。 |
| `daily_time` | 可选。Windows 本地时间，使用 24 小时制字符串，例如 `"08:05"` 或 `"21:45"`。旧配置没有此项时使用 `"12:30"`。 |
| `fight_plan` | 可选。`"last"`（上次作战，默认）、`"resource"`（龙门币/经验轮换）、`"1-7"`（固定 1-7）、`"stage"`（「刷图」页设的关卡）或 `"custom"`（沿用 `daily_tasks.json`）。 |
| `use_expiring_medicine` | 可选。布尔值，默认 `false`；设为 `true` 时自动吃掉 48 小时内快过期的理智药（绝不动普通理智药与源石）。 |

```powershell
$config = Get-Content -Raw -Encoding UTF8 .\config.local.json | ConvertFrom-Json
& (Join-Path $config.mumu_dir 'mumu-cli.exe') info -v all
```

### 2. 检查配置，跑第一遍

```powershell
py -3.13 .\run_daily.py --check
py -3.13 .\run_daily.py
```

第一条会联网查询版本、启动 MuMu，并用本机的 MaaCore 校验任务参数；模拟器会留在运行状态。第二条会应用更新并执行日常。首次大版本更新可能需要下载完整 APK 和游戏内资源。若游戏要求重新登录，请在 MuMu 里完成验证，进入首页后再运行第二条。

### 3. 每天自动运行

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\register-task.ps1
Get-ScheduledTaskInfo -TaskName MAA-Arknights-Daily
```

脚本读取 `config.local.json` 中的 `daily_time`。修改配置后，再运行一次注册命令即可更新时间。也可以在命令中直接指定时间，覆盖本次注册使用的配置值，例如每天 21:45 执行。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\register-task.ps1 -DailyTime '21:45'
```

`-DailyTime` 只影响 Windows 计划任务，不会改写 JSON。时间格式为 `HH:mm`，范围从 `00:00` 到 `23:59`，小时和分钟各占两位。任务跟随 Windows 本地时钟。电脑需要开机，设置任务的 Windows 用户需要保持登录。任务启用了错过后补跑，失败时每隔 15 分钟重试一次，最多两次。手动触发可用 `Start-ScheduledTask -TaskName MAA-Arknights-Daily`，暂停定时可用 `Disable-ScheduledTask -TaskName MAA-Arknights-Daily`。

注册前可在脚本命令末尾加上 `-WhatIf` 预览时间、解释器和工作目录。安装了多套 Python 时，可以用 `-PythonPath 'C:\Tools\Python313\python.exe'` 指定其中一套。

## 默认会做什么

| 顺序 | 行为 |
| --- | --- |
| 更新与唤醒 | 优先通过国内镜像（验签校验，异常自动回退 GitHub 官方源）检查 MAA 稳定版、识别资源和任务补丁，校验 SHA-256。再向鹰角查询游戏版本，必要时覆盖安装官方 APK，由游戏完成热更新。 |
| 公开招募 | 最多招募 4 次（可在「日常」页改成 1 次），自动确认三星和四星，保留支援机械、资深和高级资深标签，不使用加急许可。 |
| 基建 | 收取产出并换班，无人机默认用于贸易站订单（可改成制造站或不用）。 |
| 理智作战 | 默认按「上次作战」刷最近打过的关卡（含活动关），战前不可用时自动回退刷 `1-7`；可在「日常」页切换为龙门币/经验本星期轮换、固定 `1-7` 或「刷图」页选的关卡，并可选开启 48 小时临期理智药。内置方案绝不碎源石或消耗普通理智药。 |
| 信用与领奖 | 访问好友，领取信用并购物，优先招聘许可；最后领取每日和每周任务奖励。 |
| 收尾 | 核对游戏内资源版本，记录结果，退出 MAA 工作进程并关闭目标实例。有其他实例运行时保留 MuMu 启动器。 |

每一项都可以在「日常」页单独关掉。如需更细粒度定制，也可直接编辑 [daily_tasks.json](daily_tasks.json)（例如调整公招次数 `Recruit.times` 或自定义作战参数）。脚本按这个文件里的顺序执行任务，和 MAA 桌面界面的勾选项相互独立。同一天修改刷图方案后再次运行，会自动保留当天已完成的其他日常任务并按新配置重试未完成的作战。[MAA 任务参数说明](https://docs.maa.plus/zh-cn/protocol/integration.html)

## 运行记录与续跑

首页的 **「最近 7 天」** 和「记录」页显示当前 MuMu 实例每天的结果；「记录」页的「详细记录」可查看最近七个游戏日的启动、任务进度、失败原因、完成与关停时间，窗口每 5 秒刷新。没有记录的日期会标为「暂无运行记录」。

MuMu 冷启动时可能暂时查不到刚启动的实例。启动器会等待实例就绪。在日常中遇到启动超时、连接中断或持续截不到画面，会尝试重启目标实例一次。恢复作业读取当天进度，并在连接故障后改用 ADB 触控。仍失败时保留记录并发出通知。GitHub 版本接口限流时，程序改从国内镜像或 MAA 官方稳定版清单和 GitHub 发布页核对版本和校验值。

Windows 会在电脑恢复可用后补跑错过的计划。如果要在睡眠中准点运行，可在「日常」页切换为「每天固定时间」，打开「电脑睡着时叫醒它」后点「保存时间」。实际唤醒取决于硬件和接电、电池各自的电源策略；再次从启动器调整时间会保留这个选项。

### 失败时的 Windows 通知

Windows 安装版需要你登录或验证账号时，**点一下登录提醒**。提醒会直接打开当时运行日常的 MuMu 实例和《明日方舟》。在游戏里完成验证，收起签到或公告弹窗，停在能看到「终端」入口的游戏首页即可。程序连续两次识别到首页后，会自动接着跑当天剩余任务。启动器可以一直关着。

实例和游戏打开后，程序最多等 30 分钟。如果已经在首页却一直没有续跑，可切换到游戏的日间主题，让 MAA 的首页和终端模板都能匹配。超时会保留模拟器并再发一条登录提醒，方便有空时接着处理。提醒跟随原实例，在北京时间次日 04:00 换游戏日、当天日常完成或安装路径和任务配置改变后失效。关闭了 Windows 通知时，可以在对应实例中登录，再到启动器首页点「去登录」，会接着跑剩下的任务。

其他失败提醒会标出具体环节。例如作战失败时会提示检查代理指挥，点这类提醒会打开启动器。

顺利完成、当天已经跑完、已有另一轮正在运行都不会发提醒。对同一实例、同一游戏日和同一失败环节，自动重试不会重复弹窗。如果重试成功，程序会从通知中心移除之前的提醒。通知遵循 Windows「设置 → 系统 → 通知」中 MaaAutomatesDailies 的设置；启用「请勿打扰」时，可在通知中心查看。

### 日志与进度

日志和状态保存在当前 Windows 用户的 `%LOCALAPPDATA%\MAA-Daily` 下。官服游戏日以**北京时间 04:00** 为界。

| 位置 | 用途 |
| --- | --- |
| `logs\<游戏日>.log` | 查看版本、任务进度和具体报错。 |
| `runs\mumu-<编号>\<游戏日>\tasks.json` | 记录 MAA 已确认完成的任务。失败后再次运行会重新唤醒游戏，接着处理未完成的任务。 |
| `runs\mumu-<编号>\<游戏日>\success.json` | 确认整轮日常完成；`shutdown_finished_at` 记录关停完成时间。 |

同一游戏日再次启动，已完成的日常会自动跳过。如果只差关停，重试会补上这一步。续跑以整项任务为单位，中途退出时，正在执行的那一项可能从头再跑。每个 Windows 用户一次运行一个实例。更换账号或重建同编号实例时，应留意该编号已有的进度记录。

MAA 整包升级时，脚本会迁移 `config` 和 `data` 目录。完整的旧安装保存在安装目录旁的 `.<原目录名>.maa-daily-backup\installation`，可从中取回额外的自定义文件。

游戏操作与画面识别由 [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights) 提供，识别资源来自 [MaaResource](https://github.com/MaaAssistantArknights/MaaResource)。本仓库提供调用这些组件的脚本和任务配置。

## 构建 Windows 发布包

在安装有 Windows PowerShell 和 .NET Framework 4.x C# 编译器的 Windows 上，在仓库根目录执行以下命令。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\windows\build-release.ps1
```

脚本编译图形启动器，并自动下载固定版本的 Python 嵌入式运行环境和 Inno Setup 编译器。它会核对两个下载文件的 SHA-256，验证编译器的发布者签名，然后在临时目录运行编译器。[Python 嵌入式发行版](https://docs.python.org/3/using/windows.html#the-embeddable-package) · [Inno Setup](https://jrsoftware.org/inno-setup)

`dist\` 下会生成单文件安装程序 `MaaAutomatesDailies-windows-x64.exe`、带版本号的便携 ZIP，以及各自的 `.sha256` 文件。可以用 `Get-FileHash -Algorithm SHA256` 核对下载文件。

## Code signing policy

当前版本的 Windows 安装程序尚未签名。项目已提交 SignPath Foundation 免费开源签名申请。拟签名的文件是本项目编译的启动器和安装程序。计划由维护者 JohnSmith-dink 审查发布代码、核对公开提交与构建产物，并逐次批准签名。[Windows 发布记录](https://github.com/JohnSmith-dink/MaaAutomatesDailies/releases) · [SignPath Foundation 的签名条件](https://signpath.org/terms)

## 隐私与联网

启动器在本机保存安装路径、定时与刷图设置、所选模拟器、运行日志和任务进度，通过本机 ADB 连接控制 MuMu。你在模拟器中的游戏界面登录。启动器不会在后台向项目维护者自动发送账号凭据、日志或截图。

官服游戏启动失败时，程序可在本机读取当前游戏界面的可访问性控件，判断是否需要重新登录。原始控件内容只在内存中使用。Windows 通知使用预设的处理建议，不包含账号、验证码或原始日志。

在助手里打字时，本机规则没听懂的那句话（最多 200 字）会发到 `https://mad.kalts.it`，再由 Cloudflare Workers AI 上的模型理解。如果这次聊天里已经开始过任务，也会带上最近一个任务的名称和设置，比如关卡和次数。分步做事时，如果模型要先看一眼状态再决定，助手查到的状态文字（今天日常做没做完、定时设置、今天单独刷过的关卡）也会发过去；模型看过之后提出要做的事，要你点「确定」才会开始。使用问题优先在本机查说明回答；认不出是使用问题的话，同样按没听懂处理。启动器不会附带账号、截图、日志或其他聊天内容。请不要在对话里输入密码或验证码。助手每次分步做事会在本机 `%LOCALAPPDATA%\MAA-Daily\assistant\steps.jsonl` 留一份步骤记录，方便查错：只有做了哪些任务、设置、每步结果和停下的原因，不含你打的字和模型回的话，不上传，也不在诊断包里。为了限制每天的次数，服务器会保存由来源 IP 加盐计算出的哈希和当天次数，不保存 IP 原文。

点击登录提醒后，程序通过本机 ADB 读取该实例的当前画面，用 MAA 自带的首页模板识别游戏首页。等待期间的画面只在内存处理。账号、密码和验证码由你在游戏里输入。

检查版本和下载更新时，启动器会优先访问国内镜像站 `https://mad.kalts.it`（内置离线 RSA-4096 公钥验签清单并核对安装包 SHA-256，任意异常自动回退 GitHub 官方源），并按需访问 GitHub、MAA 资源服务和鹰角的官方服务器或 CDN；下载 MuMu 时会访问网易的下载服务。仅当你主动点击「导出诊断包」并手动在 [https://mad.kalts.it/#feedback](https://mad.kalts.it/#feedback) 提交反馈时，脱敏后的诊断包（已排除登录凭据、锁文件与临时文件）才会被上传用于排查。上述服务会收到来源 IP、请求的资源和 HTTP 请求头。游戏和模拟器自身的联网行为适用各自的隐私政策。[GitHub 隐私声明](https://docs.github.com/zh/site-policy/privacy-policies/github-general-privacy-statement) · [《明日方舟》隐私政策](https://user.hypergryph.com/protocol/plain/ak/privacy)

## 许可证

本仓库自有的代码和任务配置按 MIT 许可证发布。随包提供的 CPython 和微软运行库适用各自的许可，CPython 的许可位于 `runtime\LICENSE.txt`。[`knowledge/maa/`](knowledge/maa/NOTICE.md) 里的文档出自 MAA，按 AGPL-3.0 许可原样附带，不适用 MIT。MAA、MuMu 和《明日方舟》由各自的发布方提供。[MIT 许可证全文](LICENSE)
