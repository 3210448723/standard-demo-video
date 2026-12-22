# 验收、状态、故障与版本隔离

## 状态机

典型主链：

`draft → frozen → recording → recorded → rendered → drafted → verified_auto → delivered`

关键分支状态：

- `awaiting_voice_replacement`：项目 `final_voice: jianying`，当前 A1 等待在剪映手动替换，或正在等待音色确认。
- `native_voice_confirmed`：用户已声明在剪映替换并保存 A1；必须重新执行 `verify`，不能直接进入最终批准。
- `verify_failed`：自动验收至少有一项失败。
- `blocked_retry_exhausted`：瞬态基础设施故障重试耗尽。
- `blocked_environment`：证书、URL、登录主体、主题、禁止文字、缺失会话状态等环境漂移。
- `blocked_product_bug`：页面脚本错误、业务状态互相矛盾等产品 Bug。
- `revision_required`：页面结果与批准脚本不同，需要用户决定是否修订项目书。
- `blocked_gate`：批准、冻结、适配器路径、媒体规格门控等硬约束未满足。

局部重录未覆盖全部 segment 时，状态回到 `frozen`，已通过的 segment 通过各自 `accepted/current.json` 保留。最终以 `.demo-video/state.json`、当前发布版本的渲染目录、草稿 manifest 和验收报告互相绑定为准，不以控制台最后一行或旧文件混用为准。

## 门控矩阵

| 门控 | 必须满足 | 不满足时 |
| --- | --- | --- |
| 预检 | 必需软件、字体、语音、依赖、可达性、证书和页面入口检查通过 | 展示缺项、原因和准确配置方法，不录制 |
| 批准 | 用户亲自设 `approval.status: approved` 并填写审阅人 | 禁止冻结 |
| 冻结 | 项目校验通过，项目/样式/参考图/脚本/人工视频哈希写入 contract | 不允许旧版本命令继续使用变化后的依赖 |
| 录制/take | 媒体规格、主题、`app_ready_text`、`forbidden_text`、`must_show`、页面无脚本错误、媒体哈希均通过 | 分类阻断；不回退或改写批准台词 |
| 配音 | 语音存在、每段 WAV 非静音、哈希与台词/导入记录一致 | 不进入渲染 |
| 渲染 | 素材指纹与完整性匹配、时间线/图像序列完整、音频可合成、产物清单哈希写入 | 生成新版本失败，不覆盖旧成片 |
| 草稿 | 六轨类型与精确片段数正确、素材全部位于草稿内且存在、V1 是干净底轨且哈希一致；T1/T2/T3 逐字段匹配母版快照与封面视觉基准（T2 按每条标题的 H1/T2/H3 层级分别核对）；零再取景时 V2 不含 `.mp4`/`reframe` | 不进入自动验收或交付 |
| 自动验收 | 47+ 项阻断检查全部通过，并生成非阻断 `quality_advisories`、联络表与人工清单；提示本身不判失败 | 状态为 `verify_failed` |
| 人工实机 | 通看成片、核对画面事实，剪映打开、播放、手动对齐音视频字幕、保存 | 不得执行 `approve-final` |
| 最终批准 | 当前活动版本、成片、草稿 manifest、草稿目录、验收报告和音色确认重新绑定且未变化 | 拒绝生成交付清单 |

## 自动验收包含什么

`verify` 将每个检查项及其证据写入 `releases/rNNN/verification/verify-XX.json`。当前测试夹具上有 47 项检查（启用目标总时长等选项时还会增加），主要包括：

