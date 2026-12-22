---
name: standard-demo-video
description: Plan, automate, edit, and package standardized software demonstration videos on Windows using isolated browser capture or OBS, Windows TTS, FFmpeg, and editable JianyingPro drafts. Use when a recording task must follow a repeatable script, visual standard, approval gates, partial re-recording, and auditable handoff.
---

# 标准演示视频制作

仓库安装、`.env` 配置与测试说明见 [README](README.md)。

把一份填写好的项目书变成可审阅、可重录、可继续在剪映编辑的演示视频。固定规范只在 `references/` 与 `assets/styles/` 维护，项目书只填写本次内容，不再复制团队规范。

## 固定执行顺序

`init → 填写/validate/preflight → 人工审批 → freeze → record → voice → render → draft → verify → 人工通看/剪映打开保存 → approve-final`

- `verify` 必须在前置 `draft` 已存在时运行；缺少可编辑草稿会直接判为不通过。
- 只有当前活动版本、当前渲染目录、当前草稿和当前验收报告互相绑定，才允许 `approve-final`。
- `assets/styles/tokens.json` 维护画布、时间、音频、核心图形与验收阈值；`assets/styles/jianying-master.json` 是 T1/H1/T2/H3/T3 字体、字号、各级固定锚点、变换、缩放、颜色和文本框参数的唯一母版基准。`style_hash` 同时锁定两者；修改任一文件都属于版本变化，旧冻结版本会拒绝继续制作。
- 用户 `00_母版草稿` 与剪映原生 `Text_V2` 预设是只读基准：不得覆盖、重装或自行改设计；`dv presets` 只生成随 Skill 分发的资产副本，`dv presets --install` 会被门控拒绝。
- 需要机器读取时运行 `.\dv.cmd contract --json`：契约由代码、`tokens.json`、外链登记表和测试共同维护，列出固定流程、命令、环境门槛、不可变红线、外部参考与审片阈值。

## 分步门控

1. **首次安装**：在 Skill 根目录运行 `scripts/bootstrap.ps1` 建立专用 `.venv`；需要自定义工具路径或项目凭据时，复制 `.env.example` 为本地 `.env` 再填写（`.env` 已被忽略）。此后统一用 `.\dv.cmd <子命令>`，不混用系统 `python`。
2. **创建项目**：运行 `.\dv.cmd init <目录>`，由用户填写 `project.yaml`。真实网站先勘察页面，再写成 `browser.steps`；凭据只通过 `${ENV:变量名}` 引用，不写入项目书、日志或字幕。
3. **校验与预检**：反复运行 `.\dv.cmd validate <项目>` 和 `.\dv.cmd preflight <项目> --list-voices --save`。预检非零时，把报告中的缺项、原因和配置方法原样告诉用户，不自行安装软件或假装环境就绪。`auth_expected: true` 只允许把登录后的正文/主题核对延后到真实 take，绝不跳过可达性、证书、HTTP 状态和页面安全校验。
4. **人工审批**：逐项核对非空 `coverage`、`must_say`、必填的 `must_show`、`annotations`、`reframes`、`cursor`、`review_note`、路由、独立会话、版本/端口和音色。全屏再取景默认关闭，必须顶层显式 `reframe_enabled: true`；只有用户亲自把 `approval.status` 改为 `approved` 并填写 `approved_by` 后才能冻结。
5. **冻结版本**：运行 `.\dv.cmd freeze <项目> --approved-by "<审阅人>"`。冻结会锁定 `project.yaml`、样式、参考图、项目适配器脚本和人工录制素材的哈希。冻结后改任何依赖都要新建版本并重新审阅，不能沿用旧版本偷偷替换素材。
6. **录制**：运行 `.\dv.cmd record <项目>`。Web 路线默认每次使用不落盘的 `isolated` 会话；确需共享登录态时只能显式配置 `persist`/`reuse`，独立业务场景应配独立会话名。成功 take 永不覆盖，旧指纹素材会被拒绝复用或渲染。
7. **配音与合成**：运行 `voice`、`render`。默认使用 Windows 内置 TTS；每段 WAV 均检查非静音与哈希，母版统一归一响度。程序化预览与草稿读取同一份 `jianying-master.json`，只解析剪映系统字体 `zh-hans.ttf` 或微软雅黑，不静默回退 Noto。图片序列总时长、承载标题片段的 75 帧标题下限和完整配音都会参与计版；未显式填写 `titles` 时沿用首个章节作为片头唯一二级标题，不会静默丢页面状态或截断语音。
8. **草稿与自动验收**：运行 `draft`，再运行 `verify`。`verify` 执行 47+ 项阻断检查，并生成非阻断 `quality_advisories`（长静止、长静音、未映射片段）、审片联络表与人工验收清单。除轨道、媒体与哈希外，还会逐字段核对 T1/T2/T3 草稿 JSON（T2 按各自层级核对 H1/T2/H3 样式），并以母版封面视觉基准复核预览位置、字号与文本框层次；标题级别只允许 1–3，每条从绑定 segment 第 0 帧起固定显示 2.5 秒且不得重叠，实际标题图必须贴合各级固定锚点（一级顶部居中 `(960, 30)`、二级左上 `(22, 93)`、三级左上 `(48, 188)`）；声明零再取景时，V2 含任何 `.mp4`/`reframe` 文件都会失败。失败状态为 `verify_failed`。
9. **人工实机验收**：审阅人按“冷启动 → 静音 → 原速与边界抽查 → 实际播放尺寸”通看成片，逐项核对 `must_show`、重点框、再取景和业务表述，按最早失效环节判定（重规划 → 重录 → 重剪 → 可交付）；在目标版本剪映中实际打开、播放、检查六轨、**手动对齐音视频与字幕**并原生保存。自动扫描 0 命中不等于内容正确，自动验收也不能代替业务确认、对齐核对或剪映实机加载。
10. **最终批准**：人工确认后运行 `.\dv.cmd approve-final <项目> --by "<审阅人>"`。命令会再次核对当前活动版本、成片哈希、草稿 manifest 哈希、草稿资源、音色确认、**对齐确认**和验收报告，然后生成 `交付/最终验收确认.json`、`交付/交付清单.json`、`交付/交付清单.md`，不生成 ZIP。

