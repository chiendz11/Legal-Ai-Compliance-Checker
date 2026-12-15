# Kịch bản demo: từ ca đánh giá tới báo cáo C13

Baseline TEAM và quy trình k3d hiện hành: [demo_team_k3d_20261107.md](demo_team_k3d_20261107.md).
Sửa .env host không đổi DB/LLM của pods; cần chuyển Secret/ConfigMap và rollout đúng image.

Demo đi qua luồng thật của nhóm D: tải hợp đồng → API → hàng đợi → runner →
`DraftAssessmentWorkflow` → báo cáo C13 → rà soát (C12) → phát hành → export có dấu xác thực.

Chọn nguồn module bằng `ASSESSMENT_MODULES`:

- `modules`: đọc bytes PDF thật từ upload/cache/HTTP(S), kiểm SHA và persist extraction
  trước Retrieval. Không fallback QA nếu URL/PDF lỗi. Report ghi `MODULES`.
- `modules_di_reference`: DEV/EVAL cho phép dùng frozen C02/chunks/C03 khi PDF chưa
  có local bytes; report ghi `MODULES_DI_REFERENCE`. Không dùng ở đường khách hàng.
- `ASSESSMENT_LLM=offline` vẫn không gọi AI và giữ các kết luận cần semantic analysis UNKNOWN.
- `reference`: **phát lại tham chiếu QA** qua luồng điều phối thật; báo cáo ghi `REFERENCE_REPLAY`.
- `none`: run thất bại với `MODULE_NOT_IMPLEMENTED` (minh họa xử lý lỗi).

## 1. Chuẩn bị (một lần)

Làm theo [dev_setup.md](dev_setup.md) tới khi DB đã seed, rồi cập nhật schema mới:

```bash
python -m scripts.local_db init
```

Trong `.env` của bạn (hoặc cấu hình K8s ConfigMap/Secret):

- **Chế độ Offline (mặc định, không tốn phí API):**
  ```bash
  ASSESSMENT_MODULES=modules
  ASSESSMENT_QUEUE=inline
  ASSESSMENT_LLM=offline
  DOCUMENTS_EXTRACTOR=rules
  ```

- **Tùy chọn Document Intelligence hybrid với Qwen/Ollama local (tách riêng với `ASSESSMENT_LLM` của C07):**
  Xem [documents_local_llm.md](../modules/documents_local_llm.md). Đặt `DOCUMENTS_EXTRACTOR=hybrid`, bật sẵn Ollama local (`qwen3.5:9b-q4_K_M` tại `DOCUMENTS_OLLAMA_URL`) trước khi khởi động API/worker; các fact đề xuất giữ `DERIVED_REVIEW_PENDING` và ghi X02 `OLLAMA_LOCAL`.

- **Chế độ Live AI với Groq (cần tài khoản/model đã cấu hình):**
  ```bash
  ASSESSMENT_MODULES=modules
  ASSESSMENT_QUEUE=inline
  ASSESSMENT_LLM=groq
  GROQ_API_KEY=<gsk_your_groq_api_key>
  OPENAI_MODEL=openai/gpt-oss-20b
  ```

- **Chế độ Live AI với OpenAI:**
  ```bash
  ASSESSMENT_MODULES=modules
  ASSESSMENT_QUEUE=inline
  ASSESSMENT_LLM=openai
  OPENAI_API_KEY=<sk_your_openai_api_key>
  OPENAI_MODEL=gpt-4o-mini
  ```

Muốn demo phân quyền: đặt `AUTH_MODE=on`, `AUTH_SECRET=<≥32 ký tự ngẫu nhiên>` và tạo tài
khoản (mật khẩu nhập ẩn):

```bash
python -m scripts.users add luatsu.a --kind lawyer --name "Luật sư A" --email a@example.com
```

```bash
python -m scripts.users add khach.b --kind client --name "Khách B" --email b@example.com
```

Cho khách tự đăng ký bằng email và mật khẩu: đặt `AUTH_SELF_REGISTRATION=on`. Tài khoản tự đăng ký
luôn là khách và email chưa được xác minh. Cấp quyền luật sư cho một tài khoản đã có:

```bash
python -m scripts.users kind a@example.com lawyer
```

