# webui/ — Glue tích hợp CAPEv2 WebUI

**Trạng thái: M2 DONE (offline tested bằng Django test client); đã apply vào local CAPEv2 tree; live test trên VM chưa chạy.**

Canonical source cho phần Django glue của tab **AI Analysis** trong CAPE WebUI. CAPEv2 core chỉ nhận glue tối thiểu (xem `../docs/UI_INTEGRATION.md`).

## Layout hiện tại

```text
webui/
├── README.md
├── analysis/
│   └── ai_views.py                 # GET panel; POST run/rea-approve/rea-reject; auth; atomic write
├── templates/analysis/ai/
│   └── panel.html                  # fragment (Django autoescape toàn bộ; 2 nút tiếng Anh; modal approve)
├── patches/
│   └── README.md                   # mô tả 2 file CAPEv2 được sửa
└── static/                         # (không cần hiện tại)
```

## Wiring vào CAPEv2

Dùng script idempotent `../scripts/apply_webui.py` (đã chạy trên local `D:\FPT\CAPEv2-master`):

- copy `analysis/ai_views.py` → `web/analysis/ai_views.py`
- copy `templates/analysis/ai/panel.html` → `web/templates/analysis/ai/panel.html`
- patch `web/analysis/urls.py`: `from analysis import ai_views` + 4 routes `/analysis/ai/<task_id>/` (GET panel), `/run/`, `/rea-approve/`, `/rea-reject/` (POST)
- patch `web/templates/analysis/report.html`: thêm nav pill `AI Analysis` (lazy-load `hx-get="/analysis/ai/{{ analysis.info.id }}/"`, `hx-trigger="click once"`) + `<div class="tab-pane fade" id="ai">`

## Nguyên tắc (đã implement)

- View chỉ đọc/ghi file JSON trong `storage/analyses/<task_id>/ai/`; **không** gọi LLM/REA, không giữ secret.
- Auth: nếu `settings.WEB_AUTHENTICATION` bật → dùng `conditional_login_required(login_required, True)` từ `analysis.views` (fallback `login_required`); POST cần CSRF (middleware + `{% csrf_token %}` trong form).
- 2 nút tiếng Anh: `AI Analysis` (`ai_only`) và `AI + REA Analysis` (`ai_rea`); AI quyết định có request REA hay không; modal `Approve & Run REA` + `Reject`; bind `proposal_hash`.
- Không gọi AI khi load report/tab; chỉ POST khi analyst bấm nút; polling HTMX 2s chỉ khi state active / vừa ghi approval.
- TLP:RED → chặn tạo request (403), hiển thị lý do.
- Template escape toàn bộ bằng Django autoescape; không `|safe`; không render raw HTML/markdown; không auto-load remote content.
- Test: `worker/tests/test_webui.py` (7 tests) — panel idle/404, run create/validate/TLP RED/active conflict, approve/reject hash matching, XSS escaping, apply script idempotent.

Tham chiếu: `../docs/UI_INTEGRATION.md`, `../docs/WORKER_CONTRACT.md`, `../docs/SECURITY.md`.
