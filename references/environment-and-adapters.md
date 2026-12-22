# 环境、预检、适配器与剪映兼容

## 本机配置：`.env` 单一入口

本机工具路径与项目凭据统一写入本地 `.env`，模板见根目录 `.env.example`；`.env` 已被 `.gitignore` 排除，不得提交。优先级为：**进程环境变量 > 配置文件 > 系统标准路径/PATH 自动探测**。如需把配置文件放到别处，在启动命令前用进程环境变量设置 `DV_ENV_FILE`（相对路径按 Skill 根目录解析）。

- 本机工具变量：`DV_FFMPEG`、`DV_CHROME`、`DV_OBS`、`DV_JIANYING`、`DV_JIANYING_DRAFTS`。未配置时只探测标准安装位置和 `PATH`，不再包含任何个人盘符路径。
- 项目凭据：在 `project.yaml` 写 `${ENV:变量名}`，运行时从进程环境或本地 `.env` 读取；不要把真实值写进项目书、脚本、日志或交付物。
- `preflight` 只报告 `.env` 路径、是否加载和变量数量，不回显变量值。

## 缺少环境时必须报告什么

先在 Skill 根目录运行：

```powershell
.\dv.cmd preflight <项目> --list-voices --save
```

`.\dv.cmd contract --json` 可查看由代码与测试维护的机器契约（Python/依赖版本门槛、环境变量、红线、外部 Skill 登记边界）；它用于查阅约束，不能替代当前机器上的真实 `preflight`。

预检非零即环境未就绪。把报告中的“缺少项、原因、配置方法”完整交给用户，不要擅自安装软件、改系统路径或把“应该能用”当作通过：

- **Python 依赖**：运行 Skill 下的 `scripts\bootstrap.ps1`，只在 Skill 目录创建隔离 `.venv`。
- **FFmpeg**：`scripts\bootstrap.ps1` 安装固定版本的 `imageio-ffmpeg`，由它自动提供可执行文件。也可在 `.env` 设置 `DV_FFMPEG`，或放置本地 `assets/tools/ffmpeg.exe`（不纳入仓库）。
- **Chrome/Edge**：安装官方 Chrome 或 Edge，或在 `.env` 设置 `DV_CHROME` 指向浏览器可执行文件。只使用本机浏览器，不要求下载专用 Chromium。
- **OBS**：访问 <https://obsproject.com/download> 安装，或在 `.env` 设置 `DV_OBS`。不同版本配置字段可能不同，必须按环境内生成结果与实机试录验证。
- **剪映专业版**：安装 Windows 剪映专业版，或在 `.env` 设置 `DV_JIANYING`。版本变化后要重新做首次打开、播放、保存验证。
- **剪映系统字体 / Windows 中文字体**：母版 T1/H1/T2/H3/T3 沿用剪映自带的系统字体 `Resources/Font/SystemFont/zh-hans.ttf`，只有缺失时才回退到 Windows 微软雅黑 `msyh.ttc`。两者由剪映或 Windows 提供，Skill 不安装、不替换；随 Skill 保留的 Noto Sans CJK 仅作参考资产，不用于母版样式。
- **剪映文本预设（只读）**：用户 `00_母版草稿` 与原生 `Text_V2` 预设是母版基准，不得覆盖、重装或改写；`.\dv.cmd presets --install` 会被门控拒绝。`.\dv.cmd presets` 只在 Skill 内生成 T1/H1/T2/H3/T3 预设资产副本（用于核对与分发），不会写入剪映；其中 T1、T2（二级标题）与 T3 锁定用户母版，H1 与 H3 是按同一母版字体/配色语言新增的 Skill 预设。
- **中文 Windows TTS**：打开“设置 → 时间和语言 → 语音 → 添加语音”，安装“中文（简体）”，再重新运行 preflight；脚本不自动跳设置页、不下载系统包。

预检报告还包含两类**非阻断提示**：

