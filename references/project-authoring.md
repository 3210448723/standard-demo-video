# 项目填写、适配器与批准

## 一份项目书只负责本次内容

`project.yaml` 由 `.\dv.cmd init` 生成。它记录“讲什么、必须出现什么、在哪个版本上操作、由谁审阅”，不复制字幕样式、编码、轨道或软件安装说明。填写中可反复运行 `.\dv.cmd validate <项目>`；冻结前必须通过全部校验并由用户亲自批准。

## 环境

- `capture_route`：`browser` 为隔离 Chrome；`obs` 为人工桌面录制；`manual` 为导入现成视频；`auto` 仅用于已勘察并明确解析后的场景。
- `app_url`：填写最终要录制的那一个版本、端口和路由。`browser`/`auto` 路线使用非内置测试适配器时必须填写，且只允许 `http://`、`https://` 或本机测试用 `file://`；不得内嵌用户名或密码。开发版地址变化属于环境变化，旧 take 指纹会失效。
- `auth_expected`：布尔值，缺省 `false`。只有入口在未登录时会返回 401/403 或跳转登录页时才设为 `true`。它只把“登录后的正文与主题核对”延后到真实 take；可达性、重定向、HTTPS 证书、HTTP 状态和禁止错误仍会在预检中检查，证书问题绝不忽略。
- `app_version`：可选但建议填写被测系统版本或提交标识；它进入采集指纹，版本变化会使旧 take 不匹配。
- `app_ready_text`：可选字符串。登录或主体加载完成后必须出现的关键文字；真实 take 会强制在可见文本中核对，缺失会把环境判为漂移。
- `forbidden_text`：可选字符串列表。录制画面可见文本出现其中任一词，立即阻断并提示清理自动化浮层、恢复提示或无关窗口。
- `theme`：`light`、`dark`、`native`、`mixed` 之一。产品原生深色界面可直接选 `dark` 或 `native`，不得为了统一而强行改成浅色。`dark`/`native`/`mixed` 必须提供 `reference_image`。
- `reference_image`：项目内参考截图。录制时按参考截图和声明主题核对实际画面；深/浅主题明显相反或与声明明显冲突会阻断。
- `notes`：只写场景约束，不放账号、密码、Cookie 或令牌。
- `target_duration_seconds`：可选正数。填写后自动验收要求成片位于目标值的 ±10% 内；不能用截断配音或加速凑时长。

## 配音

- `voice.provider`：当前固定为 `windows`。
- `voice.voice_name`：`null` 表示按 `tokens.json` 的首选列表自动选择；填写后必须是本机已安装的完整语音名，找不到就阻断，不静默替换。
- `voice.rate`：-10 到 10 的整数；`voice.volume`：0 到 100 的整数。
- `voice.final_voice`：
  - `windows`：Windows 内置 TTS 直接形成终版。
  - `jianying`：Windows TTS 先作为可替换 A1 与计时骨架，再人工在剪映替换或用 `import-voice` 回传 WAV。详见 [环境与适配](environment-and-adapters.md)。

## 章节、段落与覆盖矩阵

### 章节

- `id` 必须形如 `3.1`、`3.2`，不能补零，且在所有章节中严格递增。
- `title` 只写标题，不再重复编号；渲染统一为 `3.1  标准任务分派`（编号与标题之间两个空格）。
- 标题会按 `tokens.json` 的粗体字体和像素尺寸做实际字宽校验，超出可用宽度必须缩短或拆分。
- 每个章节的第一段必须能覆盖固定 75 帧（2.5 秒）的章节标题显示时长。

### Segment

每个 `segment` 是独立录制、配音、计版、重录和验收单位：

