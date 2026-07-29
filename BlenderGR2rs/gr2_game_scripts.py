"""Metin2 script helpers for MSM, MSA, and motlist files."""

import json
import os
import re
from typing import Dict, Iterable, List, Optional


_TOKEN_RE = re.compile(r'"(?:\\.|[^"])*"|[^\s{}]+')


def _strip_comment(line: str) -> str:
    quoted = False
    index = 0
    while index < len(line):
        char = line[index]
        if char == '"':
            quoted = not quoted
        if not quoted and char == '/' and index + 1 < len(line) and line[index + 1] == '/':
            return line[:index]
        index += 1
    return line


def _line_tokens(line: str) -> List[str]:
    values = []
    for match in _TOKEN_RE.finditer(line):
        token = match.group(0)
        if len(token) >= 2 and token[0] == '"' and token[-1] == '"':
            token = token[1:-1].replace('\\"', '"')
        values.append(token)
    return values


def _parse_tree(text: str) -> Dict:
    root = {"name": "root", "tokens": {}, "children": []}
    stack = [root]
    pending_group = ""
    for raw_line in text.splitlines():
        line = _strip_comment(raw_line).strip()
        if not line:
            continue
        if line == "{":
            if pending_group:
                node = {"name": pending_group, "tokens": {}, "children": []}
                stack[-1]["children"].append(node)
                stack.append(node)
                pending_group = ""
            continue
        if line == "}":
            if len(stack) > 1:
                stack.pop()
            pending_group = ""
            continue

        tokens = _line_tokens(line)
        if not tokens:
            continue
        if tokens[0].lower() == "group" and len(tokens) >= 2:
            pending_group = tokens[1]
            if "{" in line:
                node = {"name": pending_group, "tokens": {}, "children": []}
                stack[-1]["children"].append(node)
                stack.append(node)
                pending_group = ""
            continue

        stack[-1]["tokens"][tokens[0].lower()] = tokens[1:]
    return root


def _child(node: Dict, name: str) -> Optional[Dict]:
    target = name.lower()
    for item in node.get("children", []):
        if str(item.get("name", "")).lower() == target:
            return item
    return None


def _children_prefix(node: Dict, prefix: str) -> Iterable[Dict]:
    target = prefix.lower()
    for item in node.get("children", []):
        if str(item.get("name", "")).lower().startswith(target):
            yield item


def _string(node: Dict, key: str, default: str = "") -> str:
    values = node.get("tokens", {}).get(key.lower())
    return str(values[0]) if values else default


def _int(node: Dict, key: str, default: int = 0) -> int:
    try:
        return int(float(_string(node, key, str(default))))
    except (TypeError, ValueError):
        return default


def _float(node: Dict, key: str, default: float = 0.0) -> float:
    try:
        return float(_string(node, key, str(default)))
    except (TypeError, ValueError):
        return default


def _vector(node: Dict, key: str, size: int = 3) -> List[float]:
    values = node.get("tokens", {}).get(key.lower()) or []
    result = []
    for index in range(size):
        try:
            result.append(float(values[index]))
        except (IndexError, TypeError, ValueError):
            result.append(0.0)
    return result


def _normalize_path(value: str) -> str:
    return os.path.normpath(str(value or "").replace("/", os.sep).replace("\\", os.sep))


def resolve_script_path(value: str, base_dir: str = "") -> str:
    value = str(value or "").strip()
    if not value:
        return ""
    normalized = _normalize_path(value)
    if os.path.isabs(normalized):
        if os.path.exists(normalized):
            return normalized
        fallback = os.path.join(base_dir, os.path.basename(normalized)) if base_dir else normalized
        return os.path.normpath(fallback)
    return os.path.normpath(os.path.join(base_dir, normalized)) if base_dir else normalized


def _read_text(path: str) -> str:
    for encoding in ("utf-8-sig", "cp1254", "cp1252", "latin-1"):
        try:
            with open(path, "r", encoding=encoding) as handle:
                return handle.read()
        except UnicodeDecodeError:
            continue
    with open(path, "r", encoding="latin-1", errors="replace") as handle:
        return handle.read()


