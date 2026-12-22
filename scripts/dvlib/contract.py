from __future__ import annotations

from typing import Any

from .common import (
    ASSETS,
    DVError,
    SKILL_ROOT,
    load_master_style,
    load_tokens,
    read_json,
    sha256_file,
    style_hash,
)


CONTRACT_SCHEMA = 1
CONTRACT_VERSION = "1.0"
SKILL_NAME = "standard-demo-video"
EXTERNAL_CATALOG = ASSETS / "research" / "external-skills.json"
REQUIREMENTS_FILE = SKILL_ROOT / "requirements.txt"


COMMAND_SPECS: list[dict[str, Any]] = [
    {
        "name": "init",
        "summary": "创建项目书与初始状态文件",
        "stage": "planning",
        "requires_project": False,
        "project_locked": False,
        "writes_state": True,
        "conditional": False,
    },
    {
        "name": "preflight",
        "summary": "检测本机软件、字体、语音、依赖与目标页面；缺项时给出配置方法",
        "stage": "planning",
        "requires_project": True,
        "project_locked": True,
        "writes_state": False,
        "conditional": False,
    },
    {
        "name": "validate",
        "summary": "校验项目书字段、覆盖矩阵、字幕长度、操作步骤与适配器配置",
        "stage": "planning",
        "requires_project": True,
        "project_locked": False,
        "writes_state": False,
        "conditional": False,
    },
    {
        "name": "freeze",
        "summary": "在人工审批通过后冻结发布版本、项目快照与依赖哈希",
        "stage": "planning",
        "requires_project": True,
        "project_locked": True,
        "writes_state": True,
        "conditional": False,
    },
    {
        "name": "record",
        "summary": "按冻结版本分段录制或导入，成功 take 永不覆盖，失败按类型阻断或有限重试",
        "stage": "capture",
        "requires_project": True,
        "project_locked": True,
        "writes_state": True,
        "conditional": False,
    },
    {
        "name": "obs-setup",
        "summary": "按本机真实显示器生成 OBS 1920×1080/30fps Profile 与 Scene 工程",
        "stage": "capture",
        "requires_project": False,
        "project_locked": False,
        "writes_state": False,
        "conditional": True,
    },
    {
        "name": "voice",
        "summary": "生成或复用 Windows TTS 配音，核对逐段非静音、文本与文件哈希",
        "stage": "audio",
        "requires_project": True,
        "project_locked": True,
        "writes_state": True,
        "conditional": False,
    },
    {
        "name": "import-voice",
        "summary": "导入剪映人工替换后回传的终版 WAV，绑定当前台词并重新计时",
        "stage": "audio",
        "requires_project": True,
        "project_locked": True,
        "writes_state": True,
        "conditional": True,
    },
    {
        "name": "prepare-jianying-voice",
        "summary": "采集剪映导出的终版音色，自动匹配各段，审阅后批量写入配音覆盖",
        "stage": "audio",
        "requires_project": True,
        "project_locked": True,
        "writes_state": True,
        "conditional": True,
    },
    {
        "name": "render",
        "summary": "合成成片、字幕、完整 WAV 与分轨资源，记录产物哈希",
        "stage": "render",
        "requires_project": True,
        "project_locked": True,
        "writes_state": True,
        "conditional": False,
    },
    {
        "name": "draft",
        "summary": "生成含干净 V1 与 V2/T1/T2/T3/A1 六轨的自包含剪映草稿及 manifest",
        "stage": "draft",
        "requires_project": True,
        "project_locked": True,
        "writes_state": True,
        "conditional": False,
    },
    {
        "name": "verify",
        "summary": "执行 47+ 项阻断检查并生成非阻断质量提示、审片联络表与人工验收清单",
        "stage": "verify",
        "requires_project": True,
        "project_locked": True,
        "writes_state": True,
        "conditional": False,
    },
    {
        "name": "native-voice-confirm",
        "summary": "记录用户已在剪映替换音色、手动对齐音视频字幕（仅 jianying）",
        "stage": "audio",
        "requires_project": True,
        "project_locked": True,
        "writes_state": True,
        "conditional": True,
    },
    {
        "name": "approve-final",
        "summary": "人工通看与剪映实机保存后复核绑定关系并生成交付清单，不压缩 ZIP",
        "stage": "delivery",
        "requires_project": True,
        "project_locked": True,
        "writes_state": True,
        "conditional": False,
    },
    {
        "name": "status",
        "summary": "只读查看当前流程状态、校验错误、最近 take、渲染、草稿与验收摘要",
        "stage": "utility",
        "requires_project": True,
        "project_locked": False,
        "writes_state": False,
        "conditional": False,
    },
    {
        "name": "presets",
        "summary": "仅生成随 Skill 分发的 T1/H1/T2/H3/T3 母版样式资产，不写入或覆盖剪映预设",
        "stage": "utility",
        "requires_project": False,
        "project_locked": False,
        "writes_state": False,
        "conditional": True,
    },
    {
        "name": "contract",
        "summary": "输出由代码与测试维护的机器可读契约，以及按需参考的外部 Skill 目录",
        "stage": "utility",
        "requires_project": False,
        "project_locked": False,
        "writes_state": False,
        "conditional": False,
    },
]

