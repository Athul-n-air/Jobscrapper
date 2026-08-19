from __future__ import annotations

import pytest

from app import ai


def make_job(id_, title, company="Acme", tags=None):
    return {"id": id_, "title": title, "company": company, "location": None, "tags": tags or [], "url": f"https://x/{id_}"}


class TestPrefilter:
    def test_keeps_only_keyword_matching_jobs(self):
        jobs = [
            make_job("1", "Senior Python Backend Engineer", tags=["python", "backend"]),
            make_job("2", "Retail Store Manager", tags=["retail"]),
        ]
        result = ai._prefilter("python backend engineer", jobs, k=10)
        ids = {j["id"] for j in result}
        assert ids == {"1"}

    def test_no_keyword_overlap_falls_back_to_first_k(self):
        jobs = [make_job(str(i), f"Job {i}") for i in range(5)]
        result = ai._prefilter("zzz nonexistent qqq", jobs, k=3)
        assert len(result) == 3

    def test_respects_k_limit(self):
        jobs = [make_job(str(i), "Python Engineer", tags=["python"]) for i in range(10)]
        result = ai._prefilter("python", jobs, k=4)
        assert len(result) == 4


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class FakeAsyncClient:
    def __init__(self, response_text: str):
        self._response_text = response_text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, *args, **kwargs):
        return FakeResponse({"response": self._response_text})

    async def get(self, *args, **kwargs):
        return FakeResponse({})


@pytest.fixture
def force_ollama_available(monkeypatch):
    async def _true():
        return True
    monkeypatch.setattr(ai, "is_available", _true)


class TestMatchJobsResponseNormalization:
    async def test_bare_object_response_is_wrapped_in_a_list(self, monkeypatch, force_ollama_available):
        # A model that collapses a single-match array into a bare object —
        # this is real behavior observed from llama3.2 with format="json".
        jobs = [make_job("1", "Python Engineer", tags=["python"])]
        fake_text = '{"id": "1", "score": 90, "reason": "great fit"}'
        monkeypatch.setattr("app.ai.httpx.AsyncClient", lambda: FakeAsyncClient(fake_text))

        result = await ai.match_jobs("python engineer", jobs)
        assert result["error"] is None
        assert len(result["matches"]) == 1
        assert result["matches"][0]["score"] == 90

    async def test_below_threshold_score_is_filtered_even_if_model_returns_it(self, monkeypatch, force_ollama_available):
        jobs = [make_job("1", "Irrelevant Job")]
        fake_text = '[{"id": "1", "score": 5, "reason": "weak"}]'
        monkeypatch.setattr("app.ai.httpx.AsyncClient", lambda: FakeAsyncClient(fake_text))

        result = await ai.match_jobs("python engineer", jobs)
        assert result["matches"] == []

    async def test_malformed_json_reports_error_not_crash(self, monkeypatch, force_ollama_available):
        jobs = [make_job("1", "Engineer")]
        monkeypatch.setattr("app.ai.httpx.AsyncClient", lambda: FakeAsyncClient("not json at all"))

        result = await ai.match_jobs("engineer", jobs)
        assert result["matches"] == []
        assert result["error"] == "model returned malformed JSON"

    async def test_unreachable_ollama_degrades_gracefully(self, monkeypatch):
        async def _false():
            return False
        monkeypatch.setattr(ai, "is_available", _false)

        result = await ai.match_jobs("engineer", [make_job("1", "Engineer")])
        assert result["available"] is False
        assert result["matches"] == []
