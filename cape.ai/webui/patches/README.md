# webui/patches/ — Patch tối thiểu cho CAPEv2 WebUI

**Trạng thái: đã apply vào local `D:\FPT\CAPEv2-master` bằng `scripts/apply_webui.py` (idempotent); có test offline.**

Chỉ **2 file core** của CAPEv2 được sửa (D-010):

1. `web/analysis/urls.py`
   - thêm `from analysis import ai_views`
   - thêm 4 routes đầu `urlpatterns`:
     - `^ai/(?P<task_id>\d+)/$` → `ai_views.ai_panel` (GET, fragment)
     - `^ai/(?P<task_id>\d+)/run/$` → `ai_views.ai_run` (POST)
     - `^ai/(?P<task_id>\d+)/rea-approve/$` → `ai_views.ai_rea_approve` (POST)
     - `^ai/(?P<task_id>\d+)/rea-reject/$` → `ai_views.ai_rea_reject` (POST)
2. `web/templates/analysis/report.html`
   - thêm nav pill `AI Analysis` (`id="ai-tab"`, `hx-get="/analysis/ai/{{ analysis.info.id }}/"`, `hx-target="#ai"`, `hx-trigger="click once"`, `data-bs-toggle="tab"`)
   - thêm `<div class="tab-pane fade" id="ai" role="tabpanel" aria-labelledby="ai-tab">`

File được copy vào CAPEv2 tree: `web/analysis/ai_views.py`, `web/templates/analysis/ai/panel.html` (canonical nằm tại `cape.ai/webui/`).

Apply lại (idempotent) sau khi sửa canonical:
```bash
python cape.ai/scripts/apply_webui.py --dry-run
python cape.ai/scripts/apply_webui.py
# VM:
sudo python3 /opt/CAPEv2/cape.ai/scripts/apply_webui.py --cape-root /opt/CAPEv2
```

Test: `worker/tests/test_webui.py::test_apply_webui_script_is_idempotent`. Không sửa file core nào khác.
