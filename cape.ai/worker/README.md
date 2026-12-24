# worker/ — `cape-ai-worker` (AI sidecar)

**Trạng thái: M1 + M3 DONE (2026-12-24) — 74 tests offline pass; đã deploy/chạy thử trên VM; bản sửa executive summary + `behavior_summary`/`conclusion` (prompt v4) đang chờ pull/deploy.**

Thư mục này chứa toàn bộ code Python của AI sidecar, tự chứa dependency (uv project riêng, Python 3.14). Không import runtime từ `D:\FPT\AI Sandbox`; một số ý tưởng/module hữu ích (normalizer, models, REA allowlist, prompt/rubric) được copy/adapt vào đây theo D-005/D-015.

## Vai trò

- Chạy nền trên Ubuntu VM (systemd `cape-ai.service`, user `cape-ai`, group `cape`).
- Nhận yêu cầu từ CAPEv2 WebUI qua file trong `storage/analyses/<task_id>/ai/`: `request.json` (`mode=ai_only|ai_rea`), `approval.json`, `rea_reject.json`; ghi `state.json`, `analysis.json`, `rea_raw/`, `logs/`.
- **Không tự động chạy** khi không có request; **không gọi REA** nếu chưa có approval hợp lệ.
- Pass 1: evidence pack → LLM (OpenAI-compatible) → verifier → `analysis.json`/`state.json`; nếu AI request REA → tạo `ReaProposal` + `proposal_hash`, dừng `awaiting_rea_approval`.
- Sau approve: verify approval (task/nonce/hash/single-use; consume rename `approval.consumed.json`) → staging read-only `/srv/rea/cases/<task_id>/…` → REA MCP static tools (bounded, allowlist) → pass 2 LLM tổng hợp → `done`; lỗi REA → giữ pass 1 với limitation.

## Layout hiện tại

```text
worker/
├── README.md
├── pyproject.toml          # deps pydantic, httpx, python-dotenv; extras: dev (pytest/ruff/Django), rea (fastmcp)
├── src/cape_ai/
│   ├── __init__.py
│   ├── __main__.py         # CLI: python -m cape_ai [--once] [--env-file PATH]
│   ├── config.py           # Settings.load(): .env + process env + defaults
│   ├── schemas.py          # Pydantic models (schema_version=1)
│   ├── storage.py          # atomic read/write file contract trong ai/
│   ├── report_reader.py    # đọc reports/report.json hoặc report.json.zip
│   ├── evidence.py         # evidence pack allowlist/caps/IDs + token budget; hash
│   ├── redaction.py        # TLP policy + redaction default/strict
│   ├── injection_scan.py   # heuristic prompt-injection flags + sanitize unicode/control
│   ├── prompts.py          # system prompt v1 + untrusted envelope + canary + pass2
│   ├── llm.py              # OpenAI-compatible client (httpx), structured JSON, retry
│   ├── verifier.py         # evidence refs + IOC provenance checks
│   ├── rea.py              # allowlist, target resolution, proposal, approval verify, MCP client, staging, execute plan
│   ├── worker.py           # file-driven loop + state machine + REA flow/pass2/approval
│   └── util.py             # time/canonical JSON/hash helpers
└── tests/
    ├── conftest.py         # synthetic CAPE report + FakeAnalyzer + FakeReaClient (không dùng malware thật)
    ├── test_config.py, test_storage_report.py, test_evidence.py,
    │   test_injection_verifier.py, test_llm.py, test_worker.py, test_rea.py         # M1
    ├── test_webui.py       # M2 WebUI views/template/apply script
    ├── test_worker_rea.py  # M3 approval/REA/pass2/degradation
    └── test_rea_mcp.py     # M3 FastMCP fake server client
```

## Chạy test (offline, không gọi LLM/REA thật)

Windows dev:

```bash
cd D:/FPT/CAPEv2-master/cape.ai/worker
python -m venv .venv
.venv/Scripts/python.exe -m pip install "pydantic>=2,<3" "httpx>=0.27,<1" "python-dotenv>=1,<2" "pytest>=8,<10" "Django>=5.2,<6" "fastmcp>=2"
.venv/Scripts/python.exe -m pytest -q
```

VM (có uv):

```bash
cd /opt/CAPEv2/cape.ai/worker
uv sync --extra rea --all-groups
uv run pytest -q
```

Kết quả gần nhất: **74 passed**; `ruff check src tests`: All checks passed.

## Chạy worker

```bash
# tạo cape.ai/.env từ ../.env.example trên server deploy (không commit)
python -m cape_ai --once          # quét 1 lần
python -m cape_ai                 # loop theo AI_WORKER_POLL_SECONDS
```

Lưu ý: test không dùng LLM/REA thật; live test cần `.env` có `LLM_*` + REA MCP chạy ở `127.0.0.1:8765/mcp` và `uv sync --extra rea`.

Tham chiếu hợp đồng: `../docs/WORKER_CONTRACT.md`, `../docs/REA_INTEGRATION.md`, `../docs/SECURITY.md`, `../docs/DECISIONS.md`.
