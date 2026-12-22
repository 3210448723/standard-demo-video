# 第三方组件

- `assets/fonts/NotoSansCJKsc-Regular.otf`、`NotoSansCJKsc-Bold.otf`：Noto Sans CJK SC，SIL Open Font License 1.1；许可文本见 `assets/fonts/OFL.txt`。仅作参考资产，不是母版默认字体；母版 T1/H1/T2/H3/T3 使用剪映自带系统字体 `zh-hans.ttf`（缺失时回退 Windows 微软雅黑 `msyh.ttc`）。
- `imageio-ffmpeg==0.6.0`（BSD-2-Clause）：由 `scripts/bootstrap.ps1` 安装，为运行期提供 FFmpeg 可执行文件；其所含 FFmpeg 二进制适用 FFmpeg 上游许可。仓库不提交 FFmpeg 可执行文件，可用 `DV_FFMPEG` 替换为本机其他版本。
- `scripts/vendor/pyJianYingDraft/`：pyJianYingDraft 源码，Apache License 2.0；许可文本见 `scripts/vendor/LICENSE`。仅用于生成新的可编辑草稿，不处理剪映加密草稿或授权校验。
- Python 依赖见根目录 `requirements.txt`，由 `scripts/bootstrap.ps1` 安装到 Skill 专用 `.venv`，不复制进交付物。
- 外部公开 Skill 调研项目（`assets/research/external-skills.json`、`references/external-skills.md`）仅作外链参考，当前未打包其源码或资产；实际复用前须按登记表核对许可、提交与安全边界。