PROJECT_LOCKED_COMMANDS = frozenset(
    spec["name"] for spec in COMMAND_SPECS if spec["project_locked"]
)

FIXED_FLOW: list[dict[str, Any]] = [
    {
        "order": 1,
        "step": "bootstrap",
        "commands": [],
        "entry": "scripts/bootstrap.ps1",
        "gate": "首次安装；在 Skill 根目录建立隔离 .venv，不污染系统 Python",
    },
    {
        "order": 2,
        "step": "init",
        "commands": ["init"],
        "gate": "生成 project.yaml；填写前 validate 不通过是预期行为",
    },
    {
        "order": 3,
        "step": "validate_and_preflight",
        "commands": ["validate", "preflight"],
        "gate": "项目书无错误且环境就绪；缺项必须原样报告，不自动安装或忽略",
    },
    {
        "order": 4,
        "step": "human_approval",
        "commands": [],
        "gate": "人工核对 coverage/must_say/must_show/步骤/会话/版本/端口/音色，并亲自设 approval.status=approved",
    },
    {
        "order": 5,
        "step": "freeze",
        "commands": ["freeze"],
        "gate": "冻结项目、样式、参考图、适配器脚本和人工素材的哈希依赖",
    },
    {
        "order": 6,
        "step": "record",
        "commands": ["record"],
        "gate": "所有 take 通过媒体规格、主题、禁止文字、must_show、页面错误和哈希门控；成功 take 不覆盖",
    },
    {
        "order": 7,
        "step": "voice",
        "commands": ["voice", "prepare-jianying-voice"],
        "gate": "每段 WAV 非静音且哈希/文本匹配；剪映音色项目先作为可替换 A1，采集匹配后审阅写入覆盖",
    },
    {
        "order": 8,
        "step": "render",
        "commands": ["render"],
        "gate": "时间线、帧数、字幕、完整配音与分轨产物哈希一致，不静默截断",
    },
    {
        "order": 9,
        "step": "draft",
        "commands": ["draft"],
        "gate": "六轨类型与精确片段数正确、素材全部在草稿内存在、V1 干净底轨哈希匹配",
    },
    {
        "order": 10,
        "step": "verify",
        "commands": ["verify"],
        "gate": "47+ 项阻断检查通过；quality_advisories 仅作非阻断审片提示",
    },
    {
        "order": 11,
        "step": "human_review",
        "commands": [],
        "gate": "人工冷启动/静音/原速与边界通看，剪映中打开播放、手动对齐音视频字幕并保存",
    },
    {
        "order": 12,
        "step": "approve_final",
        "commands": ["approve-final"],
        "gate": "当前活动版本、成片、草稿 manifest、验收报告和音色确认重新绑定且未变化；输出交付清单，不压缩 ZIP",
    },
]

