"""Local, credential-free storage for named dashboard filter selections."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading


class PresetError(ValueError):
    """A preset cannot be saved or read safely."""


_VERSION = 1
_LOCK = threading.RLock()
_STRING_FIELDS = {"group", "track", "execution_type"}
_LIST_FIELDS = {"components", "cycle_keys", "cycle_labels", "case_labels", "sanity_labels", "regression_labels"}
_BOOL_FIELDS = {"only_in_progress"}


def _text(value, description, max_length=256):
    if not isinstance(value, str):
        raise PresetError(f"{description} must be text.")
    value = value.strip()
    if not value or len(value) > max_length or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise PresetError(f"{description} is empty, too long, or contains control characters.")
    return value


def _strings(value, description):
    if not isinstance(value, list) or len(value) > 500:
        raise PresetError(f"{description} must be a list of at most 500 values.")
    return [_text(item, description) for item in value]


def _filters(value):
    if not isinstance(value, dict):
        raise PresetError("Filter selection must be an object.")
    allowed = _STRING_FIELDS | _LIST_FIELDS | _BOOL_FIELDS | {"project_id"}
    if set(value) - allowed:
        raise PresetError("Filter selection contains unsupported fields; credentials cannot be stored in presets.")
    result = {}
    for key, item in value.items():
        if key in _STRING_FIELDS:
            result[key] = _text(item, key)
        elif key in _LIST_FIELDS:
            result[key] = _strings(item, key)
        elif key in _BOOL_FIELDS:
            if not isinstance(item, bool):
                raise PresetError(f"{key} must be true or false.")
            result[key] = item
        elif key == "project_id":
            if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
                raise PresetError("project_id must be a positive integer.")
            result[key] = item
    return result


def _read(path):
    try:
        with Path(path).open("r", encoding="utf-8") as stream:
            doc = json.load(stream)
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PresetError("Could not read the saved filters file; it was not changed.") from exc
    if not isinstance(doc, dict) or set(doc) != {"schema_version", "presets"} or type(doc["schema_version"]) is not int or doc["schema_version"] != _VERSION or not isinstance(doc["presets"], dict):
        raise PresetError("Saved filters have an unsupported or invalid format; the file was not changed.")
    result = {}
    for name, values in doc["presets"].items():
        name = _text(name, "Preset name", 80)
        if any(name.casefold() == existing.casefold() for existing in result):
            raise PresetError("Saved filters contain duplicate names.")
        result[name] = _filters(values)
    return result


def load_presets(path):
    """Return name-to-filter mapping; absent file means no saved filters."""
    with _LOCK:
        return _read(path)


def _write(path, presets):
    path = Path(path)
    temp_path = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".qa-presets-", suffix=".tmp", delete=False) as stream:
            temp_path = Path(stream.name)
            json.dump({"schema_version": _VERSION, "presets": presets}, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    except OSError as exc:
        raise PresetError("Could not save filters; the existing file was not changed.") from exc
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass


def save_preset(path, name, filters, *, overwrite=False):
    """Save a named selection. Replacing an existing name requires overwrite=True."""
    name = _text(name, "Preset name", 80)
    filters = _filters(filters)
    with _LOCK:
        presets = _read(path)
        existing = next((key for key in presets if key.casefold() == name.casefold()), None)
        if existing is not None:
            if not overwrite:
                raise PresetError("A saved filter with that name already exists.")
            del presets[existing]
        presets[name] = filters
        _write(path, presets)
        return presets


def delete_preset(path, name):
    """Delete a named selection. Raise if the name does not exist."""
    name = _text(name, "Preset name", 80)
    with _LOCK:
        presets = _read(path)
        existing = next((key for key in presets if key.casefold() == name.casefold()), None)
        if existing is None:
            raise PresetError("Saved filter was not found.")
        del presets[existing]
        _write(path, presets)
        return presets