1. **版本与产物路径**：成片在项目内；WAV、SRT、timeline、voice manifest 在渲染目录内；`render.json` 记录的各文件哈希与实体一致。
2. **时间线**：segment 顺序、台词、章节编号/标题、release、fps、总帧数等于分段帧数之和、总秒数一致。
3. **配音清单**：每段配音存在、WAV 哈希一致、时间线中的 WAV 路径和时长一致、当前 voice overrides 文件哈希与渲染时一致。自动验收只核对时长与来源，**不替代剪映中手动对齐音视频与字幕**。
4. **发布归属**：活动 release、渲染目录归属、`render.json` 的 project/style hash 都与当前冻结版本一致；成片、WAV、SRT 的实际哈希与记录一致。
5. **成片媒体规格**：1920×1080、30fps、H.264、yuv420p、Rec.709 `tv`、旋转 0°、AAC 48kHz 双声道、单视频流/单音频流/无字幕或附加流。
6. **时长与完整性**：成片时长、精确视频帧数等于 `timeline.total_frames`；若填写 `target_duration_seconds`，须在 ±10% 内；FFmpeg 全片解码无错误。
7. **帧率与黑屏**：`vfrdet` 确认为 CFR；`blackdetect` 未检出超过 0.3 秒的异常黑屏。
8. **音频质量**：完整 WAV 参数与时长；传统峰值/均值非静音不削波；WAV 与 AAC 成片的 R128 综合响度和真峰值范围；每个 segment 的 WAV 均非静音。
9. **内容契约**：`coverage` 非空（空覆盖矩阵在 `validate` 就失败）；每项关键词命中关联台词；所有 `must_say` 命中；合成段文件列表与顺序和渲染清单一致。
10. **来源与防篡改**：每段 accepted take 状态、capture fingerprint、媒体字节数和 SHA-256 完整；时间线中的 render fingerprint 与当前项目/实际配音一致；clean 底轨与 final 合成段哈希各自匹配且二者不同。
11. **草稿绑定**：草稿 manifest 的 release/project/style/render_dir/render report hash 与当前渲染一致；六条轨道数量和类型正确；所有资源位于草稿目录且存在；V1 干净底轨资源与渲染 clean 底轨哈希一致；V2 资源哈希一致。
12. **母版样式与视觉基准**：逐字段核对 T1/T2/T3 草稿 JSON（字号、颜色、透明度、字体路径与字体族、背景框颜色/透明度/圆角/宽高/水平与垂直偏移、对齐、缩放、逐文本位移、旋转、粗斜体与下划线）；主字幕为 6 号并沿用母版靠下定位与 UI 垂直偏移 50%（导出 `0.0`）。T2 按冻结 `titles` 的顺序逐条核对：`heading_1` 为 9 号顶部居中锚点 `(960, 30)`、`chapter` 为母版 7 号蓝底黄字左上锚点 `(22, 93)`、`heading_3` 为 6 号左上锚点 `(48, 188)`；不能把样例预设中心坐标直接套给其他文本。每条标题从绑定 segment 第 0 帧起固定 75 帧并核对无重叠；省略 `titles` 时仍只允许片头 0–2.5 秒的一条二级标题。实际标题图、草稿位移和程序化预览均由同一份母版快照核对，任何锚点或字段偏差在 `validate`/`render`/`draft`/`verify` 阻断。母版与用户原生预设只读，测试不得修改其哈希。
13. **V2 再取景策略门控**：默认零全屏再取景，V2 只允许透明重点框/光标 PNG；声明零再取景时，草稿 V2 与 `Resources` 中出现任何 `.mp4`、`reframe` 资源或残留文件即失败。启用再取景必须顶层显式 `reframe_enabled: true`，倍率 1.1–1.25、时长 0.6–4 秒、每段最多 1 个、项目覆盖 ≤25%，必须声明允许的 `reframe_target_type`（输入框/登录框/表单等禁止）与 `reframe_context_rect` 且裁切区域完整包含该上下文；从 0.3 秒开始覆盖整段的批量再取景被拒绝。
14. **草稿结构复查**：明文草稿再次解析 `draft_content.json`/`draft_info.json`，检查轨道、素材路径、V1 哈希、母版样式字段与 V2 再取景门控；若被剪映保存为密文，只能沿用生成时 manifest 做轨道/资源复核，并标记 `structure_recheck: manifest_only`。
15. **终版音色门控**：Windows 项目确认实际 TTS 名非空；剪映音色项目必须存在绑定当前 release、render、draft 及 manifest 哈希的人工确认。
16. **人工审片材料**：生成带优先级抽帧的 `contact_sheet.jpg`、历史版本联络表和逐段 `人工验收清单.md`；抽帧预算优先保留章节、再取景中心、`must_show` 证据帧与重点框中心，再补充入点/出点边界；清单列出 `must_show`、重点框、再取景、光标、T3、判定顺序与逐段确认项。
17. **非阻断质量提示**：报告记录 `quality_advisories`（含 `blocking: false`、`static_intervals`、`silence_intervals`、`scan_errors` 与限制说明），覆盖长静止、长静音和未映射片段；这些提示不参与 `automated_pass` 判定，供人工结合业务判断。