Đăng nhập bằng Google: tạo OAuth client loại "Web application" trong Google Cloud Console, thêm
redirect URI `http://localhost:5173/api/v1/auth/google/callback`, rồi điền `GOOGLE_CLIENT_ID`,
`GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` trong `.env` và khởi động lại API. Khách đăng nhập
Google lần đầu tự có tài khoản khách. Email đã gắn với tài khoản luật sư thì giữ quyền luật sư.
Mở app bằng `localhost`, không dùng `127.0.0.1`, vì cookie đăng nhập theo tên máy trong redirect URI.

Để `AUTH_MODE=off` thì mọi request chạy bằng tài khoản dev đủ quyền.

## 2. Chạy local (không cần Docker/Redis)

```bash
python -m uvicorn legal_checker.main:create_app --factory --host 127.0.0.1 --port 8000
```

```bash
npm --prefix frontend install
```

```bash
npm --prefix frontend run dev
```

Mở http://localhost:5173. Windows: nếu test/seed báo lỗi giải mã ký tự, đặt `PYTHONUTF8=1`.

### Để báo cáo có kết luận của AI

Ca thường (`FULL_ASSESSMENT`) chỉ kết luận khi có dữ kiện đã xác minh; với knowledge hiện tại
AI gần như không được tự kết luận. Muốn demo kết luận nội dung, tải hợp đồng với chế độ
**Rà soát dự thảo trước khi ký** (`DRAFT_REVIEW`, đánh dấu bộ hồ sơ đầy đủ). Đo ngày 17/11 trên
PDF HD360_013 với `OPENAI_MODEL=gpt-6-luna`, `ASSESSMENT_LLM_MAX_CALLS=120`: 43 lượt gọi, khoảng
0,09 USD, 16 kết luận (12 không có điều khoản bị cấm, ngôn ngữ, giải quyết tranh chấp, 2 thiếu
thông tin tài khoản kinh phí bảo trì vì hợp đồng để trống). Mặc định 20 lượt đủ cho thử nhanh
nhưng nhiều điểm kiểm tra sẽ báo "hết lượt gọi". Model suy luận (gpt-6) cần
`C07_LLM_MAX_OUTPUT_TOKENS=12000`, `C07_LLM_TIMEOUT_SECONDS=180`,
`C07_LLM_TOTAL_TIMEOUT_SECONDS=400`. Máy không có PDF gốc của ca dataset thì dùng
`ASSESSMENT_MODULES=modules_di_reference`.

## 3. Kịch bản trình bày (~5 phút)

1. (AUTH_MODE=on) **Đăng nhập** bằng tài khoản trưởng nhóm; góc phải hiện tên và vai trò.
2. **Lịch sử**: 300 ca DEV/VALIDATION; lọc theo trạng thái run/kết luận, tìm theo mã, sắp xếp.
3. **Tải hợp đồng**: kéo thả một PDF có lớp chữ → tạo ca → chạy. Cả 9 bước chạy bằng module
   thật và báo cáo ghi `MODULES`. DOCX cũng được đọc (theo nội dung văn bản, không xem song
   song được); tệp hỏng hoặc không phải PDF/DOCX dừng với `DOCUMENT_FORMAT_UNSUPPORTED`.
4. Bấm **Chạy đánh giá** ở `CA360_051`. Trang run hiện 9 stage chuyển PENDING → RUNNING →
   COMPLETED (cập nhật qua SSE). Nói rõ: COMPLETED là có kết quả máy, chưa phải đã review.
5. Trang tự mở **báo cáo**. Chỉ vào nhãn DRAFT/chưa review và nhãn nguồn module.
   Bấm **Xem song song với hợp đồng** để mở PDF gốc cạnh báo cáo; bấm trích dẫn → nhảy trang.
4. Ô tổng hợp: chỉ đếm theo trạng thái, **không có điểm tổng**; UNKNOWN/INSUFFICIENT vẫn hiện.
5. Tab **Tuân thủ**: mở yêu cầu "Không tuân thủ" → tiêu chí "Vi phạm" → trích dẫn hợp đồng
   (đoạn, vị trí ký tự) và căn cứ. Bấm link rủi ro → nhảy sang tab **Rủi ro** đúng mục;
   bấm "Tiêu chí…" để quay lại (trả lời câu hỏi "rủi ro đến từ compliance hay citation").