- `id`：字母数字、连字符、下划线，长度 2–48，全项目唯一。重录只增加新 take，不能换 ID 逃避来源校验。
- `narration`：唯一讲解文本，字幕、配音、SRT 和草稿都从它生成。按全角等效宽度换行，最多 22 个全角宽度/行、最多 2 行，并用真实字体宽度复查；超限必须断句或拆段。
- `must_say`：字符串列表，每项必须原样出现在 `narration` 中，防止漏讲业务术语。
- `must_show`：**必填且不能为空**。浏览器路线只认可当前截图视口内实际可见的文字；`file.manual` 路线由人工清单核对；`project.script` 必须按同一结构报告观察结果。对“区域分配明细”“补充字段 · 2 条记录”等易漏细节，应分别写清。
- `annotations`：最多 3 个。每项含 `rect: [x, y, w, h]`（1920×1080 内）、可选 `target`、`start_seconds`（非负）、`duration_seconds`（不得小于 0.4 秒）。重点框不能靠渲染器猜测位置。
- `reframes`：最多 3 个全屏再取景。每项含 `center: [x, y]`、`scale`（1.1–2.5）、`start_seconds`、`duration_seconds`（不得小于 0.6 秒）。再取景之间不得时间重叠，也不得与 `annotations` 重叠；与 `cursor` 不能同时设置。
- `cursor`：可选 `[x, y]` 或 `{x, y}`，必须在 1920×1080 内。光标可与重点框同时出现，但不能与再取景同时出现。
- `review_note`：可选，最多 80 字符；只写入剪映 T3 审校轨，永远不进入程序化 MP4 或正式导出。
- `hold_seconds`：0–30 秒，表示不讲话但保留画面的阅读停顿。
- `allow_variation`：字符串列表，只列事先批准的等义差异；未列出的结果变化会停止为 `revision_required`。
- `optional`：布尔值，只用于确实可选的画面或字段，不能借它跳过大纲要求。

### Coverage（必填）

`coverage` 必须是**非空列表**；`coverage: []` 或缺少该字段都会让 `validate` 失败，不能用空覆盖矩阵跳过验真。它承担 proof spine / truth map 的作用：把每个必须证明的业务事实映射到台词和画面证据。

- `topic`：这条要证明或讲清的事实/要求；
- `keyword`：必须原样出现在关联 segment `narration` 中的业务术语；
- `segments`：至少一个实际承载该事实的 segment；
- 对应 segment 的 `must_say` 与 `must_show` 分别作为口播和可观察画面证据；`allow_variation` 只列事先批准的等义差异；
- 建议每个 segment 至少关联一条 `coverage`；未映射片段会生成 `unmapped_segment` 非阻断提示，由审阅人确认是否只是纯画面补充；
- 容易漏讲的子项必须单独列行，例如“区域分配明细”“补充字段 · 2 条记录”“资源库存与预计补给”，不能合并成笼统主题。

审批前用冷启动/静音视角做一次自检：即使不听说说明，观众能否从画面与字幕重建“起始状态 → 操作 → 结果 → 验证”？如果某条声明没有可观察证据，应补充 `must_show`/台词/步骤或调整方案，不能靠后期标注掩盖产品状态缺失。

## 浏览器步骤：`browser.steps`

页面勘察后，把操作意图写成明确的 `params.steps`，不要留“到时候看情况”。支持的动作：

`goto`、`fill`、`click`、`press`、`select_option`、`wait_for`、`wait_ms`、`scroll_to`、`assert_text`、`assert_visible`、`assert_url`、`assert_title`、`screenshot`、`capture`。

### 校验规则

- `params.steps` 必须是非空列表；`timeout_ms` 为 1000–300000 的整数；`state_seconds` 为正数。
- 定位器可用 `selector`、`role`、`text`、`label`、`placeholder`，值必须非空；使用 `role` 时可写 `name` 与 `exact`，`name` 也必须非空。
- `goto` 的 URL 只允许 `http://`、`https://`、`file://` 或完整的 `${ENV:变量名}`，不得内嵌用户名/密码。
- `fill` 必须有字符串或数字 `value`。如果定位器中的 `selector`、`label`、`placeholder`、`text` 或 `name` 含密码、口令、密钥、令牌、`password`、`token`、`secret` 等词，`value` 必须是完整的 `${ENV:变量名}`，禁止明文。
- `click`、`wait_for`、`scroll_to` 必须有有效定位器；`wait_for.state` 只能是 `attached`/`detached`/`visible`/`hidden`。
- `press` 的 `key` 必须非空；`wait_ms` 的 `ms` 在 0–300000 之间。
- `assert_text`/`assert_visible` 需要非空 `text`；后者只检查当前截图视口，前者检查页面正文。
- `assert_url`/`assert_title` 需要非空的 `contains` 或 `value`。
- `screenshot`/`capture` 的 `seconds` 若填写必须为正数；未写截图步骤时会在步骤结束后自动截取最终画面。

### 登录态与独立会话

`params.session` 决定浏览器登录态是否落盘：

```yaml
params:
  session:
    name: standard_case
    mode: isolated
  steps:
    - action: goto
      url: "${ENV:TARGET_URL}"
```