## 剪映音色与终版边界

`final_voice: windows` 时，默认 TTS 就是终版音色。

`final_voice: jianying` 时按以下三条路径处理，不能把默认 TTS 冒充终版。
Skill 生成的时间线、字幕与 A1 只是**参考骨架**，最终音视频与字幕
的逐句对齐**必须在剪映中手动完成**，Skill 不自动保证对齐：

- **人工替换（默认推荐）**：Windows TTS 只作为可替换 A1 和字幕计时骨架。用户在剪映草稿中手动替换 A1、**手动对齐音视频与字幕**并保存后，运行 `.\dv.cmd native-voice-confirm <项目> --by "<确认人>"`，再重新运行 `verify`。此时自动验收可标记已确认，但程序化 MP4 仍明确标记为“默认 TTS 预览”，交付物要求从剪映草稿导出终版并在导出前禁用 T3。
- **回传终版音频（逐段）**：能把剪映导出的单段 WAV 回传时，运行 `.\dv.cmd import-voice <项目> --segment <ID> --wav <WAV> --voice-name "<音色>"`，再依次执行 `render → draft → verify`。导入音频必须绑定当前冻结版本、当前台词哈希和文件哈希，不能拿旧台词或静默音频复用。重排后的时间线更接近实际，但最终对齐仍须在剪映手动核对。
- **批量桥接（推荐多段）**：用户已在剪映草稿中生成并导出全部终版音色后，运行 `.\dv.cmd prepare-jianying-voice <项目> --draft "<草稿目录>" --voice-name "<音色>"`。Skill 会扫描草稿 `textReading/` 下的 WAV，默认 `--binding auto`：**优先按生成顺序**绑定（用 `--order` 按生成顺序指定 segment_id，或把片段按顺序命名，如 `01_S401-001.wav`、`02_S401-002.wav`）；顺序不明时自动**按时长排序绑定**（参考 TTS 与候选片段各自按时长升序，第 k 短配第 k 短，候选/参考比值受 `tokens.json` 的 `final_voice_duration_ratio_min/max` 门控，默认 0.60–0.95，越界即阻断），生成 `.demo-video/voice_mapping.json`（每段含 `reference_duration`、`ratio`）供人工审阅。`--binding order` 强制顺序、`--binding duration` 强制时长排序。确认无误后运行 `.\dv.cmd prepare-jianying-voice <项目> --apply --approved-by "<审阅人>"` 写入配音覆盖，再依次执行 `render → draft → verify`。终版音色以剪映实际片段时长为时间线事实来源，每段字幕/视频时长 = 音频实际长度 + 统一短停顿，超出音频的多余部分直接裁掉，不沿用 Windows TTS 阅读下限。若存在多个片段时长完全相同，时长排序无法唯一对应，命令会阻断并要求用 `--tie-break` 显式指定歧义段对应的片段（如 `--tie-break "S402-001:candidate_xxx.wav,S403-007:candidate_yyy.wav"`），绝不自动猜测。重排与裁切只缩小偏差，**不承诺逐句对齐**，最终对齐仍须在剪映手动核对。

