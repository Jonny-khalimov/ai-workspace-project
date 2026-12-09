"""Experiment configs (evals/configs/*.yaml).

A config has `defaults` and a list of `runs`; each run overrides only what it changes:

    name: exp2_chunking
    mode: retrieval              # retrieval = search only (cheap); answer = full pipeline + judge
    defaults:
      ingestion: {chunk_target_chars: 600, merge_small_articles: false}
      search: {mode: hybrid, rerank: true, rewrite: auto}
    runs:
      - name: split_600
      - name: merged_600
        ingestion: {merge_small_articles: true}

Every DIFFERENT ingestion config gets its own eval team (same eval org), so runs that share
an ingestion share its chunks and embeddings.
"""

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

CONFIGS = Path(__file__).resolve().parent / "configs"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo in YAML is an error, not silently ignored


class IngestionConfig(Strict):
    chunk_target_chars: int = 600
    chunk_max_chars: int = 1000
    chunk_min_chars: int = 150
    chunk_overlap_sentences: int = 1
    merge_small_articles: bool = False
    contextual_header: bool = True  # embed "[title > 제3장 > 제10조]\n" + content, or content only
    embedding_model: str = "gemini-embedding-001"

    def key(self) -> str:
        """Same settings = same key = same eval team (chunks are reused)."""
        return hashlib.sha256(json.dumps(self.model_dump(), sort_keys=True).encode()).hexdigest()[:10]


class SearchSettings(Strict):
    mode: Literal["hybrid", "keyword", "vector"] = "hybrid"
    rerank: bool = True
    rewrite: Literal["auto", "on", "off"] = "auto"
    top_k: int = 5
    relevance_threshold: float = 4.0
    candidates_per_retriever: int = 20
    rerank_candidates: int = 15
    max_chunks_per_doc: int = 3


class ModelChains(Strict):
    """Explicit model lists per gateway task (empty = the app's chain from .env)."""

    fast: list[str] = Field(default_factory=list)  # query rewriting
    rerank: list[str] = Field(default_factory=list)
    answer: list[str] = Field(default_factory=list)
    json_: list[str] = Field(default_factory=list, alias="judge")  # the judge uses the gateway's "json" task

    def as_chains(self) -> dict[str, list[str]]:
        chains = {"fast": self.fast, "rerank": self.rerank, "answer": self.answer, "json": self.json_}
        return {task: models for task, models in chains.items() if models}


class RunConfig(Strict):
    name: str
    ingestion: IngestionConfig = Field(default_factory=IngestionConfig)
    search: SearchSettings = Field(default_factory=SearchSettings)
    models: ModelChains = Field(default_factory=ModelChains)
    limit: int | None = None  # e.g. the 20/day gemini-3.8-flash run uses only the first 20 items


class ExperimentConfig(Strict):
    name: str
    description: str = ""
    mode: Literal["retrieval", "answer"] = "retrieval"
    dataset: str = "main"  # evals/datasets/<dataset>.jsonl
    categories: list[str] = Field(default_factory=list)  # empty = all
    thresholds: list[float] = Field(default_factory=list)  # refusal threshold sweep (retrieval mode)
    runs: list[RunConfig]

    @model_validator(mode="after")
    def unique_runs(self) -> "ExperimentConfig":
        names = [r.name for r in self.runs]
        if len(names) != len(set(names)):
            raise ValueError(f"run names must be unique: {names}")
        if not self.runs:
            raise ValueError("a config needs at least one run")
        return self

    def ingestions(self) -> dict[str, IngestionConfig]:
        return {r.ingestion.key(): r.ingestion for r in self.runs}


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        out[key] = _merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def parse_config(data: dict[str, Any]) -> ExperimentConfig:
    defaults = data.pop("defaults", {}) or {}
    runs = [_merge(defaults, run) for run in data.get("runs", [])]
    return ExperimentConfig.model_validate({**data, "runs": runs})


def load_config(path: Path | str) -> ExperimentConfig:
    """A file path, or a name in evals/configs/ with or without '.yaml' ("exp1_retrieval_methods")."""
    path = Path(path)
    for candidate in (path, CONFIGS / path, CONFIGS / f"{path}.yaml"):
        if candidate.exists():
            path = candidate
            break
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a YAML mapping")
    return parse_config(data)