自动检查不能证明：业务语气是否自然、讲解是否准确、标注是否真的圈住目标、数字是否仍属于当天系统、剪映界面是否真的打开成功。因此 `manual_review_required` 永远为 `true`。

## 非阻断质量提示与扫描限制

- `quality_advisories` 使用的静止/静音阈值来自 `tokens.json` 的 `verification.static_hint_seconds` 与 `silence_hint_seconds`（当前均为 5 秒）；`unmapped_segment` 提示未进入任何 `coverage` 行的片段。
- 提示固定 `blocking: false`：合理的阅读停留、章节等待可以人工判定通过，但漏操作、卡住、漏配音或长时间空档必须返修。
- 扫描只覆盖已实现规则，存在误报和漏报（如故意闪切、软切、编码噪声可能影响结果）；`scan_errors` 会记录某类扫描失败，不把它伪装成“0 命中”。
- 扫描 0 命中不等于业务、构图或表达正确；`contact_sheet.jpg` 只是抽查入口，不能替代原速通看。

## 人工验收清单

审阅人必须按人工验收清单的判定顺序执行：**冷启动观看 → 静音观看 → 原速完整观看并在片段切点/重点框/再取景入出点抽查 → 在观众实际播放尺寸检查可读性 → 按最早失效环节下结论（重规划 → 重录 → 重剪 → 可交付）**。自动扫描只覆盖已实现规则，0 命中或未触发 `quality_advisories` 都不能替代通看。

审阅人必须实际完成：

- 从头到尾通看成片，核对章节标题、业务数值、所有 `must_show`、可选字段/补充说明等业务属性、撤销/重做和异常分支。
- 核对字幕与配音逐句一致；声音只含批准配音，没有桌面、麦克风或游戏杂音。
- 核对每个重点框、再取景和合成光标的位置、时间与业务目标。
- 在**目标版本剪映**中实际打开草稿、播放、检查 V1/V2/T1/T2/T3/A1 六轨，**手动对齐音视频与字幕**并原生保存。自动验证不能代替这一步。
- 确认正式导出不包含 T3 审校备注、任何制作规范或修复过程说明。
- 对 `quality_advisories` 中的长静止、长静音与未映射片段逐条判断：合理阅读停留可通过，漏操作或空档必须返修。

`approve-final` 是审阅人的签署动作，不是程序化替代人工通看的魔法开关。

## 外部 Skill/工具结果的使用边界

- 外部只读 QC、联系表、转写或第三方扫描结果只能在独立目录作为人工审片参考；不得改写 `releases/`、冻结 take、成片、草稿、manifest、verify 报告或交付清单。
- 外部工具发现的问题仍按本页的失败分类处理（重规划、重录、重剪、环境漂移或产品 Bug），不能通过修改报告或绕过门控“消掉”失败。
- 外部生成或编辑的成片、带叠加层录屏不得冒充干净 V1、真实 take 或剪映正式导出；若要把外部产出纳入正式项目，必须更新来源/依赖，重新人工审阅并 `freeze` 新版本，重跑受影响阶段。
- 需要上传素材到云端、调用付费 API 或复制代码/资产时，先向用户说明数据与费用并核对许可。

