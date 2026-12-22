# 外部 Skill 与工具外链目录（按需参考，非运行时依赖）

登记快照：2026-12-18。机器可读来源是 `assets/research/external-skills.json`；调研方法、评分口径和复现步骤见 [行业调研](industry-research.md)。

本目录中的项目是**外部参考与可选工具**，不是 `standard-demo-video` 的运行时依赖：核心流程不会自动下载、安装、调用它们，也不会自动联网或上传素材。只有用户明确要求时，才在独立工作区按需使用；使用外部工具不能绕过本 Skill 的审批、冻结、自动验收、人工通看和剪映实机保存门控。

## 使用边界（硬规则）

1. **先核对再使用**：Star 数、许可证、默认分支和提交都会变化。使用前重新核对仓库当前许可、提交、依赖、脚本安全性和 Windows 兼容性；Star 数只表示社区关注度，不代表质量或适用性。
2. **独立工作区**：外部脚本只在独立临时目录运行，不直接在项目 `releases/`、冻结 take、草稿、manifest 或交付目录中执行；不得修改已冻结版本、成片、草稿或验收证据。
3. **不能冒充正式产物**：外部生成的成片、带自动缩放/光标/字幕的录屏、云渲染文件或转写结果，不得冒充干净底轨 V1、真实 take、程序化成片或剪映正式导出。
4. **外部结果不绕过门控**：自动扫描、AI 评审或外部 QC 只能定位人工复核点。若要把外部产出纳入正式项目，应记录来源/版本/命令/限制，放入受控路径或转换为项目书内容，重新人工审阅并 `freeze` 新版本，再重跑受影响阶段。
5. **联网/上传/付费要显式授权**：需要注册账号、上传素材到云端、调用付费 API 或云渲染时，先向用户说明数据去向、费用和退出方式并取得同意。核心 `dv` 不隐式发起这类请求。
6. **许可先行**：MIT/Apache-2.0 项目可在保留许可与署名、通过安全与依赖审计后复用或改编；`NOASSERTION`、未声明许可或未核验项目只做概念阅读，不复制代码、模板或资产。

## 在线查看登记信息

```powershell
.\dv.cmd contract --json
.\dv.cmd contract --list-external
.\dv.cmd contract --external ffmpeg-skill
```

`dv contract --json` 由代码、`assets/styles/tokens.json`、`assets/research/external-skills.json` 和 `requirements.txt` 生成并由测试校验，包含固定流程、命令、环境要求、红线、非阻断审片阈值以及外部目录摘要（`runtime_dependency: false`、`auto_install: false`、`auto_network: false`）。

## 核心借鉴项目（已读源码，深读快照）

