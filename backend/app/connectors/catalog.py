"""Load and validate presets (YAML) and build the connector catalog served to the UI."""

from __future__ import annotations

import copy
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from app.connectors.engines import ENGINES
from app.connectors.sdk import Category, Engine, Preset, PresetStatus

PRESETS_DIR = Path(__file__).parent / "presets"


class PresetError(Exception):
    pass


def load_presets(directory: Path = PRESETS_DIR) -> dict[str, Preset]:
    presets: dict[str, Preset] = {}
    for path in sorted(directory.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else [data]
        for raw in items:
            try:
                preset = Preset.model_validate(raw)
            except ValueError as exc:
                raise PresetError(f"{path.name}: {exc}") from exc
            if preset.id in presets:
                raise PresetError(f"{path.name}: duplicate preset id {preset.id!r}")
            _check(preset, path.name)
            presets[preset.id] = preset
    return presets


def _check(preset: Preset, filename: str) -> None:
    if preset.status == "coming_soon":
        return
    engine = ENGINES.get(preset.engine)
    if engine is None:
        raise PresetError(f"{filename}: {preset.id} uses unknown engine {preset.engine!r}")
    profiles = [preset.profile] if preset.profile else preset.profile_choices
    if engine.profiles and not profiles:
        raise PresetError(f"{filename}: {preset.id} needs a profile or profile_choices")
    for profile in profiles:
        if profile not in engine.profiles:
            raise PresetError(f"{filename}: {preset.id} has unknown profile {profile!r}")
    fields = engine.config_model.model_fields
    secret_fields = engine.secret_model.model_fields
    for name in preset.defaults:
        if name not in fields:
            raise PresetError(f"{filename}: {preset.id} references unknown field {name!r}")
    for name in preset.hidden_fields:
        if name not in fields and name not in secret_fields:
            raise PresetError(f"{filename}: {preset.id} references unknown field {name!r}")
    for name in preset.required_fields:
        if name not in fields and name not in secret_fields:
            raise PresetError(f"{filename}: {preset.id} requires unknown field {name!r}")
        if name in preset.hidden_fields:
            raise PresetError(f"{filename}: {preset.id} requires hidden field {name!r}")
    for name in preset.field_labels:
        if name not in fields and name not in secret_fields:
            raise PresetError(f"{filename}: {preset.id} relabels unknown field {name!r}")
    try:
        engine.check_preset(preset)
    except ValueError as exc:
        raise PresetError(f"{filename}: {preset.id}: {exc}") from exc


def _schema(model: type[BaseModel], preset: Preset | None) -> dict[str, Any]:
    schema = copy.deepcopy(model.model_json_schema())
    if preset is None:
        return schema
    props: dict[str, Any] = schema.get("properties", {})
    for name, label in preset.field_labels.items():
        if name in props:
            props[name]["title"] = label
    for name, value in preset.defaults.items():
        if name in props:
            props[name]["default"] = value
    for name in preset.hidden_fields:
        props.pop(name, None)
        if name in schema.get("required", []):
            schema["required"].remove(name)
    _mark_required(schema, preset)
    return schema


def _mark_required(schema: dict[str, Any], preset: Preset) -> None:
    props: dict[str, Any] = schema.get("properties", {})
    required: list[str] = schema.setdefault("required", [])
    for name in preset.required_fields:
        if name in props and name not in required:
            required.append(name)


def _secret_schema(model: type[BaseModel], preset: Preset) -> dict[str, Any]:
    schema = copy.deepcopy(model.model_json_schema())
    props: dict[str, Any] = schema.get("properties", {})
    for name, label in preset.field_labels.items():
        if name in props:
            props[name]["title"] = label
    for name in preset.hidden_fields:
        props.pop(name, None)
        if name in schema.get("required", []):
            schema["required"].remove(name)
    _mark_required(schema, preset)
    return schema


class CatalogEntry(BaseModel):
    id: str
    name: str
    category: Category
    engine: str
    status: PresetStatus
    description: str
    docs_url: str | None
    keywords: list[str]
    help: str | None
    profile_choices: list[str]
    config_schema: dict[str, Any] | None
    secret_schema: dict[str, Any] | None


def entry_for(preset: Preset) -> CatalogEntry:
    engine: Engine | None = ENGINES.get(preset.engine) if preset.status != "coming_soon" else None
    return CatalogEntry(
        id=preset.id,
        name=preset.name,
        category=preset.category,
        engine=preset.engine,
        status=preset.status,
        description=preset.description,
        docs_url=preset.docs_url,
        keywords=preset.keywords,
        help=preset.help,
        profile_choices=preset.profile_choices,
        config_schema=_schema(engine.config_model, preset) if engine else None,
        secret_schema=_secret_schema(engine.secret_model, preset) if engine else None,
    )


@lru_cache
def presets() -> dict[str, Preset]:
    return load_presets()


@lru_cache
def catalog() -> list[CatalogEntry]:
    ordered = sorted(presets().values(), key=lambda p: (p.order, p.name))
    return [entry_for(p) for p in ordered if p.status != "hidden"]