def parse_msm(path: str) -> Dict:
    path = os.path.abspath(path)
    base_dir = os.path.dirname(path)
    root = _parse_tree(_read_text(path))
    result = {
        "path": path,
        "base_model": resolve_script_path(_string(root, "basemodelfilename"), base_dir),
        "motion_list": resolve_script_path(_string(root, "motionlistfilename", "motlist.txt"), base_dir),
        "shape_data": [],
        "attaching_data": [],
    }

    shape_group = _child(root, "ShapeData")
    if shape_group:
        path_name = _string(shape_group, "pathname", base_dir)
        shape_base = resolve_script_path(path_name, base_dir)
        for shape in _children_prefix(shape_group, "ShapeData"):
            shape_record = {
                "index": _int(shape, "shapeindex", -1),
                "model": resolve_script_path(_string(shape, "model") or _string(shape, "local_model"), shape_base),
                "source_skins": [],
                "target_skins": [],
            }
            for suffix in [""] + [str(index) for index in range(2, 10)]:
                source_key = f"sourceskin{suffix}"
                target_key = f"targetskin{suffix}"
                local_source_key = f"local_sourceskin{suffix}"
                local_target_key = f"local_targetskin{suffix}"
                source = _string(shape, source_key) or _string(shape, local_source_key)
                target = _string(shape, target_key) or _string(shape, local_target_key)
                if source and target:
                    shape_record["source_skins"].append(resolve_script_path(source, shape_base))
                    shape_record["target_skins"].append(resolve_script_path(target, shape_base))
            result["shape_data"].append(shape_record)

    attach_group = _child(root, "AttachingData")
    if attach_group:
        for index, attach in enumerate(_children_prefix(attach_group, "AttachingData")):
            record = {
                "index": index,
                "type": _int(attach, "attachingdatatype", 0),
                "is_attaching": bool(_int(attach, "isattaching", 0)),
                "model_index": _int(attach, "attachingmodelindex", 0),
                "bone_name": _string(attach, "attachingbonename"),
                "collision_type": _int(attach, "collisiontype", 0),
                "spheres": [],
                "effect_file": resolve_script_path(_string(attach, "effectfilename"), base_dir),
            }
            for sphere_index, sphere in enumerate(_children_prefix(attach, "SphereData")):
                record["spheres"].append({
                    "index": sphere_index,
                    "radius": _float(sphere, "radius", 0.0),
                    "position": _vector(sphere, "position", 3),
                })
            result["attaching_data"].append(record)
    return result


def parse_msa(path: str) -> Dict:
    path = os.path.abspath(path)
    root = _parse_tree(_read_text(path))
    base_dir = os.path.dirname(path)
    motion_file = resolve_script_path(_string(root, "motionfilename"), base_dir)
    if motion_file and not os.path.exists(motion_file):
        motion_file = os.path.join(base_dir, os.path.basename(motion_file))
    return {
        "path": path,
        "motion_file": os.path.normpath(motion_file) if motion_file else "",
        "duration": _float(root, "motionduration", 0.0),
    }


def parse_motlist(path: str) -> Dict:
    path = os.path.abspath(path)
    base_dir = os.path.dirname(path)
    entries = []
    for line_number, raw_line in enumerate(_read_text(path).splitlines(), 1):
        line = _strip_comment(raw_line).strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 3:
            continue
        mode, script_name, msa_file = parts[:3]
        try:
            percent = int(parts[3]) if len(parts) >= 4 else 100
        except ValueError:
            percent = 100
        msa_path = resolve_script_path(msa_file, base_dir)
        msa_data = parse_msa(msa_path) if os.path.exists(msa_path) else {"motion_file": "", "duration": 0.0}
        motion_file = msa_data.get("motion_file", "")
        if not motion_file or not os.path.exists(motion_file):
            motion_file = os.path.join(base_dir, f"{os.path.splitext(os.path.basename(msa_file))[0]}.gr2")
        entries.append({
            "line": line_number,
            "mode": mode,
            "script_name": script_name,
            "msa_path": os.path.normpath(msa_path),
            "motion_path": os.path.normpath(motion_file),
            "duration": float(msa_data.get("duration", 0.0) or 0.0),
            "percent": percent,
        })
    return {"path": path, "entries": entries}


def find_companion_msm(model_path: str) -> str:
    if not model_path:
        return ""
    model_path = os.path.abspath(model_path)
    directory = os.path.dirname(model_path)
    stem = os.path.splitext(os.path.basename(model_path))[0]
    direct = os.path.join(directory, f"{stem}.msm")
    if os.path.exists(direct):
        return direct
    shape = os.path.join(directory, "shape.msm")
    if os.path.exists(shape):
        return shape
    for name in sorted(os.listdir(directory)) if os.path.isdir(directory) else []:
        if not name.lower().endswith(".msm"):
            continue
        candidate = os.path.join(directory, name)
        try:
            parsed = parse_msm(candidate)
        except Exception:
            continue
        if os.path.basename(parsed.get("base_model", "")).lower() == os.path.basename(model_path).lower():
            return candidate
    return ""


def find_companion_motlist(model_path: str) -> str:
    if not model_path:
        return ""
    directory = os.path.dirname(os.path.abspath(model_path))
    candidate = os.path.join(directory, "motlist.txt")
    return candidate if os.path.exists(candidate) else ""


def store_script_json(owner, key: str, value: Dict):
    owner[key] = json.dumps(value, sort_keys=True)