CONDITIONAL_FLOWS: list[dict[str, Any]] = [
    {
        "when": "capture_route=obs 或需要人工桌面录制前",
        "commands": ["obs-setup"],
        "note": "仅生成/安装本机 OBS 工程；真实启动、预览、试录与正式 take 是人工实机门控。",
    },
    {
        "when": "需要导出或核对随 Skill 分发的 T1/H1/T2/H3/T3 文本预设资产时",
        "commands": ["presets"],
        "note": "草稿直接写入锁定母版样式；用户母版草稿与原生预设只读，dv presets --install 会被门控拒绝。",
    },
    {
        "when": "final_voice=jianying 且用户选择剪映导出的 WAV 回传",
        "commands": ["voice", "prepare-jianying-voice", "render", "draft", "verify"],
        "note": "不能用旧台词或静默音频复用；只要还有 Windows TTS 段，程序化成片仍标记为预览。",
    },
    {
        "when": "final_voice=jianying 且用户选择在剪映中手动替换 A1",
        "commands": ["native-voice-confirm", "verify"],
        "note": "确认替换、保存与手动对齐音视频字幕；程序化 MP4 仅作参考，终版从剪映导出并禁用 T3。",
    },
    {
        "when": "任意阶段排障或审计",
        "commands": ["status", "contract"],
        "note": "只读查询；不会修改项目状态或绕过门控。",
    },
]

EXIT_CODES: dict[str, str] = {
    "0": "成功",
    "1": "未预期错误",
    "2": "执行失败（DVError，含参数或命令错误）",
    "3": "文件缺失或环境预检未就绪",
    "4": "自动验收未通过",
    "5": "门控未通过（GateError）",
}

REDLINES: list[dict[str, str]] = [
    {
        "id": "business_only",
        "text": "成片、字幕、标题与配音只讲产品和业务操作，不解释制作规范、修复过程、审校备注或为演示做的调整。",
    },
    {
        "id": "native_theme",
        "text": "按产品原生主题录制，不强制把产品原生深色界面改成浅色；声明的主题必须与参考图和实际画面一致。",
    },
    {
        "id": "clean_v1",
        "text": "干净底轨 V1 不得包含字幕、章节标题、重点框、再取景、光标或审校备注；T3 永不进入程序化 MP4 或正式导出。",
    },
    {
        "id": "no_bug_masking",
        "text": "系统或 Agent 的业务 Bug 立即暂停并保留 take、日志和截图；不得自动改稿掩盖或反复抽卡。",
    },
    {
        "id": "no_overwrite",
        "text": "不覆盖成功 take、冻结版本、成片或已存在草稿；发现哈希或依赖异常立即阻断。",
    },
    {
        "id": "no_secret_leak",
        "text": "凭据、Cookie、令牌只通过运行环境或本地忽略的 .env 引用，不写入项目书、Skill、字幕、日志或交付物。",
    },
    {
        "id": "no_jianying_gui_or_bypass",
        "text": "Skill 不操作剪映 GUI，不绕过会员/授权，不改写加密草稿正文，不写根索引；"
        "剪映打开、播放、手动对齐音视频字幕、保存是人工门控。",
    },
    {
        "id": "no_zip",
        "text": "交付目录与可编辑草稿，不压缩为 ZIP。",
    },
    {
        "id": "manual_gates",
        "text": "人工审批、人工通看、剪映打开播放、手动对齐音视频字幕、保存与最终批准"
        "不能由自动验收或外部工具替代。",
    },
    {
        "id": "external_tools_isolated",
        "text": "外部 Skill/工具默认不是运行时依赖，不自动安装、不自动联网或上传；仅在用户明确要求时用于独立工作区，且不得修改冻结 take、成片、草稿、manifest 或证据，也不得绕过本 Skill 门控。",
    },
    {
        "id": "revision_isolation",
        "text": "冻结后修改项目书、样式、适配器脚本或素材必须重新审阅并新建版本，旧版本和旧 take 不得被悄悄污染。",
    },
    {
        "id": "master_style_readonly",
        "text": "T1/H1/T2/H3/T3 以锁定母版快照为唯一基准；一/二/三级标题各有固定锚点，用户母版草稿和原生剪映预设只读，不覆盖、不重装；草稿 JSON 与程序化预览必须同时通过母版视觉基准校验。",
    },
    {
        "id": "reframe_opt_in",
        "text": "全屏再取景默认关闭，仅项目显式声明 reframe_enabled: true 时允许；倍率 1.1–1.25、单次最多 4 秒、每段最多 1 个、覆盖不超过 25% 段，必须保留上下文，禁止输入框/登录框等首屏区域批量再取景。",
    },
]