| 项目 | Star 快照 | 许可 | 阶段 | 最适合何时参考 |
| --- | ---: | --- | --- | --- |
| [kajisho5/ffmpeg-skill](https://github.com/kajisho5/ffmpeg-skill) | 约 17.6k | MIT | editing / qc | 复杂 FFmpeg 预处理、平台导出规格、机器可读契约与稳定退出码 |
| [zenstory-ai/video-recap-skills](https://github.com/zenstory-ai/video-recap-skills) | 约 698 | MIT | planning / editing / qc / draft | 统一时间线事实源、原子 CLI、物理体检与人审分离、显式云端披露 |
| [oil-oil/oil-studio-skill](https://github.com/oil-oil/oil-studio-skill) | 约 43 | MIT | capture / editing / qc | 干净浏览器舞台、画布/比例守卫、显式点击位置、按镜头边界抽查 |
| [precious112/demo-director](https://github.com/precious112/demo-director) | 约 14 | MIT | planning / editing / qc | 分镜审批门、真实界面保真、克制镜头运动、逐帧审片清单 |
| [somewherelostt/demo-video-playbook](https://github.com/somewherelostt/demo-video-playbook) | 约 4 | MIT | planning / qc | demo thesis、truth map、proof spine、shot contract 与 clarity gate |
| [joshcirre/editing-videos](https://github.com/joshcirre/editing-videos) | 约 4 | MIT | editing / qc | 静止/静音扫描、切点与图层边缘连拍、明确扫描误报/漏报边界 |
| [Hommy-master/capcut-mate](https://github.com/Hommy-master/capcut-mate) | 约 2.3k | Apache-2.0 | draft | 草稿 API、微秒时间线、Pydantic 参数校验、轨道/素材层级设计 |

### 1. ffmpeg-skill

- 链接：<https://github.com/kajisho5/ffmpeg-skill>；快照 commit `2ef3c9fa1e3f95d5ce3ffc7175b12fea5a429954`。
- 精髓：统一路由的 41 个本地 FFmpeg 工具；从实际代码生成机器可读 contract 和 doctor；稳定错误分类、退出码与弃用策略；`probe → dry-run/plan → 最小重编码 → verify → look` 的固定顺序；测量工具不替代人的审美判断。
- 已吸收：`dv contract --json` 的代码/测试维护契约、固定退出码、物理质检与主观判断分离、扫描边界声明、优先保留原素材与可重复输入输出。
- 可选用法：在独立临时目录对未冻结素材做预处理，或对成片做只读补充 FFmpeg 质检；结果只作为建议，正式纳入须重新走版本与门控。不负责真实页面登录、审批冻结、Windows TTS 或剪映草稿/音色边界。

### 2. video-recap-skills

- 链接：<https://github.com/zenstory-ai/video-recap-skills>；快照 commit `0c44d86a2bcd0f1f9f26d14386ccb8d8549d187d`。
- 精髓：单一 `timeline.json` 作为机器事实源；把探测、转写、TTS、渲染、检查、剪映导出拆成原子 CLI；开工前披露风险、隐藏依赖与替代方案；物理体检与 `review_hints` 分离，不伪装审美判断；本地优先、远程服务显式披露。
- 已吸收：`timeline.json` / `render.json` / 配音清单的绑定与哈希核验；阻断项与非阻断审片提示分离；预检先报告缺项与配置方法；联系表覆盖章节、重点框、再取景入出点与 `must_show`。
- 可选用法：偏视频解说/二次创作或跨机剪映导出时，可在独立工程中参考其工作流；它生成的成片不得当作真实系统的干净 V1 素材，除非另行审阅批准。

### 3. oil-studio-skill

- 链接：<https://github.com/oil-oil/oil-studio-skill>；快照 commit `665c2b91d5fe96adc9d64c7bf883ba41028cd067`。
- 精髓：真实应用录制与 CDP 浏览器舞台；禁止自动化控制条、恢复页面气泡等浮层入镜；录制前检查画布比例和可读性；点击前显式申报位置；提案先 validate 再 submit，区分自动应用与等待确认；录后按片段边界和节拍抽帧，自动审计只查结构，必须看图。
- 已吸收：隔离浏览器与 `forbidden_text`；`browser.steps` 显式动作与独立会话；按片段边界/重点框/再取景入出点抽帧；人工验收清单与自动扫描局限声明。
- 可选用法：本机已装 Oil Studio 且用户明确要求时，可作为独立录制/精剪方案；其成片常带缩放、光标或字幕，不能冒充干净 V1。缺本 Skill 的审批冻结与剪映六轨音色门控。

### 4. demo-director

- 链接：<https://github.com/precious112/demo-director>；快照 commit `97a7ca9cf57a31069046f90e5714e4e2ccbd1775`。
- 精髓：storyboard 计划文件与明确批准门；真实界面保真硬规则（真实组件、文本、密度和状态）；单一稳定镜头操作者，一次只做一个动作，光标指向所讲对象；帧、动作、文案、真实性、无障碍五类审片。
- 已吸收：`approval.status: approved` → `freeze` 的批准门；真实界面优先、不用装饰动效掩盖业务证据；再取景与重点框服务定位且须抽查入点/稳定点/出点；逐段人工验收清单。
- 可选用法：适合作为分镜策划或审片方法参考；若用其程序化重建页面来替代真实系统录屏，默认不采用，因为它会丢失真实产品证据。

### 5. demo-video-playbook

- 链接：<https://github.com/somewherelostt/demo-video-playbook>；快照 commit `aaa2f210ba7f65ce6dbe2387c662cecba81e36ce`。
- 精髓：demo thesis 用最小诚实证据展示 before → after；truth map 把声明分为 verified / conditional / excluded；proof spine 串起初始状态 → 有意义的动作 → 产品响应 → 结果 → 验证；shot contract 写清起点、动作、台词、状态变化、证据与 reset path；审片最早结论顺序 `replan → re-record → recut → ready`；clarity gate 检查冷启动、静音、带声与最小播放尺寸。
- 已吸收：`coverage` 必填且拒绝空矩阵；`must_say`/`must_show`/`allow_variation` 作为可验证证据合同；`quality_advisory` 对未映射片段给出提示；人工清单的冷启动/静音判定与最早失效顺序。
- 可选用法：作为新项目启动前的策划清单或录后回看提纲；它是 playbook，不自动采集、渲染或生成草稿，结论应写回 `project.yaml` 后走本 Skill 流程。

### 6. editing-videos

- 链接：<https://github.com/joshcirre/editing-videos>；快照 commit `f9133471e02eebf4868dbfc3dc6ff797f884efa2`。
- 精髓：先判断意图与受众再谈节奏；silences、cut-candidates、check 等扫描脚本只定位复核点；在切点与图层边缘输出连拍帧，防止静图掩盖闪帧或遮挡；明确“扫描未发现不等于一切正确”。
- 已吸收：`freezedetect` 长静止区间与 `silencedetect` 长静音区间作为 `quality_advisories`；联系表在预算内优先保留 `must_show`、章节与重点框证据，再补充入点/出点边界帧；报告写明扫描限制。
- 可选用法：交付前在独立目录对成片做只读 QC，或参考其连拍条思路；不要把其编辑器默认值当作本 Skill 的编码/响度/轨道交付规格。

### 7. capcut-mate

- 链接：<https://github.com/Hommy-master/capcut-mate>；快照 commit `fa96bffa4683de491eda00f3c331f929ef24fc07`。
- 精髓：FastAPI + Pydantic 的草稿 REST API；覆盖视频、音频、字幕、关键帧、遮罩等接口；时间线统一微秒，参数有 schema 校验；把草稿编辑能力封装为可组合工具调用。
- 已吸收：草稿数据结构、微秒时间线与轨道/素材分层契约；参数校验先行和机器可读错误；外部服务化能力必须显式启用，不能偷偷上传素材。
- 可选用法：仅当用户明确同意独立部署本地服务、接受其依赖与可能的云端上传/渲染费用时才考虑；默认 `dv` 继续使用本地 vendored 草稿库，不调用远程服务。部分上传/云渲染接口涉及外部依赖或费用，需先逐项核对。

## 其他已登记项目（概览或仅外链）

| 项目 | Star 快照 | 许可 | 阶段 | 登记深度 | 参考价值与边界 |
| --- | ---: | --- | --- | --- | --- |
| [Vincentwei1021/video-shotcraft](https://github.com/Vincentwei1021/video-shotcraft) | 约 27.8k | Apache-2.0 | motion | overview | Remotion 镜头配方与宣传动效；不替代真实系统界面录屏 |
| [MustaphaSteph/vorec-plugins](https://github.com/MustaphaSteph/vorec-plugins) | 约 12 | MIT | capture | overview | 录屏教程 Skill 的隔离浏览器配置与清理流程；主体已由本 Skill 的 `isolated` 会话实现 |
| [zhuyansen/awesome-claude-video-skills](https://github.com/zhuyansen/awesome-claude-video-skills) | 约 3.9k | NOASSERTION | discovery | overview | 约 180 个视频 Skills/仓库索引与安全分级，适合继续调研；许可未明确，不复制代码 |
| [MakeMyClip/editor](https://github.com/MakeMyClip/editor) | 约 116 | MIT | editing / qc | overview | 离线 FFmpeg + whisper.cpp、联系表、响度与工程导出；更偏离线剪辑器 |
| [Bomx/OpenVideo](https://github.com/Bomx/OpenVideo) | 约 375 | 未明确声明 | editing / qc | link-only | AI 视频制作、录屏脚本与 FFmpeg 字幕/QC 思路；仅人工阅读 |
| [Clipwing/skills](https://github.com/Clipwing/skills) | 约 359 | 未明确声明 | editing | link-only | 视频剪辑 Skills 集合，可比较任务拆分；不复制实现 |
| [heygen-com/hyperframes](https://github.com/heygen-com/hyperframes) | 变化较快 | 以仓库为准 | motion | link-only | HTML 程序化视频渲染；与本任务真实界面证据链目标不同 |
| [remotion-dev/skills](https://github.com/remotion-dev/skills) | 变化较快 | 以仓库为准 | motion | link-only | Remotion 程序化渲染 Skill；仅独立动效任务参考 |
| [Hommy-master/capcut-mate-skill](https://github.com/Hommy-master/capcut-mate-skill) | 未核验 | 未核验 | draft | link-only | capcut-mate 生态的 Skill 封装，尚未独立审阅；使用前先核许可与安全 |
| [kajisho5/color-grading-skill](https://github.com/kajisho5/color-grading-skill) | 未核验 | 未核验 | editing | link-only | 调色判断与机械执行分离方向，尚未独立审阅 |

> 表中“未核验”“变化较快”“以仓库为准”均表示本轮未固定 commit/许可，只保留发现线索；不得把它们当成已审计的可直接复用代码。

## 按需启用流程

1. **查登记**：运行 `.\dv.cmd contract --external <id>`，确认链接、快照、阶段、限制与 `copy_policy`。
2. **重新核对上游**：读取仓库当前 LICENSE、README、SKILL.md、脚本与依赖；记录当前 commit。涉及脚本时先读后跑，不在未审阅情况下执行陌生命令。
3. **隔离运行**：在独立临时目录放置输入副本或只读引用成片；不要向外部工具暴露项目凭据、Cookie、令牌或未公开业务数据。
4. **区分用途**：
   - 只读 QC：输出独立报告/联络表，作为人工审片参考，不写入 `releases/`，不改变冻结版本。
   - 预处理/素材：核对媒体规格、来源记录与许可；将合格输入放入项目受控路径，更新 `project.yaml` 或 `file.manual` 引用。
   - 直接引入代码/资产：先做许可、安全、依赖和 Windows 实机审计；保留许可与署名，必要时登记到 `assets/THIRD_PARTY.md`。
5. **回到主流程**：涉及正式内容变化时，重新人工审阅 → `freeze` 新版本 → 重跑受影响阶段 → `verify` → 人工通看/剪映实机保存 → `approve-final`。

## 许可与当前打包状态

- 本 Skill **当前没有打包**上述任何外部 Skill 仓库的源码或资产；只借鉴流程、契约与审片思想，核心实现围绕本机 Windows、Chrome、OBS、Windows TTS 与剪映草稿约束维护。
- 当前随 Skill 分发的第三方组件只有 Noto Sans CJK 参考字体（OFL 1.1，非母版默认字体）、FFmpeg essentials（GPL v3）与 vendored 草稿库（Apache-2.0），详见 `assets/THIRD_PARTY.md`。
- 若未来打包 MIT/Apache-2.0 代码，必须同步更新 `assets/THIRD_PARTY.md`、保留许可证与署名，并重新跑安全、依赖、Windows 实机与端到端验证。

## 维护与继续调研

- 新增或刷新项目时，同时更新 `assets/research/external-skills.json` 与本文件；记录 `snapshot_date`、commit、许可、Star 快照、审阅深度和已吸收点。
- 重大任务前或至少每季度复核一次；遇到仓库改名/迁移、许可变化、脚本依赖异常或长期未维护时，降低可信度或移出核心推荐。
- 调研与复现方法、评分视角、已知盲点见 [行业调研](industry-research.md)。
