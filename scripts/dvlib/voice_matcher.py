from __future__ import annotations

from pathlib import Path
from typing import Any

from .common import GateError, load_tokens, now_utc, read_json, sha256_file, write_json
from .media import normalize_wav, wav_dynamics, wav_info
from .project import get_release


REFERENCE_DIR_NAME = "reference_voice"


def _normalize_candidate(
    source: Path,
    target_dir: Path,
    tokens: dict[str, Any],
) -> dict[str, Any]:
    target = target_dir / f"candidate_{sha256_file(source)[:16]}.wav"
    if not target.is_file():
        normalize_wav(
            source,
            target,
            sample_rate=tokens["audio"]["sample_rate"],
            channels=tokens["audio"]["channels"],
        )
    info = wav_info(target)
    if info["duration"] <= 0.05:
        raise GateError(f"候选配音无法解码或过短：{source}")
    dynamics = wav_dynamics(target)
    if dynamics.get("silent") is not False:
        raise GateError(
            f"候选配音疑似静音或无法分析：peak={dynamics.get('peak_db')} dBFS，"
            f"rms={dynamics.get('rms_db')} dBFS：{source}"
        )
    return {
        "source_path": str(source),
        "normalized_path": str(target),
        "source_sha256": sha256_file(source),
        "normalized_sha256": sha256_file(target),
        "duration": float(info["duration"]),
        "peak_db": dynamics.get("peak_db"),
        "rms_db": dynamics.get("rms_db"),
    }


def collect_candidates(
    source_dir: Path,
    target_dir: Path,
    tokens: dict[str, Any],
) -> list[dict[str, Any]]:
    if not source_dir.is_dir():
        raise GateError(f"配音来源目录不存在：{source_dir}")
    files = sorted(
        (path for path in source_dir.iterdir() if path.is_file() and path.suffix.lower() == ".wav"),
        key=lambda path: path.name,
    )
    if not files:
        raise GateError(f"配音来源目录没有 WAV 文件：{source_dir}")
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for source in files:
        candidate = _normalize_candidate(source, target_dir, tokens)
        if candidate["source_sha256"] in seen:
            continue
        seen.add(candidate["source_sha256"])
        candidates.append(candidate)
    if not candidates:
        raise GateError(f"没有可导入的候选配音：{source_dir}")
    return candidates


def _flat_segments(project: dict[str, Any]) -> list[dict[str, Any]]:
    flat: list[dict[str, Any]] = []
    for chapter in project["chapters"]:
        flat.extend(chapter["segments"])
    return flat


def _segment_id_from_filename(name: str, segment_ids: list[str]) -> str | None:
    """Return the segment id embedded in a clip filename, if present."""
    for sid in segment_ids:
        if sid in name:
            return sid
    return None


def infer_order_from_filenames(
    candidates: list[dict[str, Any]],
    flat_segments: list[dict[str, Any]],
) -> list[str] | None:
    """Infer clip generation order from ordered filenames (e.g. 01_S401-001.wav).

    Returns a list of segment ids in clip order, or None when the filenames do
    not carry a reliable, unique, complete order.
    """
    segment_ids = [segment["id"] for segment in flat_segments]
    inferred: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        sid = _segment_id_from_filename(Path(candidate["source_path"]).name, segment_ids)
        if sid is None or sid in seen:
            return None
        seen.add(sid)
        inferred.append(sid)
    if set(inferred) != set(segment_ids):
        return None
    return inferred