PYTHON_MIN = "3.11"


def _read_requirements() -> list[str]:
    if not REQUIREMENTS_FILE.is_file():
        return []
    packages: list[str] = []
    for raw in REQUIREMENTS_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        packages.append(line)
    return packages


def _required_voice_names(tokens: dict[str, Any]) -> list[str]:
    return list(tokens.get("audio", {}).get("preferred_zh_cn_voices") or [])


def _environment_requirements(tokens: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "id": "os",
            "item": "Windows 10/11 x64",
            "required_for": "Windows TTS、OBS、剪映本地草稿与全流程",
            "threshold": "Windows 10/11 x64",
            "missing_action": "切换到受支持的 Windows 环境，或人工制作后通过导入接口进入后续流程。",
        },
        {
            "id": "python",
            "item": "Python",
            "required_for": "运行 dv.py 与 Skill 脚本",
            "threshold": f">= {PYTHON_MIN}",
            "missing_action": "安装 Python 3.11/3.12 并在 Skill 根目录运行 scripts/bootstrap.ps1 建立隔离 .venv。",
        },
        {
            "id": "python_packages",
            "item": "Skill Python 依赖",
            "required_for": "Pillow、PyYAML、Playwright、imageio-ffmpeg 等录制/渲染/验收依赖",
            "packages": _read_requirements(),
            "missing_action": "在 Skill 根目录运行 scripts/bootstrap.ps1，不混用系统 Python。",
        },
        {
            "id": "ffmpeg",
            "item": "FFmpeg",
            "required_for": "媒体归一、合成、字幕、响度与质检",
            "threshold": "DV_FFMPEG、imageio-ffmpeg 自动提供的可执行文件、可选的本地 assets/tools/ffmpeg.exe，或 PATH 中的 ffmpeg",
            "env": ["DV_FFMPEG"],
            "missing_action": "运行 scripts/bootstrap.ps1 安装 imageio-ffmpeg，或设置 DV_FFMPEG 指向可用 ffmpeg.exe。",
        },
        {
            "id": "chrome",
            "item": "Google Chrome 或 Microsoft Edge",
            "required_for": "browser/auto 路线的隔离后台捕获与预检",
            "threshold": "本机可用的 Chromium 内核浏览器；固定 1920×1080 视口、DPR 1",
            "env": ["DV_CHROME"],
            "missing_action": "安装官方 Chrome/Edge，或设置 DV_CHROME 指向浏览器可执行文件。",
        },
        {
            "id": "https_spki_pin",
            "item": "可选：精确 origin 的 TLS 叶证书 SPKI 固定校验",
            "required_for": "仅当目标开发环境证书链不受系统信任，且用户显式批准该 origin 的公钥指纹时",
            "threshold": "environment.tls_spki_sha256 使用 ${ENV:NAME} 引用 32 字节 SHA-256 Base64 指纹；仅对该确切 https:// origin 生效，预检与录制前都复核指纹及有效期",
            "env": [],
            "missing_action": "默认保持严格 HTTPS 校验；不要设置全局忽略证书错误。需要固定开发环境时，在本地 .env 写入叶证书 SPKI 指纹并在项目书引用。",
        },
        {
            "id": "obs",
            "item": "OBS Studio",
            "required_for": "capture_route=obs 的人工显示器录制",
            "threshold": "按本机实际安装版本实机验证；Profile 固定 1920×1080/30fps",
            "env": ["DV_OBS"],
            "missing_action": "从 https://obsproject.com/download 安装 OBS，或设置 DV_OBS；首次使用前必须预览并试录。",
        },
        {
            "id": "jianying",
            "item": "剪映专业版",
            "required_for": "可编辑本地草稿的目标版本实机打开、播放、原生保存与导出",
            "threshold": "Windows 剪映专业版，以目标机器实机验证为准",
            "env": ["DV_JIANYING", "DV_JIANYING_DRAFTS"],
            "missing_action": "安装 Windows 剪映专业版，或在 .env 设置 DV_JIANYING 与 DV_JIANYING_DRAFTS；不绕过会员/授权。",
        },
        {
            "id": "fonts",
            "item": "母版系统字体",
            "required_for": "母版 T1/H1/T2/H3/T3 文本样式与程序化审片预览",
            "threshold": "剪映系统字体 zh-hans.ttf 或 Windows 微软雅黑可用；不得静默回退 Noto",
            "missing_action": "安装剪映专业版或 Windows 中文字体（微软雅黑）；草稿与程序化预览统一沿用母版系统字体。",
        },
        {
            "id": "windows_tts",
            "item": "中文 Windows TTS 语音",
            "required_for": "默认离线配音与剪映人工替换前的计时骨架",
            "threshold": "任一已安装中文语音；项目指定 voice_name 时必须完全匹配",
            "preferred_voices": _required_voice_names(tokens),
            "missing_action": "在 Windows 设置 → 时间和语言 → 语音 → 添加语音中安装“中文（简体）”；用 dv preflight --list-voices 核对。",
        },
        {
            "id": "jianying_presets",
            "item": "T1/H1/T2/H3/T3 剪映文本预设",
            "required_for": "剪映界面中的统一样式（非阻断；用户母版和原生预设始终只读）",
            "threshold": "T1 主字幕 6 号靠下且文本框垂直居中 50%；H1 一级标题 9 号顶部居中锚点 (960,30)；T2 二级标题 7 号左上锚点 (22,93)；H3 三级标题 6 号左上锚点 (48,188)；T3 审校仅备注",
            "missing_action": "草稿自带锁定母版样式，无需安装；母版草稿和原生预设只读，dv presets --install 已禁用。",
        },
    ]