- `auth_expected=true` 导致的“登录后复核”：预检未登录，正文/主题核对延后到真实 take。
- 草稿文本样式直接写入锁定母版快照，不依赖安装剪映文本预设；如用户原生预设或母版漂移，会由母版一致性门控阻断。

## 预检语义与 `auth_expected`

浏览器/自动路线会真实打开 `environment.app_url`，且明确 `ignore_https_errors=False`：

- 默认永远检查 DNS/网络连接、重定向后的页面可达性、HTTPS 信任链、HTTP 状态和禁止的错误；证书错误必须修复。唯一的显式例外是项目填写 `environment.tls_spki_sha256`：仅对该确切 HTTPS origin 使用叶证书 SPKI 公钥固定，并在预检与每次录制前复核指纹和有效期；不自动接受其他 origin，也不设置全局 `--ignore-certificate-errors`。
- `auth_expected: false`（默认）时，任何 HTTP 4xx/5xx、空正文、`forbidden_text` 命中、缺少 `app_ready_text`、或主题与参考明显冲突都会让预检失败。
- `auth_expected: true` 时，预检允许 401/403 或跳转登录页作为“尚未登录”的正常状态，仍拒绝其他 4xx/5xx、网络失败和证书错误。此时返回 `auth_deferred: true` 并给出非阻断提示，说明登录后的主题、主体文字、`forbidden_text` 和 `must_show` 将在真实 take 中强制检查。
- 是否登录不能靠“页面是 200”判断；`auth_expected` 应由用户确认入口确实会进入登录流。登录后的录制步骤应立即写入明确操作并设置 `app_ready_text`，避免登录页恰好也通过。

预检不写凭据、不登录、不创建持久会话；预检截图只用于主题比较，不进入成片。

## 后台浏览器与登录态

默认由 Playwright 驱动本机无头 Chrome/Edge：

- 固定 1920×1080 视口、DPR 1、`zh-CN`、`Asia/Shanghai`，无头运行，不采集显示器、桌面声音、麦克风或游戏声音。
- `pageerror` 事件会被记录；只要录制期间出现未捕获页面脚本错误，`_validate_result` 直接判为产品 Bug，不得忽略后交付。
- 每次 `screenshot`/`capture` 都检查当前截图视口内的文本节点是否与视口相交，不把页面滚动范围外或 `display:none`/`visibility:hidden` 的文字当作已展示。`must_show`、`forbidden_text` 和 `app_ready_text` 都按此可见文本判断；被弹层遮挡或被祖先裁剪等视觉遮挡仍需人工通看确认。
- 登录步骤位于录制步骤之前，密码/令牌在运行时通过 `${ENV:变量名}` 从进程环境或本地 `.env` 读取，不进入项目、日志或字幕。
- 推荐每个业务场景使用独立 `session.name`（如标准方案、变更方案各一个），或直接用缺省 `isolated`。`persist` 会在 take 全部通过后原子保存 `.demo-video/sessions/<name>.json`；`reuse` 缺少文件时在启动浏览器前阻断。详见 [项目填写](project-authoring.md)。

### 错误分类

- 打开页面超时、HTTP 5xx、429、浏览器启动阶段网络/目标页瞬态错误：`TransientInfraError`，自动最多重试 2 次，每次独立 take。
- HTTPS 证书/TLS 错误、批准 URL 返回普通 4xx、主题/登录主体不符、`forbidden_text`：`EnvironmentDriftError`，立即暂停为 `blocked_environment`。
- 使用 `tls_spki_sha256` 时，指纹缺失/不匹配、证书过期、连接失败或重定向到其他 origin，同样按环境漂移阻断。
- 必看内容缺失、操作后页面与批准脚本不同、非 `goto` 步骤超时：`ScenarioMismatchError`，停止为 `revision_required`，不改稿、不抽卡。
- 页面脚本错误、状态互相矛盾、工具失败：`ProductBugError`，停止为 `blocked_product_bug`，保留截图与 traceback 等用户修复。

