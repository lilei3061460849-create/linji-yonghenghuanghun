"""角色卡存档：自定义角色的「保存 / 修改 / 删除」。

设计口径：

* 只存**配方**，不存引擎对象——名字、血限/法限、资源、道纹、遗物、消耗品；
  开局时再按配方现场构造实体，避免把某个版本的运行时对象序列化进存档；
* 统一档案单文件 JSON（默认 ``data/character_archive.json``，可用环境变量
  ``LINJI_CHARACTERS_FILE`` 覆盖）中 source="manual" 条目——与通关封存母板
  （source="seal"）同住一份（E1）；写入走「临时文件 + os.replace」，断电不会写坏。
* 只允许本进程写入，读改写全程持锁；同名不合并，按 ``id`` 区分。

统一档案提交进仓库（换设备不丢），但内容是玩家本地数据，不是规则事实源。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = ROOT / "data" / "character_archive.json"

#: 单文件最多保留多少张角色卡（防止前端循环写入把文件撑爆）。
MAX_CHARACTERS = 80

_LOCK = threading.RLock()


def storage_path() -> Path:
    override = os.environ.get("LINJI_CHARACTERS_FILE", "").strip()
    return Path(override) if override else DEFAULT_PATH


def _read_file_payload() -> dict[str, Any]:
    """统一档案原始 payload；文件缺失/损坏时按空对象处理（不静默覆盖坏文件）。"""
    path = storage_path()
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def read_archive_entries() -> list[dict[str, Any]]:
    """统一档案全部条目 [{id, source, tier?, card?/snapshot?}]。

    兼容旧角色卡文件格式 {"characters": [...]}：现场合成 source="manual" 条目，
    下一次写入即迁移为统一格式。"""
    raw = _read_file_payload()
    entries = raw.get("archives")
    if isinstance(entries, list):
        return [e for e in entries if isinstance(e, dict)]
    out: list[dict[str, Any]] = []
    for card in raw.get("characters") or []:
        if isinstance(card, dict) and card.get("id"):
            out.append({"id": card["id"], "source": "manual", "card": card})
    return out


def _read() -> list[dict[str, Any]]:
    """读取全部手动角色卡（统一档案 source="manual" 条目的 card）。"""
    return [e["card"] for e in read_archive_entries()
            if e.get("source") == "manual" and isinstance(e.get("card"), dict)
            and e["card"].get("id")]


def _persist_entries(entries: list[dict[str, Any]]) -> None:
    """把统一档案条目整体写回（manual/seal 共用）；顶层兼容键保留。"""
    path = storage_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {"version": 1, "archives": entries}
    raw = _read_file_payload()
    if raw.get("death_book_wisdom"):
        payload["death_book_wisdom"] = raw["death_book_wisdom"]
    handle, temp_name = tempfile.mkstemp(prefix=".characters-", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def _write(characters: list[dict[str, Any]]) -> None:
    """写回统一档案：只替换 manual 条目，封存母板条目与顶层兼容键原样保留。"""
    kept = [e for e in read_archive_entries() if e.get("source") != "manual"]
    entries = ([{"id": c.get("id") or "", "source": "manual", "card": c} for c in characters]
               + kept)
    _persist_entries(entries)


def list_characters() -> list[dict[str, Any]]:
    """按最近修改时间倒序返回全部角色卡。"""
    with _LOCK:
        characters = _read()
    characters.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return characters


def get_character(character_id: str) -> dict[str, Any] | None:
    with _LOCK:
        for item in _read():
            if item.get("id") == character_id:
                return item
    return None


def save_character(sheet: dict[str, Any]) -> dict[str, Any]:
    """新增或按 ``id`` 更新一张角色卡，返回落盘后的完整记录。"""
    if not isinstance(sheet, dict):
        raise ValueError("角色卡必须是对象")
    name = str(sheet.get("name") or "").strip()
    if not name:
        raise ValueError("角色名不能为空")
    if len(name) > 12:
        raise ValueError("角色名最多 12 个字")

    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    with _LOCK:
        characters = _read()
        character_id = str(sheet.get("id") or "").strip()
        existing = next((item for item in characters if item.get("id") == character_id), None)
        record = dict(sheet)
        if existing is None:
            if len(characters) >= MAX_CHARACTERS:
                raise ValueError(f"角色卡最多 {MAX_CHARACTERS} 张，请先删除一些")
            character_id = uuid.uuid4().hex[:12]
            record["created_at"] = now
        else:
            record["created_at"] = existing.get("created_at") or now
        record["id"] = character_id
        record["name"] = name
        record["updated_at"] = now
        characters = [item for item in characters if item.get("id") != character_id]
        characters.append(record)
        _write(characters)
    return record


def delete_character(character_id: str) -> bool:
    if not character_id:
        raise ValueError("缺少角色 id")
    with _LOCK:
        characters = _read()
        kept = [item for item in characters if item.get("id") != character_id]
        if len(kept) == len(characters):
            return False
        _write(kept)
    return True


# ---------------------------------------------------------------- 封存母板条目


def get_seal_entry(archive_id: str) -> dict[str, Any] | None:
    """按 id 取封存母板条目深拷贝（含 snapshot）；不存在返回 None。"""
    import copy as _copy
    wanted = str(archive_id or "")
    if not wanted:
        return None
    with _LOCK:
        for entry in read_archive_entries():
            if entry.get("source") == "seal" and str(entry.get("id") or "") == wanted:
                return _copy.deepcopy(entry)
    return None


def update_seal_snapshot(archive_id: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    """把校验后的快照写回同一封存母板条目（manual 条目不动）；条目不存在抛 ValueError。"""
    import copy as _copy
    wanted = str(archive_id or "")
    with _LOCK:
        entries = read_archive_entries()
        for entry in entries:
            if entry.get("source") == "seal" and str(entry.get("id") or "") == wanted:
                entry["snapshot"] = _copy.deepcopy(snapshot)
                _persist_entries(entries)
                return _copy.deepcopy(entry)
    raise ValueError(f"封存母板不存在：统一档案中没有 id={wanted}")


def delete_seal(archive_id: str) -> bool:
    """删除一张封存母板；不存在返回 False。不影响手动卡与跨轮回进度。"""
    wanted = str(archive_id or "")
    if not wanted:
        return False
    with _LOCK:
        entries = read_archive_entries()
        kept = [e for e in entries
                if not (e.get("source") == "seal" and str(e.get("id") or "") == wanted)]
        if len(kept) == len(entries):
            return False
        _persist_entries(kept)
    return True