def load_external_catalog(path: Any = None) -> dict[str, Any]:
    catalog_path = EXTERNAL_CATALOG if path is None else path
    if not catalog_path.is_file():
        raise DVError(f"找不到外部 Skill 登记表：{catalog_path}")
    try:
        catalog = read_json(catalog_path)
    except Exception as exc:
        raise DVError(f"外部 Skill 登记表不是合法 JSON：{catalog_path}：{exc}") from exc
    if not isinstance(catalog, dict):
        raise DVError("外部 Skill 登记表顶层必须是 JSON 对象")
    skills = catalog.get("skills")
    if not isinstance(skills, list) or not skills:
        raise DVError("外部 Skill 登记表必须包含非空 skills 列表")
    policy = catalog.get("policy")
    if not isinstance(policy, dict):
        raise DVError("外部 Skill 登记表缺少 policy 对象")
    if policy.get("runtime_dependency") is not False:
        raise DVError("外部 Skill 登记表 policy.runtime_dependency 必须为 false")

    stage_labels = catalog.get("stage_labels") or {}
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    required_fields = (
        "id",
        "name",
        "url",
        "stars",
        "license",
        "review_depth",
        "stages",
        "use_when",
        "strengths",
        "borrowed",
        "integrated_as",
        "optional_use",
        "limits",
        "copy_policy",
    )
    for index, skill in enumerate(skills, 1):
        if not isinstance(skill, dict):
            raise DVError(f"外部 Skill 第 {index} 项必须是对象")
        missing = [key for key in required_fields if key not in skill]
        if missing:
            raise DVError(f"外部 Skill 第 {index} 项缺少字段：{', '.join(missing)}")
        sid = str(skill["id"]).strip()
        url = str(skill["url"]).strip()
        if not sid or sid in seen_ids:
            raise DVError(f"外部 Skill id 为空或重复：{sid or index}")
        if not url or url in seen_urls:
            raise DVError(f"外部 Skill URL 为空或重复：{url or index}")
        seen_ids.add(sid)
        seen_urls.add(url)
        if skill["review_depth"] not in {"deep", "overview", "link-only"}:
            raise DVError(f"外部 Skill {sid} 的 review_depth 不受支持：{skill['review_depth']}")
        if not isinstance(skill["stages"], list) or not skill["stages"]:
            raise DVError(f"外部 Skill {sid} 缺少 stages")
        unknown_stages = [stage for stage in skill["stages"] if stage_labels and stage not in stage_labels]
        if unknown_stages:
            raise DVError(f"外部 Skill {sid} 含未知 stage：{unknown_stages}")
    return catalog