## 项目适配器与统一媒体门控

`project.script` 用于内置 `browser.steps` 无法覆盖的连续动作或站点逻辑。脚本必须位于项目 `adapters/`，返回统一结构；脚本路径、函数名、返回字段、项目内路径限制和依赖哈希见 [项目填写](project-authoring.md)。

不论来自 `browser.steps`、`project.script`、`file.manual` 还是测试 fixture，所有栅格素材都进入同一门控：

- 图片必须可解码且为 1920×1080。
- 视频必须为 H.264、`yuv420p`、1920×1080、30fps、CFR、Rec.709 `tv`、旋转 0°、单视频流、至少 0.5 秒；VFR 会被检测并阻断。
- 媒体文件记录字节数和 SHA-256；渲染前和自动验收时重算，发现素材缺失或被替换立即阻断，不能把改动后的素材悄悄合成进成片。
- `file.manual` 跳过机器文本观察，但媒体规格、主题抽查、哈希与人工清单仍然生效。

## OBS 跨设备生成与实机边界

OBS 的显示器设备 ID 与每台机器相关，不能复制别人的 Scene JSON。每台电脑执行：

1. `.\dv.cmd obs-setup <输出目录> --list-monitors`
2. 需要内置屏或指定外接屏时按序号传 `--monitor N`；省略时选系统主显示器。
3. 程序按显示器真实分辨率与位置生成缩放/留边、Profile、Scene 和启动参数，并写入 `obs_setup.json`。
4. 确认 OBS 已关闭后，才可加 `--apply`。脚本检测到 `obs64` 运行会拒绝，不会强制结束。应用时若存在同名 `Team_Demo_1080p30` Profile 或 Scene Collection，会分别创建带时间戳的备份，再写入新文件。

生成 Profile 的关键参数：1920×1080、30fps、NV12、Rec.709 Partial、x264 CRF 17/veryfast、MKV（AutoRemux 到 MP4）、只录 1 条音轨、不创建任何音频源，`RecRBSize=512`、`RecSplitFileTime=15`。Scene 只包含一个 `monitor_capture` 和一个 scene，不添加桌面/麦克风源，也不使用会与 Chrome 全屏冲突的 F11。

清晰边界：

- `obs-setup` 只生成并（显式 `--apply` 时）安装配置文件，**不会启动 OBS 或验证 OBS 界面能正常加载**。
- 实际启动后必须在 OBS 预览中确认只有目标显示器、输出为 1920×1080/30fps/局部范围/无活动音频，并试录至少 5 秒。
- 首次在某台机器或某版 OBS 上验证通过前，不得声称该机器已实机验证。录制原始素材交给 `file.manual` 前，建议用 OBS 自带 AutoRemux 或人工确认已生成 MP4；即使素材保留原始音轨，合成时也会丢弃，但规格仍须符合统一门控。

## 外部 Skill/工具与依赖边界

- 核心 Skill 运行时只依赖本页列出的本机环境与随 Skill 分发的组件；没有打包任何外部 Skill 仓库，也不会自动安装、自动联网或上传素材。`dv contract --json` 中的 `external_skills.policy.runtime_dependency` 固定为 `false`。
- [外部 Skill 与工具](external-skills.md) 和 `assets/research/external-skills.json` 中的公开项目是参考资料与可选工具。只有用户明确要求时才使用；在独立临时工作区运行，先核对当前 commit、许可、脚本与依赖，不把项目凭据、Cookie 或未公开业务数据交给第三方/云端服务。
- 外部工具若自带浏览器配置或录制舞台，必须保持干净 profile，避免自动化控制条、恢复页面气泡、系统通知或无关窗口入镜；外部生成的成片或带缩放/光标/字幕的录屏不得冒充干净 V1 或真实 take。
- 外部草稿服务、云端渲染或上传接口可能涉及外部依赖、数据出境或费用，必须显式披露并取得授权；不得借外部工具绕过剪映会员/授权、加密草稿或写根索引的限制。
- 外部只读 QC/审片结果只作为人工复核线索，不写入冻结版本，也不能替代 `verify`、人工通看或剪映实机保存。若要把外部产出纳入正式项目，按 [项目填写](project-authoring.md) 更新来源与配置，重新审批并 `freeze` 新版本后重跑受影响阶段。