剪映不同音色与 Windows TTS 的语速并不逐句等长，Windows SAPI 的整数 `rate` 也只能近似，无法逐句精确对齐。无论采用哪条路径，Skill 生成的每段时长、字幕区间与 A1 只是参考骨架，**不能宣称节奏、尾静音或逐句对齐已自动完成**；最终音视频与字幕的对齐，必须由用户在剪映中手动完成、核对并保存。详见 [制作规范](references/production-standard.md)。

Skill 不操作剪映 GUI，不绕过会员/授权，不改写剪映加密后的草稿正文，也不写根索引。剪映的新加密草稿只能在目标机器实际打开、播放、手动对齐音视频与字幕、保存和导出。

## 不可违反的红线

- 视频成片只讲产品和业务操作。不要在录制、字幕、标题或配音中解释制作规范、修复过程、审校备注或“为演示做了哪些修改”。
- 默认用独立无头 Chrome 捕获目标页面，不捕获用户桌面、系统声音或麦克风。只有明确选择人工 OBS 路线时才配置显示器采集；OBS 工程生成不等于已经实机录过。
- 干净底轨 V1 不得包含字幕、章节标题、重点框、再取景、光标或审校备注；这些只在 V2/T1/T2/T3 独立轨道。T3 永不进入程序化 MP4 或正式导出。
- T1 主字幕使用母版 6 号、靠下定位、文本框 UI 垂直居中 50%（导出偏移 `0.0`）。T2 是标题轨，可承载最多三级显式标题：一级 H1 为 9 号顶部居中锚点 `(960, 30)`；二级 T2 章节标题为母版 7 号蓝底黄字左上锚点 `(22, 93)`；三级 H3 为 6 号左上锚点 `(48, 188)`。每条标题绑定一个 `segment_id`、固定显示 75 帧且不得同轨重叠；未配置 `titles` 时默认只在片头生成 1 个二级标题。各级 `transform_x/transform_y` 必须按当前文本实际文本框和固定锚点计算，禁止把预设样例中心坐标直接套给其他文本或改成错误锚点；母版和用户原生预设只读。V2 默认只做透明重点框，全屏再取景必须显式开启且受倍率、时长、上下文和比例门控，输入框/登录框等首屏区域禁止全屏再取景。
- 系统或 Agent 的业务 Bug 立即暂停并保留 take、日志和截图；不得自动改稿掩盖。页面出现未捕获脚本错误直接阻断为产品 Bug。只有尚未产生有效结果的瞬态基础设施故障可自动重试，默认最多 2 次，每次都是独立 take。
- 相同提示词出现超出批准范围的不同结果时停止为 `revision_required`，不能反复抽卡或自动改台词。
- 不覆盖成功 take、冻结版本、成片或已存在草稿。发现 take 媒体、时间线、配音清单、成片或实体资源哈希异常就阻断。
- 默认不忽略 HTTPS 证书错误；只有项目显式配置 `tls_spki_sha256` 时，才对确切 origin 使用叶证书 SPKI 公钥固定并复核有效期，绝不启用全局忽略证书错误。缺环境时只报告缺项和配置方法。
- 不假定草稿移动后仍能找到媒体。需要换位置时在新位置重新执行 `draft`，不能移动已加密草稿后只重连素材。
- 凭据、Cookie、令牌只通过运行环境传入，不进入项目书、Skill、字幕、日志或交付物。
- 按产品原生主题录制，不强制把产品原生深色界面改成浅色；主题变化必须通过项目声明与参考图核对。
- 外部 Skill/工具默认不是运行时依赖，不自动安装、不自动联网或上传；仅在用户明确要求时于独立工作区使用，结果不得修改冻结 take、成片、草稿或证据，也不能绕过本 Skill 门控。

## 两种录制路线