def _external_summary(catalog: dict[str, Any]) -> dict[str, Any]:
    skills = catalog.get("skills") or []
    counts = {"total": len(skills), "deep": 0, "overview": 0, "link-only": 0}
    summaries: list[dict[str, Any]] = []
    for skill in skills:
        depth = str(skill.get("review_depth") or "link-only")
        if depth in counts:
            counts[depth] += 1
        summaries.append(
            {
                "id": skill["id"],
                "name": skill["name"],
                "url": skill["url"],
                "stars": skill["stars"],
                "license": skill["license"],
                "commit": skill.get("commit"),
                "review_depth": depth,
                "stages": skill["stages"],
                "copy_policy": skill["copy_policy"],
                "use_when": skill["use_when"],
            }
        )
    policy = catalog.get("policy") or {}
    return {
        "catalog": str(EXTERNAL_CATALOG.relative_to(SKILL_ROOT)).replace("\\", "/"),
        "catalog_sha256": sha256_file(EXTERNAL_CATALOG),
        "snapshot_date": catalog.get("snapshot_date"),
        "stage_labels": catalog.get("stage_labels") or {},
        "policy": {
            **policy,
            "runtime_dependency": False,
            "auto_install": False,
            "auto_network": False,
            "activation": policy.get("activation", "explicit-user-request-only"),
        },
        "counts": counts,
        "skills": summaries,
    }


def build_contract() -> dict[str, Any]:
    tokens = load_tokens()
    master = load_master_style()
    catalog = load_external_catalog()
    external = _external_summary(catalog)
    verification = tokens.get("verification", {})
    style_path = ASSETS / "styles" / "tokens.json"
    master_style_path = ASSETS / "styles" / "jianying-master.json"
    return {
        "schema": CONTRACT_SCHEMA,
        "contract_version": CONTRACT_VERSION,
        "skill": {
            "name": SKILL_NAME,
            "root_layout": ["SKILL.md", "scripts/dv.py", "scripts/dvlib/", "assets/", "references/"],
        },
        "maintenance": {
            "source_of_truth": [
                "scripts/dvlib/contract.py",
                "assets/styles/tokens.json",
                "assets/styles/jianying-master.json",
                "assets/research/external-skills.json",
                "requirements.txt",
                "scripts/dvlib/config.py",
                ".env.example",
            ],
            "verified_by": "tests/test_core.py::ContractTests",
            "note": (
                "本契约由运行时代码、tokens.json、jianying-master.json、外部 Skill 登记表和 requirements.txt 生成，"
                "并由测试校验命令覆盖、固定流程与阈值；不要只手改文档副本。"
            ),
            "style_path": str(style_path.relative_to(SKILL_ROOT)).replace("\\", "/"),
            "style_sha256": sha256_file(style_path),
            "master_style_path": str(master_style_path.relative_to(SKILL_ROOT)).replace("\\", "/"),
            "master_style_sha256": sha256_file(master_style_path),
            "master_style_profile": master["profile"],
            "combined_style_hash": style_hash(),
        },
        "fixed_flow": FIXED_FLOW,
        "conditional_flows": CONDITIONAL_FLOWS,
        "commands": COMMAND_SPECS,
        "exit_codes": EXIT_CODES,
        "configuration": {
            "env_file": ".env",
            "template": ".env.example",
            "override": "DV_ENV_FILE",
            "precedence": ["process_environment", "env_file", "auto_detect"],
            "variables": [
                "DV_FFMPEG",
                "DV_CHROME",
                "DV_OBS",
                "DV_JIANYING",
                "DV_JIANYING_DRAFTS",
            ],
            "project_secret_syntax": "${ENV:NAME}",
            "committed": False,
        },
        "environment": _environment_requirements(tokens),
        "immutable_redlines": REDLINES,
        "quality_advisory": {
            "blocking": False,
            "static_hint_seconds": float(verification.get("static_hint_seconds", 5.0)),
            "silence_hint_seconds": float(verification.get("silence_hint_seconds", 5.0)),
            "contact_sheet_max_frames": int(verification.get("contact_sheet_max_frames", 24)),
            "checks": ["long_static_hold", "long_silence_gap", "unmapped_segment"],
            "limit": "自动扫描只定位人工复核点；0 命中不等于业务、构图或表达正确。",
        },
        "delivery_policy": {
            "zip": bool(tokens.get("delivery", {}).get("zip", False)),
            "allowed_themes": list(tokens.get("delivery", {}).get("allowed_themes") or []),
            "manual_review_required": True,
            "jianying_gui_automation": False,
            "jianying_encrypted_draft_rewrite": False,
        },
        "external_skills": external,
    }


