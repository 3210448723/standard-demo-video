# 公开剪辑 Skill 与演示视频 SOP 调研

调研快照：2026-12-18。Star 数来自该日 GitHub API 元数据快照，会随时间变化；许可按当时仓库声明或 LICENSE 记录，实际复用前必须重新核对许可证、提交和依赖。Star 只用于判断社区活跃度，不代表质量或适用性。

机器可读外链登记表：`assets/research/external-skills.json`；人工外链目录与按需启用步骤：[外部 Skill 与工具](external-skills.md)。可通过 `.\dv.cmd contract --json` 或 `.\dv.cmd contract --external <id>` 查看当前登记的摘要与边界。

## 结论

网上已经有成熟的**方法论**、**FFmpeg 质检工具链**、**录屏/浏览器舞台 Skill**、**演示导演 Skill** 和**剪映/CapCut 草稿生成器**，不是空白领域。但没有一个公开项目同时覆盖本 Skill 的完整链路：

1. 项目书填写、用户批准、哈希冻结与版本隔离；
2. Windows 后台 Chrome、明确登录步骤、独立会话、真实业务文本断言与产品 Bug 暂停；
3. 按设备生成 OBS 1080p30 工程并备份原配置；
4. Windows TTS、逐段非静音/哈希/响度门控，以及剪映人工音色替换的“程序化预览 vs 剪映终版”边界；
5. 干净 V1 + V2/T1/T2/T3/A1 六轨可编辑剪映草稿、资源自包含和移动后重建；
6. 47+ 项自动验收、人工通看、剪映实机保存和 ship/final-approval 绑定；
7. 只重录受影响 segment、依赖哈希、失败分类、重试上限和不可覆盖的发布证据。

因此本 Skill 保留自己的项目契约和门控实现，只吸收这些公开项目的成熟做法，不把多个互不兼容的脚本硬拼成一条不可审计的流水线。外部项目默认不是运行时依赖，不自动安装、不自动联网或上传；需要时由用户明确启用。

## 最有参考价值的公开项目

