# standard-demo-video

一个面向 Windows 的标准演示视频制作 Skill：把填写好的 `project.yaml` 变成可审阅、可重录、可验收的视频工程，并生成可直接由剪映专业版打开继续编辑的本地草稿。

核心能力：

- 固定流程与门控：`init → validate/preflight → 人工审批 → freeze → record → voice → render → draft → verify → 人工实机验收 → approve-final`
- 两条录制路线：Playwright 隔离后台录制网页，或生成 OBS 工程并由人工实机录制桌面
- 统一规格：1920×1080、30fps、CFR、H.264/yuv420p、Rec.709；字幕、三级标题、重点框、再取景、光标和审校备注分层管理
- 可编辑剪映草稿：T1/H1/T2/H3/T3 锁定母版与固定锚点样式、V1 干净底轨、V2 透明重点框/显式再取景、A1 配音和可追溯 manifest
- 自动验收：媒体规格、时间线、配音、哈希、盖印、主题、响度、母版样式逐字段与封面视觉基准、V2 再取景门控和人工验收清单
- 脱敏与可移植：本机路径和凭据统一放入被忽略的 `.env`；仓库只包含通用样例、字体、OBS/剪映模板与公开参考登记

完整执行规范见 [SKILL.md](SKILL.md)，深入规则见 [references/](references/)。

## 环境要求

- Windows 10/11 x64
- Python 3.11 或 3.12
- Google Chrome 或 Microsoft Edge（后台浏览器路线）
- OBS Studio（仅 `capture_route: obs` 时）
- 剪映专业版（生成、打开和验证本地草稿）
- 剪映系统字体 `zh-hans.ttf` 或 Windows 微软雅黑（母版 T1/H1/T2/H3/T3 默认字体，不静默回退 Noto）
- 中文 Windows TTS 语音
- Python 依赖由 `scripts/bootstrap.ps1` 安装；FFmpeg 由固定版本的 `imageio-ffmpeg` 自动提供，不再提交约 100MB 的可执行文件

## 快速开始

```powershell
git clone https://github.com/3210448723/standard-demo-video.git
cd standard-demo-video

powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1
Copy-Item .env.example .env

# 按需编辑本地 .env 后，检查机器契约与项目环境
.\dv.cmd contract --json
.\dv.cmd init demo
.\dv.cmd validate .\demo
.\dv.cmd preflight .\demo --list-voices --save
```

如缺少 Chrome、OBS、剪映、字体、语音或依赖，`preflight` 会逐项给出原因与配置方法；不会自动安装桌面软件或绕过授权。

## 本机配置：`.env`

所有本机差异只维护在一处：将 [.env.example](.env.example) 复制为 `.env`，按需填写后由所有命令自动读取。`.env` 已被 `.gitignore` 排除；同名进程环境变量始终高于 `.env`，未配置时回退到系统标准安装路径和 `PATH` 自动探测。

| 配置 | 作用 |
| --- | --- |
| `DV_FFMPEG` | 可选，覆盖 `imageio-ffmpeg` 自动提供的 FFmpeg |
| `DV_CHROME` | 可选，Chrome/Edge 可执行文件路径 |
| `DV_OBS` | 可选，`obs64.exe` 路径 |
| `DV_JIANYING` | 可选，`JianyingPro.exe` 路径 |
| `DV_JIANYING_DRAFTS` | 可选，默认草稿根目录 |
| `DV_ENV_FILE` | 仅通过进程环境设置；把本地配置文件指向其他位置（相对路径按 Skill 根目录解析） |

项目凭据同样不进入 `project.yaml`：

```dotenv
# .env（不提交）
DEMO_USERNAME=your-local-account
DEMO_PASSWORD=your-local-password
```

```yaml
# project.yaml
- action: fill
  label: 账号
  value: "${ENV:DEMO_USERNAME}"
- action: fill
  label: 密码
  value: "${ENV:DEMO_PASSWORD}"
```

运行日志、预检报告、字幕和交付物不会写出变量值；`preflight` 只显示 `.env` 路径、是否存在和加载项数量。

## 标准流程

```powershell
.\dv.cmd init <项目目录>
# 填写 project.yaml 并完成人工审阅后：
.\dv.cmd validate <项目目录>
.\dv.cmd preflight <项目目录> --list-voices --save
.\dv.cmd freeze <项目目录> --approved-by "<审阅人>"
.\dv.cmd record <项目目录>
.\dv.cmd voice <项目目录>
.\dv.cmd render <项目目录>
.\dv.cmd draft <项目目录>
.\dv.cmd verify <项目目录>
.\dv.cmd approve-final <项目目录> --by "<审阅人>"
```

预检不通过、人工未批准、产品出现业务 Bug、页面脚本错误或结果超出批准范围时，流程会阻断并保留证据，不会改稿掩盖或反复抽卡。剪映实机打开、播放、保存和导出始终是人工门控；本 Skill 不自动操作剪映 GUI，也不绕过会员或授权。

常用辅助命令：

```powershell
.\dv.cmd contract --json
.\dv.cmd obs-setup <输出目录> --list-monitors
.\dv.cmd presets
.\dv.cmd status <项目目录>
```

## 测试

```powershell
.\.venv\Scripts\python.exe -m json.tool .\assets\research\external-skills.json > $null
.\.venv\Scripts\python.exe -m compileall -q .\scripts .\tests
.\.venv\Scripts\python.exe .\tests\test_core.py
.\.venv\Scripts\python.exe .\tests\e2e_smoke.py
```

`e2e_smoke.py` 会在临时目录完成录制、配音、渲染、草稿生成、自动验收和最终交付，不会改动仓库样例。

## 目录结构

```text
standard-demo-video/
├─ SKILL.md                  # Skill 入口与门控红线
├─ README.md                 # 安装、配置与开发入口
├─ .env.example              # 脱敏配置模板（真实 .env 不入库）
├─ requirements.txt          # 固定 Python 依赖
├─ dv.cmd                    # 统一命令入口
├─ agents/                   # Skill 界面元数据
├─ assets/
│  ├─ fonts/                 # 可选的 Noto Sans CJK SC 参考资产及 OFL 许可（非母版默认字体）
│  ├─ fixtures/              # 通用脱敏烟雾测试页面
│  ├─ jianying/presets/      # T1/H1/T2/H3/T3 文本预设与封面
│  ├─ obs/                   # OBS 1080p30 Profile / Scene 模板
│  ├─ project/               # 项目书模板
│  ├─ research/              # 外部 Skill 登记表
│  ├─ styles/                # tokens.json + jianying-master.json（母版只读基准）
│  └─ THIRD_PARTY.md         # 第三方组件说明
├─ references/               # 制作、环境、验收与调研规范
├─ scripts/                  # dv.py、dvlib 与平台脚本
└─ tests/                    # 单元测试、E2E 与脱敏 fixture
```

## 安全与边界

- 不提交 `.env`、`.venv`、运行态 `.demo-video`、个人绝对路径、真实账号密码、业务数据、成片媒体或本地 FFmpeg 二进制。
- 外部公开 Skill 仅作为外链参考和按需工具，不是运行时依赖；不会自动安装、自动联网或上传素材。
- 第三方组件及许可：随 Skill 保留的参考字体 Noto Sans CJK 见 `assets/fonts/OFL.txt`（不覆盖剪映母版默认系统字体），内置剪映草稿库见 `scripts/vendor/LICENSE`，`imageio-ffmpeg` 为 BSD-2-Clause 依赖。
- 除上述第三方组件外，本仓库未额外声明首方代码的再分发许可证；如需开放复用，请在仓库中补充 `LICENSE`。