## 剪映兼容、预设与草稿迁移

Skill 不通过 GUI 自动操作剪映，也不绕过会员或授权：

- 草稿由 `draft` 直接在最终草稿根目录生成，默认避免覆盖，媒体全部复制到该草稿的 `Resources`，并生成 `demo_video_draft_manifest.json`。默认根目录优先取 `.env` 的 `DV_JIANYING_DRAFTS`，其次使用标准本地草稿目录，最后回退到 `~/Videos/demo-video-projects`；也可用 `--draft-root` 显式指定。
- T1/H1/T2/H3/T3 文本样式由 `tokens.json` 与锁定母版快照 `assets/styles/jianying-master.json` 共同写入草稿，同时回填剪映 `type=text` 素材的字体、字号、颜色和文本框字段；标题轨 T2 可按 `level` 使用 H1（一级，顶部居中锚点 `(960,30)`）、T2 章节（二级，左上锚点 `(22,93)`）、H3（三级，左上锚点 `(48,188)`）。本机剪映原生预设只读，不覆盖、不安装。V2 默认只生成透明重点框 PNG（按每段真实坐标动态生成），不依赖剪映组合预设；全屏再取景默认关闭，只有项目顶层显式 `reframe_enabled: true` 才允许，单段倍率 1.1–1.25、时长 ≤4 秒、每段最多 1 个、项目覆盖 ≤25%，且必须提供 `reframe_context_rect` 并保证裁切后仍完整可见；输入框、登录框等首屏区域禁止全屏再取景。
- 草稿结构在生成后自动检查：六条标准轨道存在、类型正确、精确片段数匹配（T2 数量等于显式 `titles` 条目数，缺省为 1）、所有素材在草稿目录内且存在、V1 使用干净底轨且哈希匹配；逐字段核对 T1/T2/T3 草稿 JSON（T2 按冻结顺序分别核对各标题级别）并用母版封面做视觉基准校验，任何偏差直接阻断。零再取景项目还要求 V2 只含透明 PNG，出现任何 `.mp4` 或 `reframe` 文件即失败。母版草稿与用户原生预设只读，自动测试不得修改它们。
- **真实剪映打开、播放、保存**是人工实机门控。程序能解析明文 JSON 不等于剪映一定能加载；不同剪映版本和设备必须实机确认。
- 剪映首次保存后可能把 `draft_content.json` 变成密文。这是正常现象；此时 `verify` 会沿用生成时 manifest 做轨道/资源复核（`structure_recheck: manifest_only`），绝不尝试解密、修改密文或写根索引。后续仍由剪映打开、导出。
- **不要移动已加密草稿后只重连部分媒体**。移动会导致相对/绝对资源引用与加密正文内的路径脱节，常见表现是“画面有、音频或 V1 媒体丢失”。正确做法：保留旧草稿，在最终位置重新运行 `.\dv.cmd draft <项目> --draft-root <最终根目录>`，确认新 manifest 全部素材在线，再让剪映打开新草稿并重做验收。
- 需要本机剪映音色时，按 [制作规范](production-standard.md) 的“剪映音色”流程：先人工替换并保存，再 `native-voice-confirm`；若程序化 MP4 仍是默认 Windows TTS，则交付清单明确标为预览，终版从剪映导出并禁用 T3。不得把未替换的程序化 MP4 说成剪映音色终版。