| 项目 | Star 快照 | 许可 | 值得借鉴 | 不足以直接替代本 Skill 的原因 |
| --- | ---: | --- | --- | --- |
| [kajisho5/ffmpeg-skill](https://github.com/kajisho5/ffmpeg-skill) | 约 17.6k | MIT | 41 个 FFmpeg 工具；机器可读合同/MCP；`probe → dry-run → 最小重编码 → QC`；VFR、黑帧、响度、contact sheet 思路 | 只覆盖媒体处理与 FFmpeg 质检，不负责浏览器/OBS 采集、业务断言、审批冻结、剪映音轨音色边界 |
| [zenstory-ai/video-recap-skills](https://github.com/zenstory-ai/video-recap-skills) | 约 698 | MIT | 统一 `timeline.json`、原子 CLI 步骤、物理质检、审片台与剪映草稿导出的一体化组织方式 | 面向视频解说/二次创作，不是真实软件界面录制；没有 `must_show`/`app_ready_text`/业务 Bug 暂停/版本依赖锁定 |
| [oil-oil/oil-studio-skill](https://github.com/oil-oil/oil-studio-skill) | 约 43 | MIT | Windows/macOS 录屏、CDP 浏览器“舞台”、自动缩放、批量录制、审片；与后台网页演示接近 | 偏采集与镜头表现；没有完整的项目审批/冻结、Windows TTS + 剪映人工音色门控、精确六轨草稿和 47+ 验收 |
| [precious112/demo-director](https://github.com/precious112/demo-director) | 约 14 | MIT | storyboard 批准门、真实界面保真、光标/镜头规则、审片流程；适合作为“演示导演”方法论 | 更像导演规范与轻量辅助，缺少本机 OBS 工程生成、Windows TTS、剪映草稿结构校验和发布证据绑定 |
| [somewherelostt/demo-video-playbook](https://github.com/somewherelostt/demo-video-playbook) | 约 4 | MIT | truth map、proof spine、shot contract、reset path、clarity gate：先把“必须证明什么”映射到镜头，再允许录制 | 主要是 playbook/规范文档，不是可运行自动化流水线；需要另配采集、渲染、草稿和 QC |
| [joshcirre/editing-videos](https://github.com/joshcirre/editing-videos) | 约 4 | MIT | 剪辑规则、节奏/声音/画面检查清单；silence、cut candidates、contact sheet、check 等脚本化审片思路 | 集中于后期剪辑质量，不处理原始录制来源、真实页面登录、项目审批、冻结与剪映工程兼容 |
| [Hommy-master/capcut-mate](https://github.com/Hommy-master/capcut-mate) | 约 2.3k | Apache-2.0 | 成熟的剪映/CapCut 草稿 API 与工程结构封装，可参考素材、轨道、时间线组织 | 只覆盖草稿生成一端；不包含录制、业务断言、TTS、可预览成片、自动验收、人工音色替换真实性确认 |

## 其他可参考项目

| 项目 | Star 快照 | 许可 | 参考价值与边界 |
| --- | ---: | --- | --- |
| [Vincentwei1021/video-shotcraft](https://github.com/Vincentwei1021/video-shotcraft) | 约 27.8k | Apache-2.0 | Remotion 镜头配方和剪映导出，适合宣传动效；不替代真实软件界面录屏和业务状态验证 |
| [MustaphaSteph/vorec-plugins](https://github.com/MustaphaSteph/vorec-plugins) | 约 12 | MIT | 录屏教程 Skill 的隔离浏览器配置与清理流程；缺少本 Skill 的版本/验收/剪映终版音色体系 |
| [zhuyansen/awesome-claude-video-skills](https://github.com/zhuyansen/awesome-claude-video-skills) | 约 3.9k | NOASSERTION | 约 180 个视频 Skills/仓库的索引与安全分级，适合继续寻找专项工具；许可未明确，不应直接复制其中代码 |
| [MakeMyClip/editor](https://github.com/MakeMyClip/editor) | 约 116 | MIT | 离线 FFmpeg + whisper.cpp、时间线检查、contact sheet、响度和工程导出；更偏离线剪辑器 |
| [Bomx/OpenVideo](https://github.com/Bomx/OpenVideo) | 约 375 | 未明确声明 | AI 视频制作、录屏脚本与 FFmpeg 字幕/QC 思路可参考；许可未明确时只做概念调研 |
| [Clipwing/skills](https://github.com/Clipwing/skills) | 约 359 | 未明确声明 | 视频剪辑 Skills 集合可比较任务拆分；许可未明确时不复制实现 |
| [heygen-com/hyperframes](https://github.com/heygen-com/hyperframes) / [remotion-dev/skills](https://github.com/remotion-dev/skills) | 变化较快 | 以仓库为准 | 偏 HTML/Remotion 程序化渲染，与本任务“录真实系统界面并保留可编辑剪映草稿”目标不同 |

## 本轮源码审阅的精髓（2026-12-18）

以下 7 个项目实际拉取了 git 仓库、阅读了 `SKILL.md`/`README`/脚本或设计说明，并把提交固定在 `assets/research/external-skills.json` 中：

1. **ffmpeg-skill**（`2ef3c9fa1e3f95d5ce3ffc7175b12fea5a429954`）
   - 机器可读契约、doctor 和测试共同维护接口，而不是只靠文档声明；
   - 固定流程 `probe → dry-run/plan → 最小重编码 → verify → look`，把机械测量与人的审美判断分开；
   - 稳定退出码、错误分类、弃用策略和回归测试，提示我们把 `dv` 的错误语义和契约做成可机器读取、可测试的对象。
2. **video-recap-skills**（`0c44d86a2bcd0f1f9f26d14386ccb8d8549d187d`）
   - 单一 canonical `timeline.json`，所有导出/检查围绕同一事实源；
   - 开工前风险披露，先说明缺口、隐藏网络/付费依赖和替代方案；
   - 物理体检只有少量明确规则，并与 `review_hints` 分离；本地优先，云端调用显式披露。
3. **oil-studio-skill**（`665c2b91d5fe96adc9d64c7bf883ba41028cd067`）
   - 干净隔离的浏览器配置，禁止自动化浮层/恢复页面气泡入镜；
   - 录制前画布比例与可读性守卫，点击位置显式申报；
   - 提案先 validate 再 submit；录后按边界与节拍抽帧，自动审计只查结构，人必须看图。
4. **demo-director**（`97a7ca9cf57a31069046f90e5714e4e2ccbd1775`）
   - storyboard 审批门与真实界面保真规则；
   - 单一稳定镜头操作者，一次只做一个动作；
   - 帧、动作、文案、真实性、无障碍五类审片清单，为人工验收清单提供了判定维度。
5. **demo-video-playbook**（`aaa2f210ba7f65ce6dbe2387c662cecba81e36ce`）
   - demo thesis、truth map、proof spine 和 shot contract：每条声明都要有可观察证据；
   - clarity gate：冷启动、静音、带声音、最小播放尺寸；
   - 审片最早失效结论顺序 `replan → re-record → recut → ready`，避免先抛光后返工。
6. **editing-videos**（`f9133471e02eebf4868dbfc3dc6ff797f884efa2`）
   - 扫描只定位人工复核点；`freezedetect`、`silencedetect`、切点和图层边缘连拍；
   - 明确扫描误报/漏报限制，不把“未命中”包装成正确性证明。
7. **capcut-mate**（`fa96bffa4683de491eda00f3c331f929ef24fc07`）
   - 微秒时间线、草稿 REST API、Pydantic schema 校验；
   - 部分上传/云渲染能力涉及外部依赖或费用，属于必须显式披露、不得默认开启的选项。

## 本 Skill 已吸收的做法与保留的差异

### 吸收的做法

- **先合同、后执行**：借用 `probe → dry-run → execute → QC` 思路，先 `validate`/`preflight`，再 `freeze`/`record`/`render`/`verify`，每一步都有机器可读产物。
- **机器可读契约由代码和测试维护**：新增 `dv contract --json`，暴露固定流程、命令、环境门槛、不可变红线、非阻断审片阈值和外部目录；`tests/test_core.py::ContractTests` 校验命令覆盖、外部目录结构和登记完整性。
- **统一时间线事实**：以 `timeline.json` 作为字幕、章节、重点框、再取景、光标、草稿和验收的共同事实来源。
- **物理质检优先**：吸收 VFR、黑帧、R128 响度、精确帧数、流结构、contact sheet 等 FFmpeg QC 做法，而不是只检查文件存在。
- **物理体检与主观判断分离**：`verify` 的 47+ 项阻断检查之外新增 `quality_advisories`，报告长静止、长静音和未映射片段；明确标记 `blocking: false` 与扫描限制，合理阅读停留由人工判断，不把提示直接变成自动失败。
- **镜头合同与 proof spine**：把大纲 `coverage`、`must_say`、`must_show` 映射到 segment；`coverage` 必填且禁止空覆盖矩阵，未出现批准事实就停止，不靠录制者记忆。
- **批准门与审片台**：参考 demo-director/playbook 的 storyboard 批准、审片与 clarity gate，落到 `approval.status`、冻结、人工清单、`approve-final`；人工清单增加冷启动、静音、原速/边界、目标播放尺寸与最早失效结论顺序。
- **联系表优先保留证据帧**：抽帧预算紧张时先保证章节、再取景中心、`must_show` 证据帧和重点框中心，再把剩余预算按优先级分配给重点框/再取景入出点，避免边界帧挤掉业务证据。
- **隔离配置**：参考 vorec/oil-studio 的隔离浏览器/舞台思想，默认 `isolated` 会话，显式 `persist`/`reuse` 才落盘登录态。
- **草稿封装**：参考 capcut-mate/zenstory 的草稿库与时间线封装，所有媒体复制进草稿 `Resources`，避免外链路径脱机。
- **调研方法资产化**：外链、快照 commit、许可、适用边界、调研步骤和继续研究问题都写入 Skill，后续迭代可复用而非重新凭记忆搜索。

### 本 Skill 额外保留的专项门控

- `auth_expected` 只延后登录后的正文/主题核对，不跳过证书、HTTP 状态和最终 take 断言；页面脚本错误直接阻断为产品 Bug。
- 统一所有适配器的源媒体规格，检查 take 媒体哈希；渲染和最终批准前再次重算，防止冻结后用旧素材或篡改素材冒充。
- Windows TTS 逐段静音/哈希检查、统一母版增益与 R128 范围；剪映人工音色确认后仍把默认 TTS 的程序化 MP4 标记为预览，要求终版禁用 T3 后从剪映导出。
- 草稿 clean V1、V2 动态组合层、T1/T2/T3/A1 精确轨道数与资源哈希；剪映保存为密文后只认生成时 manifest，不尝试解密或改写。
- 项目、样式、参考图、适配器脚本和人工视频的依赖哈希，加项目锁和不可覆盖的 release/render/draft/verify 目录，支持局部重录与审计。

## 调研方法与复现步骤

这一节记录本轮如何得到上述结论，方便之后用同一方法刷新或扩展；外部仓库按快照阅读，不要盲信 README 的宣传或旧 Star 数。

### 1. 明确问题与检索面

- 先拆需求：真实系统录屏、可重复脚本与门控、干净底轨与可编辑草稿、声音/字幕/音色替换、审片质检、跨设备与故障隔离。
- 中英文关键词组合检索：`video editing skill`、`ffmpeg skill`、`screen recording skill`、`demo video playbook`、`product demo director`、`jianying draft`/`capcut draft`、`contact sheet video QC`、`silent video demo`。
- 来源包括 GitHub 仓库搜索、`awesome-*` 索引（如 `awesome-claude-video-skills`）、上游文档里的相关项目链接、issue/PR 与社区讨论；索引仅作发现入口，仍需回到源码核验。
- 先做初筛：是否与目标阶段相关、是否真实可运行、许可是否清晰、是否主要依赖专有客户端/云服务、是否与“真实界面证据链”冲突。

### 2. 获取并记录元数据快照

- 通过 GitHub API 读取仓库元数据：`stargazers_count`、`license`、`default_branch`、`pushed_at`、`archived` 等，并记录访问日期；注意匿名 API 有速率限制，必要时用认证或降低频率。
- 不能只看 README 自述；许可要核对仓库的 `LICENSE` 文件和 GitHub 识别结果，“未声明/NOASSERTION/未核验”必须如实标注。
- Star 数只表示社区关注度，不能替代代码质量、维护状态、安全性和适配性判断。
- 例（PowerShell，注意替换仓库名并控制频率）：

```powershell
$repo = "kajisho5/ffmpeg-skill"
Invoke-RestMethod -Headers @{ "User-Agent" = "standard-demo-video-research" } `
  -Uri "https://api.github.com/repos/$repo" |
  Select-Object full_name, stargazers_count, pushed_at, archived, default_branch, @{n="license";e={$_.license.spdx_id}}
git ls-remote "https://github.com/$repo.git" HEAD
```

### 3. 固定提交并浅克隆阅读源码

不要直接按照 README 复制命令运行。先固定提交，再按需拉取文件阅读：

```powershell
$repo = "kajisho5/ffmpeg-skill"
$dir = Join-Path $env:TEMP "dv_research_ffmpeg_skill"
git clone --depth 1 --filter=blob:none --no-checkout "https://github.com/$repo.git" $dir
git -C $dir rev-parse HEAD
git -C $dir ls-tree -r --name-only HEAD
git -C $dir show "HEAD:SKILL.md"
git -C $dir show "HEAD:scripts/<filename>"
```

- `--filter=blob:none --no-checkout` 允许先看目录树，再按需拉取单个 blob 内容；网络慢或服务端不支持 partial clone 时可能超时/失败，可降级为 `git clone --depth 1 --no-checkout` 或对单个 raw 文件做有限重试。
- 记录 `rev-parse HEAD` 的完整 commit；把仓库作为**只读证据**检查，不执行其中的安装、上传、删除、录制或发布脚本。
- 至少交叉核对：`SKILL.md`/`README` 自述 vs 实际脚本入口与依赖 vs 测试/示例 vs 设计笔记/issue；重点查找隐藏网络请求、云端上传、API Key 需求、付费服务、文件删除/覆盖、平台假设和许可声明。
- 对文档与实现不一致、只有宣传口号没有代码、或需要会员/专有客户端才能复现的项目，降低 `review_depth` 或仅保留外链。

### 4. 评估维度与登记口径

每个候选项目按以下维度记录证据，而不是只写“好用”：

1. **阶段匹配**：planning / capture / editing / qc / draft / motion / discovery 中解决哪一步；
2. **核心机制**：真正值得学的流程、契约、数据结构或审片方法；
3. **可迁移性**：哪些思想可变为本 Skill 的校验、报告、模板或人工清单；
4. **集成成本与边界**：是否依赖专有客户端、Node/Python 生态、GPU、云服务、付费或外部账号；
5. **许可与安全**：许可是否清晰、是否能保留署名、是否存在未审阅脚本/秘密/删除操作；
6. **结论等级**：
   - `deep`：固定 commit、阅读源码/脚本、确认可借鉴点与限制，并明确 `copy_policy`；
   - `overview`：有公开实现线索但只做概览评估，未把它接入核心；
   - `link-only`：只保留外链线索，未核验代码、许可或安全性。

登记时同步更新 `assets/research/external-skills.json` 和 [外部 Skill 与工具](external-skills.md)；`review_depth=deep` 的条目必须带 40 位 commit、`copy_policy=concept-only` 和至少一条 `integrated_as`，由 `tests/test_core.py` 校验。登记完成后运行 `.\dv.cmd contract --json` 与测试，确认契约可解析且没有把外部工具变成隐式依赖。

### 5. 结论如何进入本 Skill

- **概念吸收**：优先把方法落到已有门控/报告/清单中，例如 `coverage` 必填、`quality_advisories`、人工验收判定顺序、抽帧优先级与 `dv contract`。
- **按需外链**：只登记链接、快照与限制，由用户在明确需要时自选工具；运行时零依赖。
- **不直接复制**：没有明确许可或未完成安全审计的代码，不复制进 Skill；确需复用时保留许可与署名、更新 `assets/THIRD_PARTY.md` 并新增回归测试与实机验证。

## 已知盲点与继续调研计划

- **快照会过期**：Star、默认分支、commit、联系方式、维护状态和许可都可能改变；本页和 `external-skills.json` 的 `snapshot_date` 只代表 2026-12-18，引用前要按上节步骤重新核对。
- **API 与网络限制**：GitHub 匿名 API 有速率限制，partial clone 的低速 blob 拉取可能超时；遇到失败要记录原因并降级为元数据/外链，不把失败当成“项目不存在”。
- **文档与实现漂移**：README 可能描述未发布功能，示例可能依赖特定版本或海外服务；必须以固定 commit 下的源码和可复现实验为准。
- **隐性依赖与合规风险**：有些 Skill 会隐式运行 `npx`/`pip`/模型下载或调用云 API；移动端/Windows 兼容、隐私、数据出境、商用许可和会员条款都需逐项检查。
- **自动扫描的天然限制**：静止/静音/黑帧/响度等规则只能定位复核点；业务正确性、讲解准确性、标注是否圈住目标、数字是否属于当天系统，仍必须人工确认。
- **继续调研方向**：离线 ASR/字幕对齐与安全替换、剪映加密草稿的合规导出路径、字幕排版与无障碍、跨机器 OBS 显示器校准、色彩管理与调色判断/执行分离、批量录制的资源清理与并发隔离。
- **刷新节奏**：每次需要引入新的外部工具或重大版本迭代前重新核验；即使没有新需求，也建议至少每季度刷新一次登记快照，并把变化写回 `external-skills.json` 与本文档。

## 许可与复用原则

- MIT/Apache-2.0 项目可在保留许可与署名的情况下参考或复用，但引入前必须做安全审计、依赖审计和 Windows 实机验证。
- 许可为 `NOASSERTION`/未声明的项目只用于了解设计，不复制代码或资产；未核验项目在核验前按 `link-only` 处理。
- 本 Skill 当前没有直接打包上述项目的源码；它借鉴的是流程、合同和质检思想，核心实现仍围绕 Windows、Chrome CDP/Playwright、OBS 与剪映草稿的实际约束维护。
- 需要实际打包第三方代码或资产时，同步更新 `assets/THIRD_PARTY.md`、保留许可证文本，并新增对应测试与人工验收项。