6. Tab **Viện dẫn**: trạng thái tại ngày liên quan và trạng thái hiện tại tách riêng.
7. Tab **Rà soát**: mỗi kết quả máy có nút review. Xác nhận một tiêu chí, chỉnh sửa mức độ một
   rủi ro (bắt buộc ghi lý do). Thử sửa sai contract (vd. đổi tiêu chí sang "Đáp ứng" khi không
   có bằng chứng) → server từ chối. Hai người cùng sửa một mục → người sau nhận `STALE_REVIEW`
   và trạng thái tự tải lại.
8. **Tạo phiên bản báo cáo từ review** → phiên bản mới (IN_REVIEW). Nếu còn mục chặn (yêu cầu bổ
   sung, bất kỳ target nào chưa có CONFIRM/OVERRIDE...) nút **Phát hành** bị khóa; xử lý xong thì phát hành →
   phiên bản PUBLISHED/APPROVED mới, bản cũ giữ nguyên.
9. Tab **Audit**: run ID, snapshot tri thức, rule version, lịch sử review (C12), thông tin phát hành.
10. **Tải PDF/DOCX/JSON**: cuối file có bảng **Dấu xác thực** (SHA-256 báo cáo, run, review
    revision, phiên bản tri thức, người/giờ xuất). File JSON chứa đúng đối tượng báo cáo đã lưu:
    export là envelope `verification` + `report`. Đối chiếu report_sha256 bằng
    report_digest trên FinalReport từ field report; không hash toàn file có stamp.
11. Bấm chạy lại cùng ca: tạo run mới; gửi lại cùng `Idempotency-Key` trả đúng run cũ.

Lỗi minh họa: đặt `ASSESSMENT_MODULES=none`, khởi động lại API, chạy một ca → run FAILED với
`MODULE_NOT_IMPLEMENTED`, không có báo cáo nào bị tạo.

## 4. Kiểm tra bằng API (tùy chọn)

```bash
curl -s -X POST -H "Idempotency-Key: demo-1" http://127.0.0.1:8000/api/v1/cases/CA360_051/runs
```

Dùng `status_url` trả về để xem tiến độ; khi COMPLETED gọi
`/api/v1/cases/CA360_051/runs/<run_id>/reports`.

## 5. Docker Compose (khi máy có Docker)

DB vẫn migrate/seed từ host như bước 1 (dataset nằm ngoài image). Sau đó:

```bash
ASSESSMENT_MODULES=reference docker compose --profile app up -d --build
```

UI tại http://127.0.0.1:8080, API tại http://127.0.0.1:8000. Stack gồm postgres, redis,
api (`ASSESSMENT_QUEUE=celery`), worker (Celery + beat khôi phục run bị mất) và frontend (nginx).

## Giới hạn hiện tại

- Module đọc hợp đồng (nhóm A) đọc PDF có lớp chữ, PDF scan (OCR Tesseract tiếng Việt, cần cài
  `tesseract-ocr-vie`; image Docker đã có) và DOCX. DOCX không có số trang nên trích dẫn không mở
  được khung xem song song.
- C07 mặc định chỉ gọi AI cho các điểm kiểm tra có thể thành kết luận; bật `ASSESSMENT_LLM_HINTS=on`
  nếu muốn AI gợi ý cả các điểm kiểm tra chờ chuyên viên (khoảng 8 lần số lượt gọi).
- Chỉ modules_di_reference/reference mới được dùng reference; modules đọc HTTP/upload thật và dừng nếu lỗi nguồn.
- Live C09 đã có provenance. C09_PROVENANCE_UNAVAILABLE dành legacy/đầu vào thiếu pin, không còn là mô tả mọi live finding.
- SOURCE_CHECKED của TEAM baseline chưa là HUMAN_VERIFIED; C10 có thể chặn citation risk bằng CITATION_PRODUCTION_GATE. Verifier nghiệp vụ cần được inject; LLM online chưa tự mở mọi gate.
- PDF gốc của các ca seed nằm trên host lưu trữ của dataset; khi host đó không truy cập được,
  khung xem song song báo lỗi rõ ràng (báo cáo vẫn dùng được). Hợp đồng tải lên thì xem được.
- Tài khoản quản lý bằng CLI `scripts.users`, chưa có màn hình quản trị.
- Báo cáo live lưu ở `runtime.report_versions`; dùng version_no số riêng và DTO string. `bao_cao_danh_gia` được giữ làm projection seed, không cần thêm writer/cast chuỗi draft-v1 sang INTEGER.