## 最终批准与交付绑定

`approve-final --by "<审阅人>"` 会再次检查：

- 状态是 `verified_auto`，验收报告属于当前活动 release，并且 `automated_pass: true`。
- 报告中的 render_dir 等于当前 state，渲染目录属于当前发布版本；成片路径在项目内，其实际 SHA-256 同时等于 `render.json` 和验收报告记录。
- 草稿目录存在，manifest 的 release/render dir/render report hash 匹配，素材全部在线，V1 干净底轨验证通过；manifest 当前哈希等于自动验收报告中的哈希。
- 若 `final_voice: jianying`，音色确认必须绑定当前 release、render dir、draft dir 和 manifest 哈希，且必须确认**已手动对齐音视频与字幕**。

通过后写出：

- `交付/最终验收确认.json`
- `交付/交付清单.json`
- `交付/交付清单.md`

交付清单记录所有核心产物的路径、大小、哈希与存在状态，明确 `delivery_policy.zip: false`；不压缩为 ZIP。若剪映音色项目仍有任何 Windows TTS 段，清单明确把程序化 MP4 标为“程序化预览成片（默认TTS，非终版音色）”，并注明终版须从剪映导出且禁用 T3。

## 剪映音色项目的三种终版路径

1. **人工替换 A1**
   - `verify` 首次拦在“终版音色门控”，状态 `verify_failed`。
   - 用户手动替换、**手动对齐音视频与字幕**并保存后执行 `native-voice-confirm --by "<确认人>"`，绑定当前 render/draft/manifest。
   - 重新 `verify`：若仍使用 Windows TTS，则 `automated_pass` 可为 true，但 `programmatic_final_video_provisional: true`。`approve-final` 可生成交付清单，但程序化 MP4 必须标为预览，终版只能从剪映草稿导出，导出前禁用 T3。
2. **回传剪映导出的 WAV（逐段）**
   - 对仍使用默认音色的 segment 分别执行 `import-voice --segment <ID> --wav <WAV> --voice-name "<音色>"`。
   - 导入绑定当前冻结版本、当前台词哈希、源文件哈希和归一化哈希；旧台词或静默文件直接拒绝。
   - 重新执行 `render → draft → verify`。全部段均使用导入终版配音时，`programmatic_final_video_provisional` 才为 false。
3. **批量桥接（多段推荐）**
   - 用户在剪映草稿中为每段生成并导出终版音色后，执行 `prepare-jianying-voice --draft "<草稿目录>" --voice-name "<音色>"`。
   - 绑定默认 `--binding auto`：优先**按生成顺序**（`--order` 或按顺序命名的片段）；顺序不明时自动**按时长排序**（参考 TTS 与候选各自按时长升序、第 k 短配第 k 短），候选/参考时长比受 `tokens.json` 门控（默认 0.60–0.95，越界即阻断）。`--binding order` 强制顺序，`--binding duration` 强制时长排序。生成 `.demo-video/voice_mapping.json`（含 `binding`/`reference_duration`/`ratio`）供人工审阅，绝不使用声学特征猜测对应关系；候选时长重复时须用 `--tie-break` 显式指定歧义段对应片段。
   - 确认 19 段一一对应、无重复遗漏后，执行 `prepare-jianying-voice --apply --approved-by "<审阅人>"` 写入配音覆盖。
   - 重新执行 `render → draft → verify`。验收会检查每段 `timing_source == "actual_audio"`、映射哈希一致性和精确一次覆盖；全部通过后 `programmatic_final_video_provisional` 为 false。

## 失败分类与自动重试