- **程序化后台路线**是 Web 演示默认路线。`browser.steps` 用 Playwright 驱动本机 Chrome，固定 1920×1080、DPR 1；`must_show` 只认截图视口内的可见文字，`app_ready_text`/`forbidden_text` 和主题也会在 take 内复核。需要连续动作时使用 `project.script`，脚本必须位于项目 `adapters/` 且返回值通过同一媒体与文本门控。`session` 显式支持 `isolated`（缺省）、`persist`、`reuse`；`reuse` 缺少状态文件会阻断。
- **人工 OBS 路线**用于必须展示桌面客户端的场景。运行 `.\dv.cmd obs-setup <目录> --list-monitors` 选择目标显示器，再生成 Profile 与 Scene；加 `--apply` 时脚本检查 OBS 未运行，并分别备份已有 Profile 和同名 Scene Collection。原始素材用 `file.manual` 导入，仍须满足统一 H.264/yuv420p/1920×1080/30fps/CFR/Rec.709 规格并接受哈希锁定。

两条路线产生同一种 take 清单、时间线和六轨草稿。任何界面步骤、标注位置和断言都必须在录制前可执行，不能把“到时候看情况”留到录制中。完整字段与示例读 [项目填写](references/project-authoring.md)。

## 外部 Skill 与行业参考（按需，非依赖）

- 核心流程默认零外部仓库依赖：不自动安装、不自动联网/上传、不调用云端渲染；`dv contract --json` 明确声明 `runtime_dependency: false`。
- 已阅读并登记 `ffmpeg-skill`、`video-recap-skills`、`oil-studio-skill`、`demo-director`、`demo-video-playbook`、`editing-videos`、`capcut-mate` 等公开项目的精髓、快照 commit、许可与边界，以及更多仅索引/按需项目。外链清单与启用步骤读 [外部 Skill 与工具](references/external-skills.md)。
- 只有在用户明确要求时才按需使用外部工具：在独立工作区做只读 QC 或预处理，不修改冻结 take、成片、草稿、manifest 或交付证据；若外部产出要进入正式项目，需重新审阅、`freeze` 新版本并重跑受影响阶段。云端上传、付费接口或复制代码/资产前必须先核对许可、安全并取得授权。
- 调研方法、复现命令、评分口径、已知盲点与继续研究方向见 [行业调研](references/industry-research.md)。

## 参数与资产

- `assets/styles/tokens.json`：1920×1080、30fps、母版角色映射与程序化预览像素校准、重点框/再取景/光标、音频、轨道、响度与验收阈值。
- `assets/styles/jianying-master.json`：T1、二级标题（章节）与审校备注从用户母版草稿与原生预设锁定；一级/三级标题为沿用母版字体、配色和文本框语言新增的 Skill 预设。文件同时保存三级固定锚点、字体解析规则和母版封面视觉基准；母版草稿与剪映原生预设均只读。
- `assets/fonts/`：随 Skill 保留的 Noto Sans CJK 仅作参考资产，不参与母版默认样式；程序化预览与草稿统一解析剪映 `zh-hans.ttf` 或微软雅黑。`.\dv.cmd presets` 只生成随 Skill 分发的 T1/H1/T2/H3/T3 预设资产，不写入剪映；`--install` 被禁用。V2 组合图层按每段坐标动态生成，没有固定组合预设。
- `assets/obs/`：本机生成 Profile 与 Scene 的模板；显示器设备 ID、缩放、留边和输出目录不得跨机器直接复制。
- `assets/project/project-template.yaml`：项目书模板；`scripts/dv.py` 与 `dv.cmd` 是统一命令入口。
- `assets/research/external-skills.json`：带快照日期、commit、许可、阶段、借鉴点、落点与限制的外部 Skill 机器登记表；`.\dv.cmd contract --external <id>` 可查单项。
- [外部 Skill 与工具](references/external-skills.md) 与 [行业调研](references/industry-research.md)：公开 Skill/工具外链、按需启用边界、可复用 SOP、调研复现方法与后续研究方向。

## 按需读取

- 填写项目、覆盖项、字幕长度和操作步骤：读 [项目填写](references/project-authoring.md)。
- 调整视觉、时间公式、配音、响度、章节、轨道、再取景或两种制作路线：读 [制作规范](references/production-standard.md)。
- 用户缺少软件、字体、音色，或需要登录态、适配器、OBS/剪映兼容和草稿迁移：读 [环境与适配](references/environment-and-adapters.md)。
- 处理失败、重录、版本隔离、47+ 项自动验收、非阻断审片提示、人工验收和最终交付：读 [验收与版本](references/acceptance-and-versioning.md)。
- 想了解公开 Skill 外链、按需使用边界或调研复现方法：读 [外部 Skill 与工具](references/external-skills.md) 和 [行业调研](references/industry-research.md)。