def _load_reference_durations(project: dict[str, Any], release_dir: Path) -> dict[str, float]:
    """Load per-segment reference TTS durations for duration-sort binding.

    Reads ``.demo-video/jianying_voice/reference_voice/manifest.json`` when
    available; otherwise derives durations from the reference WAV files. The
    returned dict maps segment_id -> duration in seconds.
    """
    root = Path(project["_root"])
    matcher_dir = root / ".demo-video" / "jianying_voice" / REFERENCE_DIR_NAME
    manifest = matcher_dir / "manifest.json"
    durations: dict[str, float] = {}
    if manifest.is_file():
        try:
            payload = read_json(manifest)
            for row in payload.get("segments", []):
                sid = str(row.get("id") or "").strip()
                dur = row.get("duration")
                if sid and isinstance(dur, (int, float)):
                    durations[sid] = float(dur)
        except Exception:
            durations = {}
    if not durations and matcher_dir.is_dir():
        for wav in sorted(matcher_dir.glob("*.wav")):
            info = wav_info(wav)
            if info["duration"] > 0:
                durations[wav.stem] = float(info["duration"])
    if not durations:
        raise GateError(
            f"缺少参考配音时长：{matcher_dir} 不存在或无法读取；"
            "时长排序绑定需要先生成 Windows TTS 参考骨架。"
        )
    return durations