def external_skill_detail(skill_id: str) -> dict[str, Any]:
    catalog = load_external_catalog()
    wanted = skill_id.strip().lower()
    for skill in catalog["skills"]:
        if str(skill.get("id", "")).lower() == wanted:
            return {
                "schema": CONTRACT_SCHEMA,
                "snapshot_date": catalog.get("snapshot_date"),
                "policy": {
                    **(catalog.get("policy") or {}),
                    "runtime_dependency": False,
                    "auto_install": False,
                    "auto_network": False,
                },
                "skill": skill,
            }
    known = "、".join(str(item.get("id")) for item in catalog["skills"])
    raise DVError(f"未登记的外部 Skill：{skill_id}。已登记：{known}")


def list_external_skills() -> dict[str, Any]:
    catalog = load_external_catalog()
    return {
        "schema": CONTRACT_SCHEMA,
        "snapshot_date": catalog.get("snapshot_date"),
        "policy": {
            **(catalog.get("policy") or {}),
            "runtime_dependency": False,
            "auto_install": False,
            "auto_network": False,
        },
        "counts": _external_summary(catalog)["counts"],
        "skills": catalog["skills"],
    }


def format_contract(contract: dict[str, Any]) -> str:
    flow = " → ".join(
        "/".join(step["commands"]) if step["commands"] else f"[{step['step']}]"
        for step in contract["fixed_flow"]
    )
    ext = contract["external_skills"]
    counts = ext["counts"]
    lines = [
        f"{contract['skill']['name']} 契约 v{contract['contract_version']}（schema {contract['schema']}）",
        f"固定流程：{flow}",
        f"命令数：{len(contract['commands'])}；环境要求：{len(contract['environment'])} 项；红线：{len(contract['immutable_redlines'])} 条",
        (
            f"质量提示：静止≥{contract['quality_advisory']['static_hint_seconds']:g}s、"
            f"静音≥{contract['quality_advisory']['silence_hint_seconds']:g}s "
            "与未映射片段仅作非阻断审片提示"
        ),
        (
            f"外部 Skill：{counts['total']} 项（deep {counts['deep']} / overview {counts['overview']} / "
            f"link-only {counts['link-only']}），快照 {ext['snapshot_date']}；"
            "默认不是运行时依赖，不自动安装、不自动联网"
        ),
        f"外部目录：{ext['catalog']}",
        "完整机器契约：dv contract --json；单个外链详情：dv contract --external <id>",
    ]
    return "\n".join(lines)


def format_external_list(payload: dict[str, Any]) -> str:
    lines = [
        f"外部 Skill 登记（快照 {payload.get('snapshot_date')}；默认不依赖、不自动安装）：",
    ]
    for skill in payload.get("skills", []):
        lines.append(
            f"- {skill['id']} | {skill['review_depth']} | {skill['license']} | "
            f"{skill['stars']} | {skill['url']}"
        )
    return "\n".join(lines)