- 未填写 `session`：默认 `mode: isolated`，不读取也不保存状态文件。不同业务场景（例如标准方案、变更方案）优先使用各自独立会话或隔离会话。
- `mode: isolated`：不读取也不保存状态文件。
- `mode: persist`：若 `<项目>/.demo-video/sessions/<name>.json` 存在则加载；take 通过全部门控后，才原子保存本次结束时的新状态。
- `mode: reuse`：必须已有同名状态文件，否则在启动浏览器前阻断为环境漂移。应先由 `persist` 会话完成登录，再使用 `reuse`。
- `session.name` 只能包含字母、数字、连字符、下划线，长度 1–40；字符串简写 `session: name` 等价于 `persist`。
- 旧的 `storage_state` / `save_storage_state` 仅保留兼容，不再推荐用于新项目。

状态文件只保存在项目 `.demo-video` 内，不进入成片或最终交付；`fill` 的敏感值只在运行时从进程环境或本地 `.env` 读取，不写日志。

## 项目适配器：`project.script`

需要连续鼠标动作、滚动、画中画或站点专用逻辑时，在项目 `adapters/` 目录写 Python 适配器：

```yaml
adapter: "project.script"
params:
  script: "adapters/capture_page.py"
  function: "capture"
```

- `params.script` 必须是项目 `adapters/` 内的相对 `.py` 路径，不能指向目录外；`function` 必须是合法 Python 函数名，缺省为 `capture`。
- 函数签名为 `capture(project, segment, take_dir)`，返回字典，结构示例：

```python
{
    "media": [
        {"kind": "image", "path": "imports/state_01.png", "seconds": 2.0},
    ],
    "observations": [
        {
            "index": 1,
            "matched_must_show": ["区域分配明细"],
            "matched_app_ready_text": True,
            "visible_text_excerpt": "当前截图视口内的真实可见文字",
        }
    ],
    "page_errors": [],
    "visible_text_excerpt": "当前截图视口内的真实可见文字",
}
```

- `media` 非空；每项 `kind` 只能是 `image` 或 `video`，路径必须位于项目目录内且真实存在；图片 `seconds` 必须为正数；返回视频时该段只能有一个 video 条目，不能与图片混排。
- 适配器结果仍进入统一门控：`page_errors` 非空直接判为产品 Bug；`forbidden_text`、`app_ready_text`、`must_show`、主题和媒体规格都会检查。不要把失败截图或伪造文本写成成功观察。
- 图片必须是 1920×1080；视频必须是 H.264、yuv420p、1920×1080、30fps、CFR、Rec.709 有限范围、旋转 0°、单视频流、至少 0.5 秒。
- 适配器脚本哈希会写入冻结版本依赖，冻结后修改脚本必须重新审阅并新建版本。

## 人工 OBS 素材：`file.manual`

```yaml
adapter: "file.manual"
params:
  video: "imports/S301-001.mp4"
```

- `params.video` 必须存在并位于项目目录内；文件哈希会进入冻结依赖。
- 素材仍须满足统一视频规格；原始音频轨会被丢弃，成片统一使用批准配音。
- 人工路线没有机器文本观察，`must_show` 会进入人工验收清单，必须由审阅人逐段实际核对。

## 审阅和冻结

`approval.status: draft` 时任何制作命令都会被拒绝。审阅人应逐项核对：

1. 端口、路由、被测版本、账号角色、候选项、独立会话、撤销/重做场景和提示词是否一致。
2. `coverage` 是否非空且把所有大纲子项单列；`must_say` 与 `must_show` 是否覆盖易漏细节；按冷启动/静音视角检查每条声明是否有可观察证据（起始状态 → 操作 → 结果 → 验证）。
3. 每一步 `browser.steps` 或项目适配器在目标页面可执行；重点框、再取景和光标坐标没有猜测。
4. `review_note` 只放编辑提示且不会进入成片；补充说明、可选字段等业务属性说明正确。
5. 终版音色是 Windows TTS 还是剪映人工替换流程。
6. 若引用外部工具/Skill 的产出：来源、版本、许可和限制已记录，文件位于受控路径或已转为项目配置；外部成片/带叠加层录屏不能冒充干净 V1 或真实 take。

用户亲自把 `approval.status` 改为 `approved`、填写 `approved_by` 后，执行：

```powershell
.\dv.cmd validate <项目>
.\dv.cmd freeze <项目> --approved-by "<审阅人>"
```

`freeze` 保存项目快照，并锁定 `project.yaml`、`assets/styles/tokens.json`、参考截图、项目适配器脚本和 `file.manual` 素材的 SHA-256。任一依赖变化都会让旧版本命令拒绝执行；必须保留旧版本、重新审阅并 `freeze` 新版本。所有会修改项目状态或产物的命令通过项目锁串行执行，避免两个制作命令同时写同一项目。