def match_candidates_to_segments_by_duration(
    candidates: list[dict[str, Any]],
    project: dict[str, Any],
    reference_durations: dict[str, float],
    *,
    ratio_min: float,
    ratio_max: float,
    tie_break: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Bind clips to segments by duration order; never guess by acoustics.

    Sorts both the reference TTS durations and the candidate durations in
    ascending order and pairs the k-th shortest candidate with the k-th
    shortest segment. The candidate/reference duration ratio must stay within
    [ratio_min, ratio_max] for every pair, otherwise the binding is rejected.

    When candidate durations tie, the pairing is ambiguous. ``tie_break``
    maps ``segment_id -> normalized candidate filename`` and must explicitly
    resolve every tied group; otherwise the binding is rejected.
    """
    flat_segments = _flat_segments(project)
    segment_by_id = {segment["id"]: segment for segment in flat_segments}
    if len(candidates) != len(flat_segments):
        raise GateError(
            f"片段数量({len(candidates)})与字幕段数量({len(flat_segments)})不一致；"
            "时长排序绑定要求数量完全相等。"
        )
    missing = sorted(set(segment_by_id) - set(reference_durations))
    extra = sorted(set(reference_durations) - set(segment_by_id))
    if missing:
        raise GateError(f"参考配音时长缺少 segment：{', '.join(missing)}")
    if extra:
        raise GateError(f"参考配音时长包含项目外 segment：{', '.join(extra)}")
    ref_items = sorted(
        segment_by_id, key=lambda sid: reference_durations[sid]
    )
    cand_items = sorted(
        candidates, key=lambda c: c["duration"]
    )
    if len(ref_items) != len(cand_items):
        raise GateError(
            f"参考时长数量({len(ref_items)})与候选片段数量({len(cand_items)})不一致。"
        )
    if len({round(reference_durations[sid], 6) for sid in ref_items}) != len(ref_items):
        raise GateError(
            "参考配音时长存在重复，时长排序无法唯一确定对应关系；"
            "请改用 --order 显式指定生成顺序。"
        )
    if len({round(c["duration"], 6) for c in cand_items}) != len(cand_items):
        if not tie_break:
            raise GateError(
                "候选配音时长存在重复，时长排序无法唯一确定对应关系；"
                "请用 --tie-break 显式指定歧义段对应的片段，或改用 --order。"
            )
    mapping: list[dict[str, Any]] = []
    used_paths: set[str] = set()
    n = len(ref_items)
    i = 0
    while i < n:
        j = i
        while (
            j + 1 < n
            and abs(cand_items[j + 1]["duration"] - cand_items[i]["duration"]) < 1e-9
        ):
            j += 1
        group_cands = cand_items[i : j + 1]
        group_sids = ref_items[i : j + 1]
        if len(group_cands) == 1:
            sid = group_sids[0]
            cand = group_cands[0]
            ref_duration = reference_durations[sid]
            cand_duration = cand["duration"]
            ratio = cand_duration / ref_duration if ref_duration > 0 else 0.0
            if not (ratio_min <= ratio <= ratio_max):
                raise GateError(
                    f"{sid} 的候选/参考时长比 {ratio:.3f} 超出门控区间 "
                    f"[{ratio_min:.3f}, {ratio_max:.3f}]"
                    f"（候选 {cand_duration:.2f}s / 参考 {ref_duration:.2f}s）；"
                    "请改用 --order 显式指定生成顺序。"
                )
            mapping.append(
                {
                    "segment_id": sid,
                    "candidate_path": cand["normalized_path"],
                    "source_path": cand["source_path"],
                    "source_sha256": cand["source_sha256"],
                    "normalized_sha256": cand["normalized_sha256"],
                    "duration": cand["duration"],
                    "reference_duration": ref_duration,
                    "ratio": ratio,
                    "binding": "duration_sort",
                }
            )
            used_paths.add(cand["normalized_path"])
            i = j + 1
            continue
        # Tie group: resolve via explicit tie_break, never guess.
        if not tie_break:
            raise GateError(
                f"第 {i + 1}–{j + 1} 个片段时长相同（{cand_items[i]['duration']:.3f}s），"
                "时长排序无法唯一确定对应关系；请用 --tie-break 显式指定。"
            )
        group_by_path = {Path(c["normalized_path"]).name: c for c in group_cands}
        used_in_group: set[str] = set()
        for sid in group_sids:
            if sid not in tie_break:
                raise GateError(
                    f"歧义段 {sid} 缺少 --tie-break 指定，时长相同无法自动绑定。"
                )
            target = Path(tie_break[sid]).name
            cand = group_by_path.get(target)
            if cand is None:
                raise GateError(
                    f"{sid} 的 --tie-break 指向的片段不在本时长相同组内：{target}"
                )
            if target in used_in_group:
                raise GateError(
                    f"{sid} 的 --tie-break 指向的片段 {target} 在歧义组内被重复指定。"
                )
            used_in_group.add(target)
            ref_duration = reference_durations[sid]
            cand_duration = cand["duration"]
            ratio = cand_duration / ref_duration if ref_duration > 0 else 0.0
            if not (ratio_min <= ratio <= ratio_max):
                raise GateError(
                    f"{sid} 的候选/参考时长比 {ratio:.3f} 超出门控区间 "
                    f"[{ratio_min:.3f}, {ratio_max:.3f}]"
                    f"（候选 {cand_duration:.2f}s / 参考 {ref_duration:.2f}s）。"
                )
            mapping.append(
                {
                    "segment_id": sid,
                    "candidate_path": cand["normalized_path"],
                    "source_path": cand["source_path"],
                    "source_sha256": cand["source_sha256"],
                    "normalized_sha256": cand["normalized_sha256"],
                    "duration": cand["duration"],
                    "reference_duration": ref_duration,
                    "ratio": ratio,
                    "binding": "duration_sort",
                }
            )
            used_paths.add(cand["normalized_path"])
        i = j + 1
    mapping.sort(key=lambda row: row["segment_id"])
    return mapping


def match_candidates_to_segments(
    candidates: list[dict[str, Any]],
    project: dict[str, Any],
    *,
    order: list[str] | None = None,
    binding: str = "auto",
    reference_durations: dict[str, float] | None = None,
    tie_break: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Bind clips to segments by generation order or duration sort.

    Binding strategies:

    * ``"order"`` — bind by explicit ``order`` or ordered filenames; blocks
      when neither source is available.
    * ``"duration"`` — bind by duration sort (k-th shortest to k-th shortest)
      using per-segment reference TTS durations; never guesses by acoustics.
      Ties among equal-duration candidates require explicit ``tie_break``.
    * ``"auto"`` (default) — use order when available, fall back to duration
      sort otherwise.
    """
    flat_segments = _flat_segments(project)
    segment_by_id = {segment["id"]: segment for segment in flat_segments}
    if len(candidates) != len(flat_segments):
        raise GateError(
            f"片段数量({len(candidates)})与字幕段数量({len(flat_segments)})不一致；"
            "绑定要求数量完全相等。"
        )
    if binding not in ("auto", "order", "duration"):
        raise GateError(f"未知绑定方式 {binding!r}；可选 auto、order、duration。")

    def _bind_by_order() -> list[dict[str, Any]]:
        resolved = order if order is not None else infer_order_from_filenames(
            candidates, flat_segments
        )
        if not resolved:
            raise GateError(
                "无法确定新闻女声片段的生成顺序。请用 --order 按生成顺序指定 segment_id"
                "（逗号分隔），或把片段按顺序命名（如 01_S401-001.wav、02_S401-002.wav）。"
            )
        if len(resolved) != len(flat_segments):
            raise GateError(
                f"--order 提供了 {len(resolved)} 个 segment，但项目有 {len(flat_segments)} 段；"
                "数量必须一致。"
            )
        if set(resolved) != set(segment_by_id):
            missing = sorted(set(segment_by_id) - set(resolved))
            extra = sorted(set(resolved) - set(segment_by_id))
            detail = []
            if missing:
                detail.append(f"缺少：{', '.join(missing)}")
            if extra:
                detail.append(f"多余：{', '.join(extra)}")
            raise GateError("--order 与项目字幕段不匹配：" + "；".join(detail))
        if len(set(resolved)) != len(resolved):
            raise GateError("--order 存在重复 segment，无法按顺序唯一绑定。")
        mapping: list[dict[str, Any]] = []
        for candidate, sid in zip(candidates, resolved):
            mapping.append(
                {
                    "segment_id": sid,
                    "candidate_path": candidate["normalized_path"],
                    "source_path": candidate["source_path"],
                    "source_sha256": candidate["source_sha256"],
                    "normalized_sha256": candidate["normalized_sha256"],
                    "duration": candidate["duration"],
                    "binding": "order",
                }
            )
        mapping.sort(key=lambda row: row["segment_id"])
        return mapping

    if binding == "order":
        return _bind_by_order()
    if binding == "duration":
        tokens = load_tokens()
        refs = reference_durations
        if refs is None:
            refs = _load_reference_durations(project, Path(project["_root"]))
        return match_candidates_to_segments_by_duration(
            candidates,
            project,
            refs,
            ratio_min=float(tokens["audio"]["final_voice_duration_ratio_min"]),
            ratio_max=float(tokens["audio"]["final_voice_duration_ratio_max"]),
            tie_break=tie_break,
        )
    # auto: prefer order, fall back to duration sort.
    if order is not None or infer_order_from_filenames(candidates, flat_segments):
        return _bind_by_order()
    tokens = load_tokens()
    refs = reference_durations
    if refs is None:
        refs = _load_reference_durations(project, Path(project["_root"]))
    return match_candidates_to_segments_by_duration(
        candidates,
        project,
        refs,
        ratio_min=float(tokens["audio"]["final_voice_duration_ratio_min"]),
        ratio_max=float(tokens["audio"]["final_voice_duration_ratio_max"]),
        tie_break=tie_break,
    )


def build_mapping_report(
    project_value: str | Path,
    mapping: list[dict[str, Any]],
    *,
    voice_name: str,
    sources: list[str],
) -> dict[str, Any]:
    contract, _, _ = get_release(project_value)
    return {
        "schema": 2,
        "release_id": contract["release_id"],
        "voice_name": voice_name,
        "sources": sources,
        "created_at": now_utc(),
        "status": "draft",
        "segments": mapping,
    }


def prepare_jianying_voice(
    project_value: str | Path,
    *,
    draft_dir: str | Path | None = None,
    voice_dir: str | Path | None = None,
    voice_name: str = "新闻女声",
    apply: bool = False,
    approved_by: str = "",
    order: list[str] | None = None,
    binding: str = "auto",
    tie_break: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Collect Jianying voice clips, bind to segments, and optionally apply overrides.

    Without ``apply`` only writes ``.demo-video/voice_mapping.json`` for human review.
    With ``apply=True`` and ``approved_by`` validates the mapping and writes overrides.

    Clips are bound by generation order (``order`` or ordered filenames) when
    available, or by duration sort (k-th shortest candidate to k-th shortest
    reference segment) otherwise. Ties among equal-duration candidates must be
    resolved explicitly via ``tie_break``. Never guesses by acoustic matching.
    """
    contract, project, release_dir = get_release(project_value)
    tokens = load_tokens()
    root = Path(project["_root"])
    matcher_dir = root / ".demo-video" / "jianying_voice"
    candidate_dir = matcher_dir / "candidates"
    matcher_dir.mkdir(parents=True, exist_ok=True)

    # Determine source directories.
    sources: list[str] = []
    source_dirs: list[Path] = []
    if draft_dir:
        d = Path(draft_dir).expanduser().resolve()
        text_reading = d / "textReading"
        if text_reading.is_dir():
            sources.append(str(text_reading))
            source_dirs.append(text_reading)
    if voice_dir:
        vd = Path(voice_dir).expanduser().resolve()
        if vd.is_dir():
            sources.append(str(vd))
            source_dirs.append(vd)
    if not source_dirs:
        raise GateError(
            "未指定配音来源。请用 --draft 指向含 textReading/ 的剪映草稿目录，"
            "或用 --voice-dir 指向手动导出的 WAV 目录。"
        )

    # Collect all candidates from all source dirs (deduplicated by source hash).
    seen_hashes: set[str] = set()
    all_candidates: list[dict[str, Any]] = []
    for sd in source_dirs:
        for cand in collect_candidates(sd, candidate_dir, tokens):
            if cand["source_sha256"] not in seen_hashes:
                seen_hashes.add(cand["source_sha256"])
                all_candidates.append(cand)
    if not all_candidates:
        raise GateError("未找到任何可用的 WAV 候选配音。")

    # Bind candidates to segments by generation order or duration sort.
    mapping = match_candidates_to_segments(
        all_candidates,
        project,
        order=order,
        binding=binding,
        tie_break=tie_break,
    )

    # Build and write mapping report.
    report = build_mapping_report(project_value, mapping, voice_name=voice_name, sources=sources)
    mapping_path = root / ".demo-video" / "voice_mapping.json"
    write_json(mapping_path, report)

    result: dict[str, Any] = {
        "release_id": contract["release_id"],
        "voice_name": voice_name,
        "sources": sources,
        "candidate_count": len(all_candidates),
        "segment_count": len(mapping),
        "mapping": str(mapping_path),
        "order": order,
        "binding": binding,
        "tie_break": tie_break,
        "status": "draft",
        "note": (
            "已按生成顺序绑定，请审阅 voice_mapping.json 后加 --apply --approved-by 写入配音覆盖。"
            if binding != "duration"
            else "已按时长排序绑定，请审阅 voice_mapping.json 中每段比值后加 --apply --approved-by 写入配音覆盖。"
        ),
    }

    if not apply:
        return result

    # Apply mode: validate and write overrides.
    if not approved_by.strip():
        raise GateError("--apply 需要 --approved-by 填写审阅人")

    # Check all mapping entries are non-silent and valid.
    for row in mapping:
        norm_path = Path(row["candidate_path"])
        if not norm_path.is_file():
            raise GateError(f"{row['segment_id']} 的导入配音文件不存在：{norm_path}")
        info = wav_info(norm_path)
        if info["duration"] <= 0.05:
            raise GateError(f"{row['segment_id']} 的导入配音过短：{norm_path}")
        dynamics = wav_dynamics(norm_path)
        if dynamics.get("silent") is not False:
            raise GateError(
                f"{row['segment_id']} 的导入配音疑似静音："
                f"peak={dynamics.get('peak_db')} dBFS，rms={dynamics.get('rms_db')} dBFS"
            )

    # Use narrator.apply_imported_voice_mapping to write overrides.
    from .narrator import apply_imported_voice_mapping

    applied = apply_imported_voice_mapping(
        project_value,
        report,
        approved_by=approved_by,
        voice_name=voice_name,
    )
    result.update(applied)
    result["status"] = "applied"
    result["note"] = "配音覆盖已写入；下次 voice/render/draft/verify 会按真实音频时长重排。"
    return result
