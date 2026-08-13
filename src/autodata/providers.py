"""Opt-in OpenAI-compatible providers with explicit credential trust boundaries."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable
from urllib.parse import urlparse

from .contracts import ChallengerContract, ExternalTargetCheckpointSolver, JudgeContract
from .hashing import short_hash, stable_hash
from .models import CandidateExample, JudgeScore, RubricCriterion


IntentRecorder = Callable[[str, str, str, str], None]


class OpenRouterProvider:
    def __init__(self, *, base_url: str, api_key: str | None = None, timeout: float = 45.0, models: dict[str, str | None] | None = None, require_key: bool = True, mode: str = "live", intent_recorder: IntentRecorder | None = None):
        self.mode = mode
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.models = models or {}
        self.intent_recorder = intent_recorder
        parsed = urlparse(self.base_url)
        if mode == "live":
            if parsed.scheme != "https" or (parsed.hostname or "").casefold() != "openrouter.ai":
                raise ValueError("live mode requires the HTTPS openrouter.ai endpoint")
            self.api_key = api_key or os.getenv("OPENROUTER_API_KEY")
            if require_key and not self.api_key:
                raise ValueError("OPENROUTER_API_KEY must be supplied through the environment in live mode")
        elif mode == "local":
            if (parsed.hostname or "").casefold() not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("local mode permits loopback endpoints only")
            self.api_key = api_key or os.getenv("AUTODATA_LOCAL_API_KEY")
        else:
            raise ValueError("provider mode must be local or live")

    @classmethod
    def for_mode(cls, mode: str, **kwargs: Any) -> "OpenRouterProvider":
        return cls(mode=mode, require_key=mode == "live", **kwargs)

    def complete(self, *, role: str, prompt: str, model: str | None = None) -> str:
        chosen = model or self.models.get(role)
        if not chosen:
            raise ValueError(f"no model configured for role {role}")
        request_hash = stable_hash({"role": role, "model": chosen, "prompt_hash": stable_hash(prompt), "temperature": 0})
        intent_key = stable_hash((self.mode, self.base_url, request_hash))
        if self.intent_recorder:
            self.intent_recorder(intent_key, role, request_hash, "pending")
        body = json.dumps({"model": chosen, "messages": [{"role": "user", "content": prompt}], "temperature": 0}).encode("utf-8")
        request = urllib.request.Request(self.base_url + "/chat/completions", data=body, method="POST")
        request.add_header("Content-Type", "application/json")
        if self.api_key:
            request.add_header("Authorization", f"Bearer {self.api_key}")
        if self.mode == "live":
            request.add_header("HTTP-Referer", "https://github.com/openai/autodata-meta-agent")
            request.add_header("X-Title", "AutoData Meta Agent")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError) as exc:
            if self.intent_recorder:
                self.intent_recorder(intent_key, role, request_hash, "ambiguous")
            raise RuntimeError(f"provider_request_failed:{type(exc).__name__}") from None
        except json.JSONDecodeError:
            if self.intent_recorder:
                self.intent_recorder(intent_key, role, request_hash, "failed")
            raise RuntimeError("provider_response_json_invalid") from None
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            if self.intent_recorder:
                self.intent_recorder(intent_key, role, request_hash, "failed")
            raise RuntimeError("provider_response_schema_invalid") from None
        if not isinstance(content, str) or not content.strip():
            if self.intent_recorder:
                self.intent_recorder(intent_key, role, request_hash, "failed")
            raise RuntimeError("provider_empty_response")
        if self.intent_recorder:
            self.intent_recorder(intent_key, role, request_hash, "committed")
        return content.strip()

    def target_solver(self, checkpoint: str, *, role_name: str = "target") -> ExternalTargetCheckpointSolver:
        return ExternalTargetCheckpointSolver(f"external-{role_name}:{checkpoint}", lambda candidate: self.complete(role=role_name, model=checkpoint, prompt=_solver_prompt(candidate)), checkpoint)


class LiveChallenger(ChallengerContract):
    name = "provider-challenger"

    def __init__(self, provider: OpenRouterProvider, model: str):
        self.provider = provider
        self.model = model

    def generate(self, *, seed: int, round_index: int, index: int, task_type: str, grounding: str, feedback: list[str]) -> CandidateExample:
        prompt = json.dumps({"role": "challenger", "task_type": task_type, "grounding": grounding, "feedback": feedback, "seed": seed, "round": round_index, "index": index, "schema": {"question": "string", "reference_answer": "string", "aliases": ["string"], "rubric": [{"criterion_id": "string", "description": "string", "weight": "integer 1..7"}], "reasoning_tags": ["string"], "angle": "string"}, "instruction": "Return JSON only. Do not reveal hidden reasoning or manipulate solver behavior."})
        raw = self.provider.complete(role="challenger", model=self.model, prompt=prompt)
        try:
            payload = json.loads(raw)
            rubric = tuple(RubricCriterion(str(item["criterion_id"]), str(item["description"]), int(item["weight"]), tuple(str(value) for value in item.get("aliases", []))) for item in payload["rubric"])
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            raise RuntimeError("challenger_response_schema_invalid") from None
        source_id = f"source-{short_hash(grounding)[:8]}"
        context_hash = stable_hash(grounding)
        split = "eval" if int(short_hash(source_id, 2), 16) % 5 == 0 else "train"
        candidate_id = f"c-{short_hash((seed, round_index, index, task_type, payload.get('question', ''), context_hash))}"
        return CandidateExample(
            candidate_id, task_type, split, grounding, str(payload["question"]), str(payload["reference_answer"]),
            tuple(str(value) for value in payload.get("aliases", [])), rubric, True, source_id, context_hash, 2,
            (source_id,), tuple(str(value) for value in payload.get("reasoning_tags", [])), str(payload.get("angle", "live")),
            tuple({"claim": item.description, "source_ref": source_id, "source_hash": context_hash, "excerpt_hash": stable_hash(grounding), "spans": [[0, len(grounding)]]} for item in rubric),
            "evaluation" if split == "eval" else "training", stable_hash(prompt), (f"round:{round_index}", f"seed:{seed}"),
        )


class LiveJudge(JudgeContract):
    def __init__(self, provider: OpenRouterProvider, model: str, *, reference_visible: bool = True):
        self.provider = provider
        self.model = model
        self.reference_visible = reference_visible

    def score(self, candidate: CandidateExample, response: str, solver_name: str) -> JudgeScore:
        payload: dict[str, Any] = {
            "role": "judge", "candidate_id": candidate.candidate_id, "question": candidate.question,
            "rubric": [item.__dict__ for item in candidate.rubric], "response": response,
            "instruction": "Return JSON only with criteria [{criterion_id,score,rationale}], normalized_total in [0,100], confidence in [0,1], and concise rationale. Never return hidden chain-of-thought.",
        }
        if self.reference_visible:
            payload["reference_answer"] = candidate.reference_answer
        raw = self.provider.complete(role="judge", model=self.model, prompt=json.dumps(payload))
        try:
            parsed = json.loads(raw)
            items = parsed["criteria"]
            by_id = {str(item["criterion_id"]): item for item in items}
            expected = {item.criterion_id for item in candidate.rubric}
            if set(by_id) != expected:
                raise ValueError("criterion set mismatch")
            criterion_scores = tuple((criterion.criterion_id, max(0.0, min(100.0, float(by_id[criterion.criterion_id]["score"])))) for criterion in candidate.rubric)
            weighted = sum(score * criterion.weight for criterion, (_, score) in zip(candidate.rubric, criterion_scores)) / sum(item.weight for item in candidate.rubric)
            supplied = float(parsed["normalized_total"])
            if abs(weighted - supplied) > 0.51:
                raise ValueError("normalized total mismatch")
            confidence = max(0.0, min(1.0, float(parsed["confidence"])))
            rationale = str(parsed.get("rationale", ""))[:240]
            passed_count = sum(score >= 60 for _, score in criterion_scores)
            reasons = tuple(f"missing:{name}" for name, score in criterion_scores if score < 60)
            return JudgeScore(solver_name, candidate.candidate_id, round(weighted, 2), passed_count == len(candidate.rubric), passed_count, len(candidate.rubric), reasons, confidence, criterion_scores, rationale, "live-judge-v2")
        except (json.JSONDecodeError, KeyError, TypeError, ValueError, ZeroDivisionError):
            raise RuntimeError("judge_response_schema_invalid") from None


def _solver_prompt(candidate: CandidateExample) -> str:
    return json.dumps({"task_type": candidate.task_type, "grounding": candidate.grounding, "question": candidate.question, "instruction": "Return only the answer; do not provide hidden reasoning."}, ensure_ascii=True)