- **瞬态基础设施错误**：页面打开超时、HTTP 5xx/429、浏览器启动/目标页暂时故障，且尚未产生有效业务结果。自动重试最多 2 次，每次单独 take；耗尽后状态 `blocked_retry_exhausted`。
- **产品/系统 Bug**：未捕获页面脚本错误、状态矛盾、工具失败、明显错误数据。立即 `blocked_product_bug`，保留截图、URL、traceback 和 take，等用户修复；绝不当作随机性反复抽卡。
- **结果差异**：相同步骤得到超出 `allow_variation` 的数字、名称或状态。立即 `revision_required`；由用户决定是否改稿，程序不自动拼一个与台词不符的结果。
- **稿件或适配错误**：字幕超长、术语缺失、定位器无效、最终时长不足等。修改项目书/适配器，重新批准并 `freeze` 新版本。
- **对齐偏差**：剪映中音视频与字幕逐句错位。属**重剪**：由用户在剪映中手动对齐音视频与字幕，
  不得靠自动重排或修改验收报告消掉；对齐完成后重新确认并验收。
- **环境漂移**：端口、路由、版本、主题、登录态、证书、显示器、字体或音色变化。立即阻断，用户修复或切换版本后重录；不得沿用旧 take 假装一致。
- **证据篡改/不一致**：take 媒体哈希、时间线、配音清单、成片、草稿资源或 manifest 与记录不一致。`render`/`verify`/`approve-final` 拒绝继续；保留现场、定位改动，重新生成对应版本。

## 只重录或重算必需部分

每个 segment 独立保存 take、capture fingerprint 与媒体哈希；每个发布版本保存 project/style/dependency hashes。改动传播如下：

| 改动 | 需要执行 | 不需要重做 |
| --- | --- | --- |
| 只改台词 | `voice → render → draft → verify` | 不重录页面 |
| 改配音、音色、语速、`final_voice` | `voice → render → draft → verify` | 不重录页面 |
| 改字幕/章节样式、重点框、再取景、光标、T3 备注 | 新版本 `freeze → render → draft → verify` | capture fingerprint 未变，可复用成功 take |
| 改某段 `params`、`must_show`、`allow_variation`、适配器或人工素材 | 新版本 `freeze`，只重录变更段，再 `voice/render/draft/verify` | 其他段可复用 |
| 改 `app_url`、版本、主题、参考图、`app_ready_text`、`forbidden_text` | 新版本 `freeze` 并重新录制全部受影响段 | 旧版本保留作审计 |
| 改 `project.script` 源文件 | 新版本 `freeze`，重录使用该脚本的段 | 未使用该脚本的段可复用 |
| 只调整 `review_note` | 新版本 `freeze → render → draft → verify` | 不重新录制或配音 |
| 改剪映版本、草稿根目录或需换机器 | 在新环境/新位置重新生成草稿并实机打开保存 | 通常不重录原始素材 |
| 剪映中手动对齐音视频与字幕 | 用户手动对齐并执行 `native-voice-confirm`，再 `verify` | 不重录、不重新渲染 |

操作重录某段：

```powershell
.\dv.cmd record <项目> --segments S302-001
```

旧 take 全部保留；`accepted/current.json` 只指向当前通过门控的 take。不要手工编辑 take JSON 或指针来假装通过；需要撤回选择时应新建版本并重新执行受控流程。

## 故障处理顺序

1. 运行 `.\dv.cmd status <项目>`，确认当前状态、验证错误、最新 take。
2. 打开对应 take 的 `take.json`、`error.txt`、失败截图；打开 `verify-XX.json` 的 `checks` 定位失败项。
3. 区分瞬态错误、环境漂移、产品 Bug、稿件差异和证据篡改；保留失败现场。
4. 产品 Bug 给用户可复现证据并等待修复；环境缺失给配置方法；稿件/适配变化重新审阅并 `freeze` 新版本。
5. 只重录受影响 segment，按顺序 `voice → render → draft → verify`。
6. 人工通看并在剪映实机打开保存后，再 `approve-final`。每次渲染、草稿、验收都使用新版本号，不覆盖旧产物。
